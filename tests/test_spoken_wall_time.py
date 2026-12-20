"""Synthetic terminal clock readings. Timetables and abbreviated digit sequences remain compact."""
import pytest

from app.foundation.s2s import prepare_provider_tts_text
from app.foundation.spoken_numbers import normalize_spoken_numbers as spoken


@pytest.mark.parametrize("source, expected", [
    ("Игра начнётся в 10:35.", "Игра начнётся в десять часов тридцать пять минут."),
    ("В 09:05", "В девять часов пять минут"),
    ("В 12:00!", "В двенадцать часов!"),
    ("Сейчас 01:01.", "Сейчас один час одна минута."),
    ("В 21:01.", "В двадцать один час одну минуту."),
    ("На часах 22:02.", "На часах двадцать два часа две минуты."),
    ("На часах 00:00.", "На часах ноль часов."),
    ("В 10:21", "В десять часов двадцать одну минуту"),
    ("В 16:22", "В шестнадцать часов двадцать две минуты"),
    ("Сейчас 03:11", "Сейчас три часа одиннадцать минут"),
    ("В 23:59?", "В двадцать три часа пятьдесят девять минут?"),
])
def test_full_wall_clock_gender_and_case(source, expected, monkeypatch):
    monkeypatch.setattr("app.foundation.russian_stress._get_ruaccent", lambda: None)
    actual = spoken(source, clock_units=True)
    assert actual == expected
    assert spoken(actual, clock_units=True) == expected
    ready = prepare_provider_tts_text("shtorm_ru", source)
    assert ready.replace("+", "").rstrip(".") == expected.rstrip(".")
    assert prepare_provider_tts_text("shtorm_ru", ready) == ready


@pytest.mark.parametrize("source", [
    "Приём 17 декабря 2026 г. в 14:05.", "Встреча в 09:05.", "Приём в 14:30, кабинет 12", "Счёт 10:35.", "Масштаб 1:10.", "В 12:03:10.",
    "Результат 10:35", "В 10:35 часов.", "В 10:35 и в 11:00 утра.",
    "Осталось 01:01.", "К 14:30.", "10:35", "12:04 = 3",
])
def test_numbers_without_a_terminal_wall_time_keep_their_meaning(source):
    assert spoken(source, clock_units=True) == spoken(source)
    assert spoken("В 09:05") == "В девять ноль пять"
