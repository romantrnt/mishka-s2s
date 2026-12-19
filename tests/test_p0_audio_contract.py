from __future__ import annotations

import asyncio
import wave
from types import SimpleNamespace

import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState, FixedStoryManifest
from app.foundation.config import Settings
from app.foundation.domain import Event, PlaybackHandle
from app.foundation.s2s import PCMPlaybackResult
from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput


def test_failed_playback_requires_actual_stop():
    runtime = CanonicalRuntime()
    sid = "failed-playback"
    runtime.handle(CanonicalEvent("AnonymousStart", sid, 1, 0, "test", {}, "start", 1.0))
    state = runtime.sessions[sid]
    state.handset = "up"
    state.active_audio_id = "PHRASE_084"
    state.playback_lease = "lease-a"
    result = runtime.handle(CanonicalEvent(
        "AudioFailed", sid, 2, state.state_version, "test",
        {"response_id": "PHRASE_084", "playback_lease": "lease-a", "error_code": "device_failure"},
        "failed-a", 1.0,
    ))
    assert result["state"]["audio_status"] == "failed"
    assert any(e["type"] == "audio_stop" for e in result["effects"])


def test_verified_story_duration_owns_watchdog_budget():
    manifest = FixedStoryManifest("content/stories/fixed_manifest.json", ".")
    story = manifest.get_verified("fixed_aibolit_v1")
    assert story is not None and story["duration_ms"] > 60_000
    async def run():
        from app.foundation.stand import build_application
        app, _, _, _ = build_application(settings=Settings(profile="mock", runtime_mode="exhibition"))
        app._register_audio_lease(
            "story-timeout", "fixed_aibolit_v1", 0, "play-story", "lease-story",
            duration_ms=story["duration_ms"],
        )
        assert app._active_audio["story-timeout"]["timeout_s"] > story["duration_ms"] / 1000
        app._invalidate_audio_lease("story-timeout")
    asyncio.run(run())


def test_browser_story_command_carries_asset_path_and_original_identity():
    stand = HardwareIntegrationStand(Settings(profile="mock", hardware_mode="simulator"))
    try:
        handle = SimpleNamespace(
            session_id="original-session", generation=7, playback_id="play-1",
            playback_lease="lease-1", response_id="fixed_aibolit_v1", token=3,
        )
        stand.audio_output.play_owned(handle, "assets/stories/example.wav")
        stand._drain_device_commands()
        command = next(item for item in reversed(stand.commands) if item["type"] == "audio_play")
        payload = command["payload"]
        assert payload["session_id"] == "original-session"
        assert payload["generation"] == 7
        assert payload["playback_lease"] == "lease-1"
        assert payload["playback_id"] == "play-1"
        assert payload["asset_path"] == "assets/stories/example.wav"
        assert payload["content_kind"] == "story"
    finally:
        stand.close()


def test_headless_adapter_forwards_immutable_handle_to_physical_task():
    output = HeadlessAudioOutput()
    observed = []
    output.on_asset_play = lambda response, asset, token, offset, handle: observed.append(
        (response, asset, token, offset, handle)
    )
    handle = SimpleNamespace(
        session_id="owner", generation=4, playback_id="play-x",
        playback_lease="lease-x", response_id="PHRASE_001", token=2,
    )
    output.play_owned(handle, "voice/PHRASE_001.wav", offset_ms=500)
    assert observed == [("PHRASE_001", "voice/PHRASE_001.wav", 2, 500, handle)]


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "short.wav"
    with wave.open(str(path), "wb") as target:
        target.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        target.writeframes(b"\x64\x00" * 320)
    return str(path)


class RecordedOutput:
    """Only the output device is synthetic. WAV reads and callback routing are real."""
    def __init__(self, *, failed=False):
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.failed = failed
        self.played = []

    async def play_recorded_pcm(self, audio, current, *, start_position_samples):
        assert current()
        self.played.append(audio)
        self.entered.set()
        await self.release.wait()
        if self.failed:
            raise RuntimeError("synthetic output failure")
        return PCMPlaybackResult(start_position_samples, len(audio.samples), True, True)


