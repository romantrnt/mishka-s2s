"""One PCM upload stops at its canonical utterance result, before any tail."""
import base64
import asyncio
import struct
import math
from types import SimpleNamespace

import pytest

from app.foundation.stand import HardwareIntegrationStand
from app.foundation.s2s import AudioIngressPipeline, S2SConfig
from test_contextual_game_flow import Model
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_panel_interaction_route import dialogue
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize('entry,text',[
    ('bear_intro','Хочу поиграть'),('bear_intro','Давай'),
    ('bear_return','Давай'),('support_intro','Давай'),
])
async def test_accepted_file_speech_revokes_old_dialogue_entry_before_its_failure(tmp_path,entry,text):
    from dataclasses import replace
    from app.foundation.activity_requests import ActivityRequestGate
    from app.foundation.domain import Event
    from app.foundation.s2s import AudioChunk, PCMPlaybackResult, PassthroughVoiceProvider
    from test_owned_menu_native_stream import Native
    from test_scene_menu_runtime import Render
    h=PanelStand(tmp_path)
    started,settled,turn_entered=asyncio.Event(),asyncio.Event(),asyncio.Event()
    full_pcm=[]
    class EntryNative(Native):
        async def synthesize_audio_stream(self,text,token,cancelled,*,first_chunk):
            # The entrance now chooses a reviewed invitation, not one fixed
            # text. Hold the first actually owned introduction and no response.
            if h.state.active_audio_id!='DIALOGUE_INTRO' or self.entered.is_set():
                yield AudioChunk((.1,.2),16000,token)
                return
            async for audio in super().synthesize_audio_stream(text,token,cancelled,first_chunk=first_chunk):
                yield audio
    class AnyVoiced:
        def speech_probability(self,samples,sample_rate):return float(any(samples))
    class Approval:
        async def classify(self,*args):
            turn_entered.set()
            await settled.wait()
            native.release.set()
            return True
    class Reply(Model):
        async def stream(self,*args):
            turn_entered.set()
            await settled.wait()
            native.release.set()
            async for chunk in super().stream(*args):yield chunk
    native=EntryNative();old_failure=None
    async def play_stream(chunks,**kwargs):
        try:
            async for _audio in chunks:started.set()
            return PCMPlaybackResult(True,2,16000)
        finally:settled.set()
    def play_full(handle,audio):
        if handle.response_id in {'DIALOGUE_INTRO','DIALOGUE_RETURN'}:
            full_pcm.append(handle)
            started.set()
    try:
        if entry=='bear_return':
            await dialogue(h)
            h.app.bounded_s2s.llm=Model('<action type="open_catalog" catalog="games"/>')
            await h.stand.inject('text',{'text':'Хочу поиграть'},'stand')
            assert h.state.mode=='game_menu'
            while h.state.active_audio_id:await h.done()
        else:
            await h.control('start');await h.menu()
            await h.stand.inject('handset',{'state':'up'},'stand')
            while h.state.active_audio_id:await h.done()
        h.app.settings=replace(h.app.settings,voice_conversion='off')
        h.app.bounded_s2s.tts=Render() if entry=='bear_return' else native
        h.app.bounded_s2s.voice=PassthroughVoiceProvider()
        h.app.audio._private_stream_play=h.stand._headless_pcm_stream_play
        h.app.audio.play_pcm_owned=play_full
        h.stand.playback.play_stream=play_stream
        h.app.bounded_s2s.activity_request_gate=ActivityRequestGate(Approval())
        h.app.bounded_s2s.llm=Reply('<say>Продолжим разговор.</say>')
        await h.key(7 if entry=='bear_return' else 4 if entry=='support_intro' else 6)
        if entry=='support_intro':
            assert h.state.mode=='support_menu'
            # The neutral Tell conversation is the second real chooser entry,
            # not the retired direct support-intake shortcut.
            await h.key(2)
            assert h.state.mode=='bear_dialogue' and h.state.support_conversation_choice=='tell'
        assert h.state.active_audio_id==('DIALOGUE_RETURN' if entry=='bear_return' else 'DIALOGUE_INTRO'), (
            h.state.mode,h.state.active_audio_id,h.app.last_canonical_effects)
        if entry!='bear_return':await asyncio.wait_for(started.wait(),2)
        old=dict(h.app._active_audio['stand'])
        assert old['content_id']==('DIALOGUE_RETURN' if entry=='bear_return' else 'DIALOGUE_INTRO')
        if entry=='bear_return' or full_pcm:
            async def fail_old_return():
                try:
                    await turn_entered.wait()
                    await h.app.receive_async(Event('AudioFailed','stand',4000,1.,'old_return_pcm',
                        {**old,'response_id':old['content_id'],'error_code':'synthetic_old_failure'},'old-return-failure'))
                finally:settled.set()
            old_failure=asyncio.create_task(fail_old_return())
        h.app.s2s_audio.vad=AnyVoiced();h.app.s2s_audio.ingress.clear()
        recognizer=DelayedRecognizer(text);recognizer.release.set()
        h.app.s2s_audio.recognizer=recognizer
        # Speech span reaches ASR while voiced samples remain below onset confirmation.
        speech=(.25,)*512+((0.,)*1536+(.25,)*512)*3
        result=await asyncio.wait_for(h.stand.inject_pcm(speech+SILENCE,16000,'stand'),5)
        assert result['reason']!='stale_session_generation' and result['audio_status']=='speech_end'
        assert recognizer.calls==1 and not result['barge_in']
        assert h.state.mode==('game_menu' if text=='Хочу поиграть' else 'bear_dialogue')
        if entry=='support_intro':
            assert h.state.support_conversation_choice=='tell'
        before=(h.state.mode,h.state.state_version,h.app._session_revisions['stand'])
        await h.app.receive_async(Event('AudioFailed','stand',5000,1.,'late_old_pcm',
            {**old,'response_id':old['content_id'],'error_code':'synthetic_old_failure'},'old-pcm-failure'))
        assert before==(h.state.mode,h.state.state_version,h.app._session_revisions['stand'])
    finally:
        native.release.set();turn_entered.set();settled.set()
        if old_failure is not None:await asyncio.gather(old_failure,return_exceptions=True)
        await h.close()


