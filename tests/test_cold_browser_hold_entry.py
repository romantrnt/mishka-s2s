"""Cold button admission through the real RAM WebSocket and application, no device."""
import asyncio

import pytest

from app.foundation.config import Settings
from app.foundation.stand import create_stand_app
from test_browser_capture_lifecycle import BrowserCapture, until


async def cold_browser():
    h = BrowserCapture()
    h.api = create_stand_app(Settings(profile='mock', stand_access_token='capture-lifecycle-test'))
    h.stand = h.api.state.stand
    h.app = h.stand.application
    h.api.state.lifecycle.admits_users = lambda: True
    h.stand._admits_physical_users = h.api.state.lifecycle.admits_users
    h.sid = h.stand.active_session_id
    h.endpoint = next(route.endpoint for route in h.api.routes if route.path == '/stand/ws')
    h.tasks = []
    h.request_sequence = 0
    h.clock = [10.]
    h.app.monotonic_now = h.app.canonical_runtime.monotonic_now = lambda: h.clock[0]
    assert h.sid not in h.app.canonical_runtime.sessions
    return h


async def edge(h, socket, press, *, gesture='cold-six', legacy=False):
    h.request_sequence += 1
    request = f'cold-{h.request_sequence}'
    payload = {'button_id': 6, 'gesture_id': gesture, 'request_id': request}
    if press in {'hold', 'long_hold'}:
        payload['duration_ms'] = 5200
    if legacy:
        payload['type'] = {'press': 'button', 'long_hold': 'button_long_hold', 'release': 'button_released'}[press]
    else:
        payload.update(type='simulator_action', action='button', press=press,
                       epoch=h.stand.remote_devices.epoch)
    socket.messages.put_nowait(payload)
    await until(lambda: any(item.get('request_id') == request and item.get('stage') != 'queued'
                           for item in socket.sent if item.get('type') == 'button_ack'))
    return next(item for item in socket.sent if item.get('type') == 'button_ack'
                and item.get('request_id') == request and item.get('stage') != 'queued')


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_first_mouse_hold_after_cold_start_and_reset_enters_silent_menu(legacy):
    h = await cold_browser()
    try:
        socket, _ = await h.connect()
        for visit in range(2):
            assert h.sid not in h.app.canonical_runtime.sessions
            ack = await edge(h, socket, 'press', gesture=f'visit-{visit}', legacy=legacy)
            assert ack['reason'] == 'silent_hold_started'
            state = h.app.canonical_runtime.sessions[h.sid]
            assert state.silent_hold_active and state.accepted_buttons_down == [6]
            h.clock[0] += 5.2
            await h.app.flush_silent_hold_timers()
            ack = await edge(h, socket, 'long_hold', gesture=f'visit-{visit}', legacy=legacy)
            assert ack['reason'] not in {'stale_session_generation', 'button_gesture_not_owned'}
            ack = await edge(h, socket, 'release', gesture=f'visit-{visit}', legacy=legacy)
            assert ack['reason'] == 'silent_hold_release_consumed'
            assert state.mode == 'menu_ready' and state.handset == 'down' and state.interaction_open
            assert not state.accepted_buttons_down and not h.app._active_audio
            assert not h.stand.errors
            await h.stand.reset(h.sid)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_two_cold_queued_presses_do_not_share_the_initial_materialization():
    h = await cold_browser()
    try:
        first = h.stand._queued_press_guard('button', {'button_id': 6})
        queued = h.stand._queued_press_guard('button', {'button_id': 6})
        result = await h.stand.inject('button', {'button_id': 6}, h.sid,
            _button_input=('operator_http', 'first'), _ingress_guard=first)
        assert result['reason'] == 'silent_hold_started' and first()
        assert not queued() and not queued.admit()
        state = h.app.canonical_runtime.sessions[h.sid]
        assert state.accepted_buttons_down == [6]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('replacement', ['virgin', 'scene', 'epoch', 'foreign_uart'])
async def test_cold_guard_cannot_bind_an_unrelated_or_reset_state(replacement):
    h = await cold_browser()
    try:
        guard = h.stand._queued_press_guard('button', {'button_id': 6})
        runtime = h.app.canonical_runtime
        if replacement == 'epoch':
            await h.stand.reset(h.sid)
        else:
            state = runtime._new_state(h.sid, None)
            runtime.sessions[h.sid] = state
            if replacement == 'scene':
                state.mode = 'root_menu'
            if replacement == 'foreign_uart':
                state.last_sequence_by_source['uart_pty'] = 1
        assert not guard() and not guard.admit()
        assert not getattr(runtime.sessions.get(h.sid), 'accepted_buttons_down', ())
        runtime.sessions.pop(h.sid, None)
        assert not guard() and not guard.admit()
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('scene_menu_generation', 1), ('_navigation_epoch', 1)])
async def test_admission_cannot_bootstrap_a_previously_used_idle_scene(field, value):
    h = await cold_browser()
    try:
        guard = h.stand._queued_press_guard('button', {'button_id': 6})
        state = h.app.canonical_runtime._new_state(h.sid, None)
        state.last_sequence_by_source['uart_pty'] = 1
        setattr(state, field, value)
        h.app.canonical_runtime.sessions[h.sid] = state
        assert not guard.admit() and not state.accepted_buttons_down
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_revoked_cold_browser_cannot_adopt_the_new_owner_first_hold():
    h = await cold_browser()
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.stand.remote_devices.action
    async def blocked(payload, **kwargs):
        if payload.get('gesture_id') == 'old':
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await original(payload, **kwargs)
    h.stand.remote_devices.action = blocked
    try:
        old, task = await h.connect()
        old.messages.put_nowait({'type': 'simulator_action', 'action': 'button', 'button_id': 6,
            'press': 'press', 'gesture_id': 'old', 'request_id': 'old', 'epoch': 0})
        await asyncio.wait_for(entered.wait(), 2)
        old.messages.put_nowait(None)
        await until(lambda: not h.stand.hub.is_owner(old))
        fresh, _ = await h.connect()
        ack = await edge(h, fresh, 'press', gesture='new')
        assert ack['reason'] == 'silent_hold_started'
        state = h.app.canonical_runtime.sessions[h.sid]
        owner = state._button_gesture_owners[6]
        release.set()
        await asyncio.wait_for(task, 3)
        assert state._button_gesture_owners[6] == owner and owner[1] == 'new'
        assert state.accepted_buttons_down == [6]
    finally:
        release.set()
        await h.close()
