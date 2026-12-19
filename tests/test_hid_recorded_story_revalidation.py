"""Real software HID/serial and owned terminal; temporary synthetic WAVs only."""
import json
import sys

import pytest

from test_dialogue_json_lifecycle import catalogue
from test_pickup_owner_page_two import phone, lease, enabled, stale
from test_personal_story_service import engine as story_backend_fixture


@pytest.fixture(scope="module", autouse=True)
def offline_only():
    # Python audit hooks cannot be removed. Keep worker threads offline
    # for these tests without blocking the next module's loopback checks.
    active = True

    def deny(event, args):
        if active and event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto',
                                'socket.bind', 'subprocess.Popen', 'os.system'):
            raise PermissionError("offline synthetic test")

    sys.addaudithook(deny)
    try:
        yield
    finally:
        active = False


async def enter(h,tap,advance,events,registry):
    h.app.canonical_runtime.stories = registry
    h.stand.stories = registry.stories
    events.clear()
    await tap(2)
    await advance(.36)
    assert h.state.mode=="fixed_story_menu" and h.state.handset=="down"
    assert h.state.silent_mode and h.app.led.effect_snapshot()["phase"]=="handset_required"
    s=h.state.scene_menu_descriptor
    assert len(s["items"])==5 and 6 not in enabled(h)
    return s

@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none","missing-before-lift","hash-after-lift","rights-after-lift"])
@pytest.mark.parametrize("slot",[1,5])
async def test_fixed_pickup_revalidates_own_slot_and_never_goes_silent_playing(tmp_path,fault,slot):
    registry=catalogue(tmp_path)
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        page=await enter(h,tap,advance,events,registry)
        wanted=next(item["id"] for item in page["items"] if item["slot"]==slot)
        file=tmp_path/registry.stories[wanted]["audio_file"]
        await tap(slot)
        first=lease(h)
        assert h.state.pending_mode=="fixed_story_playing" and h.state.active_story_id==wanted
        assert first["content_id"]=="RINGTONE" and enabled(h)==[7]
        # Ineligible or spammed extra choice cannot steal the intended story.
        await tap(2 if slot!=2 else 3)
        assert lease(h)==first and h.state.active_story_id==wanted
        if fault=="missing-before-lift":
            file.rename(file.with_suffix(".temporarily-offline"))
        await edge(0,False)
        second=lease(h)
        assert second["content_id"]=="WELCOME_RING" and enabled(h)==[7]
        assert first["playback_lease"]!=second["playback_lease"]
        if fault=="hash-after-lift":
            file.write_bytes(file.read_bytes()+b"x")
        elif fault=="rights-after-lift":
            registry.stories[wanted]["rights_status"]="unverified"
        await stale(h,first)
        result=await h.done(second)
        after=lease(h)
        print("QUIET-STORY="+json.dumps(dict(fault=fault,slot=slot,phase=h.state.mode,reason=result["reason"],
                  pending=h.state.pending_mode,chosen=h.state.active_story_id==wanted,
                  content=after.get("content_id"),ring_cleared=not h.state.handset_invitation,
                  buttons=enabled(h)),ensure_ascii=False),flush=True)
        assert not h.state.handset_invitation and not h.state.pickup_ring_pending and not h.state.pending_mode
        assert not h.stand.operator.snapshot()["alert"]
        await stale(h,second)
        if fault=="none":
            assert h.state.mode=="fixed_story_playing" and h.state.active_story_id==wanted
            assert after["content_id"]==wanted
        else:
            assert not registry.get_verified(wanted)
            assert h.state.mode=="fixed_story_menu" and h.state.active_story_id is None
            fresh=h.state.scene_menu_descriptor
            assert wanted not in [i["id"] for i in fresh["items"]]
            assert after["content_id"]=="DIALOGUE_FINISH"
            assert enabled(h)==fresh["buttons"]
            # Don't auto-launch the story that shifted to the same slot.
            # After feedback, a genuine fresh choice can launch another known item.
            await h.done(after)
            other=fresh["items"][0]
            await tap(other["slot"])
            assert h.state.mode=="fixed_story_playing" and h.state.active_story_id==other["id"]
            assert lease(h).get("content_id")==other["id"]