async def recorded_stand(output, *, physical):
    settings = Settings(profile="mock", runtime_mode="clinical", hardware_mode="simulator",
                        headless_turn_taking=True)
    stand = HardwareIntegrationStand(settings, background_scheduler=False)
    stand.active_session_id = "sid"
    app = stand.application
    await app.receive_async(Event("HandsetLifted", "sid", 1, 1.0, "test", {}, "lift", 0.0))
    state = app.canonical_runtime.sessions["sid"]
    app._cancel_welcome_timer("sid")
    app.sessions.get("sid").current_node = state.mode = "bear_dialogue"
    assert state.interaction_open
    stand.playback = output
    if physical:
        stand.hardware_mode = "physical"
    observed = []
    original = app.receive_async

    async def receive(event):
        result = await original(event)
        if event.source == "physical_audio":
            observed.append((event, result))
        return result

    app.receive_async = receive
    return stand, observed, original


def own_repeated_recording(app, identity):
    sid = "sid"
    state = app.canonical_runtime.sessions[sid]
    token = app.sessions.get(sid).cancellation_token
    state.active_audio_id = "PHRASE_104"
    state.playback_lease = "lease-" + identity
    app._register_audio_lease(sid, state.active_audio_id, token, "play-" + identity, state.playback_lease)
    return PlaybackHandle(sid, app._session_epochs.get(sid, 0), "play-" + identity,
                          state.playback_lease, state.active_audio_id, token)


@pytest.mark.asyncio
@pytest.mark.parametrize("physical", [False, True])
@pytest.mark.parametrize("failed", [False, True])
async def test_physical_completion_uses_original_handle_after_new_playback(clip, physical, failed):
    output = RecordedOutput(failed=failed)
    stand, observed, _ = await recorded_stand(output, physical=physical)
    app = stand.application
    old = own_repeated_recording(app, "A")
    task = asyncio.create_task(stand._play_asset_audio("sid", old.response_id, clip, old.token, handle=old))
    try:
        await asyncio.wait_for(output.entered.wait(), 2)
        app._session_epochs["sid"] = old.generation + 1
        new = own_repeated_recording(app, "B")
        owner = dict(app._active_audio["sid"])
        watchdog = app._audio_timeout_tasks["sid"]
        output.release.set()
        await asyncio.wait_for(task, 2)
        assert len(output.played) == 1
        if physical:
            # The physical guard drops stale output before it reaches the application.
            assert not observed and not stand.errors
        else:
            # A late legacy callback still carries its own handle and is rejected.
            (event, result), = observed
            assert event.event_type == ("AudioFailed" if failed else "AudioCompleted")
            assert event.payload["playback_lease"] == old.playback_lease
            assert event.payload["generation"] == old.generation
            assert event.payload["playback_id"] == old.playback_id
            assert result["reason"] == "stale_audio_callback"
        assert app._active_audio["sid"] == owner
        assert app.canonical_runtime.sessions["sid"].playback_lease == new.playback_lease
        assert app._audio_timeout_tasks["sid"] is watchdog and not watchdog.done()
    finally:
        output.release.set()
        await asyncio.gather(task, return_exceptions=True)
        stand.hardware_mode = "simulator"
        await stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("late_failure", [False, True])
