"""Synthetic guest slot: own details are not always the caller's name.

Never use an excluded number to silently set the age. Preserve a later, real
answer and let the independently classified help route retain priority.
"""
import json
from pathlib import Path

import pytest

from app.foundation import word_game
from app.foundation.canonical_contract import (
    _expo_age_cardinal, normalize_exhibition_age, normalize_exhibition_name,
)
from test_guest_self_introduction import check_state, name_capture, submit, utter


DETAILS = (
    'Семь лет', 'Пять лет', 'Девять лет', 'Я три года', 'Я семь',
    'Пять', 'Пять?', 'Семь с половиной', 'Три годика', 'Тридцать два года',
    'Я очень люблю кошек', 'Я здесь первый раз', 'Я сам', 'Я старший брат',
    'Я художник', 'Я маленькая', 'Я просто слушаю', 'Я обычный ребёнок',
    'Я приехал с мамой', 'Я собираю марки, а сестру зовут Арина',
    'Я рисую дом', 'Я люблю маму', 'Это я рисовал дом',
    'Мишка, я учусь в школе', 'Я младшая сестра', 'Я в первый раз',
    'Я вообще на тренировке', 'Я тут с мамой', 'Мне пять', 'Я с папой',
)
NAMES = (
    ('Ира', 'Ира'), ('Я Вера', 'Вера'), ('Мир', 'Мир'), ('Я Лев', 'Лев'),
    ('Я Сами', 'Сами'), ('Я Али-Муса', 'Али-Муса'), ('Я МухӀаммад', 'МухӀаммад'),
    ('Андрюша, мне пять', 'Андрюша'), ('Я Лейла, мне семь', 'Лейла'),
    ('Меня зовут Раз', 'Раз'), ('Зови меня Тут', 'Тут'),
    ('Меня зовут Ли', 'Ли'), ('Меня зовут На', 'На'), ('Я Рома, я люблю играть', 'Рома'),
    ('Мишка, мне семь, меня зовут Лейла', 'Лейла'),
    ('Саша Синтетический', 'Саша'), ('Меня зовут Света, а брата зовут Андрей', 'Света'),
)
STOPS = (
    ('Мне нужна помощь', '!help'), ('Меня зовут Элла, мне нужна помощь', '!help'),
    ('Мне трудно дышать', '!urgent'),
)


def configure(monkeypatch, morph):
    if morph:
        assert word_game._morphology() is not None
    else:
        monkeypatch.setattr(word_game, '_morphology', lambda: None)


@pytest.mark.parametrize('morph', [True, False])
def test_age_only_cannot_identify_guest(monkeypatch, morph):
    configure(monkeypatch, morph)
    units = ('', 'один', 'два', 'три', 'четыре', 'пять', 'шесть', 'семь')
    for i in range(1, 121):
        word = units[i] if i < 8 else _expo_age_cardinal(i)
        years = ('лет' if 11 <= i % 100 <= 14 else
                 'год' if i % 10 == 1 else 'года' if i % 10 in {2, 3, 4} else 'лет')
        phrase = f'{word} {years}'
        assert normalize_exhibition_age(phrase, allow_extended=True) == i
        for pattern in (word, phrase, phrase + '?', 'Я ' + word, 'Мне ' + phrase):
            assert normalize_exhibition_name(pattern) is None, pattern


@pytest.mark.parametrize('morph', [True, False])
def test_weak_name_policy_keeps_recorded_and_unknown_names(monkeypatch, morph):
    configure(monkeypatch, morph)
    entries = json.loads(Path('assets/names/manifest.json').read_text(encoding='utf-8'))['entries']
    names = {r['key'] for r in entries}
    assert len(names) >= 239
    for template in ('{}', 'Я {}', 'Меня зовут {}', 'Мне пять, а меня зовут {}',
                     '{} меня зовут', 'Меня зовут {}, а брата зовут Андрей'):
        failures = [s for s in names if (normalize_exhibition_name(template.format(s)) or '').casefold() != s.casefold()]
        assert not failures, (template, failures)
    for text, expected in NAMES:
        assert normalize_exhibition_name(text) == expected, text


SAMPLES = tuple((s, None) for s in DETAILS) + NAMES + STOPS


@pytest.mark.asyncio
@pytest.mark.parametrize('morph', [True, False])
@pytest.mark.parametrize('phase', ['question', 'hint', 'idle'])
@pytest.mark.parametrize('index', range(len(SAMPLES)))
async def test_guest_details_pcm(monkeypatch, morph, phase, index):
    configure(monkeypatch, morph)
    text, expected = SAMPLES[index]
    async with name_capture(hint=phase == 'hint') as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, .94)
        check_state(h, expected)
        if expected is None:
            assert not h.state.support_alert_kind
            assert h.state.active_audio_id not in {'NAME_CONFIRMATION', 'PHRASE_108'}


@pytest.mark.asyncio
@pytest.mark.parametrize('morph', [True, False])
@pytest.mark.parametrize('phase', ['question', 'hint', 'idle'])
@pytest.mark.parametrize('detail', ['Пять лет', 'Я очень люблю кошек', 'Я приехал с мамой'])
async def test_fresh_reply_after_detail(monkeypatch, morph, phase, detail):
    configure(monkeypatch, morph)
    async with name_capture(hint=phase == 'hint') as (h, stand, decoded):
        await submit(h, stand, decoded, phase, detail, .94)
        check_state(h, None)
        if h.state.active_audio_id:
            await h.complete()
        await utter(h, stand, decoded, 'Меня зовут Полина')
        check_state(h, 'Полина')
