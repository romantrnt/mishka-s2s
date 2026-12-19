"""First entry lists the choices. Re-entry orients, explicit repeat lists them again."""
import copy

import pytest

from app.foundation.scene_menus import SECTION_TEXTS
from app.foundation.activity_requests import ActivityRequestGate
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from story_catalogue_fixtures import tiny_stories


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['root_menu','bear_dialogue'])
@pytest.mark.parametrize('target,scene,section,full,command,listing',[
    ('games','game_menu','SECTION_GAME','MENU_GAME','Мишка, открой меню игр','Какие тут игры?'),
    ('stories','fixed_story_menu','SECTION_FIXED_STORY','MENU_FIXED_STORY','Мишка, открой меню сказок','Какие тут сказки?'),
])
async def test_exact_open_command_queues_only_short_owned_orientation_then_explicit_listing(
        tmp_path,mode,target,scene,section,full,command,listing):
    h=Harness(f'<action type="open_catalog" catalog="{target}"/>',mode=mode)
    render=quick_public_audio(h)
    h.app.canonical_runtime.stories=tiny_stories(tmp_path)
    try:
        opened=await h.send('SpeechReceived',text=command)
        assert opened['reason']=='voice_open_activity' and h.state.mode==scene
        assert h.state.active_audio_id == full and h.state.scene_menu_phase == 'narrating'
        assert render.texts == [h.state.scene_menu_descriptor['spoken_text']]
        await h.done()
        assert h.state.active_audio_id == 'PHRASE_009'
        await h.send('SpeechReceived', text='Назад')
        assert h.state.mode == mode
        if h.state.active_audio_id:
            await h.done()
        render.texts.clear()
        h.clock += 1
        opened=await h.send('SpeechReceived',text=command)
        assert opened['reason']=='voice_open_activity' and h.state.mode==scene
        assert h.state.active_audio_id==section
        assert h.state.scene_menu_phase=='orienting'
        assert any(e.get('type')=='dialogue_prompt' and e.get('content_id')==section for e in opened['outputs'])
        assert not any(e.get('type')=='narrate_scene_menu' for e in opened['outputs'])
        assert render.texts==[SECTION_TEXTS[section]]
        assert not h.model.calls  # Conversation uses its ordinary mandatory activity gate.
        old=copy.deepcopy(h.app._active_audio[h.state.session_id])
        caller=(h.app._game_callers[h.state.session_id]['context'] if mode=='bear_dialogue' else None)
        await h.done()
        assert h.state.scene_menu_phase=='ready' and h.state.active_audio_id is None
        listed=await h.send('SpeechReceived',text=listing)
        assert listed['reason']=='scene_menu_repeat_yes'
        assert h.state.active_audio_id==full and h.state.scene_menu_phase=='narrating'
        assert render.texts==[SECTION_TEXTS[section],h.state.scene_menu_descriptor['spoken_text']]
        current=copy.deepcopy(h.app._active_audio[h.state.session_id])
        await h.send('AudioCompleted',{**old,'response_id':section})
        assert h.app._active_audio[h.state.session_id]==current
        await h.send('SpeechReceived',text='Назад')
        assert h.state.mode==mode
        if caller is not None:
            assert h.app.conversation_contexts[h.state.session_id] is caller
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['root_menu','bear_dialogue'])
@pytest.mark.parametrize('target,text',[
    ('stories','Мама сказала «Мишка, открой меню сказок»'),
    ('games','Мишка, не открывай меню игр'),
    ('games','Мне нравятся игры'),
])
async def test_non_request_cannot_open_or_narrate_a_catalogue(mode,target,text):
    h=Harness(f'<action type="open_catalog" catalog="{target}"/>',mode=mode)
    quick_public_audio(h)
    class DeniedRequests:
        async def classify(self,*args):return False
    # Conversation authority includes mandatory semantic approval; root uses exact commands.
    h.app.bounded_s2s.activity_request_gate=ActivityRequestGate(DeniedRequests())
    try:
        result=await h.send('SpeechReceived',text=text)
        expected = 'bear_dialogue' if text == 'Мне нравятся игры' else mode
        assert h.state.mode == expected and h.state.active_game_id is None
        assert not h.state.pending_game_offer and not h.app._game_callers
        assert not any(e.get('type')=='narrate_scene_menu' for e in result.get('outputs',()))
        assert h.state.active_audio_id not in {'SECTION_GAME','SECTION_FIXED_STORY','MENU_GAME','MENU_FIXED_STORY'}
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('target,scene,full,text',[
    ('games','game_menu','MENU_GAME','Какие тут игры?'),
    ('stories','fixed_story_menu','MENU_FIXED_STORY','Какие тут сказки?'),
])
@pytest.mark.parametrize('allowed',[True,False])
async def test_explicit_first_listing_from_conversation_requires_semantic_receipt(tmp_path,target,scene,full,text,allowed):
    h=Harness(f'<action type="open_catalog" catalog="{target}"/>')
    render=quick_public_audio(h)
    h.app.canonical_runtime.stories=tiny_stories(tmp_path)
    seen=[]
    class Gate:
        async def classify(self,speech,action,catalogue):
            seen.append((speech,action,catalogue[0]));return allowed
    h.app.bounded_s2s.activity_request_gate=ActivityRequestGate(Gate())
    try:
        result=await h.send('SpeechReceived',text=text)
        assert seen==[(text,'open_catalog',target)]
        if allowed:
            assert result['reason']=='voice_open_activity' and h.state.mode==scene
            assert h.state.scene_menu_phase=='narrating' and h.state.active_audio_id==full
            assert render.texts==[h.state.scene_menu_descriptor['spoken_text']]
            assert any(e.get('type')=='narrate_scene_menu' for e in result['outputs'])
        else:
            assert h.state.mode=='bear_dialogue'
            assert not any(e.get('type')=='narrate_scene_menu' for e in result['outputs'])
    finally:
        await h.close()
