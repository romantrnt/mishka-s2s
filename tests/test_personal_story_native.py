"""Real app selection and native controller, with only model/device seams mocked."""
import asyncio
import sys
from importlib.machinery import ModuleSpec
from contextvars import ContextVar
from types import SimpleNamespace
import pytest
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.s2s import InputNormalizer, SoundDevicePlaybackController
from app.foundation.scene_menus import SECTION_TEXTS
from app.foundation.clinic_content import STORY_PAUSE_GUIDE
from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
from test_personal_story_service import engine


def streams_handle(stand, index):
    return stand._test_native_streams[index].handle.response_id


async def setup(monkeypatch):
    stand = HardwareIntegrationStand(Settings(profile='mock',runtime_mode='clinical'),background_scheduler=False)
    app, sid = stand.application, stand.active_session_id
    app.bounded_s2s = engine()
    app.bounded_s2s.normalizer = InputNormalizer()
    app._owned_menu_voice_capable = lambda: False
    stand.hardware_mode = 'physical'
    stand.playback = playback = SoundDevicePlaybackController()
    writes, streams, handles = [], [], []
    native_handle = ContextVar('synthetic_story_native_handle')
    stand._test_native_streams = streams
    class Stream:
        def __init__(self, **kwargs):
            self.index=len(streams); self.handle=native_handle.get(); streams.append(self)
        def start(self): pass
        def write(self, values): writes.append((self.index,len(values)))
        def stop(self): self.drained = True
        def abort(self): pass
        def close(self): pass
    monkeypatch.setitem(sys.modules,'sounddevice',SimpleNamespace(OutputStream=Stream, __spec__=ModuleSpec('sounddevice', None), query_devices=lambda *args: {'max_output_channels': 1}))
    output=HeadlessAudioOutput()
    output.on_asset_play=lambda *args:None  # Owned announcement callbacks below.
    output.on_cancel=lambda token:stand._cancel_response_audio()
    output.on_pause=stand._pause_story_playback
    def pcm(handle,audio):
        handles.append((handle,len(audio.samples)))
        if handle.response_id in {'PHRASE_062','PHRASE_064'}:
            return  # Only announcements are completed manually in this fixture.
        binding = native_handle.set(handle)
        try:stand._headless_pcm_play(handle,audio)
        finally:native_handle.reset(binding)
    output.on_pcm_play=pcm
    app.audio=output
    seq=0
    async def send(kind,payload=None,text=None):
        nonlocal seq
        seq+=1
        return await app.receive_async(Event(kind,sid,seq,float(seq),'native-story-test',payload or {},f'native:{seq}',float(seq)),text)
    async def complete(phrase):
        lease=dict(app._active_audio[sid]);lease['response_id']=phrase
        return await send('AudioCompleted',lease)
    await send('HandsetLifted');await send('ButtonPressed',{'button_id':3});await send('ButtonReleased',{'button_id':3})
    assert app.canonical_runtime.sessions[sid].mode=='personal_story_theme'
    return stand,send,complete,writes,handles


