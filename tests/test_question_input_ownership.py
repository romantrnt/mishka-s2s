"""Synthetic handset input. Never load a session journal or connect hardware."""
import asyncio

import pytest

from app.foundation.game_engine import (
    EXIT_READY_S,
    EXIT_RECOGNITION_S,
    current_challenge,
    game_answer_buttons,
    next_deadline,
)
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from test_hid_dispatch_races import settle_physical_inputs
from test_immersive_game_routing import Route
from test_panel_session_actions import PanelStand


def question(slot=2):
    r = Route("6-7")
    r.menu()
    r.start(slot)
    r.done()
    assert r.state.active_audio_id == "GAME_PROMPT"
    return r


def tap(r, key):
    result = r.press(key)
    r.clock += .06
    released = r.release(key)
    r.clock += .09
    return released if key == 7 else result


@pytest.mark.parametrize("slot", [2, 4])
@pytest.mark.parametrize("last", [1, 7])
def test_mixed_sweep_crossing_question_end_is_not_an_answer(slot, last):
    r = question(slot)
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for key in (3, 1, 2, 2):
            tap(r, key)
        r.done()
        engine = r.state.game_engine_state
        version = r.state.state_version
        for key in (last, 7, 2, 1, 3, 4, 7):
            outcome = tap(r, key)
            assert not any(e["type"] in {"audio_stop", "game_prompt"} for e in outcome["effects"])
            assert r.state.game_engine_state.round == engine.round
            assert r.state.game_engine_state.challenge_attempts == engine.challenge_attempts == 0
            assert r.state.game_engine_state.wrong_attempts == 0
            assert r.state.game_engine_state.held == ()
            assert r.state.state_version == version
        assert r.state.game_audio_stage == "playing"
        r.clock += .8
        tap(r, current_challenge(engine).answer)
        assert r.state.game_engine_state.round == engine.round + 1


@pytest.mark.parametrize("previous", [(), (1,), (1, 2), (1, 2, 3), (1, 1, 1, 1, 1)])
def test_no_dead_time_for_isolated_taps_repetition_or_fast_answers(previous):
    r = question()
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for key in previous:
            tap(r, key)
        r.done()
        button = current_challenge(r.state.game_engine_state).answer
        tap(r, button)
        assert r.state.game_engine_state.round == 1


def test_sweep_is_scoped_to_one_input_owner():
    r = question()
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for key in (3, 2, 1, 3):
            tap(r, key)
    r.done()
    with r.runtime.button_input_scope("physical:2:physical_hid"):
        tap(r, current_challenge(r.state.game_engine_state).answer)
    assert r.state.game_engine_state.round == 1


def test_short_seven_while_not_an_option_owns_neither_audio_nor_timer():
    r = question(4)
    old = r.state.playback_lease
    assert 7 not in game_answer_buttons(r.state.game_engine_state)
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        assert r.press(7)["reason"] == "game_exit_pending"
        assert next_deadline(r.state.game_engine_state) == r.clock + EXIT_RECOGNITION_S
        r.clock += .09
        assert r.release(7)["reason"] == "game_exit_aborted"
        assert r.state.playback_lease == old
        r.done()
        result = tap(r, 7)
        assert result["reason"] == "game_exit_aborted"
        assert r.state.game_engine_state.wrong_attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["rfid", "guest", "silent_pickup", "silent"])
