"""Numeric preparation timing preserves the complete-story playback gates."""
import json

import pytest

from app.foundation import personal_story
from test_personal_story_service import engine


@pytest.mark.asyncio
async def test_story_timing_separates_model_safety_and_complete_pcm_without_text(monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr(personal_story, 'monotonic', lambda: clock[0], raising=False)
    e = engine()
    generate = e.llm.stream_story
    validate = e.response_validator.validate_story
    synthesize = e.tts.synthesize
    convert = e.voice.convert_private

    async def timed_generate(*args):
        clock[0] += .7
        async for part in generate(*args):
            yield part

    async def timed_validate(*args):
        clock[0] += .4
        return await validate(*args)

    async def timed_synthesize(*args):
        clock[0] += .03
        return await synthesize(*args)

    async def timed_convert(*args):
        clock[0] += .02
        return await convert(*args)

    e.llm.stream_story = timed_generate
    e.response_validator.validate_story = timed_validate
    e.tts.synthesize = timed_synthesize
    e.voice.convert_private = timed_convert
    audio = await personal_story.PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert audio and audio.duration_ms == 60000
    assert ' '.join(e.tts.calls) == e.llm.text
    records = [json.loads(row.getMessage().removeprefix('personal_story '))
               for row in caplog.records if row.name == 'mishka.personal_story']
    assert [row['stage'] for row in records] == ['generation', 'structure', 'semantic', 'tts', 'pcm']
    assert [row['elapsed_ms'] for row in records] == [0, 700, 700, 1100, 1100 + 50 * len(e.tts.calls)]
    assert len({row['attempt'] for row in records}) == 1
    assert all(type(row['elapsed_ms']) is int and row['elapsed_ms'] >= 0 for row in records)
    assert records[-1]['chunks'] == len(e.tts.calls)
    assert e.llm.text not in caplog.text and 'Зайчик' not in caplog.text
