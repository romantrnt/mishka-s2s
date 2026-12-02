"""Actual app entry: new/ready choices and a cue that shares the generation owner."""
import asyncio
from copy import deepcopy

import pytest

from app.foundation.personal_story import STORY_ID
from app.foundation.voice_controls import navigation_intent
from test_contextual_story_generation import _make_verified_app


async def enter(app, send):
    # No test may reach a model HTTP endpoint through ordinary dialogue.
    async def forbidden(*args, **kwargs):
        raise AssertionError('unexpected model request')
        yield
    app.bounded_s2s.llm._stream_bounded = forbidden
    app._ux_asset_plays = []
    play = app.audio.play_owned
    def trace_asset(handle, *args, **kwargs):
        result = play(handle, *args, **kwargs)
        app._ux_asset_plays.append(handle.response_id)
        return result
    app.audio.play_owned = trace_asset
    await send('HandsetLifted')
    await send('ButtonPressed', {'button_id': 3})
    await send('ButtonReleased', {'button_id': 3})
    return app.canonical_runtime.sessions['story-ctx']


@pytest.mark.asyncio
@pytest.mark.parametrize('forward,back', [(None, None), ('Кнопка шесть', 'Шесть'),
    ('Дальше', 'Следующие варианты'), ('Готовые истории', 'Придумать новую')])
async def test_story_toggle_keeps_titles_and_uses_the_same_button_and_voice_action(forward, back):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        state = await enter(app, send)
        first = deepcopy(state.scene_menu_descriptor)
        assert first['page'] == 0 and first['page_count'] == 2
        assert first['buttons'] == list(range(1, 8))
        assert 'тему новой сказки' in first['spoken_text']
        assert 'Шесть — Готовые истории.' in first['spoken_text']
        for expected, text in [(1, forward), (0, back)]:
            if text:
                result = await send('SpeechReceived', {}, text)
            else:
                result = await send('ButtonPressed', {'button_id': 6})
                await send('ButtonReleased', {'button_id': 6})
            assert result['reason'] == 'scene_menu_page'
            page = state.scene_menu_descriptor
            assert page['page'] == expected and page['items'] == first['items']
            assert page['buttons'] == first['buttons']
            assert ('Шесть — Придумать новую.' if expected else 'Шесть — Готовые истории.') in page['spoken_text']
        assert not captured and state.mode == 'personal_story_theme'
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_preparing_cue_terminal_is_an_ack_and_old_cue_cannot_finish_the_story(failed):
    app, send, captured, entered, set_block = await _make_verified_app()
    release, pending = asyncio.Event(), None
    try:
        state = await enter(app, send)
        set_block(release)
        pending = asyncio.create_task(send('ButtonPressed', {'button_id': 1}))
        await asyncio.wait_for(entered.wait(), 2)
        assert state.mode == 'personal_story_generating'
        cue = dict(app._active_audio['story-ctx'])
        assert cue['content_id'] == 'PHRASE_079'
        version, revision = state.state_version, app._session_revisions['story-ctx']
        payload = {**cue, 'response_id': 'PHRASE_079'}
        kind = 'AudioFailed' if failed else 'AudioCompleted'
        result = await send(kind, payload)
        assert result['reason'] == ('personal_story_cue_failed' if failed else 'personal_story_cue_finished')
        assert state.state_version == version and app._session_revisions['story-ctx'] == revision
        assert state.mode == 'personal_story_generating' and state.active_audio_id is None
        assert not app._active_audio and not result['outputs']
        await send(kind, payload)
        assert state.state_version == version
        release.set()
        assert (await asyncio.wait_for(pending, 2))['reason'] == 'personal_story_ready'
        story = dict(app._active_audio['story-ctx'])
        await send(kind, payload)
        assert app._active_audio['story-ctx'] == story and state.mode == 'personal_story_playing'
        assert len(captured) == 1
        assert app._ux_asset_plays.count('PHRASE_079') == 1
        assert sum(c.get('response_id') == STORY_ID for c in app.audio.commands) == 1
    finally:
        release.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['missing', 'dispatch'])
