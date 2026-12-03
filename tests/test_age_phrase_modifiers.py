"""An age answer may contain bounded first-person modifiers, not other facts."""
import pytest

from app.foundation.canonical_contract import normalize_exhibition_age


@pytest.mark.parametrize('text', [
    'Мне всего шесть годиков', 'Мне сейчас уже шесть лет',
    'Мне только шесть', 'Мне уже исполнилось шесть лет',
    'Привет, Мишка, мне сейчас всего шесть годиков!',
])
def test_complete_first_person_age_with_natural_modifiers(text):
    assert normalize_exhibition_age(text) == 6


@pytest.mark.parametrize('text', [
    'Мне не шесть лет', 'Маме сейчас шесть лет', 'Мне шесть или семь лет',
    'Мама сказала мне сейчас шесть лет', 'Мне сейчас уже восемь лет',
    'Мне сейчас уже шесть машинок', 'Я выбираю шестой вариант',
])
def test_extra_facts_negation_and_other_numbers_do_not_supply_age(text):
    assert normalize_exhibition_age(text) is None
