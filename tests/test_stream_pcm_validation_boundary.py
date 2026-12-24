"""One strict PCM check ahead of native playback, with owned task cleanup."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest

from app.foundation import private_welcome, stand
from app.foundation.domain import PlaybackHandle
from app.foundation.s2s import AudioChunk, PCMPlaybackResult

HANDLE = PlaybackHandle('synthetic-stream', 0, 'playback', 'lease', 'PERSONAL_STORY', 1)
AUDIO = AudioChunk((.125,) * 512, 48000, 1)


@pytest.fixture
def boundary():
    pool = ThreadPoolExecutor(max_workers=1)
    events, cues, closed = [], [], []
    live = [1]
    async def receive(event):
        events.append(event.event_type)
    app = SimpleNamespace(_personal_stories={}, receive_async=receive,
                          record_audio_diagnostic=lambda *a, **k: None)
    dummy = SimpleNamespace(_audio_executor=pool, application=app,
        _pcm_owner_current=lambda handle, binding: handle.token == live[0],
        _audio_event_sequence=0, _journal_playback_capture=lambda *a: None,
        _journal_playback_state=lambda *a: None, playback=SimpleNamespace())
    yield SimpleNamespace(owner=dummy, pool=pool, events=events, cues=cues,
                          closed=closed, live=live)
    pool.shutdown(wait=True, cancel_futures=True)


async def dispatch(b, source):
    return await stand.HardwareIntegrationStand._play_pcm_stream_audio(
        b.owner, HANDLE, source, on_cue=b.cues.append)


@pytest.mark.asyncio
async def test_strict_next_check_runs_off_loop_while_previous_pcm_plays_and_cues_wait(boundary, monkeypatch):
    b = boundary
    loop, thread = asyncio.get_running_loop(), threading.get_ident()
    second_entered, release, checked = asyncio.Event(), threading.Event(), []
    original = private_welcome.valid_pcm
    pulled = []
    def validate(audio):
        assert threading.get_ident() != thread, 'full PCM scan held the playback event loop'
        checked.append(audio)
        if len(checked) == 2:
            loop.call_soon_threadsafe(second_entered.set)
            assert release.wait(2)
        return original(audio)
    monkeypatch.setattr(private_welcome, 'valid_pcm', validate)
    async def source():
        try:
            for idx in range(3):
                pulled.append(idx)
                yield replace(AUDIO, samples=(.125 + idx / 10,) * 512), (idx + 1,)
        finally:
            b.closed.append(True)
    async def playback(chunks, *, on_chunk, owner_current):
        first = await anext(chunks)
        await on_chunk(0, first)
        # The second check must run before the consumer asks for its next PCM.
        await asyncio.wait_for(second_entered.wait(), 1)
        assert pulled == [0, 1] and b.cues == [(1,)]
        await asyncio.sleep(0)  # Native/HID callbacks retain the event loop.
        release.set()
        second = await anext(chunks)
        await on_chunk(1, second)
        third = await anext(chunks)
        await on_chunk(2, third)
        with pytest.raises(StopAsyncIteration):
            await anext(chunks)
        return PCMPlaybackResult(0, 1536, True, True)
    b.owner.playback.play_stream = playback
    try:
        await dispatch(b, source())
        assert b.events == ['AudioCompleted'] and b.cues == [(1,), (2,), (3,)]
        assert len(checked) == 3 and b.closed == [True]
    finally:
        release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [True, '0.1', float('nan'), float('inf'), 1.01])
async def test_exact_strict_invalid_future_chunk_never_plays_or_emits_its_cue(boundary, bad):
    b = boundary
    played = []
    async def source():
        try:
            yield AUDIO, (1,)
            yield replace(AUDIO, samples=AUDIO.samples + (bad,)), (2,)
            pytest.fail('producer prefetched beyond one invalid chunk')
        finally:
            b.closed.append(True)
    async def playback(chunks, *, on_chunk, owner_current):
        async for audio in chunks:
            played.append(audio)
            await on_chunk(len(played) - 1, audio)
        return PCMPlaybackResult(0, len(played) * 512, True, True)
    b.owner.playback.play_stream = playback
    await dispatch(b, source())
    assert len(played) == 1 and b.cues == [(1,)] and b.events == ['AudioFailed']
    assert b.closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['early_return', 'native_error', 'future_error', 'cancel', 'token_revoked'])
async def test_pending_worker_drains_before_upstream_close_or_dispatch_return(boundary, monkeypatch, outcome):
    b = boundary
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    active, calls = [0], [0]
    original = private_welcome.valid_pcm
    def validate(audio):
        calls[0] += 1
        if calls[0] == 2:
            active[0] += 1
            loop.call_soon_threadsafe(entered.set)
            try:
                assert release.wait(2)
            finally:
                active[0] -= 1
            if outcome == 'future_error':
                raise RuntimeError('synthetic future validation failure')
        return original(audio)
    monkeypatch.setattr(private_welcome, 'valid_pcm', validate)
    async def source():
        try:
            yield AUDIO, (1,)
            yield AUDIO, (2,)
            pytest.fail('more than one pending chunk')
        finally:
            b.closed.append(active[0] == 0)
    async def playback(chunks, *, on_chunk, owner_current):
        first = await anext(chunks)
        await on_chunk(0, first)
        await asyncio.wait_for(entered.wait(), 1)
        if outcome == 'native_error':
            raise RuntimeError('synthetic native write failure')
        if outcome == 'cancel':
            await asyncio.Event().wait()
        if outcome == 'token_revoked':
            b.live[0] = 2
            release.set()
            with pytest.raises(StopAsyncIteration):
                await anext(chunks)
        return PCMPlaybackResult(0, 512, False, True)
    b.owner.playback.play_stream = playback
    task = asyncio.create_task(dispatch(b, source()))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        if outcome == 'cancel':
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
        if outcome != 'token_revoked':
            await asyncio.sleep(.01)
            assert not task.done() and not b.closed and active[0] == 1
        release.set()
        if outcome == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        else:
            await asyncio.wait_for(task, 1)
        assert b.closed == [True] and active[0] == 0 and b.cues == [(1,)]
        assert b.events == ([] if outcome in {'cancel', 'token_revoked'} else ['AudioFailed'])
        assert await loop.run_in_executor(b.pool, lambda: True)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_repeated_cancel_during_upstream_close_retains_cleanup_owner(boundary):
    b = boundary
    closing, release_close = asyncio.Event(), asyncio.Event()
    async def source():
        try:
            yield AUDIO, (1,)
        finally:
            closing.set()
            await release_close.wait()
            b.closed.append(True)
    async def playback(chunks, *, on_chunk, owner_current):
        first = await anext(chunks)
        await on_chunk(0, first)
        return PCMPlaybackResult(0, 512, False, True)
    b.owner.playback.play_stream = playback
    task = asyncio.create_task(dispatch(b, source()))
    try:
        await asyncio.wait_for(closing.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(.01)
        assert not task.done() and not b.closed
        release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert b.closed == [True]
    finally:
        release_close.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_browser_game_stream_emits_explicit_empty_segment_but_not_continuation():
    from time import monotonic

    handle = replace(HANDLE, response_id="GAME_PROMPT")
    cues, sent = [], []
    async def send_private(message, binding, current):
        assert current()
        sent.append(message["type"])
        await asyncio.sleep(0)
        return True
    async def flush_commands(timeout):
        pass
    async def source():
        for buttons in ((1,), None, (), None, (2,), ()):
            yield replace(AUDIO, samples=(.125,) * 48), buttons
    app = SimpleNamespace(_personal_stories={})
    dummy = SimpleNamespace(application=app, _closed=False,
        hub=SimpleNamespace(owner_binding_current=lambda _: True, send_private=send_private),
        _pcm_owner_current=lambda *_: True, _transport_lock=asyncio.Lock(),
        _flush_device_commands=flush_commands, _response_audio_tasks=set(),
        playback=SimpleNamespace(_generation=1, active_token=None), panel_snapshot=lambda: {},
        monotonic_now=monotonic)
    await stand.HardwareIntegrationStand._play_browser_pcm_stream(
        dummy, handle, source(), "binding", None, on_cue=cues.append)
    await asyncio.sleep(.05)
    assert cues == [(1,), (), (2,), ()]
    assert sent.count("audio_pcm_output") == 7
    assert dummy._browser_pcm_delivered == dummy._browser_pcm_playback