@pytest.mark.asyncio
async def test_actual_generated_pause_resume_uses_owned_native_position(monkeypatch):
    stand,send,complete,writes,handles=await setup(monkeypatch)
    app,sid,playback=stand.application,stand.active_session_id,stand.playback
    blocked,release=asyncio.Event(),asyncio.Event()
    original=playback._run_io; count=0
    async def barrier(operation):
        nonlocal count
        if operation.__name__=='guarded_write' and streams_handle(stand,-1)=='PERSONAL_STORY':
            count+=1
            if count==2:blocked.set();await release.wait()
        return await original(operation)
    playback._run_io=barrier
    try:
        assert (await send('SpeechReceived',{},'Сочини сказку про ёжика'))['reason']=='personal_story_ready'
        generation_calls = list(app.bounded_s2s.llm.calls)
        story_tts_calls = list(app.bounded_s2s.tts.calls)
        assert len(generation_calls) == 1 and story_tts_calls
        await asyncio.wait_for(blocked.wait(),2)
        owner=app._personal_stories[sid]; original_audio=owner.audio
        generation=playback._generation
        pause=asyncio.create_task(send('ButtonPressed',{'button_id':6}))
        for _ in range(100):
            if playback._generation>generation:break
            await asyncio.sleep(.001)
        assert playback._generation>generation
        release.set();await asyncio.wait_for(pause,2)
        state=app.canonical_runtime.sessions[sid]
        story_writes=[n for index,n in writes if streams_handle(stand,index)=='PERSONAL_STORY']
        assert len(story_writes)==1
        written=story_writes[0]
        assert 0<written<len(original_audio.samples)
        expected=int(written*1000/original_audio.sample_rate)
        assert state.dialogue_memory.story_checkpoint=={'story_id':'PERSONAL_STORY','offset_ms':expected}
        assert owner.audio is original_audio
        del app._owned_menu_voice_capable  # Enable the real title path for return to Home.
        await complete('PHRASE_062');await send('ButtonReleased',{'button_id':6})
        await send('ButtonPressed',{'button_id':6});await complete('PHRASE_064')
        async with asyncio.timeout(4):
            while stand._response_audio_tasks:
                await asyncio.wait_for(asyncio.gather(*tuple(stand._response_audio_tasks)),2)
        story_handles = [(handle, count) for handle, count in handles if handle.response_id == 'PERSONAL_STORY']
        root_handles = [(handle, count) for handle, count in handles if handle.response_id == 'SECTION_ROOT']
        assert len(story_handles)==2 and story_handles[0][0].playback_id!=story_handles[1][0].playback_id
        assert story_handles[1][1]==len(original_audio.samples)-written
        assert sum(n for index,n in writes if streams_handle(stand,index)=='PERSONAL_STORY')==len(original_audio.samples)
        assert len(root_handles)==1 and sum(n for index,n in writes if streams_handle(stand,index)=='SECTION_ROOT')==root_handles[0][1]>0
        assert app.bounded_s2s.llm.calls == generation_calls
        assert app.bounded_s2s.tts.calls == story_tts_calls + [STORY_PAUSE_GUIDE, SECTION_TEXTS['SECTION_ROOT']]
        assert sid not in app._personal_stories
        assert state.mode=='root_menu'
        # The root title completed. Its first visit still owes the numbered recording.
        assert state.active_audio_id == 'PHRASE_008'
        assert any(item.get('kind')=='private_pcm_finished' and item.get('response_id')=='SECTION_ROOT'
                   for item in app.audio_runtime_diagnostics)
    finally:
        release.set();await stand.aclose()


@pytest.mark.asyncio
async def test_pause_before_native_start_cannot_read_previous_owner_position(monkeypatch):
    stand,send,complete,writes,handles=await setup(monkeypatch)
    app,sid,playback=stand.application,stand.active_session_id,stand.playback
    playback.position_samples=999999
    await playback._play_lock.acquire()
    try:
        await send('ButtonPressed',{'button_id':1})
        await asyncio.sleep(0)
        generation=playback._generation
        pause=asyncio.create_task(send('ButtonPressed',{'button_id':6}))
        for _ in range(100):
            if playback._generation>generation:break
            await asyncio.sleep(.001)
        assert playback._generation>generation
        playback._play_lock.release()
        await asyncio.wait_for(pause,2)
        assert writes==[]
        assert app.canonical_runtime.sessions[sid].dialogue_memory.story_checkpoint=={'story_id':'PERSONAL_STORY','offset_ms':0}
    finally:
        if playback._play_lock.locked():playback._play_lock.release()
        await stand.aclose()


