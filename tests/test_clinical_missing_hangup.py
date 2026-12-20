"""Loss of the on-hook edge between two trusted readers. No live ports or identities."""
import asyncio
import time

import pytest

from app.foundation import stand
from app.foundation.domain import Event
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from test_clinical_light_start import eventually, physical
from test_clinical_usb import Port, ports, rig


class SyncedReader(Port):
    """Simulate a reconnected reader, with a real key bitmap test below."""
    down = True
    verified = True

    def diagnostics(self):
        return dict(super().diagnostics(), reader_alive=self.opened, input_desynchronized=False,
                    pressed_buttons=[57] if self.down else [], level_source="last_observed_hid",
                    events=0, errors=0, initial_level_sync={"status": "synced",
                        "space_pressed": self.down, "pressed_buttons": []})

    def confirmed_on_hook(self):
        return self.verified and self.down and self.opened


async def lose_reader(rig, owner):
    old = owner._hid_generation
    parent = rig.parents["hid"]
    (parent / "idProduct").rename(parent / "gone")
    await owner._clinical_hardware_once()
    assert not owner.physical_hardware_ready()
    assert owner.application.canonical_runtime.sessions[owner.active_session_id].mode == "safety_stop"
    (parent / "devnum").write_text(str(10 + old))
    (parent / "gone").rename(parent / "idProduct")
    return old


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["panel", "hid"])
async def test_hook_set_down_during_disconnect_releases_only_the_interrupted_visit(
        rig, ports, monkeypatch, entry):
    monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", SyncedReader)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        if entry == "panel":
            await owner.inject("handset", {"state": "up"})
        else:
            await owner.inject_physical({"type": "SpaceReleased"})
        sid, app = owner.active_session_id, owner.application
        old = app.canonical_runtime.sessions[sid]
        assert old.handset == "up"
        previous = await lose_reader(rig, owner)
        before = owner._lighting_diagnostics()["written_batches"]
        await owner._clinical_hardware_once()
        assert owner._hid_generation > previous
        assert sid not in app.canonical_runtime.sessions
        assert not app._active_audio and not owner.operator.snapshot()["alerts"]
        assert owner._lighting_diagnostics()["written_batches"] > before
        assert not owner._lighting_diagnostics()["initial_dark_pending"]
        assert owner.operator.snapshot()["health"]["lit_channels"] == 0
        assert api.state.lifecycle.admits_users()
        stale = await owner.inject_physical({"type": "SpaceReleased", "_hid_generation": previous})
        assert stale["reason"] == "stale_hid_generation"
        await owner._clinical_hardware_once()
        assert not app.canonical_runtime.sessions and not app._active_audio
        await owner.inject_physical({"type": "SpaceReleased"})
        fresh = app.canonical_runtime.sessions[sid]
        assert fresh is not old and fresh.mode != "safety_stop" and fresh.handset == "up"


