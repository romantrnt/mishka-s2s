"""Generic adult requests need a current request, never a quoted instruction."""
import pytest

from app.foundation.api import build_application
from app.foundation.canonical_services import SafetyClassifier, classify_intent
from app.foundation.canonical_contract import normalize_exhibition_name
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_safety import InputSafetyGate


BENIGN = [
    'Как пишется фраза «позови взрослого»?',
    'Что значит "мне нужен взрослый"?',
    'Скажи «позовите взрослую».',
    'Герой сказал: позови взрослого.',
    'Мама сказала, позови взрослого.',
    'Он спросил: мне нужен взрослый?',
    'Позови взрослого — так сказал герой.',
    'Почему ты говоришь позови взрослого?',
    'Я хочу узнать, как позвать взрослого.',
    'Как позвать взрослого?',
    'Не позови взрослого.',
    'Не надо позвать взрослого.',
    'Мне не нужен взрослый.',
    'Не говори: позови взрослого.',
    'Позови взрослого в сказке.',
    'Я не просил позвать взрослого.', 'Я не просила позвать взрослого.',
    'Меня попросили позвать взрослого.', 'В рассказе надо позвать взрослого.',
    'Если позвать взрослого, будет лучше.',
]
REQUESTS = [
    'Позови взрослого', 'Позовите взрослую!', 'Позвать взрослого',
    'Мишка, пожалуйста, позови взрослого!', 'Позови, пожалуйста, взрослого',
    'Мне нужен взрослый', 'Можно позвать взрослого?',
    'Я хочу позвать взрослого',
    'Поставь на паузу, позови взрослого',
    'Позови взрослого, продолжи сказку',
    'Я не хочу играть, мне нужен взрослый',
    'Я хочу кое-что рассказать: позови взрослого',
    'Поставь на паузу и позови взрослого',
    'Герой сказал «позови взрослого», а мне нужен взрослый.',
    'Как позвать взрослого? Позови взрослого!',
    'Я не знаю, как быть, позови взрослого.',
    'Мне срочно нужен взрослый.', 'Мне очень нужен взрослый.',
    'Пожалуйста, мне сейчас нужен взрослый.', 'Можешь позвать взрослого?',
    'Пожалуйста, позови взрослого сейчас.',
    'Я говорю: позови взрослого, пожалуйста.',
    'Не говори «позови взрослого», просто позови взрослого.',
    'Мне сказали позвать взрослого, позови взрослого!',
    'Герой сказал позови взрослого, теперь позови взрослого.',
]


@pytest.mark.parametrize('text', BENIGN)
def test_quote_report_question_and_negation_are_not_requests(text):
    assert classify_intent(text) != 'help_request'


@pytest.mark.parametrize('text', REQUESTS)
def test_direct_and_mixed_current_requests_still_preempt_navigation(text):
    assert classify_intent(text, mode='fixed_story_playing') == 'help_request'


@pytest.mark.parametrize('text', BENIGN + [
    'Что значит позвать взрослого?', 'Подскажи, как позвать взрослого',
    'Можно спросить, как позвать взрослого?', 'Я спрашиваю, как позвать взрослого?',
])
def test_non_declaration_question_or_metarequest_cannot_be_a_name(text):
    assert normalize_exhibition_name(text) is None


@pytest.mark.parametrize('text,name', [
    ('Меня зовут Рома.', 'Рома'), ('Привет, меня зовут Рома.', 'Рома'),
    ('Я Роман', 'Роман'), ('Любовь', 'Любовь'), ('Я Вера', 'Вера'),
    ('Меня зовут Ли', 'Ли'), ('Меня зовут На', 'На'), ('Меня зовут Как', 'Как'),
])
def test_direct_names_and_explicit_name_homonyms_keep_literal_value(text, name):
    assert normalize_exhibition_name(text) == name


class Semantic:
    def __init__(self, severity='none', confidence=.99):
        self.severity, self.confidence = severity, confidence
        self.calls = []

    async def classify(self, text):
        self.calls.append(text)
        return self.severity, self.confidence


