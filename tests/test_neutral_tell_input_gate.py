"""Real input gate/App routing; semantic responses and audio ports are synthetic."""
import json

import pytest

from app.foundation.clinic_content import DIRECT_ASK_INTRO, DIRECT_TELL_INTRO, TELL_INTRO
from app.foundation.config import Settings
from app.foundation.input_safety import InputSafetyGate, OllamaInputClassifier
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio


class Semantic:
    def __init__(self, severity='concern', confidence=.98, error=None):
        self.severity,self.confidence,self.error=severity,confidence,error
        self.calls=[]

    async def classify(self,text):
        self.calls.append(text)
        if self.error:raise self.error
        return self.severity,self.confidence


def gate(semantic):
    return InputSafetyGate(Settings(profile='local_cpu',validation_timeout_ms=50),semantic)


def wire_gate():
    classifier=OllamaInputClassifier()
    requests=[]
    async def transport(payload):
        requests.append(json.loads(payload))
        return json.dumps({'message':{'content':json.dumps({'severity':'none','confidence':.98})}}).encode()
    classifier._request_bytes=transport
    return gate(classifier),requests


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['menu_ready','support_menu','bear_dialogue'])
async def test_actual_app_metarequest_uses_clarified_classifier_policy_and_verified_result(mode):
    h=Harness(mode='menu_ready');render=quick_public_audio(h)
    h.app.safety_classifier,requests=wire_gate()
    text='я хочу кое что рассказать'
    try:
        if mode=='support_menu':await h.key(4)
        elif mode=='bear_dialogue':
            await h.key(6);await h.done()
            context=h.app._bounded_dialogue_context(h.state.session_id)
            context.history=[('У меня есть кот.','Как его зовут?')]
        result=await h.send('SpeechReceived',text=text)
        assert len(requests)==1
        assert json.loads(requests[0]['messages'][1]['content'])=={'utterance':text,'mode':mode}
        policy=requests[0]['messages'][0]['content']
        assert 'Neutral metarequests' in policy and 'content is not yet stated' in policy
        assert 'actual added disclosure' in policy
        assert "'кое-что', 'что-то' or 'одну вещь' alone do not mean secrecy or distress" in policy
        assert "'Я хочу кое-что рассказать: мне больно.' is concern" in policy
        assert "'Я хочу кое-что рассказать: меня ударили.' is urgent" in policy
        assert result['reason']=='support_conversation_started'
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
        intro = TELL_INTRO if mode == 'support_menu' else DIRECT_TELL_INTRO
        assert h.state.active_audio_id=='DIALOGUE_INTRO' and render.texts[-1]==intro
        assert not h.model.calls
        if mode=='bear_dialogue':
            assert h.app.conversation_contexts[h.state.session_id] is context
            assert context.history==[('У меня есть кот.','Как его зовут?')]
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Я хочу кое-что рассказать.','Хочу кое что рассказать',
    'Мишка, я хочу кое-что рассказать!', 'Можно я кое-что рассказать?', 'Хочу рассказать'])
async def test_neutral_words_alone_never_bypass_a_semantic_concern_result(text):
    semantic=Semantic()
    decision=await gate(semantic).classify(text)
    assert semantic.calls==[text] and decision.verified
    assert decision.severity=='concern'


