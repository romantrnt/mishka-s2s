"""Phone turns must not enumerate desktop/audio state for an absent observer."""
import pytest
from app.foundation.config import Settings
from app.foundation.stand import HardwareIntegrationStand


class Panel:
    def __init__(self): self.frames = []
    async def send_json(self, frame): self.frames.append(frame)


@pytest.mark.asyncio
async def test_no_websocket_avoids_device_queries_but_keeps_physical_events_and_lights():
    stand = HardwareIntegrationStand(settings=Settings(profile="mock"), background_scheduler=False)
    probes = []
    # snapshot() uses this hook to query the real PortAudio output device on a physical stand.
    stand.playback.readiness = lambda: (probes.append(1) or {"ready": True})
    async def drive():
        await stand._publish_audio_completion(stand.active_session_id, {"reason":"completed"})
        await stand._publish_lighting_wave_stage(1, [])
        await stand._publish_canonical_state_update(stand.active_session_id, {})
    try:
        await drive()
        assert stand.results[-1]["input"] == "audio_completion"
        assert stand._lighting_wave["stage"] == 2 and stand._lighting_wave["active"]
        assert not probes, "no panel should mean no PortAudio observation or full state capture"
        viewer = Panel()
        assert await stand.hub.connect(viewer)
        baseline = stand._panel_snapshot_revision
        await drive()
        assert probes
        # Delivery may also include the independent simulator's ordered boot stop.
        updates = [f for f in viewer.frames if f["type"] == "stand_state"]
        assert sum("audio_completion" in f for f in updates) == 1
        assert sum(f.get("lighting_wave", {}).get("stage") == 2 for f in updates) == 1
        assert any(set(f) == {"type", "state"} for f in updates)
        assert stand._panel_snapshot_revision - baseline == len(updates)
        assert all("physical_lighting" in f["state"] for f in updates)
        count = len(probes)
        stand.hub.disconnect(viewer)
        await drive()
        assert len(probes) == count
    finally:
        await stand.aclose()
