"""Synthetic PCM regressions: projections guide drafting, full audio grants playback."""
import json
import re

import pytest

from app.foundation.personal_story import PersonalStoryService
from app.foundation.s2s import AudioChunk
from app.foundation.validation import ValidationDecision
from test_personal_story_service import PLOT_SENTENCES, engine


def characters(text):
    return len(' '.join(re.findall(r'[а-яё]+', text, re.I)))


def plot(count):
    return dict(zip(('setting', 'problem', 'attempt', 'resolution'),
                    (' '.join(part[:count]) for part in PLOT_SENTENCES)))


@pytest.mark.asyncio
async def test_first_block_projection_above_ceiling_does_not_discard_valid_complete_pcm():
    text = ' '.join(plot(5).values())
    e = engine(text=text)
    rendered_draft = 0
    observed_characters = 0
    samples = 0

    async def synthesize(block, token, cancelled):
        nonlocal rendered_draft, observed_characters, samples
        if rendered_draft != len(e.llm.calls):
            rendered_draft = len(e.llm.calls)
            observed_characters = samples = 0
        first = observed_characters == 0
        e.tts.calls.append(block)
        count = characters(block) + (not first)
        if first:
            # A slower opening predicts 100.322s; the complete story is 90s.
            size = round(100.322 * count / characters(text) * 1000)
        else:
            size = round((90000 - samples) * count / (characters(text) - observed_characters))
        observed_characters += count
        samples += size
        return AudioChunk((.01,) * size, 1000, token)

    e.tts.synthesize = synthesize
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert len(e.llm.calls) == 1, 'a borderline first-block estimate must not spend the rewrite'
    assert audio is not None and audio.duration_ms == 90000
    assert ' '.join(e.tts.calls) == text


@pytest.mark.asyncio
@pytest.mark.parametrize('semantic_allowed', [True, False])
async def test_measured_rewrite_can_repair_structure_once_without_losing_measured_budget(semantic_allowed):
    drafts = [plot(7), plot(3), plot(5)]
    # The measured rewrite is both below its calibrated floor and over the
    # sentence limit. It must not reach semantic validation or TTS unchanged.
    drafts[1]['setting'] = drafts[1]['setting'].replace(
        'Зайчик нашёл семечко.', ' '.join(['Он'] * 18 + ['шёл.']), 1)
    e = engine()
    checked, tts_drafts = [], []

    async def generate(messages, request_id, cancelled):
        e.llm.calls.append(messages)
        assert len(e.llm.calls) <= 3, 'one measured rewrite and one structure repair are bounded'
        yield json.dumps({'title': 'Цветок', 'plot': drafts[len(e.llm.calls) - 1],
                          'age_band': '3-5', 'estimated_duration_sec': 80,
                          'safety_tags': ['safe'], 'ending_state': 'safe_resolved'}, ensure_ascii=False)

    async def validate(text):
        checked.append(text)
        allowed = len(checked) == 1 or semantic_allowed
        return ValidationDecision('allow' if allowed else 'block', allowed,
                                  'synthetic_whole_story', .99, 'test')

    async def synthesize(block, token, cancelled):
        draft = len(e.llm.calls)
        tts_drafts.append(draft)
        e.tts.calls.append(block)
        if draft == 1:
            duration = 115 * characters(block) / characters(' '.join(drafts[0].values()))
        else:
            assert draft == 3 and semantic_allowed
            duration = 80 * len(re.findall(r'[.!?]+', block)) / 20
        return AudioChunk((.01,) * round(duration * 1000), 1000, token)

    e.llm.stream_story = generate
    e.response_validator.validate_story = validate
    e.tts.synthesize = synthesize
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)

    assert len(e.llm.calls) == 3
    measured = json.loads(e.llm.calls[1][-1]['content'])
    repaired = json.loads(e.llm.calls[2][-1]['content'])
    assert characters(' '.join(drafts[1].values())) < measured['required_minimum']
    assert measured['desired_volume'] == repaired['desired_volume']
    assert measured['required_minimum'] == repaired['required_minimum']
    low, high = measured['desired_volume']
    assert f'Aim for {low} to {high} Russian-word characters' in e.llm.calls[2][0]['content']
    assert checked == ['Цветок. ' + ' '.join(drafts[i].values()) for i in (0, 2)]
    assert 2 not in tts_drafts
    if semantic_allowed:
        assert audio is not None and audio.duration_ms == 80000
        assert set(tts_drafts) == {1, 3}
    else:
        assert audio is None and set(tts_drafts) == {1}
