
from types import SimpleNamespace
import asyncio
import json
import pytest

from app.foundation.application import EXHIBITION_MENU_PHASE_TIMINGS_MS
from app.foundation.canonical_services import BUTTON_ELEMENTS
from app.foundation.domain import Event
from app.foundation.lighting import FakeLightingOutput
from app.foundation.stand import UARTLEDController
from app.foundation.scene_menus import SCENE_AUDIO, SCENE_SECTION_AUDIO, SECTION_TEXTS
from app.foundation.public_menu_audio import menu_parts, enable_public_menu_audio_cache
from app.foundation.s2s import MockSpeechRecognizer
from test_game_audio_reminder_race import SPEECH, SILENCE
from test_contextual_game_flow import Harness as Dialogue
from test_profile_onboarding import Harness, card
from test_root_menu_profile_routing import menu
from test_scene_menu_runtime import Harness as Scene
from test_dialogue_json_contract import engine, context, wire

DEST = {1: "game_menu", 2: "fixed_story_menu", 3: "personal_story_theme",
        4: "support_menu", 5: "wellbeing_check", 6: "bear_dialogue", 7: "schedule_weather"}


async def press(h, n):
    h.clock[0] += .9
    await h.send('ButtonPressed', {'button_id': n})
    await h.send('ButtonReleased', {'button_id': n})


@pytest.mark.asyncio
@pytest.mark.parametrize('rfid', [False, True])
@pytest.mark.parametrize('button,scene', DEST.items())
async def test_button_tree(rfid, button, scene):
    h = Harness(card() if rfid else None)
    try:
        await menu(h, rfid)
        assert h.state.root_menu_heard
        await press(h, button)
        assert h.state.mode == scene
        if scene not in SCENE_AUDIO:
            return
        descriptor = h.state.scene_menu_descriptor
        title = SCENE_SECTION_AUDIO[scene]
        assert descriptor['spoken_text'].startswith(SECTION_TEXTS[title] + ' ')
        assert h.state.active_audio_id == SCENE_AUDIO[scene]
        old = h.callback()
        if rfid:
            await h.complete()
        await press(h, 7)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'SECTION_ROOT'
        await h.complete()
        assert not h.state.active_audio_id
        await press(h, button)
        assert h.state.mode == scene and h.state.active_audio_id == title
        owner = h.callback()
        await h.send("AudioCompleted", old)
        assert h.callback() == owner
        await h.complete()
        assert not h.state.active_audio_id
        await h.send("HandsetPlaced")
        assert h.boundary.session_id not in h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,scene', [(i,m) for i,m in DEST.items() if m in SCENE_AUDIO])
async def test_played_segments_have_exact_lights_and_stale_cues_are_inert(button, scene):
    h = Scene()
    output = FakeLightingOutput()
    h.app.led = UARTLEDController(None, output=output, background_scheduler=False)
    h.app.audio.menu_cues_supported = h.app.audio.private_pcm_stream_supported = True
    played = []
    h.app.audio.play_pcm_stream_owned = lambda handle, stream, on_cue: played.append((handle,stream,on_cue))
    enable_public_menu_audio_cache(h.app)
    try:
        await h.button(button)
        await h.release(button)
        assert h.state.mode == scene and len(played) == 1
        page = h.app.canonical_runtime._menu_page(h.state)
        marks = menu_parts(page, page.spoken_text)
        assert marks[0][1] == () and marks[0][0].startswith(SECTION_TEXTS[SCENE_SECTION_AUDIO[scene]])
        assert [buttons[0] for _, buttons in marks[1:]] == list(page.buttons)
        assert ' '.join(t for t,_ in marks) == page.spoken_text
        assert h.render.texts == [t for t,_ in marks]
        handle, stream, cue = played[0]
        chunks = [item async for item in stream]
        assert [buttons for _,buttons in chunks] == [buttons for _,buttons in marks]
        for audio, buttons in chunks:
            assert audio.samples
            cue(buttons)
            assert {int(i) for i,v in output.snapshot().items() if v} == {
                e for b in buttons if b != 7 for e in BUTTON_ELEMENTS[b]}  # Printed Back has no narration flash.
        await h.complete()
        assert h.state.active_audio_id == 'PHRASE_009'
        frame = output.snapshot()
        cue((1,))
        assert output.snapshot() == frame
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('question,answer', [
    ('Мы друзья?', 'Да, мне нравится дружить с тобой!'),
    ('они друзья', 'Ты спрашиваешь, друзья ли мы с тобой?'),
    ('Почему?', 'Ты про то, почему идёт дождь?'),
    ('Я Саша', 'Мне приятно с тобой познакомиться!'),
    ('Покажи, как рычит мишка', 'Вот так я рычу. Попробуешь?'),
    ('У меня получилось!', 'Ты справился! Покажешь как?'),
    ('Мне грустно', 'Я рядом. Хочешь рассказать?'),
    ('Она там', 'Ты спрашиваешь, где она?'),
])
async def test_real_audio_route_with_synthetic_recognizer(question, answer):
    h = Dialogue('<say>'+answer+'</say>', band='1-3')
    try:
        app = h.app
        app.s2s_audio.recognizer = MockSpeechRecognizer(question, .99)
        await h.send('ButtonReleased', {'button_id': 6})
        h.seq += 1
        result = await app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq, wait_for_turn=True)
        assert h.model.calls, result['reason']
        assert h.model.calls[-1][-1]['content'] == question
        assert h.state.mode == 'bear_dialogue'
        assert app.conversation_contexts[h.state.session_id].history[-1][1] == answer
    finally:
        await h.app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('band,age,marker,answer', [
    ('1-3', 2, 'Малыш.', 'Капли падают из тучки. Слышишь стук?'),
    ('4-5', 5, 'Дошкольник.', 'В туче капли собираются вместе и тяжелеют. Тогда они падают дождём.'),
    ('6-7', 7, 'Старший дошкольник.', 'В облаке крошечные капли соединяются и становятся тяжелее. Когда воздух уже не удерживает их, начинается дождь.'),
])
async def test_same_name_and_question_real_json_contract(monkeypatch,band,age,marker,answer):
    from dataclasses import replace
    requests = wire(monkeypatch, json.dumps(dict(type='say', text=answer),ensure_ascii=False))
    e, ctx = engine(), context(band=band)
    ctx.profile = replace(ctx.profile, age=age, display_name='Саша')
    result = await e.run_text_turn('Почему идёт дождь?', ctx)
    assert ' '.join(result.chunks)==answer
    assert marker in requests[0]['messages'][0]['content']
    assert e.playback.played


