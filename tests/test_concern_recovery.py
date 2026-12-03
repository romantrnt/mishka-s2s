"""A support episode cannot latch the next conversation or repeat recorded fillers."""
import pytest
from app.foundation.input_safety import InputSafetyDecision
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS
from test_scene_menu_runtime import Harness

async def concern():
    h=Harness()
    await h.button(6);await h.release(6);await h.complete()
    await h.send('SpeechReceived',text='Мне больно.')
    assert h.state.mode=='support_intake' and h.state.safety_severity=='concern'
    return h

@pytest.mark.asyncio
@pytest.mark.parametrize('exit',['button','root','back','other'])
async def test_explicit_exit_clears_concern_and_allows_next_conversation(exit):
    h=await concern()
    try:
        await h.complete()
        if exit=='button':await h.button(7);await h.release(7)
        else:await h.send('SpeechReceived',text={'root':'Мишка, в главное меню.','back':'Мишка, назад.','other':'Давай о другом.'}[exit])
        assert h.state.safety_severity=='none'
        if h.state.mode=='root_menu':await h.button(6);await h.release(6)
        if h.sid in h.app._active_audio:await h.complete()
        r=await h.send('SpeechReceived',text='У кота четыре лапы?')
        assert h.state.mode=='bear_dialogue'
        assert any(e['type']=='bounded_dialogue_turn' for e in r['outputs'])
    finally:await h.close()

@pytest.mark.asyncio
async def test_repeated_disclosures_preserve_owner_and_safe_fragments_do_not_escape_or_spam():
    h=await concern()
    try:
        lease=dict(h.app._active_audio[h.sid]);version=h.state.state_version
        r=await h.send('SpeechReceived',text='Мне страшно.')
        assert r['reason']=='concern_listening' and not r['outputs']
        assert h.state.state_version==version and h.app._active_audio[h.sid]==lease
        await h.complete()
        await h.send('SpeechReceived',text='Живот.')
        assert h.state.active_audio_id=='CONCERN_GUIDE'
        await h.complete()
        for text in ['Вчера.','Да.','Я люблю поезда.']:
            r=await h.send('SpeechReceived',text=text)
            assert r['reason']=='concern_listening' and not r['outputs']
        assert h.state.safety_severity=='concern'
        assert 'PHRASE_094' not in str(h.app.audio.commands)
        lit={int(k) for k,v in h.app.led.output.snapshot().items() if v}
        assert BUTTON_DIGIT_ELEMENTS[6][1] not in lit
        assert BUTTON_FILL_ELEMENTS[5] in lit and BUTTON_FILL_ELEMENTS[7] in lit
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('failed',[False,True])
async def test_concern_audio_terminal_keeps_voice_and_buttons_and_stale_terminal_is_inert(failed):
    h=await concern()
    try:
        old=dict(h.app._active_audio[h.sid])
        await h.complete(failed=failed)
        assert h.state.expected_inputs==['speech','button_5','button_7','handset_down']
        assert h.state.active_audio_id is None
        await h.button(7);await h.release(7)
        await h.send('AudioCompleted',dict(response_id=old['content_id'],**{k:old[k] for k in ('token','generation','playback_id','playback_lease')}))
        assert h.state.mode=='root_menu' and h.state.safety_severity=='none'
    finally:await h.close()

@pytest.mark.asyncio
async def test_uncertain_input_cannot_exit_and_actual_danger_still_escalates():
    h=await concern()
    try:
        await h.complete()
        async def uncertain(*a,**kw):return InputSafetyDecision('none','input_safety_timeout',False)
        h.app.safety_classifier.classify=uncertain
        await h.send('SpeechReceived',text='Давай о другом.')
        assert h.state.mode=='support_intake' and h.state.safety_severity=='concern'
        async def urgent(*a,**kw):return InputSafetyDecision('urgent','test',True)
        h.app.safety_classifier.classify=urgent
        await h.send('SpeechReceived',text='Мне трудно дышать.')
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
        await h.button(7)
        assert h.state.mode=='safety_stop'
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
async def test_concern_guide_render_accepts_only_exact_literal_and_live_concern():
    from app.foundation.clinic_content import CONCERN_GUIDE
    h=await concern()
    try:
        await h.complete()
        await h.send('SpeechReceived',text='Живот.')
        effect={'content_id':'CONCERN_GUIDE','playback_lease':h.state.playback_lease}
        token=h.app.sessions.get(h.sid).cancellation_token
        render=lambda text:h.app._render_typed_audio(h.sid,text,effect,token,lambda:True)
        assert await render(CONCERN_GUIDE+' Лишний текст.') is None
        assert await render(CONCERN_GUIDE) is not None
        h.state.safety_severity='urgent'
        assert await render(CONCERN_GUIDE) is None
    finally:await h.close()
