"""Only a fresh post-endpoint age attempt may cross its owned retry prompt."""
import asyncio
from contextlib import asynccontextmanager, contextmanager

import numpy as np
import pytest

from app.foundation.s2s import STTResult
from test_game_prompt_capture_continuity import complete, completions, started
from test_headless_capture_discontinuity import frames, settled
from test_name_hint_capture_continuity import name_capture


@asynccontextmanager
async def age_capture(*texts, held=(0,)):
    texts = texts or ('не уверен', 'Мне шесть годиков')
    async with name_capture() as (h, stand, _):
        await complete(h, stand)
        h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        await h.button(7)
        await h.release(7)
        await complete(h, stand)
        assert h.state.mode == 'exhibition_age_selection' and h.state.age_years is None
        entered = [asyncio.Event() for _ in texts]
        release = [asyncio.Event() for _ in texts]
        recognized, results = [], []

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                index = len(recognized)
                recognized.append(audio.samples)
                entered[index].set()
                if index in held:
                    await release[index].wait()
                return STTResult(texts[index], .558, 0.)

        async def updated(_sid, result):
            results.append(result['reason'])

        h.app.s2s_audio.recognizer = Recognizer()
        h.app.audio_update_hook = updated
        try:
            yield h, stand, recognized, results, entered, release
        finally:
            for event in release:
                event.set()
            await completions(h)


async def rejected_attempt(h, stand, entered, release, *, prefix=.0078125):
    await frames(stand, .25, 12)
    ingress = h.app.s2s_audio.ingress[h.sid]
    rejected_owner = ingress._canonical_private_owner
    await frames(stand, 0., 18)
    await asyncio.wait_for(entered[0].wait(), 2)
    assert not ingress.active and ingress._canonical_private_owner is None
    assert ingress.speech_confirmations == 1
    fresh_owner = None
    if prefix is not None:
        await frames(stand, prefix, 4)
        fresh_owner = ingress._canonical_private_owner
        assert fresh_owner is not rejected_owner and fresh_owner()
        assert ingress.speech_confirmations == 1
    release[0].set()
    await completions(h)
    assert h.state.active_audio_id == 'PHRASE_075'
    assert not rejected_owner()
    return ingress, rejected_owner, fresh_owner