@pytest.mark.asyncio
@pytest.mark.parametrize('question,bad,good', [
    ('Они друзья', 'Ого, расскажи о них.', 'Ты спрашиваешь, друзья ли мы с тобой?'),
    ('Мы друзья?', 'Ты прав, ты прав.', 'Да, я рад нашей дружбе!'),
    ('Почему?', 'Да, Саша.', 'Ты спрашиваешь про дождь?'),
])
async def test_empty_or_ungrounded_response_never_spoken(monkeypatch,question,bad,good):
    from dataclasses import replace
    answers=iter([bad,good])
    calls=wire(monkeypatch,lambda _:json.dumps(dict(type='say',text=next(answers)),ensure_ascii=False))
    e,ctx=engine(),context()
    ctx.profile=replace(ctx.profile,display_name='Саша')
    result=await e.run_text_turn(question,ctx)
    assert result.chunks==(good,) and not result.actions and len(calls)==2
    assert ctx.history==[(question,good)]



@pytest.mark.asyncio
async def test_recorded_root_light_clock_starts_after_title(monkeypatch):
    from test_clinical_welcome_entry import Entry
    from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
    import app.foundation.application as application
    h = Entry()
    try:
        owner = await h.welcome('physical_up')
        await h.send('AudioCompleted', {**owner, 'response_id':owner['content_id']})
        title = h.app._active_audio[h.sid]
        assert title['content_id'] == 'SECTION_ROOT' and not h.app._menu_tutorial_tasks
        await h.send('AudioCompleted', {**title, 'response_id':'SECTION_ROOT'})
        listing = h.app._active_audio[h.sid]
        assert listing['content_id'] == 'PHRASE_008'
        start, frames = h.clock, []
        real_set = h.app.led.set_elements
        def record(commands):
            real_set(commands)
            frames.append((round((h.clock-start)*1000), {int(i) for i,v in h.lighting.snapshot().items() if v}))
        async def advance(delay):
            h.clock += delay
        h.app._cancel_audio_timeout(h.sid)
        await asyncio.sleep(0)
        with monkeypatch.context() as patch:
            patch.setattr(application, "asyncio", SimpleNamespace(sleep=advance,create_task=asyncio.create_task,
                                                                  current_task=asyncio.current_task))
            patch.setattr(h.app.led, "set_elements", record)
            h.app.background_scheduler = True
            h.app._schedule_menu_tutorial_steps(h.sid, listing["token"], 18406)
            await h.app._menu_tutorial_tasks[h.sid]
            h.app.background_scheduler = False
        assert len(frames) == 14
        for (b, phase, ms), (observed, lights) in zip(EXHIBITION_MENU_PHASE_TIMINGS_MS,frames):
            expected = {e for k in range(1,b) for e in BUTTON_ELEMENTS[k]}
            expected.update(BUTTON_ELEMENTS[b] if phase=="full" else [BUTTON_DIGIT_ELEMENTS[b][1]])
            assert ms == observed and lights == expected
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_native_stream_and_cache_keep_identical_marks():
    from test_owned_menu_native_stream import setup, request_menu, close
    h,native,cache,sink = setup()
    streams = []
    h.app.audio.menu_cues_supported = True
    h.app.audio.play_pcm_stream_owned = lambda handle,stream,on_cue: streams.append((stream,on_cue))
    native.release.set()
    try:
        await request_menu(h)
        page = h.app.canonical_runtime._menu_page(h.state)
        parts = menu_parts(page, page.spoken_text)
        stream, cue = streams.pop()
        first = [buttons async for _,buttons in stream]
        assert first == [v for _,c in parts for v in (c,())]
        assert cache.snapshot()['entries'] == 1
        await h.complete()
        calls = list(native.calls)
        await request_menu(h)
        stream, cue = streams.pop()
        assert [buttons async for _,buttons in stream] == [c for _,c in parts]
        assert native.calls == calls
    finally:
        await close(h,native,sink)


@pytest.mark.parametrize('age,band,limit', [(1,'1-3',8),(2,'1-3',8),(3,'1-3',8),(4,'3-5',18),
                                           (5,'3-5',18),(6,'5-7',30),(7,'5-7',30)])
def test_profile_age_boundaries(age,band,limit):
    from app.foundation.age_policy import age_details, POLICIES
    details=age_details({'age_years':age,'age_source':'data14_age_years'})
    assert details['age_band']==band and POLICIES[band].max_words==limit


@pytest.mark.asyncio
async def test_conversation_exit_is_respected(monkeypatch):
    wire(monkeypatch, json.dumps(dict(type='say_return', text='До встречи!',target='root_menu'),ensure_ascii=False))
    e = engine()
    result = await e.run_text_turn('Давай закончим разговор',context())
    assert result.chunks == ('До встречи!',)
    assert [a.value for a in result.actions] == ['return_to_scenario']
