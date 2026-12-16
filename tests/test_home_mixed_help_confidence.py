"""Independent confidence and lifecycle checks through real synthetic PCM ingress."""
import asyncio,json
import pytest
from app.foundation.s2s import STTResult
from test_panel_session_actions import PanelStand
from test_game_audio_reminder_race import DelayedRecognizer,SPEECH,SILENCE
from test_home_mixed_help_request import start,events,op,check_request,MIXED

class ConfidenceRecognizer(DelayedRecognizer):
    def __init__(self,text,confidence):
        super().__init__(text)
        self.confidence=confidence
        self.release.set()
    async def transcribe(self,audio,cancelled):
        result=await super().transcribe(audio,cancelled)
        return STTResult(result.text,self.confidence,result.latency_ms)

async def pcm(h,text,confidence):
    rec=ConfidenceRecognizer(text,confidence)
    h.app.s2s_audio.recognizer=rec
    seq=h.app.sessions.get('stand').last_sequence+1
    result=await h.app.receive_audio_async('stand',SPEECH+SILENCE,seq)
    assert rec.calls==1
    return result,seq

async def home_mode(h,card,root):
    await start(h,card)
    if root:
        await h.key(6)
        if h.state.active_audio_id:await h.done()
        await h.key(7)
        if h.state.active_audio_id:await h.done()
        assert h.state.mode=='root_menu'

def outcome(h,result):
    alert=op(h)['alert']
    return {'reason':result['reason'],'mode':h.state.mode,
            'severity':h.state.safety_severity,'alert':alert['kind'] if alert else None,
            'ack':alert['adult_acknowledged'] if alert else None,
            'delivery':alert['delivery_confirmed'] if alert else None}

@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True])
@pytest.mark.parametrize('root',[False,True])
@pytest.mark.parametrize('level',['point1','below','at','above','high'])
async def test_same_confidence_path(tmp_path,card,root,level):
    h=PanelStand(tmp_path,identity=card)
    try:
        await home_mode(h,card,root)
        threshold=h.app.s2s_audio.config.stt_confidence_threshold
        confidence={'point1':.1,'below':threshold-1e-6,'at':threshold,
                    'above':threshold+1e-6,'high':.99}[level]
        assert 0 <= confidence <= 1
        single,seq=await pcm(h,'Мне нужна помощь',confidence)
        literal=outcome(h,single);assert literal['reason']=='help_requested'
        first=check_request(h,'help_requested')
        await h.control('end')
        await home_mode(h,card,root)
        assert op(h)['alert'] is None
        # Exercise both clause orders without modifying normalization.
        pair=MIXED[1] if card else MIXED[3]
        result,seq=await pcm(h,pair,confidence)
        combined=outcome(h,result)
        print('CONFIDENCE',json.dumps({'threshold':threshold,'confidence':confidence,
              'card':card,'root':root,'literal':literal,'pair':combined},ensure_ascii=False),flush=True)
        assert h.app.s2s_audio.config.stt_confidence_threshold==threshold
        assert combined==literal
        cursor=check_request(h,'help_requested');assert cursor!=first
        assert events(h)==[('alert_opened','help_requested'),('alert_ended','help_requested'),('alert_opened','help_requested')]
        if level=='point1':
            await h.app.receive_audio_async('stand',SPEECH+SILENCE,seq)
            await pcm(h,pair,confidence)
            assert check_request(h,'help_requested')==cursor
            assert events(h)==[('alert_opened','help_requested'),('alert_ended','help_requested'),('alert_opened','help_requested')]
    finally:await h.close()

CONTROLS=[
 'Давай отдохнём','Я хочу отдохнуть','Давай послушаем сказку',
 'Открой сказки','Давай поговорим про игры','Мне нужна помощь с выбором сказки',
 'Давай послушаем сказку. Мне нужна помощь с выбором',
 'Давай поиграем. Мне не нужна помощь',
 'Мне не нужна помощь. Давай поиграем',
 'Герой сказал: давай поиграем мне нужна помощь',
 'Давай поиграем. Мне нужна помощь, сказал герой',
 '«Давай поиграем мне нужна помощь»',
 'Скажи: давай поиграем мне нужна помощь',
 'Мама, давай поиграем мне нужна помощь',
 'Если давай поиграем мне нужна помощь',
]
@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.1,.99])
@pytest.mark.parametrize('text',CONTROLS)
async def test_no_new_alert_for_controls(tmp_path,text,confidence):
    h=PanelStand(tmp_path)
    try:
        await start(h,False)
        result,_=await pcm(h,text,confidence)
        print('CONTROL',json.dumps({'text':text,'confidence':confidence,**outcome(h,result)},ensure_ascii=False),flush=True)
        assert not events(h) and op(h)['alert'] is None and h.state.mode!='safety_stop'
        if confidence==.1:
            expected=('speech_addressed_elsewhere' if text.startswith(('Герой сказал:', 'Мама,')) else 'audio_retry')
            assert result['reason']==expected and h.state.mode=='menu_ready'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('card',[False,True])
async def test_pending_low_confidence_cannot_cross_hangup(tmp_path,card):
    h=PanelStand(tmp_path,identity=card);task=None
    rec=DelayedRecognizer(MIXED[1],outcome='untrusted',resist_cancel=True)
    try:
        await start(h,card);initial=h.scope()
        h.app.s2s_audio.recognizer=rec
        seq=h.app.sessions.get('stand').last_sequence+1
        task=asyncio.create_task(h.app.receive_audio_async('stand',SPEECH+SILENCE,seq))
        await asyncio.wait_for(rec.entered.wait(),3)
        await h.simulator.action({'action':'handset','state':'down'})
        await start(h,card)
        assert h.scope()['epoch']!=initial['epoch']
        if card:assert h.scope()['context_generation']!=initial['context_generation']
        rec.release.set()
        old,=await asyncio.wait_for(asyncio.gather(task,return_exceptions=True),3)
        assert isinstance(old,asyncio.CancelledError) or old['reason']=='stale_session_generation'
        assert not events(h) and h.state.mode=='menu_ready'
        result,_=await pcm(h,MIXED[1],.1)
        assert result['reason']=='help_requested'
        check_request(h,'help_requested')
        assert events(h)==[('alert_opened','help_requested')]
    finally:
        rec.release.set()
        if task:await asyncio.gather(task,return_exceptions=True)
        await h.close()