async def test_cancelled_recording_cannot_unmute_or_close_its_successor(monkeypatch, clip, late_failure):
    """A cancelled PortAudio call still owns its stream until the native write returns."""
    import sys
    import threading
    from importlib.machinery import ModuleSpec
    from app.foundation.stand import HEADLESS_OUTPUT_TAIL_S, _HeadlessTurnTakingPlaybackController

    loop = asyncio.get_running_loop()
    entered = [asyncio.Event(), asyncio.Event()]
    release = [threading.Event(), threading.Event()]
    streams = []

    class Stream:
        def __init__(self, **kwargs):
            self.index = len(streams)
            self.aborted = self.closed = self.drained = False
            streams.append(self)

        def start(self):
            pass

        def write(self, data):
            loop.call_soon_threadsafe(entered[self.index].set)
            if not release[self.index].wait(5):
                raise TimeoutError()
            if self.index == 0 and late_failure:
                raise OSError("old write failed")

        def abort(self):
            self.aborted = True

        def stop(self):
            self.drained = True

        def close(self):
            self.closed = True

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        __spec__=ModuleSpec("sounddevice", loader=None), OutputStream=Stream,
        query_devices=lambda *_: {"max_output_channels": 1}))
    stand, observed, _ = await recorded_stand(None, physical=True)
    app = stand.application
    queued = asyncio.Event()

    def started(sid):
        owner = stand._headless_output_started(sid)
        if len(stand._headless_output_owners) == 2:
            queued.set()
        return owner

    stand.playback = _HeadlessTurnTakingPlaybackController(None, started, stand._headless_output_finished)
    app.bounded_s2s.playback = stand.playback
    tasks = []
    try:
        for index, identity in enumerate(("A", "B")):
            handle = own_repeated_recording(app, identity)
            stand._headless_asset_play(handle.response_id, clip, handle.token, handle=handle)
            task, = stand._response_audio_tasks
            tasks.append(task)
            if index:
                await asyncio.wait_for(queued.wait(), 2)
                assert len(streams) == 1 and not streams[0].closed
                release[0].set()
            await asyncio.wait_for(entered[index].wait(), 2)
            assert not stand._headless_audio_accepting()
        assert streams[0].aborted and streams[0].closed
        assert not streams[1].closed and not observed
        assert app._active_audio["sid"]["playback_id"] == "play-B"
        assert not app._audio_timeout_tasks["sid"].done()
        release[1].set()
        await asyncio.wait_for(tasks[-1], 2)
        assert tasks[0].cancelled()
        assert streams[1].drained and streams[1].closed and not streams[1].aborted
        (event, result), = observed
        assert event.payload["playback_id"] == "play-B"
        assert result["reason"] == "dialogue_recovery_finished"
        assert not stand._headless_output_owners and not stand._headless_audio_accepting()
        await asyncio.sleep(HEADLESS_OUTPUT_TAIL_S + .02)
        assert stand._headless_audio_accepting()
    finally:
        for signal in release:
            signal.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        stand.hardware_mode = "simulator"
        await stand.aclose()


def test_story_pause_saves_physical_checkpoint_in_canonical_state():
    from app.foundation.domain import Event
    from app.foundation.stand import build_application

    async def run():
        app, _, _, _ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"))
        sid = "pause-checkpoint"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "test", {}, "lift", 0.0))
        state = app.canonical_runtime.sessions[sid]
        state.mode = "fixed_story_playing"
        state.substate = "story_playing"
        state.handset = "up"
        state.active_story_id = "fixed_aibolit_v1"
        state.expected_inputs = ["button_6", "button_7", "handset_down"]

        async def pause():
            return {"story_id": "fixed_aibolit_v1", "offset_ms": 34567}

        app.audio.pause = pause
        result = await app.receive_async(Event(
            "ButtonPressed", sid, 2, 1.0, "button", {"button_id": 6}, "pause", 0.0,
        ))
        assert result["reason"] == "story_pause_requested"
        assert app.canonical_runtime.sessions[sid].dialogue_memory.story_checkpoint == {
            "story_id": "fixed_aibolit_v1", "offset_ms": 34567,
        }

    asyncio.run(run())


def test_playback_timeout_stops_actual_output():
    from app.foundation.domain import Event
    from app.foundation.stand import build_application

    async def run():
        app, _, _, _ = build_application(settings=Settings(
            profile="mock", runtime_mode="exhibition", playback_timeout_s=0.02,
        ))
        app.monotonic_now = lambda: 0.0
        app.canonical_runtime.monotonic_now = app.monotonic_now
        sid = "timeout-stops-output"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "test", {}, "lift", 0.0))
        app.monotonic_now = lambda: 5.0
        app.canonical_runtime.monotonic_now = app.monotonic_now
        await app.flush_welcome_timers()
        assert app.audio.commands
        await asyncio.sleep(0.08)
        assert app.canonical_runtime.sessions[sid].audio_status == "failed"
        assert not app.audio.commands
        assert not app._active_audio.get(sid)

    asyncio.run(run())


