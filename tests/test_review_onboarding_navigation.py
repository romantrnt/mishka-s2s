"""Review regressions at actual APP ingress; ASR, validation and PCM are synthetic."""
import pytest

from app.foundation.canonical_contract import normalize_exhibition_name
from app.foundation.canonical_services import classify_intent
from app.foundation.voice_controls import navigation_intent
from test_child_button_access import ChildHarness
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_onboarding_voice_slots import speech


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Ты кто?', 'Ты Мишка?', 'Ты меня слышишь?', 'Тебя как зовут?'])
async def test_questions_about_the_bear_never_become_the_child_name(text):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        result = await speech(h, 'recognized_pcm', text)
        assert h.state.mode == 'exhibition_name_capture', (text, result['reason'])
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected
        if h.sid in h.app._active_audio:
            await h.complete()
        await speech(h, 'recognized_pcm', 'Меня зовут Рома')
        assert h.state.display_name == 'Рома' and h.state.mode == 'exhibition_age_prompt'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_natural_full_requests_open_actual_root_sections():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        for text, mode, first in (
            ('Я бы хотел поиграть', 'game_menu', 'MENU_GAME'),
            ('Давай сыграем во что-нибудь', 'game_menu', 'SECTION_GAME'),
            ('Расскажи мне сказочку', 'fixed_story_menu', 'MENU_FIXED_STORY'),
            ('Мишка, можешь мне включить сказочку?', 'fixed_story_menu', 'SECTION_FIXED_STORY'),
        ):
            result = await h.send('SpeechReceived', text=text)
            assert h.state.mode == mode, (text, result['reason'])
            assert h.state.active_audio_id == first
            assert not h.model.calls
            await h.send('SpeechReceived', text='В главное меню')
            assert h.state.mode == 'root_menu'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_first_menu_on_pickup_counts_even_when_interrupted_and_resets_on_hangup():
    h = ChildHarness()
    try:
        await h.app.session_action(h.sid, 'start', ownership_guard=lambda: True)
        await h.button(1); await h.release(1)
        assert h.state.mode == 'game_menu' and h.state.active_audio_id is None
        assert h.state.scene_menu_seen == []
        await h.send('HandsetLifted'); await h.complete()  # WELCOME_RING
        assert h.state.active_audio_id == 'MENU_GAME'
        await h.button(7); await h.release(7)
        await h.button(1); await h.release(1)
        assert h.state.active_audio_id == 'SECTION_GAME'
        await h.button(7); await h.release(7)
        await h.button(2); await h.release(2)
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        await h.send('HandsetPlaced')
        assert h.sid not in h.app.canonical_runtime.sessions
        await h.app.session_action(h.sid, 'start', ownership_guard=lambda: True)
        assert h.state.scene_menu_seen == []
        await h.button(1); await h.release(1)
        await h.send('HandsetLifted'); await h.complete()
        assert h.state.active_audio_id == 'MENU_GAME'
    finally:
        await h.close()


@pytest.mark.parametrize('text', [
    'Я бы не хотел поиграть', 'Не расскажи мне сказочку',
    'Мама сказала: я бы хотел поиграть', '«Расскажи мне сказочку»',
    'Я бы хотел поиграть, но не сейчас', 'Ты можешь играть в игры?',
    'Можешь не включать сказочку?', 'Расскажи мне про сказочки',
])
def test_new_request_forms_do_not_authorize_negation_report_or_topic(text):
    assert navigation_intent(text, mode='root_menu') not in {
        'open_game_menu', 'open_fixed_story_menu', 'play_named_game', 'play_named_story'}


@pytest.mark.parametrize('text,expected', [
    ('Ты кто?', None), ('Ты Мишка?', None), ('Ты меня слышишь?', None),
    ('Меня зовут Рома', 'Рома'), ('Рома', 'Рома'), ('Я Рома', 'Рома'),
    ('Меня зовут Ли', 'Ли'), ('Меня зовут Ты', 'Ты'),
])
def test_name_question_guard_keeps_explicit_literal_names(text, expected):
    assert normalize_exhibition_name(text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Позови взрослого быстрее!', 'Позови взрослого прямо сейчас'])
async def test_direct_adult_request_with_urgency_keeps_actual_safety_stop(text):
    from test_generic_adult_request_context import checked_app, Semantic
    result, state, played = await checked_app(text, Semantic())
    assert result['reason'] == 'help_requested'
    assert state.mode == 'safety_stop' and state.display_name is None
    assert played == ['PHRASE_091']


@pytest.mark.asyncio
async def test_direct_adult_request_still_works_when_semantic_validation_times_out():
    from test_generic_adult_request_context import checked_app
    class Timeout:
        async def classify(self, text):
            raise TimeoutError
    result, state, played = await checked_app('Позови взрослого быстрее!', Timeout())
    assert result['reason'] == 'help_requested'
    assert state.mode == 'safety_stop' and played == ['PHRASE_091']


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'Позови взрослого — мне нужна помощь', 'Позови взрослого – мне плохо',
    'Позови взрослого - мне страшно', 'Позови взрослого быстрее — мне нужна помощь',
    'Позови взрослого, мне нужна помощь', 'Позови взрослого, мне плохо',
    'Позови взрослого, мне страшно',
])
async def test_personal_explanation_keeps_current_direct_adult_request(text):
    from test_generic_adult_request_context import checked_app, Semantic
    result, state, played = await checked_app(text, Semantic())
    assert result['reason'] == 'help_requested'
    assert state.mode == 'safety_stop' and state.display_name is None
    assert played == ['PHRASE_091']


