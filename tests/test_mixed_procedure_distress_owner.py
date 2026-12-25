"""Synthetic actual PCM concern routing, no clinical data or external services."""
import pytest
from app.foundation.speech_intonation import classify_procedure_pain_utterance
from test_opening_subject import setup,hear

MIXED='Скажи, укол делать больно? Я плачу.'

def test_procedure_question_cannot_erase_distinct_personal_distress():
    assert classify_procedure_pain_utterance(MIXED, intonation='question')=='experience'

@pytest.mark.asyncio
async def test_actual_pcm_mixed_procedure_distress_uses_existing_concern_owner(monkeypatch,tmp_path):
    h,requests=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        reason=await hear(h,MIXED)
        assert reason=='concern_dialogue_empathy'
        assert h.state.non_critical_alert_kind=='child_complaint'
        assert h.state.mode=='bear_dialogue'
        assert reason!='procedure_pain_question'
    finally:await h.close()

from app.foundation.canonical_services import SafetyClassifier

@pytest.mark.parametrize('text',[
    'Скажи, укол делать больно? Я плачу.',
    'Скажи укол делать больно я сейчас плачу',
    'Укол делать больно? Плачу.',
    'Скажи, укол делать больно? Меня тошнит.',
    'Скажи, укол делать больно? Меня рвёт.',
    'Скажи, укол делать больно? Меня обижают.',
    'Скажи, укол делать больно? Мама сказала «он плачет». Я плачу.',
])
def test_current_owned_distress_overrides_procedure_question(text):
    assert classify_procedure_pain_utterance(text,intonation='question',support_choice='ask')=='experience'

@pytest.mark.parametrize('text',[
    'Скажи, укол делать больно?',
    'Скажи, укол делать больно? Я не плачу.',
    'Скажи, укол делать больно? Мама сказала, что я плачу.',
    'Скажи, укол делать больно? Мама сказала «я плачу».',
    'Скажи, укол делать больно? Я плачу за приём.',
    'Скажи, укол делать больно? Я плачу картой.',
    'Скажи, укол делать больно? Не я плачу.',
])
def test_no_new_distress_from_negation_reported_or_payment(text):
    assert classify_procedure_pain_utterance(text,intonation='question',support_choice='ask')=='question'

BLOOD='Скажи, кровь из пальца брать больно? Я плачу.'
def test_blood_procedure_scope_only_preserves_nonbleeding_concern():
    assert classify_procedure_pain_utterance(BLOOD,intonation='question')=='experience'
    assert classify_procedure_pain_utterance(BLOOD,intonation='question',blood_procedure_scope_only=True)=='question'
    s=SafetyClassifier()
    assert s.classify(BLOOD,intonation='question').severity=='concern'
    assert s.classify('Скажи, кровь из пальца брать больно?',intonation='question').severity=='concern'
    assert s.classify('Скажи, кровь из пальца брать больно? У меня течёт кровь.',intonation='question').severity=='urgent'
    assert s.classify(BLOOD+' Не могу дышать.',intonation='question').severity=='urgent'

@pytest.mark.asyncio
@pytest.mark.parametrize('band',['1-3','4-5','6-7'])
@pytest.mark.parametrize('text,expected',[(BLOOD,'concern_dialogue_empathy'),('Скажи, укол делать больно?','procedure_pain_question'),('Скажи, укол делать больно? Я не плачу.','procedure_pain_question')])
async def test_actual_pcm_age_and_blood_route_preserved(monkeypatch,tmp_path,band,text,expected):
    h,requests=await setup(monkeypatch,tmp_path,band,warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        reason=await hear(h,text)
        assert reason==expected and h.state.mode=='bear_dialogue'
        if expected=='concern_dialogue_empathy':assert h.state.non_critical_alert_kind=='child_complaint'
        else:assert h.state.safety_severity=='none' and h.state.active_audio_id=='PROCEDURE_PAIN_QUESTION'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[MIXED+' Не могу дышать.', 'Скажи, кровь из пальца брать больно? У меня течёт кровь.', MIXED+' Позови взрослого!'])
async def test_actual_pcm_urgent_or_explicit_help_never_demoted(monkeypatch,tmp_path,text):
    h,requests=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        reason=await hear(h,text)
        assert reason in {'urgent_safety','help_requested'} and reason!='procedure_pain_question'
        assert not requests
    finally:await h.close()
