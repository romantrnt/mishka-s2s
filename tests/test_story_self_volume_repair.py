"""Compact self-story retries retain an actionable measured expansion plan."""
import json
import math
import re

import pytest

from app.foundation.personal_story import DURATION_BOUNDS, PersonalStoryService
from app.foundation.s2s import OllamaLLMProvider
from app.foundation.validation import ValidationDecision
from test_contextual_story_generation import _verified_contract
from test_personal_story_service import PLOT_SENTENCES, engine
from test_personal_story_volume import wire


MAX_CONTEXT_TOPIC = 'меня и дружелюбных динозавров и инопланетян и динозавра'
MAX_CONTEXT_NOTES = [
    'дружелюбный серебристый любопытный волшебный медвежонок',
    'дружелюбный серебристый любопытный маленький медвежонок',
    'дружелюбный серебристый любопытный сказочный медвежонок',
    'дружелюбный серебристый волшебный любопытный медвежонок',
    'дружелюбный серебристый космический пушистый медвежонок',
    'дружелюбный серебристый маленький любопытный медвежонок',
]


@pytest.mark.asyncio
@pytest.mark.parametrize('band', list(DURATION_BOUNDS))
@pytest.mark.parametrize('name_overuse', [False, True])
@pytest.mark.parametrize('theme', ['dinosaurs', 'дружелюбные машины'])
async def test_self_volume_retry_fits_maximum_permitted_context(band, name_overuse, theme):
    e = engine(band)
    parts = [' '.join(part[:2]) for part in PLOT_SENTENCES]
    if name_overuse:
        parts[0] = 'Рома Роме Рому. ' + parts[0]
    calls = []

    async def generate(messages, *args):
        calls.append(messages)
        yield wire(parts, band)

    e.llm.stream_story = generate
    assert await PersonalStoryService(e).render(theme, band,
        ('avoid_parent_assumptions', 'avoid_body_assumptions'), 1, lambda: True,
        custom_topic=MAX_CONTEXT_TOPIC, session_context=MAX_CONTEXT_NOTES,
        profile_hints={'display_name': 'Рома', 'age_years': 7,
            'grammatical_gender': 'masculine'}) is None
    assert len(calls) == 2 and not e.tts.calls
    contract = await _verified_contract('http://127.0.0.1:11434', 'qwen3:14b')
    for messages in calls:
        wire_messages = OllamaLLMProvider._story_wire_messages(messages)
        assert contract.budget(wire_messages, 6000, 8192) <= 16384
        assert sum(len(message['content'].encode('utf-8')) for message in wire_messages) <= 8336 - 64
        brief = json.loads(messages[0]['content'].split('Brief: ', 1)[1])
        assert brief['theme'] == theme
        assert brief['topic_request'] == MAX_CONTEXT_TOPIC
        assert brief['session_context'] == MAX_CONTEXT_NOTES
        assert len(brief['required_subjects']) == 3
        assert 'Рома' not in str(messages) and 'Роме' not in str(messages)
    feedback = json.loads(calls[1][-1]['content'])
    assert min(feedback['minimum_sentences_per_part'].values()) > 2
    assert feedback['required_minimum'] == 14 * DURATION_BOUNDS[band][0]
    assert 'overrides initial counts' in feedback['revision_request']


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
async def test_compact_self_retry_keeps_observed_volume_and_fresh_sentence_plan(band):
    e = engine(band)
    parts = [' '.join(part[:2]) for part in PLOT_SENTENCES]
    counts = [len(re.findall(r'[.!?]+', part)) for part in parts]
    volumes = [len(' '.join(re.findall(r'[а-яё]+', part, re.I))) for part in parts]
    volume = sum(volumes) + 3
    keys = ('setting', 'problem', 'attempt', 'resolution')
    calls = []

    async def generate(messages, *args):
        calls.append(messages)
        yield wire(parts, band)

    e.llm.stream_story = generate
    assert await PersonalStoryService(e).render('dinosaurs', band, (), 1, lambda: True,
        custom_topic='меня и динозавров и инопланетян',
        profile_hints={'display_name': 'Рома', 'age_years': 6}) is None
    assert len(calls) == 2 and not e.tts.calls
    feedback = json.loads(calls[1][-1]['content'])
    assert 'draft' not in feedback and 'sentence_splits' not in feedback
    assert feedback['measured_russian_characters'] == volume
    target = 7 * sum(DURATION_BOUNDS[band])
    additional = min(32, max(4, math.ceil((target - volume) / (volume / sum(counts)))))
    additions = {key: additional // 4 + (i < additional % 4) for i, key in enumerate(keys)}
    assert feedback['minimum_sentences_per_part'] == {
        key: count + additions[key] for key, count in zip(keys, counts)}
    assert 'minimum_sentences_per_part' in feedback['revision_request']


@pytest.mark.asyncio
async def test_compact_near_minimum_self_retry_keeps_room_for_full_bounded_context():
    e = engine('6-7')
    parts = [' '.join(part[:count]) for part, count in zip(PLOT_SENTENCES, (5, 5, 5, 6))]
    calls = []

    async def generate(messages, *args):
        calls.append(messages)
        yield wire(parts, '6-7')

    e.llm.stream_story = generate
    notes = [f'{descriptor} добрый волшебный лесной медвежонок'
             for descriptor in ('маленький', 'большой', 'белый', 'рыжий', 'зелёный', 'храбрый')]
    assert await PersonalStoryService(e).render('dinosaurs', '6-7',
        ('avoid_parent_assumptions', 'avoid_body_assumptions'), 1, lambda: True,
        custom_topic='меня и волшебных динозавров и дружелюбных инопланетян',
        session_context=notes, profile_hints={'display_name': 'Рома', 'age_years': 6,
            'grammatical_gender': 'masculine'}) is None
    feedback = json.loads(calls[1][-1]['content'])
    assert 900 < feedback['measured_russian_characters'] < feedback['required_minimum'] == 1260
    assert all(value > 6 for value in feedback['minimum_sentences_per_part'].values())
    contract = await _verified_contract('http://127.0.0.1:11434', 'qwen3:14b')
    for messages in calls:
        assert contract.budget(OllamaLLMProvider._story_wire_messages(messages), 6000, 8192) <= 16384
        assert 'Рома' not in str(messages)


@pytest.mark.asyncio
@pytest.mark.parametrize('stop', ['semantic', 'cancel'])
async def test_expanded_self_retry_cannot_skip_safety_or_stale_owner(stop):
    e = engine('6-7')
    original = e.llm.stream_story
    calls, validations = [], []
    current = True

    async def generate(messages, *args):
        nonlocal current
        calls.append(messages)
        if len(calls) == 1:
            yield wire([' '.join(part[:2]) for part in PLOT_SENTENCES], '6-7')
        else:
            assert 'minimum_sentences_per_part' in json.loads(messages[-1]['content'])
            if stop == 'cancel':
                current = False
            async for value in original(messages, *args):
                yield value

    async def blocked(text):
        validations.append(True)
        return ValidationDecision('block', False, 'synthetic_block', .99, 'test')

    e.llm.stream_story = generate
    e.response_validator.validate_story = blocked
    assert await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: current,
        custom_topic='меня и динозавров и инопланетян',
        profile_hints={'display_name': 'Рома', 'age_years': 6}) is None
    assert len(calls) == 2 and not e.tts.calls
    assert len(validations) == (1 if stop == 'semantic' else 0)
