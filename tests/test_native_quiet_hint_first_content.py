"""Synthetic post-AEC input, real owned PCM code, fake PortAudio speaker."""
import asyncio
import json
from contextlib import asynccontextmanager
import sys
import threading
from importlib.machinery import ModuleSpec
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from app.foundation.input_adapters import NormalizedInputEvent
from app.foundation.s2s import STTResult
from app.foundation.stand import HeadlessAudioOutput, _HeadlessTurnTakingPlaybackController
from test_hid_dispatch_races import settle_physical_inputs
from test_native_chat_silence_window import HINT, SID, chat, decoded, frames

pytestmark = pytest.mark.asyncio
ASK = "На ракете можно полететь к Сатурну?"
ADDRESSED = "Мишка, почему небо синее?"
REPLY = "До Сатурна лететь долго. У него красивые кольца."
HINT_WORDS = {"Можно и помолчать.", "Можно не спешить.", "Можно и про другое. Я слушаю."}


@asynccontextmanager
async def physical_cue(tmp_path, monkeypatch, *, hold_tts=False, hold_write=None):
    async with chat(tmp_path) as (h, stand, asr, calls, reasons, spoken, tick, _, _, tap):
        app = h.app
        loop = asyncio.get_running_loop()
        tts_entered, render_release = asyncio.Event(), asyncio.Event()
        device_open, pad_entered, content_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        write_release = threading.Event()
        events, requests = [], []
        asr.answer = ASK
        synth = app.bounded_s2s.tts.synthesize

        class Model:
            supports_dialogue_json = True

            async def stream_dialogue(self, messages, request_id, cancelled, *, response_schema):
                requests.append(messages[-1]["content"])
                yield json.dumps({"type": "say", "text": REPLY}, ensure_ascii=False)

        app.bounded_s2s.llm = Model()
        app.bounded_s2s.allow_quick_replies = False

        async def render(text, *args, **kwargs):
            if text in HINT_WORDS:
                tts_entered.set()
                if hold_tts:
                    try:
                        await render_release.wait()
                    except asyncio.CancelledError:
                        # Reversible delayed provider that returns despite cancellation.
                        await render_release.wait()
            return await synth(text, *args, **kwargs)

        class Device:
            latency = .04
            time = 100.

            def __init__(self, **kw):
                # The production adapter is exercised; only PortAudio is fake.
                lease = app._active_audio.get(SID, {})
                self.hint = lease.get("content_id") == HINT

            def start(self):
                if self.hint:
                    events.append("device-start")
                    loop.call_soon_threadsafe(device_open.set)

            def write(self, data):
                has_content = bool(np.any(data))
                if self.hint:
                    label = "content" if has_content else "pad"
                    events.append(label)
                    loop.call_soon_threadsafe((content_entered if has_content else pad_entered).set)
                    if hold_write == label and not write_release.wait(6):
                        raise RuntimeError("test output release not signalled")
                return False

            def stop(self):
                pass

            def close(self):
                pass

            def abort(self):
                pass

        fake = ModuleType("sounddevice")
        fake.__spec__ = ModuleSpec("sounddevice", loader=None)
        fake.OutputStream = Device
        fake.query_devices = lambda *args: {"max_output_channels": 1}
        monkeypatch.setitem(sys.modules, "sounddevice", fake)
        from app.foundation import s2s
        monkeypatch.setattr(s2s, "_ensure_sounddevice_ready", lambda sd, *a, **kw: None)
        port = HeadlessAudioOutput()

        # Keep the production bound port callback as the authoritative path,
        # recording the existing device close/write rather than wrapping it.
        port.on_pcm_play = stand._headless_pcm_play
        port.on_asset_play = lambda *args, **kw: None
        port.on_cancel = lambda _token: stand._cancel_response_audio()
        stand.audio_output = app.audio = port
        stand.playback = _HeadlessTurnTakingPlaybackController(
            None, stand._headless_output_started, stand._headless_output_finished)
        stand.playback.leading_silence_ms = 32
        app.bounded_s2s.tts.synthesize = render
        pending = asyncio.create_task(tick(9.1))
        try:
            await asyncio.wait_for(tts_entered.wait(), 2)
            yield SimpleNamespace(h=h, stand=stand, asr=asr, calls=calls, reasons=reasons, event=events,
                 device_open=device_open, pad=pad_entered, content=content_entered,
                 render_release=render_release, write_release=write_release, pending=pending,
                 spoken=spoken, tap=tap, requests=requests)
        finally:
            render_release.set()
            write_release.set()
            result, = await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 5)
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result
            await asyncio.wait_for(asyncio.gather(*tuple(stand._response_audio_tasks), return_exceptions=True), 4)


