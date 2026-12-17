"""Generated private PCM starts only after whole-text safety and measured preflight."""
import asyncio
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.foundation.personal_story import PersonalStoryService, STORY_ID
from app.foundation.s2s import PCMPlaybackResult
from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
from app.foundation.config import Settings
from app.foundation.session_journal import SessionJournal
from app.foundation.validation import ValidationDecision
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter
from test_personal_story_service import PLOT_SENTENCES, engine


TEXT = ' '.join(sentence for part in PLOT_SENTENCES for sentence in part[:5])


def characters(text):
    return len(' '.join(re.findall(r'[а-яё]+', text, re.I)))


@pytest.mark.asyncio
async def test_whole_safety_and_measured_prefix_precede_early_pcm(caplog):
    e = engine(text=TEXT, duration=80)
    service = PersonalStoryService(e)
    checked, published, first_call_count = [], [], []
    validation_entered, validation_release = asyncio.Event(), asyncio.Event()
    tail_entered, tail_release = asyncio.Event(), asyncio.Event()
    validate, synthesize = e.response_validator.validate_story, e.tts.synthesize

    async def validation(text):
        validation_entered.set()
        await validation_release.wait()
        checked.append(text)
        return await validate(text)

    async def synthesis(*args):
        if len(e.tts.calls) == 3:
            tail_entered.set()
            await tail_release.wait()
        return await synthesize(*args)

    def publish(audio):
        assert checked == ['Цветок. ' + TEXT]
        assert len(e.tts.calls) >= 2
        assert characters(' '.join(e.tts.calls)) >= characters(TEXT) / 4
        if not published:
            first_call_count.append(len(e.tts.calls))
        published.append(audio)

    e.response_validator.validate_story, e.tts.synthesize = validation, synthesis
    task = asyncio.create_task(service.render('лес', '3-5', (), 1, lambda: True, on_chunk=publish))
    try:
        await asyncio.wait_for(validation_entered.wait(), 5)
        assert not e.tts.calls and not published
        validation_release.set()
        await asyncio.wait_for(tail_entered.wait(), 5)
        assert published and not task.done()
        assert first_call_count == [2]
        tail_release.set()
        audio = await asyncio.wait_for(task, 2)
        assert audio.duration_ms == 80000
        assert audio.samples == tuple(value for part in published for value in part.samples)
        assert ' '.join(e.tts.calls) == TEXT
        assert len(e.llm.calls) == 1
        assert 'stream_ready' in caplog.text and TEXT not in caplog.text
    finally:
        validation_release.set(); tail_release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_whole_text_semantic_rejection_never_synthesizes_or_publishes():
    e = engine(text=TEXT)
    async def blocked(text):
        return ValidationDecision('block', False, 'synthetic', .99, 'test')
    e.response_validator.validate_story = blocked
    published = []
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True,
                                               on_chunk=published.append) is None
    assert not e.tts.calls and not published


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['short', 'long', 'rate', 'token', 'failure'])
async def test_late_fault_withholds_final_block_and_never_rewrites_a_heard_draft(fault):
    e = engine(text=TEXT, duration=61 if fault == 'short' else 95)
    synthesize, published = e.tts.synthesize, []
    async def faulty(*args):
        audio = await synthesize(*args)
        if len(e.tts.calls) == 7:
            if fault == 'failure': raise RuntimeError('synthetic tail failure')
            if fault == 'short': return replace(audio, samples=(.1,) * 100)
            if fault == 'long': return replace(audio, samples=audio.samples + (.1,) * 10000)
            if fault == 'rate': return replace(audio, sample_rate=2000)
            if fault == 'token': return replace(audio, token=999)
        return audio
    e.tts.synthesize = faulty
    render = PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True,
                                            on_chunk=published.append)
    if fault == 'failure':
        with pytest.raises(RuntimeError, match='synthetic tail failure'): await render
    else:
        assert await render is None
    assert len(published) == 6 and len(e.llm.calls) == 1
    assert sum(len(part.samples) for part in published) <= 100000


