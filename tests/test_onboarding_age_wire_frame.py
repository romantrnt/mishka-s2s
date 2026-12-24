"""Read-only exact source QA. All input, WAVs, and serial wire synthetic."""
import asyncio
import hashlib
import json
import struct
import threading
import time
import wave

import pytest

from app.foundation.canonical_contract import VoiceManifest
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, PICTOGRAM_ELEMENTS
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.name_audio import NameAudioRegistry
from app.foundation.s2s import AudioChunk
from app.foundation.stand import UARTLEDController
from clinical_menu_guide_helpers import complete, key, playback_started, say, sync_sequence
from test_child_button_access import ChildHarness
from test_name_hint_capture_continuity import name_capture

FILLS = set(BUTTON_FILL_ELEMENTS.values())
DIGITS = {x[1] for x in BUTTON_DIGIT_ELEMENTS.values()}

class Wire:
    def __init__(self):
        self.rows = []
        self.pause_next = False
        self.entered = threading.Event()
        self.unblock = threading.Event()
    def open(self): pass
    def close(self): pass
    def write(self, payload):
        if self.pause_next:
            self.pause_next = False
            self.entered.set()
            if not self.unblock.wait(2):
                raise TimeoutError('synthetic UART release timeout')
        self.rows.append((time.perf_counter_ns(), *map(int, payload.rstrip(b'\n').split(b','))))
        return len(payload)
    def snapshot(self, through=None):
        out = dict.fromkeys(range(18), 0)
        for t, chan, value, fade in self.rows if through is None else self.rows[:through]:
            out[chan] = value
        return out

