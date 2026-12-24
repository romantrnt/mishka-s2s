"""User path from quiet Home through an information choice to the actual UART frame."""
import asyncio

import pytest

from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
from test_pickup_owner_page_two import phone, lease


def controls(h):
    return tuple(row["slot"] for row in h.state.scene_menu_descriptor["items"])


def digits(h):
    return {BUTTON_DIGIT_ELEMENTS[i][1] for i in controls(h)}


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [1, 2, 3])
async def test_lift_keeps_the_actual_chosen_day_digit_and_restores_page_after_answer(tmp_path, choice):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await advance(.34)
        assert controls(h) == (1, 2, 3)
        await tap(choice)
        ring = lease(h)
        assert ring['content_id'] == 'RINGTONE'
        await edge(0, False)
        assert h.state.pickup_ring_pending and lease(h)['playback_id'] == ring['playback_id']
        # Same welcoming 7-stage pickup wave as normal lift: button 1 -> ... -> full warm hold.
        assert wire.snapshot() == {14, 15}
        await advance(.86)
        assert wire.snapshot() == set(range(18))
        await h.done(ring)
        await advance(.25)
        fill, digit = BUTTON_DIGIT_ELEMENTS[choice]
        current = lease(h)
        assert current["content_id"] == ("TYPED_SCHEDULE", "TYPED_DATE", "TYPED_WEATHER")[choice-1]
        assert wire.snapshot() == digits(h) | {fill}
        assert not {0, 1, 17} & wire.snapshot()
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [1, 2, 3, 7]
        await advance(1.03)
        assert wire.snapshot() == digits(h)
        await tap(choice)
        assert lease(h) == current
        await h.done(current)
        await advance(.3)
        assert not lease(h)
        assert wire.snapshot() == {element for n in controls(h) for element in BUTTON_DIGIT_ELEMENTS[n]}
        await tap(7)
        await advance(.5)
        assert h.state.mode in {"menu_ready", "root_menu"}


@pytest.mark.asyncio
async def test_repeated_day_choice_cannot_cancel_its_own_ring_or_steal_a_replacement(tmp_path):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(7)
        await tap(2)
        first = lease(h)
        await advance(.8)
        await tap(2)
        assert lease(h) == first and h.state.pending_tool == 'date'
        await tap(3)
        new = lease(h)
        assert new['content_id'] == 'RINGTONE' and new['playback_id'] != first['playback_id']
        assert h.state.pending_tool == 'weather'
        await h.done(first)
        assert lease(h) == new
        await edge(0, False)
        await h.done(new)
        assert lease(h)['content_id'] == 'TYPED_WEATHER'
        await tap(7)
        await advance(.5)
        assert h.state.mode in {"menu_ready", "root_menu"}


@pytest.mark.asyncio
async def test_slow_date_render_has_feedback_before_synthesis_and_cannot_relight_after_hangup(tmp_path, monkeypatch):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await tap(2)
        ring = lease(h)
        # The invitation already ended. Lifting plays one crisp WELCOME_RING strike
        # with day_answer breathing, then renders the date on completion.
        await h.done(ring)
        entered, release = asyncio.Event(), asyncio.Event()
        render = h.app._render_typed_audio

        async def delayed(*args, **kwargs):
            entered.set()
            await release.wait()
            return await render(*args, **kwargs)

        monkeypatch.setattr(h.app, '_render_typed_audio', delayed)
        await edge(0, False)
        welcome = lease(h)
        assert h.state.pickup_ring_pending and welcome["content_id"] == "WELCOME_RING"
        work = asyncio.create_task(h.done(welcome))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await advance(.45)
            assert wire.snapshot() == digits(h) | {13}
            assert h.stand.panel_snapshot()["audio_status"] == 'preparing'
            assert not lease(h)
            # Both edge helpers wait for the same in-flight task. The
            # hardware down event legitimately cancels that pending lift.
            down = asyncio.create_task(edge(0, True))
            try:
                for _ in range(150):
                    await asyncio.sleep(.01)
                    if h.state is None or h.state.handset == "down":
                        break
                assert h.state is None or h.state.handset == "down"
            finally:
                release.set()
                results = await asyncio.wait_for(asyncio.gather(down, work, return_exceptions=True), 4)
                assert all(not isinstance(v, BaseException) or isinstance(v, asyncio.CancelledError) for v in results)
        finally:
            release.set()
            if not work.done():
                await asyncio.wait_for(work, 4)
        await advance(.6)
        assert not wire.snapshot() and not lease(h)
        assert h.state is None or h.state.mode == 'idle'
        assert h.stand.panel_snapshot()["audio_status"] not in {"preparing", "queued", "playing"}


