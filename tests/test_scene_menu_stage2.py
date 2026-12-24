import pytest
from test_scene_menu_runtime import Harness
from test_demo_story_offline_contract import UnavailableModels, TrustedValidation
from app.foundation.demo_story_catalog import load_catalog


def capable(h):
    unavailable = UnavailableModels()
    h.app.bounded_s2s.llm = unavailable
    h.app.bounded_s2s.response_validator = TrustedValidation(unavailable)
    return unavailable

@pytest.mark.asyncio
@pytest.mark.parametrize('index',range(5))
@pytest.mark.parametrize('band',['1-3','3-5','5-7'])
async def test_actual_all_five_authored_stories_use_current_age_text_without_models(index, band):
    h=Harness(band);unavailable=capable(h)
    try:
        await h.button(3);await h.release(3)
        assert h.state.scene_menu_phase=='narrating'
        page=h.state.scene_menu_descriptor
        assert page['buttons']==[1,2,3,4,5,7] and len(page['items'])==5
        selected=page['items'][index]
        assert selected['slot']==index+1
        public=next(entry for entry in load_catalog() if entry['id']==selected['id'])
        entry=h.state.personal_story_selection[index]
        assert entry['id']==selected['id'] and entry['title']==public['title']
        assert entry['text']==public['young_text' if band=='1-3' else 'text']
        result=await h.button(index+1)
        assert result['reason']=='personal_story_ready'
        assert h.state.mode=='personal_story_playing'
        assert h.played[-1].response_id=='PERSONAL_STORY'
        validator=h.app.bounded_s2s.response_validator
        assert validator.trusted_decisions and all(d.allowed for d in validator.trusted_decisions)
        assert not unavailable.calls
    finally:await h.close()

@pytest.mark.asyncio
async def test_unavailable_story_shows_no_theme_choices_and_never_calls_generation():
    h=Harness();unavailable=capable(h)
    # Local authored playback still needs the real private PCM output contract.
    h.app.audio.private_pcm_supported=False
    try:
        await h.button(3);await h.release(3)
        assert h.state.scene_menu_descriptor['items']==[]
        assert h.state.scene_menu_descriptor['buttons']==[7]
        await h.button(1);await h.release(1);await h.button(1)
        assert h.state.mode=='personal_story_theme'
        assert not h.app._personal_stories
        assert not h.app._personal_story_jobs and not unavailable.calls
    finally:await h.close()

@pytest.mark.asyncio
async def test_theme_repeat_no_is_not_interpreted_as_story_theme():
    h=Harness();unavailable=capable(h)
    try:
        await h.button(3);await h.release(3);await h.complete();await h.complete()
        assert h.state.scene_menu_phase=='repeat_listen'
        await h.send('SpeechReceived',text='Нет')
        assert h.state.scene_menu_answers['personal_story_theme']=='no'
        assert h.state.mode=='personal_story_theme'
        assert h.state.scene_menu_phase=='ready'
        assert not h.app._personal_stories and not unavailable.calls
    finally:await h.close()

def assert_fixed_day_page(h):
    page=h.state.scene_menu_descriptor
    assert page['scene']=='schedule_weather' and page['page']==0 and page['page_count']==1
    assert page['items']==[{'slot':1,'id':'schedule','title':'Расписание'},
                           {'slot':2,'id':'date','title':'Дата'},
                           {'slot':3,'id':'weather','title':'Погода'}]
    assert page['buttons']==[1,2,3,7]
    assert all(f'button_{i}' in h.state.expected_inputs for i in (1,2,3,7))
    assert 'button_6' not in h.state.expected_inputs
    assert 'Один — Расписание. Два — Дата. Три — Погода.' in page['spoken_text']
    assert 'следующие варианты' not in page['spoken_text']
    return page


