"""CPU-only barriers: PCM work cannot hold the loop or outlive its owner."""
import asyncio
from dataclasses import replace
import threading

import pytest

from app.foundation import experimental_voice as voice
from app.foundation import personal_story as story
from test_experimental_voice import configured  # CPU protocol peer, no model/device.
from test_personal_story_service import engine


@pytest.mark.asyncio
@pytest.mark.parametrize('validation_index', [1, 2])
async def test_story_pcm_validation_yields_loop_and_drains_repeated_cancel(monkeypatch, validation_index):
    e = engine()
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    entered, release = asyncio.Event(), threading.Event()
    original, calls, published = story.valid_pcm, [], []

    def blocked(audio):
        calls.append(audio)
        assert threading.get_ident() != loop_thread, 'full PCM validation blocks the event loop'
        if len(calls) == validation_index:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(3), 'test failed to release bounded PCM work'
        return original(audio)

    monkeypatch.setattr(story, 'valid_pcm', blocked)
    task = asyncio.create_task(story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=published.append))
    waiting = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait({task, waiting}, timeout=2,
                                    return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task  # Preserve the actual regression failure, not a timeout.
        assert entered.is_set()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done(), 'cancellation released ownership before CPU work drained'
        assert not published
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert len(calls) == validation_index and not published
    finally:
        release.set()
        waiting.cancel()
        await asyncio.gather(task, waiting, return_exceptions=True)


@pytest.mark.asyncio
async def test_owner_revocation_during_pcm_check_cannot_convert_or_publish(monkeypatch):
    e = engine()
    loop, loop_thread = asyncio.get_running_loop(), threading.get_ident()
    entered, release = asyncio.Event(), threading.Event()
    original, current, published, converted = story.valid_pcm, [True], [], []

    def blocked(audio):
        assert threading.get_ident() != loop_thread, 'full PCM validation blocks the event loop'
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return original(audio)

    async def convert(*args):
        converted.append(True)
        return args[0]

    monkeypatch.setattr(story, 'valid_pcm', blocked)
    e.voice.convert_private = convert
    task = asyncio.create_task(story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: current[0], on_chunk=published.append))
    waiting = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait({task, waiting}, timeout=2,
                                    return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task
        assert entered.is_set()
        current[0] = False
        release.set()
        assert await asyncio.wait_for(task, 2) is None
        assert not converted and not published
    finally:
        release.set()
        waiting.cancel()
        await asyncio.gather(task, waiting, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('sample', [True, '0.1', float('nan'), float('inf'), 1.01])
@pytest.mark.parametrize('phase', ['tts', 'voice'])
async def test_offload_preserves_strict_pcm_boundary(sample, phase):
    e = engine()
    published = []
    if phase == 'tts':
        synthesize = e.tts.synthesize
        async def faulty(*args):
            audio = await synthesize(*args)
            return replace(audio, samples=audio.samples + (sample,))
        e.tts.synthesize = faulty
    else:
        async def faulty(audio, cancelled):
            return replace(audio, samples=audio.samples + (sample,))
        e.voice.convert_private = faulty
    assert await story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=published.append) is None
    assert not published


@pytest.mark.asyncio
async def test_actual_full_block_provider_decodes_pcm_outside_event_loop(configured, monkeypatch):
    provider, _, _ = configured()
    original, threads = voice.array.array, []
    loop_thread = threading.get_ident()

    class ObservedArray(original):
        def frombytes(self, raw):
            threads.append(threading.get_ident())
            return super().frombytes(raw)

    monkeypatch.setattr(voice.array, 'array', ObservedArray)
    try:
        audio = await provider.synthesize('Привет', 7, lambda: False)
        assert audio.samples == (.25, -.25) and audio.token == 7
        assert threads and all(value != loop_thread for value in threads), 'worker PCM packing blocks the event loop'
    finally:
        await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_final_pcm_packing_rechecks_owner_before_success_or_observers(monkeypatch, cancel):
    e = engine()
    service = story.PersonalStoryService(e)
    original = story._run_pcm_work
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    current, observers = [True], []

    async def hold_packing(operation):
        def work():
            value = operation()
            if isinstance(value, tuple):
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(3)
            return value
        return await original(work)

    monkeypatch.setattr(story, '_run_pcm_work', hold_packing)
    service.validated_text_observer = lambda *_: observers.append('validated')
    service.created_story_observer = lambda *_: observers.append('created')
    task = asyncio.create_task(service.render('лес', '3-5', (), 1, lambda: current[0]))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert not observers
        if cancel:
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        else:
            current[0] = False
        release.set()
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        else:
            assert await asyncio.wait_for(task, 2) is None
        assert not observers
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_provider_close_drains_cancelled_pcm_decode_before_release(configured, monkeypatch):
    provider, _, _ = configured()
    original, loop = voice.array.array, asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    class HeldArray(original):
        def frombytes(self, raw):
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(3)
            return super().frombytes(raw)

    monkeypatch.setattr(voice.array, 'array', HeldArray)
    request = asyncio.create_task(provider.synthesize('Привет', 7, lambda: False))
    closing = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, 2)
        with pytest.raises(voice.ExperimentalVoiceUnavailable, match='busy'):
            await provider.synthesize('Ещё', 8, lambda: False)
        closing = asyncio.create_task(provider.close())
        await asyncio.sleep(.05)
        assert not closing.done(), 'provider released its exchange before PCM work drained'
        release.set()
        await asyncio.wait_for(closing, 2)
        assert provider._process is None and provider._draining_exchange is None
        assert provider.jobs_completed == 0
    finally:
        release.set()
        await asyncio.gather(request, *([closing] if closing else []), return_exceptions=True)
        await provider.close()
