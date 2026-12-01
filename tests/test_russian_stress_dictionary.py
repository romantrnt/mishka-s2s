"""Point 5 tests: Roman replace-rus.txt merge, conflict preservation, contextual homographs, SSML & speed."""
import time
import xml.etree.ElementTree as ET

import pytest

from app.foundation.russian_stress import apply_stress, load_stress_tables
from app.foundation.voice_pipeline import normalize_text, plan_prosody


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
])
def test_contextual_homograph_disambiguation(animal_sentence, protein_sentence, a_expected, b_expected):
    a_out = apply_stress(animal_sentence)
    b_out = apply_stress(protein_sentence)
    assert a_expected in a_out
    assert b_expected in b_out
    assert a_out != b_out


def test_ambiguous_neutral_homograph_not_pinned():
    assert apply_stress("Слово белки.") == "Слово белки."
    assert apply_stress("Вот замок.") == "Вот замок."


def test_roman_dictionary_words_and_ssml_safety():
    out = normalize_text("Аввакум и Батильды встретились у Atari.")
    assert "+" in out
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
