"""Whole child requests, genuine scene lifecycles and stale owner fences."""
import pytest

from app.foundation.voice_controls import game_exit_requested, game_to_stories_requested, navigation_intent
from test_immersive_game_routing import Route


@pytest.mark.parametrize('slot', [1,2,3,4,5])
@pytest.mark.parametrize('utterance', ['Я не хочу на','Не хочу к','Не буду на','Не надо за',
    'Не хочу выходить из игры','Не хочу на букву Т','Мама сказала: «Не хочу играть»',
    'Стоп, я вспомнил слово яблоко'])
def test_cutoff_and_negative_or_reported_phrases_cannot_retire_a_game(slot,utterance):
    route = Route()
    route.menu(); route.start(slot); route.ready()
    run = route.state.game_engine_state.run_id
    assert not game_exit_requested(utterance)
    result = route.send('VoiceIntentReady', {'intent':'stop','safety_severity':'none'}, utterance)
    assert result['reason'] != 'game_exited_by_voice'
    assert route.state.mode == 'game_active' and route.state.game_engine_state.run_id == run


@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
@pytest.mark.parametrize('utterance', ['Я больше не хочу играть','Всё, хватит','Давай закончим игру',
    'Мне надоело','Я устала играть','Не хочу эту игру','Мне хватит'])
def test_complete_refusal_exits_current_game_at_every_age(band,utterance):
    route = Route(band)
    route.menu(); route.start(5)
    assert game_exit_requested(utterance)
    assert navigation_intent(utterance,mode='game_active')=='stop_game'
    result = route.send('VoiceIntentReady', {'intent':'free_speech','safety_severity':'none'}, utterance)
    assert result['reason']=='game_exited_by_voice' and route.state.mode=='game_menu'
    assert route.state.game_engine_state is None


@pytest.mark.parametrize('slot', [1,2,3,4,5])
@pytest.mark.parametrize('utterance', ['Давай лучше сказку','Хочу послушать сказку',
    'Мне надоело, хочу сказку','Я больше не хочу играть, давай послушаем сказку'])
def test_explicit_activity_replacement_retires_game_and_opens_story_catalogue(slot,utterance):
    route = Route(); route.menu(); route.start(slot); route.ready()
    assert game_to_stories_requested(utterance)
    result = route.send('VoiceIntentReady', {'intent':'game_to_stories','safety_severity':'none'}, utterance)
    assert result['reason']=='voice_open_activity' and route.state.mode=='fixed_story_menu'
    assert route.state.game_engine_state is None


@pytest.mark.parametrize('utterance', ['Мне нравится сказка','Сказка','А что такое сказка?',
    'Мама сказала: «Давай лучше сказку»','Хочу сказку или играть','Не хочу сказку'])
def test_story_word_or_ambiguous_request_is_not_a_game_replacement(utterance):
    route = Route(); route.menu(); route.start(5); route.ready()
    assert not game_to_stories_requested(utterance)
    run = route.state.game_engine_state.run_id
    route.send('VoiceIntentReady', {'intent':'game_to_stories','safety_severity':'none'}, utterance)
    assert route.state.mode=='game_active' and route.state.game_engine_state.run_id==run


@pytest.mark.parametrize('mode', ['fixed_story_playing','personal_story_playing','story_paused',
                                  'story_pause_announcement','story_resume_announcement'])
@pytest.mark.parametrize('utterance,expected', [
    ('Я больше не хочу слушать сказку','stop_story'),
    ('Всё, хватит сказки','stop_story'),
    ('Давай закончим сказку','stop_story'),
    ('Не хочу продолжать сказку','stop_story'),
    ('Давай сделаем паузу','pause_story'),
    ('Хочу продолжить сказку','resume_story'),
    ('Давай продолжим сказку','resume_story'),
])
def test_same_story_control_meaning_across_play_pause_and_announcements(mode,utterance,expected):
    if expected=='pause_story' and mode not in {'fixed_story_playing','personal_story_playing'}:
        expected = None
    elif expected=='resume_story' and mode!='story_paused':
        expected = None
    assert navigation_intent(utterance,mode=mode)==expected


@pytest.mark.parametrize('mode', ['fixed_story_playing','personal_story_playing','story_paused'])
@pytest.mark.parametrize('utterance', ['Не хочу возобновлять сказку','Не хочу ставить сказку на паузу','Не хочу на',
    'Мама сказала: «Давай сделаем паузу»','Герой сказал продолжи сказку',
    'Хочу узнать, зачем нужна пауза'])
def test_negated_quoted_and_reported_story_commands_cannot_grant_control(mode,utterance):
    assert navigation_intent(utterance,mode=mode) not in {'resume_story','pause_story','stop_story'}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['recorded','authored'])
async def test_real_story_routes_keep_checkpoint_and_new_owned_resume_then_stop(kind):
    from test_story_announcement_failure import playing
    h = await playing(kind)
    try:
        initial = dict(h.app._active_audio[h.sid])
        story = h.state.active_story_id
        paused = await h.send('SpeechReceived', text='Давай сделаем паузу')
        assert paused['reason']=='story_pause_requested'
        assert h.state.mode=='story_pause_announcement'
        assert h.state.story_checkpoint_confirmed
        checkpoint = dict(h.state.dialogue_memory.story_checkpoint)
        assert checkpoint['story_id']==story and checkpoint['offset_ms']==250
        await h.complete()
        assert h.state.mode=='story_paused'
        # Repeated pause is not a request for a new catalogue.
        await h.send('SpeechReceived',text='Поставь сказку на паузу')
        assert h.state.mode=='story_paused' and h.state.dialogue_memory.story_checkpoint==checkpoint
        resumed = await h.send('SpeechReceived',text='Хочу продолжить сказку')
        assert h.state.mode=='story_resume_announcement', resumed
        await h.complete()
        live = dict(h.app._active_audio[h.sid])
        assert live['content_id']==story and live['playback_lease']!=initial['playback_lease']
        # Repeated resume during already-active audio cannot replace it.
        await h.send('SpeechReceived',text='Давай продолжим сказку')
        assert h.app._active_audio[h.sid]==live and h.state.active_story_id==story
        await h.send('AudioCompleted', {**initial,'response_id':initial['content_id']})
        assert h.app._active_audio[h.sid]==live
        stopped = await h.send('SpeechReceived',text='Я больше не хочу слушать сказку')
        assert stopped['reason'] in {'personal_story_back','story_stopped'}
        assert h.state.mode not in {'fixed_story_playing','personal_story_playing','story_paused','story_speech_analysis'}
        assert h.app._active_audio.get(h.sid)!=live
    finally:
        await h.close()
