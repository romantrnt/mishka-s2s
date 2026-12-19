from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import pytest

from app.foundation.canonical_contract import SILENT_HOLD_SECONDS, SILENT_HOLD_STEP_SECONDS
from app.foundation.domain import Event
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
    INDICATOR_ELEMENTS,
    LIGHTING_ELEMENT_IDS,
    ExhibitionLightingEngine,
    FakeLightingOutput,
    LightingCommand,
    SerialLightingAdapter,
)
from app.foundation.max_json import MaxJsonBoundary
from app.foundation.stand import HardwareIntegrationStand
from app.foundation.config import Settings


@pytest.fixture(autouse=True)
def expo_lights(monkeypatch):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "exhibition")


class _WireSpy:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.opened = False

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.opened = False

    def write(self, data: bytes) -> int:
        self.lines.extend(data.decode("ascii").splitlines())
        return len(data)

    def read_available(self) -> bytes:
        return b""


def _wire_targets(lines: list[str]) -> dict[int, int]:
    state: dict[int, int] = {}
    for line in lines:
        eid, st, _ = line.split(",")
        state[int(eid)] = int(st)
    return state


def test_standby_and_rfid_fill_color_never_flash_digits() -> None:
    wire = _WireSpy()
    adapter = SerialLightingAdapter("/dev/null", transport=wire, inter_command_delay_s=0.0, digit_mode="fill_color")
    adapter.open()
    clock = [100.0]

    class _AdapterOut:
        def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None:
            adapter.send(LightingCommand(element_id, state, transition_ms))

        def set_elements(self, commands) -> None:
            adapter.send_batch(commands)

        def clear_all(self, transition_ms: int = 0) -> None:
            adapter.send_batch(tuple(LightingCommand(eid, 0, transition_ms) for eid in LIGHTING_ELEMENT_IDS))

    engine = ExhibitionLightingEngine(_AdapterOut(), monotonic_now=lambda: clock[0], background_scheduler=False)
    try:
        # Cold start -> standby: ONLY fills lit, ALL digits/emblems wire 0 (no wire 1 or 2!)
        engine.start_standby(now=clock[0])
        targets = _wire_targets(wire.lines)
        for btn, fill in BUTTON_FILL_ELEMENTS.items():
            assert targets[fill] == 1
        for ind in INDICATOR_ELEMENTS:
            assert targets.get(ind, 0) == 0, f"Indicator {ind} flashed on standby first frame: {targets}"

        # RFID reading: still no digits
        wire.lines.clear()
        engine.start_rfid_reading(now=clock[0])
        targets = _wire_targets(wire.lines)
        for ind in INDICATOR_ELEMENTS:
            assert targets.get(ind, 0) == 0

        # RFID accepted -> rfid_standby: button 6 digit+emblem lit, other digits wire 0
        wire.lines.clear()
        engine.start_rfid_accepted((6,), now=clock[0])
        for step in range(1, 12):
            clock[0] += 0.06
            engine.advance(clock[0])
        assert engine.effect == "breathing"
        assert engine.breathing_phase == "rfid_standby"
        targets = _wire_targets(wire.lines)
        assert targets[2] == 1 and targets[4] == 1 and targets[3] == 1
        for ind in INDICATOR_ELEMENTS - {2, 4}:
            assert targets.get(ind, 0) == 0

        # RFID rejected -> returns to fill-only standby
        wire.lines.clear()
        engine.start_rfid_rejected(now=clock[0])
        for _ in range(8):
            clock[0] += 0.12
            engine.advance(clock[0])
        assert engine.effect == "breathing"
        assert engine.breathing_phase == "standby"
        targets = _wire_targets(wire.lines)
        for ind in INDICATOR_ELEMENTS:
            assert targets.get(ind, 0) == 0
    finally:
        adapter.close()


class _FakeMaxClient:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.card: dict | None = None
        self.cleared = 0

    def start(self) -> bool:
        return True

    def close(self) -> bool:
        return True

    def clear(self) -> None:
        self.cleared += 1
        self.card = None

    def poll(self) -> dict | None:
        return self.events.pop(0) if self.events else None

    def patient(self) -> dict | None:
        return self.card