@pytest.mark.asyncio
async def test_day_menu_keeps_real_slots_without_provider_and_does_not_read_on_reentry():
    from app.foundation.schedule_weather import ProductionScheduleWeatherService
    h=Harness();h.app.schedule_weather=ProductionScheduleWeatherService(None)
    try:
        await h.button(7);await h.release(7)
        page=assert_fixed_day_page(h)
        assert h.played[-1].response_id=='MENU_DAY'
        assert h.render.texts[-1]==page['spoken_text']
        # Missing schedule or weather data is an answer to the advertised
        # action, not an excuse to move date into the first key.
        await h.button(1);await h.release(1)
        assert h.played[-1].response_id=='TYPED_SCHEDULE'
        assert h.render.texts[-1]=='Пока не могу сказать, что у тебя по расписанию.'
        await h.complete()
        await h.button(3);await h.release(3)
        assert h.state.active_audio_id=='PHRASE_100'
        assert not any(x.response_id=='TYPED_WEATHER' for x in h.played)
        await h.complete()
        await h.button(2);await h.release(2)
        assert h.played[-1].response_id=='TYPED_DATE'
        assert h.render.texts[-1].startswith('Сегодня')
        await h.complete()
        assert assert_fixed_day_page(h)==page
        await h.button(7);await h.release(7)
        h.state.root_menu_back_guard_until=None
        await h.button(7);await h.release(7)
        assert h.state.mode=='schedule_weather'
        assert h.state.scene_menu_phase=='orienting' and h.state.active_audio_id=='SECTION_DAY'
        await h.complete()
        assert h.state.scene_menu_phase=='ready' and h.state.active_audio_id is None
        assert [x.response_id for x in h.played].count('MENU_DAY')==1
        # An explicit repeat still says the same numbered map.
        await h.narrate()
        assert h.state.active_audio_id=='MENU_DAY' and h.render.texts[-1]==page['spoken_text']
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('band',['1-3','4-5','6-7'])
async def test_day_keeps_one_page_at_every_age_and_numeric_voice_failure_is_honest(band):
    from app.foundation.schedule_weather import ProductionScheduleWeatherService,YandexWeatherProvider
    h=Harness(band)
    provider=YandexWeatherProvider('synthetic-key',55.,37.)
    calls=[]
    async def offline(*args,**kwargs):
        calls.append('weather')
        raise RuntimeError('synthetic outage')
    provider.current=offline
    h.app.schedule_weather=ProductionScheduleWeatherService(provider)
    try:
        await h.button(7);await h.release(7)
        page=assert_fixed_day_page(h)
        assert h.render.texts[-1]==page['spoken_text']
        assert not calls
        await h.complete();await h.complete();await h.send('SpeechReceived',text='Нет')
        assert h.state.scene_menu_phase=='ready'
        result=await h.button(6);await h.release(6)
        assert result['reason']=='scene_menu_no_next_page'
        assert h.state.active_audio_id is None and not calls
        assert assert_fixed_day_page(h)==page
        result=await h.button(3);await h.release(3)
        assert h.state.mode=='schedule_weather'
        assert calls==['weather']
        assert h.app._active_audio[h.sid]['content_id']=='PHRASE_100'
        assert 'synthetic outage' not in repr(result)
        await h.complete()
        result=await h.send('SpeechReceived',text='Какая сейчас погода?')
        assert calls==['weather','weather']
        assert h.state.active_audio_id=='PHRASE_100'
        assert not any(x.response_id=='TYPED_WEATHER' for x in h.played)
        assert 'synthetic outage' not in repr(result)
        await h.complete()
        assert assert_fixed_day_page(h)==page
        await h.button(2);await h.release(2)
        assert h.state.active_audio_id=='TYPED_DATE' and calls==['weather','weather']
    finally:await h.close()


@pytest.mark.asyncio
async def test_capability_disappearing_never_remaps_old_slot_to_different_action():
    from app.foundation.schedule_weather import ProductionScheduleWeatherService,YandexWeatherProvider
    h=Harness('1-3')
    provider=YandexWeatherProvider('synthetic',55.,37.)
    calls=[]
    async def forbidden(*args,**kwargs):
        calls.append('unexpected')
        raise AssertionError('removed provider must never be reached')
    provider.current=forbidden
    service=ProductionScheduleWeatherService(provider)
    h.app.schedule_weather=service
    try:
        await h.button(7);await h.release(7)
        page=assert_fixed_day_page(h)
        original=dict(h.app._active_audio[h.sid])
        assert not calls and original['content_id']=='MENU_DAY'
        service.weather_provider=None
        await h.button(3);await h.release(3)
        assert not any(x.response_id in {'TYPED_DATE','TYPED_WEATHER'} for x in h.played)
        assert h.state.mode=='schedule_weather' and h.state.active_audio_id=='PHRASE_100'
        assert h.state.scene_menu_descriptor==page and not h.state.scene_menu_refresh_required
        current=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**original,'response_id':original['content_id']})
        assert h.app._active_audio[h.sid]==current
        assert h.state.active_audio_id=='PHRASE_100' and not calls
        await h.complete()
        assert assert_fixed_day_page(h)==page
        await h.button(2);await h.release(2)
        assert h.state.active_audio_id=='TYPED_DATE' and not calls
    finally:await h.close()