@pytest.mark.asyncio
async def test_projection_repair_is_completed_before_any_draft_is_published():
    e = engine(text=TEXT, duration=160)
    synthesize, published = e.tts.synthesize, []
    async def measured(*args):
        e.tts.duration = 160 if len(e.llm.calls) == 1 else 80
        audio = await synthesize(*args)
        return replace(audio, samples=(.01 * len(e.llm.calls),) * len(audio.samples))
    e.tts.synthesize = measured
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True,
                                               on_chunk=published.append)
    assert audio and audio.duration_ms == 80000 and len(e.llm.calls) == 2
    assert published and all(set(part.samples) == {.02} for part in published)


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['finish', 'failure', 'back', 'help', 'hangup', 'pause',
                                  'native_finish', 'native_failure'])
async def test_generated_owner_streams_before_tail_and_releases_late_work(ending, tmp_path):
    app, send, captured, _, _ = await _make_verified_app()
    app._dialogue_journal = SessionJournal(root=tmp_path / 'unused', mode='session')
    port, streams = HeadlessAudioOutput(), []
    port.on_asset_play = lambda *_: None
    port.on_cancel = lambda *_: None
    def buffered(handle, audio):
        assert handle.response_id != STORY_ID, 'streaming story used buffered playback'
    port.on_pcm_play = buffered
    port.on_pcm_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream, on_cue))
    # Seek beyond the first part, before the tail is available.
    async def pause():return {'story_id': STORY_ID, 'offset_ms': 12500}
    port.on_pause = pause
    app.audio = port
    tail_entered, tail_release = asyncio.Event(), asyncio.Event()
    synthesize, calls, spoken = app.bounded_s2s.tts.synthesize, 0, []
    async def delayed(*args):
        nonlocal calls
        # Count the generated text only, not the spoken topic or menu.
        if not app._ux_preparing_queued.is_set():
            return await synthesize(*args)
        calls += 1
        if calls == 4:
            tail_entered.set()
            await tail_release.wait()
            if ending in {'failure', 'native_failure'}: raise RuntimeError('synthetic tail failure')
        audio = await synthesize(*args)
        spoken.append(args[0])
        return audio
    app.bounded_s2s.tts.synthesize = delayed
    request = None
    try:
        state = await enter(app, send)
        request = asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        await asyncio.wait_for(tail_entered.wait(), 5)
        assert (await asyncio.wait_for(request, 2))['reason'] == 'personal_story_ready'
        owner = app._personal_stories['story-ctx']
        assert owner.streaming and not owner.complete and owner.parts
        assert owner.audio is owner.parts[0] and len(owner.parts) == 3
        assert len(owner.audio.samples) < 12500 * owner.audio.sample_rate / 1000 < owner.available_samples
        assert state.mode == 'personal_story_playing' and len(captured) == 1
        assert owner.journal_text == ' '.join(spoken) and len(spoken) == 3
        await asyncio.gather(*tuple(app._journal_jobs))
        outputs = [e for e in app._journal_snapshot('story-ctx')['events']
                   if e['kind'] == 'output' and e.get('source') == 'generated']
        assert [e['text'] for e in outputs] == [
            'Хорошо, придумаю сказку про белую сову.', owner.journal_text]
        handle, stream, cue = streams[-1]
        task = owner.task
        if ending.startswith('native_'):
            stand = HardwareIntegrationStand(Settings(profile='mock'), background_scheduler=False)
            original_app, original_playback = stand.application, stand.playback
            stand.application, stand.active_session_id = app, 'story-ctx'
            consumed, events = asyncio.Event(), []
            receive = app.receive_async
            async def observed(event, *args, **kwargs):
                if event.payload.get('response_id') == STORY_ID:events.append(event.event_type)
                return await receive(event, *args, **kwargs)
            app.receive_async = observed
            async def consume(chunks, *, on_chunk, owner_current):
                total = 0
                async for audio in chunks:
                    assert owner_current()
                    assert audio.token == handle.token
                    await on_chunk(0 if not total else 1, audio)
                    total += len(audio.samples)
                    consumed.set()
                return PCMPlaybackResult(0, total, True, True)
            stand.playback = SimpleNamespace(active_token=0, play_stream=consume)
            playing = asyncio.create_task(stand._play_pcm_stream_audio(handle, stream,
                identity_binding=owner.identity, on_cue=cue))
            try:
                await asyncio.wait_for(consumed.wait(), 2)
                assert owner.started and not task.done()
                tail_release.set()
                await asyncio.wait_for(playing, 3)
                assert events == ['AudioFailed' if ending == 'native_failure' else 'AudioCompleted']
                assert state.mode == 'root_menu' and not app._personal_stories
            finally:
                tail_release.set()
                await asyncio.gather(playing, return_exceptions=True)
                app.receive_async = receive
                stand.application, stand.playback = original_app, original_playback
                await stand.aclose()
        elif ending == 'pause':
            first, _ = await anext(stream)
            cue(())
            await send('ButtonPressed', {'button_id': 6})
            assert state.mode == 'story_pause_announcement' and owner.checkpoint_ms == 12500
            current = dict(app._active_audio['story-ctx'])
            await send('AudioCompleted', {**current, 'response_id': current['content_id']})
            assert state.mode == 'story_paused'
            tail_release.set()
            await asyncio.wait_for(task, 2)
            assert owner.complete and not owner.failed
            await send('ButtonReleased', {'button_id': 6})
            await send('ButtonPressed', {'button_id': 6})
            current = dict(app._active_audio['story-ctx'])
            await send('AudioCompleted', {**current, 'response_id': current['content_id']})
            new_handle, resumed, _ = streams[-1]
            assert new_handle.playback_lease != handle.playback_lease
            resumed_samples = sum([len(part.samples) async for part, _ in resumed])
            assert resumed_samples == len(owner.audio.samples) - int(owner.audio.sample_rate * 12.5)
            current = dict(app._active_audio['story-ctx'])
            await send('AudioCompleted', {**current, 'response_id': STORY_ID})
            assert state.mode == 'root_menu' and not app._personal_stories
        elif ending in {'back', 'help', 'hangup'}:
            first, _ = await anext(stream)
            assert first.token == handle.token and first.session_id == 'story-ctx'
            cue(())
            assert owner.started
            if ending == "help":
                await send("ButtonPressed", {"button_id": 5})
                await send("ButtonReleased", {"button_id": 5})
                assert state.mode == "personal_story_playing" and not owner.closed
                await send("SpeechReceived", {}, "Мне нужна помощь")
            else:
                await (send("HandsetPlaced") if ending == "hangup"
                       else send("ButtonPressed", {"button_id": 7}))
            tail_release.set()
            await asyncio.gather(task, return_exceptions=True)
            assert owner.closed and not owner.parts and owner.audio is None
            assert not hasattr(owner, 'journal_text')
            assert 'story-ctx' not in app._personal_stories
            with pytest.raises(StopAsyncIteration): await anext(stream)
            assert state.mode == {'help': 'safety_stop', 'back': 'root_menu',
                                  'hangup': 'dialogue_suspended_ram'}[ending]
        else:
            first, _ = await anext(stream)
            cue(())
            tail_release.set()
            if ending == 'failure':
                with pytest.raises(RuntimeError, match='stream_failed'):
                    async for _ in stream: pass
                assert owner.failed
            else:
                async for part, _ in stream: assert part.token == handle.token
                assert owner.complete and not owner.failed and owner.audio.duration_ms == 84000
            current = dict(app._active_audio['story-ctx'])
            result = await send('AudioFailed' if ending == 'failure' else 'AudioCompleted',
                                {**current, 'response_id': STORY_ID})
            assert result['reason'] == ('personal_story_playback_failed' if ending == 'failure' else 'personal_story_finished')
            assert state.mode == 'root_menu' and not app._personal_stories
    finally:
        tail_release.set()
        app._discard_personal_story('story-ctx')
        if request: await asyncio.gather(request, return_exceptions=True)
        await app.shutdown_identity()
