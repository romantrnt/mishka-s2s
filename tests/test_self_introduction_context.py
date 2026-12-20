"""Counterexamples for long-name extraction. Public data and scripted ASR only."""
import json
from pathlib import Path

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_guest_self_introduction import submit, check_declared_answer, name_capture, PHASES


NON_NAMES = (
    "Меня зовут одеваться",
    "Меня зовут купаться",
    "Меня зовут танцевать",
    "Меня зовут мальчики",
    "Мне пять, меня зовут шестилетний",
    "Мне пять, меня зовут восьмой",
    "Мне пять, меня зовут смеяться",
    "Меня зовут подруги",
    "Мне пять, меня зовут подруги",
    "Меня зовут почему-то",
    "Меня зовут повсюду",
    "Зови меня когда хочешь",
    "Зови меня всегда",
    "Меня зовут Аня, хотя на самом деле я Лиза.",
    "Меня зовут Лена. А я Таня.",
    "Меня зовут Маша, а я вообще Вика.",
    "Мне пять, но меня зовут как маму.",
    "Мне пять, меня зовут Стой!",
    "Меня зовут Анюта, но это неправда.",
    "Меня зовут Анюта. Это неправда.",
    "Меня зовут Антон. Я пошутил",
    "Меня зовут Маша, я пошутил.",
    "Моё имя Саша? Я не знаю.",
    "Меня зовут Лена, хотя нет, Маша.",
    "Меня зовут как бабушку.",
    "Моё имя забыл?",
    "Меня зовут на-н-на Таня",
    "Меня зовут Игорь, но это не так",
    "Меня зовут Саша, я просто пошутил",
    "Меня зовут Анна, а я Саша",
    "Меня зовут Али, но вообще-то я Вася",
    "Меня зовут Лена. А я ведь Катя.",
    "Ой меня зовут кушать",
    "Меня зовут кушать, пока",
    "Мне пять, а меня зовут на обед",
    "Мне пять, меня зовут в комнату",
    "Мне пять, меня зовут на другой этаж.",
    "Меня зовут в гости.",
    "Мне пять, меня зовут так же, как маму.",
    "Моё имя ты забыл?",
    "А моё имя какое?",
    "Моё имя как пишется?",
    "Меня зовут вторая мама",
    "Меня зовут Лена нет это маму зовут Лена",
    "Меня зовут Лена это я неправильно сказала",
    "Меня зовут он сказал Миша",
    "Мама, а меня зовут Оля?",
    "Меня зовут сестра",
    "Привет, меня зовут ждать нельзя",
    "Моё имя будет секретом.",
    "Меня зовут назад",
    "Меня зовут бабушка",
    "Меня зовут медсестра",
)
NAMES = (
    ("Меня зовут Лена, а я танцую", "Лена"),
    ("Меня зовут Саша, а я играю.", "Саша"),
    ("Меня зовут Саша, а я люблю зефир.", "Саша"),
    ("Меня зовут Александр, но зови меня Саша", "Саша"),
    ("Меня зовут Маша, мама зовёт меня ласково.", "Маша"),
    ("Меня зовут Саша, а сестру Аня", "Саша"),
    ("Меня зовут Дал", "Дал"),
    ("Меня зовут Ли", "Ли"),
    ("Меня зовут Амина-Хадиджа", "Амина-Хадиджа"),
    ("И меня зовут На", "На"),
    ("Меня зовут Эм", "Эм"),
    ("Меня зовут МухӀаммад", "МухӀаммад"),
    ("Меня зовут Вали", "Вали"),
    ("Меня зовут Тая", "Тая"),
    ("Меня зовут Любовь", "Любовь"),
    ("Меня зовут Дана", "Дана"),
    ("Меня зовут Потом", "Потом"),
    ("Моё имя Потом", "Потом"),
    ("Зови меня Вперёд", "Вперёд"),
    ("Моё имя На", "На"),
    ("Моё имя Ты", "Ты"),
    ("Мне пять и я люблю играть. Меня зовут Руслан.", "Руслан"),
    ("У меня есть брат, его зовут Миша. А меня зовут Майя, и мне семь с половиной", "Майя"),
    ("Зовут меня Руслан", "Руслан"),
    ("Мне пять, меня зовут Ира, а брат — Рома", "Ира"),
    ("Я люблю рисовать, моё имя Ира. А тебя как?", "Ира"),
    ("Привет, я Али-Муса, мне пять лет.", "Али-Муса"),
    ("Меня зовут Андрюша, а брата зовут Олег. А тебя?", "Андрюша"),
)
SAMPLES = tuple((s, None) for s in NON_NAMES) + NAMES


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("index", range(len(SAMPLES)))
async def test_negative_and_competing_identity_speech(phase, index):
    text, expected = SAMPLES[index]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_declared_answer(h, text, expected)


@pytest.mark.parametrize("morph", [True, False])
def test_lexical_controls_and_every_public_name(monkeypatch, morph):
    if morph:
        assert word_game._morphology() is not None
    else:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    differences = [(i, got, name) for i, (text, name) in enumerate(SAMPLES)
                   if (got := normalize_exhibition_name(text)) != name]
    assert not differences, differences
    rows = json.loads(Path("assets/names/manifest.json").read_text(encoding="utf-8"))["entries"]
    names = {r["key"] for r in rows}
    assert len(names) >= 239
    for template in ("Меня зовут {}", "Мне пять, а меня зовут {}", "{} меня зовут",
                     "Меня зовут {}, а брата зовут Андрей"):
        wrong = [s for s in names if (normalize_exhibition_name(template.format(s)) or "").casefold() != s.casefold()]
        assert not wrong, (template, wrong)
