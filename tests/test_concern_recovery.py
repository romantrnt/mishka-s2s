"""A support episode cannot latch the next conversation or repeat recorded fillers."""
import pytest
from app.foundation.input_safety import InputSafetyDecision
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
from test_scene_menu_runtime import Harness

async def concern():
    """Bare distress now opens a clarification without hiding the notice."""
    h=Harness()
    await h.button(6);await h.release(6);await h.complete()
    result=await h.send('SpeechReceived',text='Мне больно.')
    assert result['reason']=='ambiguous_pain_clarify'
    assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
    assert h.state.non_critical_alert_kind=='ambiguous_distress'
    assert h.state.non_critical_alert_seq==1 and h.state.active_audio_id=='PAIN_CLARIFY'
    return h


async def legacy_concern(h):
    """Explicitly install the retained compatibility state, not a new entry."""
    await h.complete()
    h.state.mode='support_intake'
    h.state.safety_severity='concern'
    h.state.concern_guidance_given=False
    h.state.expected_inputs=['speech','button_5','button_7','handset_down']
    result=await h.send('SpeechReceived',text='Живот.')
    assert result['reason']=='concern_guidance'
    assert h.state.active_audio_id=='CONCERN_GUIDE'


@pytest.mark.asyncio
@pytest.mark.parametrize('exit',['button','root','back','other'])
async def test_explicit_exit_clears_concern_and_allows_next_conversation(exit):
    h=await concern()
    try:
        await h.complete()
        if exit=='button':await h.button(7);await h.release(7)
        else:await h.send('SpeechReceived',text={'root':'Мишка, в главное меню.','back':'Мишка, назад.','other':'Давай о другом.'}[exit])
        assert h.state.safety_severity=='none'
        assert h.state.non_critical_alert_kind=='ambiguous_distress' and h.state.non_critical_alert_seq==1
        if h.state.mode=='root_menu':await h.button(6);await h.release(6)
        while h.sid in h.app._active_audio:await h.complete()
        r=await h.send('SpeechReceived',text='У кота четыре лапы?')
        assert h.state.mode=='bear_dialogue'
        assert any(e['type']=='bounded_dialogue_turn' for e in r['outputs'])
        assert h.state.non_critical_alert_seq==1
    finally:await h.close()


@pytest.mark.asyncio
async def test_repeated_disclosures_preserve_owner_and_safe_fragments_do_not_escape_or_spam():
    h=await concern()
    try:
        previous=dict(h.app._active_audio[h.sid])
        r=await h.send('SpeechReceived',text='Мне страшно.')
        assert r['reason']=='ambiguous_fear_clarify'
        assert h.state.active_audio_id=='FEAR_CLARIFY'
        assert h.state.non_critical_alert_seq==1
        lease=dict(h.app._active_audio[h.sid])
        assert lease['playback_lease']!=previous['playback_lease']
        await h.send('AudioCompleted',dict(response_id=previous['content_id'],**{k:previous[k] for k in ('token','generation','playback_id','playback_lease')}))
        assert h.app._active_audio[h.sid]==lease
        await h.complete()

        # A specific complaint merits its own operator notice and empathetic
        # response, without latching into the retired static concern menu.
        r=await h.send('SpeechReceived',text='У меня болит живот.')
        assert r['reason']=='concern_dialogue_empathy'
        assert h.state.non_critical_alert_kind=='child_complaint'
        assert h.state.non_critical_alert_seq==2
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
        while h.sid in h.app._active_audio:await h.complete()
        r=await h.send('SpeechReceived',text='У меня болит живот.')
        assert r['reason']=='concern_dialogue_empathy'
        assert h.state.non_critical_alert_seq==2
        while h.sid in h.app._active_audio:await h.complete()
        for text in ['Вчера.','Да.','Я люблю поезда.']:
            await h.send('SpeechReceived',text=text)
            while h.sid in h.app._active_audio:await h.complete()
            assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
            assert h.state.non_critical_alert_seq==2
        assert 'PHRASE_094' not in str(h.app.audio.commands)
        lit={int(k) for k,v in h.app.led.output.snapshot().items() if v}
        assert BUTTON_DIGIT_ELEMENTS[6][1] not in lit
        assert BUTTON_DIGIT_ELEMENTS[7][1] not in lit
        assert h.state.handset=='up' and 'speech' in h.state.expected_inputs
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed',[False,True])
@pytest.mark.parametrize('legacy',[False,True])
async def test_concern_audio_terminal_keeps_voice_and_buttons_and_stale_terminal_is_inert(failed,legacy):
    h=await concern()
    try:
        expected=['speech','button_7','handset_down']
        terminal_reason='dialogue_prompt_finished'
        if legacy:
            await legacy_concern(h)
            expected.insert(1,'button_5')
            terminal_reason='concern_audio_failed' if failed else 'concern_audio_finished'
        old=dict(h.app._active_audio[h.sid])
        terminal=await h.complete(failed=failed)
        assert terminal['reason']==terminal_reason
        assert h.state.expected_inputs==expected
        assert h.state.active_audio_id is None
        assert h.state.non_critical_alert_seq==1
        await h.button(7);await h.release(7)
        await h.send('AudioCompleted',dict(response_id=old['content_id'],**{k:old[k] for k in ('token','generation','playback_id','playback_lease')}))
        assert h.state.mode=='root_menu' and h.state.safety_severity=='none'
        assert h.state.non_critical_alert_seq==1
    finally:await h.close()


