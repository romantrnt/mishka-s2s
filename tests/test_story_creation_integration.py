"""Current admitted context and full-story creation boundaries, without providers."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.foundation.personal_story import PersonalStoryService
from app.foundation.validation import ValidationDecision
from test_contextual_story_generation import _make_verified_app
from test_generated_story_stream import TEXT
from test_personal_story_service import engine


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['success', 'stale', 'short', 'failure'])
async def test_created_callback_waits_for_exact_full_pcm_success(ending):
    e = engine(text=TEXT, duration=61 if ending == 'short' else 80)
    service = PersonalStoryService(e)
    published, created = [], []
    entered, release = asyncio.Event(), asyncio.Event()
    live = True
    original = e.tts.synthesize
    async def held(*args):
        if len(e.tts.calls) == 6:
            entered.set()
            await release.wait()
            if ending == 'failure':
                raise OSError('synthetic tail unavailable')
        audio = await original(*args)
        return replace(audio, samples=(.1,) * 100) if ending == 'short' and len(e.tts.calls) == 7 else audio
    e.tts.synthesize = held
    service.created_story_observer = lambda title, text: created.append((title, text))
    task = asyncio.create_task(service.render('лес', '3-5', (), 1, lambda: live,
        on_chunk=published.append, custom_topic='белую сову'))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert published and not created and not task.done()
        if ending == 'stale': live = False
        release.set()
        if ending == 'failure':
            with pytest.raises(OSError): await task
        else:
            audio = await task
            assert bool(audio) == (ending == 'success')
        assert created == ([('Цветок', TEXT)] if ending == 'success' else [])
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_blocked_whole_story_never_calls_created_observer():
    e = engine(text=TEXT)
    async def blocked(text): return ValidationDecision('block', False, 'synthetic', .99, 'test')
    e.response_validator.validate_story = blocked
    service, created = PersonalStoryService(e), []
    service.created_story_observer = lambda *args: created.append(args)
    assert await service.render('лес', '3-5', (), 1, lambda: True) is None
    assert not created and not e.tts.calls


@pytest.mark.asyncio
async def test_real_request_uses_admitted_whole_visit_context_and_archives_actual_prompt_once(tmp_path):
    app, send, captured, _, _ = await _make_verified_app()
    app.settings = replace(app.settings, story_archive_mode='file', story_archive_dir=str(tmp_path / 'created'))
    try:
        await send('HandsetLifted')
        state = app.canonical_runtime.sessions['story-ctx']
        state.display_name, state.profile_status, state.interests = 'Саша', 'identified', ['dinosaurs']
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        await send('ButtonPressed', {'button_id': 7})
        await send('ButtonReleased', {'button_id': 7})
        await send('SpeechReceived', {}, 'Я люблю рыжих котов')
        assert state.mode == 'bear_dialogue'
        await send('ButtonPressed', {'button_id': 7})
        await send('ButtonReleased', {'button_id': 7})
        assert state.mode == 'root_menu'
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        assert state.mode == 'personal_story_theme'
        await send('SpeechReceived', {}, 'У меня дома живёт белый кролик')
        assert state.dialogue_memory.story_context_notes == ['рыжих котов', 'белый кролик']
        await send('SpeechReceived', {'_stt_untrusted': True}, 'Я люблю поезда')
        assert 'поезда' not in state.dialogue_memory.story_context_notes
        assert (await send('ButtonPressed', {'button_id': 6}))['reason'] == 'personal_story_topic_requested'
        await send('ButtonReleased', {'button_id': 6})
        question = dict(app._active_audio['story-ctx'])
        await send('AudioCompleted', {**question, 'response_id': question['content_id']})
        result = await send('SpeechReceived', {}, 'Белую сову')
        assert result['reason'] == 'personal_story_ready' and len(captured) == 1
        brief = json.loads(captured[0][0]['content'].split('Brief: ', 1)[1])
        assert brief['topic_request'] == 'Белую сову'
        assert brief['session_context'] == ['рыжих котов', 'белый кролик']
        assert brief['profile_hints'] == {'listener_name': 'Саша', 'interests': ['dinosaurs']}
        lease = dict(app._active_audio['story-ctx'])
        await send('AudioCompleted', {**lease, 'response_id': lease['content_id']})
        await send('AudioCompleted', {**lease, 'response_id': lease['content_id']})
    finally:
        await app.shutdown_identity()
    records = [json.loads(line) for line in (tmp_path / 'created' / 'stories.jsonl').read_text().splitlines()]
    assert len(records) == 1 and records[0]['source'] == 'individual'
    assert records[0]['creative_inputs'] == {
        'theme': {'bucket': 'forest', 'motifs': ['Белую сову']},
        'profile': {'age_band': '3-5', 'interests': ['dinosaurs']},
        'session': {'motifs': brief['session_context']},
    }
    assert 'Саша' not in json.dumps(records, ensure_ascii=False)


@pytest.mark.asyncio
async def test_unverified_or_onboarding_input_does_not_enter_creative_memory():
    from app.foundation.input_safety import InputSafetyDecision
    app, send, _, _, _ = await _make_verified_app()
    try:
        await send('HandsetLifted')
        state = app.canonical_runtime.sessions['story-ctx']
        async def unverified(*args, **kwargs): return InputSafetyDecision('none', 'synthetic_unverified', False)
        app.safety_classifier.classify = unverified
        await send('SpeechReceived', {}, 'Я люблю поезда')
        assert not state.dialogue_memory.story_context_notes
        async def verified(*args, **kwargs): return InputSafetyDecision('none', 'synthetic_verified', True)
        app.safety_classifier.classify = verified
        state.mode = 'exhibition_name_capture'
        await send('SpeechReceived', {}, 'Я люблю котов')
        assert not state.dialogue_memory.story_context_notes
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_action_owner_revoked_during_safety_cannot_commit_creative_hint():
    from app.foundation.domain import Event
    from app.foundation.input_safety import InputSafetyDecision
    app, send, _, _, _ = await _make_verified_app()
    entered, release = asyncio.Event(), asyncio.Event()
    live, pending = True, None
    try:
        await send('HandsetLifted')
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        state = app.canonical_runtime.sessions['story-ctx']
        async def held(*args, **kwargs):
            entered.set()
            await release.wait()
            return InputSafetyDecision('none', 'synthetic_verified', True)
        app.safety_classifier.classify = held
        event = Event('SpeechReceived', 'story-ctx', 1, 1., 'synthetic_context', {}, 'synthetic-hint', 1.)
        pending = asyncio.create_task(app._receive_canonical_event(event, 'Я люблю поезда', _action_guard=lambda: live))
        await asyncio.wait_for(entered.wait(), 2)
        live = False
        release.set()
        assert (await pending)['reason'] == 'stale_session_generation'
        assert not state.dialogue_memory.story_context_notes
    finally:
        release.set()
        if pending is not None: await asyncio.gather(pending, return_exceptions=True)
        await app.shutdown_identity()
