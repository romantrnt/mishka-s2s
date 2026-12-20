"""Exit copy/digit projection changes while existing game gestures keep authority."""
import pytest

from app.foundation.clinic_content import FREE_CHAT_INTROS, MENU_BACK_GUIDE, STORY_PAUSE_GUIDE
from app.foundation.game_engine import current_challenge, game_answer_buttons
from app.foundation.game_presentation import game_light_frame
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, PICTOGRAM_ELEMENTS
from test_contextual_game_flow import Harness as GameHarness
from test_conversation_catalogue_gateway import quick_public_audio
from test_dialogue_entry_feedback import hardware_lighting
from test_scene_menu_runtime import Harness
from test_root4_clinic_conversation import render_guide


def frame(h):
    return h.app.led.output.snapshot()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,mode',[(1,'game_menu'),(2,'fixed_story_menu'),(3,'personal_story_theme'),(4,'support_menu'),(7,'schedule_weather')])
async def test_exit_digit_is_dark_and_existing_menu_choices_fill_emblem_stay_exact(button,mode):
    h=Harness();hardware_lighting(h)
    try:
        await h.button(button);await h.release(button)
        assert h.state.mode==mode
        page=h.state.scene_menu_descriptor
        assert 7 in page['buttons']
        assert frame(h)[str(BUTTON_DIGIT_ELEMENTS[7][1])]==0
        assert frame(h)[str(BUTTON_FILL_ELEMENTS[7])]==0  # Existing chooser shows only the back digit.
        assert frame(h)[str(PICTOGRAM_ELEMENTS[7])]==0  # Existing menu frame, no new emblem.
        for item in page['items']:
            assert frame(h)[str(BUTTON_DIGIT_ELEMENTS[item['slot']][1])]==1
        if button==7:
            assert [(item['slot'],item['id']) for item in page['items']]==[(1,'schedule'),(2,'date'),(3,'weather')]
        assert MENU_BACK_GUIDE in page['spoken_text']
        await h.button(7)
        assert h.state.mode=='root_menu'
    finally:await h.close()


@pytest.mark.asyncio
async def test_dialogue_arrow_keeps_bear_feedback_and_tap_back():
    h=Harness();hardware_lighting(h)
    try:
        await h.button(6);await h.release(6)
        assert h.state.mode=='bear_dialogue' and h.render.texts[-1] in FREE_CHAT_INTROS
        assert frame(h)['0']==0 and frame(h)['4']==1
        await h.complete()
        assert frame(h)['0']==0 and frame(h)['4']==1
        await h.button(7)
        assert h.state.mode=='root_menu'
    finally:await h.close()


def test_conversation_after_game_describes_actual_tap_back():
    from test_game_conversation_memory import Flow
    h=Flow().start();h.round()
    result=h.exit()
    assert h.state.mode=='bear_dialogue'
    prompt=next(e['text'] for e in result['effects'] if e['type']=='dialogue_prompt')
    assert prompt=='Как тебе игра? Чтобы вернуться в меню, нажми стрелочку.'
    h.send('ButtonPressed', {'button_id':7})
    assert h.state.mode=='root_menu'


@pytest.mark.asyncio
async def test_story_pause_uses_new_owned_copy_without_changing_checkpoint_or_resume():
    h=Harness();hardware_lighting(h)
    try:
        await h.button(2);await h.release(2);await h.button(1);await h.release(1)
        story=h.state.active_story_id
        async def pause():return {'story_id':story,'offset_ms':250}
        h.app.audio.pause=pause
        await h.button(6);await h.release(6)
        assert h.state.active_audio_id=='PHRASE_062' and h.render.texts[-1]==STORY_PAUSE_GUIDE
        assert h.state.dialogue_memory.story_checkpoint=={'story_id':story,'offset_ms':250}
        assert frame(h)['0']==0
        await h.complete()
        assert h.state.mode=='story_paused'
        await h.button(6)
        assert h.state.active_audio_id=='PHRASE_064'
        await h.complete()
        assert h.state.mode=='fixed_story_playing' and h.state.active_story_id==story
    finally:await h.close()


@pytest.mark.asyncio
async def test_real_quiz_frame_keeps_numeric_seven_when_offered():
    h=GameHarness(band='6-7');quick_public_audio(h);hardware_lighting(h)
    try:
        await h.launch('quiz')
        engine=h.state.game_engine_state
        buttons=game_answer_buttons(engine)
        display=current_challenge(engine).display
        expected=game_light_frame(buttons,display)
        # The projection itself remains the game's current authored numeric/pictogram frame.
        actual={int(key):value for key,value in frame(h).items()}
        assert actual=={command.element_id:command.state for command in expected}
        assert 7 in buttons and display=='digits' and actual[0]==1
    finally:await h.close()


@pytest.mark.asyncio
async def test_light_game_seven_still_plays_instead_of_exiting():
    h=GameHarness(band='6-7');quick_public_audio(h);hardware_lighting(h)
    try:
        await h.launch('free_lights')
        pressed,released=await h.key(7)
        assert h.state.mode=='game_active' and h.state.active_game_id=='free_lights'
        assert pressed['reason']=='game_exit_pending' and released['reason']=='game_free_play'
    finally:await h.close()


def test_console_exit_copy_keeps_numeric_answer_and_printed_back_from_an_offer():
    state={'session':{'state':'ACTIVE','node':'game_active','handset_up':True},
        'canonical_state':{'active_game_id':'quiz','game_audio_stage':'playing','game_round':0,'game_seven_action':'play'}}
    text=render_guide(state)['guide-text']['textContent']
    assert 'Для ответа 7 коротко нажми и отпусти.' in text
    assert 'Для выхода удерживай стрелочку' in text and 'держи 7' not in text
    state['session']['node']='bear_dialogue'
    state['canonical_state']={'pending_game_offer':'quiz','game_offer_ready':True}
    text=render_guide(state)['guide-text']['textContent']
    assert '1 — начать. Чтобы вернуться к разговору, нажми стрелочку.' in text
