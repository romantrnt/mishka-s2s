"""Clinic chooser -> conversation -> physical output interrupted by a synthetic request."""
from importlib.machinery import ModuleSpec
import sys
from types import SimpleNamespace

import pytest

from app.foundation.domain import PlaybackHandle
from app.foundation.s2s import AudioChunk, SoundDevicePlaybackController
from test_home_mixed_help_request import events
from test_live_input_safety_regression import wire_gate
from test_opening_subject_boundaries import prepare, drain


@pytest.mark.asyncio
@pytest.mark.parametrize("spoken, reason, notice", [
    ("Мне больно", "ambiguous_pain_clarify", "ambiguous_distress"),
    ("Мне плохо", "concern_dialogue_empathy", "child_complaint"),
    ("Позови взрослого", "help_requested", "help_requested")
], ids=["clarification", "complaint", "urgent"])
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("entry", [1, 2, 3, "date", "weather", "chat"])
async def test_notice_or_urgent_request_stops_an_inflight_public_reply(tmp_path, monkeypatch, card, entry, spoken, reason, notice):
    h, sent = await prepare(tmp_path, monkeypatch, card)
    writes = []

    class Stream:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

        def write(self, samples):
            writes.append(len(samples))

        stop = close = abort = start

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        OutputStream=Stream, __spec__=ModuleSpec('sounddevice', loader=None),
        query_devices=lambda *_: dict(max_output_channels=1)))
    player = SoundDevicePlaybackController()
    try:
        if entry == "chat":
            await h.key(6)
        else:
            await h.key(4)
            assert h.state.mode == "support_menu"
            await h.key(entry if isinstance(entry, int) else 2)
        assert h.state.mode == "bear_dialogue"
        if entry in {"date", "weather"}:
            await drain(h)
            h.harness.clock.advance(1)
            await h.harness.speech_result("Какая сегодня погода?" if entry == "weather" else "Какое сегодня число?")
        old = dict(h.app._active_audio["stand"])
        assert old["content_id"] == {1: "CLINIC_INTRO", "date": "TYPED_DATE",
                                     "weather": "TYPED_WEATHER"}.get(entry, "DIALOGUE_INTRO")
        handle = PlaybackHandle("stand", old["generation"], old["playback_id"],
                                old["playback_lease"], old["content_id"], old["token"])
        binding = (h.state.profile_ref, h.state.identity_request_id)
        player.active_token = handle.token
        io = player._run_io
        outcomes = []
        h.app.safety_classifier = wire_gate({"severity": "none", "confidence": .99})

        async def between_writes(operation):
            result = await io(operation)
            if writes and not outcomes:
                outcomes.append((await h.harness.speech_result(spoken))["reason"])
            return result

        player._run_io = between_writes
        assert h.stand._pcm_owner_current(handle, binding)
        outcome = await player.play_owned_pcm(AudioChunk((.08,) * 8192, 16000, handle.token, "stand"),
                                               lambda: h.stand._pcm_owner_current(handle, binding))
        urgent = spoken.startswith("Позови")
        assert outcomes == [reason]
        assert events(h) == [("alert_opened" if urgent else "support_notice", notice)]
        if urgent or notice == "ambiguous_distress":
            assert not sent
        assert writes == [2000] and not outcome.completed
        assert not h.stand._pcm_owner_current(handle, binding)
        assert h.state.playback_lease != handle.playback_lease
        new = dict(h.app._active_audio.get("stand", {}))
        await h.done(old)
        assert h.app._active_audio.get("stand", {}) == new
        assert h.state.mode == ("safety_stop" if urgent else "bear_dialogue")
    finally:
        await player.stop()
        await h.close()