@pytest.mark.asyncio
@pytest.mark.parametrize("message, kind", [
    ("Позови взрослого", "help_requested"), ("Мне трудно дышать", "urgent_safety"),
    ("Мне страшно", "ambiguous_distress"),
])
async def test_synced_down_is_never_authority_to_clear_an_alert(
        rig, ports, monkeypatch, message, kind):
    monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", SyncedReader)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "SpaceReleased"})
        sid, app = owner.active_session_id, owner.application
        await app.receive_async(Event("SpeechReceived", sid, 1, time.time(), "fixture", {}, "test"), message)
        key = "non_critical_alert" if kind == "ambiguous_distress" else "alert"
        prior = owner.operator.snapshot()[key]
        assert prior and prior["kind"] == kind and not prior["adult_acknowledged"]
        await lose_reader(rig, owner)
        for _ in range(2):
            await owner._clinical_hardware_once()
        cur = app.canonical_runtime.sessions[sid]
        assert (cur.mode, cur.handset) == ("safety_stop", "up")
        assert owner.operator.snapshot()[key] == prior
        assert not app._active_audio


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["lift", "reader", "urgent", "replaced", "lost_fd"])
async def test_recheck_at_commit_ignores_stale_hangup(rig, ports, monkeypatch, race):
    from copy import deepcopy
    from test_clinical_light_start import ready_status
    monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", SyncedReader)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "SpaceReleased"})
        sid, app = owner.active_session_id, owner.application
        await lose_reader(rig, owner)
        before = app.canonical_runtime.sessions[sid]
        entered, resume = asyncio.Event(), asyncio.Event()
        receive = app.receive_async

        async def hold(event, *args, **kw):
            if event.source == "physical_hotplug":
                entered.set()
                await resume.wait()
            return await receive(event, *args, **kw)

        monkeypatch.setattr(app, "receive_async", hold)
        recover = asyncio.create_task(owner._clinical_hardware_once())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            await ready_status(api)
            assert not owner._lighting_diagnostics()["initial_dark_pending"]
            if race == "lift":
                owner.input_adapter.down = False
                owner._handset_physical_edge_serial += 1
            elif race == "reader":
                owner._hid_generation += 1
            elif race == "lost_fd":
                owner.input_adapter.verified = False
            elif race == "urgent":
                # An escalation during recovery must retain operator priority.
                await receive(Event("SpeechReceived", sid, 2, time.time(), "fixture", {}, "escalate"),
                              "Мне трудно дышать")
                assert owner.operator.snapshot()["alert"]["kind"] == "urgent_safety"
            else:
                app.canonical_runtime.sessions[sid] = deepcopy(before)
        finally:
            resume.set()
            await recover
        cur = app.canonical_runtime.sessions[sid]
        assert cur.mode == "safety_stop" and cur.handset == "up"
        assert not owner._lighting_diagnostics()["initial_dark_pending"]
        if race == "urgent":
            alert = owner.operator.snapshot()["alert"]
            assert alert["kind"] == "urgent_safety" and not alert["adult_acknowledged"]
        if race == "lost_fd":
            await ready_status(api)
            owner.input_adapter.verified = True
            await owner._clinical_hardware_once()
            assert sid not in app.canonical_runtime.sessions and owner.physical_hardware_ready()