def test_story_resume_uses_new_owned_playback_and_remaining_duration():
    from app.foundation.domain import Event
    from app.foundation.stand import build_application

    async def run():
        app, _, _, _ = build_application(settings=Settings(
            profile="mock", runtime_mode="clinical", playback_timeout_s=0.02,
        ))
        sid = "resume-owner"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "test", {}, "lift", 0.0))
        state = app.canonical_runtime.sessions[sid]
        state.mode = "story_resume_announcement"
        state.handset = "up"
        state.active_story_id = "fixed_aibolit_v1"
        state.active_audio_id = "PHRASE_064"
        state.playback_lease = "announcement"
        state.dialogue_memory.story_checkpoint = {
            "story_id": "fixed_aibolit_v1", "offset_ms": 30000,
        }
        # Synthetic admitted continuation; exercise the new lease and remaining watchdog.
        state.story_checkpoint_confirmed = True
        result = await app._receive_canonical_event(Event(
            "AudioCompleted", sid, 2, 1.0, "test",
            {"response_id": "PHRASE_064", "playback_lease": "announcement"},
            "resume", 0.0,
        ))
        assert result["reason"] == "story_resumed_after_prompt"
        resumed = next(e for e in result["outputs"] if e["type"] == "story_audio_resume")
        lease = app._active_audio[sid]
        assert resumed["playback_id"] == lease["playback_id"]
        assert lease["content_id"] == "fixed_aibolit_v1"
        assert lease["timeout_s"] > 60
        assert app.audio.commands[-1]["offset_ms"] == 30000
        app._invalidate_audio_lease(sid)

    asyncio.run(run())


async def check_repeated_callbacks(clip, *, failed):
    output = RecordedOutput(failed=failed)
    output.release.set()
    stand, observed, receive = await recorded_stand(output, physical=True)
    app = stand.application
    try:
        for index, identity in enumerate(("A", "B"), 1):
            handle = own_repeated_recording(app, identity)
            if index == 2:
                late = await receive(observed[0][0])
                assert late["reason"] == "stale_audio_callback"
                assert app._active_audio["sid"]["playback_lease"] == handle.playback_lease
            await stand._play_asset_audio("sid", handle.response_id, clip, handle.token, handle=handle)
            assert len(output.played) == len(observed) == index
            event, result = observed[-1]
            assert event.event_type == ("AudioFailed" if failed else "AudioCompleted")
            assert event.payload["playback_id"] == handle.playback_id
            assert event.payload["playback_lease"] == handle.playback_lease
            assert result["reason"] == ("dialogue_recovery_failed" if failed else "dialogue_recovery_finished")
            assert app.canonical_runtime.sessions["sid"].audio_open
            assert "sid" not in app._active_audio
        assert observed[0][0].correlation_id != observed[1][0].correlation_id
    finally:
        stand.hardware_mode = "simulator"
        await stand.aclose()


@pytest.mark.asyncio
async def test_two_real_physical_callbacks_reach_canonical_with_distinct_execution_ids(clip):
    await check_repeated_callbacks(clip, failed=False)