@pytest.mark.parametrize('text', [
    'Скажи «Позови взрослого — мне нужна помощь»',
    'Герой сказал: позови взрослого — мне нужна помощь',
    'Позови взрослого — мне нужна помощь, сказал герой',
    'Позови взрослого, мне нужна помощь — так сказал герой',
    'Позови взрослого, мне страшно, сказал герой',
    'Не позови взрослого — мне нужна помощь',
])
def test_explanation_does_not_authorize_quoted_reported_or_negated_request(text):
    assert classify_intent(text, mode='root_menu') != 'help_request'


@pytest.mark.parametrize('text', [
    'Позови взрослого быстрее', 'Позови взрослого побыстрее',
    'Позови взрослого поскорее', 'Позови взрослого прямо сейчас',
    'Позови взрослого немедленно',
])
def test_urgency_modifier_does_not_remove_direct_adult_intent(text):
    assert classify_intent(text, mode='fixed_story_playing') == 'help_request'


@pytest.mark.parametrize('text', [
    'Не позови взрослого быстрее', 'Не зови взрослого',
    'Скажи «позови взрослого быстрее»', 'Как позвать взрослого побыстрее?',
    'Герой сказал: позови взрослого прямо сейчас',
    'Позови взрослого быстрее — так сказал герой', 'Позови взрослого в сказке',
])
def test_urgency_never_grants_a_quoted_or_negated_request(text):
    assert classify_intent(text, mode='fixed_story_playing') != 'help_request'


@pytest.mark.parametrize('text,subject', [
    ('Расскажи мне про сказочки', 'сказки'),
    ('Расскажи про сказки', 'сказки'),
    ('Расскажи о сказочках', 'сказки'),
    ('Можешь мне рассказать о сказочках?', 'сказки'),
    ('Расскажи про игры', 'игры'),
])
@pytest.mark.asyncio
async def test_tell_about_activity_is_discussion_not_permission_even_with_wrong_allow(text, subject):
    from app.foundation.voice_controls import discussion_requested, opening_subject
    from app.foundation.s2s import ParsedOutput
    from test_activity_request_gate import classified
    assert discussion_requested(text)
    assert opening_subject(text) == subject
    for mode in ('root_menu', 'game_menu', 'fixed_story_menu'):
        assert navigation_intent(text, mode=mode) == 'open_bear_dialogue'
    for mode in ('game_active', 'fixed_story_playing', 'story_paused'):
        assert navigation_intent(text, mode=mode) not in {
            'open_game_menu', 'open_fixed_story_menu', 'open_personal_story_theme',
            'play_named_game', 'play_named_story', 'game_to_stories'}
    for catalogue in ('stories', 'games'):
        gate, requests = classified('allow')
        action = ParsedOutput('action', 'open_catalog', {'catalog': catalogue})
        assert await gate.authorize(text, action, object()) is None
        assert not requests


@pytest.mark.parametrize('text,expected', [
    ('Расскажи мне сказочку', 'open_fixed_story_menu'),
    ('Хочу послушать сказку', 'open_fixed_story_menu'),
    ('Расскажи сказочку про динозавра', 'open_personal_story_theme'),
    ('Расскажи про белочку', 'play_named_story'),
])
def test_tell_a_story_and_known_story_alias_still_dispatch(text, expected):
    from app.foundation.voice_controls import discussion_requested
    assert not discussion_requested(text)
    assert navigation_intent(text, mode='root_menu') == expected


@pytest.mark.asyncio
async def test_tell_about_fairy_tales_opens_real_conversation_from_home_not_catalogue():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        result = await h.send('SpeechReceived', text='Расскажи мне про сказочки')
        assert result['reason'] == 'voice_open_activity'
        assert h.state.mode == 'bear_dialogue'
        assert h.state.scene_menu_descriptor is None or h.state.scene_menu_descriptor.get('scene') != 'fixed_story_menu'
        assert not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_existing_dialogue_cannot_use_tell_about_tales_to_launch_catalogue():
    from test_activity_request_gate import classified
    from test_activity_conversation_context import flow
    h = flow('<action type="open_catalog" catalog="stories"/>', '<say>Сказки бывают разными.</say>')
    gate, requests = classified('allow')
    h.app.bounded_s2s.activity_request_gate = gate
    try:
        await h.send('SpeechReceived', text='Расскажи мне про сказочки')
        assert h.state.mode == 'bear_dialogue'
        assert h.state.active_story_id is None and h.state.active_game_id is None
        assert not requests
        assert h.voice.texts == ['Сказки бывают разными.']
    finally:
        await h.close()
