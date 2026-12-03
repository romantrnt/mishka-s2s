import pytest
from app.foundation.canonical_contract import CanonicalEvent
from app.foundation.personal_story import STORY_ID
from test_personal_story_app import start_app,enter,send

@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['AudioCompleted','AudioFailed'])
@pytest.mark.parametrize('lease',[None,'old-lease'])
async def test_canonical_terminal_requires_current_story_lease(kind,lease):
    app=await start_app()
    try:
        await enter(app);await send(app,'ButtonPressed',{'button_id':1})
        state=app.canonical_runtime.sessions['story-test']
        payload={'response_id':STORY_ID}
        if lease:payload['playback_lease']=lease
        result=app.canonical_runtime.handle(CanonicalEvent(kind,'story-test',999,state.state_version,'synthetic',payload,'bad-completion',99.,99.))
        assert state.mode=='personal_story_playing',result
        assert result['reason'] in {'event_ignored','personal_story_completion_stale'}
    finally:await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('returning', [False, True])
async def test_owned_stream_failure_explains_once_and_preserves_return_route(returning):
    app = await start_app()
    try:
        await enter(app)
        await send(app, 'ButtonPressed', {'button_id': 1})
        state = app.canonical_runtime.sessions['story-test']
        if returning:
            state.activity_return_mode = 'bear_dialogue'
        lease = dict(app._active_audio['story-test'])
        payload = {**lease, 'response_id': STORY_ID}
        result = await send(app, 'AudioFailed', payload)
        assert result['reason'] == 'personal_story_playback_failed'
        assert state.mode == ('bear_dialogue' if returning else 'root_menu')
        assert state.active_audio_id == 'PHRASE_080'
        assert not app._personal_stories
        commands = sum(c.get('response_id') == 'PHRASE_080' for c in app.audio.commands)
        assert commands == 1
        await send(app, 'AudioFailed', payload)
        assert sum(c.get('response_id') == 'PHRASE_080' for c in app.audio.commands) == commands
        explanation = dict(app._active_audio['story-test'])
        await send(app, 'AudioCompleted', {**explanation, 'response_id': 'PHRASE_080'})
        assert state.active_audio_id is None
        assert state.mode == ('bear_dialogue' if returning else 'root_menu')
    finally:
        await app.shutdown_identity()
