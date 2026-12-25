"""Hospital vocabulary is not a pain disclosure/question, synthetic native PCM only."""
import pytest
from app.foundation.speech_intonation import classify_procedure_pain_utterance
from test_opening_subject import setup,hear

QUESTION='Скажи, в больнице делают анализы?'

def test_hospital_lexeme_is_not_a_pain_predicate():
    assert classify_procedure_pain_utterance(QUESTION,intonation='question') is None

@pytest.mark.asyncio
async def test_native_ordinary_hospital_question_not_replaced_by_pain_advice(monkeypatch,tmp_path):
    h,requests=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        reason=await hear(h,QUESTION)
        assert reason=='dialogue_turn' and len(requests)==1
        assert h.state.active_audio_id not in {'PROCEDURE_PAIN_QUESTION','PROCEDURE_PAIN_CLARIFY'}
    finally:await h.close()

from app.foundation.canonical_services import SafetyClassifier

@pytest.mark.parametrize('word',['больница','больницы','больницу','больнице','больницей','больницах','больничная','больничной','больничный','больничном','больной','больная','больные'])
def test_hospital_and_sick_adjectives_not_pain_predicates(word):
    assert classify_procedure_pain_utterance(f'Скажи, {word}, делают анализы?',intonation='question') is None

@pytest.mark.parametrize('predicate',['больно','больнее','больновато','больненько','болит'])
def test_explicit_pain_predicates_preserve_existing_question(predicate):
    assert classify_procedure_pain_utterance(f'Скажи, делать укол {predicate}?')=='question'

@pytest.mark.parametrize('text',['Скажи, укол делать не больно?','Скажи, в больнице делать анализы больно?','Скажи, в больнице делать укол больнее?'])
def test_existing_real_pain_question_and_negation_route(text):
    assert classify_procedure_pain_utterance(text,intonation='question')=='question'

@pytest.mark.parametrize('text',['Мама сказала, что в больнице делают анализы.','Скажи, в больнице не делают анализы?','Скажи, больничная палата рядом с кабинетом анализов?'])
def test_reported_or_negative_hospital_information_is_not_pain(text):
    assert classify_procedure_pain_utterance(text,intonation='question') is None

def test_blood_procedure_scope_preserved_exactly_without_hospital_false_pain():
    s=SafetyClassifier()
    text='В больнице берут кровь.'
    assert classify_procedure_pain_utterance(text,intonation='ambiguous') is None
    assert classify_procedure_pain_utterance(text,intonation='ambiguous',blood_procedure_scope_only=True)=='ambiguous'
    assert s.classify(text,intonation='ambiguous').severity=='concern'
    assert s.classify('В больнице берут кровь. У меня течёт кровь.').severity=='urgent'
    assert s.classify('В больнице делают анализы. Я плачу.').severity=='concern'

@pytest.mark.asyncio
@pytest.mark.parametrize('band',['1-3','4-5','6-7'])
@pytest.mark.parametrize('text,expected',[(QUESTION,'dialogue_turn'),('Скажи, в больнице делать анализы больно?','procedure_pain_question'),('В больнице делают анализы. Я плачу.','concern_dialogue_empathy')])
async def test_native_actual_age_question_or_concern_route(monkeypatch,tmp_path,band,text,expected):
    h,requests=await setup(monkeypatch,tmp_path,band,warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        reason=await hear(h,text)
        assert reason==expected
        if expected=='dialogue_turn':assert len(requests)==1 and h.state.active_audio_id not in {'PROCEDURE_PAIN_QUESTION','PROCEDURE_PAIN_CLARIFY'}
        elif expected=='procedure_pain_question':assert h.state.active_audio_id=='PROCEDURE_PAIN_QUESTION' and not requests
        else:assert h.state.non_critical_alert_kind=='child_complaint'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',['В больнице делают анализы. Я не могу дышать.','В больнице берут кровь. У меня течёт кровь.'])
async def test_native_actual_urgent_untouched(monkeypatch,tmp_path,text):
    h,requests=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    try:
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,text)=='urgent_safety'
        assert not requests
    finally:await h.close()
