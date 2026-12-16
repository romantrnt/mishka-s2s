"""Onboarding names: no real audio, classifier output, or patient data."""
import pytest

from app.foundation.canonical_contract import normalize_exhibition_name, exhibition_name_uncertain
from app.foundation.name_understanding import reversed_name_declaration
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech

@pytest.mark.parametrize('text,name,uncertain', [
    ('Андрюша меня зовут', 'Андрюша', False),
    ('Андрюшей меня зовут', 'Андрюша', False),
    ('Андрей меня зовут', 'Андрей', False),
    ('Мишка, Андрюша меня зовут!', 'Андрюша', False),
    ('Меня Андрюшей зовут', 'Андрюша', False),
    ('Меня зовут Андрюша', 'Андрюша', False),
    ('Али-Муса меня зовут', 'Али-Муса', True),
    ('МухӀаммад меня зовут', 'МухӀаммад', True),
    ('Вэлла меня зовут', 'Вэлла', True),
    ('Андрюша, меня зовут', 'Андрюша', True),
])
def test_name_before_whole_cue(text,name,uncertain):
    assert normalize_exhibition_name(text)==name
    assert exhibition_name_uncertain(text) is uncertain

@pytest.mark.parametrize('text', [
    'Как меня зовут?', 'Кто меня зовут?', 'Куда меня зовут?', 'Мама меня зовут',
    'Папа меня зовут', 'Домой меня зовут', 'Не Андрюша меня зовут', 'Не скажу',
    'Он сказал Андрюша меня зовут', '«Андрюша меня зовут»', 'Саша меня зовут или Маша',
    'Меня зовут', 'Андрюша меня зовут, нет, Витя', 'Его зовут Андрюша',
    'Скажи, как меня зовут', 'Андрюша меня зовут, мне нужна помощь',
])
def test_non_names_do_not_bind(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.parametrize('broken',[True,False])
def test_missing_dictionary_never_guesses_name(monkeypatch,broken):
    from app.foundation import word_game
    def missing():
        if broken: raise ImportError('fixture')
        return None
    monkeypatch.setattr(word_game, '_morphology', missing)
    assert reversed_name_declaration('Андрюша меня зовут')==('Андрюша',True)
    assert reversed_name_declaration('Андрюшей меня зовут')==('Андрюшей',True)

@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['recognized_pcm','typed'])
@pytest.mark.parametrize('text,score,name', [
    ('Андрюша меня зовут',.774,'Андрюша'), ('Андрюша',.676,'Андрюша'),
    ('Андрюша',.739,'Андрюша'), ('Андрюша',.677,'Андрюша'),
    ('Меня зовут Андрей',.99,'Андрей'),
])
async def test_real_name_slot_advances_once(route,text,score,name):
    h=ChildHarness()
    try:
        await h.name()
        await h.complete()
        r=await speech(h,route,text,score)
        assert r['reason']=='exhibition_age_question_started'
        assert (h.state.mode,h.state.active_audio_id,h.state.display_name,h.state.voice_retry_count)==(
          'exhibition_age_prompt','PHRASE_108',name,0)
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text,score', [
    ('Андрюша меня зовут',.19), ('Андрюша меня зовут',.49),
    ('МухӀаммад меня зовут',.774), ('Андрюша, меня зовут',.774),
    ('Как меня зовут?',.99), ('Я не скажу',.99), ('Мне нужна помощь',.99)
])
async def test_no_trust_escalation_or_override(text,score):
    h=ChildHarness()
    try:
        await h.name()
        await h.complete()
        r=await speech(h,'recognized_pcm',text,score)
        assert not h.state.display_name
        if text=='Мне нужна помощь': assert r['reason']=='help_requested'
        if text=='Как меня зовут?': assert r['reason']=='name_answer_requested'
        if text=='Я не скажу': assert r['reason']=='exhibition_onboarding_declined'
        if score==.774: assert r['reason']=='exhibition_name_confirmation_started'
    finally:
        await h.close()
