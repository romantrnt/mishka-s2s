"""Inflected button choices retain whole-utterance and current-question authority."""
from dataclasses import replace

import pytest

from app.foundation.canonical_contract import CanonicalRuntime
from app.foundation.game_engine import current_challenge
from app.foundation.s2s import AudioChunk
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_odd_numeric_content_answers import numeric_question


@pytest.mark.parametrize("text,button", [
    ("Первую кнопку", 1), ("Я выбираю вторую", 2), ("Третью", 3),
    ("Третье", 3), ("Третьего", 3), ("Третьей", 3), ("Третьему", 3), ("Третьим", 3),
    ("Я выбираю третью кнопку", 3), ("Третий ответ", 3),
    ("Нажми третью кнопку", 3), ("Хочу выбрать третий вариант", 3),
    ("Возьму четвертую кнопку", 4), ("Пятую", 5), ("Шестую", None),
    ("Седьмое", None), ("Не выбираю третью кнопку", None),
    ("Третий или второй ответ", None), ("Третья кнопка мне не нравится", None),
    ("Мама сказала третий вариант", None), ("«Третью кнопку»", None),
    ("Мне три года", None), ("У меня три машинки", None),
])
def test_ordinal_choice_is_complete_and_still_requires_an_available_answer(text, button):
    assert CanonicalRuntime._match_game_voice_button(numeric_question(), text) == button


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Третью", "Я выбираю третью кнопку", "Третий ответ"])
async def test_application_accepts_inflected_ordinal_once_and_keeps_prompt_owner(text):
    h = Harness(band="6-7")
    render = quick_public_audio(h)
    async def synthesize(text, token, cancelled):
        render.texts.append(text)
        return AudioChunk((.1, .2), 24000, token)
    render.synthesize = synthesize
    h.app._load_game_asset = lambda *args: None  # Synthetic PCM keeps this test on answer ownership.
    try:
        await h.launch("odd_one_out")
        question = current_challenge(numeric_question())
        h.state.game_engine_state = replace(h.state.game_engine_state,
            deck=(question,), challenge_index=0)
        before = h.state.game_engine_state
        result = await h.send("SpeechReceived", text=text)
        assert result["reason"] == "game_progress"
        assert h.state.game_engine_state.round == before.round + 1
        assert h.state.game_engine_state.held == before.held
        lease = h.state.playback_lease
        await h.send("SpeechReceived", text=text)
        assert h.state.game_engine_state.round == before.round + 1
        assert h.state.playback_lease == lease
    finally:
        await h.close()
