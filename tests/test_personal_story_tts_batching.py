"""Full validated stories use fewer TTS requests without early or stale playback."""
import asyncio
import json

import pytest

from app.foundation.personal_story import PersonalStoryService, STORY_ID
from test_contextual_story_generation import _make_verified_app
from test_personal_story_service import PLOT_SENTENCES, engine


@pytest.mark.asyncio
async def test_complete_sentences_share_bounded_requests_without_changing_story_or_pcm(caplog):
    text = ' '.join(sentence for part in PLOT_SENTENCES for sentence in part[:5])
    e = engine(text=text)
    validated, converted = [], []
    validate, convert = e.response_validator.validate_story, e.voice.convert_private

    async def observe_validation(value):
        assert not e.tts.calls
        validated.append(value)
        return await validate(value)

    async def observe_voice(audio, cancelled):
        converted.append(audio)
        return await convert(audio, cancelled)

    e.response_validator.validate_story = observe_validation
    e.voice.convert_private = observe_voice
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert audio and audio.duration_ms == 60000
    assert validated == ['Цветок. ' + text]
    assert ' '.join(e.tts.calls) == text
    assert len(e.tts.calls) == len(converted) == 7
    assert all(len(block) <= 180 and block[-1] in '.!?' for block in e.tts.calls)
    assert sum(len(part.samples) for part in converted) == len(audio.samples)
    records = [json.loads(row.getMessage().removeprefix('personal_story '))
               for row in caplog.records if row.name == 'mishka.personal_story']
    tts = next(row for row in records if row['stage'] == 'tts')
    assert tts['sentences'] == 20 and tts['chunks'] == 7
    assert records[-1]['stage'] == 'pcm' and records[-1]['chunks'] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_later_tts_block_cannot_publish_partial_or_cancelled_story(cancel):
    app, send, _, _, _ = await _make_verified_app()
    entered, release = asyncio.Event(), asyncio.Event()
    synthesize, calls, pending = app.bounded_s2s.tts.synthesize, 0, None

    async def delayed(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await synthesize(*args)

    app.bounded_s2s.tts.synthesize = delayed
    try:
        await send('HandsetLifted')
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        pending = asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        # Admission checks all supported briefs before reaching this TTS barrier.
        await asyncio.wait_for(entered.wait(), 10)
        owner = app._personal_stories['story-ctx']
        assert owner.audio is None
        assert app.canonical_runtime.sessions['story-ctx'].mode == 'personal_story_generating'
        assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
        if cancel:
            await send('HandsetPlaced')
        release.set()
        result = await asyncio.wait_for(pending, 2)
        if cancel:
            assert result['reason'] == 'stale_session_generation'
            assert owner.closed and owner.audio is None and not app._personal_stories
            assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
        else:
            assert result['reason'] == 'personal_story_ready'
            assert owner.audio.duration_ms == 84000
            assert sum(c.get('response_id') == STORY_ID for c in app.audio.commands) == 1
    finally:
        release.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await app.shutdown_identity()
