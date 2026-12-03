"""A reserved current question owns speech before its playback starts."""
import asyncio
from contextlib import asynccontextmanager

import numpy as np
import pytest

from test_game_prompt_capture_continuity import game_capture, complete, completions, started
from test_headless_capture_discontinuity import frames


async def finish_render(h, stand, release, task):
    release.set()
    await task
    stand.device_sequence = max(stand.device_sequence, h.seq, h.app.sessions.get(h.sid).last_sequence)
    stand.adapter._last_received_sequence = stand.device_sequence


async def start_prompt(h):
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
    await started(h)


@asynccontextmanager
async def pending_retry(h, stand, *, registered=False):
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.render.synthesize

    async def block_first(*args):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await original(*args)

    h.render.synthesize = block_first
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
    task = asyncio.create_task(h.button(1))  # Wrong answer starts a new exact retry lease.
    try:
        await asyncio.wait_for(entered.wait(), 2)
        # Direct fixture button/callbacks share the real UART sequence cursor.
        stand.device_sequence = max(stand.device_sequence, h.seq, h.app.sessions.get(h.sid).last_sequence)
        stand.adapter._last_received_sequence = stand.device_sequence
        assert h.state.game_audio_stage == 'prompt' and h.state.audio_status == 'queued'
        assert h.state.active_audio_id == 'GAME_PROMPT' and h.state.playback_lease
        assert h.sid not in h.app._active_audio
        if registered:
            await finish_render(h, stand, release, task)
            assert h.sid in h.app._active_audio and h.state.audio_status == 'queued'
        yield release, task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        h.render.synthesize = original


async def speak(h, stand, transport, results, *, detached=False):
    if transport == 'physical':
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        if not detached:
            await completions(h)
        return results[-1] if results else None
    result = await stand.inject_pcm((.25,) * 6144, 16000, h.sid,
        wait_for_turn=not detached, _ingress_guard=stand._audio_owner_guard(h.sid))
    assert h.sid not in stand._audio_collection_leases
    return result.get('reason')


@pytest.mark.asyncio
@pytest.mark.parametrize('registered', [False, True])
@pytest.mark.parametrize('transport', ['upload', 'physical'])
async def test_whole_refusal_is_recognized_before_current_question_playback(registered, transport):
    async with game_capture('Я не хочу играть') as (h, stand, recognized, results, _, _):
        await complete(h, stand)
        async with pending_retry(h, stand, registered=registered):
            assert stand._audio_owner_guard(h.sid)()
            reason = await speak(h, stand, transport, results)
            assert reason == 'game_exited_by_voice'
            assert len(recognized) == 1 and h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('transport', ['upload', 'physical'])
async def test_ordinal_before_playback_is_recognized_but_cannot_answer_yet(transport):
    async with game_capture() as (h, stand, recognized, results, _, _):
        await complete(h, stand)
        async with pending_retry(h, stand):
            reason = await speak(h, stand, transport, results)
            assert reason == 'game_voice_waiting'
            assert len(recognized) == 1 and h.state.game_engine_state.round == 0
            assert h.state.active_audio_id == 'GAME_PROMPT' and h.state.audio_status == 'queued'


