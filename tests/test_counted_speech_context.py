"""Russian count agreement, key labels and the spoken copy only.

Checks the text sent to the provider, not the model's actual pronunciation.
Only a trusted local morphology table may add a reading to free prose.
"""
from types import SimpleNamespace

import pytest

from app.foundation import word_game
from app.foundation.experimental_voice import ExperimentalTTSProvider
from app.foundation.s2s import prepare_provider_tts_text, SentenceChunker
from app.foundation.spoken_numbers import normalize_spoken_numbers as spoken
from app.foundation.voice_pipeline import prepare_shtorm_text
from test_russian_stress_streaming_ipc import endpoint


COUNTS = (
    ("У меня 2 руки и 2 ноги.", "У меня две руки и две ноги."),
    ("У кота 2 лапы и 2 уха.", "У кота две лапы и два уха."),
    ("На столе 2 картинки и 1 яблоко.", "На столе две картинки и одно яблоко."),
    ("Осталась 1 попытка.", "Осталась одна попытка."),
    ("Что за 1 сказка?", "Что за одна сказка?"),
    ("У меня 1 имя.", "У меня одно имя."),
    ("У нас 1 море и 2 реки.", "У нас одно море и две реки."),
    ("Придумай 1 историю.", "Придумай одну историю."),
    ("Дай мне 1 ладошку.", "Дай мне одну ладошку."),
    ("Покажи 1 синюю кнопку.", "Покажи одну синюю кнопку."),
    ("Вспомним 2 короткие истории.", "Вспомним две короткие истории."),
    ("Посчитай 2 красные звёздочки.", "Посчитай две красные звёздочки."),
    ("Тут 2 сестрёнки и 2 брата.", "Тут две сестрёнки и два брата."),
    ("В лесу 2 лисы и 1 медведь.", "В лесу две лисы и один медведь."),
    ("Сегодня будет 1 занятие.", "Сегодня будет одно занятие."),
    ("Я знаю 21 сказку.", "Я знаю двадцать одну сказку."),
    ("Нарисуем 22 машинки.", "Нарисуем двадцать две машинки."),
    ("На небе 101 облако и 102 звезды.", "На небе сто одно облако и сто две звезды."),
    ("Найди 2 подсказки из 5.", "Найди две подсказки из пяти."),
    ("На 3-й кнопке стрелка.", "На третьей кнопке стрелка."),
    ("В 1-й игре найди 2 пары.", "В первой игре найди две пары."),
    ("В 1-й палате окно.", "В первой палате окно."),
    ("Во 2-й истории есть волк.", "Во второй истории есть волк."),
    ("К 3-й двери.", "К третьей двери."),
    ("Из 1-й комнаты.", "Из первой комнаты."),
    ("А на 21-й странице?", "А на двадцать первой странице?"),
    ("Прикоснись к 2-й картинке.", "Прикоснись ко второй картинке."),
    ("Иди в 2-й кабинет.", "Иди во второй кабинет."),
    ("В 2-й игре.", "Во второй игре."),
    ("Начни с 2-й ступеньки.", "Начни со второй ступеньки."),
    ("Я вижу 1 кота.", "Я вижу одного кота."),
    ("Покажи 1 зайчика.", "Покажи одного зайчика."),
    ("У окна 1 зайчик.", "У окна один зайчик."),
    ("В 1-й большой дом.", "В первый большой дом."),
    ("Я в 1-й большой комнате.", "Я в первой большой комнате."),
    ("Нажми 1 с мамой.", "Нажми один с мамой."),
    ("Кнопка 2 с картинкой.", "Кнопка два с картинкой."),
    ("На цифре 1 с рисунком.", "На цифре один с рисунком."),
    ("Выбери 1 с папой.", "Выбери один с папой."),
    ("Нажми 2 с закрытыми глазами.", "Нажми два с закрытыми глазами."),
)
CONTROLS = (
    ("Нажми 1 и 2.", "Нажми один и два."),
    ("Цифра 2 на телефоне.", "Цифра два на телефоне."),
    ("Кнопка 1. Сказка.", "Кнопка один. Сказка."),
    ("Это 1-й этаж.", "Это первый этаж."),
    ("Пройди в 1-й кабинет.", "Пройди в первый кабинет."),
    ("В 1-й комнате.", "В первой комнате."),
    ("На 2-м этаже.", "На втором этаже."),
    ("Нажми на 2-ю кнопку.", "Нажми на вторую кнопку."),
    ("Подожди 1 мин.", "Подожди одну минуту."),
    ("Через 1 с начнём.", "Через одну секунду начнём."),
    ("Подожди 2 с и отпусти.", "Подожди две секунды и отпусти."),
    ("Удерживай кнопку 2 с.", "Удерживай кнопку две секунды."),
    ("Пройдёт 1 с.", "Пройдёт одна секунда."),
    ("У меня 2 мяча.", "У меня два мяча."),
    ("На ветке 12 птиц.", "На ветке двенадцать птиц."),
    ("В 2-м кабинете.", "Во втором кабинете."),
    ("Нажми 1 с мамой.", "Нажми один с мамой."),
    ("Держи 1 с.", "Держи одну секунду."),
    ("Удерживай кнопку 1 с.", "Удерживай кнопку одну секунду."),
    ("Подождём ещё 1 мин.", "Подождём ещё одну минуту."),
    ("Подождите ещё 21 сек.", "Подождите ещё двадцать одну секунду."),
    ("Держи 1 мин и 1 с.", "Держи одну минуту и одну секунду."),
    ("Включи игру под номером 2.", "Включи игру под номером два."),
    ("Зайди в кабинет №12Г.", "Зайди в кабинет номер двенадцать гэ."),
    ("Палата № 12Б.", "Палата номер двенадцать бэ."),
    ("Твой номер 12С.", "Твой номер двенадцать эс."),
    ("Твой номер 12Г.", "Твой номер двенадцать гэ."),
    ("№12А.", "номер двенадцать а."),
    ("Кубик весит 12г.", "Кубик весит двенадцать граммов."),
    ("У окна 12 Г.", "У окна двенадцать граммов."),
    ("Подойди к 2-му окну.", "Подойди ко второму окну."),
    ("Спустись с 2-го этажа.", "Спустись со второго этажа."),
    ("Он стоит с 2-м зайчиком.", "Он стоит со вторым зайчиком."),
    ("Подойди к 2 окнам.", "Подойди к двум окнам."),
    ("С 2 друзьями.", "С двумя друзьями."),
    ("Я в 22-м кабинете.", "Я в двадцать втором кабинете."),
    ("Там 11 машин и 112 лодок.", "Там одиннадцать машин и сто двенадцать лодок."),
    ("Код 012.", "Код ноль один два."),
    ("Номер 21.", "Номер двадцать один."),
    ("Кабинет 12Б.", "Кабинет двенадцать бэ."),
    ("В 09:05.", "В девять ноль пять."),
    ("Сегодня 2 декабря.", "Сегодня второе декабря."),
    ("2-3 минуты.", "от двух до трёх минут."),
    ("С 2 до 3 минут.", "С двух до трёх минут."),
    ("При 2 °C.", "При двух градусах по Цельсию."),
    ("Один из 3 котят.", "Один из трёх котят."),
    ("−2 °C.", "минус два градуса по Цельсию."),
    ("Неделя 2.", "Неделя два."),
    ("1. Игра.", "один. Игра."),
    ("Это 2.", "Это два."),
    ("У меня 2 выдумляшовы.", "У меня два выдумляшовы."),
)