def file_ingress(silence_ms):
    class AnyVoicedSample:
        def speech_probability(self,samples,sample_rate):
            assert len(samples)==512 and sample_rate==16000
            return float(any(samples))
    config=S2SConfig(vad_silence_ms=silence_ms,min_speech_ms=200)
    ingress=AudioIngressPipeline(AnyVoicedSample(),config)
    stand=object.__new__(HardwareIntegrationStand)
    stand.application=SimpleNamespace(s2s_audio=SimpleNamespace(config=config))
    received=[];completed=[]
    async def inject(kind,payload,*args,**kwargs):
        assert kind=='audio_pcm'
        raw=base64.b64decode(payload['data_b64'])
        samples=struct.unpack('<'+'f'*(len(raw)//4),raw)
        received.append(samples)
        status,audio=ingress.feed(samples,1)
        if audio is not None:completed.append(audio)
        return {'reason':status,'audio_status':status,'pending':False}
    stand.inject=inject
    return stand,ingress,received,completed


@pytest.mark.asyncio
@pytest.mark.parametrize('silence_ms',[200,250,350,1200])
@pytest.mark.parametrize('speech_samples',[4096,4097])
async def test_finished_file_flush_reaches_real_vad_endpoint_despite_partial_window(silence_ms,speech_samples):
    stand,ingress,received,completed=file_ingress(silence_ms)
    speech=(.25,)*speech_samples
    for turn in range(2):
        received.clear()
        result=await stand.inject_pcm(speech,16000,'synthetic',_ingress_guard=lambda:True)
        assert result['audio_status']=='speech_end'
        assert len(completed)==turn+1
        assert completed[-1].samples[:speech_samples]==speech
        assert not any(completed[-1].samples[speech_samples:])
        assert not ingress.active and not ingress._vad_pending
        padding=sum(map(len,received))-speech_samples
        assert silence_ms*16<=padding<=silence_ms*16+2*512+320


@pytest.mark.asyncio
@pytest.mark.parametrize('silence_ms',[200,250,350,1200])
async def test_realtime_pcm_does_not_add_silence_or_force_endpoint(silence_ms):
    stand,ingress,received,completed=file_ingress(silence_ms)
    result=await stand.inject_pcm((.25,)*4097,16000,'synthetic',flush_silence=False,
        _ingress_guard=lambda:True)
    assert result['reason']=='collecting' and ingress.active and not completed
    assert sum(map(len,received))==4097 and len(ingress._vad_pending)==1


@pytest.mark.asyncio
async def test_file_already_ended_stops_before_remaining_input_and_flush():
    stand,ingress,received,completed=file_ingress(250)
    result=await stand.inject_pcm((.25,)*4096+(0.,)*20000+(.25,)*512,16000,'synthetic',
        _ingress_guard=lambda:True)
    assert result['audio_status']=='speech_end' and len(completed)==1
    assert len(received)==8+math.ceil(250/32) and all(len(frame)==512 for frame in received)
    assert not ingress.active and not ingress._vad_pending


@pytest.mark.asyncio
async def test_closed_file_owner_does_not_feed_another_flush_frame():
    stand,ingress,received,completed=file_ingress(250)
    original=stand.inject;live=True
    async def close_on_silence(*args,**kwargs):
        nonlocal live
        result=await original(*args,**kwargs)
        if not any(received[-1]):
            live=False;ingress.close_capture()
        return result
    stand.inject=close_on_silence
    result=await stand.inject_pcm((.25,)*4097,16000,'synthetic',_ingress_guard=lambda:live)
    assert result['reason']=='stale_session_generation'
    assert sum(not any(frame) for frame in received)==1 and not completed
    assert ingress._capture_closed


@pytest.mark.asyncio
@pytest.mark.parametrize('previous_owner',['live','missing','unknown_none','unknown_zero','raises','revoked'])
async def test_finished_file_replaces_only_proven_revoked_active_capture(tmp_path,previous_owner,caplog):
    h=PanelStand(tmp_path)
    class AnyVoicedSample:
        def speech_probability(self,samples,sample_rate):return float(any(samples))
    class RecordingRecognizer(DelayedRecognizer):
        async def transcribe(self,audio,cancelled):
            self.samples=audio.samples
            return await super().transcribe(audio,cancelled)
    # An unscoped office question must clarify, not guess a doctor's location.
    recognizer=RecordingRecognizer('Где находится кабинет врача?')
    recognizer.release.set()
    try:
        await dialogue(h)
        h.app.s2s_audio.vad=AnyVoicedSample()
        h.app.s2s_audio.ingress.clear()
        h.app.s2s_audio.recognizer=recognizer
        h.stand._headless_turn_taking_enabled=lambda:True
        sid,owner=h.stand._headless_frame_owner()
        assert owner()
        await h.stand.inject_pcm((.5,)*1024,16000,sid,flush_silence=False,
            wait_for_turn=False,_ingress_guard=owner)
        ingress=h.app.s2s_audio.ingress[sid]
        prior=ingress.buffer.chunk(0).samples
        private_owner=ingress._canonical_private_owner
        assert ingress.active and private_owner()
        if previous_owner=='missing':
            ingress._canonical_private_owner=None
        elif previous_owner=='unknown_none':
            ingress._canonical_private_owner=lambda:None
        elif previous_owner=='unknown_zero':
            ingress._canonical_private_owner=lambda:0
        elif previous_owner=='raises':
            def unavailable_owner():raise RuntimeError('synthetic unavailable owner')
            ingress._canonical_private_owner=unavailable_owner
        elif previous_owner=='revoked':
            h.stand._headless_output_finished(object())
            assert not private_owner() and private_owner.lifecycle_current()
        result=await h.stand.inject_pcm((.25,)*4097,16000,sid)
        if previous_owner!='revoked':
            assert result['reason']=='audio_capture_busy'
            busy_logs=[r.getMessage() for r in caplog.records if r.name=='mishka.stand' and r.getMessage().startswith('finished_upload_busy ')]
            assert busy_logs==[f"finished_upload_busy cause=active_capture confirmed=False span_ms=64 owner_present={previous_owner != 'missing'}"]
            assert ingress.active and ingress.buffer.chunk(0).samples==prior
            assert not recognizer.calls
        else:
            assert result['reason']=='information_clarified' and result['audio_status']=='speech_end'
            assert recognizer.calls==1 and recognizer.samples[:4097]==(.25,)*4097
            assert not ingress.active and not h.stand._audio_collection_leases
    finally:await h.close()


@pytest.mark.asyncio
async def test_finished_upload_owns_endpoint_but_releases_capture_before_recognition(tmp_path):
    h=PanelStand(tmp_path)
    class RecordingRecognizer(DelayedRecognizer):
        async def transcribe(self,audio,cancelled):
            self.samples=audio.samples
            return await super().transcribe(audio,cancelled)
    # An unscoped office question must clarify, not guess a doctor's location.
    recognizer=RecordingRecognizer('Где находится кабинет врача?')
    file_task=None;inserted=False;microphone_results=[];during_upload_owner=None
    class AnyVoicedSample:
        def speech_probability(self,samples,sample_rate):return float(any(samples))
    try:
        await dialogue(h)
        h.app.s2s_audio.vad=AnyVoicedSample()
        h.app.s2s_audio.ingress.clear()
        h.app.s2s_audio.recognizer=recognizer
        sid,queued_microphone_owner=h.stand._headless_frame_owner()
        assert sid=='stand' and queued_microphone_owner()
        buffered=await h.stand.inject_pcm((.5,)*1024,16000,sid,flush_silence=False,
            wait_for_turn=False,_ingress_guard=queued_microphone_owner)
        assert buffered['reason']=='collecting' and not recognizer.calls
        ingress=h.app.s2s_audio.ingress[sid]
        prior=ingress.buffer.chunk(0).samples
        busy=await h.stand.inject_pcm((.25,)*4097,16000,sid)
        assert busy['reason']=='audio_capture_busy' and ingress.active
        assert ingress.buffer.chunk(0).samples==prior and not recognizer.calls
        ingress.reset()
        # A standalone file may replace only inactive microphone pre-roll.
        ingress._pre_roll.extend((.5,)*512)
        original=h.stand.inject
        async def interleave(kind,payload,*args,**kwargs):
            nonlocal inserted,during_upload_owner
            result=await original(kind,payload,*args,**kwargs)
            if (asyncio.current_task() is file_task and kind=='audio_pcm'
                    and len(base64.b64decode(payload['data_b64']))==4 and not inserted):
                inserted=True
                _,during_upload_owner=h.stand._headless_frame_owner()
                duplicate=await h.stand.inject_pcm((.75,)*4097,16000,sid)
                assert duplicate['reason']=='audio_capture_busy'
                microphone=asyncio.create_task(h.stand.inject_pcm((0.,)*(512*9),16000,sid,
                    flush_silence=False,wait_for_turn=False,_ingress_guard=queued_microphone_owner))
                microphone_results.append(await microphone)
            return result
        h.stand.inject=interleave
        file_task=asyncio.create_task(h.stand.inject_pcm((.25,)*4097,16000,sid))
        await asyncio.wait_for(recognizer.entered.wait(),2)
        await asyncio.sleep(0)
        assert inserted and not file_task.done(), 'A competing microphone consumed the file endpoint'
        assert not any(result.get('pending') for result in microphone_results)
        assert recognizer.samples[:4097]==(.25,)*4097, 'A standalone file must discard prior microphone PCM'
        assert not queued_microphone_owner() and not during_upload_owner()
        stale=await h.stand.inject_pcm((0.,)*512,16000,sid,flush_silence=False,
            wait_for_turn=False,_ingress_guard=during_upload_owner)
        assert stale['reason']=='stale_session_generation'
        _,fresh_microphone_owner=h.stand._headless_frame_owner()
        assert fresh_microphone_owner(), 'Finished collection must release capture before slow STT'
        fresh=await h.stand.inject_pcm((0.,)*512,16000,sid,flush_silence=False,
            wait_for_turn=False,_ingress_guard=fresh_microphone_owner)
        assert fresh['reason']=='collecting' and recognizer.calls==1
        recognizer.release.set()
        result=await asyncio.wait_for(file_task,5)
        assert result['reason']=='information_clarified' and result['audio_status']=='speech_end'
        assert any(effect.get('content_id')=='DAY_CLARIFY' for effect in result['outputs'])
        assert not any(effect.get('type')=='typed_info_request' for effect in result['outputs'])
        assert recognizer.calls==1 and h.state.mode=='bear_dialogue'
        collecting=asyncio.Event()
        async def hold_collection(kind,payload,*args,**kwargs):
            result=await original(kind,payload,*args,**kwargs)
            if asyncio.current_task() is file_task and kind=='audio_pcm':
                collecting.set()
                await asyncio.Event().wait()
            return result
        h.stand.inject=hold_collection
        file_task=asyncio.create_task(h.stand.inject_pcm((.25,)*4097,16000,sid))
        await asyncio.wait_for(collecting.wait(),2)
        file_task.cancel()
        await asyncio.gather(file_task,return_exceptions=True)
        assert not h.stand._audio_collection_leases and not ingress.active
        assert not ingress._vad_pending and not h.stand._audio_ingress_locks[sid].locked()
        _,after_cancel=h.stand._headless_frame_owner()
        assert after_cancel()
        fresh=await h.stand.inject_pcm((0.,)*512,16000,sid,flush_silence=False,
            wait_for_turn=False,_ingress_guard=after_cancel)
        assert fresh['reason']=='collecting' and recognizer.calls==1
    finally:
        recognizer.release.set()
        if file_task is not None and not file_task.done():file_task.cancel()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
@pytest.mark.parametrize("wait_for_turn", [False, True])
@pytest.mark.parametrize("reason", ["dialogue_turn", "exhibition_age_question_started"])
async def test_canonical_speech_end_preserves_result_and_stops_upload_tail(in_flush, wait_for_turn, reason):
    stand = object.__new__(HardwareIntegrationStand)
    calls = []
    terminal = {"reason": reason, "audio_status": "speech_end", "pending": False,
                "outputs": [{"action": "canonical_result"}]}
    terminal_at = 3 if in_flush else 1

    async def inject(*args, **kwargs):
        calls.append(args)
        return terminal if len(calls) == terminal_at else {"reason": "collecting", "pending": False}

    stand.inject = inject
    for _ in range(2):  # A completed upload must leave the next upload available.
        calls.clear()
        result = await stand.inject_pcm((0.1,) * 1024, 16000, "synthetic",
            wait_for_turn=wait_for_turn, _ingress_guard=lambda: True)
        assert result is terminal
        assert len(calls) == terminal_at


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
async def test_stale_upload_guard_overrides_canonical_speech_end(in_flush):
    stand = object.__new__(HardwareIntegrationStand)
    live = True
    calls = 0
    terminal_at = 3 if in_flush else 1

    async def inject(*args, **kwargs):
        nonlocal live, calls
        calls += 1
        if calls == terminal_at:
            live = False
            return {"reason": "dialogue_turn", "audio_status": "speech_end", "pending": False}
        return {"reason": "collecting", "pending": False}

    stand.inject = inject
    assert await stand.inject_pcm((0.1,) * 1024, 16000, "synthetic", _ingress_guard=lambda: live) == {
        "reason": "stale_session_generation", "outputs": []}
    assert calls == terminal_at


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flush", [False, True])
async def test_actual_canonical_dialogue_pcm_result_is_not_replaced_by_its_tail(tmp_path, in_flush):
    h = PanelStand(tmp_path)
    recognizer = DelayedRecognizer("Как дела?")
    recognizer.release.set()
    model = Model("<say>Я рад тебя слышать.</say>")
    h.app.bounded_s2s.llm = model
    h.app.s2s_audio.recognizer = recognizer
    observed = []
    try:
        await dialogue(h)
        original = h.stand.inject

        async def inject(kind, payload, *args, **kwargs):
            result = await original(kind, payload, *args, **kwargs)
            if kind == "audio_pcm":
                raw = base64.b64decode(payload["data_b64"])
                observed.append((struct.unpack("<" + "f" * (len(raw) // 4), raw), result))
            return result

        h.stand.inject = inject
        # Force VAD's last silent frame into the flush loop, or leave real
        # speech after the completed utterance in the data loop.
        samples = SPEECH + SILENCE[:-512] if in_flush else SPEECH + SILENCE + SPEECH
        result = await h.stand.inject_pcm(samples, 16000)
        assert result["reason"] == "dialogue_turn", result
        assert result["audio_status"] == "speech_end" and result["pending"] is False
        assert observed[-1][1] is result
        assert sum(item[1].get("audio_status") == "speech_end" for item in observed) == 1
        assert len(observed[-1][0]) == (320 if in_flush else 512)
        assert recognizer.calls == 1 and len(model.calls) == 1
        pipeline = h.app.s2s_audio.ingress["stand"]
        assert not pipeline.active and not pipeline._vad_pending and not pipeline._pre_roll
    finally:
        await h.close()
