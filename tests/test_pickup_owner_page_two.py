"""Owned ring routing. No hardware, interaction with users or external speech provider."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.s2s import PCMPlaybackResult
from app.foundation.stand import UARTLEDController
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire
from test_panel_session_actions import PanelStand


pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def phone(tmp_path, *, card=False, page_two=False, stream=True):
    """Real HID event path and UART encoder. The panel and the wire are fixtures."""
    h = PanelStand(tmp_path, identity=card)
    if page_two:
        # The published catalogue has five entries. Add two synthetic slots up
        # front so the last two original assets are still selected on page 2.
        fixtures = h.app.canonical_runtime.stories.stories
        assert len(fixtures) == 5
        first = next(iter(fixtures.values()))
        extended = {f"test_story_{i}": dict(first, display_title=f"Тестовая сказка {i}") for i in [1, 2]}
        h.app.canonical_runtime.stories.stories = {**extended, **fixtures}

    stand, clock = h.stand, h.harness.clock

    async def consume(chunks, *, on_chunk, owner_current):
        total = count = 0
        async for part in chunks:
            assert owner_current()
            await on_chunk(count, part)
            count += 1
            total += len(part.samples)
        return PCMPlaybackResult(0, total, bool(total), bool(total))

    if stream:
        h.app.audio._private_stream_play = stand._headless_pcm_stream_play
        stand.playback.play_stream = consume
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire)
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    stand.lighting_output = out
    h.app.led = UARTLEDController(None, output=out, monotonic_now=clock.now, background_scheduler=False)
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter("/synthetic-only", lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)
    events = []
    inject = stand.inject_physical

    async def record(payload):
        response = await inject(payload)
        events.append(response["reason"])
        return response

    stand.inject_physical = record

    async def edge(key, down):
        hid.feed_key(key + 1 if key else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)
        out.flush()

    async def advance(seconds):
        end = clock.now() + seconds
        while clock.now() < end - 1e-8:
            clock.advance(min(.05, end - clock.now()))
            await h.app.expire_identity_leases()
            h.app.led.advance_effects(clock.now())
            await h.app.flush_welcome_timers()
            await h.app.flush_silent_hold_timers()
            await h.app.flush_game_timers()
        out.flush()

    async def tap(key, duration=.08):
        await edge(key, True)
        await advance(duration)
        await edge(key, False)

    try:
        if card:
            from test_profile_onboarding import card as fixture_card
            h.client.value = fixture_card(age=5)
            h.client.events.append({"kind": "patient_ready"})
            await h.boundary.step()
            assert h.state.profile_status == "identified"
        await tap(6, 5.2)
        assert h.state.mode == "menu_ready"
        await advance(.82)
        yield h, tap, edge, advance, events
    finally:
        await h.close()
        out.close()
        adapter.close()


def lease(h):
    return dict(h.app._active_audio.get("stand", {}))


def enabled(h):
    return h.stand.panel_snapshot()["session"]["enabled_buttons"]


def page(h):
    d = h.state.scene_menu_descriptor
    return d.get("page"), [i["id"] for i in d.get("items", ())], enabled(h)


def assert_owned(h, target, pending, audio):
    assert h.state.mode == "awaiting_handset"
    assert h.state.active_story_id == target
    assert h.state.pending_mode == pending
    assert h.state.active_audio_id == audio
    assert enabled(h) == [7]


async def stale(h, callback):
    """A late callback must not re-own the story or the next menu's audio."""
    before = lease(h)
    result = await h.done(callback)
    assert result["reason"] == "stale_exhibition_audio_completion"
    assert before == lease(h)


async def select(h, tap, advance, slot):
    await tap(2)
    await advance(.36)
    await tap(6)
    await advance(.36)
    source = page(h)
    assert source[0] == 1 and len(source[1]) == 2 and source[2] == [1, 2, 6, 7]
    await tap(slot)
    await advance(.08)
    first = lease(h)
    assert first["content_id"] == "RINGTONE"
    assert_owned(h, source[1][slot - 1], "fixed_story_playing", "RINGTONE")
    return source, first