async def test_unavailable_preparing_cue_does_not_cancel_or_retry_generation(failure):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        await enter(app, send)
        if failure == 'missing':
            resolve = app.voice_manifest.resolve
            app.voice_manifest.resolve = lambda phrase, *args: None if phrase == 'PHRASE_079' else resolve(phrase, *args)
        else:
            play = app.audio.play_owned
            def failing(handle, *args, **kwargs):
                if handle.response_id == 'PHRASE_079':
                    raise OSError('synthetic unavailable cue')
                return play(handle, *args, **kwargs)
            app.audio.play_owned = failing
        result = await send('ButtonPressed', {'button_id': 1})
        assert result['reason'] == 'personal_story_ready' and len(captured) == 1
        assert app._active_audio['story-ctx']['content_id'] == STORY_ID
        assert 'PHRASE_079' not in app._ux_asset_plays
        assert not any(c.get('response_id') == 'PHRASE_080' for c in app.audio.commands)
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', ['hangup', 'back'])
async def test_cancel_preparing_cue_and_generation_cannot_restart_from_its_callback(cancel):
    app, send, _, entered, set_block = await _make_verified_app()
    release, pending = asyncio.Event(), None
    try:
        state = await enter(app, send)
        set_block(release)
        pending = asyncio.create_task(send('ButtonPressed', {'button_id': 1}))
        await asyncio.wait_for(entered.wait(), 2)
        cue = dict(app._active_audio['story-ctx'])
        if cancel == 'hangup':
            await send('HandsetPlaced')
        else:
            await send('ButtonPressed', {'button_id': 7})
        release.set()
        assert (await asyncio.wait_for(pending, 2))['reason'] == 'stale_session_generation'
        mode, version = state.mode, state.state_version
        await send('AudioCompleted', {**cue, 'response_id': 'PHRASE_079'})
        assert state.mode == mode and state.state_version == version
        assert not app._personal_stories
        assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
    finally:
        release.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_custom_request_on_ready_page_generates_and_offline_new_page_has_honest_fallback():
    for offline in (False, True):
        app, send, captured, _, _ = await _make_verified_app()
        try:
            state = await enter(app, send)
            if offline:
                app.bounded_s2s.llm.stream_story = None
                app.bounded_s2s.llm.stream_story_for_age = None
                result = await send('ButtonPressed', {'button_id': 1})
                assert result['reason'] == 'personal_story_unavailable'
                assert state.mode == 'fixed_story_menu' and not captured
                assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
                assert sum(c.get('response_id') == 'PHRASE_080' for c in app.audio.commands) == 1
            else:
                await send('ButtonPressed', {'button_id': 6})
                await send('ButtonReleased', {'button_id': 6})
                result = await send('SpeechReceived', {}, 'Придумай сказку про белую сову')
                assert result['reason'] == 'personal_story_ready' and len(captured) == 1
                assert 'белую сову' in captured[0][0]['content']
                assert app._ux_asset_plays.count('PHRASE_079') == 1
        finally:
            await app.shutdown_identity()


def test_story_toggle_voice_does_not_change_other_menu_controls():
    descriptor = {'scene': 'game_menu', 'page_count': 2, 'page': 0, 'buttons': list(range(1, 8)), 'items': []}
    assert navigation_intent('Кнопка шесть', mode='game_menu', descriptor=descriptor) is None
    assert navigation_intent('Готовые истории', mode='game_menu', descriptor=descriptor) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('speech,boundary',[
    ('onset',None),('untrusted',None),('ordinary',None),
    ('onset','hangup'),('onset','back'),('onset','reset'),
])
async def test_ack_barge_in_keeps_generation_owner_but_real_cancel_still_revokes_it(speech,boundary):
    from app.foundation.config import Settings
    from app.foundation.s2s import EnergyVADAdapter, STTResult
    from app.foundation.stand import HardwareIntegrationStand
    from test_game_audio_reminder_race import SILENCE
    app,send,captured,entered,set_block=await _make_verified_app()
    stand=HardwareIntegrationStand(Settings(profile='mock'),background_scheduler=False)
    original_app=stand.application
    stand.application=app;stand.active_session_id='story-ctx';stand.device_sequence=1000
    stand.adapter._last_received_sequence=1000
    release=asyncio.Event();pending=None
    class Recognizer:
        calls=0
        async def transcribe(self,audio,cancelled):
            self.calls+=1
            return STTResult('Я люблю котов',.1 if speech=='untrusted' else .99,1.)
    recognizer=Recognizer()
    try:
        state=await enter(app,send)
        set_block(release)
        pending=asyncio.create_task(send('ButtonPressed',{'button_id':1}))
        await asyncio.wait_for(entered.wait(),2)
        owner=app._personal_stories['story-ctx'];deadline=owner.deadline
        cue=dict(app._active_audio['story-ctx'])
        await send('AudioStarted',{**cue,'response_id':'PHRASE_079'})
        revision=app._session_revisions['story-ctx']
        app.s2s_audio.vad=EnergyVADAdapter();app.s2s_audio.ingress.clear()
        app.s2s_audio.recognizer=recognizer
        onset=await stand.inject_pcm((.2,)*(512*7),16000,flush_silence=False)
        assert onset.get('barge_in') and state.mode=='personal_story_generating', onset
        assert state.active_audio_id is None and app._personal_stories['story-ctx'] is owner
        assert owner.deadline==deadline and not pending.done()
        if speech!='onset':
            await stand.inject_pcm(SILENCE,16000,flush_silence=False)
        if boundary=='hangup':await send('HandsetPlaced')
        elif boundary=='back':await send('ButtonPressed',{'button_id':7})
        elif boundary=='reset':await send('SessionReset')
        release.set()
        result=await asyncio.wait_for(pending,3)
        if boundary is None:
            assert result['reason']=='personal_story_ready'
            assert app._session_revisions['story-ctx']==revision
            assert state.mode=='personal_story_playing'
            assert app._active_audio['story-ctx']['content_id']==STORY_ID
            assert sum(c.get('response_id')==STORY_ID for c in app.audio.commands)==1
            story=dict(app._active_audio['story-ctx'])
            await send('AudioCompleted',{**cue,'response_id':'PHRASE_079'})
            assert app._active_audio['story-ctx']==story
        else:
            assert result['reason']=='stale_session_generation'
            assert not app._personal_stories and not any(c.get('response_id')==STORY_ID for c in app.audio.commands)
        assert recognizer.calls==(speech!='onset') and len(captured)==1
    finally:
        release.set()
        if pending is not None:await asyncio.gather(pending,return_exceptions=True)
        stand.application=original_app
        await stand.aclose();await app.shutdown_identity()
