"""Deterministic physical receiver/worker at the optional-name clock seam."""
import asyncio
import hashlib
import json
import struct
import wave

import numpy as np
import pytest

from app.foundation.canonical_contract import VoiceManifest
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.s2s import STTResult
from test_child_button_access import ChildHarness
from test_headless_capture_discontinuity import frames, settled
from test_name_hint_capture_continuity import name_capture, playback_started
from test_name_initial_quiet import bind, cue, cursor, drain, owner, quiet, tick


QUIET_FILL = np.zeros(512, dtype=np.float32)
FIXTURE_PHRASES = {'PHRASE_001','PHRASE_074','PHRASE_075','PHRASE_078',
                   'PHRASE_099','PHRASE_107','PHRASE_108'}


@pytest.fixture(autouse=True)
def synthetic_recorded_phrases(tmp_path,monkeypatch):
    # Use the production manifest validator, but only test-local tone WAVs.
    # The test disposition is never used by the runtime outside this harness.
    original=ChildHarness.__init__
    def constructor(self):
        original(self)
        old=self.app.voice_manifest.manifest
        clips=[]
        for item in old.document['assets']:
            phrase=item['phrase_id']
            if phrase not in FIXTURE_PHRASES:
                continue
            name=phrase+'.wav'
            clip=tmp_path/name
            with wave.open(str(clip),'wb') as writer:
                writer.setparams((1,2,24000,0,'NONE','not compressed'))
                writer.writeframes(struct.pack('<2h', 600,-600)*1200)
            clips.append(dict(item,asset_path=name,asset_sha256=hashlib.sha256(clip.read_bytes()).hexdigest(),
                              status='approved',duration_ms=100,sample_rate=24000,
                              channels=1,sample_width_bits=16))
        assert {'PHRASE_099','PHRASE_107','PHRASE_108'} <= {clip['phrase_id'] for clip in clips}
        fixture=tmp_path/'synthetic-voice.json'
        fixture.write_text(json.dumps(dict(old.document,assets=clips)))
        self.app.voice_manifest.manifest=VoiceManifest(fixture)
    monkeypatch.setattr(ChildHarness,'__init__',constructor)



def bind_native(h, stand):
    bind(h, stand)
    # This fixture substitutes the application object after stand construction.
    # Restore the same callbacks as the real physical stand supplies.
    h.app._dialogue_hint_transport_ready = stand._dialogue_hint_transport_ready
    h.app._await_dialogue_hint_capture_drain = stand._await_dialogue_hint_capture_drain
    monitor=OperatorMonitor()
    h.app.technical_state_observer=monitor.observe
    return monitor


def enqueue(stand, value=QUIET_FILL, count=1):
    origin=stand._headless_frame_owner()
    assert origin[1]()
    for _ in range(count):
        stand._enqueue_headless_audio_frame(value,origin)
    assert stand._headless_audio_queue.qsize()==count


async def quiet_poll(h,stand,aligned):
    # 16 kHz mock clock, exactly ten 512-sample callbacks each 320 ms.
    # Nine are already consumed when the next timer sees the FIFO.
    h.clock[0]+=.32
    await frames(stand,0.,9)
    enqueue(stand)
    if not aligned:
        await settled(stand)
    await tick(h)
    await settled(stand)
    assert stand._headless_audio_queue.empty()


async def until(h,stand,predicate,max_ticks,aligned):
    for i in range(max_ticks):
        await quiet_poll(h,stand,aligned)
        if predicate():
            return i+1
    wait=owner(h) or {}
    data=dict(stage=wait.get("stage"),observed_samples=(wait.get("quiet_pcm") or [0,0])[1],
              state=h.state.mode, hint=h.state.active_audio_id)
    raise AssertionError(f"intake never advanced on healthy quiet PCM: {data}")


@pytest.mark.asyncio
@pytest.mark.parametrize("aligned",[False,True],ids=["drain-before-poll","last-frame-enqueued-at-every-poll"])
async def test_healthy_silent_listener_gets_one_name_hint_and_reaches_real_age(aligned):
    async with name_capture(hint=False) as (h,stand,recognized):
        monitor=bind_native(h,stand)
        await h.complete()
        cursor(h,stand)
        quiet(h)
        first=await until(h,stand,lambda:h.state.active_audio_id=="NAME_BUTTON_HINT",21,aligned)
        assert 16 <= first <= 17
        assert not cue(h) and not recognized
        await playback_started(h)
        await h.complete()
        cursor(h,stand)
        second=await until(h,stand,lambda:cue(h)==1,30,aligned)
        assert 25<=second<=26 and h.state.active_audio_id=="NAME_BUTTON_HINT"
        await playback_started(h)
        await h.complete()
        cursor(h,stand)
        third=await until(h,stand,lambda:h.state.mode=="exhibition_age_prompt",3,aligned)
        assert third==1 and h.state.active_audio_id=="PHRASE_108"
        assert not h.state.display_name and not h.state.pending_name and h.state.age_years is None
        assert not h.state.interaction_idle and not recognized and not monitor.snapshot()["alert"]
        await h.complete()
        assert h.state.mode=="exhibition_age_selection"
        assert (await h.button(7))["reason"]=="exhibition_age_selected"
        assert h.state.age_years==7 and cue(h)==1


