"""Child controls through real APP/simulator owners, with synthetic providers.

No live microphone, speaker, serial board or physical optical claims.
"""
import copy

import pytest

from app.foundation.game_engine import current_challenge, desired_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS, ELEMENT_TO_BUTTON
from app.foundation.domain import Event
from test_panel_session_actions import PanelStand
from test_stage1_nested_game_integrity import NestedGame
from test_game_conversation_memory import game_voice


async def dialogue_game(h, game, phase):
    await h.send("HandsetLifted")
    await h.key(6)
    await h.terminal()
    await h.send("SpeechReceived", text="Я люблю рисовать кота")
    h.model.answers.append(f'<action type="offer_game" game_id="{game}"/>')
    await h.send("SpeechReceived", text="Предложи игру")
    await h.terminal()
    await h.key(1)
    assert h.state.game_audio_stage == "starting"
    caller = h.app._game_callers[h.sid]["context"]
    history, turns = copy.deepcopy(caller.history), caller.turns
    old = [dict(h.app._active_audio[h.sid])]
    if phase != "starting":
        await h.terminal()
        assert h.state.game_audio_stage == "prompt"
        old.append(dict(h.app._active_audio[h.sid]))
    if phase == "failed":
        await h.terminal("AudioFailed")
        if h.sid in h.app._active_audio:
            old.append(dict(h.app._active_audio[h.sid]))
            await h.terminal("AudioFailed")
    return caller, history, turns, old


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
async def test_cancel_story_invitation_restores_the_actual_chooser_lights_and_new_choice(tmp_path, identity):
    h = PanelStand(tmp_path, identity=identity)
    try:
        if identity:
            await h.ready()
        await h.control("start")
        await h.key(2)
        page = copy.deepcopy(h.state.scene_menu_descriptor)
        await h.edge(1)
        ring = dict(h.app._active_audio["stand"])
        await h.edge(1)  # A still-held key cannot create another invitation.
        assert h.app._active_audio["stand"] == ring
        await h.edge(1, "release")
        await h.key(7)
        assert h.state.mode == "fixed_story_menu" and not h.app._active_audio
        assert h.state.scene_menu_descriptor == page
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [1, 2, 3, 4, 5, 7]
        effect = h.app.led.exhibition_effects
        assert effect.breathing_phase == "handset_required"
        assert effect._breathing_elements == frozenset(BUTTON_DIGIT_ELEMENTS[b][1] for b in range(1, 6))
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 0
        await h.done(ring)
        assert h.state.mode == "fixed_story_menu" and not h.app._active_audio
        await h.key(2)  # A fresh different choice after cancel is retained.
        selected = page["items"][1]["id"]
        assert h.state.active_story_id == selected
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        assert h.state.mode == "fixed_story_playing"
        assert h.app._active_audio["stand"]["content_id"] == selected
        await h.done(ring)
        assert h.app._active_audio["stand"]["content_id"] == selected
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [False, True])
@pytest.mark.parametrize("choice", [1, 2, 3, 4, 5])
async def test_silent_games_accept_one_fresh_choice_and_hook_bounce_preserves_the_run(tmp_path, identity, choice):
    h = PanelStand(tmp_path, identity=identity)
    try:
        if identity:
            await h.ready()
        await h.control("start")
        await h.edge(1)
        assert h.state.mode == "game_menu"
        repeated = await h.edge(1)
        assert repeated["reason"] in {"button_held", "exhibition_menu_choice_held"}
        assert h.state.mode == "game_menu" and h.state.game_engine_state is None
        await h.edge(1, "release")
        await h.edge(choice)
        engine = h.state.game_engine_state
        assert engine is not None
        run = engine.run_id
        repeated = await h.edge(choice)
        assert repeated["reason"] in {"button_held", "exhibition_menu_choice_held"}
        assert h.state.game_engine_state is engine and not h.app._active_audio
        await h.edge(choice, "release")
        await h.simulator.action({"action": "handset", "state": "up"})
        owner = copy.deepcopy(h.app._active_audio.get("stand"))
        lifted = await h.simulator.action({"action": "handset", "state": "up"})
        assert lifted["reason"] == "handset_already_lifted"
        assert h.state.game_engine_state.run_id == run
        assert h.app._active_audio.get("stand") == owner
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is None and not h.app._active_audio
        assert not h.app._game_timer_scopes
        if owner:
            await h.done(owner)
            assert h.state is None and not h.app._active_audio
        await h.control("start")
        assert h.state.mode == "menu_ready"
        assert h.state.active_game_id is None and h.state.game_engine_state is None
        assert not h.app._active_audio and not h.state.audio_open
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("game", ["quiz", "odd_one_out", "word_game"])
@pytest.mark.parametrize("phase", ["starting", "prompt", "failed"])
@pytest.mark.parametrize("return_terminal", ["AudioCompleted", "AudioFailed"])
async def test_whole_refusal_during_game_audio_or_failure_restores_exact_caller_and_consumes_held_key(game, phase, return_terminal):
    h = NestedGame()
    game_voice(h)
    try:
        caller, history, turns, old = await dialogue_game(h, game, phase)
        await h.send("ButtonPressed", {"button_id": 7})
        result = await h.send("SpeechReceived", text="Не хочу больше играть")
        assert result["reason"] == "game_exited_by_voice"
        assert h.state.mode == "bear_dialogue" and h.state.game_engine_state is None
        assert h.app.conversation_contexts[h.sid] is caller
        assert (caller.history, caller.turns) == (history, turns)
        current = dict(h.app._active_audio[h.sid])
        assert current["content_id"] == "DIALOGUE_RETURN"
        receipt = h.state.dialogue_memory.pending_spoken_prompt
        assert receipt.playback_id == current["playback_id"] and receipt.playback_lease == current["playback_lease"]
        spoken_return = h.render.texts[-1]
        assert receipt.text == spoken_return and spoken_return
        await h.send("ButtonPressed", {"button_id": 7})
        assert h.state.mode == "bear_dialogue"
        await h.send("ButtonReleased", {"button_id": 7})
        assert h.state.mode == "bear_dialogue"
        for owner in old:
            for terminal in ("AudioCompleted", "AudioFailed"):
                await h.terminal(terminal, owner)
                assert h.app._active_audio[h.sid] == current
                assert h.state.mode == "bear_dialogue"
                assert (caller.history, caller.turns) == (history, turns)
        assert not h.app._game_callers and not h.app._game_timer_scopes
        await h.terminal(return_terminal, current)
        # Only the actual owned natural return speaks into history. A failed
        # return, old game callback, or replay cannot invent another message.
        expected = history + ([('', spoken_return)] if return_terminal == 'AudioCompleted' else [])
        assert (caller.history, caller.turns) == (expected, turns)
        for terminal in ('AudioCompleted', 'AudioFailed'):
            await h.terminal(terminal, current)
            assert (caller.history, caller.turns) == (expected, turns)
        h.model.answers.append("<say>Продолжим говорить о коте.</say>")
        await h.send("SpeechReceived", text="Давай продолжим")
        resumed = h.app.conversation_contexts[h.sid]
        assert resumed.history[:-1] == expected
        assert resumed.history[-1] == ("Давай продолжим", "Продолжим говорить о коте.")
        assert resumed.turns == turns + 1
        messages = h.model.calls[-1]
        assert any("Я люблю рисовать кота" in message["content"] for message in messages)
        assert ({"role": "assistant", "content": spoken_return} in messages) == (return_terminal == 'AudioCompleted')
        assert all(m['content'] for m in messages if m['role'] == 'user')
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 2, 3])
async def test_day_selection_can_be_cancelled_changed_and_ended_without_any_microphone_input(tmp_path, slot):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(7)
        page = copy.deepcopy(h.state.scene_menu_descriptor)
        await h.key(slot)
        old = dict(h.app._active_audio["stand"])
        assert old["content_id"] == "RINGTONE" and not h.state.audio_open
        replacement = 1 + slot % 3
        await h.key(replacement)
        assert h.state.mode == "schedule_weather"
        assert h.state.scene_menu_descriptor == page
        assert h.state.pending_tool == ("schedule", "date", "weather")[replacement - 1]
        current = dict(h.app._active_audio["stand"])
        assert current["playback_lease"] != old["playback_lease"]
        await h.done(old)
        assert h.app._active_audio["stand"] == current
        await h.key(7)
        assert not h.app._active_audio and h.state.mode == "root_menu"
        assert h.state.pending_tool is None
        await h.control("end")
        await h.done(current)
        assert not h.app._active_audio and not h.state.interaction_open
        assert h.state.pending_tool is None and h.state.pending_mode is None
        assert not any(h.app.led.output.snapshot().values())
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("game", ["quiz", "odd_one_out"])
async def test_failed_unheard_game_instruction_lights_only_the_retry_and_exit_controls(game):
    h = NestedGame()
    game_voice(h)
    try:
        _, _, _, old = await dialogue_game(h, game, "failed")
        assert h.state.game_audio_stage == "prompt_failed"
        assert h.state.expected_inputs == ["button_5", "button_7", "handset_down"]
        assert not h.app._active_audio and not h.app._game_timer_scopes
        lit_buttons = {ELEMENT_TO_BUTTON[int(element)] for element, value in h.output.snapshot().items()
                       if value and int(element) in ELEMENT_TO_BUTTON}
        assert lit_buttons == {5, 7}, (game, h.output.snapshot())
        assert h.output.snapshot()[str(BUTTON_FILL_ELEMENTS[5])] == 1
        assert h.output.snapshot()[str(BUTTON_FILL_ELEMENTS[7])] == 1
        assert h.output.snapshot()[str(BUTTON_DIGIT_ELEMENTS[7][1])] == 0
        assert set(h.output.snapshot().values()) <= {0, 1}
        failed_frame = h.output.snapshot()
        for terminal in ("AudioCompleted", "AudioFailed"):
            await h.terminal(terminal, old[-1])
            assert h.state.game_audio_stage == "prompt_failed"
            assert h.output.snapshot() == failed_frame
        assert (await h.key(5))[0]["reason"] == "game_prompt_manual_retry"
        owner = dict(h.app._active_audio[h.sid])
        await h.terminal("AudioCompleted", old[-1])
        assert h.app._active_audio[h.sid] == owner
        await h.terminal()
        assert h.state.game_audio_stage == "playing"
        answer = current_challenge(h.state.game_engine_state).answer
        await h.key(answer)
        assert h.state.game_engine_state.round == 1
        assert (await h.key(7, duration=6.))[1]["reason"] == "game_exited_by_long_button"
        assert h.state.mode == "bear_dialogue"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_success_feedback_does_not_flash_the_entire_board(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(1)
        await h.key(2)
        target = desired_buttons(h.state.game_engine_state)[0]
        assert (await h.key(target))["reason"] == "game_progress"
        effect = h.app.led.exhibition_effects
        assert effect.wave_phase == "game_success"
        for stage in range(len(effect._wave_groups)):
            h.harness.clock.value = effect.started_at_monotonic + stage * effect._wave_stage_ms / 1000
            effect.advance(h.harness.clock.now(), force=True)
            assert not all(h.app.led.output.snapshot().values()), (stage, effect.snapshot())
        assert not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("feedback", ["success", "retry"])
async def test_game_feedback_preserves_the_frame_without_an_instant_global_clear(tmp_path, feedback):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(1)
        await h.key(2)
        target = desired_buttons(h.state.game_engine_state)[0]
        button = target if feedback == "success" else next(b for b in range(1, 5) if b != target)
        before = len(h.app.led.output.batches)
        await h.key(button)
        batches = h.app.led.output.batches[before:]
        assert not any(len(batch) == 18 and all(c.state == 0 and c.transition_ms == 0 for c in batch)
                       for batch in batches)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
async def test_wrong_game_answer_has_one_local_cue_then_restores_the_same_target(protocol):
    from test_quiet_game_feedback_owner import phone
    from test_quiet_game_continuity import choose, fills, digits, levels
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        await choose(2, tap, advance)
        engine = state().game_engine_state
        target = desired_buttons(engine)[0]
        wrong = next(b for b in range(1, 5) if b != target)
        original = (engine.run_id, engine.round, engine.round_generation, engine.firefly_seen, desired_buttons(engine))
        assert fills(wire) == {target} and not digits(wire)
        cursor = len(wire.lines)
        result = await edge(wrong, True)
        assert result['reason'] == 'game_retry'
        effect = h.stand.application.led.exhibition_effects
        assert effect.wave_phase == 'game_retry'
        stage_s = effect._wave_stage_ms / 1000
        # Mid-stage samples avoid float boundary ambiguity. Observe actual
        # serial commands: a single target-only dim/reaffirm, not a wrong-key
        # colour pulse. These are commanded levels/fades, not optical claims.
        target_values, wrong_values = [], []
        for stage in range(len(effect._wave_groups)):
            await advance(stage_s/2 if stage == 0 else stage_s)
            target_values.append(int(target in fills(wire)))
            wrong_values.append(int(wrong in fills(wire)))
            assert fills(wire) <= {target} and not digits(wire)
            assert not ({5, 16} & {ch for ch, level in levels(wire).items() if level})
            current = state().game_engine_state
            assert (current.run_id, current.round, current.round_generation, current.firefly_seen, desired_buttons(current)) == original
        assert target_values == [1, 0, 1, 1] and wrong_values == [0, 0, 0, 0], (target_values, wrong_values)
        await edge(wrong, False)
        await advance(stage_s)
        current = state().game_engine_state
        assert (current.run_id, current.round, current.round_generation, current.firefly_seen, desired_buttons(current)) == original
        assert fills(wire) == {target} and not digits(wire)
        commands = [tuple(map(int, line.split(b','))) for line in wire.lines[cursor:]]
        target_channel = BUTTON_FILL_ELEMENTS[target]
        wrong_channel = BUTTON_FILL_ELEMENTS[wrong]
        assert not any(ch == wrong_channel and value for ch, value, _ in commands)
        assert any(ch == target_channel and value == 0 and fade >= 240 for ch, value, fade in commands)
        assert any(ch == target_channel and value == 1 and fade >= 240 for ch, value, fade in commands)
        await silence()


@pytest.mark.asyncio
async def test_story_pause_uses_a_local_resume_cue_without_an_all_fill_flash(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(2)
        await h.key(1)
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        story = dict(h.app._active_audio["stand"])

        async def pause():
            return {"story_id": story["content_id"], "offset_ms": 50}

        h.app.audio.pause = pause
        before = len(h.app.led.output.batches)
        await h.key(6)
        assert h.state.mode == "story_pause_announcement"
        assert h.state.story_checkpoint_confirmed
        fill_ids = set(BUTTON_FILL_ELEMENTS.values())
        batches = h.app.led.output.batches[before:]
        assert not any({c.element_id for c in batch if c.state} >= fill_ids for batch in batches)
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 1
        guide = dict(h.app._active_audio["stand"])
        assert guide["content_id"] == "PHRASE_062"
        await h.done(story)
        assert h.app._active_audio["stand"] == guide
        await h.done()
        assert h.state.mode == "story_paused"
        await h.key(6)
        assert h.state.mode == "story_resume_announcement"
        await h.done()
        assert h.state.mode == "fixed_story_playing"
        assert h.state.active_story_id == story["content_id"]
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is None and not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("arrival", ["before_guide", "after_guide", "absent"])
async def test_story_pause_does_not_offer_resume_until_the_actual_checkpoint_arrives(tmp_path, arrival):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(2)
        await h.key(1)
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        story = dict(h.app._active_audio["stand"])

        async def pause():
            return None  # Browser transport acknowledges the position later.

        h.app.audio.pause = pause
        await h.key(6)
        assert not h.state.story_checkpoint_confirmed
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 0
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[7])] == 1
        guide = dict(h.app._active_audio["stand"])
        if arrival != "before_guide":
            await h.done()
            assert h.state.mode == "story_paused" and "button_6" not in h.state.expected_inputs
        if arrival == "absent":
            assert (await h.key(6))["reason"] == "story_checkpoint_pending"
            assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 0
            assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[7])] == 1
            return

        async def position(story_id):
            sequence = max(h.stand._audio_event_sequence, h.app.sessions.get("stand").last_sequence,
                           *h.state.last_sequence_by_source.values()) + 1
            h.stand._audio_event_sequence = sequence
            return await h.app.receive_async(Event("StoryPositionUpdated", "stand", sequence,
                h.harness.clock.now(), "audio_pause", {"story_id": story_id, "offset_ms": 50},
                f"synthetic-delayed-position:{sequence}", h.harness.clock.now()))

        assert (await position("foreign-story"))["reason"] == "story_checkpoint_ignored"
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 0
        assert (await position(story["content_id"]))["reason"] == "story_checkpoint_updated"
        assert h.state.story_checkpoint_confirmed
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[6])] == 1
        assert h.app.led.output.snapshot()[str(BUTTON_FILL_ELEMENTS[7])] == 1
        assert h.app.led.output.snapshot()[str(BUTTON_DIGIT_ELEMENTS[7][1])] == 0
        if arrival == "before_guide":
            assert h.app._active_audio["stand"] == guide
            await h.done()
        assert "button_6" in h.state.expected_inputs
        assert (await h.key(6))["reason"] == "story_resume_requested"
        await h.done()
        assert h.state.mode == "fixed_story_playing"
        assert h.state.active_story_id == story["content_id"]
    finally:
        await h.close()
