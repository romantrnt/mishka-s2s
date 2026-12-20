"""Loss of the whole phone hub, not a sequence of unrelated single-device resets."""
import asyncio
import itertools
import time

import pytest

from app.foundation import stand
from app.foundation.domain import Event
from test_clinical_usb import ports, rig


@pytest.mark.asyncio
@pytest.mark.parametrize("order", list(itertools.permutations(("hid", "audio", "lighting"))))
@pytest.mark.parametrize("visit", ["idle", "game", "lifted", "help", "urgent"])
async def test_detach_hub_and_restore_in_any_order(rig, ports, visit, order):
    rig.audio()
    rig.parent("rfid", 4, "03")
    api = stand.create_stand_app(rig.settings)
    owner = api.state.stand
    owner.background_scheduler = False

    async def warmup():
        return {"ok": True, "e2e": {"ok": True}}

    owner.application.runtime_manager.warmup = warmup
    async with api.router.lifespan_context(api):
        await asyncio.sleep(.03)
        assert owner.physical_hardware_ready()
        sid = owner.active_session_id
        app = owner.application
        sessions = app.canonical_runtime.sessions
        generation = owner._hid_generation
        raised = visit in {"lifted", "help", "urgent"}
        if visit == "game":
            from app.foundation.canonical_contract import SILENT_HOLD_SECONDS
            clock = [app.monotonic_now()]
            app.monotonic_now = lambda: clock[0]

            async def tap(number, seconds=.07):
                await owner.inject_physical({"type": "ButtonPressed", "button_id": number,
                                             "_source": "physical_hid", "_hid_generation": generation})
                clock[0] += seconds
                await app.flush_silent_hold_timers()
                await owner.inject_physical({"type": "ButtonReleased", "button_id": number,
                                             "_source": "physical_hid", "_hid_generation": generation})
                clock[0] += .1

            await tap(6, SILENT_HOLD_SECONDS + .05)
            await tap(1)
            await tap(2)
            assert sessions[sid].active_game_id == "catch_light"
        if raised:
            await owner.inject_physical({"type": "SpaceReleased"})
            assert sessions[sid].handset == "up"
        if visit in {"help", "urgent"}:
            result = await app.receive_async(Event("SpeechReceived", sid, 1, time.time(),
                "fixture", {}, "synthetic-help"),
                "Позови взрослого" if visit == "help" else "Мне трудно дышать")
            expected = "help_requested" if visit == "help" else "urgent_safety"
            assert result["reason"] == expected
        before = ports.opens[-1]
        # Disappear as a single hub. Keep stale paths to detect accidental reuse.
        for parent in rig.parents.values():
            (parent / "idProduct").rename(parent / "missing")
        assert not api.state.lifecycle.admits_users()
        for _ in range(2):
            await owner._clinical_hardware_once()
            assert not owner.physical_hardware_ready()
            assert not before.active and not app._active_audio
        assert not rig.usb.inspect("rfid")
        assert not api.state.lifecycle.admits_users()
        assert sessions[sid].mode == "safety_stop"
        assert sessions[sid].handset == ("up" if raised else "down")
        for i, role in enumerate(order):
            parent = rig.parents[role]
            (parent / "devnum").write_text(str(i + 11))
            (parent / "missing").rename(parent / "idProduct")
            await owner._clinical_hardware_once()
            if i < 2:
                assert not owner.physical_hardware_ready()
                assert not api.state.lifecycle.admits_users()
            assert not app._active_audio
        await owner._clinical_hardware_once()
        assert owner.physical_hardware_ready()
        assert api.state.lifecycle.admits_users()
        assert owner._hid_generation != generation
        assert rig.usb.inspect("rfid") is None
        parent = rig.parents["rfid"]
        (parent / "devnum").write_text("25")
        (parent / "missing").rename(parent / "idProduct")
        assert rig.usb.inspect("rfid") is not None
        stale = await owner.inject_physical({"type": "SpaceReleased", "_hid_generation": generation})
        assert stale["reason"] == "stale_hid_generation"
        assert ports.opens[-1] is not before
        frames = owner.audio_input._frames
        before.frame()
        assert owner.audio_input._frames == frames
        assert not app._active_audio
        if visit in {"help", "urgent"}:
            alert = owner.panel_snapshot()["canonical_state"]["support_alert"]
            assert alert["kind"] == expected and not alert["adult_acknowledged"]
        if raised:
            assert sessions[sid].mode == "safety_stop"
            await owner.inject_physical({"type": "SpacePressed"})
        assert sid not in sessions or sessions[sid].mode == "idle"
        await owner.inject_physical({"type": "SpaceReleased"})
        assert sessions[sid].handset == "up" and sessions[sid].mode != "safety_stop"