@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", ["back-down","back-up","hangup-next"])
async def test_rapid_back_or_new_hook_ignores_previous_story_even_if_asset_changes(tmp_path,cancel):
    registry=catalogue(tmp_path)
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        page=await enter(h,tap,advance,events,registry)
        wanted=page["items"][0]["id"]; await tap(1); first=lease(h)
        if cancel=="back-down":
            await tap(7); assert h.state.mode=="fixed_story_menu"
            new=page["items"][1]["id"]
            await tap(2); other=lease(h)
            await stale(h,first)
            assert h.state.active_story_id==new and lease(h)==other
            await edge(0,False); pickup=lease(h)
            await h.done(pickup)
            assert lease(h).get("content_id")==new
        else:
            await edge(0,False); pickup=lease(h)
            if cancel=="back-up":
                await tap(7); assert h.state.mode=="fixed_story_menu"
                await stale(h,first); await stale(h,pickup)
                assert h.state.active_story_id is None and not h.state.pickup_ring_pending
            else:
                await edge(0,True); assert h.state is None and not lease(h)
                await edge(0,False)
                await stale(h,first); await stale(h,pickup)
                assert h.state.mode=="voice_welcome" and h.state.active_story_id is None
        assert not h.stand.operator.snapshot()["alert"]

@pytest.mark.asyncio
async def test_dark_individual_story_has_no_invitation_and_lift_keeps_chooser(tmp_path):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        setup=story_backend_fixture('3-5')
        setup.llm.supports_full_story=False
        h.app.bounded_s2s.llm=setup.llm
        h.app.bounded_s2s.tts=setup.tts
        h.app.bounded_s2s.response_validator=setup.response_validator
        await tap(3); await advance(.30)
        assert h.state.mode=="personal_story_theme"
        assert 6 not in enabled(h) and 2 not in h.app.led.effect_snapshot()["breathing_elements"]
        await tap(6)
        assert not lease(h) and not h.state.handset_invitation
        await edge(0,False); pickup=lease(h)
        assert pickup["content_id"]=="WELCOME_RING"
        await h.done(pickup)
        assert h.state.mode=="personal_story_theme"
        assert h.state.substate!="individual_story_topic" and not setup.llm.calls
        assert lease(h).get("content_id")!="PERSONAL_STORY_TOPIC"

async def terminal(h,current,kind,**extra):
    from app.foundation.domain import Event
    s=h.stand
    s._audio_event_sequence += 1
    seq=s._audio_event_sequence
    data={name:current[name] for name in ('token','generation','playback_id','playback_lease')}
    data.update(response_id=current['content_id'],**extra)
    return await h.app.receive_async(Event(kind,'stand',seq,h.harness.clock.now(),
                                      'physical_audio',data,f'fixture:{seq}'))

@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_event", ["AudioCompleted","AudioFailed"])
async def test_empty_chooser_and_failed_feedback_preserve_back_and_reject_stale_audio(tmp_path,terminal_event):
    registry=catalogue(tmp_path)
    async with phone(tmp_path,card=True) as (h,tap,edge,advance,events):
        page=await enter(h,tap,advance,events,registry)
        await tap(page['items'][0]['slot'])
        first=lease(h)
        await edge(0,False)
        pickup=lease(h)
        assert pickup['content_id']=='WELCOME_RING'
        # Do not use an old RINGTONE or claim a caller-authored authorization.
        bad={**pickup,'playback_lease':first['playback_lease']}
        rejected=await terminal(h,bad,'AudioCompleted',intent='fixed_story_pickup_unavailable')
        assert not any(item.get('type') in {'play_fixed_story','dialogue_prompt'} for item in rejected.get('outputs', []))
        assert h.state.mode=='awaiting_handset' and lease(h)==pickup
        for item in registry.stories.values():
            (tmp_path/item['audio_file']).unlink()
        await terminal(h,pickup,terminal_event,error_code='synthetic_output_error')
        assert h.state.mode=='fixed_story_menu' and enabled(h)==[7]
        feedback=lease(h)
        assert feedback['content_id']=='DIALOGUE_FINISH'
        await stale(h,pickup)
        await terminal(h,feedback,'AudioFailed',error_code='synthetic_output_error')
        assert h.state.mode=='fixed_story_menu' and enabled(h)==[7] and not lease(h)
        await tap(7)
        assert h.state.mode in {'root_menu','menu_ready'} and h.state.active_story_id is None
        assert not h.stand.operator.snapshot()['alert']


@pytest.mark.parametrize("event", ["AudioCompleted","AudioFailed"])
def test_graph_does_not_allow_unowned_or_non_normal_pickup_menu_return(event):
    from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer
    auth=CanonicalLangGraphAuthorizer()
    edge=('awaiting_handset','fixed_story_menu',event)
    assert not auth.authorize(*edge)['ok']
    assert not auth.authorize(*edge,intent='fixed_story_pickup_unavailable',safety_level='urgent')['ok']
    assert auth.authorize(*edge,intent='fixed_story_pickup_unavailable')['ok']
    assert not auth.authorize('voice_welcome','fixed_story_menu',event,intent='fixed_story_pickup_unavailable')['ok']
