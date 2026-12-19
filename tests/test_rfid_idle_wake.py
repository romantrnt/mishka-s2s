"""A real accepted card wakes parked activity with its own finite waiting window."""
from copy import deepcopy
import json

import pytest
import pytest_asyncio

from test_max_fresh_ready import Harness
from test_rfid_active_visit import activity_guest
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, COMPENSATION_ELEMENTS


@pytest_asyncio.fixture
async def visit():
    h = Harness()
    try:
        yield h
    finally:
        await h.boundary.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources("software")
        h.led.cancel_effects(clear=True)


async def parked_guest(h, *, down=False):
    if down:
        result = await h.app.session_action("software", "start", ownership_guard=lambda: True)
        assert result["reason"] == "panel_silent_session_started"
    else:
        await activity_guest(h, "root_menu")
    owner = h.app._engagement_owners["software"]
    h.clock.value = owner["deadline"]
    result = await h.app.expire_engagement_sessions()
    assert result and h.state.interaction_idle and h.state.mode == "root_menu"
    assert "software" not in h.app._engagement_owners
    assert not h.app._active_audio
    assert not any(h.led.output.snapshot().values())
    return owner


@pytest.mark.asyncio
@pytest.mark.parametrize("down", [False, True])
async def test_accepted_card_wakes_a_parked_guest_with_a_new_120_second_deadline(visit, down):
    h = visit
    expired = await parked_guest(h, down=down)
    state = h.state
    now = h.clock()
    h.client.ready(first_name="Карточноеимя")
    result = await h.boundary.step()
    assert result["reason"] == "profile_adopted"
    assert h.state is state and not state.interaction_idle and state.mode == "root_menu"
    assert state.display_name == "Карточноеимя" and state.identity_ready_deadline is None
    assert state.handset == ("down" if down else "up")
    if down:
        expected = set(BUTTON_FILL_ELEMENTS.values()) | set(COMPENSATION_ELEMENTS.values())
        assert {int(k) for k, v in h.led.output.snapshot().items() if v} == expected
    else:
        assert all(h.led.output.snapshot()[str(element)] for element in BUTTON_FILL_ELEMENTS.values())
    assert all(f"button_{button}" in state.expected_inputs for button in range(1, 8))
    assert ("speech" in state.expected_inputs) is not down
    assert any(effect["type"] == "capture_open" for effect in result["outputs"]) is not down
    assert not h.app._active_audio  # A card scan does not inject an extra greeting or menu speech.
    assert h.app._identity_scope_live("software", "personalize")
    owner = h.app._engagement_owners.get("software")
    assert owner is not None
    assert owner["scope"] == h.app._engagement_scope("software")
    assert owner["deadline"] == now + 120
    assert owner["nonce"] != expired["nonce"]
    assert not h.app._engagement_due("software", expired["nonce"])
    h.clock.value = owner["deadline"] - .001
    assert await h.app.expire_engagement_sessions() == []
    assert not state.interaction_idle
    h.clock.value = owner["deadline"]
    assert await h.app.expire_engagement_sessions()
    assert state.interaction_idle and "software" not in h.app._engagement_owners
    assert not h.app._active_audio and not any(h.led.output.snapshot().values())


@pytest.mark.asyncio
async def test_accepted_card_in_an_active_visit_rebinds_the_existing_owner_without_extending_it(visit):
    h = visit
    await activity_guest(h, "root_menu")
    owner = h.app._engagement_owners["software"]
    before = deepcopy(owner)
    frame, audio = h.led.output.snapshot(), deepcopy(h.app._active_audio)
    h.clock.value += 75
    h.client.ready(first_name="Карточноеимя")
    assert (await h.boundary.step())["reason"] == "profile_adopted"
    assert h.app._engagement_owners["software"] is owner
    assert owner["deadline"] == before["deadline"] and owner["nonce"] == before["nonce"]
    assert owner["scope"] == h.app._engagement_scope("software") != before["scope"]
    assert h.led.output.snapshot() == frame and h.app._active_audio == audio
    h.clock.value = before["deadline"]
    assert await h.app.expire_engagement_sessions()
    assert h.state.interaction_idle


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["scan_started", "invalid_card"])
async def test_pending_or_invalid_card_does_not_wake_the_parked_guest_or_create_a_deadline(visit, failure):
    h = visit
    await parked_guest(h)
    state, snapshot = h.state, deepcopy(h.state.snapshot())
    if failure == "scan_started":
        h.client.events.append({"kind": "clear", "reason_code": "scan_started"})
        assert (await h.boundary.step())["reason"] == "guest_profile_preserved"
    else:
        h.client.ready(first_name="Недопустимоеимя")
        h.client.events[-1]["_fixture_card"]["rfid"]["valid_until"] = "2020-01-01T00:00:00Z"
        assert (await h.boundary.step())["reason"] == "invalid_client_profile"
    assert h.state is state and state.snapshot() == snapshot and state.interaction_idle
    assert "software" not in h.app._engagement_owners
    assert not h.app._identity_requests and not h.app._canonical_profiles
    assert not h.app._active_audio
    assert "Недопустимоеимя" not in json.dumps(state.snapshot(), ensure_ascii=False)