async def finish_age(h, stand):
    await frames(stand, .25, 12)
    await frames(stand, 0., 18)
    await completions(h)


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', [None, 0., .0078125, .125])
async def test_fresh_age_prefix_survives_exact_retry_but_rejected_answer_never_revives(prefix):
    async with age_capture() as (h, stand, recognized, results, entered, release):
        _, rejected_owner, fresh_owner = await rejected_attempt(h, stand, entered, release, prefix=prefix)
        await complete(h, stand)
        assert not rejected_owner()
        if fresh_owner:
            assert fresh_owner()
        await finish_age(h, stand)
        assert results == ['exhibition_age_unrecognized', 'exhibition_age_selected']
        assert h.state.age_years == 6 and len(recognized) == 2
        expected = np.asarray(([prefix] * 2048 if prefix is not None else []) + [.25] * 6144, dtype='<f4')
        assert np.asarray(recognized[1][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['stale_callback', 'duplicate', 'failed', 'replacement',
                                    'profile', 'capture_gap', 'new_ingress', 'new_question', 'hangup', 'new_visit'])
async def test_retry_receipt_requires_its_exact_attempt_and_natural_terminal(boundary):
    async with age_capture() as (h, stand, _, results, entered, release):
        _, rejected_owner, fresh_owner = await rejected_attempt(h, stand, entered, release)
        lease = dict(h.app._active_audio[h.sid])
        if boundary == 'stale_callback':
            await h.send('AudioCompleted', {'response_id': 'PHRASE_075',
                **{key: lease[key] for key in ('token', 'generation', 'playback_id')},
                'playback_lease': 'stale'})
            assert fresh_owner() and not rejected_owner()  # The current retry still owns every incoming frame.
            await complete(h, stand)
            assert fresh_owner() and not rejected_owner()
            await finish_age(h, stand)
            assert h.state.age_years == 6
            return
        if boundary == 'replacement':
            h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
            await h.send('SpeechReceived', text='не уверен')
            assert h.state.playback_lease != lease['playback_lease']
        elif boundary == 'profile':
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
        elif boundary == 'capture_gap':
            stand.native_echo.resets += 1
        elif boundary == 'new_ingress':
            h.app.s2s_audio.close_capture(h.sid)
        elif boundary == 'new_question':
            await h.app.session_action(h.sid, 'skip_interview', ownership_guard=lambda: True)
            assert h.state.mode != 'exhibition_age_selection'
            assert not fresh_owner() and not rejected_owner()
            return
        elif boundary in {'hangup', 'new_visit'}:
            h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
            await h.send('HandsetPlaced')
            if boundary == 'new_visit':
                await h.name()
            assert not fresh_owner() and not rejected_owner()
            return
        await complete(h, stand, failed=boundary == 'failed')
        assert not rejected_owner()
        if boundary == 'duplicate':
            assert fresh_owner()
            await h.send('AudioCompleted', {**lease, 'response_id': 'PHRASE_075'})
            assert fresh_owner() and not rejected_owner()
            await finish_age(h, stand)
            assert h.state.age_years == 6
        else:
            assert not fresh_owner()
            assert h.state.age_years is None
            assert results == ['exhibition_age_unrecognized']


@pytest.mark.asyncio
async def test_second_retry_only_carries_its_own_new_post_endpoint_attempt():
    async with age_capture('не уверен', 'не уверен', 'Мне шесть годиков', held=(0, 1)) as (
            h, stand, recognized, results, entered, release):
        ingress, rejected_owner, second_owner = await rejected_attempt(h, stand, entered, release)
        await complete(h, stand)
        assert second_owner() and not rejected_owner()
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered[1].wait(), 2)
        assert ingress.speech_confirmations == 2 and ingress._canonical_private_owner is None
        await frames(stand, .0078125, 4)
        third_owner = ingress._canonical_private_owner
        assert third_owner is not second_owner
        release[1].set()
        await completions(h)
        assert h.state.active_audio_id == 'PHRASE_075'
        await complete(h, stand)
        assert third_owner() and not second_owner() and not rejected_owner()
        await finish_age(h, stand)
        assert h.state.age_years == 6 and len(recognized) == 3
        assert results == ['exhibition_age_unrecognized', 'exhibition_age_button_hint', 'exhibition_age_selected']


@pytest.mark.asyncio
async def test_private_receipt_never_clones_or_publishes_the_ingress_provider(monkeypatch):
    async with age_capture() as (h, stand, _, _, entered, release):
        ingress, rejected_owner, fresh_owner = await rejected_attempt(h, stand, entered, release)

        def forbidden(self, memo):
            raise AssertionError('canonical rollback must not copy a VAD/provider')

        monkeypatch.setattr(type(ingress), '__deepcopy__', forbidden, raising=False)
        await complete(h, stand)
        assert fresh_owner() and not rejected_owner()
        assert h.state._age_retry_completed[0]() is ingress
        assert not any('age_retry' in key for key in h.state.snapshot())
        await finish_age(h, stand)
        assert h.state.age_years == 6


@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected', [('Мне шесть годиков', 'exhibition_age_selection'),
                                        ('Мне трудно дышать', 'safety_stop')])
async def test_complete_new_attempt_retains_urgent_authority_after_a_true_capture_gap(text, expected):
    async with age_capture('не уверен', text, held=(0, 1)) as (h, stand, _, results, entered, release):
        await rejected_attempt(h, stand, entered, release)
        await complete(h, stand)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered[1].wait(), 2)
        stand.native_echo.resets += 1
        release[1].set()
        await completions(h)
        assert h.state.mode == expected and h.state.age_years is None
        assert results == (['exhibition_age_unrecognized', 'urgent_safety']
                           if expected == 'safety_stop' else ['exhibition_age_unrecognized'])


