"""The real waiting scene must advertise only its canonical button actions."""
import asyncio

import pytest

from app.foundation.config import Settings
from app.foundation.stand import HardwareIntegrationStand
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter


@pytest.mark.asyncio
@pytest.mark.parametrize("cue_event", [None, "AudioCompleted", "AudioFailed", "SpeechStarted"])
async def test_generation_wait_controls_follow_canonical_actions_across_cue_boundaries(cue_event):
    app, send, captured, entered, set_block = await _make_verified_app()
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    original_app = stand.application
    stand.application = app
    stand.active_session_id = "story-ctx"
    release = asyncio.Event()
    pending = None
    try:
        state = await enter(app, send)
        set_block(release)
        pending = asyncio.create_task(send("SpeechReceived", {}, "Придумай сказку про белую сову"))
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(app._ux_preparing_queued.wait(), 5)
        owner = app._personal_stories["story-ctx"]
        cue = dict(app._active_audio["story-ctx"])
        assert cue["content_id"] == "PERSONAL_STORY_STARTING"
        if cue_event:
            payload = {**cue, "response_id": cue["content_id"]}
            if cue_event == "SpeechStarted":
                await send("AudioStarted", payload)
            await send(cue_event, payload)

        assert state.mode == "personal_story_generating"
        assert app._personal_stories["story-ctx"] is owner and not pending.done()
        expected = [button for button in range(1, 8)
                    if f"button_{button}" in state.snapshot()["expected_inputs"]]
        assert expected == [7]  # Help is a root action, not a global binding.
        await send("ButtonPressed", {"button_id": 5})
        await send("ButtonReleased", {"button_id": 5})
        assert state.mode == "personal_story_generating" and not pending.done()
        panel = stand.panel_snapshot()
        assert panel["session"]["enabled_buttons"] == expected
        assert len(captured) == 1
    finally:
        release.set()
        if pending is not None:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 3)
        stand.application = original_app
        await stand.aclose()
        await app.shutdown_identity()
