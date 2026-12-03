"""Natural refusal must survive discourse particles and incomplete target words."""
import pytest
from app.foundation.voice_controls import game_exit_requested, navigation_intent
from app.foundation.s2s import MockSpeechRecognizer
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_game_audio_reminder_race import SPEECH, SILENCE

DECLINES = ['ДА НЕ ХОЧУ ИГРАТЬ', 'Ну, я не хочу играть!', 'Да я же не хочу',
            'Не хочу', 'Не буду больше', 'Да, не надо играть', 'Не хочу иг...']

@pytest.mark.parametrize('text', DECLINES)
def test_contextual_refusal_is_not_an_exact_command(text):
    assert game_exit_requested(text)
    assert navigation_intent(text, mode='game_menu') == 'menu_back'
    assert navigation_intent(text, mode='game_active') == 'stop_game'
    assert navigation_intent(text, mode='root_menu') not in {'menu_back','stop_game'}

@pytest.mark.parametrize('text', ['Да я не хочу выходить из игры', 'Да не хочу играть — сказал герой',
    'Мне нравится играть', 'Мама сказала не играть', 'Не хочу проиграть', 'Я не хочу играть один',
    'Нет, хочу играть', 'Да не хочу жить'])
def test_refusal_does_not_consume_reported_competing_or_dangerous_content(text):
    assert not game_exit_requested(text)

@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['before', 'during', 'after'])
async def test_real_vad_stt_decline_returns_without_repeating_menu(phase):
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        await h.key(1)
        if phase=='during':
            lease=dict(h.app._active_audio[h.state.session_id])
            await h.send('AudioStarted',{**lease,'response_id':lease['content_id']})
        elif phase=='after':await h.done()
        assert h.state.mode=='game_menu'
        h.app.s2s_audio.recognizer=MockSpeechRecognizer('ДА НЕ ХОЧУ ИГРАТЬ',.99)
        h.seq+=1
        await h.app.receive_audio_async(h.state.session_id,SPEECH+SILENCE,h.seq)
        assert h.state.mode=='root_menu'
        assert not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['before', 'during', 'after'])
async def test_real_vad_stt_story_fragment_resolves_verified_off_page_asset(tmp_path, phase):
    from story_catalogue_fixtures import tiny_stories
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.key(2)
        if phase == 'during':
            lease = dict(h.app._active_audio[h.state.session_id])
            await h.send('AudioStarted', {**lease, 'response_id': lease['content_id']})
        elif phase == 'after':
            await h.done()
        assert h.state.mode == 'fixed_story_menu'
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('про белочку', .99)
        h.seq += 1
        await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert h.state.mode == 'fixed_story_playing'
        assert h.state.active_story_id == 'fixed_squirrel_v1'
        assert not h.model.calls
    finally:
        await h.close()
