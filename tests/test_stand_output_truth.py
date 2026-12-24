from types import SimpleNamespace as NS
import pytest
from app.foundation.s2s import SoundDevicePlaybackController
from app.foundation.stand import HardwareIntegrationStand as Stand


def scene(monkeypatch, *, written=True):
    native = SoundDevicePlaybackController()
    monkeypatch.setattr(native, 'content_written_for', lambda sid, token, task=None: written and sid=='s' and token==12)
    state=NS(interaction_open=True, audio_open=True, active_audio_id='A', playback_lease='L')
    app=NS(canonical_runtime=NS(sessions={'s':state}), _active_audio={'s':dict(content_id='A',generation=1,token=12,playback_lease='L')}, _session_epochs={'s':1},
           bounded_s2s=NS(active_queues={}))
    stand=NS(playback=native,active_session_id='s',application=app,_headless_output_owners=set())
    return stand,state,app


@pytest.mark.parametrize('bad', ['closed','earlier_epoch','new_lease','different_content','unwritten'])
def test_dispatch_is_not_current_native_playback(monkeypatch,bad):
    stand,st,app=scene(monkeypatch,written=bad!='unwritten')
    if bad=='closed':st.interaction_open=False
    elif bad=='earlier_epoch':app._session_epochs['s']+=1
    elif bad=='new_lease':st.playback_lease='OTHER'
    elif bad=='different_content':st.active_audio_id='B'
    assert Stand._current_host_output(stand) is None


def test_on_hook_ring_can_have_actual_output(monkeypatch):
    stand,st,app=scene(monkeypatch);st.audio_open=False
    assert Stand._current_host_output(stand)==dict(kind='host_pcm_written',status='playing')


@pytest.mark.asyncio
async def test_catalogue_route_and_stale_recording_are_not_a_voice_model_or_active_speaker():
    from test_owned_private_pcm import setup
    stand=await setup()
    try:
        # Simulate the dispatch history that remains after the recording drains.
        stand.application.audio_runtime_diagnostics.extend([{'kind':'audio_playback_started'},{'kind':'audio_playback_finished'}])
        full=stand.snapshot()
        assert full['transport']['story_audio_mode']=='catalog_wav'
        assert full['hardware']['audio']['active_playback'] is None
        assert stand.panel_snapshot()['transport']['story_audio_mode']=='catalog_wav'
    finally:
        await stand.aclose()
