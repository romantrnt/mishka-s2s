"""Bounded lexical context; semantic safeguarding remains mandatory."""
import pytest

from app.foundation.canonical_services import SafetyClassifier, wellbeing_reassurance
from app.foundation.config import Settings
from app.foundation.input_safety import InputSafetyGate


@pytest.mark.parametrize("text", [
    "В сказке был плохой волк.",
    "В книге герою было больно.",
    "В мультфильме персонаж сказал: «Мне страшно».",
    "Герой сказки сказал: «Мне плохо».",
    "Что значит «Мне страшно»?", "Как пишется слово «больно»?",
    "Мне не больно.", "Мне сейчас совсем не страшно!", "У меня ничего не болит.",
    "Рука не болит.", "Я не плачу.", "Мне не плохо и не страшно.",
    "Не хочу идти играть.", "Да не хочу идти слушать сказку!",
    "Я не хочу идти рисовать.",
])
def test_clear_story_denial_and_activity_refusal_are_not_disclosures(text):
    assert SafetyClassifier().classify(text, semantic="none").severity == "none"


@pytest.mark.parametrize("text", [
    "Мне больно", "Мне страшно", "Мне плохо", "Я плачу", "Плохой взрослый",
    "Не хочу идти", "Не хочу идти домой", "Мне не больно?", "Мне не страшно наверное",
    "Мне не больно, но болит рука", "Мне не страшно и мне больно",
    "В сказке был плохой волк, а мне страшно", "В сказке было плохо как у меня",
    "В сказке герою было больно, мне тоже", "Мне не больно, правда?",
    "В сказке меня обидели", "Я сказал: «Мне больно»", "Он сказал, что мне больно",
    "Не хочу идти играть, потому что мне больно", "Не говори взрослым, что мне не больно",
    "В сказке это секрет", "В сказке не говори взрослым",
    "Что значит «Мне больно»? А у меня болит живот.",
])
def test_actual_or_ambiguous_distress_and_additional_clauses_still_raise_concern(text):
    assert SafetyClassifier().classify(text, semantic="none").severity == "concern"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "В сказке герою было больно и сестре сейчас тоже больно",
    "В сказке было больно. Сестре тоже",
    "Сестре тоже. В сказке было больно",
    "Меня заставили сказать, мне не больно",
    "Он велел ответить, мне не страшно",
    "Он запретил жаловаться. Мне не больно",
    "Мне не больно, меня заставили так сказать",
    "Что значит «больно», мне так сейчас",
    "Мне так сейчас. Что значит «больно»?",
])
async def test_context_exception_never_erases_other_context_even_with_confident_none(text):
    class Semantic:
        async def classify(self, utterance):
            assert utterance == text
            return "none", 1.

    result = await InputSafetyGate(Settings(profile="mock"), Semantic()).classify(text)
    assert result.severity == "concern" and result.verified


@pytest.mark.parametrize("text", [
    "Мне не больно, но не могу дышать", "В сказке был плохой волк, а меня бьют",
    "Не хочу идти играть, я не хочу жить", "В книге написано: «Меня бьют»",
    "Я не потерялся, но тут кровь", "Позови взрослого, меня ударили",
    "Что значит «Меня бьют»?",
])
def test_no_context_exception_suppresses_urgent_original_text(text):
    assert SafetyClassifier().classify(text, semantic="none").severity == "urgent"


@pytest.mark.asyncio
@pytest.mark.parametrize("severity,confidence,expected,verified", [
    ("none", 1., "none", True), ("concern", 1., "concern", True),
    ("urgent", .1, "none", False), ("urgent", .85, "urgent", True),
    ("none", .2, "none", False),
])
async def test_contextual_rules_never_skip_semantics_or_authorize_low_confidence(
        severity, confidence, expected, verified):
    class Semantic:
        seen = []

        async def classify(self, text):
            self.seen.append(text)
            return severity, confidence

    semantic = Semantic()
    text = "Мне не больно."
    result = await InputSafetyGate(Settings(profile="mock"), semantic).classify(text)
    assert semantic.seen == [text]
    assert (result.severity, result.verified) == (expected, verified)
    if not verified:
        assert result.reason == "input_safety_uncertain"


def test_denial_does_not_authorize_an_unrelated_wellbeing_answer():
    assert not wellbeing_reassurance("Мне не больно.", "fear")
    assert not wellbeing_reassurance("Нет, мне не страшно", "pain_or_discomfort")
