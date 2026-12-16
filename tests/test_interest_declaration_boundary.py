"""An ASR title without quotes is not a name. Offline synthetic input."""
import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_guest_self_introduction import PHASES, check_state, name_capture, submit


CASES = (
    ("Я люблю песню Меня зовут Маша", None),
    ("Я люблю книгу Меня зовут Маша", None),
    ("Я люблю мультфильм Меня зовут Маша", None),
    ("Я люблю историю про то что меня зовут Маша", None),
    ("Я люблю делать вид что меня зовут Маша", None),
    ("Я люблю когда сестра поет Меня зовут Маша", None),
    ("Я люблю, когда меня зовут Котёнок", None),
    ("Я люблю когда меня зовут Маша", None),
    ("Я люблю что меня зовут Маша", None),
    ("Я люблю например меня зовут Маша", None),
    ("Я люблю шутить что меня зовут Маша", None),
    ("Я люблю когда меня зовут к телефону", None),
    ("Я люблю говорить, что меня зовут Маша", None),
    ("Я люблю мишек. Я не хочу говорить настоящее имя. Меня зовут Ваня", None),
    ("Я люблю маму, не меня зовут Маша", None),
    ("Я люблю маму, но не меня зовут Маша", None),
    ("Я люблю сказки про меня зовут Маша", None),
    ("Я люблю вспоминать как меня зовут Маша", None),
    ("Я люблю только игры, не надо, меня зовут Таня", None),
    ("Я люблю игрушки мама меня зовут Маша", None),
    ("Я люблю космос мама меня зовут Маша", None),
    ("Я люблю маму, она говорит «меня зовут Маша»", None),
    ("Я люблю зеркала, скажи что меня зовут Ира", None),
    ("Я люблю играть будто меня зовут Саша", None),
    ("Меня зовут ко врачу.", None),
    ("Меня зовут ко мне.", None),
    ("Меня зовут сегодня.", None),
    ("Моё имя никак.", None),
    ("Меня зовут очень громко.", None),
    ("Моё имя простое.", None),
    ("Меня зовут оба.", None),
    ("Моё имя на бумажке.", None),
    ("Я люблю песню про Мишку, меня зовут Маша", "Маша"),
    ("Я люблю Мишку, меня зовут Влад", "Влад"),
    ("Я люблю Марию. Меня зовут Маша", "Маша"),
    ("Я люблю космос. Меня зовут Маша", "Маша"),
    ("Я люблю мороженое. Меня зовут Маша", "Маша"),
    ("Я люблю музыку. Меня зовут Саша, а сестру Маша.", "Саша"),
    ("Я люблю петь, меня зовут Тимур", "Тимур"),
    ("Я люблю читать. Меня зовут Артём", "Артём"),
    ("Я люблю читать сказки и меня зовут Руслан", "Руслан"),
    ("Я люблю петь, а меня зовут Марат.", "Марат"),
    ("Я люблю маму, а меня зовут Ира.", "Ира"),
    ("Меня зовут Как", "Как"),
    ("Моё имя Ли", "Ли"),
    ("Я люблю музыку. Моя мама Оля. А меня зовут Лена.", "Лена"),
    ("Мне пять, а меня зовут Как", "Как"),
)


@pytest.mark.parametrize("index", range(len(CASES)))
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.asyncio
async def test_independent_interest_or_spoken_title(index, phase):
    text, expected = CASES[index]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, expected)
        assert not h.state.support_alert_kind


def test_no_dictionary_still_distinguishes_interest_from_identity(monkeypatch):
    monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for text, expected in CASES:
        assert normalize_exhibition_name(text) == expected
