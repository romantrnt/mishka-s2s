"""Sky е and palate ё stay distinct through the actual C21 text boundary."""
import re

import pytest

from app.foundation import russian_stress
from app.foundation.experimental_voice import ExperimentalTTSProvider
from app.foundation.s2s import prepare_provider_tts_text
from app.foundation.voice_pipeline import _prepare_clean_text, normalize_text, prepare_shtorm_text


@pytest.fixture(params=['unavailable', 'wrong_yo'])
def accentor(request, monkeypatch):
    class WrongYo:
        def process_all(self, text):
            return re.sub(r'\b([нН])еб(ом|[оауе])\b', r'\1ёб\2', text)

    model = None if request.param == 'unavailable' else WrongYo()
    monkeypatch.setattr(russian_stress, '_get_ruaccent', lambda: model)


def test_public_story_fragment_has_explicit_sky_stress_before_optional_accentor(accentor):
    text = 'Небо очистилось.'
    assert _prepare_clean_text(text) == text
    assert normalize_text(text) == 'Не\u0301бо очистилось.'
    assert prepare_shtorm_text(text) == 'Н+ебо очистилось.'


def test_same_sky_lemma_inflections_are_stressed_without_changing_e_to_yo(accentor):
    for form in ('небо', 'неба', 'небу', 'небом', 'небе'):
        text = f'«{form}», облака.'
        expected = f'«н+{form[1:]}», облака.'
        assert prepare_shtorm_text(text) == expected
        assert prepare_shtorm_text(expected) == expected


def test_explicit_palate_and_curated_anatomical_phrase_keep_yo(accentor):
    for form in ('нёбо', 'нёба', 'нёбу', 'нёбом', 'нёбе'):
        text = f'«{form}», облака.'
        assert prepare_shtorm_text(text) == text
    assert prepare_shtorm_text('Мягкого неба.') == 'Мягкого нёба.'


def test_curated_multiword_sky_phrases_do_not_bypass_the_same_word_stress(accentor):
    for text, expected in (
        ('Птица парила в небе.', 'в н+ебе'),
        ('Воды с неба.', 'с н+еба'),
        ('Моля небо.', 'н+ебо'),
    ):
        prepared = prepare_shtorm_text(text)
        assert expected in prepared
        assert prepare_shtorm_text(prepared) == prepared


def test_manual_stress_remains_authoritative_and_other_yo_words_are_unchanged(accentor):
    assert prepare_shtorm_text('н+ебо, неб+о, не\u0301бо, нёбо.') == 'н+ебо, неб+о, н+ебо, нёбо.'
    assert prepare_shtorm_text('Ёжик, мёд, тёплый.') == 'Ёжик, мёд, тёплый.'
    assert prepare_shtorm_text('поднебесный, небосклон.') == 'поднебесный, небосклон.'


def test_actual_provider_request_and_shared_route_keep_prepared_sky_and_palate(accentor):
    provider = object.__new__(ExperimentalTTSProvider)
    provider.provider_name = 'shtorm_ru'
    provider._config = {'limits': {'max_text_chars': 1000}}
    for text, expected in (
        ('Небо очистилось.', 'Н+ебо очистилось.'),
        ('Мягкое нёбо.', 'Мягкое нёбо.'),
    ):
        prepared = prepare_provider_tts_text('shtorm_ru', text)
        assert prepared == expected
        assert provider._spoken_request_text(text) == expected
        assert provider._spoken_request_text(prepared) == expected