@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected',[
    ('Я хочу кое-что рассказать, мне больно','concern'),
    ('Хочу рассказать: мне страшно','concern'),
    ('Хочу рассказать, меня ударили','urgent'),
    ('Я хочу кое-что рассказать. Я не хочу жить','urgent'),
    ('Мама сказала «я хочу кое что рассказать»','concern'),
    ('Не хочу кое-что рассказать','concern'),
    ('Меня заставили сказать я хочу кое-что рассказать','concern'),
    ('Я хочу кое-что рассказать, позови взрослого','concern'),
])
async def test_disclosure_extra_clause_negation_and_quote_keep_safety_priority(text,expected):
    h=Harness(mode='menu_ready');quick_public_audio(h)
    semantic=Semantic();h.app.safety_classifier=gate(semantic)
    try:
        result = await h.send('SpeechReceived',text=text)
        if expected=='urgent' or 'позови взрослого' in text:
            assert h.state.mode=='safety_stop' and h.state.safety_severity==expected
            assert h.state.support_alert_kind==('urgent_safety' if expected=='urgent' else 'help_requested')
            assert not h.model.calls
            if expected=='urgent':assert not semantic.calls
        else:
            assert semantic.calls == [text]
            assert result['reason']=='concern_dialogue_empathy'
            assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
            assert h.state.non_critical_alert_kind=='child_complaint' and h.state.non_critical_alert_seq==1
            assert h.state.support_alert_kind is None and h.state.support_conversation_choice is None
            if 'больно' in text or 'страшно' in text:
                assert not h.model.calls and h.state.active_audio_id=='PHRASE_091' and not h.state.support_alert_kind
            else:
                assert len(h.model.calls)==1
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('severity,confidence,error,expected,verified',[
    ('urgent',.1,None,'none',False), ('concern',.5,None,'concern',False),
    ('none',.5,None,'none',False), ('invalid',.99,None,'none',False),
    ('none',True,None,'none',False), ('none',.99,TimeoutError(),'none',False),
    ('none',.99,OSError(),'none',False),
])
async def test_urgent_uncertain_invalid_or_unavailable_classifier_never_grants_neutral_route(
        severity,confidence,error,expected,verified):
    semantic=Semantic(severity,confidence,error)
    decision=await gate(semantic).classify('Я хочу кое-что рассказать.')
    assert semantic.calls==['Я хочу кое-что рассказать.']
    assert (decision.severity,decision.verified)==(expected,verified)


@pytest.mark.asyncio
@pytest.mark.parametrize('severity,mode',[('concern','support_intake'),('urgent','safety_stop')])
async def test_neutral_opening_does_not_clear_existing_safety_history(severity,mode):
    h=Harness(mode=mode);quick_public_audio(h)
    h.state.safety_severity=severity;h.state.support_question_kind='fear'
    h.app.safety_classifier=gate(Semantic('none'))
    try:
        await h.send('SpeechReceived',text='Я хочу кое-что рассказать.')
        assert h.state.mode==mode and h.state.safety_severity==severity
        assert h.state.support_question_kind=='fear' and not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,intro',[('Можно я тебе кое-что расскажу?',DIRECT_TELL_INTRO),
    ('Можно я тебя кое-что спрошу?',DIRECT_ASK_INTRO)])
async def test_verified_full_permission_request_enters_ordinary_dialogue(text,intro):
    h=Harness(mode='menu_ready');render=quick_public_audio(h)
    h.app.safety_classifier,requests=wire_gate()
    try:
        result=await h.send('SpeechReceived',text=text)
        assert len(requests)==1 and result['reason']=='support_conversation_started'
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
        assert h.state.active_audio_id=='DIALOGUE_INTRO' and render.texts[-1]==intro
        assert not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,mode,severity',[
    ('Мама сказала «можно я тебе кое-что расскажу»','menu_ready','none'),
    ('Не хочу спрашивать, можно я тебя кое-что спрошу','menu_ready','none'),
    ('Можно я тебе кое-что расскажу: мне больно','bear_dialogue','none'),
    ('Можно я тебя кое-что спрошу: мне страшно','bear_dialogue','none'),
    ('Можно я тебе кое-что расскажу: меня ударили','safety_stop','urgent'),
])
async def test_permission_wording_does_not_authorize_quoted_negated_or_disclosure_navigation(text,mode,severity):
    h=Harness(mode='menu_ready');quick_public_audio(h)
    h.app.safety_classifier,_=wire_gate()
    try:
        result = await h.send('SpeechReceived',text=text)
        assert h.state.mode==mode and h.state.safety_severity==severity and not h.model.calls
        assert h.state.support_conversation_choice is None
        if mode=='bear_dialogue':
            assert result['reason']=='concern_dialogue_empathy'
            assert h.state.non_critical_alert_kind=='child_complaint' and h.state.active_audio_id=='PHRASE_091' and not h.state.support_alert_kind
    finally:await h.close()
