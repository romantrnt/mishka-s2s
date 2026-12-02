"""Point 5 tests: Roman replace-rus.txt merge, conflict preservation, contextual homographs, SSML & speed."""
import time
import xml.etree.ElementTree as ET

import pytest

from app.foundation import russian_stress
from app.foundation.russian_stress import apply_stress, load_stress_tables
from app.foundation.voice_pipeline import normalize_text, plan_prosody, prepare_shtorm_text


def test_dictionary_loads_cleanly_and_preserves_existing_project_rules():
    tables = load_stress_tables()
    assert tables["imported"] > 14_000
    assert tables["ci_words"].get("аввакум") == "Аввак+ум"
    # Bare homographs are never pinned statically.
    for word in ("белки", "белка", "замок", "замка", "мука", "стоит", "стоят", "атлас"):
        assert word not in tables["ci_words"]
        assert word not in tables["cs_words"]
    # _YO_REPLACEMENTS ("твоем" -> "твоём") must never be degraded to RHVoice "тваём".
    assert "твоём" in normalize_text("В твоем доме")
    assert "тваём" not in normalize_text("В твоем доме")
    # _PRONUNCIATION_REPLACEMENTS preserved cleanly.
    out = normalize_text("Наш API и TTS работают отлично.")
    assert "эй-пи-ай" in out and "ти-ти-эс" in out
    # Punctuation & quotes are never stripped into garbage by replace-rus.txt non-alpha entries.
    ssml = plan_prosody("Смотри: «живой свет» — чудо… правда; да?")
    root = ET.fromstring(ssml)
    assert root.tag == "speak"


@pytest.mark.parametrize("animal_sentence,protein_sentence,a_expected,b_expected", [
    ("В парке бегают белки.", "В яйцах есть белки.", "б+елки", "белк+и"),
    ("Мы видели рыжую белку в лесу.", "Много белка содержится в твороге.", "б+елку", "белк+а"),
    ("Рыцарь вошёл в старинный замок.", "Мастер починил дверной замок.", "з+амок", "зам+ок"),
    ("Пшеничная мука для пирога.", "Эта боль — настоящая мука.", "мук+а", "м+ука"),
    ("На столе стоят кружки для чая.", "Дети ходят в школьные кружки рисования.", "кр+ужки", "кружк+и"),
    ("Часы показывают стрелки вперёд.", "Меткие стрелки попали в мишень.", "стр+елки", "стрелк+и"),
    ("Платье из мягкого хлопка.", "Громкий хлопок в ладоши.", "хл+опка", "хлоп+ок"),
    ("Белый хлопок растёт в поле.", "Раздался громкий хлопок.", "хл+опок", "хлоп+ок"),
])
def test_contextual_homograph_disambiguation(animal_sentence, protein_sentence, a_expected, b_expected):
    a_silero = apply_stress(animal_sentence, style="silero")
    b_silero = apply_stress(protein_sentence, style="silero")
    assert a_expected in a_silero
    assert b_expected in b_silero
    assert a_silero != b_silero

    a_acute = normalize_text(animal_sentence)
    b_acute = normalize_text(protein_sentence)
    assert "+" not in a_acute and "+" not in b_acute
    assert "\u0301" in a_acute and "\u0301" in b_acute
    assert a_acute != b_acute


def test_ambiguous_neutral_homograph_not_pinned(monkeypatch):
    monkeypatch.setattr(russian_stress, "_get_ruaccent", lambda: None)
    assert apply_stress("Слово белки.") == "Слово белки."
    assert apply_stress("Вот замок.", style="silero") == "Вот замок."


def test_roman_dictionary_words_and_ssml_safety():
    acute_out = normalize_text("Аввакум и Батильды встретились у Atari.")
    assert "Авваку\u0301м" in acute_out and "Бати\u0301льды" in acute_out and "Ата\u0301ри" in acute_out
    assert "+" not in acute_out
    ssml = plan_prosody("В парке бегают белки. В яйцах есть белки.")
    assert "б+елки" in ssml and "белк+и" in ssml
    ET.fromstring(ssml)


def test_stress_preprocessing_is_sub_millisecond():
    # Warm cache first.
    normalize_text("В парке бегают белки, а завтра будет солнце.")
    samples = [
        "В парке бегают белки.",
        "В яйцах есть белки.",
        "Рыцарь вошёл в старинный замок, но забыл ключ от дверного замка.",
        "Привет! Сегодня ясная погода, плюс пять градусов.",
    ] * 50
    t0 = time.perf_counter()
    for s in samples:
        normalize_text(s)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    per_utterance_ms = elapsed_ms / len(samples)
    assert per_utterance_ms < 1.0, f"Too slow: {per_utterance_ms:.3f} ms/utterance"


