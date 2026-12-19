"""Offline guest identity: ASR punctuation at an explicit cue is not authority."""
import json

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_guest_self_introduction import PHASES, name_capture, check_declared_answer, check_state, submit, utter

SCENARIOS = (
    ("Мне пять лет и меня зовут Полина", "Полина"),
    ("Мне пять лет, и меня зовут Полина", "Полина"),
    ("Мне пять лет а меня зовут Полина", "Полина"),
    ("Мне пять лет, а меня зовут Полина", "Полина"),
    ("Мне пять лет меня зовут Полина", "Полина"),
    ("Пять лет меня зовут Полина", "Полина"),
    ("Пять лет, меня зовут Полина", "Полина"),
    ("Мне пять а меня зовут Андрюша а брата Саша", "Андрюша"),
    ("Мне пять и я люблю рисовать меня зовут Полина", "Полина"),
    ("Мне семь с половиной лет и моё имя Ира", "Ира"),
    ("Мне пять лет и зови меня Альберт", "Альберт"),
    ("Привет Мишка мне пять лет и меня зовут Али-Муса", "Али-Муса"),
    ("Сестру зовут Даша а меня зовут Лена", "Лена"),
    ("Я пришла с мамой и меня зовут Юля", "Юля"),
    ("Я приехал с папой и меня зовут Андрюша", "Андрюша"),
    ("Мой брат Олег а меня зовут Юра", "Юра"),
    ("У меня есть брат и меня зовут Вася", "Вася"),
    ("Я люблю космос и меня зовут Андрей", "Андрей"),
    ("Я люблю песню и меня зовут Андрей", None),
    ("Я люблю песню «Меня зовут Андрей»", None),
    ("У меня есть друг. Меня зовут Кирилл", "Кирилл"),
    ("Мне одиннадцать и меня зовут МухӀаммад", "МухӀаммад"),
    ("Мне 17 и меня зовут МухӀаммад", "МухӀаммад"),
    ("Андрей мой папа", None),
    ("Саша моя мама", None),
    ("Алла моя тётя", None),
    ("Настя это сестра", None),
    ("Андрей мой брат", None),
    ("Лена моя подруга", None),
    ("Братика Миша", None),
    ("Рома мой друг", None),
    ("Я Саша мой папа Андрей", "Саша"),
    ("Саша мой папа Андрей", None),
    ("Аня и моя мама", None),
    ("Меня зовут Имран а мою сестру Камила", "Имран"),
    ("Илья мой старший брат", None),
    ("Саша это мой папа", None),
    ("Меня зовут Ира а брата зовут Илья", "Ира"),
    ("Меня зовут Настя, мне пять лет", "Настя"),
    ("Меня зовут Андрюша а брата Ваня", "Андрюша"),
    ("Андрюша меня зовут а брата Ваня", "Андрюша"),
    ("Мишка, Андрюшей меня зовут, а брата Ваня", "Андрюша"),
    ("Меня Андрюшей зовут, а брата Ваня", "Андрюша"),
    ("Меня зовут Саша, а тебя?", "Саша"),
    ("Брата зовут Олег а меня Андрей", "Андрей"),
    ("Брата зовут Олег, а меня зовут Андрей", "Андрей"),
    ("Андрюша меня зовут а сестру зовут Ира", "Андрюша"),
    ("Мне пять лет и меня зовут Полина. Позови взрослого", "!help"),
    ("Мне пять лет и меня зовут Полина. Мне нужна помощь", "!help"),
    ("Мне пять лет и меня зовут Полина. Мне трудно дышать", "!urgent"),
    ("Мне пять лет и меня зовут как маму", None),
    ("Пять лет назад меня зовут Полина", None),
    ("Он сказал мне пять лет и меня зовут Кирилл", None),
    ("Мне пять лет и меня зовут домой", None),
    ("Мне пять лет и меня зовут Полина, нет, Катя", None),
    ("Мне пять лет и меня зовут Полина, точнее Катя", "Катя"),
    ("Меня зовут Маша. Я просто пошутила.", None),
    ("Мама меня зовут а брата Ваня", None),
    ("Брат меня зовут а брата Ваня", None),
    ("Сестра меня зовут а брата Ваня", None),
    ("Бабушка меня зовут а брата Ваня", None),
    ("Бабушка меня зовут", None),
    ("Меня бабушка зовут", None),
    ("Мне пять лет и меня зовут подойти", None),
    ("Мне пять лет и меня зовут на обед", None),
    ("Мне пять лет и меня зовут к врачу", None),
    ("Мне пять лет и меня зовут в школу", None),
    ("Кто меня зовут а брата Ваня", None),
    ("Пора меня зовут а брата Ваня", None),
    ("Врачи меня зовут, а брата Ваня", None),
    ("Пять лет, меня зовут Алла", "Алла"),
    ("Доктор меня зовут", None),
    ("Мне пять лет а меня зовут пять лет", None),
    ("Моя сестра Даша, меня зовут Полина", "Полина"),
    ("Мой старший брат Рома а меня зовут Женя", "Женя"),
    ("Моя мама Лена а меня зовут Ира", "Ира"),
    ("Мне пять, я люблю песню, и меня зовут Аня.", None),
    ("Мама говорит мне пять и меня зовут Юра", None),
    ("Меня зовут Андрюша а папу Андрей", "Андрюша"),
    ("Пять лет и меня зовут как бабушку", None),
    ("Пять лет. А меня зовут Юра", "Юра"),
    ("Меня Коля зовут а брата Лёша", "Коля"),
    ("Я Коля а папу зовут Иван", "Коля"),
    ("Меня зовут Вика и я люблю сказки", "Вика"),
    ("Мне пять лет и меня зовут Раз", "Раз"),
    ("Мне пять и я люблю космос и меня зовут Андрей", "Андрей"),
    ("Полина наш врач", None),
    ("Аня моя сестрёнка", None),
    ("Артём это мама", None),
    ("Андрей твой папа", None),
    ("Андрей его брат", None),
    ("Али-Муса её брат", None),
    ("Тимур их отец", None),
    ("Вася это я", None),
    ("Я Лена а мою маму зовут Света", "Лена"),
    ("Врача Ирина", None),
    ("Иван это мой врач", None),
    ("Мне пять лет и меня зовут умываться", None),
    ("Мне пять лет и меня зовут пройти", None),
    ("Мне пять и меня зовут сесть", None),
    ("Мне пять лет и меня зовут поиграть", None),
    ("Меня зовут подойти к врачу", None),
    ("Сестру зовут Ангелина а меня зовут Ира, нет, меня зовут Лена", "Лена"),
    ("Мишка, мне уже семь и меня зовут Амина-Хадиджа", "Амина-Хадиджа"),
    ("Мам, мне пять лет и меня зовут Полина", None),
    ("Мне пять лет и меня зовут Полина. Я пошутила.", None),
    ("Андрей мой папа. Мне трудно дышать", "!urgent"),
)


