"""Match spoken options to the current catalogue and button route."""

import pytest

from app.foundation.clinic_content import MENU_BACK_GUIDE
from app.foundation.menu_content import build_menu_page
from test_physical_menu_repeat_guard import native_home


@pytest.mark.parametrize("mode", ["game_menu", "fixed_story_menu"])
def test_no_invitation_to_choose_in_an_empty_catalogue(mode):
    page = build_menu_page(mode, "4-5")
    assert page.buttons == (7,)
    assert "нет доступных вариантов" in page.spoken_text
    assert page.spoken_text.endswith("нет доступных вариантов. " + MENU_BACK_GUIDE)


@pytest.mark.asyncio
@pytest.mark.parametrize("button,noun,mode", [(1, "игру", "game_menu"), (2, "сказку", "fixed_story_menu")])
async def test_narration_offers_a_button_and_voice_and_the_button_works(tmp_path, button, noun, mode):
    async with native_home(tmp_path, lifted=True) as (h, _, advance, tap):
        await tap(button)
        assert h.state.mode == mode
        page = h.state.scene_menu_descriptor
        guide = f"Нажми кнопку или назови {noun}."
        assert guide in page["spoken_text"]
        assert guide in " ".join(h.app.bounded_s2s.tts.texts)
        assert 1 in page["buttons"]
        await advance(.3)
        await tap(1)
        assert h.state.mode == ("game_active" if button == 1 else "fixed_story_playing")
