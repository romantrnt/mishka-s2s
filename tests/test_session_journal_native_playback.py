"""Synthetic native driver lifecycle and private journal ownership, no hardware."""
import asyncio
from dataclasses import replace

import pytest

from app.foundation.session_journal import SessionJournal
from test_owned_private_pcm import AUDIO, HANDLE, Playback, install, setup, start


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome,terminal', [('success','completed'),('error','failed'),('incomplete','failed')])
async def test_native_journal_dispatch_terminal_no_unproven_start(tmp_path, outcome, terminal):
    stand = await setup(outcome)
    app = stand.application
    app._dialogue_journal = SessionJournal(root=tmp_path/'journal', mode='session')
    handle = HANDLE
    install(stand,handle)
    app._journal_visit(handle.session_id)
    journal_handle = app._journal_audio_plan(handle.session_id,handle.response_id,'Привет из вымышленного разговора.','generated')
    try:
        await asyncio.gather(*start(stand,handle,AUDIO))
        rows = app._journal_snapshot(handle.session_id)['events']
        states = [r['state']for r in rows if r['kind']=='playback']
        assert states == ['dispatch_started',terminal]
        assert 'journal' not in app._active_audio[handle.session_id]
        assert any(r['kind']=='output' and r.get('text')=='Привет из вымышленного разговора.' for r in rows)
        assert not any('Личная реплика' in r.get('label','')for r in rows)
        assert 'Привет из вымышленного разговора.' not in repr((stand.commands,stand.errors,stand.diags,stand.events))
        assert journal_handle['response_id'] in [r.get('response_id') for r in rows]
    finally:
        await stand.aclose()


@pytest.mark.asyncio
async def test_native_journal_started_only_from_explicit_driver_callback(tmp_path):
    stand = await setup()
    app = stand.application
    app._dialogue_journal = SessionJournal(root=tmp_path/'journal',mode='session')
    class Started(Playback):
        async def play_owned_pcm(self,audio,owner_current,*,on_started=None):
            if owner_current():
                if on_started:on_started()
                await self.play(audio)
    stand.playback=Started()
    handle=HANDLE
    install(stand,handle);app._journal_visit(handle.session_id)
    app._journal_audio_plan(handle.session_id,handle.response_id,'Вымышленная реплика.','generated')
    try:
        await asyncio.gather(*start(stand,handle,AUDIO))
        states=[r['state']for r in app._journal_snapshot(handle.session_id)['events']if r['kind']=='playback']
        assert states==['dispatch_started','started','completed']
    finally:await stand.aclose()


@pytest.mark.asyncio
async def test_native_old_terminal_cannot_appear_in_new_visit(tmp_path):
    stand=await setup('wait');app=stand.application
    app._dialogue_journal=SessionJournal(root=tmp_path/'journal',mode='session')
    handle=HANDLE;install(stand,handle)
    old=app._journal_visit(handle.session_id)
    app._journal_audio_plan(handle.session_id,handle.response_id,'Старая вымышленная реплика.','generated')
    tasks=start(stand,handle,AUDIO)
    try:
        await asyncio.wait_for(stand.playback.started.wait(),2)
        app._end_journal_visit(handle.session_id)
        fresh=app._journal_visit(handle.session_id)
        stand.playback.release.set();await asyncio.gather(*tasks)
        rows=app._journal_snapshot(handle.session_id)['events']
        assert fresh is not old and len(rows)==1 and rows[0]['kind']=='lifecycle'
        assert not any('Старая' in r.get('text','')for r in rows)
    finally:
        stand.playback.release.set();await stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('matching', [True, False])
@pytest.mark.parametrize('planned', [True, False])
async def test_recorded_journal_text_requires_actual_wav_manifest_hash(tmp_path, matching, planned):
    from pathlib import Path
    import wave
    from app.foundation.s2s import PCMPlaybackResult
    stand=await setup();app=stand.application
    app._dialogue_journal=SessionJournal(root=tmp_path/'journal',mode='session')
    class AssetPlayback(Playback):
        async def play_owned_pcm(self,audio,current,*,start_position_samples=0,on_started=None):
            if on_started:on_started()
            await self.play(audio)
            return PCMPlaybackResult(0,len(audio.samples),True,True)
    stand.playback=AssetPlayback()
    handle=replace(HANDLE,response_id='PHRASE_001');install(stand,handle)
    app._journal_visit(handle.session_id)
    asset=app.voice_manifest.resolve(handle.response_id)
    if planned:
        app._journal_recorded_plan(handle.session_id,handle.response_id,asset['asset_path'])
    path=Path(__file__).resolve().parents[1]/'content/audio'/asset['asset_path']
    if not matching:
        path=tmp_path/'different-recording.wav'
        with wave.open(str(path),'wb')as output:
            output.setnchannels(1);output.setsampwidth(2);output.setframerate(16000);output.writeframes(b'\x00\x00'*32)
    try:
        await stand._play_asset_audio(handle.session_id,handle.response_id,str(path),handle.token,handle=handle)
        rows=app._journal_snapshot(handle.session_id)['events']
        outputs=[r for r in rows if r['kind']=='output']
        assert len(outputs)==(2 if planned and not matching else 1)
        if matching:assert outputs[-1]['text']==asset['transcript']
        else:assert 'text'not in outputs[-1] and 'недоступен'in outputs[-1]['label']
        states=[r['state']for r in rows if r['kind']=='playback']
        assert states==(['cancelled'] if planned and not matching else [])+['dispatch_started','started','completed']
        assert asset['transcript']not in repr((stand.commands,stand.errors,stand.diags,stand.events))
    finally:await stand.aclose()
