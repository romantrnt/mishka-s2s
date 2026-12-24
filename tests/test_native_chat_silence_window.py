"""Headset-shaped synthetic PCM/HID with the real app timer; no devices/providers."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import numpy as np
import pytest

from app.foundation.input_adapters import NormalizedInputEvent
from app.foundation.s2s import EnergyVADAdapter, STTResult
from test_headless_capture_discontinuity import Frontend, frames, settled
from test_hid_dispatch_races import settle_physical_inputs
from test_physical_menu_repeat_guard import native_home

pytestmark = pytest.mark.asyncio
SID = "stand"
HINT = "DIALOGUE_RECOVERY"


@asynccontextmanager
async def chat(tmp_path, *, finish=True, worker=True):
    async with native_home(tmp_path, lifted=True) as (h, _, _, tap):
        app, stand = h.app, h.stand
        rendered = app.bounded_s2s.tts.texts
        await tap(6)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
        if finish:
            await h.done()
            assert h.state.active_audio_id is None
        remote = stand.remote_devices
        stand.remote_devices = None  # Real headset ingress, not the remote simulator wrapper.
        stand.hardware_mode = "physical"
        stand.native_echo = Frontend()
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        stand._headless_audio_status = {"state": "active"}
        app.s2s_audio.config = replace(app.s2s_audio.config,
            vad_threshold=.45, vad_continue_threshold=.28, vad_silence_ms=250, min_speech_ms=200,
            max_speech_ms=12000, max_buffer_seconds=15)
        app.s2s_audio.vad = EnergyVADAdapter()
        calls, reasons, jobs = [], [], []

        class ASR:
            answer = "Мне интересны космические корабли"

            async def transcribe(self, chunk, cancelled):
                calls.append(chunk.samples)
                return STTResult(self.answer, .99, 0.)

        async def observe(_sid, result):
            reasons.append(result["reason"])

        app.s2s_audio.recognizer = asr = ASR()
        app.audio_update_hook = observe

        def start_worker():
            jobs.append(asyncio.create_task(stand._headless_audio_worker()))

        if worker:
            start_worker()

        def enqueue(amplitude, length):
            for _ in range(length):
                stand._enqueue_headless_audio_frame(np.full(512, amplitude, np.float32),
                                                    stand._headless_frame_owner())

        async def tick(seconds):
            # Real monitor uses this pair; fake monotonic time only.
            h.harness.clock.advance(seconds)
            await app.expire_engagement_sessions()
            await app.flush_dialogue_hints()

        try:
            yield h, stand, asr, calls, reasons, rendered, tick, enqueue, start_worker, tap
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            stand.hardware_mode = "simulator"
            stand.remote_devices = remote
            stand.native_echo = None


async def decoded(h, count, calls, reasons):
    for _ in range(600):
        if len(calls) == count and reasons and not h.app._audio_completions.get(SID):
            return
        await asyncio.sleep(.005)
    raise AssertionError((len(calls), reasons))


async def test_real_key_and_quiet_preserve_existing_hints_without_nag_loop(tmp_path):
    async with chat(tmp_path, finish=False) as (h, stand, _, calls, _, spoken, tick, *rest):
        count = len(spoken)
        await tick(9)
        assert h.state.active_audio_id == "DIALOGUE_INTRO" and len(spoken) == count
        await h.done()
        await frames(stand, 0., 18)
        await tick(6.9)
        assert not h.state.active_audio_id and len(spoken) == count
        await tick(2.2)  # Existing band-specific 7/8/9 s, after actual terminal.
        assert h.state.active_audio_id == HINT and len(spoken) == count + 1
        await h.done()
        await tick(21)
        assert h.state.active_audio_id == HINT and len(spoken) == count + 2
        await h.done()
        await tick(55)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'SECTION_ROOT'
        assert len(spoken) == count + 2  # Home title cached from initial menu; no new hint.
        await h.done()
        await tick(59.5)
        assert not h.state.interaction_idle
        await tick(.6)
        assert h.state.interaction_idle and len(spoken) == count + 2
        assert not calls and h.state.support_alert_kind is None


@pytest.mark.parametrize("incoming,expected", [
    ("На ракете можно полететь к Сатурну?", "dialogue_turn"),
    ("Мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
])
async def test_native_pcm_waiting_in_device_fifo_wins_at_hint_boundary(tmp_path, incoming, expected):
    async with chat(tmp_path, worker=False) as (h, stand, asr, calls, reasons, spoken, tick, enqueue, start, _):
        asr.answer = incoming
        count = len(spoken)
        assert stand._headless_frame_owner()[1].dialogue_native_current()
        enqueue(.125, 22)
        assert stand._headless_audio_queue.qsize() == 22
        assert not getattr(h.app.s2s_audio.ingress.get(SID), "active", False)
        await tick(9.1)
        after_tick = h.state.active_audio_id
        start()
        await settled(stand)
        await frames(stand, .25, 9)
        await frames(stand, 0., 28)
        await decoded(h, 1, calls, reasons)
        assert after_tick is None, (after_tick, reasons, spoken[count:])
        assert .125 in calls[0] and .25 in calls[0]
        assert reasons == [expected] and h.state.support_alert_kind == (expected if expected != "dialogue_turn" else None)


@pytest.mark.parametrize("at", ["microphone-unavailable", "capture-gap"])
async def test_unavailable_native_transport_is_not_interpreted_as_quiet(tmp_path, at):
    async with chat(tmp_path) as (h, stand, _, calls, _, spoken, tick, *_):
        before = len(spoken)
        if at == "microphone-unavailable":
            stand._headless_audio_status = {"state": "unavailable"}
        else:
            await frames(stand, .02, 4)
            stand.native_echo.resets += 1
            await frames(stand, .125, 6)
            assert stand._headless_capture_state["hold"]
        await tick(9.1)
        assert not h.state.active_audio_id and len(spoken) == before and not calls


async def test_short_breath_does_not_remove_hint(tmp_path):
    async with chat(tmp_path) as (h, stand, _, calls, _, spoken, tick, *_):
        before = len(spoken)
        await frames(stand, .14, 2)  # 64ms: short input, no qualified onset.
        await frames(stand, 0., 28)
        assert not calls
        await tick(9.1)
        if not h.state.active_audio_id:
            await tick(9.1)  # If a monitor poll caught a potential onset, preserve its quiet window.
        assert h.state.active_audio_id == HINT and len(spoken) == before + 1 and not calls


async def test_long_original_take_keeps_half_second_breath_and_no_timed_voice(tmp_path):
    async with chat(tmp_path) as (h, stand, _, calls, reasons, spoken, tick, *_):
        await tick(6.8)
        count = len(spoken)
        for _ in range(23):
            await frames(stand, .125, 12)
        await frames(stand, 0., 16)
        assert not calls and getattr(h.app.s2s_audio.ingress[SID], "active", False)
        await tick(9.2)  # Deadline crosses during an ongoing turn including a 512ms breath.
        assert not h.state.active_audio_id and len(spoken) == count
        for _ in range(10):
            await frames(stand, .25, 12)
        await frames(stand, 0., 28)
        await decoded(h, 1, calls, reasons)
        await tick(20)
        assert len(calls) == 1 and .125 in calls[0] and .25 in calls[0]
        assert 12 * 16000 < len(calls[0]) < 15 * 16000
        assert reasons == ["dialogue_turn"] and h.state.support_alert_kind is None
        assert not h.app._engagement_owners[SID].get("dialogue_hint")


@pytest.mark.parametrize("incoming,expected", [
    ("prompt_echo", "chat_overlap_ignored"),
    ("Семён Геннадьевич, вы меня слышите?", "speech_addressed_elsewhere"),
])
async def test_echo_or_bystander_during_intro_does_not_take_floor_or_destroy_quiet_hint(tmp_path, incoming, expected):
    async with chat(tmp_path, finish=False) as (h, stand, asr, calls, reasons, spoken, tick, *_):
        asr.answer = spoken[-1] if incoming == "prompt_echo" else incoming
        lease = h.state.playback_lease
        await frames(stand, .125, 18)
        await frames(stand, 0., 28)
        await decoded(h, 1, calls, reasons)
        assert reasons in ([expected], ["chat_overlap_ignored"]) and h.state.playback_lease == lease
        await h.done()
        await frames(stand, 0., 18)
        await tick(9.1)
        assert h.state.active_audio_id == HINT and h.state.support_alert_kind is None


@pytest.mark.parametrize("boundary", ["physical-back", "physical-hook"])
async def test_native_exit_cancels_even_a_slow_queued_hint_before_playback(tmp_path, boundary):
    async with chat(tmp_path) as (h, stand, _, calls, _, spoken, tick, _, _, tap):
        entered, unblock = asyncio.Event(), asyncio.Event()
        emitted = []
        original = h.app.audio.play_pcm_owned
        synth = h.app.bounded_s2s.tts.synthesize

        def sink(handle, pcm):
            emitted.append(handle.response_id)
            return original(handle, pcm)

        async def held(text, *args, **kwargs):
            if text in {"Можно и помолчать.", "Можно не спешить."}:
                entered.set()
                await unblock.wait()
            return await synth(text, *args, **kwargs)

        h.app.audio.play_pcm_owned = sink
        h.app.bounded_s2s.tts.synthesize = held
        pending = asyncio.create_task(tick(9.1))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            if boundary == "physical-back":
                await tap(7)
                assert h.state.mode == "root_menu"
            else:
                stand._on_physical_input(NormalizedInputEvent("SpacePressed", {}), 1)
                await settle_physical_inputs(stand)
                assert h.state is None or h.state.handset == "down"
        finally:
            unblock.set()
            result, = await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 4)
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result
        await tick(60)
        assert HINT not in emitted and not calls
        assert not h.app._engagement_owners.get(SID, {}).get("dialogue_hint")


async def test_dequeued_native_first_frame_still_owns_hint_boundary(tmp_path):
    async with chat(tmp_path) as (h, stand, _, calls, reasons, spoken, tick, enqueue, *_):
        entered, unblock = asyncio.Event(), asyncio.Event()
        inject = stand.inject_pcm

        async def held(*args, **kw):
            if not entered.is_set():
                entered.set()
                await unblock.wait()
            return await inject(*args, **kw)

        stand.inject_pcm = held
        enqueue(.125, 1)
        await asyncio.wait_for(entered.wait(), 2)
        assert stand._headless_audio_queue.empty()
        try:
            await tick(9.1)
            at_boundary = h.state.active_audio_id
        finally:
            unblock.set()
        await settled(stand)
        await frames(stand, .125, 21)
        await frames(stand, 0., 28)
        await decoded(h, 1, calls, reasons)
        assert at_boundary is None and reasons == ["dialogue_turn"]


async def test_input_arriving_at_dispatch_does_not_consume_undelivered_hint(tmp_path):
    async with chat(tmp_path, worker=False) as (h, stand, _, calls, _, spoken, tick, enqueue, start, _):
        count = len(spoken)
        receiver = h.app._receive_canonical_event

        async def race(event, *args, **kwargs):
            if event.source == "dialogue_wait":
                enqueue(.14, 2)  # One brief breath becomes visible after eligibility, before commit.
                h.app._receive_canonical_event = receiver
            return await receiver(event, *args, **kwargs)

        h.app._receive_canonical_event = race
        await tick(9.1)
        at_boundary = h.state.active_audio_id
        start()
        await settled(stand)
        await frames(stand, 0., 28)
        assert not calls
        await tick(9.1)
        assert at_boundary is None, "the hint must not claim the headset across the queue"
        assert h.state.active_audio_id == HINT and len(spoken) == count + 1


@pytest.mark.parametrize("past_deadline", [False, True])
async def test_native_reader_recovery_can_resume_but_does_not_extend_idle(tmp_path, past_deadline):
    async with chat(tmp_path) as (h, stand, _, calls, _, spoken, tick, *_):
        count = len(spoken)
        stand._headless_audio_status = {"state": "unavailable"}
        await tick(9.1)
        if past_deadline:
            # Capture occupation and failures must not buy another visit.
            await tick(115)
        before_restore = h.state.active_audio_id
        stand._headless_audio_status = {"state": "active"}
        if not past_deadline:
            await frames(stand, 0., 18)
        await tick(.25)
        assert not calls
        if past_deadline:
            assert before_restore == 'SECTION_ROOT' and h.state.mode == 'root_menu'
            assert len(spoken) == count and not h.state.interaction_idle
            assert not h.app._engagement_owners.get(SID, {}).get("dialogue_hint")
            await h.done()
            await tick(59)
            assert not h.state.interaction_idle
            await tick(1)
            assert h.state.interaction_idle and len(spoken) == count
        else:
            assert before_restore is None
            assert len(spoken) == count + 1 and h.state.active_audio_id == HINT


async def test_available_half_duplex_reader_keeps_quiet_initiative_without_native_echo(tmp_path):
    async with chat(tmp_path) as (h, stand, _, calls, _, spoken, tick, *_):
        before = len(spoken)
        stand.native_echo.ready = False
        await frames(stand, 0., 18)
        await tick(9.1)
        assert not calls and len(spoken) == before + 1 and h.state.active_audio_id == HINT
