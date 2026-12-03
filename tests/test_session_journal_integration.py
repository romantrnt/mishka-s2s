"""Application journal wiring with synthetic providers and isolated private roots."""
import asyncio
import json
import logging
import threading
from types import SimpleNamespace

import pytest

from app.foundation.api import build_application
from app.foundation.age_policy import policy_for_band
from app.foundation.canonical_contract import CanonicalState
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.s2s import TurnResult
from test_contextual_game_flow import Model


class Harness:
    def __init__(self, root, mode="file"):
        self.root, self.sid, self.sequence = root, "synthetic-reused-session", 0
        self.app, *_ = build_application(settings=Settings(profile="mock", session_journal_mode=mode,
            dialogue_journal_dir=str(root)), background_scheduler=False)
        self.install_dialogue()
        self.app.bounded_s2s.llm = Model('<say>Синтетический ответ о деревьях.</say>')

    def install_dialogue(self):
        self.app._cancel_welcome_timer(self.sid)
        self.app._invalidate_audio_lease(self.sid)
        self.app.canonical_runtime.sessions[self.sid] = CanonicalState(self.sid, mode="bear_dialogue", handset="up",
            age_band="4-5", age_years=4, age_band_source="exhibition_button",
            age_policy=policy_for_band("4-5", source="exhibition_button").as_dict())

    async def send(self, kind, text=None, payload=None):
        self.sequence += 1
        return await self.app.receive_async(Event(kind, self.sid, self.sequence, 1., "journal-test",
            payload or {}, str(self.sequence), float(self.sequence)), text)

    async def turn(self, text="Синтетическая реплика о деревьях."):
        return await self.send("SpeechReceived", text)

    async def finishes(self):
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(self.app._journal_jobs)))

    async def events(self):
        await self.finishes()
        return self.app._journal_snapshot(self.sid)["events"]

    async def close(self):
        await self.app._cleanup_session_resources(self.sid)
        await self.app.shutdown_identity()


def logs(root):
    return [([json.loads(line) for line in path.read_text().splitlines()], path)
            for path in root.glob("*.jsonl")]


def inputs(events):
    return [e["text"] for e in events if e["kind"] == "input" and "text" in e]


def outputs(events):
    return [e["text"] for e in events if e["kind"] == "output" and "text" in e]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["session", "file"])
@pytest.mark.parametrize("named", [False, True])
async def test_same_ordinary_reply_is_visible_for_guest_and_named_profile_in_both_modes(tmp_path, mode, named, caplog):
    h = Harness(tmp_path / "journal", mode)
    reply = "Синтетический ответ о деревьях."
    if named:
        state = h.app.canonical_runtime.sessions[h.sid]
        state.profile_status, state.profile_ref, state.display_name = "identified", "synthetic-profile", "Синтетик"
        h.app._canonical_profiles[h.sid] = {"display_name": "Синтетик", "profile_ref": "synthetic-profile",
            "card_doctor_names": ["PRIVATE_DOCTOR_CANARY"], "diagnosis": "PRIVATE_DIAGNOSIS_CANARY",
            "schedule_ref": "PRIVATE_SCHEDULE_CANARY"}
    caplog.set_level(logging.INFO)
    try:
        await h.turn()
        events = await h.events()
        assert outputs(events) == [reply]
        assert {e["state"] for e in events if e["kind"] == "playback"} == {"dispatch_started", "completed"}
        assert not any("Личная реплика" in e.get("label", "") for e in events)
        if mode == "file":
            assert logs(h.root)[0][0] == events
        else:
            assert not h.root.exists() and not h.app._journal_jobs
        context = repr(h.app.bounded_s2s.llm.calls)
        assert all(canary not in context + repr(events) for canary in
            ("PRIVATE_DOCTOR_CANARY", "PRIVATE_DIAGNOSIS_CANARY", "PRIVATE_SCHEDULE_CANARY"))
        assert reply not in caplog.text + repr(h.app.publisher.events) + repr(h.app.audio_runtime_diagnostics)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True])
