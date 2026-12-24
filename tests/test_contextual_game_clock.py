"""A nested active game pauses the caller's technical clock, not engagement idle."""
from types import SimpleNamespace
import time

import pytest

from app.foundation import s2s
from test_contextual_game_flow import Harness


@pytest.mark.asyncio
async def test_long_active_game_preserves_remaining_caller_time_without_reset(monkeypatch):
    h = Harness(band="6-7")
    # Replace only this module binding; asyncio's real clock remains untouched.
    clock = SimpleNamespace(**vars(time))
    clock.monotonic = lambda: h.clock
    monkeypatch.setattr(s2s, "time", clock)
    try:
        context = h.app._bounded_dialogue_context(h.state.session_id)
        context.started_at = h.clock - 40
        await h.send("SpeechReceived", text="Какого цвета солнце?")
        await h.launch("free_lights")
        for button in (2, 3):
            h.clock += 75
            before = h.state.state_version
            press_time = h.clock
            press, release = await h.key(button)
            assert press["reason"] == "game_free_play" and release["reason"] == "game_released"
            assert h.state.state_version == before
            assert h.app._engagement_owners[h.state.session_id]["deadline"] == press_time + h.app.engagement_wait_seconds
        assert h.state.mode == "game_active"
        await h.key(7, duration=6)
        await h.done()
        restored = h.app.conversation_contexts[h.state.session_id]
        assert 40 <= h.clock - restored.started_at < 41
        turns = restored.turns
        await h.send("SpeechReceived", text="А какого цвета трава?")
        assert h.state.mode == "bear_dialogue"
        assert h.app.conversation_contexts[h.state.session_id].turns == turns + 1
        # Retained pre-game elapsed time expires only this generation window.
        h.clock += 81
        previous = h.app.conversation_contexts[h.state.session_id]
        history, owner, calls = list(previous.history), previous._owner, len(h.model.calls)
        await h.send("SpeechReceived", text="Давай ещё поговорим")
        current = h.app.conversation_contexts[h.state.session_id]
        assert h.state.mode == "bear_dialogue" and len(h.model.calls) == calls + 1
        assert current.turns == 1 and current.started_at == h.clock and current._owner == owner
        assert current.history[:-1] == history and not h.app._game_callers
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_only_admitted_free_light_plays_refresh_engagement():
    h = Harness(band="6-7")
    try:
        await h.launch("free_lights")
        sid = h.state.session_id
        h.clock += 15
        version = h.state.state_version
        result = await h.send("ButtonPressed", {"button_id": 2})
        assert result["reason"] == "game_free_play" and h.state.state_version == version
        deadline = h.app._engagement_owners[sid]["deadline"]
        assert deadline == h.clock + h.app.engagement_wait_seconds
        h.clock += 1
        for edge in ("ButtonPressed", "ButtonHeld", "ButtonReleased"):
            r = await h.send(edge, {"button_id": 2})
            assert r["reason"] != "game_free_play"
            assert h.app._engagement_owners[sid]["deadline"] == deadline
        h.clock += 1
        assert (await h.send("ButtonPressed", {"button_id": 7}))["reason"] == "game_exit_pending"
        assert h.app._engagement_owners[sid]["deadline"] == deadline
        h.clock += .08
        assert (await h.send("ButtonReleased", {"button_id": 7}))["reason"] == "game_free_play"
        assert h.app._engagement_owners[sid]["deadline"] == h.clock + h.app.engagement_wait_seconds
        # Contextual seven may own a gesture revision; activity renewal
        # itself does not add a separate semantic revision.
        assert h.state.mode == "game_active"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_quiet_free_lights_keep_waiting_window_while_child_plays():
    from test_quiet_game_feedback_owner import phone
    async with phone() as (h, _, state, edge, advance, tap, silence):
        await tap(1)
        await advance(.09)
        assert (await tap(1))[0]["reason"] == "game_started"
        app, sid = h.stand.application, state().session_id
        for button in (2, 3):
            await advance(75)
            press_time = h.clock.now()
            assert (await edge(button, True))["reason"] == "game_free_play"
            assert app._engagement_owners[sid]["deadline"] == press_time + app.engagement_wait_seconds
            await advance(.08)
            assert (await edge(button, False))["reason"] != "game_free_play"
            assert app._engagement_owners[sid]["deadline"] == press_time + app.engagement_wait_seconds
            assert not state().interaction_idle
            await silence()
        assert state().mode == "game_active"
