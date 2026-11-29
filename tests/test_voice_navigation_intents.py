"""Command parsing grants no action and respects the scene that heard speech."""
import copy

import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.menu_content import catalogue_choice, catalogue_slot
from app.foundation.voice_controls import game_exit_requested, navigation_intent


def page(scene='fixed_story_menu', *, slots=(1, 2), pages=1):
    return {'scene': scene, 'items': [
        {'slot': slot, 'id': f'item_{slot}', 'title': f'Вариант {slot}'} for slot in slots],
        'buttons': [*slots, *([6] if pages > 1 else []), 7], 'page_count': pages, 'page': 0}


@pytest.mark.parametrize('text,wrong', [
    ('Не ставь сказку на паузу', 'pause_story'),
    ('Герой сказал стоп и убежал', 'stop_story'),
    ('Мама спросила, что дальше', 'resume_story'),
])
@pytest.mark.parametrize('mode', [None, 'fixed_story_playing', 'story_paused'])
def test_reported_and_negated_story_words_are_not_commands(text, wrong, mode):
    assert navigation_intent(text, mode=mode) is None
    assert classify_intent(text, mode=mode) != wrong


@pytest.mark.parametrize('text,intent', [
    ('Игры', 'open_game_menu'), ('Мишка, давай поиграем!', 'open_game_menu'),
    ('Я хочу играть', 'open_game_menu'), ('Открой меню игр', 'open_game_menu'),
    ('Хочу послушать сказку', 'open_fixed_story_menu'), ('Включи записанные сказки', 'open_fixed_story_menu'),
    ('Новые сказки', 'open_personal_story_theme'), ('Расскажи мне новую сказку', 'open_personal_story_theme'),
    ('Давай поболтаем', 'open_bear_dialogue'), ('Хочу поговорить', 'open_bear_dialogue'),
    ('Покажи мой день', 'open_schedule_weather'), ('Расписание', 'open_schedule_weather'),
    ('Помоги мне', 'help_request'), ('Главное меню', 'open_root_menu'),
    ('Что здесь можно?', 'menu_repeat'), ('Повтори меню', 'menu_repeat'),
    ('Новые истории', 'open_personal_story_theme'), ('Поговори со мной', 'open_bear_dialogue'),
    ('Хочу поговорить с тобой', 'open_bear_dialogue'), ('Меню сказок', 'open_fixed_story_menu'),
])
@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready'])
def test_current_root_requests_have_explicit_routes(text, intent, mode):
    assert classify_intent(text, mode=mode) == intent


@pytest.mark.parametrize('text', [
    'Мне нравится играть', 'Мама сказала: открой игры', 'Не открывай игры',
    '«Открой игры»', 'Я прочитал "новые сказки"', 'В сказке Мишка сказал: давай поговорим',
    'Игры или сказки', 'Я не хочу играть', 'Герой сказал помоги мне',
])
@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready', 'bear_dialogue'])
def test_ordinary_speech_cannot_open_or_close_an_activity(text, mode):
    result = classify_intent(text, mode=mode)
    assert not result.startswith('open_')
    assert result not in {'return_to_menu', 'help_request', 'stop_game'}


@pytest.mark.parametrize('mode', ['fixed_story_playing', 'personal_story_playing', 'story_speech_analysis'])
@pytest.mark.parametrize('text', ['Пауза', 'Поставь сказку на паузу', 'Можно паузу?', 'Мишка, поставь паузу, пожалуйста'])
def test_story_pause_is_a_whole_current_command(mode, text):
    assert classify_intent(text, mode=mode) == 'pause_story'


@pytest.mark.parametrize('text', ['Продолжи сказку', 'Давай дальше', 'Возобнови', 'Продолжай историю'])
def test_only_paused_story_can_resume(text):
    assert classify_intent(text, mode='story_paused') == 'resume_story'
    assert navigation_intent(text, mode='fixed_story_playing') is None
    assert navigation_intent(text, mode='game_active') is None


@pytest.mark.parametrize('mode', ['fixed_story_playing', 'personal_story_playing', 'story_paused', 'story_pause_announcement', 'story_resume_announcement'])
@pytest.mark.parametrize('text', ['Стоп', 'Останови сказку', 'Назад', 'Не хочу больше слушать', 'В меню'])
def test_story_stop_is_available_through_current_lifecycle(mode, text):
    assert classify_intent(text, mode=mode) == 'stop_story'


@pytest.mark.parametrize('text', ['Не хочу играть', 'Я не буду больше играть', 'Мишка, стоп, пожалуйста',
                                  'Назад', 'В меню', 'Хочу выйти', 'Хочу выйти из игры'])
def test_game_exit_extends_the_existing_full_sentence_contract(text):
    assert game_exit_requested(text)
    assert classify_intent(text, mode='game_active') == 'stop_game'


@pytest.mark.parametrize('text', ['Стоп, я вспомнил слово: яблоко', 'Я не хочу выходить из игры',
                                  'Мама сказала: «Не хочу играть»', '«Назад»', 'Я сказал стоп',
                                  'Не хочу играть — так сказал герой', 'Мне нравится играть'])
def test_game_word_content_and_reported_commands_never_grant_exit(text):
    assert not game_exit_requested(text)
    assert navigation_intent(text, mode='game_active') is None


