"""Synthetic HID, binary serial transport and actual headless microphone queue."""
import asyncio
from dataclasses import replace
import time

import pytest

from app.foundation.s2s import EnergyVADAdapter
from app.foundation.stand import HEADLESS_OUTPUT_TAIL_S
from test_pickup_owner_page_two import phone, lease

pytestmark = pytest.mark.asyncio
WIDE = {14, 13, 10, 9, 6, 3, 1, 4}
BEAR = {3, 4}


async def enter(h, tap, edge, advance, route):
    await tap(6 if route == 6 else 4)
    ring = lease(h)
    assert ring["content_id"] == "RINGTONE"
    await edge(0, False)
    await advance(.45)
    await h.done(ring)
    if route != 6:
        assert h.state.mode == "support_menu"
        await tap(route)
    assert h.state.mode == "bear_dialogue"
    assert lease(h)["content_id"] == ("CLINIC_INTRO" if route == 1 else "DIALOGUE_INTRO")
    assert bool(h.state.support_conversation_choice) == (route != 6)
    stand = h.stand
    stand.settings = replace(stand.settings, headless_turn_taking=True)
    stand.hardware_mode = "physical"
    stand.native_echo = None
    h.app.s2s_audio.vad = EnergyVADAdapter()
    stand._headless_audio_queue = asyncio.Queue()
    stand._headless_audio_status = {"state": "active"}
    assert stand._headless_turn_taking_enabled()
    return stand._headless_output_started("stand")


async def mic(stand):
    stand._headless_audio_queue.put_nowait(None)
    await asyncio.wait_for(stand._headless_audio_worker(), timeout=2)


@pytest.mark.parametrize("route", [6, 1, 2, 3])
@pytest.mark.parametrize("elapsed", [.2, .95, 1.3])
async def test_turn_invitation_waits_for_real_admission_even_on_falling_breath(tmp_path, route, elapsed):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, _):
        stand = h.stand
        wire = stand.lighting_output.adapter.transport
        try:
            owner = await enter(h, tap, edge, advance, route)
            await advance(elapsed)
            assert h.app.runtime_status["dialogue_lighting_phase"] == "output"
            speaking = wire.snapshot()
            speaking_generation = h.app.led.exhibition_effects.generation
            assert h.app.led.exhibition_effects.effect == "steady"
            t = time.monotonic()
            stand._headless_output_finished(owner)
            assert HEADLESS_OUTPUT_TAIL_S == .55 and stand._headless_output_resume_at >= t + .55
            await h.done()
            stand.lighting_output.flush()
            assert stand._pending_listening and wire.snapshot() == speaking
            assert h.app.led.exhibition_effects.generation == speaking_generation
            assert h.app.led.exhibition_effects.effect == "steady"
            # The accepted wide DIALOGUE_INTRO holds its shape and is steady;
            # only CLINIC_INTRO remains focused on the bear. Breathing starts
            # after native admission in both, not after AudioCompleted alone.
            assert speaking == (BEAR if route == 1 else WIDE)
            assert not stand._headless_audio_accepting()
            stand._enqueue_headless_audio_frame((0.,)*512)
            assert stand._headless_audio_queue.empty()
            # No timer or control event may stand in for a real accepted microphone block.
            stand._headless_output_resume_at = time.monotonic() - .01
            assert stand._headless_audio_accepting()
            assert wire.snapshot() == speaking
            cursor = len(wire.lines)
            stand._enqueue_headless_audio_frame((0.,)*512)
            await mic(stand)
            stand.lighting_output.flush()
            assert stand._pending_listening is None
            assert h.app.runtime_status["dialogue_lighting_phase"] == "listening"
            assert h.app.led.exhibition_effects.effect == "breathing"
            assert h.app.led.exhibition_effects.generation > speaking_generation
            assert wire.snapshot() == WIDE
            rising = {channel: ms for channel, on, ms in
                      (map(int, line.split(b',')) for line in wire.lines[cursor:]) if on}
            assert set(rising) >= WIDE - speaking
            assert set(rising.values()) <= {180}
            await advance(.12)
            assert wire.snapshot() == WIDE
            await advance(2.1)
            assert wire.snapshot() <= WIDE and 4 in wire.snapshot()
        finally:
            stand.hardware_mode = "simulator"


