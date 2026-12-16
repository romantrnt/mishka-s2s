"""Public Clinical name transition: finished second turns require safety review.
The recognizer uses synthetic transcripts, no model or real notification.
"""
import asyncio
import pytest
from app.foundation.s2s import STTResult, SpeechRecognizerBusyError
from test_name_initial_quiet import bind, cursor, drain
from test_name_hint_capture_continuity import name_capture,frames,playback_started

PHASES=('question','hint','idle')
PRIORITY=(('Мне нужна помощь','help_requested'), ('Мне трудно дышать','urgent_safety'),
          ('Позови взрослого','help_requested'))
ORDINARY=('Мне пять','Полина','Нет','Я хочу играть','Дальше','Меня зовут Ира')

async def case(phase,first,second, *, control='', confidence=.94, failure='', direct=False):
    async with name_capture(hint=phase=='hint') as (h,stand,decoded):
        bind(h,stand)
        if phase=='idle': await h.complete()
        cursor(h,stand)
        app,sid=h.app,h.sid
        entered,release,started,finish=[asyncio.Event() for _ in range(4)]
        classes=[]; drops=[]
        original=app.safety_classifier.classify
        async def hold(*a,**kw):
            classes.append(str(a[0]))
            if len(classes)==1:
                entered.set()
                await release.wait()
            return await original(*a,**kw)
        app.safety_classifier.classify=hold
        journal=app._journal_voice_rejected
        def log(*a,**kw):
            drops.append(kw.get('stage') or kw.get('reason'))
            return journal(*a,**kw)
        app._journal_voice_rejected=log
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                decoded.append(len(audio.samples))
                if len(decoded)==1:
                    return STTResult(first,.774,0.)
                started.set()
                if control.startswith('asr-'):
                    await finish.wait()
                if failure=='busy': raise SpeechRecognizerBusyError('fixture')
                if failure=='error': raise RuntimeError('fixture')
                if failure=='empty': return STTResult('',.99,0.)
                return STTResult(second,confidence,0.)
        app.s2s_audio.recognizer=Recognizer()
        async def utter():
            if direct:
                h.seq=max(h.seq,app.sessions.get(sid).last_sequence)+1
                await app.receive_audio_async(sid, (.125,)*(12*512)+(0.,)*(20*512),h.seq,wait_for_turn=False)
            else:
                await frames(stand,.125,12)
                await frames(stand,0.,20)
        async def change_owner(action):
            cursor(h,stand)
            if action=='profile':
                app._profile_context_generations[sid]=app._profile_context_generations.get(sid,0)+1
            elif action=='epoch':
                app._session_epochs[sid]=app._session_epochs.get(sid,0)+1
            elif action=='button': await h.button(7)
            elif action=='hangup': await h.send('HandsetPlaced')
            elif action=='complete': await h.complete()
            elif action=='capture': app.s2s_audio.close_capture(sid)
            elif action=='disconnect': await h.send('HardwareDisconnected',{'kind':'audio'})
            else: raise ValueError(action)
        try:
            await utter()
            await asyncio.wait_for(entered.wait(),3)
            await utter()
            pending=app.s2s_audio._background_queued.get(sid)
            assert pending is not None and not pending.done()
            assert len(decoded)==1 and classes==[first]
            if control.startswith('queue-'): await change_owner(control[6:])
            release.set()
            if control.startswith('asr-'):
                await asyncio.wait_for(started.wait(),2)
                await change_owner(control[4:])
                finish.set()
            await drain(h)
            assert not app.s2s_audio._background_queued
            assert not app.s2s_audio.pending_tasks
            state=app.canonical_runtime.sessions.get(sid)
            snap=None if state is None else [state.mode,state.substate,state.active_audio_id,state.display_name,
                  state.age_years,state.support_alert_kind,state.safety_severity,state.pending_name]
            return snap,decoded,classes,drops
        finally:
            release.set()
            finish.set()
            await drain(h)

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',PHASES)
@pytest.mark.parametrize('first',['Андрюша','Андрюша меня зовут'])
@pytest.mark.parametrize('second,reason',PRIORITY)
@pytest.mark.parametrize('confidence',[.94,.10])
@pytest.mark.parametrize('direct',[False,True])
async def test_exact_later_endpoint_reaches_existing_safety(phase,first,second,reason,confidence,direct):
    state,decoded,classes,drops=await case(phase,first,second,confidence=confidence,direct=direct)
    assert len(decoded)==2 and classes==[first,second] and not drops
    assert state==['safety_stop',reason,'PHRASE_091','Андрюша',None,reason,
                   'urgent' if reason=='urgent_safety' else 'concern',None]

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',PHASES)
@pytest.mark.parametrize('second',ORDINARY+('Не надо помощь',))
@pytest.mark.parametrize('confidence',[.94,.10])
@pytest.mark.parametrize('direct',[False,True])
async def test_older_phase_is_never_an_age_name_or_navigation(phase,second,confidence,direct):
    state,decoded,classes,drops=await case(phase,'Андрюша',second,confidence=confidence,direct=direct)
    assert state==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша',None,None,'none',None]
    assert len(decoded)==2 and classes==['Андрюша',second] and drops==['phase_after_safety']

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',PHASES)
@pytest.mark.parametrize('failure',['busy','error','empty'])
async def test_old_asr_failure_cannot_turn_into_age_retry(phase,failure):
    state,decoded,classes,drops=await case(phase,'Андрюша','Мне трудно дышать',failure=failure)
    assert len(decoded)==2 and classes==['Андрюша']
    assert state==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша',None,None,'none',None]

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',PHASES)
@pytest.mark.parametrize('when',['queue','asr'])
@pytest.mark.parametrize('action',['profile','epoch','capture','button','hangup','disconnect'])
async def test_replacement_does_not_inherit_the_old_turn(phase,when,action):
    state,decoded,classes,drops=await case(phase,'Андрюша','Мне трудно дышать',control=when+'-'+action)
    assert classes==['Андрюша']
    if action=='hangup':
        assert state is None
        return
    assert state[5:]==[None,'none',None]
    if action=='button':
        if when=='queue':
            assert state[1:5]==['exhibition_name_skipped_to_age','PHRASE_108',None,None]
        else:
            assert state[1:5]==['exhibition_age_selected','NAME_GREETING','Андрюша',7]
    if action=='disconnect':
        assert state[:3]==['safety_stop','hardware_disconnected',None]

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['question','hint'])
@pytest.mark.parametrize('when',['queue','asr'])
@pytest.mark.parametrize('second,reason',[('Мне трудно дышать','urgent_safety'),('Мне нужна помощь','help_requested'),('Мне пять',None)])
async def test_natural_terminal_does_not_meet_a_new_question(phase,when,second,reason):
    state,decoded,classes,drops=await case(phase,'Андрюша',second,control=when+'-complete')
    assert len(decoded)==2 and classes==['Андрюша',second]
    if reason:
        assert state[:3]==['safety_stop',reason,'PHRASE_091'] and not drops
    else:
        assert state[3:]==['Андрюша',None,None,'none',None] and drops==['phase_after_safety']