async def test_info_log_level_does_not_enable_journal_and_off_snapshot_stays_empty(tmp_path, named, monkeypatch, caplog):
    h = Harness(tmp_path / "absent", "off")
    if named:
        h.app.canonical_runtime.sessions[h.sid].display_name = "Синтетик"
    def forbidden(*args, **kwargs):
        raise AssertionError("OFF journal work")
    monkeypatch.setattr(h.app, "_journal_io", forbidden)
    caplog.set_level(logging.INFO)
    try:
        await h.turn()
        assert h.app._journal_snapshot(h.sid) == {"mode": "off", "events": [], "error": None,
                                                  "unsaved": False, "visit_id": None}
        assert h.app._dialogue_journal is None and not h.app._journal_visits and not h.app._journal_jobs
        assert not h.root.exists() and "Синтетический ответ о деревьях." not in caplog.text
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["session", "file"])
async def test_real_card_doctor_route_keeps_medical_values_private_then_allows_named_ordinary_reply(tmp_path, mode, caplog):
    from dataclasses import replace
    from test_profile_onboarding import Harness as ProfileHarness
    from test_card_doctors_profile import doctor_card, NAME
    h = ProfileHarness(doctor_card())
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode=mode, dialogue_journal_dir=str(tmp_path / "journal")))
    reply = "Синтетический ответ о деревьях."
    model = Model('<say>' + reply + '</say>')
    h.app.bounded_s2s.llm = model
    spoken = []
    synthesize = h.app.bounded_s2s.tts.delegate.synthesize
    async def observe_render(text, *args):
        spoken.append(text)
        return await synthesize(text, *args)
    h.app.bounded_s2s.tts.delegate.synthesize = observe_render
    caplog.set_level(logging.INFO)
    try:
        await h.ready()
        h.state.mode, h.state.handset = "bear_dialogue", "up"
        sid = h.boundary.session_id
        h.sequence += 1
        await h.app.receive_async(Event("SpeechReceived", sid, h.sequence, 1., "test", {},
            f"clinical:{h.sequence}", h.clock[0]), "Кто мой врач?")
        assert h.state.active_audio_id == "TYPED_CARD_DOCTORS" and NAME in spoken[-1]
        assert h.app._journal_private_output(sid) is True and not model.calls
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(h.app._journal_jobs)))
        clinical = h.app._journal_snapshot(sid)["events"]
        assert NAME not in repr(clinical) and any("Личная" in e.get("label", "") for e in clinical)
        await h.complete()
        assert h.app._journal_private_output(sid) is False and h.state.display_name
        facts = h.app._approved_information_facts(sid)["card_doctors"]
        assert facts["private_values"] == "withheld" and not {"text", "question", "source"} & facts.keys()
        assert NAME not in h.app._canonical_audio_context(sid).system_prompt
        h.sequence += 1
        await h.app.receive_async(Event("SpeechReceived", sid, h.sequence, 1., "test", {},
            f"ordinary:{h.sequence}", h.clock[0]), "Поговорим про облака")
        await asyncio.gather(*(asyncio.shield(task) for task in tuple(h.app._journal_jobs)))
        events = h.app._journal_snapshot(sid)["events"]
        assert reply in outputs(events)
        assert NAME not in repr(events) + repr(model.calls) + repr(h.app.publisher.events) + caplog.text
        if mode == "file":
            assert logs(tmp_path / "journal")[0][0] == events
        else:
            assert not (tmp_path / "journal").exists()
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["session", "file"])
async def test_detailed_events_record_input_decision_and_validated_chunk_phases(mode, tmp_path):
    h = Harness(tmp_path / "journal", mode)
    try:
        await h.turn()
        events = await h.events()
        assert events[0]["kind"] == "lifecycle" and events[0]["state"] == "started"
        assert inputs(events) == ["Синтетическая реплика о деревьях."]
        assert outputs(events) == ["Синтетический ответ о деревьях."]
        assert any(e["kind"] == "decision" and e["accepted"] for e in events)
        assert {e["state"] for e in events if e["kind"] == "playback"} == {"dispatch_started", "completed"}
        if mode == "file":
            assert logs(h.root)[0][0] == events
        else:
            assert not h.root.exists() and not h.app._journal_jobs
        await h.send("HandsetPlaced")
        assert not h.app._journal_visits and h.app._journal_snapshot(h.sid)["events"] == []
        await h.finishes()
        assert not h.app._dialogue_journal._sessions
        assert not list(h.root.glob("*.summary.json"))
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_off_and_legacy_flag_create_no_journal_jobs_text_or_io(tmp_path, monkeypatch, caplog):
    h = Harness(tmp_path / "absent", "off")
    def forbidden(*args, **kwargs):
        raise AssertionError("disabled journal I/O")
    monkeypatch.setattr(h.app, "_journal_io", forbidden)
    caplog.set_level(logging.INFO)
    try:
        await h.turn()
        await h.send("HandsetPlaced")
        await h.close()
        assert h.app._dialogue_journal is None and not h.app._journal_visits and not h.app._journal_jobs
        assert h.app._journal_shutdown_task is None and not h.root.exists()
        assert "Синтетическая реплика" not in caplog.text and "Синтетический ответ" not in caplog.text
        assert not h.app.history.list_history()
    finally:
        await h.close()
    app, *_ = build_application(settings=Settings(profile="mock", dialogue_journal_enabled=True), background_scheduler=False)
    try:
        assert app._dialogue_journal is None
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["session", "file"])
async def test_reused_session_id_has_fresh_visit_and_late_captured_output_is_dropped(tmp_path, mode):
    h = Harness(tmp_path / "journal", mode)
    try:
        await h.turn("Первая синтетическая реплика.")
        old = h.app._journal_visits[h.sid]
        old_handle = h.app._journal_audio_plan(h.sid, "SYNTHETIC", "Старый ответ.", "dialogue", visit=old)
        await h.send("HandsetPlaced")
        assert old["closed"] and not h.app._journal_visits
        await h.finishes()
        await h.send("HandsetLifted")
        h.install_dialogue()
        await h.turn("Вторая синтетическая реплика.")
        new = h.app._journal_visits[h.sid]
        assert old["id"] != new["id"] and new["id"] != h.sid
        assert not h.app._journal_audio_state(old_handle, "completed")
        assert not h.app._journal_emit(h.sid, {"kind": "error", "code": "old_error"}, visit=old)
        events = await h.events()
        assert inputs(events) == ["Вторая синтетическая реплика."]
        assert "Старый ответ." not in outputs(events)
        if mode == "file":
            assert len(logs(h.root)) == 2
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_hangup_during_cancel_resistant_provider_cannot_record_into_next_visit(tmp_path):
    h = Harness(tmp_path / "journal", "session")
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None
    original = h.app.bounded_s2s.run_text_turn
    async def late(*args, **kwargs):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        observer = kwargs.get("output_observer")
        if observer:
            for state in ("planned", "completed"):
                observer({"session_id": h.sid, "turn_id": "old", "token": 1, "chunk_index": 0,
                          "state": state, "text": "Старый ответ."})
        return TurnResult(("Старый ответ.",), (), False)
    h.app.bounded_s2s.run_text_turn = late
    try:
        pending = asyncio.create_task(h.turn("Старая реплика."))
        await asyncio.wait_for(entered.wait(), 2)
        await h.send("HandsetPlaced")
        await h.send("HandsetLifted")
        h.install_dialogue()
        h.app.bounded_s2s.run_text_turn = original
        await h.turn("Новая реплика.")
        new = h.app._journal_visits[h.sid]
        release.set()
        assert (await asyncio.wait_for(pending, 2))["reason"] == "stale_session_generation"
        assert h.app._journal_visits[h.sid] is new
        events = await h.events()
        assert inputs(events) == ["Новая реплика."] and "Старый ответ." not in outputs(events)
    finally:
        release.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_cancel_resistant_same_visit_provider_cannot_journal_late_generated_text(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    entered = asyncio.Event()
    async def late(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            observer = kwargs["output_observer"]
            for state in ("planned", "completed"):
                observer({"session_id": h.sid, "turn_id": "cancelled", "token": 1,
                          "chunk_index": 0, "state": state, "text": "Отменённый поздний ответ."})
            return TurnResult(("Отменённый поздний ответ.",), (), False)
    h.app.bounded_s2s.run_text_turn = late
    pending = asyncio.create_task(h.turn())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        events = await h.events()
        assert inputs(events) == ["Синтетическая реплика о деревьях."]
        assert "Отменённый поздний ответ." not in outputs(events)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_file_writer_is_fifo_nonblocking_and_end_hides_old_visit_before_drain(tmp_path):
    h = Harness(tmp_path / "journal")
    entered, release = threading.Event(), threading.Event()
    original = h.app._dialogue_journal.append_event
    def blocked(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    h.app._dialogue_journal.append_event = blocked
    try:
        # Full product work finishes while journal's first native write remains blocked.
        await asyncio.wait_for(h.turn(), 2)
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.wait_for(h.send("HandsetPlaced"), 1)
        assert not h.app._journal_visits and not h.app._journal_snapshot(h.sid)["events"]
        release.set()
        await asyncio.wait_for(h.finishes(), 2)
        events = logs(h.root)[0][0]
        assert events[0]["state"] == "started" and events[-1]["state"] == "ended"
        assert [e["sequence"] for e in events] == list(range(1, len(events) + 1))
        assert inputs(events) == ["Синтетическая реплика о деревьях."]
        assert not h.app._dialogue_journal._sessions
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_blocked_file_writer_has_bounded_pending_queue_and_visible_overflow(tmp_path):
    h = Harness(tmp_path / "journal")
    entered, release = threading.Event(), threading.Event()
    journal = h.app._dialogue_journal
    original = journal.append_event
    def blocked(*args):
        entered.set()
        assert release.wait(3)
        return original(*args)
    journal.append_event = blocked
    journal.MAX_EVENTS = 4
    try:
        visit = h.app._journal_visit(h.sid)
        accepted = [h.app._journal_emit(h.sid, {"kind": "input", "source": "text", "text": f"Событие {i}"}) for i in range(10)]
        assert accepted == [True] * 3 + [False] * 7
        assert await asyncio.to_thread(entered.wait, 1)
        assert len(visit["queue"]) <= 4
        snapshot = h.app._journal_snapshot(h.sid)
        assert snapshot["error"]["code"] == "overflow" and snapshot["unsaved"]
        release.set()
        await h.finishes()
        assert len(logs(h.root)[0][0]) == 4
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["events", "characters"])
async def test_full_drained_file_visit_releases_capacity_on_hangup(tmp_path, limit):
    h = Harness(tmp_path / "journal")
    journal = h.app._dialogue_journal
    if limit == "events":
        journal.MAX_EVENTS = 4
    else:
        journal.MAX_VISIT_CHARS = 100
    try:
        for _ in range(journal.MAX_ACTIVE_VISITS + 1):
            h.install_dialogue()
            await h.turn()
            if limit == "characters":
                # Fill the remaining small budget so the terminal event cannot fit.
                h.app._journal_emit(h.sid, {"kind": "input", "source": "text", "text": "Я"})
            await h.finishes()
            assert h.app._journal_snapshot(h.sid)["error"]["code"] == "overflow"
            await h.send("HandsetPlaced")
            await h.finishes()
            assert not h.app._journal_visits
            assert not journal._sessions
        assert len(logs(h.root)) == journal.MAX_ACTIVE_VISITS + 1
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_provider_error_has_fixed_journal_code_and_no_raw_exception_anywhere(tmp_path, caplog):
    h = Harness(tmp_path / "journal", "session")
    async def fail(*args, **kwargs):
        raise OSError("SYNTHETIC_PRIVATE_PROVIDER_BODY")
    h.app.bounded_s2s.run_text_turn = fail
    try:
        await h.turn()
        events = await h.events()
        assert any(e["kind"] == "error" and e["code"] == "provider_or_validation_failure"
                   and e["stage"] == "dialogue_response" and e["reaction"] == "safe_fallback" for e in events)
        assert inputs(events) == ["Синтетическая реплика о деревьях."]
        assert not any(e["kind"] == "output" and e["source"] in {"generated", "dialogue"} for e in events)
        assert [e["text"] for e in events if e["kind"] == "output" and e["source"] == "recorded"] == [
            h.app.voice_manifest.resolve("PHRASE_104")["transcript"]]
        assert "bounded dialogue turn failed: OSError" in caplog.text
        assert "SYNTHETIC_PRIVATE_PROVIDER_BODY" not in caplog.text + repr(events) + repr(h.app.audio_runtime_diagnostics)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["HardwareDisconnected", "AnonymousStart", "panel_end", "reset"])
async def test_accepted_boundaries_clear_ram_and_hide_current_visit(tmp_path, boundary):
    h = Harness(tmp_path / "journal", "session")
    try:
        await h.turn()
        if boundary == "panel_end":
            await h.app.session_action(h.sid, "end", ownership_guard=lambda: True)
        elif boundary == "reset":
            await h.app.reset_session(h.sid)
        else:
            await h.send(boundary)
        assert not h.app._journal_visits and not h.app._dialogue_journal._sessions
        assert not h.root.exists() and not h.app._journal_jobs
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_rejected_start_duplicate_edge_and_resource_cleanup_do_not_end_visit(tmp_path):
    h = Harness(tmp_path / "journal", "session")
    try:
        await h.turn()
        visit = h.app._journal_visits[h.sid]
        assert (await h.send("SessionStarted"))["reason"] == "session_action_untrusted"
        await h.app.receive_async(Event("HandsetPlaced", h.sid, 1, 1., "journal-test", {}, "duplicate", 1.))
        assert h.app._journal_visits[h.sid] is visit and not visit["closed"]
        await h.app._cleanup_session_resources(h.sid)
        assert h.app._journal_visits[h.sid] is visit and not visit["closed"]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_shutdown_revokes_before_client_await_and_closes_journal_even_on_client_failure(tmp_path):
    h = Harness(tmp_path / "journal")
    entered, release = asyncio.Event(), asyncio.Event()
    async def blocked_close():
        entered.set()
        await release.wait()
        raise OSError("synthetic client close failure")
    closing = None
    try:
        await h.turn()
        h.app.max_json = True
        h.app._max_client_boundary = SimpleNamespace(session_id="another-synthetic-id", close=blocked_close, clear_client=lambda: None)
        closing = asyncio.create_task(h.app.shutdown_identity())
        await asyncio.wait_for(entered.wait(), 2)
        assert not h.app._journal_visits and h.app._identity_shutdown
        release.set()
        with pytest.raises(OSError, match="synthetic client close failure"):
            await closing
        assert h.app._dialogue_journal._closed and not h.app._dialogue_journal._sessions
    finally:
        release.set()
        if closing:
            await asyncio.gather(closing, return_exceptions=True)
        h.app.max_json = False
        h.app._max_client_boundary = None
        await h.close()


def test_sync_shutdown_without_loop_clears_session_journal(tmp_path):
    h = Harness(tmp_path / "journal", "session")
    visit = h.app._journal_visit(h.sid)
    assert h.app._journal_emit(h.sid, {"kind": "input", "source": "text", "text": "Синтетическая реплика."}, visit=visit)
    h.app.cancel_identity_work()
    assert h.app._dialogue_journal._closed and not h.app._journal_visits and not h.app._dialogue_journal._sessions
