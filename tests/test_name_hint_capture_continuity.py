"""Owned name hints retain continuous native PCM; no device/ASR accuracy claim."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import numpy as np
import pytest

from app.foundation.config import Settings
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_child_button_access import ChildHarness
from test_headless_capture_discontinuity import Frontend, frames, settled


async def playback_started(h):
    lease = h.app._active_audio[h.sid]
    await h.send('AudioStarted', {'response_id': lease['content_id'],
        **{key: lease[key] for key in ('token', 'generation', 'playback_id', 'playback_lease')}})
    assert h.state.audio_status == 'playing'


@asynccontextmanager
async def name_capture(*, ready=True, worker=True, hint=True):
    h = ChildHarness()
    stand = HardwareIntegrationStand(Settings(profile='mock', headless_turn_taking=True),
                                     background_scheduler=False)
    original = stand.application
    task = None
    recognized = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            return STTResult('', .99, 0.)

    try:
        await h.name(hint=hint)  # Actual greeting and recorded question lifecycle.
        await playback_started(h)
        assert h.state.active_audio_id == ('NAME_BUTTON_HINT' if hint else 'PHRASE_099') and h.state.audio_open
        assert h.app.sessions.get(h.sid).current_node == ('exhibition_name_capture' if hint else 'exhibition_name_question')
        stand.application = h.app
        stand.active_session_id = h.sid
        stand.device_sequence = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        stand.adapter._last_received_sequence = stand.device_sequence
        stand.hardware_mode = 'physical'
        stand.native_echo = Frontend()
        stand.native_echo.ready = ready
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        h.app.s2s_audio.config = replace(h.app.s2s_audio.config, vad_threshold=.45,
            vad_continue_threshold=.28, vad_silence_ms=550, min_speech_ms=300)
        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()
        if worker:
            task = asyncio.create_task(stand._headless_audio_worker())
        yield h, stand, recognized
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        stand.native_echo = None
        stand.hardware_mode = 'simulator'
        stand.application = original
        await h.close()
        await stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['interrupt', 'unrelated_overlap', 'complete', 'queued_completion'])
async def test_native_hint_keeps_exact_answer_prefix_across_owned_terminal(boundary):
    async with name_capture(worker=boundary != 'queued_completion') as (h, stand, recognized):
        owner = stand._headless_frame_owner()
        assert stand._headless_audio_accepting() and owner[1]()
        overlap = boundary in {'interrupt', 'unrelated_overlap'}
        prefix_frames = 10 if overlap else 4
        hint_lease = dict(h.app._active_audio[h.sid])
        if overlap:
            # Raw VAD is deliberately background-only in EXPO. Interrupt the
            # owned hint via a verified decoded self-introduction instead.
            class NameRecognizer:
                async def transcribe(self, audio, cancelled):
                    recognized.append(audio.samples)
                    transcript = 'Меня зовут Рома' if boundary == 'interrupt' else 'Нажми любую кнопку'
                    return STTResult(transcript, .94, 0.)
            h.app.s2s_audio.recognizer = NameRecognizer()
        # A settled headless ingress queue is NOT the recognition receipt:
        # inject_pcm(wait_for_turn=False) owns a separately scheduled decoder
        # and recognizer. Hold that actual provider until the test observes
        # the admitted canonical completion without depending on CPU speed.
        entered, release = asyncio.Event(), asyncio.Event()
        recognizer = h.app.s2s_audio.recognizer
        original_transcribe = recognizer.transcribe

        async def hold_provider(audio, cancelled):
            assert not cancelled()
            entered.set()
            await release.wait()
            assert not cancelled()
            return await original_transcribe(audio, cancelled)

        recognizer.transcribe = hold_provider
        if boundary == 'queued_completion':
            for _ in range(prefix_frames):
                stand._enqueue_headless_audio_frame(np.full(512, .125, np.float32), owner)
        else:
            await frames(stand, .125, prefix_frames)
        if overlap:
            assert h.state.active_audio_id == 'NAME_BUTTON_HINT'
            assert h.state.playback_lease == hint_lease['playback_lease']
            assert owner[1]() and not recognized
            assert h.state.display_name is None and h.state.pending_name is None
        else:
            await h.complete()
            assert h.state.substate == 'exhibition_name_hint_finished' and owner[1]()
        worker = None
        try:
            if boundary == 'queued_completion':
                # ChildHarness injects callbacks directly, outside the UART cursor.
                stand.device_sequence = max(stand.device_sequence, h.app.sessions.get(h.sid).last_sequence)
                stand.adapter._last_received_sequence = stand.device_sequence
                worker = asyncio.create_task(stand._headless_audio_worker())
                await settled(stand)
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            canonical_owner, = h.app._audio_completions[h.sid]
            await asyncio.wait_for(entered.wait(), 5.)
            assert not recognized and not canonical_owner.done()
            assert h.sid in h.app.s2s_audio.pending_tasks
            assert len(h.app.s2s_audio._recognizer_jobs) == 1
            release.set()
            # Observing the exact admitted task leaves actual ASR deadlines
            # untouched and never cancels its owner at a fixture watchdog.
            done, _ = await asyncio.wait({canonical_owner}, timeout=5.)
            assert canonical_owner in done, 'admitted native name completion did not settle'
            await canonical_owner
            assert len(recognized) == 1
            expected = np.asarray([.125] * (prefix_frames * 512) + [.25] * 6144, dtype='<f4')
            actual = np.asarray(recognized[0][:len(expected)], dtype='<f4')
            assert actual.tobytes() == expected.tobytes()
            if boundary == 'interrupt':
                from test_name_initial_quiet import cursor, drain
                await drain(h)
                cursor(h, stand)
                assert h.state.display_name == 'Рома' and h.state.pending_name is None
                assert h.state.mode == 'exhibition_age_prompt'
                assert h.state.active_audio_id == 'PHRASE_108'
                assert h.state.playback_lease != hint_lease['playback_lease']
                assert h.state.dialogue_memory.bounded_turns == [{'kind': 'name', 'value': 'Рома'}]
                version = h.state.state_version
                await h.send('AudioCompleted', {'response_id': 'NAME_BUTTON_HINT', **{
                    key: hint_lease[key] for key in ('token', 'generation', 'playback_id', 'playback_lease')}})
                assert h.state.state_version == version and h.state.active_audio_id == 'PHRASE_108'
            elif boundary == 'unrelated_overlap':
                from test_name_initial_quiet import drain
                await drain(h)
                assert h.state.display_name is None and h.state.pending_name is None
                assert not h.state.dialogue_memory.bounded_turns
                assert h.state.active_audio_id == 'NAME_BUTTON_HINT'
                assert h.state.playback_lease == hint_lease['playback_lease']
            else:
                assert h.state.display_name is None and h.state.pending_name is None
        finally:
            release.set()
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_natural_hint_completion_handoff_precedes_observation_and_cancels_timeout_once():
    async with name_capture() as (h, stand, _):
        owner = stand._headless_frame_owner()[1]
        lease = h.app._active_audio[h.sid]
        payload = {'response_id': lease['content_id'], **{key: lease[key]
            for key in ('token', 'generation', 'playback_id', 'playback_lease')}}
        timeout = h.app._audio_timeout_tasks[h.sid]
        observations = []

        def observe(snapshot, event):
            if event.event_type == 'AudioCompleted':
                observations.append((owner(), h.sid in h.app._active_audio,
                                     h.sid in h.app._audio_timeout_tasks, lease['status']))

        h.app.technical_state_observer = observe
        await h.complete()
        await asyncio.sleep(0)
        assert observations == [(True, False, False, 'finished')]
        assert timeout.done() and timeout.cancelled()
        version = h.state.state_version
        await h.send('AudioCompleted', payload)
        assert h.state.state_version == version and owner()
        assert observations == [(True, False, False, 'finished')]


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['failed', 'button', 'profile', 'reset', 'handset', 'stale_callback',
                                 'replacement_hint', 'retry'])
async def test_hint_prefix_owner_never_revives_after_an_unrelated_terminal(fault):
    async with name_capture() as (h, stand, _):
        owner = stand._headless_frame_owner()[1]
        assert owner()
        await frames(stand, .125, 4)
        origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        lease = h.app._active_audio[h.sid]
        if fault == 'failed':
            await h.complete(failed=True)
        elif fault == 'button':
            await h.button(2)
        elif fault == 'profile':
            # Same state/lease/version still cannot cross profile ownership.
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            await h.complete()
        elif fault == 'reset':
            stand.native_echo.resets += 1
            await h.complete()
        elif fault == 'handset':
            await h.send('HandsetPlaced')
            await h.name()
            await h.complete()
        elif fault in {'replacement_hint', 'retry'}:
            await h.send('SpeechReceived', text='Меня зо' if fault == 'replacement_hint' else 'не уверен')
            assert not owner() and not origin()
            assert h.state.active_audio_id == ('NAME_BUTTON_HINT' if fault == 'replacement_hint' else 'PHRASE_074')
            assert h.state.playback_lease != lease['playback_lease']
            await h.complete()
        else:
            await h.send('AudioCompleted', {'response_id': 'NAME_BUTTON_HINT',
                'token': lease['token'], 'generation': lease['generation'],
                'playback_id': lease['playback_id'], 'playback_lease': 'stale'})
            assert owner() and origin()
            assert h.state.active_audio_id == 'NAME_BUTTON_HINT'
            assert not hasattr(h.state, '_name_hint_completed')
            await h.complete(failed=True)
        assert not owner() and not origin()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['interrupt', 'complete'])
async def test_question_prefix_survives_hint_synthesis_registration_and_terminal(terminal):
    async with name_capture(hint=False) as (h, stand, recognized):
        owner = stand._headless_frame_owner()[1]
        assert owner()
        await frames(stand, .125, 4)
        origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        h.render.entered.clear()
        if terminal == 'interrupt':
            await frames(stand, .1875, 4)
        await h.complete()
        assert owner() and origin() and stand._headless_audio_accepting()
        if terminal == 'complete':
            await frames(stand, .1875, 4)
        # The child's voice occupies the due instant. Do not start a hint
        # while it is being captured, much less wait for its synthesis.
        h.clock[0] += 5.01
        await h.app.flush_dialogue_hints()
        assert not h.render.entered.is_set() and h.sid not in h.app._active_audio
        assert h.state.active_audio_id is None and owner() and origin()
        await frames(stand, .25, 4)
        await frames(stand, 0., 18)
        assert len(recognized) == 1
        expected = np.asarray([.125] * 2048 + [.1875] * 2048 + [.25] * 2048, dtype='<f4')
        assert np.asarray(recognized[0][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
async def test_hint_aec_gap_still_quarantines_the_incomplete_answer():
    async with name_capture() as (h, stand, recognized):
        await frames(stand, .125, 4)
        old = stand._headless_frame_owner()[1]
        stand.native_echo.resets += 1
        await h.complete()
        assert not old()
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        assert not recognized and not stand._headless_capture_state['hold']
        await frames(stand, .375, 10)
        await frames(stand, 0., 18)
        assert len(recognized) == 1 and recognized[0][:5120] == (.375,) * 5120


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['button', 'handset', 'profile'])
async def test_completed_name_attempt_cannot_adopt_a_delayed_asr_result(terminal):
    async with name_capture(hint=False) as (h, stand, _):
        entered, release = asyncio.Event(), asyncio.Event()

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                entered.set()
                await release.wait()
                return STTResult('Меня зовут Рома', .99, 0.)

        h.app.s2s_audio.recognizer = Recognizer()
        await frames(stand, .125, 4)
        origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        await h.complete()
        assert h.state.active_audio_id is None and h.state.mode == 'exhibition_name_capture'
        assert origin()
        try:
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await asyncio.wait_for(entered.wait(), 2)
            if terminal == 'button':
                await h.button(2)
            elif terminal == 'handset':
                await h.send('HandsetPlaced')
            else:
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            assert not origin()
            release.set()
            await asyncio.gather(*h.app._audio_completions.get(h.sid, ()), return_exceptions=True)
            state = h.app.canonical_runtime.sessions.get(h.sid)
            if terminal == 'handset':
                assert state is None
            else:
                assert state.display_name is None and state.pending_name is None
                assert not state.onboarding_name_collected
        finally:
            release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['failed', 'button', 'handset'])
async def test_question_failure_or_navigation_cannot_use_the_natural_completion_handoff(terminal):
    async with name_capture(hint=False) as (h, stand, _):
        await frames(stand, .125, 4)
        ingress = h.app.s2s_audio.ingress[h.sid]
        origin = ingress._canonical_private_owner
        state = h.state
        lease = h.app._active_audio[h.sid]
        await h.send('AudioCompleted', {'response_id': 'PHRASE_099',
            **{key: lease[key] for key in ('token', 'generation', 'playback_id')}, 'playback_lease': 'stale'})
        assert origin() and h.app.s2s_audio.ingress[h.sid] is ingress
        assert tuple(ingress.buffer._samples) == (.125,) * 2048
        if terminal == 'failed':
            await h.complete(failed=True)
        elif terminal == 'button':
            await h.button(2)
        else:
            await h.send('HandsetPlaced')
        assert not origin() and not hasattr(state, '_name_question_completed')
        if terminal != 'failed':
            assert h.app.s2s_audio.ingress.get(h.sid) is not ingress


@pytest.mark.asyncio
async def test_non_aec_and_other_owned_onboarding_prompts_stay_closed():
    async with name_capture(ready=False) as (h, stand, _):
        old = stand._headless_frame_owner()[1]
        assert not stand._headless_audio_accepting() and not old()
        await h.complete()
        assert stand._headless_audio_accepting() and not old()
    async with name_capture() as (h, stand, _):
        stand.hardware_mode = 'simulator'
        assert not stand._duplex_audio_accepting()  # Existing browser/logical policy.
        stand.hardware_mode = 'physical'
        await h.complete()
        await h.send('SpeechReceived', text='Кажется, Рома')
        assert h.state.active_audio_id == 'NAME_CONFIRMATION'
        assert not stand._headless_audio_accepting() and not stand._headless_frame_owner()[1]()
