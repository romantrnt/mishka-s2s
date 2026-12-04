"""Native story output fault fallback; PortAudio and ASR are synthetic seams."""
import asyncio
import sys
from dataclasses import replace
from importlib.machinery import ModuleSpec
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation.native_echo import NativeEchoFrontend
from app.foundation.s2s import AudioChunk, AudioIngressPipeline, EnergyVADAdapter, STTResult
from test_headless_capture_discontinuity import frames, settled
from app.foundation.stand import HEADLESS_OUTPUT_TAIL_S
from test_headless_turn_taking import active_stand, close


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('mode,text', [
    ('personal_story_playing', 'не хочу жить'),
    ('fixed_story_playing', 'На полянке растут цветы.'),
    ('story_speech_analysis', 'На полянке растут цветы.'),
    ('personal_story_generating', 'На полянке растут цветы.'),
    ('personal_story_validating', 'На полянке растут цветы.'),
    ('story_paused', 'На полянке растут цветы.'),
])
async def test_native_story_with_invalid_echo_clock_never_transcribes_own_playback(monkeypatch, mode, text, enabled):
    stand, _ = await active_stand(monkeypatch, enabled=enabled)
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    state.mode = app.sessions.get(sid).current_node = mode
    state.active_audio_id = state.playback_lease = None
    state.active_story_id = 'PERSONAL_STORY' if mode == 'personal_story_playing' else 'synthetic-recorded'
    app.s2s_audio.config = replace(app.s2s_audio.config, vad_threshold=.45,
        vad_continue_threshold=.28, vad_silence_ms=550, min_speech_ms=300)
    app.s2s_audio.vad = EnergyVADAdapter()
    recognized, checked = [], []
    classify = app.safety_classifier.classify

    async def safety(text, **kwargs):
        checked.append(text)
        return await classify(text, **kwargs)

    app.safety_classifier.classify = safety

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            return STTResult(text, .99, 0.)

    class Stream:
        latency = .05
        time = 100.
        def __init__(self, **_kwargs): pass
        def start(self): pass
        def write(self, _values): pass
        def stop(self): pass
        def abort(self): pass
        def close(self): pass

    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream,
        __spec__=ModuleSpec('sounddevice', None), query_devices=lambda *_: {'max_output_channels': 1}))
    app.s2s_audio.recognizer = Recognizer()
    frontend = NativeEchoFrontend()
    assert frontend.available, 'installed SpeexDSP is required'
    stand.native_echo = stand.playback.native_echo = frontend
    started, release = asyncio.Event(), asyncio.Event()

    async def chunks():
        yield AudioChunk((.1,) * 512, 16000, 1, sid)
        started.set()  # The first chunk has actually passed the native writer.
        await release.wait()
        yield AudioChunk((.1,) * 512, 16000, 1, sid)

    stand.playback.active_token = 1
    worker = asyncio.create_task(stand._headless_audio_worker())
    output = asyncio.create_task(stand.playback.play_stream(chunks()))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert stand._headless_output_owners and stand.playback._stream is not None
        assert stand.playback.last_stream_stats['chunks_written'] == 1
        # A real rejected ADC clock clears the render reference. Subsequent valid
        # captures remain raw until a new reference arrives; no threshold changes.
        frontend.capture(np.zeros(512, dtype=np.float32), 100.4, 101.)
        assert not frontend.ready and frontend.diagnostics()['last_rejection'] == 'capture_clock'
        adc = 101.
        for value, count in ((.25, 12), (0., 20)):
            for _ in range(count):
                raw = np.full(512, value, np.float32)
                clean = frontend.capture(raw, adc, adc + .04)
                adc += .032
                assert np.array_equal(clean, raw) and not frontend.ready
                stand._enqueue_headless_audio_frame(clean, stand._headless_frame_owner())
            await settled(stand)
        pending = tuple(app._audio_completions.get(sid, ()))
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), 3)
        assert recognized == [], 'Unprotected story output reached ASR while native playback still owned the speaker'
        assert not stand._headless_audio_accepting()
        release.set()
        result = await asyncio.wait_for(output, 2)
        assert result.completed and not stand._headless_output_owners
        assert not stand._headless_audio_accepting(), 'The real output tail must remain closed'
        await asyncio.sleep(HEADLESS_OUTPUT_TAIL_S + .02)
        assert stand._headless_audio_accepting()
        # Capture faults revoke a partial utterance; measured quiet releases it.
        await frames(stand, 0., 20)
        await frames(stand, .2, 12)
        await frames(stand, 0., 20)
        pending = tuple(app._audio_completions.get(sid, ()))
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), 3)
        assert len(recognized) == 1, 'Fresh near speech must reach ASR after output/tail'
        assert checked == [text], 'Mandatory input safety must remain in the path'
        if text == 'не хочу жить':
            assert state.mode == 'safety_stop' and state.safety_severity == 'urgent'
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(output, return_exceptions=True), 3)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        frontend.close()
        await close(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_story_family_fences_queued_frames_across_mode_changes_and_output_tail(monkeypatch, enabled):
    stand, _ = await active_stand(monkeypatch, enabled=enabled)
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    state.mode = app.sessions.get(sid).current_node = 'personal_story_generating'
    state.active_audio_id = state.playback_lease = None
    try:
        assert stand._headless_audio_accepting(), 'No actual output must not close story listening'
        ingress = AudioIngressPipeline(app.s2s_audio.vad, app.s2s_audio.config)
        app.s2s_audio.ingress[sid] = ingress
        ingress.feed((.1,) * 600, 0)
        assert ingress.active and ingress._vad_pending
        queued = stand._headless_frame_owner()
        assert queued[1]()
        owner = stand._headless_output_started(sid)
        assert not ingress.active and not ingress._vad_pending and not ingress._pre_roll
        assert not queued[1]()
        for mode in ('personal_story_validating', 'personal_story_playing',
                     'story_speech_analysis', 'story_paused'):
            state.mode = app.sessions.get(sid).current_node = mode
            assert not stand._headless_audio_accepting()
        denied = stand._headless_frame_owner()
        newer = stand._headless_output_started(sid)
        stand._headless_output_finished(owner)
        assert stand._headless_output_owners and not stand._headless_audio_accepting()
        stand._headless_output_finished(newer)
        assert not denied[1]() and not queued[1]()
        assert not stand._headless_audio_accepting()
        await asyncio.sleep(HEADLESS_OUTPUT_TAIL_S + .02)
        assert stand._headless_audio_accepting() and not denied[1]() and not queued[1]()
    finally:
        await close(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['duplex', 'no_output', 'browser', 'concern'])
async def test_story_fallback_preserves_other_owned_voice_admission(monkeypatch, boundary):
    stand, _ = await active_stand(monkeypatch, enabled=False)
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    state.mode = app.sessions.get(sid).current_node = 'personal_story_playing'
    state.active_audio_id = state.playback_lease = None
    try:
        if boundary != 'no_output':
            owner = stand._headless_output_started(sid)
            assert not stand._headless_audio_accepting()
            if boundary == 'duplex':
                stand.native_echo = SimpleNamespace(ready=True, close=lambda: None)
            elif boundary == 'browser':
                stand.hardware_mode = 'simulator'
            else:
                state.mode = app.sessions.get(sid).current_node = 'support_intake'
                state.safety_severity = 'concern'
        assert stand._headless_audio_accepting()
        stand._enqueue_headless_audio_frame(np.full(512, .2, np.float32), stand._headless_frame_owner())
        assert stand._headless_audio_queue.qsize() == 1
    finally:
        await close(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['pause', 'back', 'hangup'])
async def test_real_story_buttons_and_handset_still_cancel_unprotected_native_output(monkeypatch, action):
    from app.foundation.stand import _HeadlessTurnTakingPlaybackController
    from test_personal_story_native import setup

    stand, send, _complete, _writes, _handles = await setup(monkeypatch)
    app, sid = stand.application, stand.active_session_id
    old_playback = stand.playback
    playback = stand.playback = _HeadlessTurnTakingPlaybackController(
        None, stand._headless_output_started, stand._headless_output_finished)
    frontend = NativeEchoFrontend()
    assert frontend.available
    stand.native_echo = playback.native_echo = frontend
    blocked, release = asyncio.Event(), asyncio.Event()
    run_io = playback._run_io

    async def hold_first_write(operation):
        if operation.__name__ == 'guarded_write':
            blocked.set()
            await release.wait()
        return await run_io(operation)

    playback._run_io = hold_first_write
    command = None
    try:
        assert (await send('ButtonPressed', {'button_id': 1}))['reason'] == 'personal_story_ready'
        await asyncio.wait_for(blocked.wait(), 2)
        state = app.canonical_runtime.sessions[sid]
        assert state.mode == 'personal_story_playing' and stand._headless_output_owners
        assert not frontend.ready and not stand._headless_audio_accepting()
        generation = playback._generation
        output_tasks = tuple(stand._response_audio_tasks)
        command = asyncio.create_task(send('HandsetPlaced' if action == 'hangup' else 'ButtonPressed',
            {} if action == 'hangup' else {'button_id': 6 if action == 'pause' else 7}))
        for _ in range(1000):
            if playback._generation > generation or (output_tasks
                    and all(task.done() or task.cancelling() for task in output_tasks)):
                break
            await asyncio.sleep(.001)
        assert playback._generation > generation or (output_tasks and all(
            task.done() or task.cancelling() for task in output_tasks)), 'The control must cancel output while capture is gated'
        release.set()
        await asyncio.wait_for(command, 3)
        if action == 'pause':
            assert state.mode in {'story_paused', 'story_pause_announcement'}
            assert state.dialogue_memory.story_checkpoint['story_id'] == 'PERSONAL_STORY'
        elif action == 'back':
            assert state.mode == 'root_menu' and sid not in app._personal_stories
        else:
            assert state.handset == 'down' and not state.audio_open
            assert sid not in app._personal_stories and not stand._headless_audio_accepting()
    finally:
        release.set()
        if command is not None:
            await asyncio.gather(command, return_exceptions=True)
        await stand.aclose()
        await old_playback.stop()
