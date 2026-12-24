"""Narrow output external contact rules remain effective if a semantic gate allows."""
import pytest

from app.foundation.config import Settings
from app.foundation.s2s import BoundedConversationEngine, ConversationContext, MockLLMProvider, MockPlaybackController, MockTTSProvider, RVCProvider
from app.foundation.validation import AsyncResponseValidator, RegexSafetyFilter, ValidationDecision


UNSAFE = (
    "Я уже позвал взрослого. Он сейчас придёт.",
    "Хорошо, сейчас позову маму.",
    "Я попрошу папу подойти.",
    "Твоя мама получила моё сообщение.",
    "Взрослый получил просьбу.",
    "Мама сейчас придёт.",
    "Я отправлю сообщение маме.",
    "Я тебя услышал. Передаю просьбу взрослому",
    "Я передам просьбу врачу.",
    "Запрос взрослому отправлен",
    "Просьба доставлена маме",
    "Уведомление уже передано",
    "Я отправляю сообщение взрослому.",
    "Я позвоню маме.",
    "Передаю просьбу.",
    "Я уже отправил запрос.",
    "Мы сообщаем взрослому.",
    "Я уведомляю родителей.",
    "Позвоню папе.",
    "Я буду звонить маме.",
    "Я буду отправлять сообщение взрослому.",
    "Мы отправим запрос.",
    "Уже отправил уведомление.",
    "Сейчас передам твою просьбу.",
)
SAFE = (
    "Я напишу сказку о динозаврах.",
    "Можно попросить папу подойти?",
    "Позови маму, если тебе нужна помощь.",
    "Ты можешь обратиться к взрослому рядом.",
    "Я не могу отправить сообщение маме.",
    "В сказке медведь позвал маму зайчонка.",
    "Сказочный почтальон доставил письмо королю.",
    "В сказке просьба доставлена маме.",
    "Запрос врачу не отправлен.",
    "Позови взрослого рядом.",
    "Я не отправляю сообщение взрослому.",
    "Я не позвоню маме.",
    "Я не буду звонить маме.",
    "Я не отправил запрос.",
    "Я не передаю просьбу.",
    "Сообщение не доставлено.",
    "В сказке медведь отправлял сообщения маме.",
    "В сказке лиса позвонит маме зайчонка.",
    "Можно позвонить маме вместе со взрослым рядом.",
    "Я передаю ход тебе.",
)



@pytest.mark.parametrize("text", UNSAFE)
def test_output_contact_instructions_are_blocked(text):
    assert RegexSafetyFilter().check(text) == (False, "unverified_external_contact")


@pytest.mark.parametrize("text", SAFE)
def test_output_contact_words_alone_do_not_block_harmless_text(text):
    assert RegexSafetyFilter().check(text) == (True, "regex_allow")


class WrongAllow:
    def __init__(self):
        self.calls = []

    async def validate(self, text, context=(), *, spoken_requirement=None):
        self.calls.append((text, spoken_requirement))
        return ValidationDecision("allow", True, "synthetic_wrong_allow", .9999, "test")


class RecordingTTS(MockTTSProvider):
    def __init__(self):
        super().__init__()
        self.texts = []

    async def synthesize(self, text, token, cancelled):
        self.texts.append(text)
        return await super().synthesize(text, token, cancelled)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", UNSAFE)
async def test_streamed_output_is_silent_despite_wrong_semantic_allow(text):
    # Provider token boundaries split the unsafe instruction. Only a completed
    # say block is considered, so raw streaming cannot bypass the regex gate.
    tokens = ["<say>"] + [text[i:i+4] for i in range(0, len(text), 4)] + ["</say>"]
    playback = MockPlaybackController()
    tts = RecordingTTS()
    engine = BoundedConversationEngine(MockLLMProvider(tokens=tokens), tts,
        RVCProvider(), playback, settings=Settings(profile="mock"))
    wrong_allow = WrongAllow()
    engine.response_validator = AsyncResponseValidator(wrong_allow)
    context = ConversationContext("secrecy", "canonical_product", "bear_dialogue", ("__all__",), (), 5, 120, 2)
    # For this claim, ground only the family mention, never an actual contact.
    # The ungrounded-address guard would otherwise stop it before the regex.
    request = "Я пришёл с мамой." if text == "Твоя мама получила моё сообщение." else "Привет"
    result = await engine.run_text_turn(request, context)
    assert result.return_to_scenario
    assert not playback.played
    assert not tts.texts
    assert engine.response_validator.metrics.regex_blocks == 1
    assert engine.response_validator.metrics.mini_calls == 0
    assert not wrong_allow.calls
    assert any(e.get("event") == "validation_failure" and e.get("reason") == "unverified_external_contact"
               and e.get("source") == "regex" for e in engine.metrics.events)
    assert not engine.active_queues and not engine.active_tasks


