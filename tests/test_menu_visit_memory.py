"""First spoken visit is full; deliberate interruption still counts as a visit."""
import pytest
from test_scene_menu_runtime import Harness

@pytest.mark.asyncio
@pytest.mark.parametrize('voice',[False,True])
@pytest.mark.parametrize('button,command,menu,section',[
    (1,'Мишка, хочу поиграть.','MENU_GAME','SECTION_GAME'),
    (2,'Мишка, хочу послушать сказку.','MENU_FIXED_STORY','SECTION_FIXED_STORY'),
    (3,'Мишка, новую сказку.','MENU_STORY_THEMES','SECTION_STORY_THEMES'),
    (4,'Меню вопросов.','MENU_SUPPORT','SECTION_SUPPORT'),
    (7,'Мишка, мой день.','MENU_DAY','SECTION_DAY'),
])
async def test_first_visit_both_ingresses_then_early_back_then_short_reentry(voice,button,command,menu,section):
    h=Harness()
    clock=[50.0]
    h.app.monotonic_now=lambda:clock[0]
    try:
        if voice:await h.send('SpeechReceived',text=command)
        else:await h.button(button);await h.release(button)
        assert h.state.active_audio_id==menu
        old=dict(h.app._active_audio[h.sid])
        await h.button(7);await h.release(7)
        assert h.state.mode=='root_menu'
        clock[0]+=.7  # The existing back7 bounce guard still applies to the day key.
        # A late old completion may neither ask for repetition nor erase visit memory.
        await h.send('AudioCompleted',dict(response_id=old['content_id'],**{k:old[k] for k in ('token','generation','playback_id','playback_lease')}))
        if voice:await h.send('SpeechReceived',text=command)
        else:await h.button(button);await h.release(button)
        assert h.state.active_audio_id==section
        await h.complete()
        await h.send('SpeechReceived',text='Мишка, повтори меню.')
        assert h.state.active_audio_id==menu
    finally:await h.close()
