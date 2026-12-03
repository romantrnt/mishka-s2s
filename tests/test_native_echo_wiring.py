"""The native reference must see device PCM before writes, even with ASR closed."""
import sys
from types import SimpleNamespace
import numpy as np
import pytest
from app.foundation import s2s

class Reference:
    def __init__(self):self.ready=False;self.calls=[];self.resets=[]
    def render(self,values,rate,when):self.calls.append((np.array(values,copy=True),rate,when));return True
    def capture(self,values,adc,now,status):
        self.calls.append((adc,now,status));self.ready=True;return values*.5
    def reset(self,reason):self.ready=False;self.resets.append(reason)

@pytest.mark.asyncio
@pytest.mark.parametrize('streamed',[False,True])
@pytest.mark.parametrize('rate',[8000,16000,22050,24000,44100,48000])
async def test_device_reference_matches_every_post_gain_fade_and_padding_write(monkeypatch,streamed,rate):
    reference=Reference();writes=[]
    class Stream:
        time=100.
        def __init__(self,**kwargs):pass
        def start(self):pass
        def write(self,values):
            previous,r,t=reference.calls[-1]
            assert np.array_equal(previous,values) and r==rate and t==self.time
            assert len(values)<=rate*.25
            writes.append(np.array(values,copy=True));self.time+=len(values)/rate
            return False
        def stop(self):pass
        def abort(self):pass
        def close(self):pass
    monkeypatch.setitem(sys.modules,'sounddevice',SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr(s2s,'_ensure_sounddevice_ready',lambda *a,**k:None)
    player=s2s.SoundDevicePlaybackController(generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN,leading_silence_ms=10,trailing_silence_ms=10)
    player.native_echo=reference;player.active_token=1
    audio=s2s.AudioChunk((.15,)*int(rate*.4),rate,1)
    if streamed:
        async def chunks():yield audio
        result=await player.play_stream(chunks())
    else:result=await player.play(audio)
    assert result.completed and len(writes)==len(reference.calls)
    assert np.max(np.concatenate(writes))<.15


def test_capture_dsp_runs_before_admission_context_without_recording_pcm():
    reference=Reference();capture=s2s.SoundDeviceCaptureController();capture.native_echo=reference
    seen=[]
    class Loop:
        def is_closed(self):return False
        def call_soon_threadsafe(self,fn,*args):fn(*args)
    capture._loop=Loop();capture._on_frame=lambda samples,context:seen.append((samples,context))
    capture._frame_context=lambda:reference.ready
    capture._callback(np.ones((512,1),dtype=np.float32)*.1,512,
        SimpleNamespace(inputBufferAdcTime=100.,currentTime=100.1),False)
    assert reference.calls==[(100.,100.1,False)]
    assert seen[0][1] is True and np.allclose(seen[0][0],.05)

@pytest.mark.parametrize('result',[True,RuntimeError('device')])
def test_output_underflow_or_failure_revokes_duplex(result):
    reference=Reference();reference.ready=True
    class Stream:
        time=100.
        def write(self,values):
            if isinstance(result,Exception):raise result
            return result
    player=s2s.SoundDevicePlaybackController();player.native_echo=reference
    try:player._write_pcm(Stream(),np.zeros((512,1),dtype=np.float32),16000)
    except RuntimeError:assert isinstance(result,Exception)
    assert reference.resets==['output_status'] and not reference.ready
