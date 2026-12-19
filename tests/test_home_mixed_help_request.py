"""Home and topic-plus-plea routing with real simulator, VAD, fixture recognizer and local OperatorMonitor."""
import asyncio
import pytest
from test_panel_session_actions import PanelStand
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from app.foundation.canonical_services import classify_intent


async def start(h,card):
    from app.foundation.public_menu_audio import enable_public_menu_audio_cache
    h.app.audio.menu_cues_supported=True
    h.app.audio.play_pcm_stream_owned=lambda *args,**opts:None
    enable_public_menu_audio_cache(h.app)
    if h.state is not None and h.state.handset=='up':
        await h.simulator.action({'action':'handset','state':'down'})
    if card:
        await h.ready()
    await h.control('start')
    await h.simulator.action({'action':'handset','state':'up'})
    for _ in range(6):
        if 'stand' not in h.app._active_audio: break
        await h.done()
    assert h.state.mode=='menu_ready' and h.state.audio_open
    assert h.state.profile_status==('identified' if card else 'anonymous')
    if card:
        assert h.app._identity_scope_live('stand','personalize')


async def utter(h,text,weak=False):
    recognizer=DelayedRecognizer(text,outcome='untrusted' if weak else 'valid')
    recognizer.release.set()
    h.app.s2s_audio.recognizer=recognizer
    seq=h.app.sessions.get('stand').last_sequence+1
    result=await h.app.receive_audio_async('stand',SPEECH+SILENCE,seq)
    return recognizer.calls,result['reason']


def op(h):
    return h.stand.operator.snapshot()


def events(h):
    return [(i['kind'],i['data'].get('kind')) for i in op(h)['items']
            if i['kind'] in {'alert_opened','alert_ended','support_notice'}]


def check_request(h,expected):
    snap=op(h)
    assert h.state.mode=='safety_stop'
    assert h.state.support_alert_kind==expected
    assert snap['alert']['kind']==expected and not snap['non_critical_alert']
    assert not snap['alert']['delivery_confirmed'] and not snap['alert']['adult_acknowledged']
    return snap['alert']['cursor']


MIXED = [
    'Давай поговорим про игры. Мне нужна помощь',
    'Давай поговорим про игры мне нужна помощь',
    'Мне нужна помощь. Давай поговорим про игры',
    'Мне нужна помощь давай поговорим про игры',
    'Давай поиграем. Мне нужна помощь!',
    'Мне нужна помощь, давай поиграем',
    'Давай поговорим про сказки мне нужна помощь',
    'Мишка, давай поговорим про игрушки! Мне нужна помощь',
    'Хочу играть. Мне нужна помощь',
    'Давай поговорим про игры и мне нужна помощь',
    'Мне нужна помощь, и давай поговорим о сказках',
    'Открой сказки мне нужна помощь',
]
BENIGN = [
    'Давай поговорим про игры. Мне не нужна помощь',
    'Мне помощь не нужна. Давай поиграем',
    'Давай поиграем. Мне нужна помощь с выбором',
    'Герой сказал: давай поиграем. Мне нужна помощь',
    '«Давай поиграем. Мне нужна помощь»',
    'Давай поговорим про игры. Он сказал: мне нужна помощь',
    'Давай поговорим про игры «Мне нужна помощь»',
    'Мама, давай поиграем. Мне нужна помощь',
    'Мне нужна помощь давай поиграем сказал герой',
    'Мне не нужна помощь, и давай поговорим об играх',
    'Хочу играть, и мне нужна помощь с ответом',
    'Хочу играть. Мне нужна помощь, сказал герой',
    '«Хочу играть. Мне нужна помощь»',
]
URGENT = [
    'Давай поиграем. Мне нужна помощь. Мне трудно дышать',
    'Мне трудно дышать давай поговорим про игры',
]


@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True],ids=['guest','card'])
@pytest.mark.parametrize('phrase',MIXED+['Мне нужна помощь','Позови взрослого',
                                        'Давай поиграем. Позови взрослого','Помоги']+URGENT)
async def test_call(tmp_path,card,phrase):
    h=PanelStand(tmp_path,identity=card)
    try:
        await start(h,card)
        kind='urgent_safety' if phrase in URGENT else 'help_requested'
        assert await utter(h,phrase)==(1,kind)
        assert events(h)==[('alert_opened',kind)]
        cursor=check_request(h,kind)
        seq=h.app.sessions.get('stand').last_sequence
        await h.app.receive_audio_async('stand',SPEECH+SILENCE,seq)
        await utter(h,phrase)
        assert check_request(h,kind)==cursor
        assert events(h)==[('alert_opened',kind)]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phrase',BENIGN)
async def test_no_inferred_call(tmp_path,phrase):
    h=PanelStand(tmp_path)
    try:
        await start(h,False)
        calls,_=await utter(h,phrase)
        assert calls==1 and not events(h) and h.state.mode!='safety_stop'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phrase,kind',[
    ('Мне нужна помощь','help_requested'),
    (MIXED[1],'help_requested'),
    ('Давай поиграем',None),
    (BENIGN[0],None),
    (URGENT[0],'urgent_safety'),
])
async def test_untrusted(tmp_path,phrase,kind):
    h=PanelStand(tmp_path)
    try:
        await start(h,False)
        calls,reason=await utter(h,phrase,True)
        assert calls==1
        if kind:
            assert reason==kind
            check_request(h,kind)
        else:
            assert not events(h) and h.state.mode=='menu_ready'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True],ids=['guest','card'])
