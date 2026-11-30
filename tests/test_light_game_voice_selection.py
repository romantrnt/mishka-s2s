"""Natural recorded request names the existing game; semantic authorization stays mandatory."""
import pytest
from app.foundation.activity_requests import named_game_candidate
from app.foundation.menu_content import catalogue_choice
from app.foundation.game_engine import IMMERSIVE_GAME_SPECS

@pytest.mark.parametrize('text', ['Хочу поиграть в игру с огоньками.', 'Мишка, включи игру с огоньками', 'Давай поиграем в игру с огоньками'])
def test_natural_light_game_request_has_one_existing_target(text):
    assert named_game_candidate(text) == 'free_lights'
    assert catalogue_choice(text, 'game_menu', '3-5', game_specs=IMMERSIVE_GAME_SPECS) == 'free_lights'

@pytest.mark.parametrize('text', ['Я люблю игру с огоньками', 'Не хочу играть в игру с огоньками', 'Мама сказала: «хочу поиграть в игру с огоньками»', 'Что значит игра с огоньками?'])
def test_mention_negation_report_and_question_do_not_launch_a_game(text):
    assert named_game_candidate(text) is None

@pytest.mark.asyncio
async def test_actual_app_starts_named_light_game_without_offer_and_retains_conversation():
    from test_contextual_game_flow import Harness
    h = Harness()
    try:
        result = await h.send('SpeechReceived', text='Хочу поиграть в игру с огоньками.')
        assert result['reason'] == 'game_started'
        assert h.state.active_game_id == 'free_lights'
        assert h.state.game_return_mode == 'bear_dialogue'
        assert not h.state.pending_game_offer and h.state.pending_initiative is None
        assert not h.model.calls
    finally:
        await h.close()