async def test_real_hid_short_seven_during_retry_and_deliberate_exit(tmp_path, monkeypatch, entry):
    h = PanelStand(tmp_path, identity=(entry == "rfid"))
    stand, clock = h.stand, h.harness.clock
    h.app.audio.play_owned = lambda *a, **k: None
    h.app.audio.play_pcm_stream_owned = lambda *a, **k: None
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter("/synthetic-only", lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)

    async def edge(key, down):
        hid.feed_key(key + 1 if key else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)

    async def advance(seconds):
        await h.harness.advance(seconds)
        await h.app.flush_silent_hold_timers()
        await h.app.flush_game_timers()

    async def press(key, duration=.08):
        await edge(key, True)
        await advance(duration)
        await edge(key, False)
        await advance(.08)

    try:
        if entry.startswith("silent"):
            await press(6, 5.2)
            if entry == "silent_pickup":
                await edge(0, False)
                await h.done()
        else:
            if entry == "rfid":
                await h.ready()
            await edge(0, False)
            await advance(5)
            await h.done()
            if entry == "guest":
                await h.control("skip_interview")
            await h.done()
            assert h.state.mode == "exhibition_menu_tutorial_buttons"
        await press(1)
        h.state.game_entry_seed = 0
        await press(2)
        engine = h.state.game_engine_state
        if entry == "silent":
            assert engine.game_id == "catch_light"
            await press(engine.target)
            assert h.state.game_engine_state.round > engine.round
        else:
            assert engine.game_id == "quiz"
            for _ in range(4):
                if h.state.game_audio_stage == "playing":
                    break
                await h.done()
            assert h.state.game_audio_stage == "playing"
            # Exercise a real, legitimate miss followed by a second prompt.
            wrong = next(k for k in (1, 2) if k != current_challenge(engine).answer)
            await press(wrong)
            assert h.state.game_engine_state.wrong_attempts == 1
            old = h.state.playback_lease
            assert old and h.state.active_audio_id == "GAME_PROMPT"
            direct = []
            single = h.app.led.set_element

            def observe(channel, state, transition_ms=0):
                direct.append((channel, state, transition_ms))
                single(channel, state, transition_ms)

            monkeypatch.setattr(h.app.led, "set_element", observe)
            for key in (7, 1, 7):
                await press(key)
                assert h.state.playback_lease == old
            # Deliver mixed key-downs and overlapping releases in one HID batch,
            # including cancellation of a pending seven. Do not serialize UI
            # dispatch from the test until all edges have been queued.
            for i, key in enumerate((7, 4, -7, 2, -4, 3, -2, -3)):
                hid.feed_key(abs(key) + 1, int(key > 0), timestamp=clock.now() + i * .04)
            await settle_physical_inputs(stand)
            await advance(.32)
            assert h.state.playback_lease == old
            assert not h.state.game_engine_state.held
            assert not h.state.accepted_buttons_down
            assert not stand._physical_pending and not stand._physical_pending_count
            assert not direct
            await h.done()
            await press(2)
            assert h.state.game_engine_state.wrong_attempts == 1
            assert h.state.game_engine_state.round == 0
            assert h.state.game_audio_stage == "playing"
            await press(7)
            assert h.state.game_engine_state.wrong_attempts == 1
        await edge(7, True)
        await advance(EXIT_READY_S + .01)
        assert h.state.mode == "game_menu"
        assert h.state.game_engine_state is None
        await edge(7, False)
        assert h.state.mode == "game_menu"
        assert not stand.operator.snapshot()["alert"]
    finally:
        await h.close()


def test_miss_narrowing_seven_does_not_reduce_hold_recognition():
    r = Route("6-7")
    r.menu()
    r.state.game_entry_seed = 0
    r.start(2)
    r.ready()
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        engine = r.state.game_engine_state
        assert 7 in game_answer_buttons(engine)
        assert tap(r, 6)["reason"] == "game_retry"
        assert 7 not in game_answer_buttons(r.state.game_engine_state)
        old = r.state.playback_lease
        assert r.press(7)["reason"] == "game_exit_pending"
        assert next_deadline(r.state.game_engine_state) == r.clock + EXIT_RECOGNITION_S
        r.clock += .13
        # Overlap permanently disqualifies this hold. The new key down is
        # admitted as ordinary paused input, not swallowed by an exit branch.
        overlap = r.press(4)
        assert overlap["reason"] == "game_prompt_waiting"
        assert not overlap["effects"] and r.state.game_engine_state.held == (4, 7)
        assert r.state.game_engine_state.seven_exit_phase == "idle"
        assert next_deadline(r.state.game_engine_state) is None
        r.release(4)
        r.clock += EXIT_READY_S + .02
        assert r.release(7)["reason"] != "game_exited_by_long_button"
        assert r.state.mode == "game_active" and r.state.playback_lease == old
        assert r.state.game_engine_state.wrong_attempts == 1
        assert not r.state.game_engine_state.held
        # Narrowing did not remove the back gesture. A new solo hold is
        # recognized on the controller deadline even during the same prompt.
        assert r.press(7)["reason"] == "game_exit_pending"
        e = r.state.game_engine_state
        assert next_deadline(e) == r.clock + EXIT_RECOGNITION_S
        for step in (1, 7):
            e = r.state.game_engine_state
            r.clock = e.seven_exit_down_at + (EXIT_RECOGNITION_S if step == 1 else EXIT_READY_S)
            result = r.send("GameTimer", {"run_id": e.run_id, "round_generation": e.round_generation,
                "timer_generation": e.timer_generation, "gesture_generation": e.seven_gesture_generation,
                "deadline": next_deadline(e)})
            assert result["reason"] == ("game_exit_progress" if step == 1 else "game_exited_by_long_button")
        assert r.state.mode == "game_menu" and r.state.game_engine_state is None
        assert 7 in r.state.accepted_buttons_down
        r.release(7)
        assert r.state.mode == "game_menu"


