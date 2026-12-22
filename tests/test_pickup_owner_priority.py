"""Intentional safety and operator signal keep priority over a sound owner."""
import pytest
from app.foundation.domain import Event
from test_pickup_owner_page_two import phone, select, pickup, lease, stale


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("urgent", [False, True])
async def test_real_request_preempts_owned_invitation(tmp_path, urgent):
    async with phone(tmp_path, page_two=True) as (h, tap, edge, advance, events):
        _, first = await select(h, tap, advance, 2)
        ring = await pickup(h, edge, advance, first)
        kind = "urgent_safety" if urgent else "help_requested"
        result = await h.app.receive_async(
            Event("SpeechReceived", "stand", 1, 1., "fixture", {}, "safety-preemption"),
            "Мне трудно дышать" if urgent else "Позови взрослого",
        )
        assert result["reason"] == kind
        initial = h.stand.operator.snapshot()["alert"]
        assert initial["kind"] == kind
        assert h.state.mode == "safety_stop"
        assert not h.state.pickup_ring_pending
        assert h.state.pending_mode is h.state.active_story_id is h.state.handset_invitation is None
        await stale(h, first)
        await stale(h, ring)
        assert h.stand.operator.snapshot()["alert"] == initial
        assert h.state.mode == "safety_stop" and h.state.active_story_id is None


@pytest.mark.parametrize("action", ["hold_one", "short_five", "playback_failed"])
async def test_permitted_story_continues_after_busy_control_or_optional_ring_failure(tmp_path, action):
    async with phone(tmp_path, page_two=True) as (h, tap, edge, advance, events):
        source, first = await select(h, tap, advance, 2)
        if action == "hold_one":
            await edge(1, True)
        if action == "short_five":
            await tap(5)
        if action == "playback_failed":
            h.stand._audio_event_sequence += 1
            now = h.harness.clock.now()
            failed = await h.app.receive_async(Event(
                "AudioFailed", "stand", h.stand._audio_event_sequence, now, "simulator_audio",
                {**first, "response_id": "RINGTONE", "error_code": "synthetic"},
                "synthetic-audio-failure", now,
            ))
            assert failed["reason"] == "handset_ring_failed"
            assert h.state.mode == "awaiting_handset" and h.state.pending_mode == "fixed_story_playing"
        else:
            assert lease(h) == first
        await edge(0, False)
        assert events[-1] == "fixed_story_started_after_handset"
        if action == "hold_one":
            await edge(1, False)
        assert h.state.mode == "fixed_story_playing"
        assert h.state.active_story_id == lease(h)["content_id"] == source[1][1]
        assert h.stand.operator.snapshot()["alert"] is None
        await stale(h, first)
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == source[1][1]
