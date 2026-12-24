"""One device probe per synchronous admission observation; never cache across rows or turns."""
import pytest
from test_clinical_light_start import physical
from test_clinical_usb import ports, rig


@pytest.mark.asyncio
async def test_ready_aliases_use_one_output_observation_then_see_immediate_physical_loss(rig, ports, monkeypatch):
    async with physical(rig, monkeypatch, late=False, monitor=False) as (api, stand, _):
        assert api.state.lifecycle.admits_users()
        reads = []
        available = True
        def output():
            reads.append(available)
            return {"ready": available}
        monkeypatch.setattr(stand.playback, "readiness", output)
        def flags():
            value = api.state.lifecycle.snapshot()
            return (value["ready"],value["readiness"],value["user_available"])
        assert flags()==(True,True,True)
        assert reads==[True]
        available=False
        assert flags()==(False,False,False)
        assert reads==[True,False]
        available=True
        assert flags()==(True,True,True)
        assert reads==[True,False,True]