def test_late_lifecycle_for_repeated_phrase_cannot_mark_new_effect():
    from app.foundation.stand import build_application

    app, _, _, _ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"))
    newer = {
        "type": "speak", "phrase_id": "PHRASE_084", "session_id": "sid",
        "generation": 2, "playback_id": "play-B", "playback_lease": "lease-B",
        "audio_status": "queued",
    }
    app.last_canonical_effects = [newer]
    app._session_epochs['sid'] = 2
    app._active_audio['sid'] = {'content_id': 'PHRASE_084', 'token': 7, 'generation': 2,
                              'playback_id': 'play-B', 'playback_lease': 'lease-B'}
    app.canonical_runtime.sessions['sid'] = CanonicalState('sid', handset='up',
        active_audio_id='PHRASE_084', playback_lease='lease-B')
    app._mark_audio_effect_lifecycle(
        "PHRASE_084", "finished", session_id="sid", generation=2,
        playback_id="play-A", playback_lease="lease-A",
    )
    assert newer["audio_status"] == "queued"
    app._mark_audio_effect_lifecycle("PHRASE_084", "finished")
    assert newer["audio_status"] == "queued"
    app._mark_audio_effect_lifecycle(
        "PHRASE_084", "finished", session_id="sid", generation=2,
        playback_id="play-B", playback_lease="lease-B",
    )
    assert newer["audio_status"] == "finished"
    app._session_epochs['sid'] = 3
    assert not app._mark_audio_effect_lifecycle('PHRASE_084', 'playing', session_id='sid',
        generation=2, playback_id='play-B', playback_lease='lease-B')
    assert newer['audio_status'] == 'finished', 'historical effect is not callback authority after epoch loss'


def test_browser_lifecycle_route_rejects_stale_and_unidentified_execution():
    from fastapi.testclient import TestClient
    from app.foundation.stand import create_stand_app

    api = create_stand_app(Settings(
        profile="mock", hardware_mode="simulator", stand_access_token="test-token",
        mutation_auth_policy="token_required",
    ))
    api.state.lifecycle = None
    stand = api.state.stand
    newer = {
        "type": "speak", "phrase_id": "PHRASE_084", "session_id": "browser-sid",
        "generation": 3, "playback_id": "browser-B", "playback_lease": "browser-lease-B",
        "audio_status": "queued",
    }
    stand.remote_devices.admits_users = lambda: True  # This test assumes only callback transport readiness.
    try:
        with TestClient(api) as client:
            stand.application.last_canonical_effects = [newer]
            stand.application._session_epochs['browser-sid'] = 3
            stand.application._active_audio['browser-sid'] = {
                'content_id': 'PHRASE_084', 'token': 7, 'generation': 3,
                'playback_id': 'browser-B', 'playback_lease': 'browser-lease-B'}
            stand.application.canonical_runtime.sessions['browser-sid'] = CanonicalState('browser-sid',
                handset='up', active_audio_id='PHRASE_084', playback_lease='browser-lease-B')
            client.headers.update({"x-stand-token": "test-token"})
            old = client.post("/stand/audio/lifecycle", json={
                "session_id": "browser-sid", "response_id": "PHRASE_084",
                "generation": 3, "playback_id": "browser-A",
                "playback_lease": "browser-lease-A", "status": "finished",
            })
            assert old.status_code == 200, (old.status_code, old.json())
            assert old.json().get("reason") == "stale_audio_lifecycle", old.json()
            assert newer["audio_status"] == "queued"
            missing = client.post("/stand/audio/lifecycle", json={
                "response_id": "PHRASE_084", "status": "finished",
            })
            assert missing.status_code == 422
            assert newer["audio_status"] == "queued"
            valid = client.post("/stand/audio/lifecycle", json={
                "session_id": "browser-sid", "response_id": "PHRASE_084",
                "generation": 3, "playback_id": "browser-B",
                "playback_lease": "browser-lease-B", "status": "playing",
            })
            assert valid.json()["audio_status"] == "playing"
            assert newer["audio_status"] == "playing"
    finally:
        stand.close()


