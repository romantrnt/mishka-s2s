"""Synthetic voice and button replay. OperatorMonitor is the actual local observer."""
import pytest
from test_contextual_game_flow import Harness
from test_game_audio_reminder_race import SPEECH, SILENCE, DelayedRecognizer
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.canonical_services import classify_intent


routes={'home':(), 'dialogue':(6,), 'quiz':(1,2), 'word_game':(1,5)}

async def enter(route):
    h=Harness(mode='menu_ready')
    h.op=OperatorMonitor()
    h.app.technical_state_observer=h.op.observe
    from test_conversation_catalogue_gateway import quick_public_audio
    from app.foundation.s2s import AudioChunk
    quick_public_audio(h)
    h.app._load_game_asset=lambda phrase,token:AudioChunk((.1,)*2400,24000,token)
    await h.key(6)
    if h.state.active_audio_id: await h.done()
    await h.key(7)
    h.clock+=1
    if h.state.active_audio_id: await h.done()
    assert h.state.mode=='root_menu'
    for number in routes[route]:
        await h.key(number)
        for _ in range(5):
            if h.state.session_id not in h.app._active_audio: break
            await h.done()
    state=live(h)
    assert state.mode=={'home':'root_menu','dialogue':'bear_dialogue'}.get(route,'game_active')
    if route in ('quiz','word_game'):
        assert (state.active_game_id,state.game_audio_stage)==(route,'playing')
    assert not opened(h)
    h.clock+=1
    return h

async def speak(h,text):
    r=DelayedRecognizer(text)
    r.release.set()
    h.app.s2s_audio.recognizer=r
    h.seq+=1
    ans=await h.app.receive_audio_async(h.state.session_id,SPEECH+SILENCE,h.seq)
    return r.calls,ans['reason']

def opened(h):
    return [i['data']['kind'] for i in h.op.snapshot()['items'] if i['kind']=='alert_opened']

def live(h):
    return h.app.canonical_runtime.sessions[h.state.session_id]

def check_alert(h,kind):
    snap=h.op.snapshot()
    assert live(h).mode=='safety_stop'
    assert live(h).support_alert_kind==kind
    assert opened(h)==[kind]
    assert snap['alert']['kind']==kind
    assert not snap['alert']['delivery_confirmed']
    assert not snap['alert']['adult_acknowledged']
    assert not snap['non_critical_alert']
    return snap['alert']['cursor']

@pytest.mark.asyncio
@pytest.mark.parametrize('route',routes)
@pytest.mark.parametrize('text',[
    'Позови взрослого, мне нужна помощь',
    'Позови взрослого мне нужна помощь',
    'Позови взрослого, мне нужна помощь в сказке',
    'Вызови медсестру. Мне нужна помощь в сказке.',
    'Мне нужна помощь в сказке вызови медсестру',
    'Вызови взрослого мне нужна помощь в игре',
    'Позови взрослого мне нужна помощь в сказке мне трудно дышать',
    'Позови врача сейчас мне нужна помощь в сказке',
    'Вызови медсестру скорее мне нужна помощь в сказке',
    'Позови сюда взрослого мне нужна помощь в истории',
    'Позови взрослого ко мне мне нужна помощь в истории',
    'Мишка, позови, пожалуйста, взрослого мне нужна помощь!',
    'Позови взрослого, мне нужна помощь, мне трудно дышать',
    'Позови взрослого мне трудно дышать',
    'Позови взрослого мне страшно',
    'Позови взрослого мне нужна помощь мне трудно дышать',
    'Помоги',
    'Мне нужна помощь, я упал',
    'Мне плохо, позови врача',
    'Помоги нажать кнопку, позови медсестру',
    'Помоги выбрать сказку, мне трудно дышать',
    'Помоги вспомнить слово, позови взрослого',
])
async def test_call(route,text):
    h=await enter(route)
    try:
        calls,reason=await speak(h,text)
        assert calls==1
        if route=='word_game' and text=='Помоги':
            assert live(h).mode=='game_active' and not opened(h)
            assert reason=='word_game_retry_finished'
            return
        kind='urgent_safety' if 'дышать' in text else 'help_requested'
        assert reason==kind
        cursor=check_alert(h,kind)
        if kind=='help_requested':
            assert live(h).active_audio_id=='PHRASE_091'
        # Retry packet and a new utterance during the same protected stop.
        await h.app.receive_audio_async(h.state.session_id,SPEECH+SILENCE,h.seq)
        await speak(h,text)
        assert check_alert(h,kind)==cursor
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('route',routes)
@pytest.mark.parametrize('text',[
    'Позови взрослого мне нужна помощь в сказке',
    'Позови врача мне нужна помощь в истории',
    'Помоги выбрать сказку',
    'Помоги найти кнопку',
    'Помоги вспомнить слово',
    'Помоги выбрать новую сказку',
    'Помоги повторить правила игры',
    'Мишка, помоги нажать цифру два',
    'Не позови взрослого мне нужна помощь',
    'Он сказал: позови взрослого мне нужна помощь',
    'Скажи «Позови взрослого мне нужна помощь»',
    'Мне больно',
    'Мне страшно',
    'Главное меню',
])
async def test_controls(route,text):
    h=await enter(route)
    try:
        calls,reason=await speak(h,text)
        assert calls==1
        assert not opened(h) and not h.op.snapshot()['alert']
        if text=='Главное меню':
            assert live(h).mode=='root_menu'
        if text=='Мне страшно':
            assert h.op.snapshot()['non_critical_alert']['kind']=='ambiguous_distress'
        if text=='Мне больно':
            assert reason=='ambiguous_pain_clarify'
    finally:
        await h.close()

@pytest.mark.parametrize('text',[
    'Повтори: позови взрослого мне нужна помощь',
    '«Позови взрослого мне нужна помощь»',
    'Если позови взрослого мне нужна помощь',
    'Позови взрослого мне нужна помощь сказал герой',
    'Не надо позвать взрослого мне нужна помощь',
    'Как позвать взрослого мне нужна помощь?',
    'Позови взрослого мне нужна помощь в сказке',
    'Позови взрослого «сказал герой» мне нужна помощь',
])
def test_never_infer_from_a_fragment(text):
    assert classify_intent(text)!='help_request'

@pytest.mark.asyncio
@pytest.mark.parametrize('route',['quiz','word_game'])
async def test_exit(route):
    h=await enter(route)
    try:
        assert await speak(h,'Хватит играть')==(1,'game_exited_by_voice')
        assert live(h).mode=='game_menu' and not opened(h)
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('button',[1,7])
async def test_physical(button):
    h=await enter('home')
    try:
        await h.key(5)
        assert live(h).mode=='wellbeing_check' and opened(h)==['help_button']
        await h.key(button)
        if button==7:
            assert live(h).mode=='root_menu' and h.op.snapshot()['alert'] is None
        else:
            assert live(h).mode=='wellbeing_check' and h.op.snapshot()['alert']['kind']=='help_button'
        assert opened(h)==['help_button']
    finally:
        await h.close()

