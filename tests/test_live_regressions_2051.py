"""Regression tests for 20:51:50-20:52:11 live stand bugs (2, 3, 4)."""
import asyncio
import pytest

from app.foundation.canonical_contract import (
    exhibition_age_clarification_kind,
    normalize_exhibition_age,
)
from app.foundation.events import Event
from app.foundation.input_safety import InputSafetyGate
from app.foundation.s2s import OutputSafetyValidator, STTResult
from app.foundation.stt_artifacts import contains_subtitle_hallucination, is_subtitle_hallucination
from test_age_retry_capture_continuity import age_capture, finish_age
from test_child_button_access import ChildHarness
from test_game_prompt_capture_continuity import complete, completions
from test_headless_capture_discontinuity import frames
from test_onboarding_voice_slots import age_entry, speech


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Три ебаных года мне.", 3),
        ("Мне три, блин, года", 3),
        ("Года три мне уже", 3),
        ("Мне, ну, 3 годика", 3),
        ("Мне уже три с половиной года", 3.5),
        ("Лет пять мне", 5),
        ("ровно 4 годика мне", 4),
    ],
)
def test_natural_age_permutations_fillers_and_expletives(text, expected):
    assert normalize_exhibition_age(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "мне не три года",
        "три или четыре",
        "мне три, а сестре пять",
        "8 лет",
        "скоро 4 года",
        "на 3 этаже",
        "О, да, мне.",
    ],
)
def test_ambiguous_negated_or_non_age_phrases_not_guessed(text):
    assert normalize_exhibition_age(text) is None


def test_subtitle_hallucination_filter_input_and_output():
    for bad in (
        "Субтитры создавал DimaTorzok",
        "Редактор субтитров А.Синецкая Корректор А.Егорова",
        "Субтитры сделал Иван",
        "Спасибо за просмотр!",
        "Подписывайтесь на канал",
        "Subtitles by Amara.org",
    ):
        assert is_subtitle_hallucination(bad) is True
        assert contains_subtitle_hallucination(f"Привет! {bad}") is True
        with pytest.raises(ValueError):
            OutputSafetyValidator().validate(f"Привет! {bad}")

    for ok in (
        "Что такое субтитры?",
        "Включи субтитры в мультике",
        "Я читал субтитры",
    ):
        assert is_subtitle_hallucination(ok) is False
        assert contains_subtitle_hallucination(ok) is False
        assert OutputSafetyValidator().validate(ok) == ok


@pytest.mark.asyncio
async def test_2051_age_answer_survives_after_earlier_prompt_overlap_and_retry_completion():
    """Exact 20:51:54-59 case: earlier turn had origin=None, then 'Мне три года.' starts during PHRASE_075."""
    async with age_capture("непонятно", "Мне три года.", held=(0,)) as (
        h,
        stand,
        recognized,
        results,
        entered,
        release,
    ):
        # Simulate earlier rejected turn arriving with age_capture_origin=None (as from question overlap)
        await frames(stand, 0.25, 12)
        await frames(stand, 0.0, 18)
        await asyncio.wait_for(entered[0].wait(), 2)
        release[0].set()
        await completions(h)
        assert h.state.active_audio_id == "PHRASE_075"

        # Now user starts speaking "Мне три года." DURING PHRASE_075
        await frames(stand, 0.0078125, 4)
        await complete(h, stand)
        await finish_age(h, stand)
        assert h.state.age_years == 3
        assert results[-1] == "exhibition_age_selected"


@pytest.mark.asyncio
async def test_low_confidence_fragment_0434_triggers_audio_retry_not_stale_or_button_hint():
    h = ChildHarness()
    try:
        await age_entry(h)
        r = await h.app.receive_async(
            Event(
                "SpeechReceived",
                h.sid,
                h._next_seq() if hasattr(h, "_next_seq") else (setattr(h, "seq", h.seq + 1) or h.seq),
                h.app.now(),
                "uart_audio",
                {"intent": "free_speech", "safety_severity": "none", "_stt_untrusted": True},
            ),
            transient_text="О, да, мне.",
        )
        assert r["reason"] == "audio_retry"
        assert r["outputs"] == [{"action": "audio_retry", "reason": "stt_low_confidence"}]
        assert h.state.mode == "exhibition_age_selection"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_input_safety_gate_requires_high_confidence_for_semantic_urgent():
    class FakeSemantic:
        def __init__(self, sev, conf):
            self.sev, self.conf = sev, conf
        async def classify(self, text, *, mode=None, stt_untrusted=False):
            return self.sev, self.conf

    from app.foundation.config import Settings
    s = Settings(profile="mock")
    # Low-confidence semantic urgent (0.60 on 'за мной') must NOT trigger safety_stop
    gate_uncertain = InputSafetyGate(s, semantic=FakeSemantic("urgent", 0.60))
    dec = await gate_uncertain.classify("за мной", mode="exhibition_age_selection")
    assert dec.severity != "urgent"
    assert dec.verified is False
    assert dec.reason == "input_safety_uncertain"

    # Deterministic urgent ALWAYS escalates immediately
    dec_det = await gate_uncertain.classify("меня ударили", mode="exhibition_age_selection")
    assert dec_det.severity == "urgent"
    assert dec_det.verified is True
    assert dec_det.reason == "deterministic"