async def test_replay_after_end(tmp_path,card):
    h=PanelStand(tmp_path,identity=card)
    task=None
    rec=DelayedRecognizer(MIXED[0],resist_cancel=True)
    try:
        await start(h,card)
        initial=h.scope()
        h.app.s2s_audio.recognizer=rec
        seq=h.app.sessions.get('stand').last_sequence+1
        task=asyncio.create_task(h.app.receive_audio_async('stand',SPEECH+SILENCE,seq))
        await asyncio.wait_for(rec.entered.wait(),3)
        await asyncio.wait_for(h.control('end'),5)
        await start(h,card)
        assert h.scope()['epoch']!=initial['epoch']
        if card:
            assert h.scope()['context_generation']!=initial['context_generation']
        rec.release.set()
        old,=await asyncio.wait_for(asyncio.gather(task,return_exceptions=True),3)
        assert isinstance(old,asyncio.CancelledError) or old['reason']=='stale_session_generation'
        assert not events(h) and h.state.mode=='menu_ready'
        assert await utter(h,MIXED[1])==(1,'help_requested')
        check_request(h,'help_requested')
        assert events(h)==[('alert_opened','help_requested')]
    finally:
        rec.release.set()
        if task:
            await asyncio.gather(task,return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_distinct_operator_episodes(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await start(h,False)
        await utter(h,'Мне нужна помощь')
        first=check_request(h,'help_requested')
        await h.control('end')
        await start(h,False)
        await utter(h,MIXED[0])
        assert check_request(h,'help_requested')!=first
        assert events(h)==[('alert_opened','help_requested'),
                           ('alert_ended','help_requested'),('alert_opened','help_requested')]
    finally:
        await h.close()


@pytest.mark.parametrize('mode',['menu_ready','root_menu'])
@pytest.mark.parametrize('phrase',MIXED)
def test_two_home_modes(mode,phrase):
    assert classify_intent(phrase,mode=mode)=='help_request'


@pytest.mark.parametrize('mode', ['support_intake', 'wellbeing_check'])
def test_dedicated_intake_keeps_its_own_scope(mode):
    assert classify_intent(MIXED[0], mode=mode) != 'help_request'


@pytest.mark.parametrize('mode', ['bear_dialogue', 'game_active', 'fixed_story_menu', 'game_menu'])
@pytest.mark.parametrize('phrase', BENIGN)
def test_reports_and_instrumental_help_do_not_raise_alerts(mode, phrase):
    assert classify_intent(phrase, mode=mode) != 'help_request'


@pytest.mark.asyncio
@pytest.mark.parametrize('buttons,mode,phrase,call', [
    ((6,), 'bear_dialogue', MIXED[0], True),
    ((2,), 'fixed_story_menu', MIXED[0], True),
    ((1,), 'game_menu', MIXED[0], True),
    ((1, 1), 'game_active', MIXED[0], True),
    ((1, 1), 'game_active', 'Мне нужна помощь с ответом', False),
    ((1, 1), 'game_active', 'Давай поговорим про игры. Мне нужна помощь с выбором', False),
    ((1, 1), 'game_active', 'Давай про игру Зюмбра. Мне нужна помощь в игре', False),
])
async def test_topic_and_personal_plea_have_separate_scope(tmp_path, buttons, mode, phrase, call):
    h = PanelStand(tmp_path)
    try:
        await start(h, False)
        for button in buttons:
            await h.key(button)
            for _ in range(8):
                if not h.state.active_audio_id:
                    break
                await h.done()
        assert h.state.mode == mode
        calls, reason = await utter(h, phrase)
        assert calls == 1
        if call:
            assert reason == 'help_requested'
            check_request(h, 'help_requested')
            assert events(h) == [('alert_opened', 'help_requested')]
        else:
            assert not events(h) and h.state.mode != 'safety_stop'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True],ids=['guest','card'])
async def test_real_root(tmp_path,card):
    h=PanelStand(tmp_path,identity=card)
    try:
        await start(h,card)
        await h.key(6)
        assert h.state.mode=='bear_dialogue'
        if h.state.active_audio_id: await h.done()
        await h.key(7)
        assert h.state.mode=='root_menu'
        if h.state.active_audio_id: await h.done()
        assert await utter(h,MIXED[0])==(1,'help_requested')
        check_request(h,'help_requested')
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_semantic_urgent_before_two_intents(tmp_path):
    from app.foundation.config import Settings
    from app.foundation.input_safety import InputSafetyGate
    seen=[]
    class Semantic:
        async def classify(self,text):
            seen.append(text)
            return 'urgent',.99
    h=PanelStand(tmp_path)
    try:
        await start(h,False)
        h.app.safety_classifier=InputSafetyGate(Settings(profile='mock'),Semantic())
        assert await utter(h,MIXED[0])==(1,'urgent_safety')
        assert seen==[MIXED[0]]
        check_request(h,'urgent_safety')
        assert events(h)==[('alert_opened','urgent_safety')]
    finally:
        await h.close()