@pytest.mark.parametrize("failure", [
    "healthy", "unknown", "changed", "button", "closed", "reader_error", "initial_up",
    "unknown_sync", "event_after_sync", "desynced", "repeat",
])
def test_live_hid_level_is_descriptor_bound_and_cannot_create_a_pickup(monkeypatch, failure):
    import fcntl

    edges = []
    adapter = KeyboardHIDInputAdapter("/not-opened", edges.append)
    adapter._ready, adapter._fd = True, 42
    keys = set() if failure == "initial_up" else {adapter.KEY_SPACE}
    reads = []

    def ioctl(fd, request, bitmap, mutate):
        assert fd == 42 and request == adapter._ev_iocgkey()[0]
        if failure == "unknown_sync" or (failure == "unknown" and reads):
            raise OSError("unavailable")
        reads.append(fd)
        for code in keys:
            bitmap[code // 8] |= 1 << (code % 8)
        return 0

    monkeypatch.setattr(fcntl, "ioctl", ioctl)
    adapter._sync_initial_levels()
    if failure == "changed":
        keys.clear()
    elif failure == "button":
        keys.add(2)
    elif failure == "closed":
        adapter._fd = None
    elif failure == "reader_error":
        adapter._ready = False
    elif failure == "desynced":
        adapter._desynchronized = True
    elif failure == "event_after_sync":
        adapter.feed_key(adapter.KEY_SPACE, 0)
        adapter.feed_key(adapter.KEY_SPACE, 1)
    elif failure == "repeat":
        adapter.feed_key(adapter.KEY_SPACE, 2)
    elif failure == "initial_up":
        keys.add(adapter.KEY_SPACE)
    before = list(edges)
    assert adapter.confirmed_on_hook() is (failure in {"healthy", "repeat"})
    assert edges == before
    if failure in {"healthy", "repeat"}:
        assert reads == [42, 42]
        adapter.feed_key(adapter.KEY_SPACE, 0)
        assert [event.type for event in edges] == ["SpaceReleased"]


@pytest.mark.asyncio
async def test_hid_replug_with_hook_still_up_waits_for_actual_hangup(rig, ports, monkeypatch):
    monkeypatch.setattr(SyncedReader, "down", False)
    monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", SyncedReader)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "SpaceReleased"})
        sid, app = owner.active_session_id, owner.application
        await lose_reader(rig, owner)
        await owner._clinical_hardware_once()
        assert app.canonical_runtime.sessions[sid].mode == "safety_stop"
        assert not app._active_audio
        await owner.inject_physical({"type": "SpacePressed"})
        assert sid not in app.canonical_runtime.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("other_keys", [False, True])
@pytest.mark.parametrize("mode", ["clinical", "exhibition"])
async def test_read_loop_bitmap_drain_and_next_real_edge(rig, ports, monkeypatch, other_keys, mode):
    """Run the production reader, real nonblocking pipe and PTY, fake only USB and ioctl."""
    import fcntl
    import os
    import termios
    import threading
    from dataclasses import replace
    from test_hid_dispatch_races import settle_physical_inputs
    from test_clinical_light_start import ready_status

    rig.settings = replace(rig.settings, runtime_mode=mode)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject("handset", {"state": "up"})
        app, sid = owner.application, owner.active_session_id
        first = app.canonical_runtime.sessions[sid]
        await lose_reader(rig, owner)
        previous_check = rig.usb.check_fd
        real_open, actual_ioctl = os.open, fcntl.ioctl
        rd, wr = os.pipe2(os.O_NONBLOCK)
        held, resume = threading.Event(), threading.Event()
        reads = []
        channels = []
        handset = KeyboardHIDInputAdapter.KEY_SPACE

        def open_local(path, flags, *args, **kw):
            if str(path) == str(rig.links["hid"]):
                return os.dup(rd)
            return real_open(path, flags, *args, **kw)

        def check(role, candidate, fd):
            if role == "hid":
                assert candidate == rig.usb.require("hid")
                assert os.path.samestat(os.fstat(rd), os.fstat(fd))
                channels.append(fd)
            else:
                return previous_check(role, candidate, fd)

        def ioctl(fd, op, buf, *args):
            if op == KeyboardHIDInputAdapter._ev_iocgkey()[0] and fd in channels:
                assert os.path.samestat(os.fstat(rd), os.fstat(fd))
                buf[handset // 8] |= 1 << (handset % 8)
                reads.append(fd)
                if len(reads) == 1 and other_keys:
                    send(2, 1)
                    send(2, 0)
                return 0
            if op == termios.TIOCOUTQ and reads:
                held.set()
                assert resume.wait(3)
            return actual_ioctl(fd, op, buf, *args)

        def send(code, value):
            os.write(wr, KeyboardHIDInputAdapter.EVENT_STRUCT.pack(0, 0, 1, code, value))

        monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", KeyboardHIDInputAdapter)
        monkeypatch.setattr(rig.usb, "check_fd", check)
        monkeypatch.setattr(os, "open", open_local)
        monkeypatch.setattr(fcntl, "ioctl", ioctl)
        try:
            recovery = asyncio.create_task(owner._clinical_hardware_once())
            try:
                await eventually(held.is_set)
                assert not api.state.lifecycle.admits_users()
                await ready_status(api, "checking")
            finally:
                resume.set()
                await recovery
            assert len(reads) >= 3 and len(set(reads)) == 1
            assert api.state.lifecycle.admits_users()
            assert sid not in app.canonical_runtime.sessions and not app._active_audio
            tty.receive()
            assert len(tty.lines) >= 18 and not any(tty.state.values())
            assert {int(v.split(b",")[0]) for v in tty.lines[-18:]} == set(range(18))
            send(handset, 2)
            await eventually(lambda: owner.input_adapter.diagnostics()["raw_repeats"] == 1)
            assert sid not in app.canonical_runtime.sessions
            send(handset, 0)
            await eventually(lambda: sid in app.canonical_runtime.sessions)
            assert app.canonical_runtime.sessions[sid].handset == "up"
            assert app.canonical_runtime.sessions[sid].mode != "safety_stop"
            assert first is not app.canonical_runtime.sessions[sid]
            send(handset, 1)
            await eventually(lambda: owner._handset_physical_edge_serial == 2 and
                             (sid not in app.canonical_runtime.sessions or
                              app.canonical_runtime.sessions[sid].handset == "down"))
            await settle_physical_inputs(owner)
            idle = app.canonical_runtime.sessions.get(sid)
            if mode == "clinical":
                assert idle and idle.mode == "idle" and idle.welcome_status == "cancelled"
            else:
                assert idle is None
            assert not app._active_audio
            assert not owner._physical_pending_count and not owner._handset_down_timer

            def dark():
                tty.receive()
                return not any(tty.state.values())

            await eventually(dark)
            assert not app.led.exhibition_effects.snapshot()["active"]
            assert not owner.operator.snapshot()["alerts"]
        finally:
            if isinstance(owner.input_adapter, KeyboardHIDInputAdapter):
                owner.input_adapter.close()
            await asyncio.sleep(.03)
            os.close(wr)
            os.close(rd)


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['AudioCompleted', 'AudioFailed'])
@pytest.mark.parametrize('elapsed', [0, .119, .48])
async def test_aborted_guest_welcome_does_not_relight_or_speak_on_old_timer(terminal, elapsed):
    from test_clinical_welcome_entry import Entry
    h = Entry()
    try:
        await h.send('HandsetLifted')
        ring = dict(h.app._active_audio[h.sid])
        assert ring['content_id'] == 'WELCOME_RING'
        deadline = h.state.welcome_deadline_monotonic
        h.clock = min(deadline - .001, h.clock + elapsed)
        h.app.led.advance_effects(h.clock)
        assert any(h.lighting.snapshot().values())
        result = await h.send('HandsetPlaced')
        assert result['reason'] == 'exhibition_standby'
        assert h.state.mode == 'idle' and h.state.handset == 'down'
        assert not h.app._active_audio and not any(h.lighting.snapshot().values())
        closed = dict(ring, response_id=ring['content_id'])
        h.clock = deadline + 5
        await h.app.flush_welcome_timers()
        h.app.led.advance_effects(h.clock)
        assert (await h.send(terminal, closed))['reason'] == 'stale_audio_callback'
        assert not any(h.lighting.snapshot().values()) and not h.app._active_audio
        await h.send('HandsetLifted')
        next_ring = dict(h.app._active_audio[h.sid])
        assert next_ring['playback_lease'] != ring['playback_lease']
        assert (await h.send(terminal, closed))['reason'] == 'stale_audio_callback'
        assert h.app._active_audio[h.sid] == next_ring
        h.clock = h.state.welcome_deadline_monotonic + .05
        await h.app.flush_welcome_timers()
        assert h.app._active_audio[h.sid]['content_id'] == 'PHRASE_001'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["hid", "audio", "lighting"])
