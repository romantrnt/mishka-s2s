"""Question semantics reach actual LED frames, including owned prompt cues."""
import asyncio
import re
import pytest

from app.foundation.game_content import BANDS, build_deck
from app.foundation.game_engine import current_challenge, game_answer_buttons, next_deadline
from app.foundation.game_presentation import game_light_commands, game_light_frame
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, LIGHTING_ELEMENT_IDS, ExhibitionLightingEngine, LightingCommand
from test_digit_fill_encoding import opened, targets
from test_immersive_game_runtime import GameRuntime


QUESTIONS = tuple(question for band in BANDS
                  for question in build_deck("quiz", band, seed=3)
                  if question.age_band == band)
DIGITS = {pair[1] for pair in BUTTON_DIGIT_ELEMENTS.values()}
FILLS = set(BUTTON_FILL_ELEMENTS.values())


def expected_elements(question, buttons):
    mapping = BUTTON_FILL_ELEMENTS if question.display == "colors" else {
        button: pair[1] for button, pair in BUTTON_DIGIT_ELEMENTS.items()}
    return {mapping[button] for button in buttons}


@pytest.mark.parametrize("question", QUESTIONS, ids=lambda question: question.id)
def test_entire_question_bank_uses_only_its_answer_role(question):
    # Numeric questions can now open with a one-sentence concrete scenario
    # rather than beginning immediately with «Сколько».
    numeric = bool(re.search(r"\b(?:сколько|какое число|какой по счёту)\b", question.prompt, re.I))
    assert question.display == ("digits" if numeric else "colors")
    for buttons in (tuple(button for button, _ in question.options), (question.answer,)):
        actual = {element for element, state in game_light_commands(buttons, question.display) if state}
        assert actual == expected_elements(question, buttons)
        assert actual.isdisjoint(FILLS if numeric else DIGITS)
    assert len(QUESTIONS) == 96


@pytest.mark.parametrize("mode", ["legacy", "fill_color"])
def test_numeric_question_serial_commands_keep_all_fills_and_emblems_off(mode):
    adapter, wire = opened(mode)
    try:
        for buttons in (tuple(range(1, 8)), (2, 4, 7), (7,)):
            adapter.send_batch(game_light_frame(buttons, "digits"))
            expected = {BUTTON_DIGIT_ELEMENTS[button][1] for button in buttons}
            assert targets(wire) == {element: int(element in expected) for element in LIGHTING_ELEMENT_IDS}
    finally:
        adapter.close()


@pytest.mark.parametrize("mode", ["legacy", "fill_color"])
def test_color_question_serial_commands_keep_digits_and_emblems_off_then_restore_default_menu(mode):
    adapter, wire = opened(mode)
    try:
        for buttons in (tuple(range(1, 8)), (2, 4, 7), (7,)):
            adapter.send_batch(game_light_frame(buttons, "colors"))
            expected = {BUTTON_FILL_ELEMENTS[button] for button in buttons}
            assert targets(wire) == {element: int(element in expected) for element in LIGHTING_ELEMENT_IDS}
        adapter.send_batch(tuple(LightingCommand(element, int(element in FILLS), 140)
                                 for element in LIGHTING_ELEMENT_IDS))
        assert all(targets(wire)[element] == (2 if mode == "fill_color" else 0) for element in DIGITS | {4, 17})
    finally:
        adapter.close()


def test_color_frame_policy_survives_partial_shared_fill_updates_reconnect_and_retry():
    adapter, wire = opened()
    try:
        wire.failures = 1
        adapter.send_batch(game_light_frame((6,), "colors"))
        assert targets(wire)[2] == targets(wire)[4] == 0
        for active in (0, 1):
            adapter.send(LightingCommand(3, active))
            assert targets(wire)[2] == targets(wire)[4] == 0
        adapter.reconnect()
        adapter.send(LightingCommand(3, 1))
        assert targets(wire)[2] == targets(wire)[4] == 0
        # An explicitly ordinary menu indicator restores the existing fill-colour contract.
        adapter.send(LightingCommand(2, 0))
        assert targets(wire)[2] == 2 and targets(wire)[4] == 0
    finally:
        adapter.close()


def test_cancelled_color_frame_cannot_commit_its_indicator_policy():
    adapter, wire = opened()
    checks = 0
    def current():
        nonlocal checks
        checks += 1
        return checks < 3
    try:
        assert not adapter.send_batch(game_light_frame((6,), "colors"), is_current=current)
        adapter.send(LightingCommand(3, 1))
        assert targets(wire)[2] == targets(wire)[4] == 2
    finally:
        adapter.close()


def test_projection_metadata_does_not_change_binary_state_or_three_field_wire_contract():
    command = LightingCommand(2, 0, 140, follow_fill=False)
    assert command.to_wire() == b"2,0,140\n"
    assert command.as_dict() == {"element_id": 2, "state": 0, "transition_ms": 140}
    with pytest.raises(ValueError):
        LightingCommand(2, 0, follow_fill=0)
    assert all(command.follow_fill for command in game_light_frame((), "colors"))


def lit(h):
    return {int(element) for element, state in h.app.led.output.snapshot().items() if state}


