"""Native ownership with synthetic PCM/ASR and echo readiness; no acoustic proof."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.foundation.config import Settings
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_child_button_access import ChildHarness
from test_game_audio_reminder_race import SPEECH, SILENCE


@asynccontextmanager
async def question_stand(*, echo_ready=True, turn_taking=True, text='Меня зовут Рома'):
    h = ChildHarness()
    stand = HardwareIntegrationStand(Settings(profile='mock', headless_turn_taking=turn_taking),
                                     background_scheduler=False)
    original = stand.application
    captured = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            captured.append(audio)
            return STTResult(text, .99, 0.)

    try:
        await h.name(hint=False)
        # The synthetic audio port has no hardware start callback.
        h.state.audio_status = 'playing'
        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()
        stand.application, stand.active_session_id = h.app, h.sid
        stand.hardware_mode = 'physical'
        if echo_ready:
            stand.native_echo = SimpleNamespace(ready=True, close=lambda:None)
        yield h, stand, captured
    finally:
        stand.hardware_mode = 'simulator'
        stand.application = original
        await h.close()
        await stand.aclose()


async def audio(h, samples, guard, *, wait=True):
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence) + 1
    return await h.app.receive_audio_async(h.sid, samples, h.seq,
                                         wait_for_turn=wait, _ingress_guard=guard)


@pytest.mark.asyncio
@pytest.mark.parametrize('turn_taking', [False, True])
async def test_name_question_keeps_native_capture_closed_without_echo_protection(turn_taking):
    async with question_stand(echo_ready=False, turn_taking=turn_taking) as (h, stand, captured):
        stand._headless_output_owners.add(object())
        stand._headless_audio_queue = asyncio.Queue()
        assert h.state.active_audio_id == 'PHRASE_099'
        assert not stand._native_duplex_ready()
        assert not stand._headless_audio_accepting()
        old_owner = stand._headless_frame_owner()
        stand._enqueue_headless_audio_frame(SPEECH, old_owner)
        assert stand._headless_audio_queue.empty() and not captured


@pytest.mark.asyncio
@pytest.mark.parametrize('after_onset', [False, True])
async def test_name_question_frames_cannot_become_an_age_answer_after_button_skip(after_onset):
    async with question_stand(text='Мне пять лет') as (h, stand, captured):
        _, old_guard = stand._headless_frame_owner()
        assert old_guard()
        if after_onset:
            first = await audio(h, SPEECH, old_guard)
            assert not first['barge_in'] and h.state.active_audio_id == 'PHRASE_099'
            assert old_guard()
        assert (await h.button(7))['reason'] == 'exhibition_name_skipped_to_age'
        await h.release(7)
        await h.complete()
        assert h.state.mode == 'exhibition_age_selection' and h.state.age_years is None
        assert not old_guard() and old_guard.lifecycle_current()
        rejected = await audio(h, SILENCE if after_onset else SPEECH + SILENCE, old_guard)
        assert rejected['reason'] == 'stale_session_generation'
        assert h.state.age_years is None and not captured


@pytest.mark.asyncio
@pytest.mark.parametrize('wait', [False, True])
async def test_name_question_interruption_keeps_the_same_split_utterance(wait):
    async with question_stand() as (h, stand, captured):
        _, old_guard = stand._headless_frame_owner()
        first = await audio(h, SPEECH, old_guard)
        assert first['reason'] == 'collecting' and not first['barge_in']
        assert h.state.active_audio_id == 'PHRASE_099' and old_guard()
        result = await audio(h, SILENCE, old_guard, wait=wait)
        if not wait:
            assert result['pending']
            await asyncio.gather(*tuple(h.app._audio_completions[h.sid]))
        assert len(captured) == 1 and captured[0].samples == SPEECH + SILENCE
        assert h.state.display_name == 'Рома' and h.state.mode == 'exhibition_age_prompt'
        assert not old_guard() and h.sid not in stand._capture_successors
        assert sum(item['event'] == 'barge_in'
                   for item in h.app.bounded_s2s.metrics.events) == 0
