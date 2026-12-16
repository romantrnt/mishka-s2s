"""Provider-visible contract. No requests to the real accentor/voice model."""
import re
from types import SimpleNamespace
import pytest
from app.foundation import russian_stress as rs
from app.foundation.s2s import prepare_provider_tts_text
from app.foundation.experimental_voice import ExperimentalTTSProvider

class StressEveryFirstVowel:
    def process_all(self,txt):
        return re.sub(r'\b[а-яА-ЯёЁ]+\b',lambda m:re.sub('([аоэеиыуюяёАОЭЕИЫУЮЯЁ])',r'+\1',m.group(0),count=1),txt)
def clean(text):
    return text.replace("+","").replace("\u0301","")
def speak(text):
    provider=SimpleNamespace(provider_name="shtorm_ru",_config={"limits":{"max_text_chars":512}})
    return ExperimentalTTSProvider._spoken_request_text(provider,text)

@pytest.fixture(params=[False,True],ids=['no-accentor','adversarial-stub'])
def accent(request,monkeypatch):
    model=StressEveryFirstVowel() if request.param else None
    monkeypatch.setattr(rs,'_get_ruaccent',lambda:model)
    return request.param

def verify(text):
    direct=speak(text)
    prepared=prepare_provider_tts_text('shtorm_ru',text)
    assert direct == prepared == speak(prepared) == speak(speak(prepared))
    assert '\u0301' not in direct and '+' not in prepare_provider_tts_text('vox555',text)
    assert prepare_provider_tts_text('silero',text)==text
    for part in re.findall('[а-яёА-ЯЁ+]+',direct):
        if 'ё' in part.lower() or sum(c in 'аоэеиыуюяё' for c in part.lower())<=1:
            assert '+' not in part
    return direct

@pytest.mark.parametrize('left,noun,door',[["дворцовый","замок","дверной"],["дворцового","замка","дверного"],["дворцовому","замку","дверному"],["дворцовым","замком","дверным"],["дворцовом","замке","дверном"],["дворцовые","замки","дверные"],["дворцовых","замков","дверных"],["дворцовым","замкам","дверным"],["дворцовыми","замками","дверными"],["дворцовых","замках","дверных"]])
def test_adjective_only_in_the_correct_form(left,noun,door,accent):
    castle=verify(f"{left} {noun}.")
    assert castle.split()[1] == noun[0]+'+'+noun[1:]+'.'
    lock=verify(f"{door} {noun}.")
    if noun in {'замок','замка','замке','замку','замком','замки','замков'}:
        i=3 if noun=="замок" else 4
        assert lock.split()[1] == noun[:i]+'+'+noun[i:]+'.'
    else:
        assert clean(lock)==f"{door} {noun}."
        if not accent: assert lock.split()[1]==noun+'.'

@pytest.mark.parametrize('text,expected',[
    ('Дворцовый замок и замок на двери.',['з+амок','зам+ок']),
    ('Чем дворцовый замок отличается от замка на двери?',['з+амок','замк+а']),
    ('Чем замок на двери отличается от дворцового замка?',['зам+ок','з+амка']),
    ('В дворцовом замке открыли дверь ключом.',['з+амке']),
    ('Дворцовый замок закрыли на замок.',['з+амок','зам+ок']),
    ('Дворцовый замок на двери.',['зам+ок']),
    ('Открыл дворцовый замок ключом.',['зам+ок']),
    ('Дворцовый зам+ок.',['зам+ок']),
    ('Дворцовый замо́к.',['зам+ок']),
    ('Дворц+овый ЗАМОК.',['з+амок']),
])
def test_local_role(text,expected,accent):
    out=verify(text)
    assert [w for w in re.findall(r'[а-яё+]+',out.lower()) if clean(w).startswith('зам')] == expected

@pytest.mark.parametrize('text',['Дворцовый. Замок.', 'Дворцовый, замок.', 'Дворцового замок.', 'Вот замок.', 'Мишка, а где замок?'])
def test_unknown_is_not_pinned(text,monkeypatch):
    monkeypatch.setattr(rs,"_get_ruaccent",lambda:None)
    assert 'замок' in verify(text).lower()

@pytest.mark.parametrize('text,term',[
 ('Мишка взглянул. Потом улыбнулся.', 'взглян+ул.'),
 ('Лесной поэт.', 'по+эт.'),
 ('Он проспит.', 'просп+ит.'),
 ('Мы шли, и я взглян+ул.', 'взглян+ул.'),
 ('Я поэ́т.', 'по+эт.'),
 ('На ул. Роз, д. 5.', 'на улице роз, дом пять'),
 ('Ул. Лесная, д. 2, эт. 3, просп. Мира.', 'улица лесная, дом два, этаж три, проспект мира'),
 ('Иди по ул. Лесной.', 'по улице лесной'),
 ('Пр-т. Мира.', 'проспект мира'),
 ('Все зависит от тебя.', 'всё зав+исит'),
 ('Протер глаза.', 'протёр глаз+а'),
 ('Подергивание века.', 'подёргивание в+ека'),
 ('Сведения счетов.', 'свед+ения счётов'),
 ('И все дела.', 'и все дел+а'),
 ('И до.', 'и до.'),
 ('В чем дело?', 'в чём дело'),
 ('Как мне быть?', 'как мне быть'),
 ('Вы, мне, как.', 'вы, мне, как'),
 ('К+ак мн+е в+ы.', 'как мне вы.'),
 ('Как мне быть? Ёж, слёзы, мёд.', 'ёж, слёзы, мёд'),
 ('Сегодня мы увидим радугу.', 'сегодня мы увидим радугу'),
])
def test_words_and_abbreviations(text,term,accent):
    out=verify(text).lower()
    assert term in (out if '+' in term else clean(out))
    assert "'" not in out
