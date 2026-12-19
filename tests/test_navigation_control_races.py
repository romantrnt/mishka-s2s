"""Real WS control admission; delayed synthetic TTS, no models or devices."""
import asyncio

import pytest

from app.foundation.s2s import AudioChunk
from story_catalogue_fixtures import tiny_stories
from test_browser_capture_lifecycle import until
from test_button_input_ownership import setup
from app.foundation.domain import Event


class HeldFirstSpeech:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []

    async def synthesize(self, text, token, cancelled):
        self.calls.append(text)
        if len(self.calls) == 1:
            self.entered.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                # Native work may finish after its coroutine lost ownership.
                await self.release.wait()
        return AudioChunk((.1,) * 240, 24000, token)

    async def convert_private(self, audio, cancelled):
        return audio


def enqueue(h, ws, button, edge, gesture, request, *, protocol="simulator"):
    payload = {
        "type": "simulator_action", "action": "button", "button_id": button,
        "press": edge, "gesture_id": gesture, "request_id": request,
        "epoch": h.stand.remote_devices.epoch,
    }
    if protocol == "omitted-press":
        assert edge == "press"
        payload.pop("press")  # The public simulator contract defaults to press.
    elif protocol == "legacy":
        payload = {"type": "button" if edge == "press" else "button_released",
                   "button_id": button, "gesture_id": gesture, "request_id": request}
    ws.messages.put_nowait(payload)


def ack(ws, request, *, terminal=False):
    return next((item for item in ws.sent
        if item.get("type") == "button_ack" and item.get("request_id") == request
        and (not terminal or item.get("stage") in {"completed", "rejected"})), None)


async def pending_story_menu(tmp_path):
    h = await setup()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    state = h.app.canonical_runtime.sessions[h.sid]
    state.mode = h.app.sessions.get(h.sid).current_node = "root_menu"
    state.active_audio_id = state.playback_lease = None
    speech = HeldFirstSpeech()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = speech
    ws, _ = await h.connect()
    enqueue(h, ws, 2, "press", "enter-stories", "enter-stories")
    await asyncio.wait_for(speech.entered.wait(), 3)
    assert h.app.canonical_runtime.sessions[h.sid].mode == "fixed_story_menu"
    assert not ack(ws, "enter-stories", terminal=True)
    return h, ws, speech


@pytest.mark.asyncio
@pytest.mark.parametrize("choice_protocol", ["simulator", "omitted-press"])
async def test_queued_story_choice_cannot_become_a_root_action_after_back(tmp_path, choice_protocol):
    h, ws, speech = await pending_story_menu(tmp_path)
    try:
        enqueue(h, ws, 2, "release", "enter-stories", "enter-release")
        enqueue(h, ws, 7, "press", "back", "back")
        enqueue(h, ws, 7, "release", "back", "back-release")
        enqueue(h, ws, 1, "press", "old-story-choice", "old-choice", protocol=choice_protocol)
        enqueue(h, ws, 1, "release", "old-story-choice", "old-release")
        await until(lambda: ack(ws, "old-release"))
        assert h.app.canonical_runtime.sessions[h.sid].mode == "fixed_story_menu"
        speech.release.set()
        await until(lambda: ack(ws, "old-release", terminal=True))
        state = h.app.canonical_runtime.sessions[h.sid]
        assert state.mode == "root_menu", (
            "A press queued in the story menu was reinterpreted in the root menu",
            state.mode, ack(ws, "old-choice", terminal=True),
        )
        assert state.active_game_id is None and not state.accepted_buttons_down
    finally:
        speech.release.set()
        await h.close()


