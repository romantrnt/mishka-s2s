"""A current game's answer owns its PCM across the same question's completion."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import numpy as np
import pytest

from app.foundation.config import Settings
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_headless_capture_discontinuity import Frontend, frames
from test_scene_menu_runtime import Harness


@asynccontextmanager
async def game_capture(text='Второй', *, held=False):
    h = Harness(band='4-5')
    stand = HardwareIntegrationStand(Settings(profile='mock', headless_turn_taking=True),
                                     background_scheduler=False)
    original = stand.application
    task = None
    recognized, results = [], []
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            entered.set()
            if held:
                await release.wait()
            return STTResult(text, .6958, 0.)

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
        await h.complete()
        await started(h)
        stand.application = h.app
        stand.active_session_id = h.sid
        stand.device_sequence = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
        stand.adapter._last_received_sequence = stand.device_sequence
        stand.hardware_mode = 'physical'
        stand.native_echo = Frontend()
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        h.app.s2s_audio.config = replace(h.app.s2s_audio.config, vad_threshold=.45,
            vad_continue_threshold=.28, vad_silence_ms=550, min_speech_ms=300)
        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()

        async def updated(_sid, result):
            results.append(result['reason'])

        h.app.audio_update_hook = updated
        task = asyncio.create_task(stand._headless_audio_worker())
        yield h, stand, recognized, results, entered, release
    finally:
        release.set()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        stand.native_echo = None
        stand.hardware_mode = 'simulator'
        stand.application = original
        await h.close()
        await stand.aclose()


async def started(h):
    lease = h.app._active_audio[h.sid]
    await h.send('AudioStarted', {'response_id': lease['content_id'],
        **{key: lease[key] for key in ('token', 'generation', 'playback_id', 'playback_lease')}})
    assert h.state.audio_status == 'playing'


async def complete(h, stand, *, failed=False):
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
    result = await h.complete(failed=failed)
    stand.device_sequence = max(stand.device_sequence, h.seq,
                                h.app.sessions.get(h.sid).last_sequence)
    stand.adapter._last_received_sequence = stand.device_sequence
    return result


async def completions(h):
    for _ in range(1000):
        pending = tuple(h.app._audio_completions.get(h.sid, ()))
        if not pending:
            return
        await asyncio.gather(*pending)
        await asyncio.sleep(0)
    raise AssertionError('audio completion did not settle')


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', [0., .0078125, .125])
@pytest.mark.parametrize('text', ['Второй', 'Два', 'Я выбираю второй вариант'])
async def test_exact_answer_keeps_its_prefix_across_natural_question_completion(prefix, text):
    async with game_capture(text) as (h, stand, recognized, results, _, _):
        owner = stand._headless_frame_owner()[1]
        await frames(stand, prefix, 4)
        origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        assert owner() and origin()
        observations = []
        h.app.technical_state_observer = lambda _snapshot, event: (
            observations.append(owner()) if event.event_type == 'AudioCompleted' else None)
        await complete(h, stand)
        assert observations == [True] and owner() and origin()
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await completions(h)
        assert results == ['game_progress']
        assert h.state.game_engine_state.round == 1
        assert len(recognized) == 1
        expected = np.asarray([prefix] * 2048 + [.25] * 6144, dtype='<f4')
        assert np.asarray(recognized[0][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['after', 'interruption'])
async def test_fresh_answer_and_accepted_interruption_still_advance_once(boundary):
    async with game_capture() as (h, stand, recognized, results, _, _):
        if boundary == 'after':
            await complete(h, stand)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await completions(h)
        assert len(recognized) == 1 and results == ['game_progress']
        assert h.state.game_engine_state.round == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['failed_retry', 'stale_callback', 'duplicate', 'new_round',
                                    'wrong_answer', 'profile', 'handset', 'capture_gap'])
async def test_completion_receipt_never_grants_a_replaced_or_faulted_question(boundary):
    async with game_capture() as (h, stand, recognized, results, _, _):
        owner = stand._headless_frame_owner()[1]
        lease = dict(h.app._active_audio[h.sid])
        await frames(stand, .0078125, 4)
        origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
        if boundary == 'failed_retry':
            await complete(h, stand, failed=True)
            assert owner() and not origin() and h.state.game_audio_stage == 'prompt'
            await started(h)
            await complete(h, stand)
            assert owner() and not origin()  # PCM stays live; the later lease cannot authorize this answer.
            return
        if boundary == 'stale_callback':
            await h.send('AudioCompleted', {'response_id': 'GAME_PROMPT',
                **{key: lease[key] for key in ('token', 'generation', 'playback_id')},
                'playback_lease': 'stale'})
            assert owner() and getattr(h.state, '_game_prompt_completed', None) is None
        await complete(h, stand)
        assert owner()
        if boundary == 'duplicate':
            receipt = h.state._game_prompt_completed
            await h.send('AudioCompleted', {**lease, 'response_id': 'GAME_PROMPT'})
            assert h.state._game_prompt_completed == receipt and owner()
            return
        if boundary == 'stale_callback':
            assert owner()
            return
        if boundary in {'new_round', 'wrong_answer'}:
            h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
            button = 2 if boundary == 'new_round' else 1
            await h.button(button)
            await h.release(button)
            assert owner() and not origin()
            await started(h)
            await complete(h, stand)
            assert owner() and not origin()
        elif boundary == 'profile':
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            assert not origin()  # The application wrapper owns profile authority.
            await frames(stand, .25, 12)
            await frames(stand, 0., 18)
            await completions(h)
            # Fresh PCM can still answer. The pre-roll from the previous
            # profile must never reach the recognizer with the new answer.
            assert len(recognized) == 1 and .0078125 not in recognized[0]
            assert recognized[0][:6144] == (.25,) * 6144
            assert h.state.game_engine_state.round == 1 and results == ['game_progress']
            return
        elif boundary == 'handset':
            h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
            await h.send('HandsetPlaced')
        else:
            stand.native_echo.resets += 1
        assert not origin()
        if boundary not in {'new_round', 'wrong_answer'}:
            assert not owner()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected', [('Второй', 'game_active'),
                                        ('Мне трудно дышать', 'safety_stop')])
async def test_complete_prefault_speech_keeps_safety_but_cannot_dispatch_an_ordinary_answer(text, expected):
    async with game_capture(text, held=True) as (h, stand, recognized, results, entered, release):
        await frames(stand, .0078125, 4)
        await complete(h, stand)
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2)
        assert len(recognized) == 1
        stand.native_echo.resets += 1
        release.set()
        await completions(h)
        assert h.state.mode == expected
        if expected == 'game_active':
            assert h.state.game_engine_state.round == 0 and not results
            assert h.sid not in h.app._active_audio
        else:
            assert h.state.safety_severity == 'urgent' and results == ['urgent_safety']
