"""A topic request belongs to one visit, including its acknowledgement and light."""
import asyncio

import pytest

from app.foundation.application import BUTTON_FILL_ELEMENTS
from app.foundation.stand import UARTLEDController
from test_personal_story_generation_ux import enter, _make_verified_app

SID = "story-ctx"
CUE = "PERSONAL_STORY_STARTING"
TOPIC = "Придумай сказку про белую сову"


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_event", [None, "ButtonPressed", "HandsetPlaced", "SessionReset"])
async def test_planning_overlaps_topic_confirmation_without_competing_synthesis(exit_event):
    app, send, captured, entered, _ = await _make_verified_app()
    app.led = led = UARTLEDController(None, monotonic_now=app.monotonic_now, background_scheduler=False)
    pending = None
    cue_entered, cue_release, planned = (asyncio.Event() for _ in range(3))
    synth, llm = app.bounded_s2s.tts.synthesize, app.bounded_s2s.llm
    original = llm.stream_story_for_age
    spoken = []

    async def plan(*args, **kw):
        async for token in original(*args, **kw):
            yield token
        planned.set()

    async def voice(text, *args):
        spoken.append(text)
        if len(spoken) == 1:
            cue_entered.set()
            await cue_release.wait()
        return await synth(text, *args)

    try:
        state = await enter(app, send)
        before = led.effect_snapshot()["generation"]
        llm.stream_story_for_age = plan
        app.bounded_s2s.tts.synthesize = voice
        pending = asyncio.create_task(send("SpeechReceived", {}, TOPIC))
        await asyncio.wait_for(cue_entered.wait(), 3)
        wave = led.effect_snapshot()
        assert wave["generation"] > before and wave["active"] and wave["wave_loop"]
        assert {int(k) for k, v in led.output.snapshot().items() if v} == {BUTTON_FILL_ELEMENTS[3]}
        await asyncio.wait_for(planned.wait(), 3)
        assert state.mode == "personal_story_generating" and entered.is_set()
        assert len(captured) == 1 and len(spoken) == 1 and "белую сову" in spoken[0]
        assert "минут" not in spoken[0] and not pending.done()
        assert app._personal_stories[SID].audio is None
        if exit_event:
            await send(exit_event, {"button_id": 7} if exit_event == "ButtonPressed" else {})
            generation = led.effect_snapshot()["generation"]
        cue_release.set()
        result = await asyncio.wait_for(pending, 5)
        if exit_event:
            assert result["reason"] == "stale_session_generation"
            assert SID not in app._personal_stories
            assert led.effect_snapshot()["generation"] == generation
            assert not any(c.get("response_id") in {CUE, "PERSONAL_STORY"} for c in app.audio.commands)
        else:
            assert result["reason"] == "personal_story_ready"
            assert state.mode == "personal_story_playing" and len(spoken) > 1
            queued = [e.get("content_id") for e in result["outputs"] if e.get("audio_queued")]
            assert queued.count(CUE) == 1
            assert app._active_audio[SID]["content_id"] == "PERSONAL_STORY"
        assert len(captured) == 1
    finally:
        cue_release.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["synthesis", "playback"])
async def test_failed_dynamic_confirmation_cannot_overwrite_ready_receipt(failure):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        state = await enter(app, send)
        render, play = app._render_typed_audio, app._play_typed_audio
        attempts = []

        async def missing(sid, text, effect, *args):
            if effect["content_id"] == CUE:
                attempts.append(text)
                if failure == "synthesis":
                    return None
            return await render(sid, text, effect, *args)

        def broken(sid, audio, effect, *args, **kwargs):
            if failure == "playback" and effect["content_id"] == CUE:
                raise RuntimeError("synthetic")
            return play(sid, audio, effect, *args, **kwargs)

        app._render_typed_audio, app._play_typed_audio = missing, broken
        result = await send("SpeechReceived", {}, TOPIC)
        assert len(attempts) == len(captured) == 1
        assert result["reason"] == "personal_story_ready"
        assert state.mode == "personal_story_playing"
        owner = dict(app._active_audio[SID])
        cue = next(e for e in result["outputs"] if e.get("content_id") == CUE)
        assert not cue["audio_queued"] and owner["content_id"] == "PERSONAL_STORY"
        await send("AudioFailed", {"response_id": CUE, "playback_lease": cue["playback_lease"]})
        assert app._active_audio[SID] == owner
    finally:
        await app.shutdown_identity()



@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("ending", ["finished", "failed", "back", "hangup"])
async def test_fast_story_does_not_cut_a_real_started_confirmation(streaming, ending):
    from types import SimpleNamespace
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
    from app.foundation.s2s import PCMPlaybackResult

    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    app, send, captured, entered, set_block = await _make_verified_app()
    started, release, ready, model = (asyncio.Event() for _ in range(4))
    set_block(model)
    state = await enter(app, send)
    old_app, old_playback = stand.application, stand.playback
    stand.application, stand.active_session_id = app, SID
    stories = []

    async def play(pcm, current, *, on_started=None):
        assert current()
        on_started()
        started.set()
        await release.wait()
        return PCMPlaybackResult(0, len(pcm.samples), current() and ending == "finished", True)

    def queue(handle, pcm):
        if handle.response_id == CUE:
            stand._headless_pcm_play(handle, pcm)
        elif handle.response_id == "PERSONAL_STORY":
            stories.append(handle)

    stand.playback = SimpleNamespace(active_token=0, play_owned_pcm=play)
    app.audio = port = HeadlessAudioOutput()
    port.on_cancel = lambda _: stand._cancel_response_audio()
    port.on_asset_play = lambda *_: None
    port.on_pcm_play = queue
    if streaming:
        port.on_pcm_stream_play = lambda handle, stream, **options: stories.append(handle)
    pending = asyncio.create_task(send("SpeechReceived", {}, TOPIC))
    try:
        await asyncio.wait_for(started.wait(), 4)
        assert entered.is_set()
        owner = app._personal_stories[SID]
        finish = owner.finish_started_cue

        async def observe(now):
            ready.set()
            await finish(now)

        owner.finish_started_cue = observe
        model.set()
        await asyncio.wait_for(ready.wait(), 4)
        assert owner.streaming is streaming and not pending.done()
        assert state.mode == "personal_story_generating"
        assert not stories and not owner.cue_finished.is_set()
        if ending == "back":
            await send("ButtonPressed", {"button_id": 7})
        elif ending == "hangup":
            await send("HandsetPlaced")
        release.set()
        result = await asyncio.wait_for(pending, 4)
        assert owner.cue_finished.is_set() and len(captured) == 1
        if ending in {"finished", "failed"}:
            assert result["reason"] == "personal_story_ready"
            assert len(stories) == 1 and state.mode == "personal_story_playing"
        else:
            assert not stories and owner.closed and SID not in app._personal_stories
    finally:
        model.set()
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        app._discard_personal_story(SID)
        await app.shutdown_identity()
        stand.application, stand.playback = old_app, old_playback
        await stand.aclose()
