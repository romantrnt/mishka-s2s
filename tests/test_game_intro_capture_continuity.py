"""Intro PCM keeps its run owner without becoming an answer to a later question."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import numpy as np
import pytest

from app.foundation.config import Settings
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_game_prompt_capture_continuity import complete, completions, started
from test_headless_capture_discontinuity import Frontend, frames, settled
from test_scene_menu_runtime import Harness


def sync_cursor(h, stand):
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
    stand.device_sequence = max(stand.device_sequence, h.seq)
    stand.adapter._last_received_sequence = stand.device_sequence


@asynccontextmanager
async def intro_capture(text='Я не хочу играть', *, held=False, confidence=.9):
    h = Harness(band='4-5')
    stand = HardwareIntegrationStand(Settings(profile='mock', headless_turn_taking=True),
                                     background_scheduler=False)
    original, worker = stand.application, None
    recognized, results = [], []
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            entered.set()
            if held:
                await release.wait()
            return STTResult(text, confidence, 0.)

    try:
        await h.button(1)
        await h.release(1)
        await h.complete()
        await h.complete()
        await h.button(2)
        await h.release(2)
        engine = h.state.game_engine_state
        index = next(i for i, question in enumerate(engine.deck) if question.id == 'quiz-4-5-12')
        h.state.game_engine_state = replace(engine, challenge_index=index)
        await started(h)
        assert h.state.game_audio_stage == 'starting' and h.state.active_audio_id == 'PHRASE_020'
        stand.application, stand.active_session_id = h.app, h.sid
        stand.hardware_mode, stand.native_echo = 'physical', Frontend()
        sync_cursor(h, stand)
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        h.app.s2s_audio.config = replace(h.app.s2s_audio.config, vad_threshold=.45,
            vad_continue_threshold=.28, vad_silence_ms=550, min_speech_ms=300)
        h.app.s2s_audio.vad, h.app.s2s_audio.recognizer = EnergyVADAdapter(), Recognizer()

        async def updated(_sid, result):
            results.append(result['reason'])

        h.app.audio_update_hook = updated
        worker = asyncio.create_task(stand._headless_audio_worker())
        yield h, stand, recognized, results, entered, release
    finally:
        release.set()
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        stand.native_echo, stand.hardware_mode, stand.application = None, 'simulator', original
        await h.close()
        await stand.aclose()


@asynccontextmanager
async def first_question(h, stand, *, failed=False):
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.render.synthesize

    async def block_first(*args):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await original(*args)

    h.render.synthesize = block_first
    task = asyncio.create_task(complete(h, stand, failed=failed))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        sync_cursor(h, stand)
        assert h.state.active_audio_id == 'GAME_PROMPT' and h.state.audio_status == 'queued'
        yield release, task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        h.render.synthesize = original


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
@pytest.mark.parametrize('queued', [False, True])
@pytest.mark.parametrize('text', ['Я не хочу играть', 'Второй'])
async def test_whole_intro_utterance_keeps_all_pcm_across_first_question(failed, queued, text):
    async with intro_capture(text) as (h, stand, recognized, results, _, _):
        await frames(stand, .0078125, 4)
        ingress = h.app.s2s_audio.ingress.get(h.sid)
        assert ingress is not None, 'physical intro PCM must reach the owned ingress'
        owner = ingress._canonical_private_owner
        assert owner is not None and not owner()  # Intro never authorizes an ordinary answer.
        lock = stand._audio_ingress_locks.setdefault(h.sid, asyncio.Lock())
        if queued:
            await lock.acquire()
            for _ in range(8):
                stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), stand._headless_frame_owner())
            for _ in range(2000):
                if lock._waiters:
                    break
                await asyncio.sleep(.001)
            assert lock._waiters
        try:
            async with first_question(h, stand, failed=failed) as (release, task):
                if not queued:
                    await frames(stand, .375, 8)
                release.set()
                await task
                sync_cursor(h, stand)
                if queued:
                    lock.release()
                    await settled(stand)
                await started(h)
                await complete(h, stand)
                assert not owner()
                await frames(stand, .25, 12)
                await frames(stand, 0., 18)
                await completions(h)
                assert len(recognized) == 1
                expected = np.asarray([.0078125] * 2048 + [.375] * 4096 + [.25] * 6144, dtype='<f4')
                assert np.asarray(recognized[0][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()
                if text == 'Второй':
                    assert not results and h.state.mode == 'game_active'
                    assert h.state.game_engine_state.round == 0
                    await frames(stand, .25, 12)
                    await frames(stand, 0., 18)
                    await completions(h)
                    assert results == ['game_progress'] and len(recognized) == 2
                    assert h.state.game_engine_state.round == 1
                else:
                    assert results == ['game_exited_by_voice'] and h.state.mode == 'game_menu'
        finally:
            if queued and lock.locked():
                lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['callback', 'worker_outer', 'ingress_lock', 'transport_lock', 'direct'])
async def test_real_missing_middle_revokes_intro_until_fresh_measured_quiet(boundary):
    async with intro_capture() as (h, stand, recognized, results, _, _):
        await frames(stand, .0078125, 4)
        owner = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        async with first_question(h, stand) as (release, task):
            guard = stand._headless_frame_owner()
            before = stand._headless_audio_dropped
            lock = (stand._audio_ingress_locks.setdefault(h.sid, asyncio.Lock())
                    if boundary == 'ingress_lock' else stand._transport_lock
                    if boundary == 'transport_lock' else None)
            if lock:
                await lock.acquire()
            try:
                if boundary in {'callback', 'direct'}:
                    stand.native_echo.ready = False
                if boundary == 'direct':
                    result = await stand.inject_pcm((.375,) * 4096, 16000, h.sid,
                        flush_silence=False, wait_for_turn=False, _ingress_guard=guard[1])
                    assert result['reason'] == 'stale_session_generation'
                else:
                    for _ in range(8):
                        stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), guard)
                    if lock:
                        for _ in range(2000):
                            if lock._waiters:
                                break
                            await asyncio.sleep(.001)
                        assert lock._waiters
                    stand.native_echo.ready = False
                    if lock:
                        lock.release()
                    await settled(stand)
            finally:
                if lock and lock.locked():
                    lock.release()
                stand.native_echo.ready = True
            assert stand._headless_audio_dropped > before and not owner.game_capture_current()
            release.set()
            await task
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert not recognized and not results and h.state.mode == 'game_active'
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert len(recognized) == 1 and results == ['game_exited_by_voice']


@pytest.mark.asyncio
@pytest.mark.parametrize('gap', [False, True])
async def test_cold_intro_onset_cannot_become_a_positive_suffix_after_first_question(gap):
    async with intro_capture('Второй') as (h, stand, recognized, results, _, _):
        if gap:
            stand.native_echo.ready = False
        await frames(stand, .125, 4)
        async with first_question(h, stand) as (release, task):
            release.set()
            await task
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
            stand.native_echo.ready = True
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert h.state.game_engine_state.round == 0 and not results
            assert len(recognized) == (0 if gap else 1)
            if not gap:
                assert recognized[0][:8192] == (.125,) * 2048 + (.25,) * 6144
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert h.state.game_engine_state.round == 1 and results == ['game_progress']


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['capture_fault', 'profile', 'new_run', 'gesture', 'handset', 'latest_sequence'])
async def test_held_intro_refusal_keeps_run_lifecycle_and_latest_sequence_fences(boundary):
    async with intro_capture(held=True) as (h, stand, recognized, results, entered, release):
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == 'capture_fault':
            stand.native_echo.resets += 1
        elif boundary == 'profile':
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
        elif boundary in {'new_run', 'gesture'}:
            engine = h.state.game_engine_state
            h.state.game_engine_state = replace(engine, **({'run_id': 'replacement-run'} if boundary == 'new_run'
                else {'seven_gesture_generation': engine.seven_gesture_generation + 1}))
        else:
            sync_cursor(h, stand)
            if boundary == 'handset':
                await h.send('HandsetPlaced')
            else:
                from app.foundation.domain import Event
                h.seq += 1
                await h.app.receive_async(Event('SpeechReceived', h.sid, h.seq, 1., 'uart_audio', {}, 'newer'), 'Второй')
        release.set()
        await completions(h)
        current = h.app.canonical_runtime.sessions.get(h.sid)
        assert len(recognized) == 1 and (current is None or current.mode != 'game_menu')
        assert 'game_exited_by_voice' not in results


@pytest.mark.asyncio
@pytest.mark.parametrize('text,confidence,verified', [
    ('Я не хочу играть', .1, True), ('Я не хочу играть', .9, False),
    ('Он сказал: я не хочу играть', .9, True), ('«Я не хочу играть»', .9, True),
    ('Я хочу играть', .9, True), ('Я не хочу играть, но сначала отвечу', .9, True)])
async def test_run_exception_requires_trusted_verified_whole_refusal(text, confidence, verified):
    async with intro_capture(text, confidence=confidence) as (h, stand, recognized, results, _, _):
        if not verified:
            from app.foundation.input_safety import InputSafetyDecision
            async def unverified(*args, **kwargs):
                return InputSafetyDecision('none', 'synthetic_unverified', False)
            h.app.safety_classifier.classify = unverified
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await completions(h)
        assert len(recognized) == 1 and h.state.mode == 'game_active'
        assert 'game_exited_by_voice' not in results


@pytest.mark.asyncio
@pytest.mark.parametrize('origin,held_at', [('physical', 'stt'), ('physical', 'safety'),
                                         ('upload', 'safety'), ('question_upload', 'safety')])
async def test_new_finished_collection_permanently_revokes_older_intro_exit(origin, held_at):
    async with intro_capture(held=held_at == 'stt') as (h, stand, _, results, entered, release_stt):
        if origin == 'question_upload':
            await complete(h, stand)
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
        safety_entered, release_safety = asyncio.Event(), asyncio.Event()
        original = h.app.safety_classifier.classify
        async def classify(*args, **kwargs):
            safety_entered.set()
            await release_safety.wait()
            return await original(*args, **kwargs)
        if held_at == 'safety':
            h.app.safety_classifier.classify = classify
        try:
            if origin == 'physical':
                await frames(stand, .25, 12)
                await frames(stand, 0., 18)
            else:
                result = await stand.inject_pcm((.25,) * 6144, 16000, h.sid,
                    wait_for_turn=False, _ingress_guard=stand._audio_owner_guard(h.sid))
                assert result['reason'] == 'audio_processing'
            await asyncio.wait_for((entered if held_at == 'stt' else safety_entered).wait(), 2)
            epoch = stand._audio_collection_epochs.get(h.sid, 0)
            await stand.inject_pcm((0.,) * 256, 16000, h.sid, flush_silence=False,
                wait_for_turn=False, _finished_upload=True)
            assert stand._audio_collection_epochs[h.sid] == epoch + 1
            release_safety.set()
            release_stt.set()
            await completions(h)
            assert h.state.mode == 'game_active' and 'game_exited_by_voice' not in results
        finally:
            release_safety.set()


@pytest.mark.asyncio
async def test_own_finished_file_stt_survives_its_normal_collection_release():
    async with intro_capture(held=True) as (h, stand, recognized, results, entered, release):
        result = await stand.inject_pcm((.25,) * 6144, 16000, h.sid,
            wait_for_turn=False, _ingress_guard=stand._audio_owner_guard(h.sid))
        assert result['reason'] == 'audio_processing' and h.sid not in stand._audio_collection_leases
        await asyncio.wait_for(entered.wait(), 2)
        release.set()
        await completions(h)
        assert len(recognized) == 1 and results == ['game_exited_by_voice']


@pytest.mark.asyncio
async def test_completed_intro_urgent_disclosure_survives_a_true_capture_fault():
    async with intro_capture('Мне трудно дышать', held=True) as (h, stand, _, results, entered, release):
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2)
        stand.native_echo.resets += 1
        release.set()
        await completions(h)
        assert h.state.mode == 'safety_stop' and h.state.safety_severity == 'urgent'
        assert results == ['urgent_safety']


@pytest.mark.asyncio
async def test_newer_uart_speech_during_held_safety_still_revokes_the_old_exit():
    async with intro_capture() as (h, stand, _, results, _, _):
        entered, release = asyncio.Event(), asyncio.Event()
        original = h.app.safety_classifier.classify
        async def classify(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)
        h.app.safety_classifier.classify = classify
        try:
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await asyncio.wait_for(entered.wait(), 2)
            from app.foundation.domain import Event
            sync_cursor(h, stand)
            h.seq += 1
            await h.app.receive_async(Event('SpeechReceived', h.sid, h.seq, 1., 'uart_audio', {}, 'newer'), 'Второй')
            release.set()
            await completions(h)
            assert h.state.mode == 'game_active' and 'game_exited_by_voice' not in results
        finally:
            release.set()


@pytest.mark.asyncio
async def test_active_finished_file_lease_protects_game_buffer_from_gap_mutation():
    async with intro_capture() as (h, stand, _, _, _, _):
        await frames(stand, .0078125, 4)
        ingress = h.app.s2s_audio.ingress[h.sid]
        before = tuple(ingress._pre_roll), stand._headless_audio_dropped
        stand._audio_collection_leases[h.sid] = {'ingress': ingress, 'task': asyncio.current_task()}
        try:
            stand.native_echo.ready = False
            await frames(stand, .375, 8)
            assert (tuple(ingress._pre_roll), stand._headless_audio_dropped) == before
        finally:
            stand._audio_collection_leases.pop(h.sid)
            stand.native_echo.ready = True


@pytest.mark.asyncio
async def test_live_intro_buffer_keeps_exclusive_ownership_against_a_finished_upload():
    async with intro_capture() as (h, stand, _, _, _, _):
        await frames(stand, .125, 12)
        ingress = h.app.s2s_audio.ingress[h.sid]
        assert ingress.active and not ingress._canonical_private_owner()
        assert ingress._canonical_private_owner.game_capture_current()
        before = tuple(ingress.buffer._samples), stand._audio_collection_epochs.get(h.sid, 0)
        result = await stand.inject_pcm((0.,) * 256, 16000, h.sid, flush_silence=False,
            wait_for_turn=False, _finished_upload=True)
        assert result['reason'] == 'audio_capture_busy'
        assert (tuple(ingress.buffer._samples), stand._audio_collection_epochs.get(h.sid, 0)) == before
        assert ingress.active


@pytest.mark.asyncio
async def test_intro_owner_requires_native_protection_even_after_question_finishes():
    async with intro_capture('Второй') as (h, stand, recognized, results, _, _):
        await frames(stand, .0078125, 4)
        async with first_question(h, stand) as (release, task):
            release.set()
            await task
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
            stand.native_echo.ready = False
            await frames(stand, .375, 8)
            stand.native_echo.ready = True
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert not recognized and not results and h.state.game_engine_state.round == 0
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            assert len(recognized) == 1 and results == ['game_progress']


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['current', 'old_intro', 'epoch', 'disconnect'])
async def test_actual_remote_wrapper_preserves_frozen_game_authority(boundary):
    from fastapi import FastAPI
    from app.foundation.remote_devices import install_remote_devices
    text = 'Второй' if boundary == 'old_intro' else 'Я не хочу играть'
    async with intro_capture(text, held=boundary in {'epoch', 'disconnect'}) as (
            h, stand, recognized, results, entered, release_stt):
        stand.hardware_mode = 'simulator'
        remote = install_remote_devices(FastAPI(), stand, admits_users=lambda: True)
        original_guard = stand._audio_owner_guard(h.sid)
        if boundary == 'old_intro':
            await complete(h, stand)
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
        result = await stand.inject_pcm((.25,) * 6144, 16000, h.sid,
            wait_for_turn=boundary not in {'epoch', 'disconnect'}, _ingress_guard=original_guard)
        if boundary in {'epoch', 'disconnect'}:
            await asyncio.wait_for(entered.wait(), 2)
            if boundary == 'epoch':
                remote.epoch += 1
            else:
                remote.connected = False
            release_stt.set()
            await completions(h)
        assert len(recognized) == 1
        if boundary == 'current':
            assert result['reason'] == 'game_exited_by_voice' and h.state.mode == 'game_menu'
        else:
            assert h.state.mode == 'game_active' and 'game_exited_by_voice' not in results
            if boundary == 'old_intro':
                assert result['reason'] == 'stale_session_generation' and h.state.game_engine_state.round == 0


@pytest.mark.asyncio
async def test_actual_browser_revoked_intro_finishes_stale_and_fresh_answer_recovers(monkeypatch):
    import base64
    import struct
    import app.foundation.stand as stand_module
    from test_browser_capture_lifecycle import Socket, until

    async with intro_capture('Второй') as (h, stand, recognized, results, _, _):
        stand.hardware_mode = 'simulator'
        stand.settings = replace(stand.settings, stand_access_token='capture-lifecycle-test')
        monkeypatch.setattr(stand_module, 'HardwareIntegrationStand', lambda *args, **kwargs: stand)
        api = stand_module.create_stand_app(stand.settings)
        api.state.lifecycle.admits_users = lambda: True
        endpoint = next(route.endpoint for route in api.routes if route.path == '/stand/ws')
        socket = Socket()
        task = asyncio.create_task(endpoint(socket))
        completed = 0
        original = stand.inject_pcm

        async def observe(*args, **kwargs):
            nonlocal completed
            result = await original(*args, **kwargs)
            completed += 1
            return result

        stand.inject_pcm = observe

        async def feed(value, count):
            target = completed + count
            frame = base64.b64encode(struct.pack('<2048f', *([value] * 2048))).decode()
            for _ in range(count):
                socket.messages.put_nowait({'type': 'audio_pcm', 'session_id': h.sid,
                    'sample_rate': 16000, 'data_b64': frame})
            await until(lambda: completed >= target)
            await asyncio.sleep(0)

        try:
            await until(lambda: bool(socket.sent))
            await feed(.125, 3)
            ingress = h.app.s2s_audio.ingress[h.sid]
            owner = ingress._canonical_private_owner
            assert ingress.active and len(ingress.buffer._samples) == 6144
            engine = h.state.game_engine_state
            h.state.game_engine_state = replace(engine,
                seven_gesture_generation=engine.seven_gesture_generation + 1)
            assert not owner.game_capture_current()
            await feed(0., 5)
            await completions(h)
            assert not ingress.active, 'continuous stale PCM must reach its bounded quiet endpoint'
            assert len(recognized) == 1 and recognized[0][:6144] == (.125,) * 6144
            assert not results and h.state.game_engine_state.round == 0
            await complete(h, stand)
            sync_cursor(h, stand)
            await started(h)
            await complete(h, stand)
            await feed(.25, 3)
            await feed(0., 5)
            await completions(h)
            assert len(recognized) == 2 and recognized[1][:6144] == (.25,) * 6144
            assert results == ['game_progress'] and h.state.game_engine_state.round == 1
        finally:
            socket.messages.put_nowait(None)
            await asyncio.wait_for(task, 3)
            stand.inject_pcm = original