def _make_card(name: str = "Алиса", age: int = 5) -> dict:
    from datetime import timedelta
    until = (datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat()
    return {
        "contract_version": "expo.phone.v1",
        "valid_until": until,
        "patient_profile": {"name": name, "age_years": age, "sex": "female", "schedule": []},
    }


@pytest.mark.parametrize("venue", ["exhibition", "clinical"])
def test_vertical_rfid_session_dedup_rejection_late_and_cleanup(monkeypatch, venue) -> None:
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", venue)
    asyncio.run(_vertical_rfid_session(venue))

async def _vertical_rfid_session(venue) -> None:
    settings = Settings(profile="mock", hardware_mode="simulator", runtime_mode="exhibition", venue_context=venue, identity_mode="max_json", max_client_source="disabled")
    clock = [1000.0]
    stand = HardwareIntegrationStand(settings, monotonic_now=lambda: clock[0], background_scheduler=False)
    app = stand.application
    client = _FakeMaxClient()
    wall = datetime.now(timezone.utc)
    boundary = MaxJsonBoundary(app, client, session_id="stand", now=lambda: wall)
    boundary.start(background=False)
    try:
        def check_standby():
            if venue == "clinical":
                assert app.led.exhibition_effects.effect == "idle"
                assert not any(app.led.output.snapshot().values())
            else:
                assert app.led.exhibition_effects.breathing_phase == "standby"

        # 1. Cold start, hangup and safety exit must settle at the same idle state.
        check_standby()

        # 2. Tap wristband -> scan_started -> immediate rfid_reading
        client.events.append({"kind": "clear", "reason_code": "scan_started"})
        await boundary.step()
        assert app.led.exhibition_effects.wave_phase == "rfid_reading"

        # 3. Accepted card -> rfid_accepted -> rfid_standby
        client.card = _make_card("Алиса", 5)
        client.events.append({"kind": "patient_ready"})
        await boundary.step()
        state = app.canonical_runtime.sessions["stand"]
        assert state.mode == "profile_ready"
        assert state.display_name == "Алиса"
        assert app.led.exhibition_effects.wave_phase == "rfid_accepted"

        # 4. Duplicate tap of the SAME wristband -> suppressed, does not re-auth
        # A new expiry is a different grant. Replay the exact same valid card.
        client.events.append({"kind": "patient_ready"})
        res_dup = await boundary.step()
        assert res_dup["auth_status"] == "duplicate_suppressed"

        # 5. Handset lifted -> session starts with greeting/name -> hangup -> clean standby & no leftover name
        await app.receive_async(Event("HandsetLifted", "stand", 10, 1000.0, "test", {}))
        assert app.canonical_runtime.sessions["stand"].handset == "up"
        await app.receive_async(Event("HandsetPlaced", "stand", 11, 1001.0, "test", {}))
        after = app.canonical_runtime.sessions.get("stand")
        assert after is None or (after.mode == "idle" and after.display_name is None and after.profile_ref is None)
        check_standby()

        # 6. Rejected card -> rfid_rejected -> returns to standby (not rfid_standby)
        client.events.append({"kind": "clear", "reason_code": "scan_started"})
        await boundary.step()
        client.events.append({"kind": "clear", "reason_code": "no_personalization"})
        await boundary.step()
        assert app.canonical_runtime.sessions["stand"].mode == "idle"
        assert app.led.exhibition_effects.wave_phase == "rfid_rejected"

        # 7. Silent hold 6 completes on 7th fill; late RFID ready cannot overwrite active silent_hold
        await app.receive_async(Event("ButtonPressed", "stand", 12, 1002.0, "test", {"button_id": 6}, monotonic_timestamp=clock[0]))
        assert app.canonical_runtime.sessions["stand"].silent_hold_active is True
        client.card = _make_card("Борис", 6)
        client.events.append({"kind": "patient_ready"})
        await boundary.step()
        assert app.canonical_runtime.sessions["stand"].silent_hold_active is True

        gen = app.canonical_runtime.sessions["stand"].silent_hold_generation
        for step in range(1, 7):
            clock[0] += SILENT_HOLD_STEP_SECONDS
            await app.receive_async(Event("SilentHoldTick", "stand", 12 + step, 1002.0 + step * 0.2, "test", {"step": step + 1, "generation": gen}, monotonic_timestamp=clock[0]))
        assert app.canonical_runtime.sessions["stand"].silent_mode is True
        assert app.canonical_runtime.sessions["stand"].mode == "menu_ready"
        # Clinical preserves the full on-hook chooser, including invitations.
        led_snap = app.led.output.snapshot()
        if venue == "clinical":
            assert all(led_snap[str(el)] == 1 for el in BUTTON_FILL_ELEMENTS.values())
            assert all(led_snap[str(el)] == 0 for el in INDICATOR_ELEMENTS)
        else:
            assert all(not led_snap[str(el)] for b in (2, 3, 4, 5, 6) for el in BUTTON_DIGIT_ELEMENTS[b])

        # Enter game_menu on-hook -> lift handset -> ringtone + buttons revive
        await app.receive_async(Event("ButtonPressed", "stand", 30, 1005.0, "test", {"button_id": 1}, monotonic_timestamp=12.0))
        await app.receive_async(Event("ButtonReleased", "stand", 31, 1005.1, "test", {"button_id": 1}, monotonic_timestamp=12.1))
        assert app.canonical_runtime.sessions["stand"].mode == "game_menu"
        res_lift = await app.receive_async(Event("HandsetLifted", "stand", 32, 1006.0, "test", {}, monotonic_timestamp=13.0))
        assert any(o.get("type") == "play_asset" and o.get("content_id") == "WELCOME_RING" for o in res_lift.get("outputs", []))
        assert any(o.get("type") == "scene_menu_page" for o in res_lift.get("outputs", []))

        # 8. Expired ClientProfileReady during active session does not hijack mode
        expired_payload = {"request_id": "exp-1", "client_generation": 99, "expires_monotonic": app.monotonic_now() - 5.0, "ready_deadline": app.monotonic_now() - 5.0}
        res_exp = await app._receive_canonical_event(app._identity_event("stand", "ClientProfileReady", expired_payload), identity_event_authorized=True, identity_profile={"profile_ref": "exp"})
        assert app.canonical_runtime.sessions["stand"].mode == "game_menu"

        # 9. Urgent safety keeps SAFE_STOP (button 1) and resets to standby on HandsetPlaced
        await app.receive_async(Event("VoiceIntentReady", "stand", 40, 1010.0, "test", {"intent": "help_request", "safety_severity": "urgent", "text": "помогите мне плохо", "verified": True}))
        assert app.canonical_runtime.sessions["stand"].mode == "safety_stop"
        assert app.led.output.snapshot()["14"] == 1
        await app.receive_async(Event("HandsetPlaced", "stand", 41, 1011.0, "test", {}))
        check_standby()
    finally:
        await stand.aclose()


def test_rfid_standby_lights_all_seven_digits_and_both_emblems() -> None:
    wire = _WireSpy()
    adapter = SerialLightingAdapter("/dev/null", transport=wire, inter_command_delay_s=0.0, digit_mode="fill_color")
    adapter.open()
    class _AdapterOut:
        def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None:
            adapter.send(LightingCommand(element_id, state, transition_ms))
        def set_elements(self, commands) -> None:
            adapter.send_batch(commands)
        def clear_all(self, transition_ms: int = 0) -> None:
            adapter.send_batch(tuple(LightingCommand(eid, 0, transition_ms) for eid in LIGHTING_ELEMENT_IDS))
    clock = [200.0]
    engine = ExhibitionLightingEngine(_AdapterOut(), monotonic_now=lambda: clock[0], background_scheduler=False)
    engine.start_rfid_accepted(now=clock[0])
    for _ in range(12):
        clock[0] += 0.06
        engine.advance(clock[0])
    assert engine.effect == "breathing"
    assert engine.breathing_phase == "rfid_standby"
    targets = _wire_targets(wire.lines)
    for ind in INDICATOR_ELEMENTS:
        assert targets.get(ind, 0) == 1
    assert engine._breathing_elements == frozenset(BUTTON_FILL_ELEMENTS.values())