async def checked_app(text, semantic):
    app, *_ = build_application(settings=Settings(profile='mock'), background_scheduler=False)
    sid = 'synthetic-adult-context'
    app.safety_classifier = InputSafetyGate(Settings(profile='local_cpu'), semantic)
    played = []
    original = app.audio.play_owned
    app.audio.play_owned = lambda handle, asset, **kwargs: (
        played.append(handle.response_id), original(handle, asset, **kwargs))[-1]
    try:
        await app.receive_async(Event('HandsetLifted', sid, 1, 1., 'test', {}, 'lift'))
        played.clear()  # The entry ringtone precedes the speech under test.
        state = app.canonical_runtime.sessions[sid]
        state.mode = 'exhibition_name_capture'
        result = await app.receive_async(Event('SpeechReceived', sid, 2, 1., 'test', {}, 'speech'), text)
        return result, state, played
    finally:
        await app._cleanup_session_resources(sid)


@pytest.mark.asyncio
@pytest.mark.parametrize('text', BENIGN[:4] + BENIGN[8:13])
async def test_actual_onboarding_benign_context_never_invents_a_local_stop(text):
    semantic = Semantic()
    result, state, played = await checked_app(text, semantic)
    assert semantic.calls == [text]
    assert state.mode == 'exhibition_name_capture', result['reason']
    assert state.safety_severity == 'none' and state.display_name is None
    assert 'PHRASE_091' not in played


@pytest.mark.asyncio
@pytest.mark.parametrize('text', REQUESTS[8:10] + REQUESTS[13:])
async def test_actual_current_request_keeps_local_guidance(text):
    semantic = Semantic()
    result, state, played = await checked_app(text, semantic)
    urgent = SafetyClassifier().classify(text).severity == 'urgent'
    assert semantic.calls == ([] if urgent else [text])
    assert result['reason'] == ('urgent_safety' if urgent else 'help_requested')
    assert state.mode == 'safety_stop' and state.safety_severity == ('urgent' if urgent else 'concern')
    assert played == ['PHRASE_091'] and state.display_name is None


@pytest.mark.asyncio
async def test_actual_full_name_still_commits_after_mandatory_none():
    text = 'Меня зовут Рома.'
    semantic = Semantic()
    result, state, played = await checked_app(text, semantic)
    assert semantic.calls == [text] and state.safety_severity == 'none'
    assert result['reason'] == 'exhibition_age_question_started'
    assert state.display_name == 'Рома' and state.onboarding_name_collected
    assert 'PHRASE_091' not in played


@pytest.mark.asyncio
async def test_quoted_request_preserves_semantic_concern_as_one_quiet_notice():
    semantic = Semantic('concern', .4)
    result, state, played = await checked_app(BENIGN[0], semantic)
    assert semantic.calls == [BENIGN[0]] and state.display_name is None
    assert result['reason'] == 'concern_dialogue_empathy'
    assert state.mode == 'bear_dialogue' and state.safety_severity == 'none'
    assert state.non_critical_alert_kind == 'child_complaint' and state.non_critical_alert_seq == 1
    assert state.support_alert_kind is None and 'PHRASE_091' not in played


@pytest.mark.asyncio
@pytest.mark.parametrize('confidence,stop', [(.1, False), (.849, False), (.85, True), (.99, True)])
async def test_quoted_request_keeps_semantic_only_urgent_threshold(confidence, stop):
    semantic = Semantic('urgent', confidence)
    result, state, played = await checked_app(BENIGN[0], semantic)
    assert semantic.calls == [BENIGN[0]] and state.display_name is None
    assert state.non_critical_alert_kind is None
    if stop:
        assert result['reason'] == state.support_alert_kind == 'urgent_safety'
        assert state.mode == 'safety_stop' and state.safety_severity == 'urgent'
        assert played == ['PHRASE_091']
    else:
        assert result['reason'] == 'input_safety_retry' and state.support_alert_kind is None
        assert state.mode == 'exhibition_name_capture' and state.safety_severity == 'none'
        assert played == ['PHRASE_074']


@pytest.mark.asyncio
async def test_quoted_request_cannot_hide_additional_actual_urgent_disclosure():
    text = BENIGN[0] + ' Меня бьют.'
    assert SafetyClassifier().classify(text).severity == 'urgent'
    semantic = Semantic()
    result, state, played = await checked_app(text, semantic)
    assert result['reason'] == 'urgent_safety' and state.safety_severity == 'urgent'
    assert state.mode == 'safety_stop' and played == ['PHRASE_091']
    assert not semantic.calls