def tone(path, rate, amplitude, frames):
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        wav.writeframes(struct.pack('<2h', amplitude, -amplitude) * (frames // 2))
    return hashlib.sha256(path.read_bytes()).hexdigest()

@pytest.fixture(autouse=True)
def tones(monkeypatch,tmp_path):
    __init__ = ChildHarness.__init__
    ids = {'PHRASE_001','PHRASE_099','PHRASE_107','PHRASE_108','PHRASE_008','PHRASE_009'}
    def init(h):
        __init__(h)
        original = h.app.voice_manifest.manifest.document
        clips = []
        for item in original['assets']:
            if item['phrase_id'] not in ids:
                continue
            path=tmp_path / (item['phrase_id'] + '.wav')
            sha=tone(path,24000,600,2400)
            clips.append(dict(item,asset_path=path.name,asset_sha256=sha,status='approved',
                              sample_rate=24000,channels=1,sample_width_bits=16,duration_ms=100))
        path = tmp_path/'phrases.json'
        path.write_text(json.dumps(dict(original, assets=clips)))
        h.app.voice_manifest.manifest = VoiceManifest(path)
    monkeypatch.setattr(ChildHarness,'__init__',init)
    path=tmp_path/'name.wav'; sha=tone(path,24000,1400,2400)
    manifest=tmp_path/'name-manifest.json'
    manifest.write_text(json.dumps({'entries':[{'key':'Полина','file':path.name,'sha256':sha}]}))
    return manifest

async def prep(h,s,named):
    await complete(h,s)
    if named:
        delivered=await say(h,s,'Меня зовут Полина')
        assert delivered['updates']==['exhibition_age_question_started'],delivered
        assert h.state.onboarding_name_collected
    else:
        await key(h,s,7)
    assert h.state.active_audio_id=='PHRASE_108'
    await playback_started(h)

def install(h, proto):
    wire=Wire()
    adapter=SerialLightingAdapter('/synthetic-only',transport=wire,digit_mode=proto)
    adapter.open()
    physical=PhysicalLightingOutput(adapter)
    old=h.app.led
    old.clear_all()
    led=UARTLEDController(None,output=physical,monotonic_now=lambda:h.clock[0],background_scheduler=False)
    h.app.led=led
    return wire,adapter,physical,led,old

def detach(h,adapter,physical,led,old):
    led.cancel_effects(clear=True)
    physical.close()
    adapter.close()
    h.app.led=old

async def settled_digits(h,s,led,physical,wire):
    await complete(h,s)
    assert h.state.mode=='exhibition_age_selection'
    for _ in range(16):
        h.clock[0]+=.22
        led.advance_effects(h.clock[0])
        physical.flush()
    assert {ch for ch,v in wire.snapshot().items() if v}==DIGITS,wire.snapshot()

def end_payload(lease,**extra):
    return {'response_id':lease['content_id'], **{k:lease[k] for k in
        ('token','generation','playback_id','playback_lease')},**extra}

def instrument(h,s,tones):
    calls, points=[],[]
    committed=[]
    original=h.app.canonical_runtime.handle
    def handle(*a,**kw):
        v=original(*a,**kw)
        if v['reason']=='exhibition_age_selected':
            committed.append((time.perf_counter_ns(),[x['type'] for x in v['effects']]))
        if v['reason']=='exhibition_onboarding_ready':
            points.append(('terminal',time.perf_counter_ns(),None))
        return v
    h.app.canonical_runtime.handle=handle
    h.app.name_audio_registry=NameAudioRegistry(tones)
    assert h.app.name_audio_registry.validate().ok  # Reset cold before use.
    h.app.name_audio_registry=NameAudioRegistry(tones)
    held=asyncio.Event()
    release=asyncio.Event()
    async def synth(text,token,cancelled):
        calls.append(text)
        points.append(('render_enter',time.perf_counter_ns(),None))
        if not release.is_set():
            held.set()
            await release.wait()
        return AudioChunk((.05,-.05)*1200,24000,token)
    h.render.synthesize=synth

    def recorded(handle,asset_id,**kw):
        manifest=h.app.voice_manifest.manifest
        with wave.open(str(manifest.path.parent / asset_id),'rb') as f:
            r=f.getframerate()
            data=f.readframes(f.getnframes())
        assert data[:2]!=b'\x00\x00' and r==24000
        points.append((handle.response_id,time.perf_counter_ns(),len(data)//2))

    def pcm(handle,audio):
        assert s._pcm_owner_current(handle,(h.state.profile_ref,h.state.identity_request_id)),handle.response_id
        assert audio.samples[0]!=0.
        if handle.response_id=='NAME_GREETING':
            assert len(audio.samples)==2400+840+2400  # synthetic phrase, pause, actual registry WAV
            assert abs(audio.samples[-1])>0.
        points.append((handle.response_id,time.perf_counter_ns(),len(audio.samples)))
    h.app.audio.play_owned=recorded
    h.app.audio.play_pcm_owned=pcm
    return calls,points,committed,held,release

async def choose(h,s,v):
    if v==7:
        sync_sequence(h,s)
        r=await h.button(7)
        assert r['reason']=='exhibition_age_selected',r['reason']
        await h.release(7)
    else:
        spoken={6.5:'Мне шесть с половиной',12:'Мне двенадцать лет',30:'Мне тридцать лет'}
        ret=await say(h,s,spoken[v])
        assert len(ret['pcm'])==1 and ret['updates']==['exhibition_age_selected'],ret['updates']

@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('named',[False,True])
@pytest.mark.parametrize('age',[6.5,7,12,30])
async def test_commit_hold_then_common_wave(age,named,proto,tones):
    async with name_capture(hint=False) as (h,s,_):
        wire,adapter,physical,led,old=install(h,proto)
        pending=None
        try:
            await prep(h,s,named)
            await settled_digits(h,s,led,physical,wire)
            before=len(wire.rows)
            before_targets=wire.snapshot()
            calls,points,commits,held,release=instrument(h,s,tones)
            delayed=named or age==6.5
            if not delayed:
                release.set()
            pending=asyncio.create_task(choose(h,s,age))
            if delayed:
                await asyncio.wait_for(held.wait(),2.)
                assert not any(x[0] in ('NAME_GREETING','AGE_ACCEPTED','PHRASE_107') for x in points)
                await asyncio.sleep(.35)
            else:
                await asyncio.wait_for(pending,3.)
            physical.flush()
            assert len(commits)==1 and h.state.reported_age==age and h.state.mode=='exhibition_age_complete'
            assert h.state.age_years==(None if age>=8 else int(age))
            live=wire.snapshot()
            expected=FILLS if age>=8 else {BUTTON_FILL_ELEMENTS[int(age)]}
            assert {ch for ch,value in live.items() if ch in FILLS and value}==expected
            logical = {int(ch) for ch,v in physical.snapshot().items() if v}
            assert logical==expected
            assert live!=before_targets
            if age>=8:
                assert not any(live[e] for e in DIGITS | set(PICTOGRAM_ELEMENTS.values())),live
                assert all(value==1 and fade==240 for _,ch,value,fade in wire.rows[before:] if ch in FILLS)
                assert 'lighting_select_button' not in commits[0][1] and 'lighting' in commits[0][1]
            else:
                assert 'lighting_select_button' in commits[0][1]
                expected_wire = {next(iter(expected)): 1}
                if proto == 'fill_color':
                    expected_wire[BUTTON_DIGIT_ELEMENTS[int(age)][1]] = 2
                    if int(age) in PICTOGRAM_ELEMENTS:
                        expected_wire[PICTOGRAM_ELEMENTS[int(age)]] = 2
                assert {ch: value for ch, value in live.items() if value} == expected_wire
                assert 'lighting_dark' not in commits[0][1]
                # Previously written unchanged targets need not be retransmitted.
                # All differences still reach the actual wire exactly once.
                rows = wire.rows[before:]
                written = {ch for _, ch, _, _ in rows}
                assert len(rows) == len(written)
                assert {ch for ch in range(18) if before_targets[ch] != live[ch]} <= written
                assert rows[0][1:3] == (next(iter(expected)), 1)
                initial = before_targets.copy()
                for _, ch, value, fade in wire.rows[before:]:
                    assert fade == 120
                    initial[ch] = value
                    # Check no separately emitted dark frame when replacing the
                    # prior held digit wave. Not an optical timing assertion.
                    assert any(initial.values())
            committed=commits[0][0]
            first_target=min(t for t,ch,v,_ in wire.rows[before:] if v!=before_targets[ch])
            assert first_target>=committed
            assert not any(x[0]=='terminal' for x in points)
            release.set()
            await asyncio.wait_for(pending,4.)
            first_pcm=next((t,n) for kind,t,n in points if kind in ('NAME_GREETING','AGE_ACCEPTED','PHRASE_107'))
            if age==6.5:
                assert h.state.active_audio_id=='AGE_ACCEPTED' and calls[0]=='Тебе шесть с половиной. Спасибо!'
                await playback_started(h)
                await complete(h,s)
            assert h.state.active_audio_id==('NAME_GREETING' if named else 'PHRASE_107')
            if named:
                assert calls[-1].strip().rstrip(',')=='Рад знакомству'
            else:
                assert not calls or age==6.5 and len(calls)==1
            lease=dict(h.app._active_audio[h.sid])
            sync_sequence(h,s)
            await h.send('AudioCompleted',end_payload(lease,generation=lease['generation']+1))
            assert h.state.active_audio_id==lease['content_id'] and not any(x[0]=='terminal' for x in points)
            await playback_started(h)
            await complete(h,s)
            physical.flush()
            assert h.state.mode=='exhibition_onboarding_complete'
            assert [x.get('pattern') for x in h.app.last_canonical_effects if x.get('type')=='lighting_wave_intent']==['onboarding_closing_wave']
            terminal=next(t for kind,t,_ in points if kind=='terminal')
            assert terminal>=first_pcm[0]
            print(json.dumps(dict(age=age,mode=proto,greeting='cold_splice' if named else 'recorded',pre=sorted(DIGITS),
                 post={k:v for k,v in live.items() if v},commit_ms=0,wire_first_ms=round((first_target-committed)/1e6,3),
                 first_pcm_handoff_ms=round((first_pcm[0]-committed)/1e6,3),first_pcm_samples=first_pcm[1],
                 planned=sorted(logical),
                 stale_other_digit=[d for d in sorted(DIGITS) if live[d] and d!=BUTTON_DIGIT_ELEMENTS[int(min(7,age))][1]],
                 common_wave_manual_callback_ms=round((terminal-committed)/1e6,3)),sort_keys=True))
        finally:
            if pending and not pending.done():
                release.set()
                await asyncio.gather(pending,return_exceptions=True)
            detach(h,adapter,physical,led,old)
            await h.app._cleanup_session_resources(h.sid)

@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('hangup',[False,True])
@pytest.mark.parametrize('age',[6.5,7,12])
async def test_pending_name_back_and_real_hook_control(proto,hangup,age,tones):
    async with name_capture(hint=False) as (h,s,_):
        wire,adapter,physical,led,old=install(h,proto)
        pending=None
        try:
            await prep(h,s,True)
            await settled_digits(h,s,led,physical,wire)
            calls,points,commits,held,release=instrument(h,s,tones)
            if age == 7:
                sync_sequence(h,s)
                pending=asyncio.create_task(h.button(7))
            else:
                phrase = {6.5:'Мне шесть с половиной',12:'Мне двенадцать лет'}[age]
                pending=asyncio.create_task(say(h,s,phrase))
            await asyncio.wait_for(held.wait(),2.)
            physical.flush()
            target = FILLS if age >= 8 else {BUTTON_FILL_ELEMENTS[int(age)]}
            assert {ch for ch,value in wire.snapshot().items() if ch in FILLS and value}==target
            sync_sequence(h,s)
            if age == 7:
                await h.release(7)
            back=await h.button(7)
            await h.release(7)
            active = 'AGE_ACCEPTED' if age==6.5 else 'NAME_GREETING'
            assert back['reason']=='exhibition_onboarding_button_ignored' and h.state.active_audio_id==active
            assert h.state.mode=='exhibition_age_complete' and h.state.reported_age==age
            physical.flush()
            assert {ch for ch,value in wire.snapshot().items() if ch in FILLS and value}==target
            retired = h.state
            if hangup:
                sync_sequence(h,s)
                await h.send('HandsetPlaced')
            release.set()
            await asyncio.wait_for(pending,4.)
            physical.flush()
            if hangup:
                assert set(wire.snapshot().values())=={0},wire.snapshot()
                replacement=h.app.canonical_runtime.sessions.get(h.sid)
                assert replacement is None or (replacement.handset=='down' and replacement.reported_age is None)
                assert retired.reported_age is None
                assert not any(kind in ('AGE_ACCEPTED','NAME_GREETING','PHRASE_107','terminal') for kind,_,_ in points),points
            else:
                if age == 6.5:
                    assert h.state.active_audio_id=='AGE_ACCEPTED'
                    await playback_started(h)
                    await complete(h,s)
                assert sum(event=='NAME_GREETING' for event,_,_ in points)==1,points
                assert h.state.mode=='exhibition_age_complete'
                await playback_started(h)
                await complete(h,s)
                assert h.state.mode=='exhibition_onboarding_complete'
            print(json.dumps(dict(age=age, mode=proto, back=back['reason'],hangup=hangup, old_pcm=sum(
                kind=='NAME_GREETING' for kind,_,_ in points), old_wave=sum(kind=='terminal' for kind,_,_ in points))))
        finally:
            if pending and not pending.done():
                release.set()
                await asyncio.gather(pending,return_exceptions=True)
            detach(h,adapter,physical,led,old)
            await h.app._cleanup_session_resources(h.sid)


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_hangup_revokes_remaining_lines_of_an_inflight_age_frame(proto,tones):
    async with name_capture(hint=False) as (h,s,_):
        wire,adapter,physical,led,old=install(h,proto)
        pending=None
        try:
            await prep(h,s,True)
            await settled_digits(h,s,led,physical,wire)
            calls,points,commits,held,release=instrument(h,s,tones)
            wire.pause_next=True
            pending=asyncio.create_task(say(h,s,'Мне шесть с половиной'))
            await asyncio.wait_for(held.wait(),2.)
            assert await asyncio.to_thread(wire.entered.wait,.75)
            before=len(wire.rows)
            old_generation=physical.diagnostics()['generation']
            sync_sequence(h,s)
            await asyncio.wait_for(h.send('HandsetPlaced'),1.)
            assert physical.diagnostics()['generation'] > old_generation
            # The UART may already hold one old line; only the newer complete
            # dark frame can be last. No host-side atomic MCU commit is implied.
            wire.unblock.set()
            release.set()
            await asyncio.wait_for(pending,4.)
            physical.flush()
            assert len(wire.rows[before:]) in {18,19}
            assert set(wire.snapshot().values()) == {0}
            assert not any(kind in ('AGE_ACCEPTED','NAME_GREETING','terminal') for kind,_,_ in points)
        finally:
            wire.unblock.set()
            if pending and not pending.done():
                release.set()
                await asyncio.gather(pending,return_exceptions=True)
            detach(h,adapter,physical,led,old)
            await h.app._cleanup_session_resources(h.sid)
