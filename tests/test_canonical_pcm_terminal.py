"""One PCM upload stops at its canonical utterance result, before any tail."""
import base64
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
