"""No patient data, network, or physical device. Real panel and playback owners."""
import asyncio

import pytest

from test_panel_session_actions import PanelStand
from test_pickup_owner_page_two import phone, lease


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
async def test_first_panel_before_any_input_shows_only_real_hold_then_the_whole_home(tmp_path, card):
    h = PanelStand(tmp_path, identity=card)
    try:
        assert not h.app.sessions.get("stand") and h.state is None
        for _ in range(2):
            snapshot = h.stand.panel_snapshot()
            assert snapshot["session"]["state"] == "NONE"
            assert snapshot["session"]["enabled_buttons"] == [6]
            assert snapshot["simulator"]["session"]["session_actions"] == ["start"]
            assert [b["id"] for b in snapshot["simulator"]["devices"]["buttons"] if b["enabled"]] == [6]
            assert not h.app.sessions.get("stand") and h.state is None
            assert not any(snapshot["physical_lighting"].values())
        await h.edge(6)
        await h.harness.advance(1.45)
        await h.app.flush_silent_hold_timers()
        await h.edge(6, "release")
        assert h.state.mode == "menu_ready" and h.state.silent_mode and not h.state.audio_open
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == list(range(1, 8))
        assert not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [1, 2, 3])
async def test_pending_answer_supersedes_drained_invitation_on_panel(tmp_path, monkeypatch, choice):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, _):
        await tap(7)
        await advance(.36)
        await tap(choice)
        ring = lease(h)
        assert ring['content_id'] == 'RINGTONE'
        await edge(0, False)
        await advance(.45)
        assert h.state.pickup_ring_pending and lease(h) == ring
        started, release = asyncio.Event(), asyncio.Event()
        render = h.app._render_typed_audio

        async def delayed(*args, **kwargs):
            started.set()
            await release.wait()
            return await render(*args, **kwargs)

        monkeypatch.setattr(h.app, "_render_typed_audio", delayed)
        terminal = asyncio.create_task(h.done(ring))
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert h.state.active_audio_id.startswith("TYPED_")
            assert h.state.playback_lease != ring["playback_lease"]
            panel = h.stand.panel_snapshot()
            assert panel["lighting_effects"]["phase"] == "day_answer"
            assert panel["audio_status"] == "preparing", (
                lease(h).get("content_id"), h.state.audio_status, panel["audio_status"])
            assert "ring_phase" not in panel["canonical_state"]
            assert panel["session"]["enabled_buttons"] == [1, 2, 3, 7]
        finally:
            release.set()
            await asyncio.wait_for(terminal, 3)
        assert h.stand.panel_snapshot()["audio_status"] == "queued"
        answer = lease(h)
        await h.done(ring)
        assert lease(h) == answer
        await h.done(answer)
        assert h.stand.panel_snapshot()["audio_status"] == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [2, 4, 5, 1, 3])
@pytest.mark.parametrize("band", ["1-3","4-5","6-7"])
async def test_keyboard_game_shows_real_actions_instead_of_a_noop_or_a_stuck_selector(tmp_path, slot, band):
    from app.foundation.game_engine import game_answer_buttons
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        h.state.age_band=band
        await h.key(1)
        await h.edge(slot)
        await h.edge(slot, "release")
        assert h.state.mode == "game_active"
        engine = h.state.game_engine_state
        run_id = engine.run_id
        expected = sorted({*game_answer_buttons(engine), 7})
        # For the youngest cohort the visual games retain four easy
        # answers plus hold-to-exit. Older cohorts can really play 5–7.
        assert engine.age_band==band
        if slot==1 or band!="1-3":
            assert expected == list(range(1, 8))
        else:
            assert expected == [1, 2, 3, 4, 7]
        for lifted in (False, True):
            if lifted:
                await h.simulator.action({"action": "handset", "state": "up"})
            snapshot = h.stand.panel_snapshot()
            assert snapshot["session"]["enabled_buttons"] == expected
            assert [b["id"] for b in snapshot["simulator"]["devices"]["buttons"] if b["enabled"]] == expected
            assert h.state.game_engine_state.run_id == run_id
            assert not h.state.game_engine_state.held
        if slot in (2, 4, 5):
            await h.key(7)
            assert h.state.mode == "game_active"
            await h.edge(7, "press")
            await h.harness.advance(1.6)
            await h.app.flush_game_timers()
            await h.edge(7, "release")
            assert h.state.mode == "game_menu"
            assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [1, 2, 3, 4, 5, 7]
    finally:
        await h.close()