@pytest.mark.asyncio
async def test_queued_native_real_name_at_boundary_preserves_full_reply_and_age_speech():
    async with name_capture(hint=False) as (h,stand,recognized):
        monitor=bind_native(h,stand)
        await h.complete()
        cursor(h,stand)
        answers=iter(("Я вот вернулся из садика я играю в шахматы меня зовут Андрюша мне шесть с половиной","Мне пять лет"))
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                recognized.append(tuple(audio.samples))
                return STTResult(next(answers),.95,0.)
        h.app.s2s_audio.recognizer=Recognizer()
        for _ in range(15):
            await quiet_poll(h,stand,False)
        quiet(h)
        h.clock[0]+=.32
        enqueue(stand,np.full(512,.125,np.float32),4)
        await tick(h)
        await settled(stand)
        assert not h.state.active_audio_id and h.state.mode=="exhibition_name_capture"
        await frames(stand,.25,13)
        await frames(stand,0.,20)
        await drain(h)
        assert len(recognized)==1 and h.state.display_name=="Андрюша"
        received=np.asarray(recognized[0],dtype='<f4').tobytes()
        tail=np.asarray([.125]*2048+[.25]*6656,dtype='<f4').tobytes()
        assert received.count(tail)==1
        assert h.state.mode=="exhibition_age_prompt" and h.state.age_years is None and not cue(h)
        await h.complete()
        cursor(h,stand)
        await frames(stand,.25,17)
        await frames(stand,0.,20)
        await drain(h)
        assert len(recognized)==2 and h.state.age_years==5
        assert not cue(h) and not monitor.snapshot()["alert"]


@pytest.mark.asyncio
async def test_deliberate_button_skip_does_not_turn_into_an_age_or_an_operator_alert():
    async with name_capture(hint=False) as (h,stand,recognized):
        monitor=bind_native(h,stand)
        await h.complete()
        cursor(h,stand)
        for _ in range(15):
            await quiet_poll(h,stand,False)
        assert (await h.button(7))["reason"]=="exhibition_name_skipped_to_age"
        assert h.state.age_years is None and h.state.active_audio_id=="PHRASE_108"
        await tick(h,10.)
        assert h.state.mode=="exhibition_age_prompt" and not cue(h) and not recognized
        assert not monitor.snapshot()["alert"]


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt",["button","hangup","capture-generation","idle-deadline"])
async def test_same_due_pending_frame_yields_to_user_action_capture_and_idle_boundaries(interrupt):
    async with name_capture(hint=False) as (h,stand,recognized):
        monitor=bind_native(h,stand)
        await h.complete()
        cursor(h,stand)
        for _ in range(15):
            await quiet_poll(h,stand,False)
        quiet(h)
        h.clock[0]+=.32
        await frames(stand,0.,9)
        lock=stand._audio_ingress_locks.setdefault(h.sid,asyncio.Lock())
        async with lock:
            enqueue(stand)
            proposed=asyncio.create_task(tick(h))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            if interrupt=="button":
                assert (await asyncio.wait_for(h.button(7),2.))["reason"]=="exhibition_name_skipped_to_age"
            elif interrupt=="hangup":
                await asyncio.wait_for(h.send("HandsetPlaced"),2.)
            elif interrupt=="capture-generation":
                stand.native_echo.resets+=1
            else:
                h.clock[0]=h.app._engagement_owners[h.sid]["deadline"]+.001
        await asyncio.wait_for(proposed,2.)
        await settled(stand)
        assert not cue(h) and not recognized and not monitor.snapshot()["alert"]
        if interrupt=="button":
            assert h.state.mode=="exhibition_age_prompt" and h.state.age_years is None
            assert h.state.active_audio_id=="PHRASE_108"
        elif interrupt=="hangup":
            assert h.sid not in h.app.canonical_runtime.sessions and h.sid not in h.app._active_audio
            await h.name(hint=False)
            assert h.state.active_audio_id=="PHRASE_099" and not cue(h)
        elif interrupt=="capture-generation":
            assert h.state.mode=="exhibition_name_capture" and h.state.active_audio_id is None
            await tick(h)
            assert h.state.active_audio_id is None and not cue(h)
        else:
            if not h.state.interaction_idle:
                await h.app.expire_engagement_sessions()
            assert h.state.interaction_idle and h.state.mode=="root_menu"
            assert not cue(h) and h.state.active_audio_id is None


@pytest.mark.asyncio
async def test_short_mechanical_burst_is_not_a_name_and_later_true_quiet_still_counted():
    async with name_capture(hint=False) as (h,stand,recognized):
        monitor=bind_native(h,stand)
        await h.complete()
        cursor(h,stand)
        for _ in range(15):
            await quiet_poll(h,stand,False)
        h.clock[0]+=.32
        enqueue(stand,np.full(512,.15,np.float32),2)  # 64 ms, below speech endpoint floor.
        await tick(h)
        await settled(stand)
        await frames(stand,0.,20)
        await drain(h)
        assert not recognized and not cue(h) and h.state.mode=="exhibition_name_capture"
        assert h.state.display_name is None and h.state.age_years is None
        await until(h,stand,lambda:h.state.active_audio_id=="NAME_BUTTON_HINT",38,False)
        assert not cue(h) and not recognized and not monitor.snapshot()["alert"]
