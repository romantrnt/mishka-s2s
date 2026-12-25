"""Physical gaps discard the interrupted utterance through real PCM quiet."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation.s2s import EnergyVADAdapter, PCMPlaybackResult, SoundDevicePlaybackController, STTResult
from test_conversation_catalogue_gateway import quick_public_audio
from test_headless_turn_taking import active_stand, close


class Frontend:
    ready = True
    continuation_ready = False
    resets = 0

    def diagnostics(self):
        return {'resets': self.resets}


@asynccontextmanager
async def capture(monkeypatch, text='Хочу играть'):
    stand, _ = await active_stand(monkeypatch)
    worker = None
    samples = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            samples.append(audio.samples)
            return STTResult(text, .99, 0.)

    try:
        app, sid = stand.application, stand.active_session_id
        state = app.canonical_runtime.sessions[sid]
        state.mode = app.sessions.get(sid).current_node = 'root_menu'
        state.active_audio_id = state.playback_lease = None
        quick_public_audio(SimpleNamespace(app=app))
        app.s2s_audio.config = replace(app.s2s_audio.config, vad_threshold=.45,
            vad_continue_threshold=.28, vad_silence_ms=550, min_speech_ms=300)
        app.s2s_audio.vad = EnergyVADAdapter()
        app.s2s_audio.recognizer = Recognizer()
        stand.native_echo = Frontend()
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        stand._headless_output_owners.add(object())
        worker = asyncio.create_task(stand._headless_audio_worker())
        yield stand, samples
    finally:
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        stand.native_echo = None
        await close(stand)


async def settled(stand):
    # A pending get proves the previous item completed, including its awaits.
    for _ in range(3000):
        if stand._headless_audio_queue.empty() and stand._headless_audio_queue._getters:
            return
        await asyncio.sleep(.001)
    raise AssertionError('headless worker did not settle')


async def frames(stand, value, count, size=512):
    for _ in range(count):
        stand._enqueue_headless_audio_frame(np.full(size, value, np.float32), stand._headless_frame_owner())
    await settled(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['pending', 'preroll', 'active'])
@pytest.mark.parametrize('fault', ['frontend', 'queue_full'])
async def test_partial_refusal_cannot_become_positive_suffix_after_gap(monkeypatch, prefix, fault):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .0078125 if prefix == 'preroll' else .125,
                     1 if prefix == 'pending' else 4, 256 if prefix == 'pending' else 512)
        sid, old_guard = stand._headless_frame_owner()
        assert old_guard()
        # A queued pre-fault frame must never revive after recovery either.
        stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), (sid, old_guard))
        if fault == 'frontend':
            stand.native_echo.ready = False
            stand.native_echo.resets += 1
            assert not old_guard()
            stand.native_echo.ready = True
        else:
            for _ in range(64):
                stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), (sid, old_guard))
            assert stand._headless_audio_dropped == 1
        assert not old_guard(), 'a revoked physical guard must stay revoked'
        await settled(stand)
        await frames(stand, .25, 12)  # The remaining "хочу играть" is incomplete input.
        assert not recognized
        # An immediately quiet stream must also release quarantine.
        await frames(stand, 0., 18)
        assert not recognized
        assert stand.application.canonical_runtime.sessions[sid].mode == 'root_menu'
        await frames(stand, .2, 10)
        await frames(stand, 0., 18)
        for _ in range(3000):
            if recognized and stand.application.canonical_runtime.sessions[sid].mode == 'game_menu':
                break
            await asyncio.sleep(.001)
        assert len(recognized) == 1
        assert recognized[0][:5120] == (.20000000298023224,) * 5120
        assert stand.application.canonical_runtime.sessions[sid].mode == 'game_menu'


@pytest.mark.asyncio
async def test_repeated_fault_requires_new_full_quiet_window(monkeypatch):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        stand.native_echo.resets += 1
        await frames(stand, 0., 10)
        stand.native_echo.resets += 1
        await frames(stand, 0., 8)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized


@pytest.mark.asyncio
async def test_live_finished_file_lease_protects_buffer_and_shared_vad(monkeypatch):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        sid = stand.active_session_id
        ingress = stand.application.s2s_audio.ingress[sid]
        before = tuple(ingress.buffer._samples)
        collection = {'ingress': ingress, 'task': asyncio.current_task()}
        stand._audio_collection_leases[sid] = collection
        stand._audio_collection_epochs[sid] = stand._audio_collection_epochs.get(sid, 0) + 1
        stand.native_echo.resets += 1
        original = ingress.vad.speech_probability
        ingress.vad.speech_probability = lambda *args: pytest.fail('file lease must fence physical VAD')
        try:
            await frames(stand, 0., 18)
            assert tuple(ingress.buffer._samples) == before
            assert not recognized
        finally:
            ingress.vad.speech_probability = original
            stand._audio_collection_leases.pop(sid)


@pytest.mark.asyncio
async def test_normal_abort_successor_keeps_continuous_pcm(monkeypatch):
    async with capture(monkeypatch, text='') as (stand, recognized):
        app, sid = stand.application, stand.active_session_id
        entered, release = asyncio.Event(), asyncio.Event()
        recognizer = app.s2s_audio.recognizer
        original = recognizer.transcribe

        async def hold(audio, cancelled):
            assert not cancelled()
            entered.set()
            await release.wait()
            assert not cancelled()
            return await original(audio, cancelled)

        monkeypatch.setattr(recognizer, 'transcribe', hold)
        try:
            await frames(stand, .125, 4)
            _, guard = stand._headless_frame_owner()
            guard.accept_interruption(SimpleNamespace(current=lambda: True))
            stand.native_echo.ready = False
            stand.native_echo.continuation_ready = True
            assert guard()
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            # Queue settlement observes ingress, not the native ASR return.
            canonical_owner, = app._audio_completions[sid]
            await asyncio.wait_for(entered.wait(), 5)
            assert not recognized and not canonical_owner.done()
        finally:
            release.set()
        done, _ = await asyncio.wait({canonical_owner}, timeout=5)
        assert canonical_owner in done, 'owned native decoder did not settle'
        await canonical_owner
        assert len(recognized) == 1
        assert recognized[0][:2048] == (.125,) * 2048
        assert recognized[0][2048:8192] == (.25,) * 6144



@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['reset', 'replacement'])
async def test_fault_before_first_worker_dispatch_still_holds_suffix(monkeypatch, fault):
    async with capture(monkeypatch) as (stand, recognized):
        for _ in range(4):
            stand._enqueue_headless_audio_frame(np.full(512, .125, np.float32), stand._headless_frame_owner())
        if fault == 'reset':
            stand.native_echo.resets += 1
        else:
            stand.native_echo = Frontend()
        await settled(stand)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized


@pytest.mark.asyncio
async def test_fault_revokes_accepted_successor_before_worker_observes_it(monkeypatch):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        _, guard = stand._headless_frame_owner()
        # Application wraps the guard: the ticket itself has no capture token.
        guard.accept_interruption(SimpleNamespace(current=lambda: True))
        stand.native_echo.ready = False
        stand.native_echo.continuation_ready = True
        assert stand._native_duplex_ready() and guard()
        stand.native_echo.resets += 1
        assert not stand._native_duplex_ready() and not guard()
        assert not stand._headless_frame_owner()[1]()
        stand.native_echo.ready = True
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized
        assert stand.active_session_id not in stand._capture_successors


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['vad_owner', 'invalid_pcm'])
async def test_quiet_probe_failure_breaks_accumulated_quiet(monkeypatch, fault):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        stand.native_echo.resets += 1
        await frames(stand, 0., 10)
        ingress = stand.application.s2s_audio.ingress[stand.active_session_id]
        if fault == 'vad_owner':
            def unavailable(_owner):
                raise RuntimeError('capture owner unavailable')
            monkeypatch.setattr(ingress.vad, 'acquire_capture', unavailable, raising=False)
            await frames(stand, 0., 1)
            monkeypatch.delattr(ingress.vad, 'acquire_capture')
        else:
            stand._enqueue_headless_audio_frame(['invalid'], stand._headless_frame_owner())
            await settled(stand)
        assert stand._headless_capture_state['quiet'] == 0
        await frames(stand, 0., 8)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized


@pytest.mark.asyncio
async def test_immediate_quiet_rechunks_boundedly_without_requiring_speech_onset(monkeypatch):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        stand.native_echo.resets += 1
        await frames(stand, 0., 28, size=320)
        assert stand._headless_capture_state['hold']
        assert len(stand._headless_capture_state['pending']) < 512
        await frames(stand, 0., 1, size=320)
        assert not stand._headless_capture_state['hold'] and not recognized


@pytest.mark.asyncio
async def test_file_lease_breaks_quiet_continuity_without_touching_file_pcm(monkeypatch):
    async with capture(monkeypatch) as (stand, recognized):
        await frames(stand, .125, 4)
        stand.native_echo.resets += 1
        await frames(stand, 0., 10)
        sid = stand.active_session_id
        ingress = stand.application.s2s_audio.ingress[sid]
        ingress.buffer.append((.375,) * 256)
        stand._audio_collection_leases[sid] = {'ingress': ingress, 'task': asyncio.current_task()}
        stand._audio_collection_epochs[sid] = stand._audio_collection_epochs.get(sid, 0) + 1
        await frames(stand, 0., 18)
        assert tuple(ingress.buffer._samples) == (.375,) * 256
        stand._audio_collection_leases.pop(sid)
        await frames(stand, 0., 8)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized


@pytest.mark.asyncio
async def test_new_visit_does_not_inherit_the_previous_quarantine(monkeypatch):
    async with capture(monkeypatch, text='') as (stand, recognized):
        await frames(stand, .125, 4)
        stand.native_echo.resets += 1
        await frames(stand, .25, 2)
        sid = stand.active_session_id
        stand.application._session_epochs[sid] = stand.application._session_epochs.get(sid, 0) + 1
        stand.application.s2s_audio.ingress[sid].reset()
        await frames(stand, .2, 10)
        await frames(stand, 0., 18)
        assert len(recognized) == 1


@pytest.mark.asyncio
async def test_completed_pre_fault_urgent_disclosure_retains_lifecycle_authority(monkeypatch):
    async with capture(monkeypatch) as (stand, _):
        entered, release = asyncio.Event(), asyncio.Event()

        class UrgentRecognizer:
            async def transcribe(self, audio, cancelled):
                entered.set()
                await release.wait()
                return STTResult('Мне трудно дышать.', .99, 0.)

        stand.application.s2s_audio.recognizer = UrgentRecognizer()
        await frames(stand, .2, 10)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2)
        stand.native_echo.resets += 1
        release.set()
        sid = stand.active_session_id
        for _ in range(3000):
            if stand.application.canonical_runtime.sessions[sid].mode == 'safety_stop':
                break
            await asyncio.sleep(.001)
        assert stand.application.canonical_runtime.sessions[sid].safety_severity == 'urgent'


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['normal_abort', 'ordinary_after_fault', 'urgent_after_fault'])
async def test_real_interruption_cannot_restore_revoked_ordinary_dispatch(monkeypatch, boundary):
    async with capture(monkeypatch) as (stand, _):
        app, sid = stand.application, stand.active_session_id
        state = app.canonical_runtime.sessions[sid]
        state.mode = app.sessions.get(sid).current_node = 'bear_dialogue'
        state.active_audio_id, state.playback_lease = 'DIALOGUE_INTRO', 'probe-owned'
        state.audio_status = 'playing'
        app._register_audio_lease(sid, 'DIALOGUE_INTRO', 0, 'probe-playback',
                                  'probe-owned', duration_ms=10000)
        entered, release = asyncio.Event(), asyncio.Event()
        tickets, rendered = [], []

        async def playback(self, audio, owner_current=None, **options):
            rendered.append(audio)
            return PCMPlaybackResult(0, len(audio.samples), True, True)

        monkeypatch.setattr(SoundDevicePlaybackController, '_play_guarded', playback)

        class HeldRecognizer:
            async def transcribe(self, audio, cancelled):
                entered.set()
                await release.wait()
                text = 'Мне трудно дышать.' if boundary == 'urgent_after_fault' else 'Хочу играть'
                return STTResult(text, .99, 0.)

        app.s2s_audio.recognizer = HeldRecognizer()
        _, guard = stand._headless_frame_owner()
        accept = guard.accept_interruption
        def accepted(ticket):
            tickets.append(ticket)
            accept(ticket)
        guard.accept_interruption = accepted
        operation = asyncio.create_task(app.receive_audio_async(sid, (.2,) * 5120 + (0.,) * 9216,
            app.sessions.get(sid).last_sequence + 1, _ingress_guard=guard))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert len(tickets) == 1 and tickets[0].current()
            assert state.active_audio_id is None  # Real SpeechStarted committed interruption.
            stand.native_echo.ready = False
            stand.native_echo.continuation_ready = True
            if boundary != 'normal_abort':
                stand.native_echo.resets += 1
                assert not guard() and tickets[0].current()
            else:
                assert guard() and stand._native_duplex_ready()
            release.set()
            result = await asyncio.wait_for(operation, 3)
            if boundary == 'ordinary_after_fault':
                assert result['reason'] == 'stale_session_generation'
                assert result['outputs'] == [] and not rendered
                assert state.mode == 'bear_dialogue' and state.active_audio_id is None
            elif boundary == 'urgent_after_fault':
                assert state.mode == 'safety_stop' and state.safety_severity == 'urgent'
            else:
                assert result['reason'] != 'stale_session_generation' and rendered
        finally:
            release.set()
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