@pytest.mark.asyncio
async def test_retry_retains_every_incoming_middle_sample_before_natural_completion():
    async with age_capture() as (h, stand, recognized, results, entered, release):
        _, rejected_owner, fresh_owner = await rejected_attempt(h, stand, entered, release)
        await frames(stand, .375, 8)
        await complete(h, stand)
        await finish_age(h, stand)
        assert not rejected_owner()
        assert results == ['exhibition_age_unrecognized', 'exhibition_age_selected']
        expected = np.asarray([.0078125] * 2048 + [.375] * 4096 + [.25] * 6144, dtype='<f4')
        assert np.asarray(recognized[1][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
async def test_real_quiet_during_retry_ends_a_short_prefix_before_the_next_answer():
    async with age_capture() as (h, stand, recognized, _, entered, release):
        await rejected_attempt(h, stand, entered, release, prefix=.125)
        await frames(stand, 0., 18)
        ingress = h.app.s2s_audio.ingress[h.sid]
        assert not ingress.active and not ingress.buffer._samples
        await complete(h, stand)
        await finish_age(h, stand)
        assert len(recognized) == 2
        assert .125 not in recognized[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('queued_at', ['before_registration', 'before_completion', 'interruption'])
async def test_retry_queued_frames_keep_the_same_complete_pcm_owner(queued_at):
    async with age_capture() as (h, stand, recognized, results, entered, release):
        observations = []
        if queued_at == 'before_registration':
            def observe(snapshot, event):
                if event.event_type == 'SpeechReceived' and snapshot.get('active_audio_id') == 'PHRASE_075':
                    observations.append(h.sid not in h.app._active_audio)
                    owner = stand._headless_frame_owner()
                    for _ in range(8):
                        stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), owner)
            h.app.technical_state_observer = observe
        _, rejected, fresh = await rejected_attempt(h, stand, entered, release)
        if queued_at == 'before_registration':
            await settled(stand)
            assert observations == [True]
            await complete(h, stand)
        elif queued_at == 'before_completion':
            lock = stand._audio_ingress_locks.setdefault(h.sid, asyncio.Lock())
            await lock.acquire()
            try:
                owner = stand._headless_frame_owner()
                for _ in range(8):
                    stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), owner)
                await complete(h, stand)
            finally:
                lock.release()
            await settled(stand)
        else:
            h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
            await started(h)
            await frames(stand, .375, 12)
            # Expo protects onboarding prompts from noisy SpeechStarted.
            assert h.state.active_audio_id == "PHRASE_075"
            assert fresh() and not rejected()
            await complete(h, stand)
        await finish_age(h, stand)
        assert results == ['exhibition_age_unrecognized', 'exhibition_age_selected']
        expected = np.asarray([.0078125] * 2048 + [.375] * (6144 if queued_at == 'interruption' else 4096)
                              + [.25] * 6144, dtype='<f4')
        assert np.asarray(recognized[1][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
async def test_full_answer_waiting_for_safety_survives_its_exact_retry_completion():
    async with age_capture() as (h, stand, _, results, entered, release):
        await rejected_attempt(h, stand, entered, release)
        safety_entered, safety_release = asyncio.Event(), asyncio.Event()
        original = h.app.safety_classifier.classify

        async def classify(text, **kwargs):
            safety_entered.set()
            await safety_release.wait()
            return await original(text, **kwargs)

        h.app.safety_classifier.classify = classify
        try:
            await frames(stand, .375, 12)
            await frames(stand, 0., 18)
            await asyncio.wait_for(safety_entered.wait(), 2)
            assert h.state.active_audio_id == 'PHRASE_075'
            await complete(h, stand)
            safety_release.set()
            await completions(h)
            assert h.state.age_years == 6
            assert results == ['exhibition_age_unrecognized', 'exhibition_age_selected']
        finally:
            safety_release.set()


@pytest.mark.asyncio
async def test_gated_retry_frames_permanently_revoke_and_quarantine_the_incomplete_attempt():
    async with age_capture() as (h, stand, recognized, results, entered, release):
        _, rejected, fresh = await rejected_attempt(h, stand, entered, release)
        stand.native_echo.ready = False  # A readiness gap need not increment frontend resets.
        await frames(stand, .375, 8)
        stand.native_echo.ready = True
        await complete(h, stand)
        assert not fresh() and not rejected()
        await finish_age(h, stand)
        assert len(recognized) == 1 and h.state.age_years is None
        assert results == ['exhibition_age_unrecognized']
        await finish_age(h, stand)  # A genuinely fresh utterance after measured quiet.
        assert h.state.age_years == 6 and len(recognized) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['worker_outer', 'worker_locked', 'transport_locked',
                                    'transport_error', 'dispatch_exception', 'application_runtime'])
async def test_queued_retry_frame_loss_cannot_revive_after_readiness_recovers(boundary):
    async with age_capture() as (h, stand, recognized, results, entered, release):
        _, rejected, fresh = await rejected_attempt(h, stand, entered, release)
        before = stand._headless_audio_dropped
        original = stand.inject_pcm
        runtime_work = h.app._runtime_work
        lock = (stand._audio_ingress_locks.setdefault(h.sid, asyncio.Lock())
                if boundary == 'worker_locked' else stand._transport_lock
                if boundary == 'transport_locked' else None)
        if lock is not None:
            await lock.acquire()
        if boundary in {'transport_error', 'dispatch_exception'}:
            async def fail(*args, **kwargs):
                if boundary == 'dispatch_exception':
                    raise RuntimeError('synthetic dispatch failure')
                return {'error': {'code': 'internal_error'}}
            stand.inject_pcm = fail
        if boundary == 'application_runtime':
            @contextmanager
            def unavailable(**kwargs):
                yield False
            h.app._runtime_work = unavailable
        try:
            owner = stand._headless_frame_owner()
            for _ in range(8):
                stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), owner)
            if lock is not None:
                for _ in range(2000):
                    if lock._waiters:
                        break
                    await asyncio.sleep(.001)
                assert lock._waiters, 'the real worker must reach the selected await boundary'
            if boundary not in {'transport_error', 'dispatch_exception', 'application_runtime'}:
                stand.native_echo.ready = False
            if lock is not None:
                lock.release()
            await settled(stand)
        finally:
            if lock is not None and lock.locked():
                lock.release()
            stand.inject_pcm = original
            h.app._runtime_work = runtime_work
            stand.native_echo.ready = True
        await complete(h, stand)
        assert not fresh() and not rejected()
        assert stand._headless_audio_dropped == before + 1
        await finish_age(h, stand)
        assert len(recognized) == 1 and h.state.age_years is None
        assert results == ['exhibition_age_unrecognized']
        await finish_age(h, stand)
        assert h.state.age_years == 6 and len(recognized) == 2