@pytest.mark.asyncio
@pytest.mark.parametrize('button', [2, 3, 7])
async def test_action_during_lift_tail_uses_only_latest_choice(tmp_path, button):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(7)
        await tap(2)
        ring = lease(h)
        await edge(0, False)
        await advance(.62)
        assert h.state.pickup_ring_pending
        await tap(button)
        if button == 2:
            assert lease(h) == ring and h.state.pickup_ring_pending
        else:
            assert not h.state.pickup_ring_pending
            assert h.state.handset_invitation is None
            assert h.state.pending_tool is None
        await h.done(ring)
        await advance(.45)
        if button == 7:
            assert h.state.mode in {"menu_ready", "root_menu"}
            assert not h.state.handset_invitation and not h.state.pending_tool
        else:
            assert lease(h)["content_id"] == {2: "TYPED_DATE", 3: "TYPED_WEATHER"}[button]
            assert h.stand.lighting_output.adapter.transport.snapshot() == digits(h) | {BUTTON_DIGIT_ELEMENTS[button][0]}


@pytest.mark.asyncio
async def test_day_ring_can_be_requested_again_after_it_ended_then_hangup_forgets_choice(tmp_path):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(7)
        await tap(2)
        ring = lease(h)
        await h.done(ring)
        await advance(.7)
        assert not lease(h)
        await tap(2)
        other = lease(h)
        assert other["content_id"] == "RINGTONE" and other["playback_id"] != ring["playback_id"]
        await edge(0, False)
        await h.done(other)
        assert lease(h)["content_id"] == "TYPED_DATE"
        await edge(0, True)
        await advance(.7)
        assert not lease(h)
        await tap(6, 5.3)
        await advance(.8)
        await tap(7)
        assert not lease(h) and not h.state.pending_tool
        await tap(2)
        assert lease(h)["content_id"] == "RINGTONE"
        await h.done(other)
        assert h.state.pending_tool == "date"
        assert lease(h)["content_id"] == "RINGTONE"

@pytest.mark.asyncio
async def test_synthetic_personal_schedule_has_the_same_key_but_no_private_panel_facts(tmp_path, monkeypatch):
    import json
    from test_expo_phone_typed import expo_card
    import test_profile_onboarding

    names = ("Синтетическая встреча",)
    monkeypatch.setattr(test_profile_onboarding, "card", lambda age: expo_card(age, names))
    async with phone(tmp_path, card=True, stream=False) as (h, tap, edge, advance, events):
        wire = h.stand.lighting_output.adapter.transport
        await tap(7)
        await tap(1)
        ring = lease(h)
        assert h.state.pending_tool == 'card_doctors'
        # The observer needs the public choice, never its private resolver.
        panel = h.stand.panel_snapshot()['canonical_state']
        assert panel['pending_information_kind'] == 'schedule'
        assert 'card_doctors' not in json.dumps(panel)
        await advance(.65)
        await tap(1)
        assert lease(h) == ring
        await edge(0, False)
        await advance(.86)
        assert wire.snapshot() == set(range(18))
        await h.done(ring)
        await advance(.45)
        selected = lease(h)
        assert selected["content_id"] == "TYPED_CARD_DOCTORS"
        assert wire.snapshot() == digits(h) | {14}
        await tap(1)
        assert lease(h) == selected
        assert names[0] not in json.dumps(h.stand.panel_snapshot(), ensure_ascii=False)
        await tap(7)
        assert not h.state.pending_tool
        await h.done(selected)
        assert lease(h).get('content_id') != "TYPED_CARD_DOCTORS"
