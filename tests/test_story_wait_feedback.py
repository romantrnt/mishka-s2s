"""Waiting reminders share the generation deadline and cannot outlive cancellation."""
import asyncio
import pytest
from app.foundation import personal_story
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter

@pytest.mark.asyncio
@pytest.mark.parametrize('boundary',[None,'back','hangup'])
async def test_reminders_preserve_generation_and_late_receipt_cannot_replace_story(monkeypatch,boundary):
    monkeypatch.setattr(personal_story,'STORY_PROGRESS_AFTER_S',.15)
    app,send,_,entered,set_block=await _make_verified_app()
    gate=asyncio.Event()
    set_block(gate)
    pending=None
    try:
        state=await enter(app,send)
        pending=asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        await asyncio.wait_for(entered.wait(),5)
        await asyncio.wait_for(app._ux_preparing_queued.wait(),5)
        owner=app._personal_stories['story-ctx']
        deadline,revision=owner.deadline,app._session_revisions['story-ctx']
        cue=dict(app._active_audio['story-ctx'])
        assert cue['content_id']=='PERSONAL_STORY_STARTING'
        await send('AudioCompleted',{**cue,'response_id':cue['content_id']})
        until=asyncio.get_running_loop().time()+2
        while app._ux_asset_plays.count('PHRASE_079')<1 and asyncio.get_running_loop().time()<until:
            await asyncio.sleep(.005)
        assert app._ux_asset_plays.count('PHRASE_079')==1
        reminder=dict(app._active_audio['story-ctx'])
        assert reminder['playback_lease']!=cue['playback_lease']
        assert app._session_revisions['story-ctx']==revision and owner.deadline==deadline
        await send('AudioCompleted',{**reminder,'response_id':'PHRASE_079'})
        until=asyncio.get_running_loop().time()+2
        while app._ux_asset_plays.count('PHRASE_079')<2 and asyncio.get_running_loop().time()<until:
            await asyncio.sleep(.005)
        assert app._ux_asset_plays.count('PHRASE_079')==2 and not pending.done()
        second=dict(app._active_audio['story-ctx'])
        assert second['playback_lease']!=reminder['playback_lease']
        await send('AudioCompleted',{**reminder,'response_id':'PHRASE_079'})
        assert app._active_audio['story-ctx']==second
        assert app._session_revisions['story-ctx']==revision and owner.deadline==deadline
        if boundary=='back':await send('ButtonPressed',{'button_id':7})
        elif boundary=='hangup':await send('HandsetPlaced')
        gate.set();await asyncio.wait_for(pending,2)
        await send('AudioCompleted',{**reminder,'response_id':'PHRASE_079'})
        count=app._ux_asset_plays.count('PHRASE_079')
        await asyncio.sleep(.2)
        assert app._ux_asset_plays.count('PHRASE_079')==count
        assert owner.deadline==deadline
        if boundary is None:
            assert state.mode=='personal_story_playing' and state.active_audio_id=='PERSONAL_STORY'
            assert app._personal_stories['story-ctx'] is owner
        else:
            assert owner.closed and not app._personal_stories
            assert not any(c.get('response_id')=='PERSONAL_STORY' for c in app.audio.commands)
    finally:
        gate.set()
        if pending:await asyncio.gather(pending,return_exceptions=True)
        await app.shutdown_identity()
