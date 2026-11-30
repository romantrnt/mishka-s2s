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