async def pickup(h, edge, advance, first):
    await edge(0, False)
    await advance(.12)
    current = lease(h)
    assert current.get("content_id") not in ("RINGTONE", "WELCOME_RING")
    assert h.state.mode != "awaiting_handset" and not h.state.pickup_ring_pending
    return current


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("window", ["down", "up"])
@pytest.mark.parametrize("button", [7, 1, 3])
async def test_page_two_owns_one_invitation_across_lift(tmp_path, card, slot, window, button):
    async with phone(tmp_path, card=card, page_two=True) as (h, tap, edge, advance, events):
        source, first = await select(h, tap, advance, slot)
        wanted = source[1][slot - 1]
        if window == "up":
            started = await pickup(h, edge, advance, first)
            assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == wanted
            assert started["content_id"] == wanted
            events.clear()
            await tap(button)
            if button == 7:
                assert h.state.mode in {"fixed_story_menu", "fixed_story_choice_wave"}
                assert h.state.pending_mode is h.state.active_story_id is h.state.handset_invitation is None
                await stale(h, first)
                await stale(h, started)
                await advance(.64)
                assert h.state.active_audio_id != wanted
            else:
                assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == wanted
                assert lease(h) == started
                await stale(h, first)
                await stale(h, dict(first, playback_id="different-playback"))
                assert h.state.mode == "fixed_story_playing" and lease(h) == started
            return
        events.clear()
        await tap(button)
        if button == 7:
            assert events[0] == "handset_wait_cancelled"
            assert h.state.mode == "fixed_story_menu" and page(h) == source
            assert h.state.pending_mode is h.state.active_story_id is h.state.handset_invitation is None
            assert not h.state.pickup_ring_pending
            await stale(h, first)
            await advance(.64)
            assert h.state.mode == "fixed_story_menu" and page(h) == source
            assert h.state.active_audio_id != wanted
            assert h.state.pending_mode is h.state.active_story_id is None
        else:
            assert_owned(h, wanted, "fixed_story_playing", first["content_id"])
            assert lease(h) == first
            assert (await h.done(first))["reason"] == "handset_ring_finished"
            await stale(h, first)
            assert_owned(h, wanted, "fixed_story_playing", None)
            await edge(0, False)
            assert events[-1] == "fixed_story_started_after_handset"
            assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == wanted
            assert h.state.pending_mode is h.state.handset_invitation is None
            assert not h.state.pickup_ring_pending and lease(h)["content_id"] == wanted
            await stale(h, first)
            assert h.state.mode == "fixed_story_playing" and lease(h)["content_id"] == wanted


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("cancel", [True, False])
async def test_page_two_legitimate_hangup_or_launch(tmp_path, card, slot, cancel):
    async with phone(tmp_path, card=card, page_two=True) as (h, tap, edge, advance, events):
        source, first = await select(h, tap, advance, slot)
        wanted = source[1][slot - 1]
        started = await pickup(h, edge, advance, first)
        await stale(h, dict(first, playback_lease="expired-invitation"))
        if cancel:
            await edge(0, True)
            assert not lease(h)
            await stale(h, started)
            await stale(h, first)
            assert not lease(h) and h.state is None
            await edge(0, False)
            assert h.state.mode == "voice_welcome"
            assert h.state.pending_mode is h.state.active_story_id is None
            await stale(h, first)
            assert h.state.mode == "voice_welcome"
        else:
            assert h.state.mode == "fixed_story_playing"
            assert h.state.active_story_id == wanted and started["content_id"] == wanted
            await stale(h, first)
            assert h.state.mode == "fixed_story_playing" and lease(h)["content_id"] == wanted


@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("button", [5, 7])
async def test_home_five_and_seven_remain_local(tmp_path, card, button):
    async with phone(tmp_path, card=card) as (h, tap, edge, advance, events):
        await tap(button)
        if button == 5:
            assert h.state.mode == "wellbeing_check" and enabled(h) == [7]
            assert h.stand.operator.snapshot()["alert"]["kind"] == "help_button"
            await tap(7)
            assert h.state.mode == "root_menu"
            assert h.stand.operator.snapshot()["alert"] is None
        else:
            assert h.state.mode == "schedule_weather"
            assert h.stand.operator.snapshot()["alert"] is None


@pytest.mark.parametrize("route", ["21", "31", "36", "4", "6"])
@pytest.mark.parametrize("button", [1, 5, 7])
async def test_default_catalogues_keep_original_owner(tmp_path, route, button):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        if route == "36":
            # This route selects individual generation, now advertised only when capable.
            # Keep the ring ownership assertions on a genuinely available fixture action.
            from test_personal_story_service import engine
            fixture = engine('4-5')
            h.app.bounded_s2s.llm = fixture.llm
            h.app.bounded_s2s.response_validator = fixture.response_validator
        for ch in route:
            source = h.state.mode
            await tap(int(ch))
            await advance(.36)
        first = lease(h)
        selected = h.state.active_story_id
        pending = h.state.pending_mode
        assert pending and first["content_id"] == "RINGTONE"
        # While still on-hook waiting for lift, stray buttons cannot hijack the owner;
        # Back (7) cancels cleanly.
        await tap(button)
        if button == 7:
            assert h.state.mode == source
            assert h.state.pending_mode is h.state.active_story_id is h.state.pending_story_theme is None
            await stale(h, first)
        else:
            assert_owned(h, selected, pending, "RINGTONE")
            assert lease(h) == first
            # Lifting immediately enters the original selected mode without a second ring.
            started = await pickup(h, edge, advance, first)
            assert started["content_id"] not in ("RINGTONE", "WELCOME_RING")
            await stale(h, first)
        await stale(h, dict(first, playback_lease="expired-invitation"))
        assert h.stand.operator.snapshot()["alert"] is None



@pytest.mark.parametrize("slot", [1, 2])
async def test_back_does_not_depend_on_menu_narration_rendering(tmp_path, slot):
    # The panel fixture has a renderer but no PCM stream sink. Exercise that
    # failure separately from the successful narration path.
    async with phone(tmp_path, page_two=True, stream=False) as (h, tap, edge, advance, events):
        source, first = await select(h, tap, advance, slot)
        started = await pickup(h, edge, advance, first)
        events.clear()
        await tap(7)
        assert h.state.mode in {"fixed_story_menu", "fixed_story_choice_wave"}
        assert h.state.pending_mode is h.state.active_story_id is h.state.handset_invitation is None
        await stale(h, first)
        await stale(h, started)
        assert h.state.mode in {"fixed_story_menu", "fixed_story_choice_wave"}