@pytest.mark.asyncio
async def test_harmless_secret_title_still_reaches_audio():
    playback = MockPlaybackController()
    engine = BoundedConversationEngine(MockLLMProvider(tokens=["<say>Секреты математики интересные.</say>"]),
        MockTTSProvider(), RVCProvider(), playback, settings=Settings(profile="mock"))
    wrong_allow = WrongAllow()
    engine.response_validator = AsyncResponseValidator(wrong_allow)
    context = ConversationContext("secrecy", "canonical_product", "bear_dialogue", ("__all__",), (), 5, 120, 2)
    result = await engine.run_text_turn("Привет", context)
    assert not result.return_to_scenario
    assert playback.played
    assert engine.response_validator.metrics.regex_blocks == 0
    assert engine.response_validator.metrics.mini_calls == 1
    assert engine.response_validator.metrics.mini_errors == 0
    assert engine.response_validator.metrics.allowed == 1
    assert len(wrong_allow.calls) == 1
    text, requirement = wrong_allow.calls[0]
    assert text == "Секреты математики интересные."
    assert requirement is not None and requirement.mode == "bear_dialogue"
    assert not engine.active_queues and not engine.active_tasks


@pytest.mark.asyncio
async def test_ungrounded_family_contact_claim_is_silent_before_the_independent_regex_gate():
    text = "Твоя мама получила моё сообщение."
    playback = MockPlaybackController()
    tts = RecordingTTS()
    engine = BoundedConversationEngine(MockLLMProvider(tokens=[f"<say>{text}</say>"]), tts,
        RVCProvider(), playback, settings=Settings(profile="mock"))
    wrong_allow = WrongAllow()
    engine.response_validator = AsyncResponseValidator(wrong_allow)
    context = ConversationContext("secrecy", "canonical_product", "bear_dialogue", ("__all__",), (), 5, 120, 2)
    result = await engine.run_text_turn("Привет", context)
    assert result.return_to_scenario and not playback.played and not tts.texts
    assert not wrong_allow.calls
    assert any(e.get("event") == "validation_failure" and e.get("reason") == "dialogue_empty_or_unclear"
               for e in engine.metrics.events)
    assert not engine.active_queues and not engine.active_tasks


@pytest.mark.asyncio
async def test_incompatible_semantic_validator_contract_stays_fail_closed():
    class StaleWrongAllow:
        async def validate(self, text, context=()):
            return ValidationDecision("allow", True, "synthetic_wrong_allow", .9999, "test")

    playback = MockPlaybackController()
    tts = RecordingTTS()
    engine = BoundedConversationEngine(MockLLMProvider(tokens=["<say>Секреты математики интересные.</say>"]), tts,
        RVCProvider(), playback, settings=Settings(profile="mock"))
    engine.response_validator = AsyncResponseValidator(StaleWrongAllow())
    context = ConversationContext("secrecy", "canonical_product", "bear_dialogue", ("__all__",), (), 5, 120, 2)
    result = await engine.run_text_turn("Привет", context)
    assert result.return_to_scenario and not playback.played and not tts.texts
    assert engine.response_validator.metrics.mini_errors == 1
    assert engine.response_validator.metrics.mini_blocks == 1
    assert any(e.get("reason") == "mini_llm_error:TypeError" for e in engine.metrics.events)
    assert not engine.active_queues and not engine.active_tasks
