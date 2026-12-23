"""Synthetic guest only. A transcript alone is not evidence that the phone uses a name."""
import asyncio
from types import SimpleNamespace
import pytest
from app.foundation.config import Settings
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["file", "session"])
@pytest.mark.parametrize("route", ["recognized_pcm", "typed"])
async def test_real_guest_projection_two_names_then_new_visit(tmp_path, mode, route):
    h = ChildHarness()
    path = tmp_path / "synthetic"
    h.app._init_session_journal(Settings(profile="mock", session_journal_mode=mode, dialogue_journal_dir=str(path)))
    async def get():
        await asyncio.gather(*tuple(h.app._journal_jobs))
        return h.app._journal_snapshot(h.sid)
    try:
        await h.name(); await h.complete()
        await speech(h, route, "Меня зовут Рома")
        snapshot = await get()
        a = snapshot["addressing"]; assert a["visit_id"] == snapshot["visit_id"]
        change, = a["changes"]
        assert change["name"] == change["literal"] == "Рома"
        idx = {e["sequence"]:e for e in snapshot["events"]}
        assert idx[change["input"]]["text"] == "Меня зовут Рома"
        assert idx[change["after"]]["accepted"] is True and change["input"] < change["after"]
        await h.complete(); await speech(h, route, "Нет, меня зовут Саша")
        changes = (await get())["addressing"]["changes"]
        assert [(x["name"],x["literal"]) for x in changes] == [("Рома","Рома"),("Саша","Саша")]
        await h.send("HandsetPlaced"); assert "addressing" not in await get()
        if path.exists():
            assert all('"addressing"' not in f.read_text() and '"literal"' not in f.read_text() for f in path.glob("*.jsonl"))
        await h.name(); assert "addressing" not in await get()
    finally: await h.close()

@pytest.mark.asyncio
async def test_confirmation_does_not_name_child_until_accepted(tmp_path):
    h=ChildHarness(); h.app._init_session_journal(Settings(profile="mock",session_journal_mode="session",dialogue_journal_dir=str(tmp_path)))
    try:
        await h.name();await h.complete()
        await speech(h,"recognized_pcm","Кажется, Рома",.99)
        assert h.state.pending_name=="Рома" and "addressing" not in h.app._journal_snapshot(h.sid)
        await h.complete(); await speech(h,"typed","Да")
        record,=h.app._journal_snapshot(h.sid)["addressing"]["changes"]
        assert record["literal"]=="Рома" and record["name"]=="Рома"
        assert next(e["text"] for e in h.app._journal_snapshot(h.sid)["events"] if e["sequence"]==record["input"])=="Кажется, Рома"
    finally: await h.close()

def test_card_name_is_not_carried_into_guest_journal():
    from app.foundation.session_journal_runtime import SessionJournalMixin
    src = SimpleNamespace(onboarding_name_collected=False,profile_status="anonymous")
    profile = SimpleNamespace(display_name="Чужой",profile_status="identified",onboarding_name_collected=True)
    visit={"_journal_stamp":"x"}
    SessionJournalMixin._journal_name_receipt(visit, "SpeechReceived", profile, src, "exhibition_age_question_started", "Чужой")
    assert "_name_receipts" not in visit