def test_prepare_shtorm_text_expands_numbers_dates_units_abbreviations_before_stress():
    out = prepare_shtorm_text("Приём 01.12.2026 в 14:30, каб. № 5, тепло +15°C и 10 мин ожидания")
    assert "<speak>" not in out and "\u0301" not in out
    assert not any(ch.isdigit() for ch in out)
    plain = out.replace("+", "")
    assert "кабинет номер пять" in plain and "тепл+о" in out
    assert "градусов по Цельсию" in plain and "десять минут" in plain
    assert out.endswith(".")


def test_same_sentence_homographs_and_monosyllabic_yo_rules():
    same_sentence = prepare_shtorm_text("В лесу бегают белки, а в яйцах есть белки.")
    assert "б+елки" in same_sentence and "белк+и" in same_sentence
    nuts_sentence = prepare_shtorm_text("Белки ели орешки, а в орешках есть белки.")
    assert nuts_sentence.startswith("Б+елки") and "белк+и." in nuts_sentence
    two_locks = prepare_shtorm_text("Замок открыли ключом, а старинный замок стоял на горе.")
    assert "Зам+ок" in two_locks and "з+амок" in two_locks
    river_locks = prepare_shtorm_text("На двери висит замок, а за рекой стоит замок.")
    assert "зам+ок," in river_locks and "з+амок." in river_locks
    assert "б+елки-метёлки" in prepare_shtorm_text("расскажем об этом белки-метёлки.")
    monosyllabic_yo = prepare_shtorm_text("Кто тут ежик и теплый мед в дом несет")
    for forbidden in ("+ё", "ё\u0301", "кт+о", "т+ут", "д+ом", "м+ёд"):
        assert forbidden not in monosyllabic_yo
    assert "ёжик" in monosyllabic_yo and "тёплый" in monosyllabic_yo and "несёт" in monosyllabic_yo
    # Idempotency on pre-stressed input: no double '+' inside one word.
    assert apply_stress("молод+ец +атлас", style="silero") == "молод+ец +атлас"
    # Lowercase source token must preserve lowercase even if dictionary entry starts capitalized.
    assert apply_stress("по цепи кругом.", style="silero") in ("по цепи круг+ом.", "по цеп+и круг+ом.")


def test_ruaccent_fallback_merges_without_overriding_manual_dict_or_protected_terms(monkeypatch):
    class FakeRUAccent:
        def process_all(self, text: str) -> str:
            # Simulates RUAccent suggesting stresses (including bad ones that must be blocked)
            return "молод+ец АВВАК+УМ API тв+оем хрупк+ая кт+о м+ёд кабин+ет"
    monkeypatch.setattr(russian_stress, "_get_ruaccent", lambda: FakeRUAccent())
    out = apply_stress(
        "молодец АВВАКУМ API твоем хрупкая кто мёд кабинет",
        style="silero",
    )
    # _PROTECTED_TERMS ('api', 'твоем') & dict words keep manual/project behavior;
    # monosyllabic 'кто' & 'ё' word 'мёд' never keep '+' marks; unknown words use RUAccent.
    assert "Аввак+ум" in out
    assert "хрупк+ая" in out and "кабин+ет" in out
    assert "кт+о" not in out and "кто" in out
    assert "м+ёд" not in out and "мёд" in out
    assert "тв+оем" not in out


def test_prepare_provider_tts_text_preserves_route_formatting():
    from app.foundation.s2s import prepare_provider_tts_text
    raw = "В парке бегают белки."
    shtorm = prepare_provider_tts_text("shtorm_ru", raw)
    vox = prepare_provider_tts_text("vox555", raw)
    assert "б+елки" in shtorm and "\u0301" not in shtorm
    assert "бе\u0301лки" in vox and "+" not in vox

    addr = prepare_provider_tts_text("shtorm_ru", "Приём 1 дек. на ул. Парковая, д. 5, корп. 2, эт. 3, пр-т Мира.")
    addr_plain = addr.replace("+", "")
    assert "первого декабря" in addr_plain
    assert "на улице Парковая" in addr_plain
    assert "дом пять" in addr_plain
    assert "корпус два" in addr_plain
    assert "этаж три" in addr_plain
    assert "проспект Мира" in addr_plain and "проспект ект" not in addr_plain
    for route in ("shtorm_ru", "vox555"):
        full = prepare_provider_tts_text(route, "Приём первого декабря на улице Парковая, проспект Мира.")
        full_plain = full.replace("+", "").replace("\u0301", "")
        assert "проспект Мира" in full_plain and "проспект ект" not in full_plain
    assert "бе\u0301лки" in vox and "+" not in vox
    assert raw == "В парке бегают белки."