async def play_start(h):
    handle = h.pcm[-1][0]
    h.app._game_audio_started(h.state.session_id, handle.playback_id,
                             handle.playback_lease, handle.generation)
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("fragment", ["лап у собаки", "цветов у светофора", "цветов принято", "огурец"])
async def test_question_entry_idle_hint_wrong_hint_and_narrowing_keep_same_role(monkeypatch, fragment):
    question = next(question for question in QUESTIONS if fragment in question.prompt)
    monkeypatch.setattr("app.foundation.game_engine.build_deck", lambda *args, **kwargs: (question,))
    h = GameRuntime(question.age_band)
    adapter, wire = opened()
    def assert_answer_frame():
        expected = expected_elements(question, game_answer_buttons(h.state.game_engine_state))
        assert lit(h) == expected
        adapter.send_batch(h.app.led.output.batches[-1])
        assert targets(wire) == {element: int(element in expected) for element in LIGHTING_ELEMENT_IDS}
    try:
        await h.start(2)
        assert_answer_frame()
        await play_start(h)
        assert lit(h).isdisjoint(FILLS if question.display == "digits" else DIGITS)
        await h.complete()
        assert_answer_frame()
        h.clock[0] = next_deadline(h.state.game_engine_state)
        [reminder] = await h.app.flush_game_timers()
        assert reminder["reason"] == "game_wait_hint"
        await play_start(h)
        assert lit(h).isdisjoint(FILLS if question.display == "digits" else DIGITS)
        await h.complete()
        assert_answer_frame()
        for misses in range(3):
            wrong = next(button for button in game_answer_buttons(h.state.game_engine_state)
                         if button != question.answer)
            retry = await h.key(wrong)
            assert retry["reason"] == "game_retry"
            await play_start(h)
            assert lit(h).isdisjoint(FILLS if question.display == "digits" else DIGITS)
            await h.complete()
            buttons = game_answer_buttons(h.state.game_engine_state)
            assert_answer_frame()
            assert len(buttons) == (1 if misses == 2 else 3)
    finally:
        adapter.close()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("playback", ["assembled", "streaming"])
async def test_success_cannot_leave_old_colored_frame_under_next_numeric_question(monkeypatch, playback):
    color = next(question for question in QUESTIONS
                 if question.age_band == "6-7" and question.display == "colors" and question.answer != 7)
    number = next(question for question in QUESTIONS if "цветов принято" in question.prompt)
    monkeypatch.setattr("app.foundation.game_engine.build_deck", lambda *args, **kwargs: (color, number))
    h = GameRuntime("6-7")
    h.app.led.exhibition_effects = ExhibitionLightingEngine(h.app.led.output, monotonic_now=lambda: h.clock[0],
                                                          background_scheduler=False)
    h.app.led.cancel_effects = h.app.led.exhibition_effects.cancel_effects
    try:
        await h.start(2)
        await h.complete()
        result = await h.key(color.answer)
        assert result["reason"] == "game_progress"
        assert current_challenge(h.state.game_engine_state) == number
        assert h.app.led.exhibition_effects.wave_phase == "game_success"
        if playback == "assembled":
            owner = h.app._game_prompt_cues[h.state.session_id]
            # Advance to the actual question cue; the feedback wave may precede it.
            h.app._game_prompt_cues[h.state.session_id] = (*owner[:3], ((0., tuple(range(1, 8))),), owner[4])
            await play_start(h)
        else:
            callbacks = []
            h.app.audio.play_pcm_stream_owned = lambda handle, stream, *, on_cue: callbacks.append(on_cue)
            effect = next(effect for effect in result["outputs"] if effect.get("type") == "game_prompt")
            token = h.app._active_audio[h.state.session_id]["token"]
            assert await h.app._stream_game_prompt(h.state.session_id, effect, token, lambda: True)
            callbacks[0](tuple(range(1, 8)))
        assert h.app.led.exhibition_effects.effect == "idle"
        assert lit(h) == DIGITS
        await h.complete()
        assert lit(h) == DIGITS
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("playback", ["assembled", "streaming"])
async def test_spoken_odd_option_supersedes_previous_success_animation(playback):
    h = GameRuntime("6-7")
    h.app.led.exhibition_effects = ExhibitionLightingEngine(
        h.app.led.output, monotonic_now=lambda: h.clock[0], background_scheduler=False)
    h.app.led.cancel_effects = h.app.led.exhibition_effects.cancel_effects
    streams = []
    try:
        await h.start(4)
        await h.complete()
        if playback == "streaming":
            h.app.audio.play_pcm_stream_owned = lambda handle, stream, *, on_cue: streams.append((stream, on_cue))
        result = await h.key(current_challenge(h.state.game_engine_state).answer)
        assert result["reason"] == "game_progress"
        assert h.app.led.exhibition_effects.wave_phase == "game_success"
        # A first individually narrated option owns its exact light even if
        # the previous answer's animation has not yet finished.
        question = current_challenge(h.state.game_engine_state)
        button = game_answer_buttons(h.state.game_engine_state)[0]
        if playback == "assembled":
            owner = h.app._game_prompt_cues[h.state.session_id]
            h.app._game_prompt_cues[h.state.session_id] = (*owner[:3], ((0., (button,)),), owner[4])
            await play_start(h)
        else:
            assert len(streams) == 1
            streams[0][1]((button,))
        assert h.app.led.exhibition_effects.effect == "idle"
        assert lit(h) == expected_elements(question, (button,))
        await h.complete()
        assert lit(h) == expected_elements(question, game_answer_buttons(h.state.game_engine_state))
    finally:
        for stream, _ in streams:
            await stream.aclose()
        await h.close()