async def utterance(case):
    await frames(case.stand, .125, 23)
    await frames(case.stand, 0., 28)


async def until(predicate, seconds=2):
    async def wait():
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.wait_for(wait(), seconds)


async def test_real_button_input_before_delayed_tts_answers_without_late_hint(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True) as c:
        lease = c.h.state.playback_lease
        assert c.h.state.active_audio_id == HINT and not c.event
        await utterance(c)
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons == ["dialogue_turn"] and c.h.state.playback_lease != lease, c.reasons
        assert c.requests == [ASK] and any("Сатурна" in line for line in c.spoken if line not in HINT_WORDS)
        assert not c.event and c.h.state.support_alert_kind is None
        c.render_release.set()
        await asyncio.wait_for(c.pending, 4)
        assert "content" not in c.event


async def test_stream_open_and_padding_not_first_hint_content(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_write="pad") as c:
        await asyncio.wait_for(c.pad.wait(), 2)
        assert c.device_open.is_set() and not c.content.is_set()
        await utterance(c)
        # A real owned stop may still be draining the blocked fake stream.
        await until(lambda: bool(c.calls))
        await asyncio.sleep(.025)
        c.write_release.set()
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons == ["dialogue_turn"] and "content" not in c.event
        assert c.requests == [ASK]


@pytest.mark.parametrize("words,expected", [
    (ASK,"chat_overlap_ignored"),
    ("Угу","chat_overlap_ignored"),
    ("same_hint","chat_overlap_ignored"),
    ("Саша, подойди сюда","chat_overlap_ignored"),
    (ADDRESSED,"dialogue_turn"),
    ("Мне трудно дышать","urgent_safety"),
    ("Мне нужна помощь","help_requested"),
])
async def test_first_actual_content_attempt_keeps_existing_overlap_and_help(tmp_path, monkeypatch, words, expected):
    async with physical_cue(tmp_path, monkeypatch, hold_write="content") as c:
        await asyncio.wait_for(c.content.wait(), 2)
        assert c.event[:3] == ["device-start", "pad", "content"]
        lease = c.h.state.playback_lease
        c.asr.answer = c.spoken[-1] if words == "same_hint" else words
        await utterance(c)
        if expected == "chat_overlap_ignored":
            await decoded(c.h, 1, c.calls, c.reasons)
            assert c.reasons[0] in [expected, "speech_addressed_elsewhere"]
            assert c.h.state.playback_lease == lease and c.h.state.support_alert_kind is None
        else:
            await until(lambda: bool(c.calls))
            c.write_release.set()
            await decoded(c.h, 1, c.calls, c.reasons)
            assert c.reasons == [expected]
            assert c.h.state.support_alert_kind == (expected if expected != "dialogue_turn" else None)


@pytest.mark.parametrize("words", ["Угу", "same_hint", "Саша, подойди сюда", "Мама сказала: «Как там ракета?»"])
async def test_unplayed_hint_does_not_respond_to_competing_speaker_or_backchannel(tmp_path, monkeypatch, words):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True) as c:
        lease = c.h.state.playback_lease
        c.asr.answer = "Можно и про другое. Я слушаю." if words == "same_hint" else words
        await utterance(c)
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons[0] in {"chat_overlap_ignored", "speech_addressed_elsewhere"}
        assert c.h.state.playback_lease == lease and not c.event and c.h.state.support_alert_kind is None
        c.render_release.set()
        await asyncio.wait_for(c.content.wait(), 2)


async def test_if_pcm_becomes_possible_during_capture_keep_conservative_overlap(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True, hold_write="content") as c:
        await frames(c.stand, .125, 17)
        c.render_release.set()
        await asyncio.wait_for(c.content.wait(), 2)
        await frames(c.stand, .25, 10)
        await frames(c.stand, 0., 28)
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons == ["chat_overlap_ignored"] and c.h.state.active_audio_id == HINT
        assert .125 in c.calls[0] and .25 in c.calls[0]