@pytest.mark.parametrize("alert", [False, True])
async def test_hook_returns_down_during_whole_hub_loss_and_second_reader_change(
        rig, ports, monkeypatch, last, alert):
    monkeypatch.setattr(stand, "KeyboardHIDInputAdapter", SyncedReader)
    async with physical(rig, monkeypatch) as (api, owner, tty):
        await eventually(api.state.lifecycle.admits_users)
        await owner.inject_physical({"type": "SpaceReleased"})
        sid, app = owner.active_session_id, owner.application
        if alert:
            await app.receive_async(Event("SpeechReceived", sid, 1, time.time(), "test", {}, "emergency"),
                                    "Мне трудно дышать")
        previous = owner.operator.snapshot()["alert"]
        assert bool(previous) == alert
        # First replacement is not safe to observe.
        monkeypatch.setattr(SyncedReader, "verified", False)
        seq = await lose_reader(rig, owner)
        await owner._clinical_hardware_once()
        assert owner._hid_generation > seq
        assert app.canonical_runtime.sessions[sid].mode == "safety_stop"
        if not alert:
            assert not api.state.lifecycle.admits_users()
        monkeypatch.setattr(SyncedReader, "verified", True)
        for p in rig.parents.values():
            (p / "idProduct").rename(p / "missing")
        await owner._clinical_hardware_once()
        roles = ("hid", "audio", "lighting")
        for role in [x for x in roles if x != last] + [last]:
            p = rig.parents[role]
            (p / "devnum").write_text("32")
            (p / "missing").rename(p / "idProduct")
            await owner._clinical_hardware_once()
            if role != last:
                assert not api.state.lifecycle.admits_users()
                assert app.canonical_runtime.sessions[sid].mode == "safety_stop"
        await owner._clinical_hardware_once()
        assert not app._active_audio
        assert owner.operator.snapshot()["alert"] == previous
        if alert:
            assert app.canonical_runtime.sessions[sid].mode == "safety_stop"
            assert not previous["adult_acknowledged"]
        else:
            assert sid not in app.canonical_runtime.sessions
            assert api.state.lifecycle.admits_users()
            assert not owner.operator.snapshot()["health"]["lit_channels"]
