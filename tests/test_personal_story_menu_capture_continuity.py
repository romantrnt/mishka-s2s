"""Actual app/stand ingress owns one offered story page across natural audio."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.config import Settings
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter


class ReadyEcho:
    ready = True
    continuation_ready = False
    resets = 0

    def diagnostics(self):
        return {"resets": self.resets}


@asynccontextmanager
async def chooser(*, topic=False, orientation=False, hold_stt=None):
    app, send, _, _, _ = await _make_verified_app()
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    original_app = stand.application
    stand.application = app
    stand.active_session_id = "story-ctx"
    stand.device_sequence = stand.adapter._last_received_sequence = 1000
    stand.hardware_mode = "physical"
    stand.native_echo = ReadyEcho()
    recognized, briefs = [], []
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            if hold_stt is not None:
                hold_stt[0].set()
                await hold_stt[1].wait()
            return STTResult("Один", .99, 1.)

    async def prepare(sid, brief, token, *, progress=None):
        briefs.append(brief)
        entered.set()
        await release.wait()
        return None

    try:
        app._owned_menu_voice_capable = lambda: True
        state = await enter(app, send)
        if orientation:
            await send("ButtonPressed", {"button_id": 7})
            await send("ButtonReleased", {"button_id": 7})
            await send("ButtonPressed", {"button_id": 3})
            await send("ButtonReleased", {"button_id": 3})
        if topic:
            await send("ButtonPressed", {"button_id": 6})
            await send("ButtonReleased", {"button_id": 6})
        assert state.mode == "personal_story_theme" and state.audio_open
        assert state.scene_menu_descriptor["page"] == 0
        app.s2s_audio.vad = EnergyVADAdapter()
        app.s2s_audio.recognizer = Recognizer()
        app.s2s_audio.ingress.clear()
        app._prepare_personal_story = prepare
        yield stand, app, send, state, recognized, briefs, entered
    finally:
        release.set()
        if hold_stt is not None:
            hold_stt[1].set()
        await asyncio.gather(*tuple(app._audio_completions.get("story-ctx", ())), return_exceptions=True)
        stand.native_echo = None
        stand.hardware_mode = "simulator"
        stand.application = original_app
        await stand.aclose()
        await app.shutdown_identity()


async def terminal(app, send, kind="AudioCompleted"):
    lease = dict(app._active_audio["story-ctx"])
    return await send(kind, {**lease, "response_id": lease["content_id"]})


async def pcm(stand, values, guard=None):
    return await stand.inject_pcm(values, 16000, flush_silence=False,
        wait_for_turn=False, _ingress_guard=guard or stand._headless_frame_owner()[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["listing", "repeat", "orientation"])
@pytest.mark.parametrize("prefix", [(0.125,) * 256, (0.0078125,) * 2048, (0.125,) * 2048])
async def test_same_page_answer_keeps_exact_prefix_across_natural_menu_completion(boundary, prefix):
    async with chooser(orientation=boundary == "orientation") as (stand, app, send, state, recognized, briefs, entered):
        if boundary == "repeat":
            await terminal(app, send)
            assert state.active_audio_id == "PHRASE_009"
        origin = stand._headless_frame_owner()[1]
        await pcm(stand, prefix, origin)
        await terminal(app, send)
        await pcm(stand, (.25,) * 6144)
        await pcm(stand, (0.,) * 10240)
        await asyncio.wait_for(entered.wait(), 2)
        assert len(recognized) == len(briefs) == 1
        assert recognized[0][:len(prefix)] == prefix
        assert recognized[0][len(prefix):len(prefix) + 6144] == (.25,) * 6144
        assert briefs[0]["force_local_catalog"] is True
        assert state.mode == "personal_story_generating"


@pytest.mark.asyncio
async def test_authored_choice_stays_local_across_topic_question_completion():
    async with chooser(topic=True) as (stand, app, send, state, recognized, briefs, entered):
        await pcm(stand, (.125,) * 2048)
        await terminal(app, send)
        await pcm(stand, (.25,) * 6144)
        await pcm(stand, (0.,) * 10240)
        await asyncio.wait_for(entered.wait(), 2)
        assert len(recognized) == len(briefs) == 1
        assert briefs[0]["force_local_catalog"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["question_replacement", "back_reentry", "failed", "repeat", "profile", "gap", "hangup"])
async def test_old_story_page_owner_cannot_revive_after_replacement_or_capture_gap(boundary):
    async with chooser() as (stand, app, send, state, recognized, briefs, entered):
        origin = stand._headless_frame_owner()[1]
        await pcm(stand, (.125,) * 2048, origin)
        if boundary == "question_replacement":
            for _ in range(2):
                await send("ButtonPressed", {"button_id": 6})
                await send("ButtonReleased", {"button_id": 6})
            assert state.scene_menu_descriptor["page"] == 0
        elif boundary == "back_reentry":
            for button in (7, 3):
                await send("ButtonPressed", {"button_id": button})
                await send("ButtonReleased", {"button_id": button})
        elif boundary == "failed":
            await terminal(app, send, "AudioFailed")
        elif boundary == "repeat":
            await send("SpeechReceived", {}, "Повтори")
        elif boundary == "profile":
            app._profile_context_generations["story-ctx"] = app._profile_context_generations.get("story-ctx", 0) + 1
        elif boundary == "gap":
            stand.native_echo.resets += 1
        else:
            await send("HandsetPlaced")
        assert not origin()
        if boundary != "hangup":
            await pcm(stand, (.25,) * 6144, origin)
            await pcm(stand, (0.,) * 10240, origin)
            await asyncio.wait_for(asyncio.gather(*tuple(app._audio_completions.get("story-ctx", ())),
                return_exceptions=True), 2)
        assert not entered.is_set() and not briefs


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["question_replacement", "failed", "gap"])
async def test_recognized_old_page_answer_cannot_commit_after_await(boundary):
    stt_started, stt_release = asyncio.Event(), asyncio.Event()
    try:
        async with chooser(hold_stt=(stt_started, stt_release)) as (stand, app, send, state, recognized, briefs, entered):
            await pcm(stand, (.125,) * 2048)
            await terminal(app, send)
            await pcm(stand, (.25,) * 6144)
            await pcm(stand, (0.,) * 10240)
            await asyncio.wait_for(stt_started.wait(), 2)
            if boundary == "question_replacement":
                for _ in range(2):
                    await send("ButtonPressed", {"button_id": 6})
                    await send("ButtonReleased", {"button_id": 6})
            elif boundary == "failed":
                await terminal(app, send, "AudioFailed")
            else:
                stand.native_echo.resets += 1
            stt_release.set()
            await asyncio.wait_for(asyncio.gather(*tuple(app._audio_completions.get("story-ctx", ())),
                return_exceptions=True), 2)
            assert len(recognized) == 1 and not entered.is_set() and not briefs
    finally:
        stt_release.set()


@pytest.mark.asyncio
async def test_already_queued_same_page_frames_survive_natural_completion():
    async with chooser() as (stand, app, send, state, recognized, briefs, entered):
        origin = stand._headless_frame_owner()
        prefix = (.125,) * 2048
        await pcm(stand, prefix, origin[1])
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        for value, count in ((.25, 12), (0., 20)):
            for _ in range(count):
                stand._enqueue_headless_audio_frame((value,) * 512, origin)
        await terminal(app, send)
        stand._headless_audio_queue.put_nowait(None)
        await asyncio.wait_for(stand._headless_audio_worker(), 2)
        await asyncio.wait_for(entered.wait(), 2)
        assert len(recognized) == len(briefs) == 1
        assert recognized[0][:len(prefix)] == prefix