def test_browser_pause_checkpoint_route_requires_exact_paused_playback_and_generation():
    from fastapi.testclient import TestClient
    from app.foundation.stand import create_stand_app

    api = create_stand_app(Settings(
        profile="mock", hardware_mode="simulator", stand_access_token="test-token",
        mutation_auth_policy="token_required",
    ))
    api.state.lifecycle = None
    stand = api.state.stand
    stand.remote_devices.admits_users = lambda: True  # This test assumes only callback transport readiness.
    app = stand.application
    sid = "browser-checkpoint"
    payload = {
        "session_id": sid, "story_id": "fixed_aibolit_v1",
        "playback_id": "old-play", "playback_lease": "old-lease",
        "generation": 3, "offset_ms": 34567,
    }
    try:
        with TestClient(api) as client:
            app.canonical_runtime.handle(CanonicalEvent(
                "AnonymousStart", sid, 1, 0, "test", {}, "start", 1.0,
            ))
            state = app.canonical_runtime.sessions[sid]
            state.mode = "story_pause_announcement"
            state.handset = "up"
            state.active_story_id = "fixed_aibolit_v1"
            app._session_epochs[sid] = 3
            app._paused_story_playback = {sid: {
                "content_id": "fixed_aibolit_v1", "playback_id": "old-play",
                "playback_lease": "old-lease", "generation": 3,
            }}
            client.headers.update({"x-stand-token": "test-token"})
            accepted = client.post("/stand/audio/checkpoint", json=payload)
            assert accepted.json()["reason"] == "story_checkpoint_updated"
            assert state.dialogue_memory.story_checkpoint["offset_ms"] == 34567
            duplicate = client.post("/stand/audio/checkpoint", json=payload)
            assert duplicate.json()["reason"] == "stale_story_checkpoint"
            assert state.dialogue_memory.story_checkpoint["offset_ms"] == 34567
            app._paused_story_playback[sid] = {
                "content_id": "fixed_aibolit_v1", "playback_id": "new-play",
                "playback_lease": "new-lease", "generation": 3,
            }
            delayed = client.post("/stand/audio/checkpoint", json={**payload, "offset_ms": 90000})
            assert delayed.json()["reason"] == "stale_story_checkpoint"
            app._session_epochs[sid] = 4
            after_hangup = client.post("/stand/audio/checkpoint", json={
                **payload, "playback_id": "new-play", "playback_lease": "new-lease",
            })
            assert after_hangup.json()["reason"] == "stale_story_checkpoint"
    finally:
        stand.close()


def test_browser_callback_route_accepts_two_executions_of_same_phrase_once_each():
    from fastapi.testclient import TestClient
    from app.foundation.stand import create_stand_app

    api = create_stand_app(Settings(
        profile="mock", runtime_mode="clinical", hardware_mode="simulator",
        stand_access_token="test-token", mutation_auth_policy="token_required",
    ))
    api.state.lifecycle = None
    stand = api.state.stand
    stand.remote_devices.admits_users = lambda: True  # This test assumes only callback transport readiness.
    app = stand.application
    sid = "browser-repeated-callback"
    try:
        with TestClient(api) as client:
            app.canonical_runtime.handle(CanonicalEvent(
                "AnonymousStart", sid, 1, 0, "test", {}, "start", 1.0,
            ))
            state = app.canonical_runtime.sessions[sid]
            state.mode = "wellbeing_check"
            state.handset = "up"
            client.headers.update({"x-stand-token": "test-token"})
            for identity in ("A", "B"):
                state.active_audio_id = "PHRASE_084"
                state.playback_lease = "lease-" + identity
                app._active_audio[sid] = {
                    "content_id": "PHRASE_084", "token": 0,
                    "playback_id": "play-" + identity,
                    "playback_lease": "lease-" + identity, "generation": 0,
                }
                payload = {
                    "session_id": sid, "response_id": "PHRASE_084", "token": 0,
                    "playback_id": "play-" + identity,
                    "playback_lease": "lease-" + identity, "generation": 0,
                }
                accepted = client.post("/stand/audio/completed", json=payload)
                assert accepted.json()["reason"] != "idempotent_duplicate"
                assert accepted.json()["reason"] != "stale_audio_callback"
                if identity == "A":
                    first_payload = payload
                else:
                    assert client.post("/stand/audio/completed", json=first_payload).json()["reason"].startswith("stale_")
                assert client.post("/stand/audio/completed", json=payload).json()["reason"].startswith("stale_")
            seen = state.seen_correlations
            assert "browser-audio-complete:play-A" in seen
            assert "browser-audio-complete:play-B" in seen
    finally:
        stand.close()