async def test_silent_endpoint_receipt_still_owns_turn_if_hint_submits_during_later_asr(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True, hold_write="content") as c:
        entered, release = asyncio.Event(), asyncio.Event()
        original = c.asr.transcribe

        class Delayed:
            async def transcribe(self, chunk, cancelled):
                entered.set()
                await release.wait()
                return await original(chunk, cancelled)

        c.h.app.s2s_audio.recognizer = Delayed()
        try:
            await utterance(c)
            await asyncio.wait_for(entered.wait(), 2)
            assert not c.event
            c.render_release.set()
            await asyncio.wait_for(c.content.wait(), 2)
        finally:
            release.set()
            c.write_release.set()
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons == ["dialogue_turn"], c.reasons
        assert c.requests == [ASK]


@pytest.mark.parametrize("boundary", ["aec", "back", "hook", "reset"])
async def test_old_prewrite_input_cannot_cross_physical_or_capture_owner_revocation(tmp_path, monkeypatch, boundary):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True) as c:
        entered, release = asyncio.Event(), asyncio.Event()
        original = c.asr.transcribe
        returned = []

        class Delayed:
            async def transcribe(self, chunk, cancelled):
                entered.set()
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
                returned.append(cancelled())
                return await original(chunk, cancelled)

        c.h.app.s2s_audio.recognizer = Delayed()
        action = None
        try:
            await utterance(c)
            await asyncio.wait_for(entered.wait(), 2)
            old_state = c.h.state
            if boundary == "aec":
                c.stand.native_echo.resets += 1
            elif boundary == "hook":
                c.stand._on_physical_input(NormalizedInputEvent("SpacePressed", {}), 1)
                action = asyncio.create_task(settle_physical_inputs(c.stand))
                await until(lambda: c.h.state is None or c.h.state.handset == "down")
            elif boundary == "back":
                action = asyncio.create_task(c.tap(7))
                await until(lambda: c.h.state is not None and c.h.state.mode == "root_menu")
            else:
                from app.foundation.domain import Event
                seq = max(old_state.last_sequence_by_source.values())+1
                action = asyncio.create_task(c.h.app.receive_async(Event("SessionReset", SID, seq,
                    c.h.app.now(), "tests", {}, "test-reset", c.h.app.monotonic_now())))
                await until(lambda: c.h.state is None or c.h.state.mode == "session_closed")
        finally:
            release.set()
            if action is not None:
                await asyncio.wait_for(action, 4)
        await until(lambda: len(returned)==1 and not c.h.app._audio_completions.get(SID))
        assert "dialogue_turn" not in c.reasons
        assert not c.event
        if boundary != "aec":
            c.render_release.set()
            await asyncio.wait_for(c.pending, 4)
            assert not c.event


async def test_true_quiet_owned_hint_still_reaches_native_content(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch) as c:
        await asyncio.wait_for(c.content.wait(), 2)
        assert not c.calls and not c.reasons and c.event == ["device-start", "pad", "content"]



async def test_other_output_owner_still_requires_existing_overlap_proof(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True) as c:
        # Models a distinct shared-backend output owner, not source ID text.
        owner = c.stand._headless_output_started(SID)
        lease = c.h.state.playback_lease
        try:
            await utterance(c)
            await decoded(c.h, 1, c.calls, c.reasons)
            assert c.reasons == ["chat_overlap_ignored"] and c.h.state.playback_lease == lease
        finally:
            c.stand._headless_output_finished(owner)


async def test_prewrite_cue_still_ignores_an_unverified_asr_hypothesis(tmp_path, monkeypatch):
    async with physical_cue(tmp_path, monkeypatch, hold_tts=True) as c:
        class Weak:
            async def transcribe(self, chunk, cancelled):
                c.calls.append(chunk.samples)
                return STTResult(ASK, .18, 0., True)

        c.h.app.s2s_audio.recognizer = Weak()
        lease = c.h.state.playback_lease
        await utterance(c)
        await decoded(c.h, 1, c.calls, c.reasons)
        assert c.reasons[0] in {"audio_retry", "chat_overlap_ignored"}
        assert c.h.state.playback_lease == lease and c.h.state.support_alert_kind is None