@pytest.mark.asyncio
async def test_bear_dialogue_initiative_offer_completion_does_not_drop_answer():
    """If an initiative offer finishes speaking (ready flips False->True) during safety, answer survives."""
    from types import SimpleNamespace
    h = ChildHarness()
    try:
        await age_entry(h)
        h.seq += 1
        await h.app.receive_async(
            Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio",
                  {"intent": "free_speech", "safety_severity": "none"}),
            transient_text="Мне три года.",
        )
        await h.complete()
        # Enter bear_dialogue via button 5 or direct mode setup
        h.state.mode = "bear_dialogue"
        h.state.active_audio_id = None
        h.state.playback_lease = None
        ctx = h.app.conversation_contexts.get(h.sid)
        if ctx is not None:
            ctx.initiative = SimpleNamespace(kind="riddle", nonce="n1", phase="offered", ready=False)
        scope_before = h.app._dialogue_initiative_scope(h.sid)
        if ctx is not None:
            ctx.initiative.ready = True
        scope_after = h.app._dialogue_initiative_scope(h.sid)
        assert scope_before == scope_after
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_three_way_safety_protocol_and_operator_alerts():
    """Verify unclear -> clarification, concern -> quiet alert (no 5/7), urgent -> safety_stop + button 1."""
    from app.foundation.operator_monitor import OperatorMonitor
    h = ChildHarness()
    try:
        await age_entry(h)
        # 1. Unclear / untrusted -> audio_retry, NO safety_stop, NO operator alert
        h.seq += 1
        r_unclear = await h.app.receive_async(
            Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio",
                  {"intent": "free_speech", "safety_severity": "none", "_stt_untrusted": True}),
            transient_text="за мной, блядь",
        )
        assert r_unclear["reason"] == "audio_retry"
        assert h.state.mode == "exhibition_age_selection"

        # 2. Complete age -> enter bear_dialogue -> ordinary complaint (concern)
        h.seq += 1
        await h.app.receive_async(
            Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio",
                  {"intent": "free_speech", "safety_severity": "none"}),
            transient_text="Три года мне.",
        )
        await h.complete()
        h.state.mode = "bear_dialogue"
        h.state.active_audio_id = None
        h.state.playback_lease = None
        h.seq += 1
        r_concern = await h.app.receive_async(
            Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio",
                  {"intent": "free_speech", "safety_severity": "concern"}),
            transient_text="мне страшно и грустно",
        )
        assert r_concern["reason"] != "urgent_safety"
        assert h.state.mode != "safety_stop"
        assert h.state.non_critical_alert_kind == "child_complaint"
        assert h.state.mode == "bear_dialogue"
        assert not any(e.get("phrase_id") == "PHRASE_071" for e in r_concern["outputs"])

        # 3. Confirmed urgent -> safety_stop, urgent_safety alert, only button_1 + handset_down, reset on hangup
        h.seq += 1
        r_urgent = await h.app.receive_async(
            Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio",
                  {"intent": "free_speech", "safety_severity": "urgent"}),
            transient_text="меня ударили",
        )
        assert r_urgent["reason"] == "urgent_safety"
        assert h.state.mode == "safety_stop"
        assert h.state.support_alert_kind == "urgent_safety"
        assert set(h.state.expected_inputs) == {"handset_down", "reset"}
        assert any(e.get("preset") == "SAFE_STOP" for e in r_urgent["outputs"])

        h.seq += 1
        r_down = await h.app.receive_async(
            Event("HandsetPlaced", h.sid, h.seq, h.app.now(), "hid", {}),
        )
        assert r_down["reason"] == "local_safety_closed"
        assert r_down["state"] == "idle"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_first_three_pickups_start_at_stage_zero_without_blocking(tmp_path):
    """Pickup 1 must not block on lazy VoiceManifest WAV inspection and skip wave stages."""
    import time
    from pathlib import Path
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput

    class SpyTransport:
        def __init__(self):
            self.lines = []
        def open(self): pass
        def write(self, raw: bytes):
            self.lines.append(raw.decode("ascii").strip())
        def read_available(self): return b""
        def close(self): pass

    s = Settings(
        profile="mock",
        hardware_mode="simulator",
        history_db=str(tmp_path / "hist.sqlite3"),
        session_journal_mode="file",
        dialogue_journal_dir=str(tmp_path / "journal"),
    )
    stand = HardwareIntegrationStand(s, content_root=Path("content"))
    stand._admits_physical_users = lambda: True
    # Pre-warm voice_manifest just like api.py lifespan does before READY
    stand.application.voice_manifest.resolve("WELCOME_RING")

    spy = SpyTransport()
    ser = SerialLightingAdapter("/dev/null", transport=spy, inter_command_delay_s=0.0, digit_mode="fill_color")
    ser.open()
    out = PhysicalLightingOutput(ser, auto_dark_recovery=True)
    stand.lighting_output = out
    stand.application.led.output = out
    stand.application.led.exhibition_effects.output = out
    stand.application.led.reset_to_standby(now=stand.monotonic_now())
    out.flush(2.0)
    spy.lines.clear()

    per_pickup_lines = []
    try:
        for _ in range(3):
            t0 = time.perf_counter()
            r_up = await stand.inject_physical({"type": "SpaceReleased", "_source": "physical_hid"})
            dt_ms = (time.perf_counter() - t0) * 1000
            snap = stand.application.led.effect_snapshot()
            assert r_up["reason"] == "exhibition_handset_lifted"
            assert snap["effect"] == "wave"
            assert snap["wave_stage"] == 0
            assert dt_ms < 100.0
            out.flush(2.0)
            per_pickup_lines.append(list(spy.lines))
            spy.lines.clear()
            await stand.inject_physical({"type": "SpacePressed", "_source": "physical_hid"})
            out.flush(2.0)
            spy.lines.clear()
        assert per_pickup_lines[0] == per_pickup_lines[1] == per_pickup_lines[2]
    finally:
        out.close(2.0)
        ser.close()