@pytest.mark.asyncio
async def test_scene_change_during_transport_wait_rejects_press_before_admission(tmp_path):
    h, ws, speech = await pending_story_menu(tmp_path)
    waiting, release = asyncio.Event(), asyncio.Event()
    original = h.stand.remote_devices.before_input

    async def delayed_input(kind, payload):
        if kind == "button" and payload.get("button_id") == 1:
            waiting.set()
            await release.wait()
        return await original(kind, payload)

    try:
        speech.release.set()
        await until(lambda: ack(ws, "enter-stories", terminal=True))
        assert ack(ws, "enter-stories", terminal=True)["reason"] not in {
            "stale_input_scene", "stale_session_generation", "stale_button_owner"}
        enqueue(h, ws, 2, "release", "enter-stories", "enter-release")
        await until(lambda: ack(ws, "enter-release", terminal=True))
        h.stand.remote_devices.before_input = delayed_input
        enqueue(h, ws, 1, "press", "waiting-story-choice", "waiting-choice")
        enqueue(h, ws, 1, "release", "waiting-story-choice", "waiting-release")
        await asyncio.wait_for(waiting.wait(), 3)
        assert h.app.canonical_runtime.sessions[h.sid].mode == "fixed_story_menu"
        # Another admitted ingress (e.g. physical key) changes the scene while
        # this WS press is past the queue check but before canonical admission.
        for sequence, kind in enumerate(("ButtonPressed", "ButtonReleased"), 1):
            await h.app.receive_async(Event(kind, h.sid, sequence, 1., "other-input",
                {"button_id": 7}, f"other-input:{sequence}"))
        assert h.app.canonical_runtime.sessions[h.sid].mode == "root_menu"
        release.set()
        await until(lambda: ack(ws, "waiting-release", terminal=True))
        state = h.app.canonical_runtime.sessions[h.sid]
        assert state.mode == "root_menu", (
            "Scene ownership expired after queue check but before admission",
            state.mode, ack(ws, "waiting-choice", terminal=True),
        )
        assert state.active_game_id is None and not state.accepted_buttons_down
    finally:
        speech.release.set()
        release.set()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["simulator", "legacy"])
async def test_same_socket_old_button_queue_cannot_navigate_a_new_visit(tmp_path, protocol):
    h, ws, speech = await pending_story_menu(tmp_path)
    try:
        enqueue(h, ws, 2, "release", "enter-stories", "enter-release")
        enqueue(h, ws, 1, "press", "old-story-choice", "old-choice", protocol=protocol)
        enqueue(h, ws, 1, "release", "old-story-choice", "old-release", protocol=protocol)
        await until(lambda: ack(ws, "old-release"))
        old_epoch = h.app._session_epochs.get(h.sid, 0)
        ws.messages.put_nowait({"type": "handset", "state": "down"})
        await until(lambda: not getattr(h.app.canonical_runtime.sessions.get(h.sid), "interaction_open", False))
        ws.messages.put_nowait({"type": "handset", "state": "up"})
        await until(lambda: getattr(h.app.canonical_runtime.sessions.get(h.sid), "interaction_open", False))
        h.app._cancel_welcome_timer(h.sid)
        state = h.app.canonical_runtime.sessions[h.sid]
        expected_mode, expected_version = state.mode, state.state_version
        assert h.app._session_epochs.get(h.sid, 0) != old_epoch
        assert h.stand.hub.is_owner(ws)
        speech.release.set()
        await until(lambda: ack(ws, "old-release", terminal=True))
        state = h.app.canonical_runtime.sessions[h.sid]
        assert (state.mode, state.state_version) == (expected_mode, expected_version), (
            "The old visit's queued edge mutated the new visit on the same socket",
            expected_mode, state.mode, ack(ws, "old-choice", terminal=True),
        )
        assert not state.accepted_buttons_down
    finally:
        speech.release.set()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["simulator", "legacy"])
