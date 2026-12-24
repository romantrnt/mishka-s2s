"""Reach the last PCM guard, not merely the earlier synthesis/queue receipt."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.foundation.config import Settings
from app.foundation.domain import PlaybackHandle
from app.foundation.s2s import AudioChunk, PCMPlaybackResult
from app.foundation.stand import HardwareIntegrationStand
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_personal_story_generation_ux import _make_verified_app, enter as story_menu
from test_sequence_lead_in import PanelStand, enter, tick, ge


async def through_port(stand, state, response, *, success=True, during_write=None):
    app, sid = stand.application, state.session_id
    lease = app._active_audio[sid]
    assert lease["content_id"] == response
    handle = PlaybackHandle(sid, lease["generation"], lease["playback_id"],
                            lease["playback_lease"], response, lease["token"])
    identity = (state.profile_ref, state.identity_request_id)
    assert stand._pcm_owner_current(handle, identity)
    assert not stand._pcm_owner_current(replace(handle, playback_lease="older"), identity)
    assert not stand._pcm_owner_current(replace(handle, generation=handle.generation + 1), identity)
    mode, level, handset = state.mode, state.safety_severity, state.handset
    try:
        state.safety_severity = "urgent"
        assert not stand._pcm_owner_current(handle, identity)
        state.safety_severity = level
        state.handset = "down"
        assert not stand._pcm_owner_current(handle, identity)
        state.handset = handset
        state.mode = "exhibition_name_capture"
        assert not stand._pcm_owner_current(handle, identity)
        if response == "PERSONAL_STORY_STARTING":
            state.mode = mode
            assert not stand._pcm_owner_current(handle, ("another", "visit"))
    finally:
        state.mode, state.safety_severity, state.handset = mode, level, handset

    writes = []
    async def consume(pcm, current, **kwargs):
        assert current()
        if kwargs.get("on_started"):
            kwargs["on_started"]()
        written = len(pcm.samples) if success else len(pcm.samples) // 2
        writes.append(written)
        if during_write is not None:
            await during_write()
        assert current()
        return PCMPlaybackResult(0, written, success, True)
    old = stand.playback
    stand.playback = SimpleNamespace(active_token=0, play_owned_pcm=consume)
    try:
        pcm = AudioChunk((.02,) * 2400, 24000, handle.token, session_id=sid)
        await stand._play_pcm_audio(handle, pcm, identity_binding=identity,
                                    story_owner=app._personal_stories.get(sid))
        expected_writes = [2400 if success else 1200]
        assert writes == expected_writes and sid not in app._active_audio
        assert state.mode == mode and not state.active_audio_id
        await stand._play_pcm_audio(handle, pcm, identity_binding=identity)
        assert writes == expected_writes  # Late producer cannot replay this lease.
    finally:
        stand.playback = old


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("mode,text,response", [
    ("root_menu", "Мама сказала «я хочу кое-что рассказать»", "MENU_CLARIFY"),
    ("menu_ready", "Мама сказала «я хочу кое-что рассказать»", "MENU_CLARIFY"),
    ("bear_dialogue", "Где моя мама?", "DAY_CLARIFY"),
])
async def test_explanations_reach_owned_output(mode, text, response, success):
    h = Harness(mode=mode)
    quick_public_audio(h)
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    old = stand.application
    stand.application, stand.active_session_id = h.app, h.state.session_id
    try:
        await h.send("SpeechReceived", text=text)
        await through_port(stand, h.state, response, success=success)
    finally:
        stand.application = old
        await stand.aclose()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [None, 2, 4, 6])
@pytest.mark.parametrize("success", [True, False])
async def test_retry_in_real_sequence_playback_keeps_round_and_timer(tmp_path, age, success):
    h = PanelStand(tmp_path, identity=bool(age))
    try:
        await enter(h, True, age)
        for _ in range(20):
            game = h.state.game_engine_state
            if game.phase == "playing":
                break
            await tick(h, h.app._game_timer_scopes["stand"][-1] - h.harness.clock.now())
        if "stand" in h.app._active_audio:
            await h.done()
        game = h.state.game_engine_state
        assert game.phase == "playing" and game.answer_index == 0
        previous = h.app._game_timer_scopes["stand"]
        wrong = next(i for i in ge.game_answer_buttons(game) if i not in (7, game.pattern[0]))
        assert (await h.key(wrong))["reason"] == "game_sequence_retry"
        hint_lease = h.state.playback_lease

        def assert_round(engine):
            assert (engine.run_id, engine.round, engine.round_generation, engine.level, engine.pattern) == (
                game.run_id, game.round, game.round_generation, game.level, game.pattern)

        def assert_waiting_for_hint():
            assert h.state.active_audio_id == "GAME_HINT" and h.state.playback_lease == hint_lease
            engine = h.state.game_engine_state
            assert_round(engine)
            assert engine.phase == "instruction" and engine.demonstration_deadline is None
            assert engine.answer_index == 0 and not engine.demonstration_on
            assert "stand" not in h.app._game_timer_scopes

        assert_waiting_for_hint()

        async def hold_writer_past_previous_deadline():
            # The old answering deadline becomes due while the current PCM
            # writer still owns the hint. It must not launch a replay or arm
            # an early timer even though the writer has started.
            assert_waiting_for_hint()
            await tick(h, max(0., previous[-1] - h.harness.clock.now()) + .01)
            assert await h.app._fire_game_timer("stand", previous) is None
            assert_waiting_for_hint()

        await through_port(h.stand, h.state, "GAME_HINT", success=success,
                           during_write=hold_writer_past_previous_deadline)
        finished_at = h.harness.clock.now()
        engine = h.state.game_engine_state
        assert_round(engine)
        assert engine.phase == "demonstrate" and engine.demonstration_index == -1
        assert engine.answer_index == 0 and not engine.demonstration_on
        timer = h.app._game_timer_scopes["stand"]
        assert timer != previous and timer[1:3] == previous[1:3]
        assert timer[-1] == pytest.approx(finished_at + ge.DEMONSTRATION_LEAD_IN_S)
        assert await h.app._fire_game_timer("stand", previous) is None
        assert h.app._game_timer_scopes["stand"] == timer

        # Even a terminal after a partial writer failure replays the *same*
        # round, but never before the fresh lead-in has elapsed.
        await tick(h, ge.DEMONSTRATION_LEAD_IN_S - .001)
        assert h.state.game_engine_state.demonstration_index == -1
        await tick(h, .002)
        assert h.state.game_engine_state.demonstration_index == 0
        assert h.state.game_engine_state.demonstration_on
        assert_round(h.state.game_engine_state)
        assert not h.stand.operator.snapshot()["alert"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_praise_after_silent_to_handset_switch(tmp_path, success):
    h = PanelStand(tmp_path)
    try:
        h.app.canonical_runtime.exhibition_mode = False
        await h.control("start")
        await h.key(1)
        await h.key(2)
        assert h.state.active_game_id == "catch_light"
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        target = ge.desired_buttons(h.state.game_engine_state)[0]
        assert (await h.key(target))["reason"] == "game_progress"
        await through_port(h.stand, h.state, "GAME_PRAISE", success=success)
        assert not h.stand.operator.snapshot()["alert"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_creation_cue_reaches_output_before_model_finishes(success):
    app, send, captured, entered, set_block = await _make_verified_app()
    stand = HardwareIntegrationStand(Settings(profile="mock"), background_scheduler=False)
    old = stand.application
    stand.application, stand.active_session_id = app, "story-ctx"
    release, pending = asyncio.Event(), None
    try:
        state = await story_menu(app, send)
        set_block(release)
        pending = asyncio.create_task(send("SpeechReceived", {}, "Придумай сказку про белую сову"))
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(app._ux_preparing_queued.wait(), 5)
        owner = app._personal_stories["story-ctx"]
        await through_port(stand, state, "PERSONAL_STORY_STARTING", success=success)
        assert not pending.done() and app._personal_stories["story-ctx"] is owner
        release.set()
        assert (await asyncio.wait_for(pending, 5))["reason"] == "personal_story_ready"
        assert len(captured) == 1 and state.mode == "personal_story_playing"
    finally:
        release.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)
        stand.application = old
        await stand.aclose()
        await app.shutdown_identity()
