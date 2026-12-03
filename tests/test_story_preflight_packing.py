"""Reduce excess preflight speech without relaxing the two-block/quarter gate."""
import re

import pytest

from app.foundation import personal_story
from test_personal_story_service import PLOT_SENTENCES, engine


def volume(text):
    return len(' '.join(re.findall(r'[а-яё]+', text, re.I)))


def sentences(text):
    return [part.strip() for part in re.findall(r'[^.!?]+[.!?]+|[^.!?]+$', text)]


def greedy(parts):
    blocks = []
    for part in parts:
        if blocks and len(blocks[-1]) + len(part) + 1 <= 180:
            blocks[-1] += ' ' + part
        else:
            blocks.append(part)
    return blocks


TEXT = ' '.join(sentence for part in PLOT_SENTENCES for sentence in part[:5])


@pytest.mark.asyncio
async def test_actual_stream_publishes_shortest_quarter_after_two_complete_blocks():
    e = engine(text=TEXT)
    first_calls, published, spoken = [], [], []

    def publish(audio):
        if not published:
            first_calls.extend(e.tts.calls)
        published.append(audio)

    result = await personal_story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=publish, on_text=spoken.append)
    parts = sentences(TEXT)
    prefix_size = next(i for i in range(2, len(parts) + 1)
                       if volume(' '.join(parts[:i])) >= volume(TEXT) / 4)
    assert result and result.duration_ms == 60000
    assert len(first_calls) == 2
    assert ' '.join(first_calls) == ' '.join(parts[:prefix_size])
    assert volume(' '.join(first_calls)) == 256 < volume(' '.join(greedy(parts)[:2])) == 307
    assert ' '.join(spoken) == ' '.join(e.tts.calls) == TEXT
    assert sum(len(part.samples) for part in published) == len(result.samples)
    assert all(len(block) <= 180 and block[-1] in '.!?' for block in e.tts.calls)


@pytest.mark.parametrize('text', [
    '', 'Сова спит.', 'Сова спит. Луна светит.',
    'Сова спит! Луна светит? Лес тихий. Снег белый.',
    TEXT, ' '.join(sentence for part in PLOT_SENTENCES for sentence in part),
    'Сова ' + 'о' * 190 + '. ' + TEXT,
    ' '.join(['Сова ' + 'о' * 190 + '.'] * 4),
    'Сова спит. 42! Луна светит? Последний фрагмент',
])
def test_packing_preserves_every_sentence_order_and_existing_block_bound(text):
    parts = sentences(text)
    blocks = personal_story._story_tts_blocks(parts, streaming=True)
    assert ' '.join(blocks) == ' '.join(parts)
    assert all(block and (len(block) <= 180 or block in parts) for block in blocks)
    assert personal_story._story_tts_blocks(parts) == greedy(parts)
    if blocks != greedy(parts):
        assert len(blocks) >= 2
        assert volume(' '.join(blocks[:2])) >= volume(text) / 4
        assert len(sentences(' '.join(blocks[:2]))) >= 2


def test_prefix_too_large_for_two_bounded_blocks_retains_existing_packing():
    parts = [' '.join(['сова'] * 35) + '.'] * 16
    assert personal_story._story_tts_blocks(parts, streaming=True) == greedy(parts)


def test_tiny_story_does_not_add_two_tail_requests():
    parts = [' '.join(['сова'] * count) + '.' for count in (7, 9, 3, 33)]
    assert len(greedy(parts)) == 2
    assert personal_story._story_tts_blocks(parts, streaming=True) == greedy(parts)


def test_varied_sentence_lengths_keep_russian_volume_gate_and_do_not_inflate_prefix():
    import random
    randomizer = random.Random(14)
    for _ in range(60):
        parts = [' '.join(['сова'] * randomizer.randrange(1, 30))
                 + randomizer.choice(('.', '?!', '...')) for _ in range(randomizer.randrange(4, 40))]
        old, new = greedy(parts), personal_story._story_tts_blocks(parts, streaming=True)
        assert ' '.join(old) == ' '.join(new) == ' '.join(parts)
        assert all(block and (len(block) <= 180 or block in parts) for block in new)
        if old != new:
            threshold = volume(' '.join(parts)) / 4
            old_end = next(i for i in range(2, len(old) + 1)
                           if volume(' '.join(old[:i])) >= threshold)
            assert threshold <= volume(' '.join(new[:2])) < volume(' '.join(old[:old_end]))
            assert len(new) <= len(old) + 1


@pytest.mark.asyncio
async def test_owner_revoked_in_second_preflight_block_publishes_nothing():
    e = engine(text=TEXT)
    synthesize, live, published = e.tts.synthesize, True, []
    async def revoked(*args):
        nonlocal live
        audio = await synthesize(*args)
        if len(e.tts.calls) == 2:
            live = False
        return audio
    e.tts.synthesize = revoked
    result = await personal_story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: live, on_chunk=published.append)
    assert result is None and len(e.tts.calls) == 2 and not published


@pytest.mark.asyncio
async def test_whole_text_rejection_still_precedes_all_preflight_synthesis():
    e = engine(text=TEXT)
    from app.foundation.validation import ValidationDecision
    async def blocked(text):
        return ValidationDecision('block', False, 'test', .99, 'test')
    e.response_validator.validate_story = blocked
    published = []
    result = await personal_story.PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=published.append)
    assert result is None and not e.tts.calls and not published