@pytest.mark.parametrize("exit_key", [0, 7])
async def test_revoked_microphone_block_cannot_relight_a_departed_conversation(tmp_path, exit_key):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, _):
        stand = h.stand
        wire = stand.lighting_output.adapter.transport
        try:
            owner = await enter(h, tap, edge, advance, 2)
            stand._headless_output_finished(owner)
            await h.done()
            assert stand._pending_listening
            stand._headless_output_resume_at = time.monotonic() - .01
            stand._enqueue_headless_audio_frame((0.,)*512)
            assert not stand._headless_audio_queue.empty()
            if exit_key:
                await tap(7)
            else:
                await edge(0, True)
            if exit_key:
                assert h.state.mode == "root_menu"
            else:
                assert h.state is None
            before = wire.snapshot()
            await mic(stand)
            stand.lighting_output.flush()
            assert wire.snapshot() == before and before != WIDE
            if not exit_key:
                assert not before
        finally:
            stand.hardware_mode = "simulator"


@pytest.mark.parametrize("terminal", ["admit", "hangup"])
async def test_safe_support_defers_listening_until_the_actual_microphone_owner(tmp_path, terminal):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, _):
        stand = h.stand
        wire = stand.lighting_output.adapter.transport
        try:
            owner = await enter(h, tap, edge, advance, 6)
            # Finish the actual entry prompt, then install the safe-support
            # scene on the same real stand/capture binding. No audio device is used.
            await h.done()
            state = h.state
            state.mode = h.app.sessions.get("stand").current_node = "support_intake"
            state.safety_severity = "none"
            state.state_version += 1
            stand._pending_listening = None
            await h.app._set_dialogue_lighting_phase("stand", "output")
            stand.lighting_output.flush()
            speaking = wire.snapshot()
            generation = h.app.led.exhibition_effects.generation
            await h.app._set_dialogue_lighting_phase("stand", "listening")
            stand.lighting_output.flush()
            assert stand._pending_listening == stand._listening_owner("stand", state)
            assert h.app.runtime_status["dialogue_lighting_phase"] == "output"
            assert h.app.led.exhibition_effects.generation == generation
            assert wire.snapshot() == speaking
            assert not stand._headless_audio_accepting()
            # A denied callback cannot consume the pending owner.
            assert await h.app._set_dialogue_lighting_phase("stand", "listening", current=lambda: False) is None
            assert stand._pending_listening == stand._listening_owner("stand", state)
            stand._headless_output_finished(owner)
            stand._headless_output_resume_at = time.monotonic() - .01
            assert stand._headless_audio_accepting()
            stand._enqueue_headless_audio_frame((0.,) * 512)
            assert not stand._headless_audio_queue.empty()
            if terminal == "hangup":
                await edge(0, True)
                before = wire.snapshot()
                await mic(stand)
                stand.lighting_output.flush()
                assert wire.snapshot() == before == set()
                assert h.state is None
            else:
                await mic(stand)
                stand.lighting_output.flush()
                assert stand._pending_listening is None
                assert h.app.runtime_status["dialogue_lighting_phase"] == "listening"
                assert h.app.led.exhibition_effects.effect == "breathing"
                assert h.app.led.exhibition_effects.generation > generation
                # Preserve the support-specific fill and help digit, rather
                # than swapping to the wide free-chat listening shape.
                assert wire.snapshot() == speaking
                await advance(1.1)
                assert wire.snapshot() < speaking
        finally:
            stand.hardware_mode = "simulator"