@pytest.mark.asyncio
async def test_hid_fault_at_native_start_blocks_generated_pcm_before_first_write(monkeypatch):
    stand,send,complete,writes,handles=await setup(monkeypatch)
    stand._hid_generation=7;stand._physical_loop=asyncio.get_running_loop()
    release=asyncio.Event(); old_cleanup=stand._handle_hid_loss
    async def cleanup(*args):
        await release.wait()
        return await old_cleanup(*args)
    stand._handle_hid_loss=cleanup
    class Stream:
        def __init__(self,**kwargs):pass
        def start(self):stand._on_hid_error({'kind':'reader_exception'},7)
        def write(self,values):writes.append(len(values))
        def stop(self): self.drained = True
        def abort(self):pass
        def close(self):pass
    monkeypatch.setitem(sys.modules,'sounddevice',SimpleNamespace(OutputStream=Stream, __spec__=ModuleSpec('sounddevice', None), query_devices=lambda *args: {'max_output_channels': 1}))
    try:
        await send('ButtonPressed',{'button_id':1})
        await asyncio.wait_for(asyncio.gather(*tuple(stand._response_audio_tasks)),2)
        assert writes==[]
        assert stand._capture_hid_fault is not None
    finally:
        release.set()
        if stand._hid_loss_future is not None:await asyncio.wrap_future(stand._hid_loss_future)
        await stand.aclose()


@pytest.mark.asyncio
async def test_pause_during_native_close_keeps_full_checkpoint_and_does_not_replay(monkeypatch):
    stand,send,complete,writes,handles=await setup(monkeypatch)
    app,sid,playback=stand.application,stand.active_session_id,stand.playback
    closing,release=asyncio.Event(),asyncio.Event()
    original=playback._close_stream; first=True
    async def barrier(stream, *, drain=False):
        nonlocal first
        if first:
            first=False; closing.set(); await release.wait()
        return await original(stream,drain=drain)
    playback._close_stream=barrier
    try:
        await send('ButtonPressed',{'button_id':1})
        await asyncio.wait_for(closing.wait(),2)
        owner=app._personal_stories[sid]
        total=len(owner.audio.samples); duration=int(total*1000/owner.audio.sample_rate)
        assert sum(n for _,n in writes)==total
        generation=playback._generation
        pause=asyncio.create_task(send('ButtonPressed',{'button_id':6}))
        for _ in range(100):
            if playback._generation>generation:break
            await asyncio.sleep(.001)
        assert playback._generation>generation
        release.set();await asyncio.wait_for(pause,2)
        state=app.canonical_runtime.sessions[sid]
        assert state.dialogue_memory.story_checkpoint=={'story_id':'PERSONAL_STORY','offset_ms':duration}
        assert owner.checkpoint_ms==duration
        del app._owned_menu_voice_capable  # Enable the real title path for return to Home.
        await complete('PHRASE_062');await send('ButtonReleased',{'button_id':6})
        await send('ButtonPressed',{'button_id':6}); result=await complete('PHRASE_064')
        async with asyncio.timeout(4):
            while stand._response_audio_tasks:
                await asyncio.wait_for(asyncio.gather(*tuple(stand._response_audio_tasks)),2)
        assert state.mode=='root_menu' and sid not in app._personal_stories
        story_handles = [(handle, count) for handle, count in handles if handle.response_id == 'PERSONAL_STORY']
        root_handles = [(handle, count) for handle, count in handles if handle.response_id == 'SECTION_ROOT']
        assert len(story_handles)==1 and sum(n for index,n in writes if streams_handle(stand,index)=='PERSONAL_STORY')==total
        assert len(root_handles)==1 and sum(n for index,n in writes if streams_handle(stand,index)=='SECTION_ROOT')==root_handles[0][1]>0
        # The root title completed. Its first visit still owes the numbered recording.
        assert state.active_audio_id == 'PHRASE_008'
        assert any(item.get('kind')=='private_pcm_finished' and item.get('response_id')=='SECTION_ROOT'
                   for item in app.audio_runtime_diagnostics)
        assert result['reason']=='personal_story_finished'
    finally:
        release.set();await stand.aclose()
