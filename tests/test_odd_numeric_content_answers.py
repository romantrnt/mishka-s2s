"""The spoken content of a numbered option is distinct from its button number."""
from dataclasses import replace

import pytest

from app.foundation.canonical_contract import CanonicalRuntime
from app.foundation.game_engine import current_challenge, start
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio


def numeric_question():
    engine = start('odd_one_out', sequence=0, now=1., selection_button=4,
                   age_band='6-7', immersive=True, seed=0)
    index = next(i for i, question in enumerate(engine.deck)
                 if question.id == 'odd-6-7-24' and question.options[2] == (3, 'пять'))
    return replace(engine, challenge_index=index)


@pytest.mark.parametrize('text,button', [('Пять', 3), ('Я выбираю пять.', 3),
    ('Мой ответ пять', 3), ('Третий вариант', 3), ('Кнопка пять', 5), ('Кнопку пять', 5),
    ('Номер пять', 5), ('Пятый вариант', 5), ('5', 3), ('Кнопка 5', 5), ('Кнопка шесть', None),
    ('Число пять', 3), ('Лишнее пять', 3), ('Лишнее число пять', 3), ('Пять лишнее', 3),
    ('Выбираю число пять', 3), ('Мой ответ число пять', 3), ('Число 5', 3),
    ('Там пять', 3), ('Число пять будет лишнее', 3),
    ('Восемь', 2), ('8', 2), ('Лишнее число 8', 2), ('Кнопка восемь', None),
    ('Кнопка 8', None), ('Не число пять', None), ('Мама сказала число пять', None),
    ('Число пять или два', None), ('Число пять и два', None),
    ('Не пять', None), ('Пять или два', None),
    ('Мама сказала пять', None), ('«Пять»', None), ('Мне пять лет', None)])
def test_numeric_option_content_and_explicit_button_address_are_unambiguous(text, button):
    assert CanonicalRuntime._match_game_voice_button(numeric_question(), text) == button


@pytest.mark.asyncio
@pytest.mark.parametrize('text,correct', [('Пять', True), ('Третий вариант', True), ('Кнопка пять', False),
    ('Лишнее число пять', True), ('Пять лишнее', True), ('Мой ответ число пять', True)])
async def test_actual_app_scores_the_chosen_content_without_changing_button_semantics(text, correct):
    h = Harness(band='6-7')
    quick_public_audio(h)
    try:
        await h.launch('odd_one_out')
        engine = h.state.game_engine_state
        question = current_challenge(numeric_question())
        h.state.game_engine_state = replace(engine, deck=(question,), challenge_index=0)
        result = await h.send('SpeechReceived', text=text)
        assert result['reason'] == ('game_progress' if correct else 'game_retry')
        assert h.state.game_engine_state.round == int(correct)
    finally:
        await h.close()


@pytest.mark.parametrize('word,digits', [('восемь', '8'), ('десять', '10'),
    ('двенадцать', '12'), ('двадцать', '20'), ('тридцать', '30')])
def test_authored_numeric_content_outside_button_range_accepts_digit_asr(word, digits):
    engine = numeric_question()
    index = next(i for i, question in enumerate(engine.deck) if word in dict(question.options).values())
    engine = replace(engine, challenge_index=index)
    expected = next(button for button, label in current_challenge(engine).options if label == word)
    for text in (word, digits, 'Число ' + digits, 'Лишнее число ' + word):
        assert CanonicalRuntime._match_game_voice_button(engine, text) == expected


@pytest.mark.parametrize('text,expected', [('Пять', None), ('Два', 5), ('Кнопка пять', 5)])
def test_excluded_content_cannot_become_a_surviving_button_address(text, expected):
    engine = replace(numeric_question(), narrowed_options=(1, 5))
    assert CanonicalRuntime._match_game_voice_button(engine, text) == expected