@pytest.mark.parametrize("tail", [1, 4, 40])
def test_mixed_sweep_tail_never_scores_by_repetition_or_replays_after_a_pause(tail):
    r = question()
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for key in (1, 2, 3, 4):
            tap(r, key)
        r.done()
        answer = current_challenge(r.state.game_engine_state).answer
        for _ in range(tail):
            tap(r, answer)
        assert r.state.game_engine_state.round == 0
        assert r.state.game_engine_state.wrong_attempts == 0
        assert r.state.game_audio_stage == "playing"
        r.clock += .8
        assert r.state.game_engine_state.round == 0
        tap(r, answer)
        assert r.state.game_engine_state.round == 1


def test_sweep_leaves_voice_answers_open_even_without_a_pause():
    from dataclasses import replace
    r = question()
    engine = r.state.game_engine_state
    index = next(i for i, q in enumerate(engine.deck) if q.id == "quiz-6-7-02")
    r.state.game_engine_state = replace(engine, challenge_index=index)
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        for key in (1, 2, 3, 4):
            tap(r, key)
        r.done()
        assert tap(r, 2)["reason"] == "game_answer_sweep"
    result = r.send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "none"}, "Семь цветов")
    assert result["reason"] == "game_progress"
    assert r.state.game_engine_state.round == 1
    assert r.state.game_engine_state.seven_exit_phase == "idle"


def test_three_separate_deliberate_holds_exit_after_continuous_mixed_input():
    r = question()
    with r.runtime.button_input_scope("physical:1:physical_hid"):
        seen = set()
        for _ in range(3):
            engine = r.state.game_engine_state
            assert engine.run_id not in seen
            seen.add(engine.run_id)
            for key in (1, 2, 3, 4):
                tap(r, key)
            r.done()
            assert tap(r, 1)["reason"] == "game_answer_sweep"
            r.press(7)
            r.clock += EXIT_READY_S
            assert r.release(7)["reason"] == "game_exited_by_long_button"
            assert r.state.mode == "game_menu"
            assert not r.state.accepted_buttons_down
            r.start(2)
            r.done()
        r.done()
        tap(r, current_challenge(r.state.game_engine_state).answer)
        assert r.state.game_engine_state.round == 1


@pytest.mark.asyncio
async def test_short_arrow_does_not_steal_pending_audio_cues_but_confirmed_hold_does():
    from types import SimpleNamespace
    from app.foundation.game_presentation import GamePresentationMixin

    r = question(4)
    sid = r.state.session_id
    app = GamePresentationMixin()
    app.canonical_runtime = r.runtime
    app._game_cue_started = set()
    app._game_cue_tasks = {}
    app._session_epochs = {sid: 1}
    app.monotonic_now = lambda: r.clock
    frames = []
    app.led = SimpleNamespace(set_elements=frames.append)
    lease = r.state.playback_lease
    app._active_audio = {sid: {"playback_id": "id", "playback_lease": lease}}
    app._game_prompt_cues = {sid: ("id", lease, 1, ((0, (1, 2)),), "digits")}
    r.press(7)
    app._game_audio_started(sid, "id", lease, 1)
    assert sid in app._game_cue_tasks
    await app._game_cue_tasks[sid]
    assert len(frames) == 1
    r.clock += EXIT_RECOGNITION_S
    engine = r.state.game_engine_state
    decision = r.send("GameTimer", {
        "run_id": engine.run_id, "round_generation": engine.round_generation,
        "timer_generation": engine.timer_generation,
        "gesture_generation": engine.seven_gesture_generation,
        "deadline": next_deadline(engine),
    })
    assert decision["reason"] == "game_exit_progress"
    assert any(e["type"] == "audio_stop" for e in decision["effects"])
    app._game_cue_started.clear()
    app._game_audio_started(sid, "id", lease, 1)
    assert sid not in app._game_cue_tasks


def test_delayed_first_exit_frame_revokes_audio_once_and_stale_timer_cannot_repeat_it():
    r = question(2)
    lease = r.state.playback_lease
    r.press(7)

    def scope():
        e = r.state.game_engine_state
        return dict(run_id=e.run_id, round_generation=e.round_generation,
                    timer_generation=e.timer_generation, gesture_generation=e.seven_gesture_generation,
                    deadline=next_deadline(e))

    first = scope()
    r.clock += .87
    tick = r.send("GameTimer", first)
    assert r.state.game_engine_state.seven_exit_step > 1
    assert [e["type"] for e in tick["effects"]].count("audio_stop") == 1
    assert r.state.playback_lease is None
    assert not r.send("GameTimer", first)["effects"]
    second = scope()
    r.clock = second["deadline"]
    assert not any(e["type"] == "audio_stop" for e in r.send("GameTimer", second)["effects"])
    result = r.release(7)
    assert result["reason"] == "game_exit_aborted"
    assert len([e for e in result["effects"] if e["type"] == "game_prompt"]) == 1
    assert r.state.playback_lease and r.state.playback_lease != lease
    assert not r.send("GameTimer", second)["effects"]