@pytest.mark.parametrize("raw, expected", COUNTS + CONTROLS)
def test_agreement_preserves_punctuation_and_values(raw, expected):
    assert spoken(raw) == expected
    assert spoken(expected) == expected


@pytest.mark.parametrize("raw, expected", CONTROLS)
def test_without_a_morphological_dictionary(monkeypatch, raw, expected):
    monkeypatch.setattr(word_game, "_morphology", lambda: None)
    assert spoken(raw) == expected


@pytest.mark.parametrize("raw, expected", COUNTS)
def test_direct_and_repeated_provider_inputs_agree(raw, expected):
    provider = SimpleNamespace(provider_name="shtorm_ru", _config={"limits": {"max_text_chars": 1000}})
    normalized = prepare_shtorm_text(expected)
    assert prepare_provider_tts_text("shtorm_ru", raw) == normalized
    assert ExperimentalTTSProvider._spoken_request_text(provider, raw) == normalized
    assert ExperimentalTTSProvider._spoken_request_text(provider, normalized) == normalized
    assert prepare_provider_tts_text("vox555", raw) == prepare_provider_tts_text("vox555", expected)
    assert prepare_provider_tts_text("silero", raw) == raw


@pytest.mark.parametrize("raw, expected", [COUNTS[0], COUNTS[10], COUNTS[20], COUNTS[-1]])
def test_all_token_boundaries_reach_the_same_count(raw, expected):
    for cut in range(len(raw) + 1):
        chunker = SentenceChunker(min_sentences=1, max_sentences=1)
        chunks = chunker.feed(raw[:cut]) + chunker.feed(raw[cut:]) + chunker.flush()
        assert [spoken(chunk) for chunk in chunks] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw, expected", [
    ("У ёжика 2 лапки в варежках.", "У ёжика две лапки в варежках."),
    ("Я знаю 1 смешную историю.", "Я знаю одну смешную историю."),
    ("Удерживай кнопку 1 с.", "Удерживай кнопку одну секунду."),
    ("Нажми 1 с мамой.", "Нажми один с мамой."),
    ("Твой номер 15Г.", "Твой номер пятнадцать гэ."),
    ("На 3-й кнопке.", "На третьей кнопке."),
    ("Котята живут в 1-й комнате.", "Котята живут в первой комнате."),
    ("Подожди 2 с.", "Подожди две секунды."),
])
async def test_synthetic_shtorm_protocol_whole_semantic_and_native_agree(endpoint, raw, expected):
    """Assert the real IPC payload, not the acoustic quality of a fake PCM frame."""
    provider, observed = endpoint
    try:
        await provider.synthesize(raw, 43, lambda: False)
        await provider.synthesize_stream_chunk(raw, 44, lambda: False, first_chunk=True)
        frames = [frame async for frame in provider.synthesize_audio_stream(
            raw, 45, lambda: False, first_chunk=True)]
        assert frames and all(frame.token == 45 for frame in frames)
        assert [text for _, text in observed()] == [prepare_shtorm_text(expected)] * 3
    finally:
        await provider.close()