async def test_same_socket_can_cancel_authored_preparation_before_provider_finishes(protocol):
    h = await setup()
    h.app._owned_menu_voice_capable = lambda: False
    state = h.app.canonical_runtime.sessions[h.sid]
    state.mode = h.app.sessions.get(h.sid).current_node = "root_menu"
    state.active_audio_id = state.playback_lease = None
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = h.app.bounded_s2s.response_validator.validate_trusted

    async def held_preparation(*args, **kwargs):
        if entered.is_set():
            return await original(*args, **kwargs)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            await release.wait()
        return await original(*args, **kwargs)

    try:
        ws, _ = await h.connect()
        enqueue(h, ws, 3, "press", "authored-menu", "authored-menu")
        enqueue(h, ws, 3, "release", "authored-menu", "authored-menu-release")
        await until(lambda: ack(ws, "authored-menu-release", terminal=True))
        assert state.mode == "personal_story_theme"
        h.app.bounded_s2s.response_validator.validate_trusted = held_preparation
        enqueue(h, ws, 1, "press", "choose-authored", "choose-authored")
        await asyncio.wait_for(entered.wait(), 3)
        assert state.mode == "personal_story_generating"
        render_job = next(iter(h.app._personal_story_jobs))
        enqueue(h, ws, 1, "release", "choose-authored", "choose-authored-release")
        enqueue(h, ws, 7, "press", "cancel-authored", "cancel-authored", protocol=protocol)
        enqueue(h, ws, 7, "release", "cancel-authored", "cancel-authored-release", protocol=protocol)
        await until(lambda: ack(ws, "cancel-authored-release"))
        # The provider remains blocked: cancellation must overtake preparation.
        try:
            await asyncio.wait_for(until(lambda: state.mode == "root_menu"), 1)
        except TimeoutError:
            pytest.fail("Same-WS cancel remained queued behind authored preparation")
        assert not release.is_set() and not render_job.done()
        await asyncio.wait_for(cancelled.wait(), 1)
        await until(lambda: ack(ws, "cancel-authored-release", terminal=True))
        await until(lambda: ack(ws, "cancel-authored", terminal=True))
        assert not ack(ws, "cancel-authored", terminal=True).get("error")
        assert not state.accepted_buttons_down and not h.app._personal_stories
        release.set()
        await asyncio.wait_for(asyncio.gather(render_job, return_exceptions=True), 3)
        await until(lambda: ack(ws, "choose-authored", terminal=True))
        assert state.mode == "root_menu" and not h.app._personal_stories
        assert not any(item.get("type") == "audio_pcm_output"
            and item.get("playback", {}).get("response_id") == "PERSONAL_STORY" for item in ws.sent)
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_hangup_overtakes_a_blocked_return_cue_after_authored_cancel():
    h = await setup()
    h.app._owned_menu_voice_capable = lambda: False
    state = h.app.canonical_runtime.sessions[h.sid]
    state.mode = h.app.sessions.get(h.sid).current_node = "root_menu"
    state.active_audio_id = state.playback_lease = None
    state.root_menu_entered = True  # A return cue follows a previously entered Home.
    preparing, release_preparation = asyncio.Event(), asyncio.Event()
    cue_started, release_cue = asyncio.Event(), asyncio.Event()
    original = h.app.bounded_s2s.response_validator.validate_trusted

    async def held_stage(text, *args, **kwargs):
        if "Ты в главном меню." in text:
            cue_started.set()
            gate = release_cue
        elif not preparing.is_set():
            preparing.set()
            gate = release_preparation
        else:
            return await original(text, *args, **kwargs)
        try:
            await gate.wait()
        except asyncio.CancelledError:
            await gate.wait()
        return await original(text, *args, **kwargs)

    try:
        ws, _ = await h.connect()
        enqueue(h, ws, 3, "press", "authored-menu", "authored-menu")
        enqueue(h, ws, 3, "release", "authored-menu", "authored-menu-release")
        await until(lambda: ack(ws, "authored-menu-release", terminal=True))
        h.app.bounded_s2s.response_validator.validate_trusted = held_stage
        enqueue(h, ws, 1, "press", "choose-authored", "choose-authored")
        await asyncio.wait_for(preparing.wait(), 3)
        enqueue(h, ws, 1, "release", "choose-authored", "choose-authored-release")
        enqueue(h, ws, 7, "press", "cancel-authored", "cancel-authored")
        enqueue(h, ws, 7, "release", "cancel-authored", "cancel-authored-release")
        await asyncio.wait_for(cue_started.wait(), 3)
        assert state.mode == "root_menu" and not release_cue.is_set()
        ws.messages.put_nowait({"type": "handset", "state": "down"})
        try:
            await asyncio.wait_for(until(lambda: not getattr(
                h.app.canonical_runtime.sessions.get(h.sid), "interaction_open", False)), 1)
        except TimeoutError:
            pytest.fail("Return-cue rendering blocked same-WS handset-down")
        assert not release_preparation.is_set() and not release_cue.is_set()
        release_preparation.set()
        release_cue.set()
        await until(lambda: ack(ws, "cancel-authored-release", terminal=True))
        current = h.app.canonical_runtime.sessions.get(h.sid)
        assert not getattr(current, "accepted_buttons_down", [])
        assert not h.app._personal_stories and not h.app._active_audio
        assert not any(item.get("type") == "audio_pcm_output"
            and item.get("playback", {}).get("response_id") in {"PERSONAL_STORY", "SECTION_ROOT"}
            for item in ws.sent)
    finally:
        release_preparation.set()
        release_cue.set()
        await h.close()
