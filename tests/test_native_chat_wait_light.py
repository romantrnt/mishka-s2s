"""Actual local HID/audio admission with synthetic AEC, ASR and UART; no device."""
import pytest

from test_native_chat_silence_window import chat, decoded
from test_headless_capture_discontinuity import frames


@pytest.mark.asyncio
@pytest.mark.parametrize("speech, yields_floor", [
    ("Мишка, погоди, я сейчас скажу", True),
    ("Мишка, дай мне подумать", True),
    ("Можно я подумаю, Мишка?", True),
    ("Мишка, я ещё думаю", True),
    ("Мишка, не торопи меня, пожалуйста", True),
    ("Угу", False),
    ("Я ещё думаю", False),
    ("Мама, дай мне подумать", False),
    ("Мама сказала: Мишка, дай мне подумать", False),
    ("Мама сказала: Мишка, погоди", False),
])
async def test_listening_light_agrees_with_a_verified_interrupt_not_an_overlapping_noise(tmp_path, speech, yields_floor):
    # Physical-shaped button six opens the actual chat entry prompt. Use the
    # native microphone worker, not a direct canonical SpeechReceived event.
    async with chat(tmp_path, finish=False) as (h, stand, asr, calls, reasons, spoken, tick, *_):
        asr.answer = speech
        lease = h.state.playback_lease
        count = len(spoken)
        def posture():
            return h.app.runtime_status['dialogue_lighting_phase'], h.app.led.effect_snapshot()['effect']
        assert lease and posture() == ('output', 'steady')
        await frames(stand, .25, 15)
        assert not calls and h.state.playback_lease == lease and posture() == ('output', 'steady')
        await frames(stand, 0., 30)
        await decoded(h, 1, calls, reasons)
        await frames(stand, 0., 4)  # Covers a capture gate released on the next admitted block.
        assert h.state.mode == 'bear_dialogue' and not h.state.support_alert_kind
        if not yields_floor:
            assert h.state.playback_lease == lease and posture() == ('output', 'steady')
            assert reasons in (['chat_overlap_ignored'], ['speech_addressed_elsewhere'])
            return
        assert reasons == ['dialogue_wait_for_child'] and h.state.active_audio_id is None
        assert stand._headless_audio_accepting()
        assert posture() == ('listening', 'breathing')
        await tick(9.2)
        assert not h.state.active_audio_id and len(spoken) == count  # Don't answer “wait” by talking again.
