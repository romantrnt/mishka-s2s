"""Full child choices are contextual; a number inside conversation is not a choice."""
import pytest

from app.foundation.menu_content import catalogue_slot
from app.foundation.voice_controls import navigation_intent


def page(slots=(1, 2)):
    return {'scene': 'game_menu', 'items': [{'slot': n} for n in slots],
            'buttons': [*slots, 7]}


@pytest.mark.parametrize('text,number', [
    ('Вторая', 2), ('Второй вариант', 2), ('Я выбираю второй вариант', 2),
    ('Ну, второй', 2), ('Мишка, я выбираю кнопку два, пожалуйста', 2),
    ('Давай вторую игру', 2), ('Первое', 1), ('Я возьму первую', 1),
])
def test_complete_child_choice_selects_the_current_page_item(text, number):
    assert catalogue_slot(text, page()) == number
    assert navigation_intent(text, mode='game_menu', descriptor=page()) == f'menu_select_{number}'


@pytest.mark.parametrize('text', [
    'Не второй', 'Не хочу второй вариант', 'Первый или второй',
    'Я выбираю второй и третий', 'Мама сказала второй', '«Второй»',
    'У меня два поезда', 'Я выбрал второй вчера', 'Второй мне не нравится',
    'Второй, позови маму', 'Герой выбрал второй вариант',
])
def test_numbers_inside_other_speech_do_not_select_a_menu(text):
    assert catalogue_slot(text, page()) is None
    assert navigation_intent(text, mode='root_menu') is None


def test_page_remains_the_authority_for_numeric_choices():
    assert catalogue_slot('Я выбираю второй вариант', page((1,))) is None
    assert navigation_intent('Второй вариант', mode='bear_dialogue', descriptor=page()) is None
    assert navigation_intent('Второй вариант', mode='game_active', descriptor=page()) is None


@pytest.mark.parametrize('text', ['Хочу первую сказку', 'Давай вторую игру', 'Хочу игру первую'])
def test_root_section_numbers_do_not_override_an_explicit_activity_object(text):
    assert navigation_intent(text, mode='root_menu') is None


@pytest.mark.parametrize('text', ['Я выбираю вторую сказку', 'Хочу сказку вторую', 'Давай вторую тему'])
def test_current_catalogue_does_not_override_an_incompatible_activity_object(text):
    assert catalogue_slot(text, page()) is None


def test_malformed_scene_cannot_authorize_an_activity_object():
    descriptor = {**page(), 'scene': []}
    assert catalogue_slot('Я выбираю вторую игру', descriptor) is None


@pytest.mark.parametrize('text,intent', [
    ('Один', 'open_game_menu'), ('Я выбираю второй вариант', 'open_fixed_story_menu'),
    ('Третья', 'open_personal_story_theme'), ('Кнопка четыре', 'open_support_menu'),
    ('Пятый', 'open_wellbeing_check'), ('Шестой вариант', 'open_bear_dialogue'),
    ('Номер семь', 'open_schedule_weather'),
])
@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready'])
def test_root_numbers_follow_the_advertised_button_assignments(text, intent, mode):
    assert navigation_intent(text, mode=mode) == intent