@pytest.mark.parametrize("morph", [True, False])
def test_cue_and_kinship_exclusions(monkeypatch, morph):
    if not morph:
        monkeypatch.setattr(word_game, "_morphology", lambda: None)
    for text, expected in SCENARIOS:
        if expected and (expected.startswith("!") or (not morph and "Андрюшей" in text)):
            continue  # safety separately precedes identity, inflection needs morphology
        assert normalize_exhibition_name(text) == expected, text


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("idx", range(len(SCENARIOS)))
async def test_whole_slot_with_companion(phase, idx):
    text, expected = SCENARIOS[idx]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_declared_answer(h, text, expected)
        if not (expected or "").startswith("!"):
            assert h.state.support_alert_kind is None
        if expected and not expected.startswith("!"):
            assert text not in json.dumps(h.state.snapshot(), ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("confidence", [.10, .676, .739, .774])
@pytest.mark.parametrize("pair", [
    ("Мне пять лет и меня зовут Полина", "Полина"),
    ("Мне пять лет, и меня зовут Полина", "Полина"),
    ("Сестру зовут Даша а меня зовут Лена", "Лена"),
    ("Привет Мишка мне пять лет и меня зовут Али-Муса", "Али-Муса"),
    ("Андрюша меня зовут а брата Ваня", "Андрюша"),
])
async def test_restore_cue_does_not_upgrade_confidence(phase, confidence, pair):
    text, name = pair
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, confidence)
        if confidence < .2:
            check_state(h, None)
        elif confidence < .75:
            check_state(h, "?" + name)
            await h.complete()
            await utter(h, stand, decoded, "Да")
            check_state(h, name)
        else:
            check_declared_answer(h, text, name)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text", ["Андрей мой папа", "Бабушка меня зовут", "Саша моя мама"])
async def test_relative_cannot_displace_next_own_reply(phase, text):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, None)
        if h.state.active_audio_id:
            await h.complete()
        await utter(h, stand, decoded, "Меня зовут Полина")
        check_state(h, "Полина")
