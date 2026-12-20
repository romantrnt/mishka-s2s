"""Closed handset noise cannot create a visitor or start a five-minute timer."""
import pytest

from test_clinical_welcome_entry import Entry


@pytest.mark.asyncio
@pytest.mark.parametrize("key", range(1, 8))
async def test_closed_hook_key_edges_do_not_make_a_new_active_visit(key):
    h = Entry("exhibition")
    try:
        await h.send("HandsetLifted")
        await h.send("HandsetPlaced")
        assert not h.app.sessions.get(h.sid)
        for _ in range(3):
            await h.send("ButtonPressed", {"button_id": key})
            if key == 6:
                assert h.state.silent_hold_active
                assert h.app.resource_snapshot()["application_active_sessions"] == 1
            h.clock += .08
            await h.send("ButtonReleased", {"button_id": key})
            h.clock += .08
            assert h.state.mode == "idle" and h.state.handset == "down"
            assert not h.state.silent_hold_active and not h.state.silent_mode
            assert h.app.resource_snapshot()["application_active_sessions"] == 0
        assert await h.app.expire_idle_sessions(now=h.app.now() + 400) == []
        await h.send("HandsetLifted")
        assert h.state.mode == "voice_welcome"
        assert h.app.resource_snapshot()["application_active_sessions"] == 1
        await h.send("HandsetPlaced")
        assert h.app.sessions.get(h.sid) is None
    finally:
        await h.app.shutdown_identity()


@pytest.mark.asyncio
async def test_real_quiet_menu_is_still_an_active_visit_with_closed_handset():
    h = Entry("exhibition")
    try:
        await h.send("ButtonPressed", {"button_id": 6})
        h.clock += 1.7
        await h.send("ButtonReleased", {"button_id": 6})
        assert h.state.mode in {"root_menu", "menu_ready"}
        assert h.state.silent_mode and h.state.handset == "down"
        assert h.app.resource_snapshot()["application_active_sessions"] == 1
        await h.send("ButtonPressed", {"button_id": 1})
        assert h.state.mode == "game_menu"
        assert h.app.resource_snapshot()["application_active_sessions"] == 1
    finally:
        await h.app.shutdown_identity()
