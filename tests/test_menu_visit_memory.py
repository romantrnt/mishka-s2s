"""A visit becomes heard only after its current complete narration."""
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
async def test_both_ingresses_shorten_after_interruption_and_honor_explicit_repeat(voice,button,command,menu,section):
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
        # A late old completion may neither ask for repetition nor mark the visit heard.
        await h.send('AudioCompleted',dict(response_id=old['content_id'],**{k:old[k] for k in ('token','generation','playback_id','playback_lease')}))
        if voice:await h.send('SpeechReceived',text=command)
        else:await h.button(button);await h.release(button)
        assert h.state.active_audio_id==section
        await h.complete()
        assert not h.state.scene_menu_seen
        await h.send('SpeechReceived',text='Повтори меню')
        assert h.state.active_audio_id==menu
        await h.complete()
        await h.button(7);await h.release(7)
        clock[0]+=.7
        if voice:await h.send('SpeechReceived',text=command)
        else:await h.button(button);await h.release(button)
        assert h.state.active_audio_id==section
        await h.complete()
        await h.send('SpeechReceived',text='Мишка, повтори меню.')
        assert h.state.active_audio_id==menu
    finally:await h.close()
