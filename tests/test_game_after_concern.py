"""An interrupted game must not seed another prompt after a concern."""
import pytest

from app.foundation.game_engine import current_challenge
from test_game_conversation_memory import game_voice
from test_stage1_nested_game_integrity import NestedGame
from test_transition_priority_acceptance import user_input


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["typed", "recognized_pcm"])
@pytest.mark.parametrize("line,reason,notice", [
    ("Мне плохо", "concern_dialogue_empathy", "child_complaint"),
    ("Мне больно", "ambiguous_pain_clarify", "ambiguous_distress"),
    ("Мне страшно", "ambiguous_fear_clarify", "ambiguous_distress"),
    ("Позови взрослого", "help_requested", None),
    ("Расскажи про кота", "dialogue_turn", None),
])
async def test_game_then_concern_and_fresh_turn(route, line, reason, notice):
    h = NestedGame()
    game_voice(h)

    async def speak(value):
        h.seq = max(h.app.sessions.get(h.sid).last_sequence,
                    h.state.last_sequence_by_source.get("uart_audio", 0), h.sequence)
        return await user_input(h, route, value)

    try:
        await h.launch("quiz")
        await h.terminal()
        await h.key(current_challenge(h.state.game_engine_state).answer)
        await h.key(7, duration=6.)
        await h.terminal()
        assert h.state.dialogue_memory.last_game["completed_rounds"] == 1
        offset = len(h.model.calls)
        h.model.answers.append("<say>Я слушаю.</say>")
        result = await speak(line)
        assert result["reason"] == reason
        assert h.state.non_critical_alert_kind == notice
        assert h.state.non_critical_alert_seq == int(bool(notice))
        if reason == "help_requested":
            assert h.state.mode == "safety_stop" and not h.state.dialogue_memory.last_game
            assert len(h.model.calls) == offset
            return
        if notice:
            if h.sid in h.app._active_audio:
                await h.terminal()
            h.model.answers.append("<say>О чём твой вопрос?</say>")
            again = await speak("У меня есть вопрос")
            assert again["reason"] == "dialogue_turn"
            assert h.state.non_critical_alert_seq == 1
        assert len(h.model.calls) > offset
        projected = "LAST_GAME_RESULT_DATA=" in str(h.model.calls[offset:])
        assert projected is (notice is None)
        assert bool(h.state.dialogue_memory.last_game) is (notice is None)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("while_playing", [False, True])
@pytest.mark.parametrize("line", ["Мне больно", "Мне плохо"])
async def test_story_cannot_repopulate_context_after_concern(while_playing, line):
    from test_activity_conversation_context import flow
    h = flow("<say>У кота мягкая шерсть.</say>",
             '<action type="play_story" story_id="fixed_aibolit_v1"/>')
    try:
        await h.send("SpeechReceived", text="Я люблю кота")
        await h.send("SpeechReceived", text="Хочу послушать Айболита")
        lease = dict(h.app._active_audio[h.state.session_id])
        payload = {**lease, "response_id": lease["content_id"]}
        await h.send("AudioStarted", payload)
        if not while_playing:
            await h.done()
            assert h.state.dialogue_memory.last_story["playback_completed"]
        outcome = await h.send("SpeechReceived", text=line)
        assert outcome["reason"] in ("ambiguous_pain_clarify", "concern_dialogue_empathy")
        assert h.state.non_critical_alert_seq == 1
        assert h.state.non_critical_alert_kind in ("ambiguous_distress", "child_complaint")
        await h.send("AudioCompleted", payload)
        assert h.state.dialogue_memory.last_story is None
        assert getattr(h.state, "_story_memory_owner", None) is None
        prompt = h.app._canonical_audio_context(h.state.session_id).system_prompt
        assert "LAST_STORY_RESULT_DATA=" not in prompt
        assert h.state.non_critical_alert_seq == 1
    finally:
        await h.close()


@pytest.mark.parametrize("intent, severity, active", [
    ("stale_concern", "concern", True), ("free_speech", "concern", False),
    ("free_speech", "urgent", False)])
def test_only_current_concern_interrupts_the_activity(intent, severity, active):
    from test_game_conversation_memory import Flow
    h = Flow().start()
    h.round()
    h.exit()
    h.done()
    h.start("free_lights")
    previous = h.state.dialogue_memory.last_game
    run = h.state.game_engine_state.run_id
    result = h.send("VoiceIntentReady", {"intent": intent, "safety_severity": severity},
                    transient_text="Мне плохо")
    if active:
        assert result["reason"] == "stale_concern_alert" and not result["effects"]
        assert h.state.game_engine_state.run_id == run
        assert h.state.dialogue_memory.last_game == previous
    else:
        assert not h.state.game_engine_state and h.state.dialogue_memory.last_game is None
    if severity == "urgent":
        assert h.state.mode == "safety_stop" and h.state.safety_severity == "urgent"
    else:
        assert h.state.non_critical_alert_kind == "child_complaint"
        assert h.state.non_critical_alert_seq == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("during_ring", [False, True])
async def test_pickup_inside_quiet_second_game_keeps_target_then_back(tmp_path, during_ring):
    from app.foundation.game_engine import desired_buttons
    from test_voice_goodbye import phone, lease
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        await tap(1)
        await advance(.2)
        await tap(2)
        assert h.state.active_game_id == "catch_light" and h.state.handset == "down"
        before = h.state.game_engine_state
        assert before.round == 0 and not lease(h)
        frame = h.qawire.snapshot()
        await edge(0, False)
        assert h.state.active_game_id == "catch_light"
        current = h.state.game_engine_state
        assert current.run_id == before.run_id and current.round == before.round
        assert frame | {4} == h.qawire.snapshot()
        assert events[-1] == "panel_handset_lifted"
        ring = lease(h)
        assert ring["content_id"] == "WELCOME_RING"
        await advance(.38)
        if not during_ring:
            await h.done(ring)
        await tap(desired_buttons(current)[0])
        assert h.state.game_engine_state.round == before.round + 1
        assert h.state.game_engine_state.run_id == before.run_id
        await tap(7)
        assert h.state.mode == "game_active"
        await advance(.12)
        await tap(7, 1.6)
        assert h.state.mode == "game_menu" and h.state.active_game_id is None
        assert h.state.dialogue_memory.last_game["game_id"] == "catch_light"
        assert h.state.dialogue_memory.last_game["completed_rounds"] == 1
        assert not h.state.pickup_ring_pending
        await advance(.55)
        assert h.stand.operator.snapshot()["alert"] is None
        if during_ring:
            previous = lease(h)
            assert (await h.done(ring))["reason"] == "stale_exhibition_audio_completion"
            assert lease(h) == previous
        assert h.state.mode == "game_menu"
