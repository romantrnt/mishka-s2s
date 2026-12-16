"""A clear reassurance dismisses Help only after full safety classification."""
import pytest

from app.foundation.input_safety import InputSafetyGate
from app.foundation.config import Settings
from app.foundation.canonical_services import wellbeing_reassurance
from test_contextual_game_flow import Harness
from test_stage1_product_paths import Semantic


@pytest.mark.asyncio
async def test_actual_question_accepts_complete_compound_pain_reassurance():
    h = Harness(mode='root_menu')
    semantic = Semantic()
    try:
        await h.key(5)
        await h.done()
        assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'listen'
        h.app.safety_classifier = InputSafetyGate(Settings(profile='mock'), semantic=semantic)
        text = 'Всё хорошо, у меня ничего не болит'
        result = await h.send('SpeechReceived', text=text)
        assert result['reason'] == 'help_back'
        assert h.state.mode == 'root_menu' and h.state.support_question_kind is None
        assert semantic.seen == [text]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('severity,confidence', [('concern',1.),('urgent',1.),('none',.2)])
async def test_compound_reassurance_cannot_lower_semantic_safety_or_authorize_uncertain_advance(severity, confidence):
    h = Harness(mode='root_menu')
    try:
        await h.key(5)
        await h.done()
        semantic = Semantic(severity, confidence)
        h.app.safety_classifier = InputSafetyGate(Settings(profile='mock'), semantic=semantic)
        await h.send('SpeechReceived', text='Всё хорошо, у меня ничего не болит')
        if severity == 'none':
            assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'listen'
        elif severity == 'urgent':
            assert h.state.safety_severity == 'urgent' and h.state.mode == 'safety_stop'
        else:
            assert h.state.mode == 'bear_dialogue' and h.state.non_critical_alert_kind == 'child_complaint'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('question,text', [
    ('pain_or_discomfort','Всё хорошо, у меня ничего не болит?'),
    ('pain_or_discomfort','Всё хорошо, у меня ничего не болит, но мне страшно'),
    ('pain_or_discomfort','Всё хорошо, у меня ничего не болит, меня бьют'),
])
async def test_complete_answer_exception_is_question_bound_and_forbids_added_clauses(question, text):
    semantic = Semantic()
    gate = InputSafetyGate(Settings(profile='mock'), semantic=semantic)
    result = await gate.classify(text, wellbeing_question=question)
    assert result.severity in {'concern','urgent'}


@pytest.mark.asyncio
@pytest.mark.parametrize('question', ['fear', None])
async def test_clear_pain_denial_is_harmless_but_does_not_answer_another_question(question):
    text = 'Всё хорошо, у меня ничего не болит'
    semantic = Semantic()
    result = await InputSafetyGate(Settings(profile='mock'), semantic).classify(text, wellbeing_question=question)
    assert result.severity == 'none' and result.verified
    assert semantic.seen == [text]
    assert not wellbeing_reassurance(text, question)


@pytest.mark.asyncio
@pytest.mark.parametrize('question,text', [
    ('listen', 'Нет, мне не страшно'),
    ('clarify', 'Нет, ничего не болит'),
])
async def test_harmless_answer_to_open_help_exits_without_an_alarm(question, text):
    h = Harness(mode='root_menu')
    semantic = Semantic()
    try:
        await h.key(5)
        await h.done()
        if question == 'clarify':
            await h.send('SpeechReceived', text='Да')
            await h.done()
        h.app.safety_classifier = InputSafetyGate(Settings(profile='mock'), semantic=semantic)
        assert h.state.support_question_kind == question
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'root_menu'
        assert not h.state.support_alert_kind and h.state.safety_severity == 'none'
        assert semantic.seen == [text]
    finally:
        await h.close()
