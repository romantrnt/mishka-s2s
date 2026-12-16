"""Verify the standby action uses the exact result of its owned clear."""
import asyncio

import pytest

from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.stand import HardwareIntegrationStand
from test_hid_dispatch_races import settle_physical_inputs

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("alert", [False, True])
@pytest.mark.parametrize("failure", [False, True])
async def test_clinical_hangup_reports_exact_lighting_outcome_once(monkeypatch, alert, failure):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "clinical")
    owner = HardwareIntegrationStand(Settings(profile="mock", runtime_mode="exhibition",
                                              venue_context="clinical"), background_scheduler=False)
    owner._admits_physical_users = lambda: True
    owner._physical_loop = asyncio.get_running_loop()
    owner._hid_generation = 1
    keys = KeyboardHIDInputAdapter("/synthetic-only", lambda e: owner._on_physical_input(e, 1))
    keys._known_levels.add(57)
    keys._pressed.add(57)
    app = owner.application
    sid = owner.active_session_id
    try:
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        if alert:
            response = await app.receive_async(Event("SpeechReceived", sid, 1, 1., "fixture", {},
                                                     "local-alert"), "Позови взрослого")
            assert response["reason"] == "help_requested"
            assert owner.operator.snapshot()["alert"]["kind"] == "help_requested"

        attempts = []
        output = app.led.output
        clear = output.clear_all

        def clear_once(*args, **kwargs):
            attempts.append("lighting")
            if failure:
                raise ConnectionError("synthetic private detail")
            return clear(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(output, "clear_all", clear_once)
            keys.feed_key(57, 1)
            await settle_physical_inputs(owner)

        assert attempts == ["lighting"]
        assert owner._capture_hid_fault is None
        assert sid not in app.canonical_runtime.sessions
        assert sid not in app._active_audio
        assert sid not in app._session_reset_waiters
        assert owner.operator.snapshot()["alert"] is None
        effects = app.last_canonical_effects
        standby = next(e for e in effects if e["type"] == "standby_started")
        assert standby["cleanup"]["status"] == ("failed" if failure else "completed")
        assert standby["resolution"] == ("lighting_cleanup_failed" if failure else "canonical_lighting_dark")
        actual = [e for e in effects if e["type"] == "cleanup_failed"]
        if failure:
            assert len(actual) == 1
            assert actual[0]["resource"] == "lighting"
            assert actual[0]["exception_type"] == "ConnectionError"
            assert "synthetic private detail" not in str(effects)
            assert "synthetic private detail" not in str(owner.diagnostics_snapshot())
        else:
            assert not actual and not any(output.snapshot().values())
    finally:
        await owner.aclose()


async def test_non_dark_standby_still_owns_its_animation(monkeypatch):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "exhibition")
    owner = HardwareIntegrationStand(Settings(profile="mock", runtime_mode="exhibition",
                                              venue_context="exhibition"), background_scheduler=False)
    owner._admits_physical_users = lambda: True
    try:
        await owner.inject_physical({"type": "SpaceReleased"})
        result = await owner.inject_physical({"type": "SpacePressed"})
        effect = next(e for e in result["outputs"] if e["type"] == "standby_started")
        assert effect["resolution"] == "canonical_standby_started"
        assert owner.application.led.exhibition_effects.breathing_phase == "standby"
    finally:
        await owner.aclose()
