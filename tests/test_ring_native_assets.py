"""Actual native WAV decoder/owner/callback path; no physical sound output."""
from app.foundation.domain import PlaybackHandle
from app.foundation.s2s import PCMPlaybackResult
from test_panel_session_actions import PanelStand
import pytest

@pytest.mark.asyncio
@pytest.mark.parametrize('welcome',[False,True])
@pytest.mark.parametrize('failure',[False,True])
async def test_new_ring_assets_use_mono_native_port_and_retire_exact_lease(tmp_path,welcome,failure):
    h=PanelStand(tmp_path)
    played=[]
    try:
        if welcome:
            await h.simulator.action({'action':'handset','state':'up'})
        else:
            await h.control('start');await h.key(2);await h.key(1)
        owner=dict(h.app._active_audio['stand'])
        response='WELCOME_RING' if welcome else 'RINGTONE'
        assert owner['content_id']==response
        path='assets/sounds/welcome_ring.wav' if welcome else 'assets/sounds/ringtone.wav'
        h.stand.hardware_mode='physical'
        class Output:
            async def play_owned_pcm(self,audio,current,**kwargs):
                assert current()
                played.append(audio)
                if failure: raise RuntimeError('synthetic device error')
                return PCMPlaybackResult(0,len(audio.samples),True,True)
        h.stand.playback=Output()
        handle=PlaybackHandle('stand',owner['generation'],owner['playback_id'],owner['playback_lease'],response,owner['token'])
        await h.stand._play_asset_audio('stand',response,path,owner['token'],handle=handle)
        assert len(played)==1
        assert len(played[0].samples)/played[0].sample_rate==(4.91 if welcome else 17.6)
        assert 'stand' not in h.app._active_audio
        assert h.state.active_audio_id is None
        if welcome:
            assert h.state.mode=='voice_welcome' and h.state.welcome_status=='pending'
        else:
            assert h.state.mode=='awaiting_handset' and h.state.handset_invitation
            assert h.state.pending_mode=='fixed_story_playing'
    finally:
        h.stand.hardware_mode='simulator'
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('scene,expected_after', [
    ('menu_ready', 'SECTION_ROOT'),
    ('game_menu', 'MENU_GAME'),
    ('game_active', None),
])
async def test_active_silent_handset_lift_plays_single_welcome_ring_without_onboarding(tmp_path, scene, expected_after):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        if scene in {'game_menu', 'game_active'}:
            await h.key(1)
        if scene == 'game_active':
            await h.key(1)
            await h.key(2)
            assert h.state.mode == 'game_active' and h.state.active_game_id == 'free_lights'
            game_run_id = h.state.game_engine_state.run_id
            game_seq = h.state.game_engine_state.last_sequence
        assert not h.app._active_audio
        if scene == "game_menu":
            from test_browser_private_pcm import Socket, drain
            writer = Socket()
            assert await h.stand.hub.connect(writer)
            h.app.audio._private_available = h.stand._browser_private_pcm_available
        lifted = await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert lifted['reason'] == 'panel_handset_lifted'
        assert h.state.mode == scene and h.state.handset == 'up' and h.state.audio_open
        ring = dict(h.app._active_audio['stand'])
        assert ring['content_id'] == 'WELCOME_RING'
        dup = await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert dup['reason'] == 'handset_already_lifted'
        assert h.app._active_audio['stand'] == ring
        await h.done()
        if scene == "game_menu":
            await drain(h.stand)
            frames = [item for item in writer.messages if item["type"] == "audio_pcm_output"]
            assert frames and frames[0]["first"] and frames[-1]["final"]
            assert all(item["playback"]["playback_lease"] == h.state.playback_lease for item in frames)
            assert " ".join(h.app.bounded_s2s.tts.texts) == h.state.scene_menu_descriptor["spoken_text"]
        assert h.state.mode == scene
        if expected_after is not None:
            assert h.app._active_audio['stand']['content_id'] == expected_after
        else:
            assert not h.app._active_audio
            assert h.state.game_engine_state.run_id == game_run_id
            assert h.state.game_engine_state.last_sequence == game_seq
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['complete', 'fail'])
async def test_hangup_mid_pickup_welcome_ring_stops_immediately_with_no_trailing_speech(tmp_path, outcome):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.key(1)
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        ring = dict(h.app._active_audio['stand'])
        assert ring['content_id'] == 'WELCOME_RING'
        placed = await h.simulator.action({'action': 'handset', 'state': 'down'})
        assert placed['reason'] == 'exhibition_reset'
        assert h.state is None and not h.app._active_audio
        if outcome == 'complete':
            await h.done(ring)
        else:
            from app.foundation.domain import Event
            h.stand._audio_event_sequence += 1
            await h.app.receive_async(Event('AudioFailed', 'stand', h.stand._audio_event_sequence,
                h.harness.clock.now(), 'physical_audio',
                {'response_id': 'WELCOME_RING', 'playback_lease': ring['playback_lease'], 'error_code': 'audio_playback_failed'}))
        assert h.state is None and not h.app._active_audio
    finally:
        await h.close()


def test_clinical_hangup_mid_pickup_welcome_ring_clears_pending_and_ignores_stale_audio():
    import time
    from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
    runtime = CanonicalRuntime(exhibition_mode=False, optional_identity=True)
    sid = 'clinical-ring-stop'
    now = time.monotonic()
    runtime.handle(CanonicalEvent('SessionStarted', sid, 1, 0, 'panel', {}, 's1', now), session_action_authorized=True)
    state = runtime.sessions[sid]
    lifted = runtime.handle(CanonicalEvent('HandsetLifted', sid, 2, state.state_version, 'handset', {}, 'h1', now + 1))
    assert lifted['reason'] == 'panel_handset_lifted' and state.pickup_ring_pending
    lease = state.playback_lease
    placed = runtime.handle(CanonicalEvent('HandsetPlaced', sid, 3, state.state_version, 'handset', {}, 'p1', now + 2))
    assert placed['reason'] == 'handset_down' and not state.pickup_ring_pending
    assert any(e['type'] == 'audio_stop' for e in placed['effects'])
    stale_ok = runtime.handle(CanonicalEvent('AudioCompleted', sid, 4, state.state_version, 'physical_audio',
        {'response_id': 'WELCOME_RING', 'playback_lease': lease}, 'a1', now + 3))
    stale_fail = runtime.handle(CanonicalEvent('AudioFailed', sid, 5, state.state_version, 'physical_audio',
        {'response_id': 'WELCOME_RING', 'playback_lease': lease, 'error_code': 'audio_playback_failed'}, 'a2', now + 4))
    assert stale_ok['reason'] in {'pickup_ring_stale', 'event_ignored'} and not stale_ok['effects']
    assert stale_fail['reason'] in {'pickup_ring_stale', 'event_ignored'} and not stale_fail['effects']
    assert state.mode != 'safety_stop' and not state.pickup_ring_pending
