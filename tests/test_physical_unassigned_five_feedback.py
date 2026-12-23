"""No speech or live stand; real HID normalization and serial host output."""
import pytest
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, SerialLightingAdapter
import test_pickup_owner_page_two as phone_fixture
from test_pickup_owner_page_two import enabled, lease, phone


@pytest.fixture(params=['legacy','fill_color'])
def dialect(request,monkeypatch):
    def adapter(*args,**kwargs):
        return SerialLightingAdapter(*args,**kwargs,digit_mode=request.param)
    monkeypatch.setattr(phone_fixture,'SerialLightingAdapter',adapter)
    return request.param


async def drain_owned_menu(h):
    for _ in range(6):
        current=lease(h)
        if not current:
            return
        await h.done(current)
    raise AssertionError("synthetic menu playback did not settle")


@pytest.mark.asyncio
@pytest.mark.parametrize("case",["day-down","day-up","parked-down","parked-up"])
@pytest.mark.parametrize("repeats",[1,3])
async def test_unassigned_physical_five_does_not_glow_or_open_help(tmp_path,dialect,case,repeats):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        await tap(7)
        assert h.state.mode=="schedule_weather"
        assert 5 not in enabled(h)
        if case.endswith("-up"):
            await edge(0,False)
            await drain_owned_menu(h)
            assert h.state.handset=="up"
        else:
            assert h.state.handset=="down"
        if case.startswith("parked"):
            session=h.stand.active_session_id
            clock=h.harness.clock
            owner=h.app._engagement_owners[session]
            clock.advance(max(0., owner["deadline"]-clock.now())+.001)
            ended=await h.app.expire_engagement_sessions()
            assert [res["reason"] for res in ended]==["interaction_idle"]
            if case == "parked-down":
                assert h.state.mode=="idle" and not h.state.interaction_open and not h.state.silent_mode
            else:
                assert h.state.interaction_idle and h.state.mode=="root_menu"
        else:
            assert not h.state.interaction_idle and h.state.mode=="schedule_weather"
        await advance(.5)
        output=h.stand.lighting_output
        wire=output.adapter.transport
        output.flush()
        fill=BUTTON_FILL_ELEMENTS[5]
        assert fill not in wire.snapshot()
        starting=len(wire.lines)
        original=h.state.mode,h.state.state_version
        events.clear()
        for i in range(repeats):
            if i:
                await advance(.055)  # A genuinely new edge, above the HID edge debounce.
            await tap(5,.08)
        output.flush()
        assert (h.state.mode,h.state.state_version)==original
        assert not h.state.support_alert_kind and h.state.safety_severity=="none"
        notice=h.stand.operator.snapshot()
        assert not notice["alert"] and not notice.get("non_critical_alert")
        assert events.count("button_unassigned") + events.count("exhibition_age_not_ready") == repeats
        new=tuple(frame for frame in wire.lines[starting:] if frame.startswith(f"{fill},".encode()))
        assert not any(frame.split(b",")[1]==b"1" for frame in new), new
        assert fill not in wire.snapshot()


@pytest.mark.asyncio
async def test_normal_non_help_key_still_wakes_same_parked_visit(tmp_path,dialect):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        await tap(7)
        await edge(0,False)
        await drain_owned_menu(h)
        owner=h.app._engagement_owners[h.stand.active_session_id]
        clock=h.harness.clock
        clock.advance(owner["deadline"]-clock.now()+.001)
        assert await h.app.expire_engagement_sessions()
        assert h.state.handset=="up" and h.state.interaction_idle
        parked=h.state
        await tap(1)
        assert h.state is parked and h.state.mode=="game_menu" and not h.state.interaction_idle
        assert not h.stand.operator.snapshot()["alert"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hook",["quiet","lifted"])
async def test_assigned_story_five_selects_exact_existing_item_without_help(tmp_path,dialect,hook):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        if hook=="lifted":
            await edge(0,False)
            await drain_owned_menu(h)
            assert h.state.handset=="up"
        await tap(2)
        await advance(.36)
        assert h.state.mode=="fixed_story_menu"
        assert 5 in enabled(h)
        chosen=next(i["id"] for i in h.state.scene_menu_descriptor["items"] if i["slot"]==5)
        await tap(5)
        assert h.state.active_story_id==chosen
        if hook=="quiet":
            assert h.state.pending_mode=="fixed_story_playing"
            assert lease(h)["content_id"]=="RINGTONE"
        else:
            assert h.state.mode=="fixed_story_playing"
            assert lease(h)["content_id"]==chosen
        assert not h.stand.operator.snapshot()["alert"]


@pytest.mark.asyncio
async def test_explicit_home_help_five_stays_provisional_and_back_dismisses(tmp_path,dialect):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        await edge(0,False)
        await drain_owned_menu(h)
        assert h.state.mode in {"root_menu","menu_ready"} and 5 in enabled(h)
        await tap(5)
        assert h.state.mode=="wellbeing_check"
        assert h.state.support_alert_kind=="help_button" and h.state.safety_severity=="none"
        provisional=h.stand.operator.snapshot()["alert"]
        assert provisional and provisional["kind"]=="help_button"
        assert provisional["delivery_confirmed"] is False  # In-memory projection, no delivery.
        await tap(7)
        assert h.state.mode=="root_menu" and not h.stand.operator.snapshot()["alert"]


@pytest.mark.asyncio
async def test_held_unassigned_five_cannot_follow_back_or_next_visit(tmp_path,dialect):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        await tap(7)
        await edge(0,False)
        await drain_owned_menu(h)
        assert h.state.mode=="schedule_weather" and 5 not in enabled(h)
        await edge(5,True)
        assert h.state.mode=="schedule_weather"
        await advance(.055)  # Separate the second 7 from the release that entered Day.
        await tap(7)
        assert h.state.mode=="root_menu"
        clear=h.stand.operator.snapshot()
        assert clear["alert"] is None
        # Repeated physical level while still held is not a fresh Home press.
        await edge(5,True)
        assert h.state.mode=="root_menu" and not h.stand.operator.snapshot()["alert"]
        before=h.state
        await edge(0,True)
        assert h.state is None
        await tap(6,5.2)
        assert h.state is not before and h.state.mode=="menu_ready"
        await edge(5,False)
        assert h.state.mode=="menu_ready" and not h.stand.operator.snapshot()["alert"]