@pytest.mark.asyncio
async def test_finished_file_lease_never_triggers_retry_gap_mutation():
    async with age_capture() as (h, stand, _, _, entered, release):
        ingress, _, _ = await rejected_attempt(h, stand, entered, release)
        before = tuple(ingress._pre_roll), stand._headless_audio_dropped
        stand._audio_collection_leases[h.sid] = {'ingress': ingress, 'task': asyncio.current_task()}
        try:
            await frames(stand, .375, 8)
            assert (tuple(ingress._pre_roll), stand._headless_audio_dropped) == before
        finally:
            stand._audio_collection_leases.pop(h.sid)


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['worker_locked', 'transport_locked'])
async def test_finished_file_lease_protects_queued_retry_frames_before_and_after_transport(boundary):
    async with age_capture() as (h, stand, _, _, entered, release):
        ingress, _, _ = await rejected_attempt(h, stand, entered, release)
        before = tuple(ingress._pre_roll), stand._headless_audio_dropped
        lock = (stand._audio_ingress_locks.setdefault(h.sid, asyncio.Lock())
                if boundary == 'worker_locked' else stand._transport_lock)
        await lock.acquire()
        stand._enqueue_headless_audio_frame(np.full(512, .375, np.float32), stand._headless_frame_owner())
        try:
            for _ in range(2000):
                if lock._waiters:
                    break
                await asyncio.sleep(.001)
            assert lock._waiters
            stand._audio_collection_leases[h.sid] = {'ingress': ingress, 'task': asyncio.current_task()}
            lock.release()
            await settled(stand)
            assert (tuple(ingress._pre_roll), stand._headless_audio_dropped) == before
        finally:
            if lock.locked():
                lock.release()
            stand._audio_collection_leases.pop(h.sid, None)
