"""Exercise real onboarding, safety admission and operator-visible concern state."""
import asyncio
import json

import pytest

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_safety import InputSafetyGate
from app.foundation.operator_monitor import OperatorMonitor
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer
from test_live_input_safety_regression import wire_gate


class Visit:
    def __init__(self, runtime_mode="exhibition"):
        self.clock, self.sequence = 10.0, 0
        self.app, *_ = build_application(settings=Settings(profile="mock", runtime_mode=runtime_mode),
            monotonic_now=lambda: self.clock, background_scheduler=False)
        self.sid = "synthetic-concern-graph"

    async def send(self, kind, payload=None, text=None):
        self.sequence += 1
        return await self.app.receive_async(Event(kind, self.sid, self.sequence,
            self.clock, "synthetic-phone", payload or {}, str(self.sequence), self.clock), text)

    @property
    def state(self):
        return self.app.canonical_runtime.sessions[self.sid]

    async def enter(self, mode):
        await self.send("HandsetLifted")
        if mode != "voice_welcome":
            self.clock += 6
            await self.app.flush_welcome_timers()
            lease = dict(self.app._active_audio[self.sid])
            await self.send("AudioCompleted", {**lease, "response_id": lease["content_id"]})
        assert self.state.mode == mode

    async def close(self):
        await self.app._cleanup_session_resources(self.sid)


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_mode,mode", [
    ("exhibition", "voice_welcome"), ("exhibition", "exhibition_name_capture"),
    ("clinical", "voice_welcome"), ("clinical", "root_menu"),
])
@pytest.mark.parametrize("decision", ["verified", "unavailable", "uncertain"])
async def test_onboarding_concern_survives_graph_and_reaches_operator(runtime_mode, mode, decision):
    visit = Visit(runtime_mode)
    try:
        await visit.enter(mode)
        old_audio = dict(visit.app._active_audio.get(visit.sid) or {})
        outcome = ({"severity": "none", "confidence": .99} if decision == "verified"
                   else OSError() if decision == "unavailable"
                   else {"severity": "concern", "confidence": .4})
        visit.app.safety_classifier = wire_gate(outcome)
        result = await visit.send("SpeechReceived", text="Мне страшно")
        assert result["reason"] != "transition_rejected"
        assert visit.state.mode == "bear_dialogue"
        assert visit.state.non_critical_alert_kind in {"ambiguous_distress", "child_complaint"}
        assert visit.state.non_critical_alert_seq == 1
        assert visit.state.support_alert_kind is None
        assert visit.state.display_name is None
        monitor = OperatorMonitor()
        monitor.state(visit.state.snapshot())
        notice = monitor.snapshot()["non_critical_alert"]
        assert notice is not None and notice["seq"] == 1
        assert notice["adult_acknowledged"] is notice["delivery_confirmed"] is False
        assert "Мне страшно" not in json.dumps(list(visit.app.canonical_diagnostics), ensure_ascii=False)
        if old_audio:
            await visit.send("AudioCompleted", {**old_audio, "response_id": old_audio["content_id"]})
            assert visit.state.mode == "bear_dialogue" and visit.state.non_critical_alert_seq == 1
        await visit.send("SpeechReceived", text="Позови взрослого")
        assert visit.state.mode == "safety_stop" and visit.state.support_alert_kind == "help_requested"
        await visit.send("ButtonPressed", {"button_id": 2})
        assert visit.state.mode == "safety_stop"
        await visit.send("HandsetPlaced")
        remaining = visit.app.canonical_runtime.sessions.get(visit.sid)
        assert remaining is None or (remaining.mode == "idle" and remaining.non_critical_alert_kind is None)
    finally:
        await visit.close()


@pytest.mark.asyncio
async def test_late_concern_cannot_reopen_hung_up_onboarding():
    visit = Visit()
    entered, release = asyncio.Event(), asyncio.Event()
    class Semantic:
        async def classify(self, _text, **_kwargs):
            entered.set()
            await release.wait()
            return "concern", .99
    task = None
    try:
        await visit.enter("exhibition_name_capture")
        visit.app.safety_classifier = InputSafetyGate(Settings(profile="mock"), Semantic())
        task = asyncio.create_task(visit.send("SpeechReceived", text="Мне страшно"))
        await asyncio.wait_for(entered.wait(), 2)
        await visit.send("HandsetPlaced")
        release.set()
        assert (await task)["reason"] == "stale_session_generation"
        remaining = visit.app.canonical_runtime.sessions.get(visit.sid)
        assert remaining is None or (remaining.mode == "idle" and remaining.non_critical_alert_kind is None)
    finally:
        release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await visit.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["voice_welcome", "exhibition_name_capture"])
async def test_client_payload_cannot_invent_concern_or_help_during_onboarding(mode):
    visit = Visit()
    try:
        await visit.enter(mode)
        visit.app.safety_classifier = wire_gate({"severity": "none", "confidence": .99})
        await visit.send("SpeechReceived", {"safety_severity": "concern", "intent": "help_request"}, "Привет")
        assert visit.state.non_critical_alert_kind is None
        assert visit.state.support_alert_kind is None
        assert visit.state.mode not in {"bear_dialogue", "safety_stop"}
    finally:
        await visit.close()


@pytest.mark.parametrize("current", ["voice_welcome", "exhibition_name_capture"])
def test_concern_permission_never_authorizes_ordinary_or_urgent_dialogue(current):
    graph = CanonicalLangGraphAuthorizer()
    for severity in ("none", "urgent"):
        assert not graph.authorize(current, "bear_dialogue", "VoiceIntentReady", safety_level=severity)["ok"]
    assert not graph.authorize(current, "bear_dialogue", "AudioCompleted", safety_level="concern")["ok"]
    for closed in ("idle", "profile_ready", "soft_end", "session_closed", "safety_stop"):
        assert not graph.authorize(closed, "bear_dialogue", "VoiceIntentReady", safety_level="concern")["ok"]
