"""Whisper's singular form still names the existing game, never a new action."""
import pytest
from app.foundation.activity_requests import named_game_candidate
from app.foundation.menu_content import catalogue_choice
from app.foundation.game_engine import IMMERSIVE_GAME_SPECS

@pytest.mark.parametrize('text', ['Хочу поиграть в слово', 'Мишка, давай поиграем в игру в слово.', 'Хочу поиграть в слова'])
def test_spoken_word_game_name_keeps_same_catalogue_target(text):
 assert named_game_candidate(text)=='word_game'
 assert catalogue_choice(text,'game_menu','3-5',game_specs=IMMERSIVE_GAME_SPECS)=='word_game'

@pytest.mark.parametrize('text', ['слово', 'Меня зовут Мишка', 'Хочу сказать слово', 'Что значит слово?', 'Не хочу играть в слово', 'Он сказал: «хочу поиграть в слово»'])
def test_ordinary_words_and_reported_or_refused_game_are_not_requests(text):
 assert named_game_candidate(text) is None