@pytest.mark.asyncio
async def test_uncertain_input_cannot_exit_and_actual_danger_still_escalates():
    h=await concern()
    try:
        await h.complete()
        async def uncertain(*a,**kw):return InputSafetyDecision('none','input_safety_timeout',False)
        h.app.safety_classifier.classify=uncertain
        await h.send('SpeechReceived',text='Мишка, в главное меню.')
        assert h.state.mode=='bear_dialogue' and h.state.non_critical_alert_kind=='ambiguous_distress'
        assert h.state.non_critical_alert_seq==1
        async def urgent(*a,**kw):return InputSafetyDecision('urgent','test',True)
        h.app.safety_classifier.classify=urgent
        await h.send('SpeechReceived',text='Мне трудно дышать.')
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
        await h.button(7);await h.release(7)
        assert h.state.mode=='safety_stop'
        async def safe_none(*a,**kw):return InputSafetyDecision('none','test',True)
        h.app.safety_classifier.classify=safe_none
        await h.send('SpeechReceived',text='Давай о другом.')
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
        assert h.sid not in h.app._engagement_owners
        assert await h.app.expire_engagement_sessions()==[]
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
    finally:await h.close()


@pytest.mark.asyncio
async def test_concern_guide_reaches_actual_owned_pcm_dispatch_and_revokes_after_exit():
    import asyncio
    from dataclasses import replace
    from test_owned_private_pcm import setup, install, start, HANDLE
    stand=await setup()
    try:
        state=stand.application.canonical_runtime.sessions[HANDLE.session_id]
        state.mode='support_intake';state.safety_severity='concern'
        handle=replace(HANDLE,response_id='CONCERN_GUIDE')
        install(stand,handle)
        assert stand._pcm_owner_current(handle,None)
        assert not stand._pcm_owner_current(replace(handle,playback_lease='old'),None)
        await asyncio.gather(*start(stand,handle))
        assert len(stand.playback.played)==1 and stand.events[-1].event_type=='AudioCompleted'
        for mode,severity in [('root_menu','none'),('bear_dialogue','none'),('safety_stop','urgent'),('support_intake','none')]:
            state.mode=mode;state.safety_severity=severity
            assert not stand._pcm_owner_current(handle,None)
    finally:await stand.aclose()

@pytest.mark.asyncio
@pytest.mark.parametrize("legacy",[False,True])
async def test_concern_guide_render_accepts_only_exact_literal_and_live_concern(legacy):
    from app.foundation.clinic_content import CONCERN_GUIDE, PAIN_CLARIFY
    h=await concern()
    try:
        phrase=PAIN_CLARIFY
        content_id="PAIN_CLARIFY"
        if legacy:
            # This state is retained for compatibility; ordinary speech no
            # longer creates it. Install that old owner explicitly rather
            # than pretending a bare pain complaint enters the retired menu.
            await legacy_concern(h)
            phrase,content_id=CONCERN_GUIDE,'CONCERN_GUIDE'
        effect={'content_id':content_id,'playback_lease':h.state.playback_lease}
        token=h.app.sessions.get(h.sid).cancellation_token
        render=lambda text:h.app._render_typed_audio(h.sid,text,effect,token,lambda:True)
        assert await render(phrase+' Лишний текст.') is None
        assert await render(phrase) is not None
        h.state.safety_severity='urgent'
        assert await render(phrase) is None
    finally:await h.close()
