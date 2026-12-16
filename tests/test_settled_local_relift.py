"""Synthetic keyboard, real settle gate. No device handle, remote alarm or fake acknowledgement."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_adapters import KeyboardHIDInputAdapter, NormalizedInputEvent
from app.foundation.stand import HardwareIntegrationStand
from test_hid_dispatch_races import settle_physical_inputs

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def phone():
    owner = HardwareIntegrationStand(
        Settings(profile="mock", hardware_mode="simulator", runtime_mode="exhibition",
                 venue_context="clinical"), background_scheduler=False,
    )
    owner._physical_loop = asyncio.get_running_loop()
    owner._hid_generation = 3
    owner._admits_physical_users = lambda: True
    keys = KeyboardHIDInputAdapter("/synthetic-only", lambda e: owner._on_physical_input(e, 3))
    keys._known_levels.add(57)
    keys._pressed.add(57)
    try:
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        assert current(owner).handset == "up"
        yield owner, keys
    finally:
        await owner.aclose()


def current(owner):
    return owner.application.canonical_runtime.sessions.get(owner.active_session_id)


def alarm(owner):
    return owner.operator.snapshot()["alert"]


def changes(owner):
    return [(x["kind"], x["data"]["kind"], x["episode"])
            for x in owner.operator.snapshot()["items"] if x["kind"].startswith("alert_")]


async def ask(owner, urgent=False):
    phrase = "Мне трудно дышать" if urgent else "Позови взрослого"
    reason = "urgent_safety" if urgent else "help_requested"
    result = await owner.application.receive_async(
        Event("SpeechReceived", owner.active_session_id, 1, 1., "fixture", {}, "local-alert"), phrase,
    )
    assert result["reason"] == reason
    assert current(owner).mode == "safety_stop"
    active = alarm(owner)
    assert active["kind"] == reason
    # This installation has no external delivery/ack API. Never simulate a receipt.
    assert active["adult_acknowledged"] is active["delivery_confirmed"] is False
    return active


@pytest.mark.parametrize("urgent", [False, True])
async def test_real_return_closes_exactly_one_local_episode_before_next_pickup(urgent):
    async with phone() as (owner, keys):
        first = current(owner)
        active = await ask(owner, urgent)
        opened = ("alert_opened", active["kind"], active["episode"])
        ended = ("alert_ended", active["kind"], active["episode"])
        # A stale reader, duplicate up and a bounced contact cannot retire it.
        owner._on_physical_input(NormalizedInputEvent("SpacePressed", {}), 2)
        keys.feed_key(57, 0)
        keys.feed_key(57, 1)
        await asyncio.sleep(.01)
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        await asyncio.sleep(owner.HANDSET_DOWN_SETTLE_S + .01)
        assert current(owner) is first and first.mode == "safety_stop"
        assert alarm(owner) == active and changes(owner) == [opened]
        keys.feed_key(57, 1)
        keys.feed_key(57, 1)
        await settle_physical_inputs(owner)
        assert current(owner) is None and alarm(owner) is None
        assert owner.application.sessions.get(owner.active_session_id) is None
        assert changes(owner) == [opened, ended]
        keys.feed_key(57, 0)
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        fresh = current(owner)
        assert fresh is not None and fresh is not first
        assert fresh.handset == "up" and fresh.mode == "voice_welcome"
        assert fresh.safety_severity == "none" and not fresh.support_alert_kind
        assert changes(owner) == [opened, ended]


@pytest.mark.parametrize("timeout", [False, True])
async def test_local_stop_still_waits_for_cleanup_or_rejects_pickup(monkeypatch, timeout):
    async with phone() as (owner, keys):
        await ask(owner)
        app = owner.application
        started = asyncio.Event()
        release = asyncio.Event()
        cleanup = app._cleanup_session_resources

        async def hold(*args, **kwargs):
            started.set()
            await release.wait()
            return await cleanup(*args, **kwargs)

        monkeypatch.setattr(app, "_cleanup_session_resources", hold)
        monkeypatch.setattr(owner, "HANDSET_SETTLED_DOWN_WAIT_S", .025 if timeout else 2.)
        try:
            keys.feed_key(57, 1)
            await asyncio.wait_for(started.wait(), 2.)
            keys.feed_key(57, 0)
            await asyncio.sleep(.08)
            assert not any(v.done() for v in owner._settled_handset_downs.values())
            assert current(owner) is not None and current(owner).handset == "down"
            assert not app._active_audio
        finally:
            release.set()
        await settle_physical_inputs(owner)
        if timeout:
            assert current(owner) is None
        else:
            assert current(owner).mode == "voice_welcome"


async def test_physical_admission_remains_mandatory_after_local_stop():
    async with phone() as (owner, keys):
        await ask(owner)
        keys.feed_key(57, 1)
        await settle_physical_inputs(owner)
        assert current(owner) is None
        owner._admits_physical_users = lambda: False
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        assert current(owner) is None
        owner._admits_physical_users = lambda: True
        keys.feed_key(57, 1)
        await settle_physical_inputs(owner)
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        assert current(owner).mode == "voice_welcome"


async def test_spurious_closed_reason_alone_never_retires_an_active_visit(monkeypatch):
    async with phone() as (owner, keys):
        active = await ask(owner)
        original = owner.application.receive_async

        async def spurious(event, *args, **kwargs):
            if event.event_type == "HandsetPlaced":
                return {"reason": "local_safety_closed", "outputs": [], "state": "safety_stop",
                        "canonical_state": current(owner).snapshot()}
            return await original(event, *args, **kwargs)

        monkeypatch.setattr(owner.application, "receive_async", spurious)
        keys.feed_key(57, 1)
        await settle_physical_inputs(owner)
        assert len(owner._settled_handset_downs) == 1
        assert next(iter(owner._settled_handset_downs.values())).result() is False
        keys.feed_key(57, 0)
        await settle_physical_inputs(owner)
        assert alarm(owner) == active and current(owner).mode == "safety_stop"
