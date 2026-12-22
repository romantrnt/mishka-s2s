"""Synthetic HID edges through the stand, with a simulated serial transport."""
import pytest

from test_pickup_owner_page_two import enabled, lease, phone, stale


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("key,phase", [(4, "down"), (6, "down"), (4, "pickup"), (6, "pickup"), (4, "active")])
async def test_double_back_does_not_open_my_day(tmp_path, key, phase):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        if phase == "active":
            await edge(0, False)
            await h.done()
        await tap(key)
        if phase == "pickup":
            await edge(0, False)
        await advance(.08)
        expected_mode = "awaiting_handset" if phase == "down" else ("support_menu" if key == 4 else "bear_dialogue")
        assert h.state.mode == expected_mode
        previous = lease(h)
        await tap(7)
        await advance(.04)
        root = "menu_ready" if phase == "down" else "root_menu"
        assert h.state.mode == root
        menu_audio = lease(h)
        await tap(7)
        assert h.state.mode == root
        assert "submenu_back_bounce_ignored" in events
        assert lease(h) == menu_audio
        assert h.state.pending_mode is None
        assert enabled(h) == list(range(1, 8))
        assert set(h.state.expected_inputs) == (
            {f"button_{n}" for n in range(1, 8)}
            | ({"handset_up"} if phase == "down" else {"speech", "handset_down"}))
        if phase != "active":
            await stale(h, previous)
        await advance(.7)
        await tap(7)
        assert h.state.mode == "schedule_weather"


@pytest.mark.parametrize("key", [1, 2, 3, 4, 6, 7])
async def test_back_restores_root_controls_and_accepts_a_different_key(tmp_path, key):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        await edge(0, False)
        await h.done()
        await tap(key)
        await advance(.08)
        await tap(7)
        assert h.state.mode == "root_menu"
        assert set(h.state.expected_inputs) == {*(f"button_{n}" for n in range(1, 8)), "speech", "handset_down"}
        assert enabled(h) == list(range(1, 8))
        await advance(.04)
        await tap(2 if key == 1 else 1)
        assert h.state.mode == ("fixed_story_menu" if key == 1 else "game_menu")


async def test_cancel_pending_story_then_immediately_leave_chooser(tmp_path):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        await tap(2)
        await tap(1)
        assert h.state.mode == "awaiting_handset"
        await tap(7)
        assert h.state.mode == "fixed_story_menu"
        await advance(.04)
        await tap(7)
        assert h.state.mode == "root_menu"
        await advance(.04)
        await tap(7)
        assert h.state.mode == "root_menu"
        assert "submenu_back_bounce_ignored" in events


async def test_held_back_returns_silent_lights_once_then_allows_day(tmp_path):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        wire = h.app.led.output.adapter.transport
        home_lights = wire.snapshot()
        await tap(4)
        assert h.state.mode == "awaiting_handset"
        await tap(7, duration=1.2)
        assert h.state.mode == "menu_ready"
        assert not lease(h)
        assert wire.snapshot() == home_lights
        await advance(.04)
        await tap(7)
        assert h.state.mode == "schedule_weather"
