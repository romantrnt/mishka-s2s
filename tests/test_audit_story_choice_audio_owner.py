"""Synthetic real story-choice audio/visual join via HID and native serial."""
from contextlib import asynccontextmanager
import asyncio

import pytest
from app.foundation.domain import Event
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer
from test_pickup_owner_page_two import phone,lease,page,enabled
from test_clinical_story_audio_recovery import start,fail
from test_public_chat_continuity import pcm


@asynccontextmanager
async def choice_question(tmp_path,protocol,second_page,*,real_scheduler=False):
    async with phone(tmp_path,page_two=second_page) as (h,tap,edge,advance,_):
        output=h.app.led.output;output.adapter.digit_mode=protocol
        if second_page:
            await edge(0,False);await h.done();await tap(2)
            while lease(h):await h.done()
            await tap(6)
            while lease(h):await h.done()
            assert page(h)[0]==1 and len(page(h)[1])==2
            await tap(1)
            assert h.state.mode=='fixed_story_playing' and lease(h)
        else: await start(h,tap,edge)
        if real_scheduler:
            h.app.background_scheduler=True
        await h.done()
        assert h.state.mode=='fixed_story_choice_wave' and h.state.active_audio_id=='PHRASE_066'
        prompt=lease(h)
        await h.app.receive_async(Event('AudioStarted','stand',1,h.app.now(),'synthetic_output',
            {**prompt,'response_id':'PHRASE_066'},'synthetic-choice-start',h.harness.clock.now()))
        assert h.state.active_audio_id=='PHRASE_066' and h.state.audio_status=='playing'
        items=h.state.scene_menu_descriptor['items'];led=h.app.led.exhibition_effects
        expected={BUTTON_DIGIT_ELEMENTS[item['slot']][1] for item in items}
        span=len(items)*led._wave_stage_ms/1000
        assert span==pytest.approx(.84 if second_page else 2.1)
        async def wave_terminal():
            await advance(span+.002)
            assert {ch for ch,v in enumerate(output.adapter.known_wire_targets()) if v}==expected
            # Precisely the scheduler's token-identified event, independent of
            # actual audio callbacks. No fake completion or wall-delay guess.
            record=h.app.sessions.get('stand');sequence=h.app._lighting_wave_sequences.get('stand',0)+1
            h.app._lighting_wave_sequences['stand']=sequence
            return await h.app._receive_canonical_event(Event('StoryChoiceWaveComplete','stand',sequence,h.app.now(),
                'canonical_lighting_wave',{'token':record.cancellation_token},f'synthetic-current-wave-terminal:{sequence}',h.harness.clock.now()))
        yield h,tap,edge,advance,prompt,items,wave_terminal


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('second_page',[False,True])
@pytest.mark.parametrize('order',['visual-first','audio-first'])
async def test_story_choice_waits_for_both_real_owned_boundaries(tmp_path,protocol,second_page,order):
    async with choice_question(tmp_path,protocol,second_page) as (h,tap,edge,advance,prompt,items,wave_terminal):
        if order=='visual-first':
            version=h.state.state_version
            result=await wave_terminal()
            assert result['reason']=='story_choice_wave_waiting_question'
            assert h.state.mode=='fixed_story_choice_wave' and h.state.state_version==version
            assert h.state.active_audio_id=='PHRASE_066' and lease(h)['playback_lease']==prompt['playback_lease']
            assert h.state.audio_status=='playing'
            assert set(item['slot'] for item in items)<=set(enabled(h))
            # Wrong terminal can neither release the visual receipt nor grant
            # an automatic next spoken owner.
            await h.done({**prompt,'playback_lease':'stale-synthetic-choice-lease'})
            assert lease(h)['playback_lease']==prompt['playback_lease']
            await h.done(prompt)
        else:
            # Actual complete question before the independent visual wave.
            await h.done(prompt)
            assert h.state.mode=='fixed_story_choice_wave' and not lease(h) and h.state.active_audio_id is None and h.state.playback_lease is None
            await wave_terminal()
        assert h.state.mode=='fixed_story_menu'
        orientation=lease(h)
        assert orientation['content_id']=='SECTION_FIXED_STORY'
        assert orientation['playback_lease']!=prompt['playback_lease']
        await h.done(prompt)
        assert lease(h)['playback_lease']==orientation['playback_lease']
        await h.done(orientation)
        assert not lease(h) and h.state.mode=='fixed_story_menu'
        assert set(item['slot'] for item in items)<=set(enabled(h)) and 7 in enabled(h)
        assert getattr(h.state,'_story_choice_visual_ready_lease',None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('disposition',['failed','watchdog','select','back','hangup','urgent'])
async def test_pending_question_still_allows_real_choice_failure_or_new_owner(tmp_path,protocol,disposition):
    async with choice_question(tmp_path,protocol,True) as (h,tap,edge,advance,prompt,items,wave_terminal):
        await wave_terminal()
        assert h.state.mode=='fixed_story_choice_wave' and lease(h)['playback_lease']==prompt['playback_lease']
        if disposition=='failed':
            assert (await fail(h,prompt,2))['reason']=='story_choice_prompt_failed'
            assert h.state.mode=='fixed_story_menu' and not lease(h)
            assert set(item['slot'] for item in items)<=set(enabled(h)) and 7 in enabled(h)
        elif disposition=='watchdog':
            # Use the registered owner's actual timeout path, not a fabricated
            # natural terminal or a second unsafe fallback timer.
            await h.app._audio_playback_watchdog('stand',prompt['content_id'],prompt['token'],prompt['playback_id'],
                prompt['playback_lease'],prompt['generation'],.001)
            assert h.state.mode=='fixed_story_menu' and not lease(h)
            assert h.state.audio_failure_code=='audio_playback_timeout'
            assert set(item['slot'] for item in items)<=set(enabled(h))
        elif disposition=='select':
            chosen=items[-1]
            await tap(chosen['slot'])
            assert h.state.mode=='fixed_story_playing' and h.state.active_story_id==chosen['id']
        elif disposition=='back':
            await tap(7); assert h.state.mode=='root_menu'
        elif disposition=='hangup':
            await edge(0,True); await advance(.3)
            assert (h.state is None or h.state.handset=='down') and not lease(h)
            assert not any(h.app.led.output.adapter.known_wire_targets())
        else:
            await pcm(h,'Мне трудно дышать',.99)
            assert h.state.mode=='safety_stop' and h.state.support_alert_kind=='urgent_safety'
        current=lease(h)
        await h.done(prompt)
        assert lease(h).get('playback_lease')==current.get('playback_lease')
        assert getattr(h.state,'_story_choice_visual_ready_lease',None) is None


def test_automatic_audio_terminal_graph_edge_requires_exact_trusted_witness():
    graph=CanonicalLangGraphAuthorizer()
    assert not graph.authorize('fixed_story_choice_wave','fixed_story_menu','AudioCompleted')['ok']
    assert graph.authorize('fixed_story_choice_wave','fixed_story_menu','AudioCompleted',
        intent='story_choice_question_terminal',safety_level='none')['ok']


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_real_background_wave_task_finishes_without_retiring_current_question(tmp_path,protocol):
    async with choice_question(tmp_path,protocol,True,real_scheduler=True) as (h,tap,edge,advance,prompt,items,_):
        task=h.app._lighting_wave_tasks['stand']
        before=h.state.state_version
        await advance(.85)  # fake native LED clock; real scheduler has its own wall clock
        await asyncio.wait_for(asyncio.shield(task),3.)
        assert 'stand' not in h.app._lighting_wave_tasks
        assert h.state.mode=='fixed_story_choice_wave' and h.state.state_version==before
        assert lease(h)['playback_lease']==prompt['playback_lease'] and h.state.audio_status=='playing'
        expected={BUTTON_DIGIT_ELEMENTS[item['slot']][1] for item in items}
        assert {ch for ch,v in enumerate(h.app.led.output.adapter.known_wire_targets()) if v}==expected
        await h.done(prompt)
        assert h.state.mode=='fixed_story_menu' and lease(h)['content_id']=='SECTION_FIXED_STORY'
