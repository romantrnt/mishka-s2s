"""Deterministic synthetic native FIFO poll phase, no health/device/network."""
import asyncio
import pytest

from app.foundation.input_adapters import NormalizedInputEvent
from app.foundation.s2s import STTResult
from test_hid_dispatch_races import settle_physical_inputs
from test_native_chat_silence_window import SID, HINT, chat, decoded, frames, settled

@pytest.mark.asyncio
async def test_one_queued_silence_frame_at_each_monitor_poll(tmp_path):
    async with chat(tmp_path) as (h, st, _, calls, reasons, spoken, tick, enqueue, *_):
        before = len(spoken)
        h.harness.clock.advance(9.05)
        for i in range(180):
            enqueue(0., 1)
            await tick(.25)
            if h.state.active_audio_id == HINT:
                await h.done()
            await settled(st)
            assert st._headless_audio_queue.empty()
            if h.state.interaction_idle:
                break
        assert not calls
        assert not h.state.interaction_idle, i
        assert len(spoken) - before == 2, (len(spoken) - before, reasons, i)


@pytest.mark.asyncio
@pytest.mark.parametrize("result,expected", [
    ("На ракете можно полететь к Сатурну?", "dialogue_turn"),
    ("Мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
])
async def test_drain_edge_never_beats_a_qualified_turn_or_pending_asr(tmp_path, result, expected):
    async with chat(tmp_path, worker=False) as (h, st, _, calls, updates, spoken, tick, enqueue, start, _):
        entered, release = asyncio.Event(), asyncio.Event()

        class ASR:
            async def transcribe(self, chunk, cancelled):
                calls.append(chunk.samples)
                entered.set()
                await release.wait()
                return STTResult(result, .99, 0.)

        h.app.s2s_audio.recognizer = ASR()
        enqueue(.125, 22)
        enqueue(0., 27)
        count = len(spoken)
        pending = asyncio.create_task(tick(9.1))
        try:
            await asyncio.sleep(0)  # Give the timer the queued-but-not-yet-decoded view.
            start()
            await asyncio.wait_for(entered.wait(), 2)
            await asyncio.wait_for(pending, 2)
            assert not h.state.active_audio_id and len(spoken) == count
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
        await decoded(h, 1, calls, updates)
        assert updates == [expected]
        assert h.state.support_alert_kind == (expected if expected != "dialogue_turn" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["more-speech", "aec-reset", "profile-change"])
async def test_drain_receipt_rechecks_scope_and_transport_at_canonical_commit(tmp_path, boundary):
    async with chat(tmp_path, worker=False) as (h, st, _, calls, updates, spoken, tick, enqueue, start, _):
        entered = []
        original = h.app._receive_canonical_event

        async def race(event, *args, **kwargs):
            if event.source == "dialogue_wait":
                entered.append(boundary)
                h.app._receive_canonical_event = original
                if boundary == "more-speech":
                    enqueue(.125, 20)
                elif boundary == "aec-reset":
                    st.native_echo.resets += 1
                else:
                    h.app._profile_context_generations[SID] = h.app._profile_context_generations.get(SID, 0) + 1
            return await original(event, *args, **kwargs)

        before = len(spoken)
        h.app._receive_canonical_event = race
        enqueue(0., 1)
        pending = asyncio.create_task(tick(9.1))
        await asyncio.sleep(0)
        start()
        await asyncio.wait_for(pending, 2)
        assert not h.state.active_audio_id and len(spoken) == before
        assert entered == [boundary], "exercise the real drain-to-commit seam"
        if boundary == "more-speech":
            await settled(st)
            await frames(st, 0., 28)
            await decoded(h, 1, calls, updates)
            assert updates == ["dialogue_turn"]


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["physical-back", "physical-hook", "hid-disconnect", "idle-deadline"])
async def test_pending_drain_cannot_reopen_after_navigation_or_hard_owner_revocation(tmp_path, boundary):
    async with chat(tmp_path) as (h, st, _, calls, _, spoken, tick, enqueue, _, tap):
        entered, release = asyncio.Event(), asyncio.Event()
        original = st.inject_pcm
        hint_pcm = []
        play = h.app.audio.play_pcm_owned

        def sink(handle, pcm):
            hint_pcm.append(handle.response_id)
            return play(handle, pcm)

        async def hold(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)

        st.inject_pcm = hold
        h.app.audio.play_pcm_owned = sink
        enqueue(0., 1)
        await asyncio.wait_for(entered.wait(), 2)
        assert st._headless_audio_queue.empty()
        pending = asyncio.create_task(tick(9.1))
        try:
            await asyncio.sleep(0)
            if callable(getattr(h.app, "_await_dialogue_hint_capture_drain", None)):
                assert st._headless_dialogue_drain is not None and not pending.done()
            if boundary == "physical-back":
                await tap(7)
                assert h.state.mode == "root_menu"
            elif boundary == "physical-hook":
                st._on_physical_input(NormalizedInputEvent("SpacePressed", {}), 1)
                await settle_physical_inputs(st)
                assert h.state is None or h.state.handset == "down"
            elif boundary == "hid-disconnect":
                h.harness.disconnect_hid()
                await settle_physical_inputs(st)
                assert st._capture_hid_fault is not None
            else:
                h.harness.clock.advance(120)
        finally:
            release.set()
            await asyncio.wait_for(pending, 2)
        assert not calls and HINT not in hint_pcm
        assert getattr(st, "_headless_dialogue_drain", None) is None
        if boundary == "idle-deadline":
            await tick(.25)
            assert h.state.mode == 'root_menu' and not h.state.interaction_idle
            assert h.state.active_audio_id == 'SECTION_ROOT' and HINT not in hint_pcm
            await h.done()
            await tick(59.5)
            assert not h.state.interaction_idle
            await tick(.6)
            assert h.state.interaction_idle and HINT not in hint_pcm


@pytest.mark.asyncio
async def test_no_drain_never_authorizes_output_or_consumes_existing_opportunity(tmp_path):
    async with chat(tmp_path, worker=False) as (h, st, _, calls, _, spoken, tick, enqueue, start, _):
        count = len(spoken)
        enqueue(0., 1)
        # Real time budget, not the synthetic engagement clock. No worker drain is possible here.
        await asyncio.wait_for(tick(9.1), 1)
        assert st._headless_audio_queue.qsize() == 1 and not h.state.active_audio_id
        assert len(spoken) == count and getattr(st, "_headless_dialogue_drain", None) is None
        start()
        await settled(st)
        await tick(.25)
        assert not calls and h.state.active_audio_id == HINT and len(spoken) == count + 1



@pytest.mark.asyncio
async def test_real_monitor_accepts_drained_silence_without_a_fresh_poll(tmp_path):
    async with chat(tmp_path) as (h, st, _, calls, _, spoken, _, enqueue, *_):
        original = h.app.expire_engagement_sessions
        polls = 0

        async def same_phase():
            nonlocal polls
            # The audio ingress also expires engagement on every PCM frame.
            # Only the actual monitor poll may add this single zero block.
            if asyncio.current_task() is h.app._engagement_task:
                polls += 1
                enqueue(0., 1)
            return await original()

        h.app.expire_engagement_sessions = same_phase
        h.harness.clock.advance(9.1)
        h.app.background_scheduler = True
        h.app._start_engagement_monitor()
        task = h.app._engagement_task
        try:
            for _ in range(200):
                if h.state.active_audio_id == HINT:
                    break
                await asyncio.sleep(.005)
            assert h.state.active_audio_id == HINT and polls == 1
            assert not calls
        finally:
            h.app.background_scheduler = False
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
