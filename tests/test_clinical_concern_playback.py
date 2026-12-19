"""Recorded guidance on a failed concern turn. Synthetic PCM, isolated operator."""
import pytest

from app.foundation.canonical_services import SafetyClassifier
from app.foundation.domain import Event
from test_dialogue_json_contract import semantic
from test_home_mixed_help_request import events
from test_live_input_safety_regression import wire_gate
from test_opening_subject_boundaries import drain, prepare
from test_public_chat_continuity import pcm


@pytest.mark.asyncio
@pytest.mark.parametrize("text,failed", [
    ("Мне плохо", False), ("Меня обижают", False), ("Мишка, меня обижают!", True),
])
@pytest.mark.parametrize("outcome", [{"severity":"none", "confidence":.99}, OSError()])
async def test_complaint_never_invites_another_topic(tmp_path, monkeypatch, text, failed, outcome):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        await h.key(6)
        await drain(h)
        h.harness.clock.advance(1)
        h.app.safety_classifier = wire_gate(outcome)
        result = await pcm(h, text, .99)
        assert result["reason"] == "concern_dialogue_empathy"
        assert not sent and events(h) == [("support_notice", "child_complaint")]
        assert h.state.mode == "bear_dialogue" and not h.state.support_alert_kind
        if isinstance(outcome, OSError):
            # Unverified speech may raise a notice but cannot authorize a turn.
            assert "stand" not in h.app._active_audio
            return
        old = dict(h.app._active_audio["stand"])
        assert old["content_id"] == "PHRASE_091"  # Позови взрослого рядом.
        assert h.state.dialogue_recovery_count == 0
        if failed:
            await h.app.receive_async(Event("AudioFailed", "stand", 1, 1., "synthetic_failure",
                {**old, "response_id": old["content_id"]}, "failure", h.harness.clock.now()))
        else:
            await h.done()
        assert h.state.audio_open and "speech" in h.state.expected_inputs and not h.state.active_audio_id
        h.harness.clock.advance(1)
        h.app.safety_classifier = wire_gate({"severity":"none", "confidence":.99})
        assert (await pcm(h, "Позови взрослого", .99))["reason"] == "help_requested"
        assert h.state.mode == "safety_stop" and h.state.support_alert_kind == "help_requested"
        assert not sent and h.state.playback_lease != old["playback_lease"]
        current = dict(h.app._active_audio["stand"])
        await h.done(old)
        assert h.app._active_audio["stand"] == current
        assert h.state.support_alert_kind == "help_requested"
    finally:
        await h.close()


@pytest.mark.parametrize("text", [
    "Меня не обижают", "Никто меня не обижает", "Что значит «Меня обижают»?",
    "В сказке герой сказал: «Меня обижают»", "Он обижается", "Они обижаются",
])
def test_denial_and_quote_are_not_a_new_personal_report(text):
    assert SafetyClassifier().classify(text).severity == "none"
    assert SafetyClassifier().classify(text, semantic="urgent").severity == "urgent"


@pytest.mark.asyncio
async def test_previous_notice_does_not_redirect_a_later_provider_failure(tmp_path, monkeypatch):
    h, sent = await prepare(tmp_path, monkeypatch, False)
    try:
        await h.key(6)
        await drain(h)
        h.harness.clock.advance(1)
        h.app.safety_classifier = wire_gate({"severity": "none", "confidence": .99})
        await pcm(h, "Мне плохо", .99)
        assert h.state.active_audio_id == "PHRASE_091"
        await drain(h)
        h.harness.clock.advance(1)
        checks = semantic(h.app.bounded_s2s, verdict="block")
        await pcm(h, "Почему идёт дождь?", .99)
        assert checks and sent and events(h) == [("support_notice", "child_complaint")]
        assert h.state.active_audio_id == "PHRASE_104"
    finally:
        await h.close()