@pytest.mark.asyncio
async def test_complete_pcm_survives_synthesis_registration_and_natural_completion():
    async with game_capture() as (h, stand, recognized, results, _, _):
        await complete(h, stand)
        async with pending_retry(h, stand) as (release, task):
            await frames(stand, .0078125, 4)
            origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
            assert origin()
            await finish_render(h, stand, release, task)
            assert origin()
            await frames(stand, .125, 4)
            await start_prompt(h)
            await complete(h, stand)
            assert origin()
            await speak(h, stand, 'physical', results)
            assert results == ['game_progress'] and len(recognized) == 1
            expected = np.asarray([.0078125] * 2048 + [.125] * 2048 + [.25] * 6144, dtype='<f4')
            assert np.asarray(recognized[0][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
async def test_held_current_question_stt_survives_exact_playback_terminal():
    async with game_capture(held=True) as (h, stand, recognized, results, entered, release_stt):
        await complete(h, stand)
        async with pending_retry(h, stand) as (release, task):
            assert await speak(h, stand, 'upload', results, detached=True) == 'audio_processing'
            await asyncio.wait_for(entered.wait(), 2)
            await finish_render(h, stand, release, task)
            await start_prompt(h)
            await complete(h, stand)
            release_stt.set()
            await completions(h)
            assert results == ['game_progress'] and len(recognized) == 1
            assert h.state.game_engine_state.round == 1


@pytest.mark.asyncio
async def test_previous_question_held_answer_cannot_adopt_the_replacement_lease():
    async with game_capture(held=True) as (h, stand, recognized, results, entered, release_stt):
        await complete(h, stand)
        await speak(h, stand, 'physical', results, detached=True)
        await asyncio.wait_for(entered.wait(), 2)
        async with pending_retry(h, stand, registered=True):
            await start_prompt(h)
            await complete(h, stand)
            release_stt.set()
            await completions(h)
            assert not results and len(recognized) == 1
            assert h.state.game_engine_state.round == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['failure', 'retry', 'new_round', 'profile', 'capture_gap', 'handset'])
async def test_pending_question_owner_never_revives_after_a_real_boundary(boundary):
    async with game_capture() as (h, stand, _, results, _, _):
        await complete(h, stand)
        async with pending_retry(h, stand) as (release, task):
            await frames(stand, .0078125, 4)
            origin = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
            assert origin()
            await finish_render(h, stand, release, task)
            if boundary == 'failure':
                await complete(h, stand, failed=True)
                assert not origin()
                await start_prompt(h)
                await complete(h, stand)
            elif boundary in {'retry', 'new_round'}:
                await start_prompt(h)
                await complete(h, stand)
                h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
                await h.release(1)
                if boundary == 'retry':
                    await h.send('SpeechReceived', text='Повтори вопрос')
                else:
                    await h.button(2)
                assert not origin()
                await start_prompt(h)
                await complete(h, stand)
            elif boundary == 'profile':
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            elif boundary == 'capture_gap':
                stand.native_echo.resets += 1
            else:
                h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence)
                await h.send('HandsetPlaced')
            assert not origin() and not results


@pytest.mark.asyncio
@pytest.mark.parametrize('text,target', [('Второй', 'game_active'), ('Мне трудно дышать', 'safety_stop')])
async def test_complete_pending_question_speech_keeps_urgent_authority_after_capture_fault(text, target):
    async with game_capture(text, held=True) as (h, stand, recognized, results, entered, release_stt):
        await complete(h, stand)
        async with pending_retry(h, stand):
            await speak(h, stand, 'physical', results, detached=True)
            await asyncio.wait_for(entered.wait(), 2)
            stand.native_echo.resets += 1
            release_stt.set()
            await completions(h)
            assert len(recognized) == 1 and h.state.mode == target
            if target == 'safety_stop':
                assert results == ['urgent_safety'] and h.state.safety_severity == 'urgent'
            else:
                assert not results and h.state.game_engine_state.round == 0


@pytest.mark.asyncio
async def test_pending_scope_requires_its_exact_reserved_question_and_live_status():
    async with game_capture() as (h, stand, _, _, _, _):
        await complete(h, stand)
        async with pending_retry(h, stand):
            original = h.state.active_audio_id, h.state.playback_lease, h.state.audio_status
            assert h.app._game_voice_scope(h.sid) is not None
            for content, lease, status in [('GAME_HINT', original[1], 'queued'),
                    ('GAME_PROMPT', None, 'queued'), ('GAME_PROMPT', original[1], 'failed'),
                    ('GAME_PROMPT', original[1], 'idle')]:
                h.state.active_audio_id, h.state.playback_lease, h.state.audio_status = content, lease, status
                assert h.app._game_voice_scope(h.sid) is None
                assert stand._headless_frame_owner()[1].game_voice_scope is None
            h.state.active_audio_id, h.state.playback_lease, h.state.audio_status = original
