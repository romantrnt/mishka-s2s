"""Whole current voice requests enter activities; quotes and refusals do not consent."""
import json

import pytest
import pytest_asyncio

from app.foundation.personal_story import STORY_ID
from test_child_button_access import ChildHarness
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_onboarding_voice_slots import speech
from test_personal_story_service import engine


async def recognized(h, text):
    if not hasattr(h, 'sid'):
        h.sid = h.state.session_id
    if h.app.sessions.get(h.sid) is None:
        await h.send('SpeechReceived', text='Мишка')
    return await speech(h, 'recognized_pcm', text)


@pytest_asyncio.fixture
async def guest_root(monkeypatch):
    h = ChildHarness()
    fixture = engine('6-7')
    # Keep the actual assembled S2S lifecycle and input gates, replacing only providers.
    bounded = h.app.bounded_s2s
    bounded.llm, bounded.tts, bounded.voice = fixture.llm, fixture.tts, fixture.voice
    bounded.response_validator = fixture.response_validator
    h.story_provider = fixture.llm

    async def no_catalogue(*args, **kwargs):
        raise AssertionError('The explicit new subject must not become an authored catalogue story')
    monkeypatch.setattr('app.foundation.demo_story_audio.render', no_catalogue)
    try:
        await h.name(); await h.complete()
        await recognized(h, 'Меня зовут Рома')
        await h.complete()
        await recognized(h, 'Мне шесть годиков')
        await h.complete()
        await h.send('ExhibitionOnboardingComplete')
        await h.button(1); await h.release(1)
        await h.send('SpeechReceived', text='В главное меню')
        assert h.state.mode == 'root_menu' and h.state.display_name == 'Рома'
        yield h
    finally:
        if h.sid in h.app.canonical_runtime.sessions:
            await h.send('HandsetPlaced')
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,topic', [
    ('хочу, чтобы про меня была история с динозаврами и инопланетянами',
     'меня и динозаврами и инопланетянами'),
    ('Хочу сказку про белую сову', 'белую сову'),
    ('Придумай сказочку про динозавра', 'динозавра'),
])
async def test_an_explicit_root_story_subject_starts_generation_without_asking_for_it_again(guest_root, text, topic):
    h = guest_root
    result = await recognized(h, text)
    assert result['reason'] == 'personal_story_ready'
    assert h.state.mode == 'personal_story_playing' and h.state.active_story_id == STORY_ID
    assert h.app._active_audio[h.sid]['content_id'] == STORY_ID
    assert len(h.story_provider.calls) == 1
    brief = json.loads(h.story_provider.calls[0][0]['content'].split('Brief: ', 1)[1])
    assert brief['topic_request'] == topic and brief['age_band'] == '6-7'
    if topic.startswith('меня'):
        assert 'listener_name' not in brief.get('profile_hints', {})
    else:
        assert brief['profile_hints']['listener_name'] == 'Рома'
    assert not any(handle.response_id == 'PERSONAL_STORY_TOPIC' for handle in h.played)
    assert [handle.response_id for handle in h.played].count(STORY_ID) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('text,mode', [
    ('Игры', 'game_menu'), ('Поиграть', 'game_menu'), ('Хочу сказочку', 'fixed_story_menu'),
])
async def test_short_complete_root_requests_keep_their_activity_meaning(text, mode):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await recognized(h, text)
        assert h.state.mode == mode and h.state.active_audio_id
        assert not h.model.calls
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'Не хочу, чтобы про меня была история с динозаврами и инопланетянами',
    'Мама сказала: хочу, чтобы про меня была история с динозаврами и инопланетянами',
    '«Хочу сказку про белую сову»',
    'Мама сказала: придумай сказочку про динозавра',
    'Я не хочу сказочку',
    'Хочу, чтобы про меня была история с врачом и уколами',
])
async def test_reported_negated_or_disallowed_subjects_never_start_generation(guest_root, text):
    h = guest_root
    await recognized(h, text)
    assert not h.story_provider.calls
    assert not h.app._personal_stories
    assert h.state.mode != 'personal_story_playing'
    assert not any(handle.response_id == STORY_ID for handle in h.played)


@pytest.mark.asyncio
@pytest.mark.parametrize('utterance', ['Давай поиграем', 'Мишка, давай поиграем'])
async def test_dialogue_game_request_and_whole_refusal_restore_the_exact_conversation(utterance):
    h = Harness('<say>Кот умеет мурлыкать.</say>')
    quick_public_audio(h)
    try:
        await h.send('SpeechReceived', text='У меня живёт кот')
        sid = h.state.session_id
        caller = h.app.conversation_contexts[sid]
        history, turns = list(caller.history), caller.turns
        model_calls = len(h.model.calls)
        await recognized(h, utterance)
        assert h.state.mode == 'game_menu'
        # A committed S2S turn may refresh the context object; its conversation is retained.
        caller = h.app._game_callers[sid]['context']
        assert caller.history[:len(history)] == history and caller.turns == turns
        assert caller.history[len(history):] == [(utterance, '')]
        history = list(caller.history)
        await h.key(2)
        await h.done(); await h.done()
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'quiz'
        run = h.state.game_engine_state.run_id
        for text in ('«Не хочу больше играть»', 'Мама сказала: не хочу больше играть'):
            await recognized(h, text)
            assert h.state.mode == 'game_active' and h.state.game_engine_state.run_id == run
            assert h.state.game_engine_state.round == 0
        result = await recognized(h, 'Не хочу больше играть')
        assert result['reason'] == 'game_exited_by_voice'
        assert h.state.mode == 'bear_dialogue' and h.state.game_engine_state is None
        assert h.app.conversation_contexts[sid] is caller
        assert (caller.history, caller.turns) == (history, turns)
        assert h.state.active_audio_id == 'DIALOGUE_RETURN' and not h.app._game_callers
        assert len(h.model.calls) == model_calls
    finally:
        await h.close()
        await h.app.shutdown_identity()