def test_repeated_watchdog_failures_use_playback_execution_correlation():
    from app.foundation.domain import Event
    from app.foundation.stand import build_application

    async def run():
        app, _, _, _ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"))
        sid = "watchdog-repeat"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "test", {}, "lift", 0.0))
        state = app.canonical_runtime.sessions[sid]
        state.mode = "wellbeing_check"
        state.handset = "up"
        observed = []
        original_receive = app.receive_async

        async def capture(event):
            result = await original_receive(event)
            if event.source == "audio_watchdog":
                observed.append((event, result))
            return result

        app.receive_async = capture
        for identity in ("A", "B"):
            state.active_audio_id = "PHRASE_084"
            state.playback_lease = "lease-" + identity
            app._active_audio[sid] = {
                "content_id": "PHRASE_084", "token": 0,
                "playback_id": "play-" + identity,
                "playback_lease": "lease-" + identity, "generation": 0,
            }
            await app._audio_playback_watchdog(
                sid, "PHRASE_084", 0, "play-" + identity,
                "lease-" + identity, 0, 0.001,
            )
        assert len(observed) == 2
        assert observed[0][0].correlation_id != observed[1][0].correlation_id
        assert observed[0][1]["reason"] != "idempotent_duplicate"
        assert observed[1][1]["reason"] != "idempotent_duplicate"

    asyncio.run(run())


@pytest.mark.asyncio
async def test_two_physical_failures_for_repeated_phrase_have_distinct_canonical_ids(clip):
    await check_repeated_callbacks(clip, failed=True)


def test_browser_pause_effect_retains_only_paused_story_execution_until_checkpoint():
    from app.foundation.domain import Event
    from app.foundation.stand import build_application

    async def run():
        app, _, _, _ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"))
        sid = "pause-command-owner"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "test", {}, "lift", 0.0))
        state = app.canonical_runtime.sessions[sid]
        state.mode = "fixed_story_playing"
        state.handset = "up"
        state.active_story_id = "fixed_aibolit_v1"
        state.expected_inputs = ["button_6", "button_7", "handset_down"]
        app._active_audio[sid] = {
            "content_id": "fixed_aibolit_v1", "token": 2,
            "playback_id": "story-play", "playback_lease": "story-lease",
            "generation": app._session_epochs.get(sid, 0),
        }
        app.audio.pause = lambda: None
        await app.receive_async(Event(
            "ButtonPressed", sid, 2, 1.0, "button", {"button_id": 6}, "pause", 0.0,
        ))
        assert app._paused_story_playback[sid]["playback_id"] == "story-play"
        assert app._paused_story_playback[sid]["playback_lease"] == "story-lease"
        await app.receive_async(Event("HandsetPlaced", sid, 3, 1.0, "handset", {}, "down", 0.0))
        assert sid not in app._paused_story_playback

    asyncio.run(run())


def test_each_declared_audio_effect_has_lease_and_support_uses_actual_phrase_id():
    runtime = CanonicalRuntime()
    sid = "multi-audio-owner"
    runtime.handle(CanonicalEvent("AnonymousStart", sid, 1, 0, "test", {}, "start", 1.0))
    state = runtime.sessions[sid]
    state.mode = "visual_welcome"
    state.profile_status = "identified"
    state.display_name = "Миша"
    first = runtime.handle(CanonicalEvent(
        "HandsetLifted", sid, 2, state.state_version, "test", {}, "lift", 1.0,
    ))
    spoken = [e for e in first["effects"] if e["type"] in {"speak", "speak_dynamic"}]
    assert len(spoken) == 1
    assert all(e.get("playback_lease") for e in spoken)
    assert spoken[0]["type"] == "speak_dynamic" and spoken[0]["personalized"]
    assert state.active_audio_id == "dynamic"
    state.mode = "root_menu"
    second = runtime.handle(CanonicalEvent(
        "ButtonPressed", sid, 3, state.state_version, "test",
        {"button_id": 5}, "help", 1.0,
    ))
    support = next(e for e in second["effects"] if e["type"] == "dialogue_prompt")
    assert support["content_id"] == "HELP_INTRO"
    assert support["playback_lease"] != spoken[0]["playback_lease"]
    assert state.active_audio_id == "HELP_INTRO"