@pytest.mark.parametrize('mode', ['game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather'])
@pytest.mark.parametrize('text,intent', [('Назад', 'menu_back'), ('Отмена', 'menu_back'),
    ('Повтори варианты', 'menu_repeat'), ('Какие игры?', 'menu_repeat'),
    ('Какие сказки?', 'menu_repeat'), ('Какие истории?', 'menu_repeat'), ('Что здесь можно?', 'menu_repeat')])
def test_catalogue_commands_do_not_depend_on_a_repeat_question(mode, text, intent):
    assert classify_intent(text, mode=mode, descriptor=page(mode)) == intent


@pytest.mark.parametrize('text', ['Дальше', 'Следующая страница', 'Покажи следующие варианты'])
def test_paging_exists_only_for_the_actual_advertised_page(text):
    assert navigation_intent(text, mode='game_menu', descriptor=page('game_menu', pages=2)) == 'menu_next'
    assert navigation_intent(text, mode='game_menu', descriptor=page('game_menu')) is None
    assert navigation_intent(text, mode='bear_dialogue', descriptor=page('game_menu', pages=2)) is None


@pytest.mark.parametrize('mode', ['game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather'])
@pytest.mark.parametrize('text,slot', [('Один', 1), ('Включи номер 2', 2), ('Мишка, выбери второй, пожалуйста', 2)])
def test_numeric_choice_uses_only_items_from_admitted_descriptor(mode, text, slot):
    descriptor = page(mode)
    before = copy.deepcopy(descriptor)
    assert catalogue_slot(text, descriptor) == slot
    assert classify_intent(text, mode=mode, descriptor=descriptor) == f'menu_select_{slot}'
    assert catalogue_choice(text, mode, '3-5', descriptor=descriptor) == f'item_{slot}'
    assert descriptor == before


@pytest.mark.parametrize('text', ['Три', 'Шесть', 'Семь', 'Не один', 'Один или два',
                                  'Мама сказала один', '«Один»', 'Я сказал: включи второй'])
def test_numbers_and_mentions_cannot_invent_hidden_or_changed_slots(text):
    assert catalogue_slot(text, page()) is None
    assert navigation_intent(text, mode='fixed_story_menu', descriptor=page()) is None


def test_a_numeric_choice_does_not_remap_its_captured_page():
    admitted = page(slots=(1,))
    changed = page(slots=(2,))
    assert catalogue_choice('Один', 'fixed_story_menu', '3-5', descriptor=admitted) == 'item_1'
    assert catalogue_choice('Один', 'fixed_story_menu', '3-5', descriptor=changed) is None


def test_named_choice_and_explicit_title_quotes_keep_the_existing_catalogue():
    from app.foundation.game_engine import IMMERSIVE_GAME_SPECS
    for text in ['Викторина', 'Хочу викторину', 'Мишка, включи «викторину», пожалуйста']:
        assert catalogue_choice(text, 'game_menu', '3-5', game_specs=IMMERSIVE_GAME_SPECS) == 'quiz'
    assert catalogue_choice('Мне нравится викторина', 'game_menu', '3-5', game_specs=IMMERSIVE_GAME_SPECS) is None


def test_conversation_keeps_existing_exit_authority_and_activity_offer_pipeline():
    assert classify_intent('Вернись в меню', mode='bear_dialogue') == 'return_to_menu'
    assert navigation_intent('Мама сказала: вернись в меню', mode='bear_dialogue') is None
    assert navigation_intent('Хочу поиграть', mode='bear_dialogue') is None
    assert navigation_intent('Включи сказку', mode='bear_dialogue') is None


def test_explicit_adult_priority_still_precedes_ordinary_navigation():
    assert classify_intent('Поставь на паузу, позови взрослого', mode='fixed_story_playing') == 'help_request'
    assert classify_intent('Позови маму', mode='game_active') == 'help_request'


@pytest.mark.parametrize('descriptor', [None, {}, [], {'items': None}, {'items': [None]},
                                       {'items': [{'slot': True}]}, {'items': [{'slot': 1}], 'buttons': []}])
def test_missing_or_malformed_page_has_no_numeric_authority(descriptor):
    assert catalogue_slot('Один', descriptor) is None


def test_missing_scene_and_malformed_pager_cannot_grant_navigation():
    assert navigation_intent('Один', mode='game_menu', descriptor=page('fixed_story_menu')) is None
    descriptor = page('game_menu', pages=2)
    descriptor['buttons'] = None
    assert navigation_intent('Дальше', mode='game_menu', descriptor=descriptor) is None
    assert navigation_intent('Назад') is None


def test_invalid_entry_does_not_crash_an_otherwise_valid_numeric_page():
    descriptor = page()
    descriptor['items'].insert(0, None)
    assert catalogue_choice('Один', 'fixed_story_menu', '3-5', descriptor=descriptor) == 'item_1'


@pytest.mark.parametrize('mode', ['root_menu', 'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather'])
def test_infinitive_menu_repeat_is_an_explicit_current_command(mode):
    assert classify_intent('Повторить меню', mode=mode) == 'menu_repeat'


@pytest.mark.parametrize('mode', ['game_active', 'fixed_story_playing', 'personal_story_playing', 'game_menu', 'bear_dialogue'])
@pytest.mark.parametrize('text', ['Не открывай главное меню', 'Герой сказал: открой главное меню', '«В главное меню»'])
def test_explicit_main_menu_never_comes_from_quoted_or_negated_content(mode, text):
    assert navigation_intent(text, mode=mode) is None
