"""Real child onboarding and native-shaped speech ingress; synthetic providers."""
import pytest
from test_story_topic_entry import topic_entry
from test_onboarding_voice_slots import speech

@pytest.mark.asyncio
@pytest.mark.parametrize('word',['Назад','Отмена'])
async def test_individual_story_topic_accepts_current_voice_back_like_arrow(topic_entry,word):
    entry=topic_entry;h=entry.h
    assert h.state.mode=='personal_story_theme' and h.state.substate=='individual_story_topic'
    assert h.state.audio_open and not h.state.active_audio_id
    outcome=await speech(h,'recognized_pcm',word)
    assert outcome['reason']=='scene_menu_back_by_voice'
    assert h.state.mode=='root_menu' and h.state.substate!='individual_story_topic'
    assert not entry.captured and not entry.catalogue_calls
    assert h.state.active_audio_id!='PERSONAL_STORY_TOPIC'

@pytest.mark.asyncio
@pytest.mark.parametrize('prior_miss',[False,True])
async def test_repeat_menu_leaves_individual_topic_question(topic_entry,prior_miss):
    entry=topic_entry;h=entry.h
    page=h.state.scene_menu_descriptor
    old=None
    if prior_miss:
        assert (await speech(h,'recognized_pcm','Не знаю'))['reason']=='personal_story_topic_requested'
        old=dict(h.app._active_audio[h.sid])
        assert h.state.voice_retry_count==1
        assert (await h.complete())['reason']=='personal_story_topic_ready'
    r=await speech(h,'recognized_pcm','Повтори меню')
    assert r['reason']=='scene_menu_repeat_yes'
    assert h.state.mode=='personal_story_theme' and h.state.scene_menu_phase=='narrating'
    assert h.state.scene_menu_descriptor==page and h.state.active_audio_id=='MENU_STORY_THEMES'
    assert (await h.complete())['reason']=='scene_menu_finished'
    assert h.state.scene_menu_phase=='ready' and h.state.active_audio_id is None
    if old:
        await h.send('AudioCompleted',{**old,'response_id':'PERSONAL_STORY_TOPIC'})
        assert h.state.scene_menu_phase=='ready' and h.state.active_audio_id is None
    assert h.state.voice_retry_count==0
    outcome=await speech(h,'recognized_pcm','Мишка, не знаю')
    assert outcome['reason']=='scene_menu_choice_clarification'
    assert h.state.active_audio_id=='CATALOGUE_CLARIFY'
    assert h.state.substate!='individual_story_topic'
    assert not entry.captured and not entry.catalogue_calls
    # The explicitly chosen own-story route is immediately available again.
    assert (await h.button(6))['reason']=='personal_story_topic_requested'
    await h.release(6)
    assert h.state.substate=='individual_story_topic' and h.state.voice_retry_count==0
