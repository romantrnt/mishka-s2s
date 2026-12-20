"""Point 3 (silent onhook retry/success visuals) and Point 7 (varied praise + sync visuals)."""
import pytest

from app.foundation.canonical_contract import PRAISE_PHRASES
from app.foundation.domain import Event
from app.foundation.game_engine import EXIT_READY_S, current_challenge, desired_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
from test_panel_session_actions import PanelStand
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
async def test_handset_down_onhook_games_retry_blink_and_visual_only_success(tmp_path):
    h = PanelStand(tmp_path)
    try:
        for slot, game_id in ((2, "catch_light"), (4, "find_pair"), (5, "press_together")):
            await h.control("start")
            await h.key(1)
            await h.key(slot)
            assert h.state.mode == "game_active" and h.state.active_game_id == game_id
            assert not h.app._active_audio

            target = desired_buttons(h.state.game_engine_state)
            wrong = next(b for b in (1, 2, 3, 4) if b not in target)
            r_wrong = await h.key(wrong)
            assert any(e.get("type") == "game_lighting" and e.get("animation") == "retry" and e.get("wrong_button") == wrong
                       for e in r_wrong["outputs"])
            assert h.app.led.exhibition_effects.wave_phase == "game_retry"
            assert not h.app._active_audio

            # After retry blink completes, active target buttons are cleanly restored.
            await h.harness.advance(0.45)
            h.app.led.advance_effects(h.harness.clock.now())
            if game_id == "press_together":
                assert h.app.led.exhibition_effects.effect == "breathing"
                assert h.app.led.exhibition_effects.breathing_phase == "press_together"
            else:
                assert h.app.led.exhibition_effects.effect == "idle"
                expected_elements = {BUTTON_FILL_ELEMENTS[b] for b in target}
                lit = {int(el) for el, val in h.app.led.output.snapshot().items() if val}
                assert lit == expected_elements

            # Complete one round silently -> synchronous visual success wave, ZERO audio.
            if game_id == "catch_light":
                r_ok = await h.key(target[0])
            elif game_id == "find_pair":
                await h.key(target[0])
                r_ok = await h.key(target[1])
            else:
                await h.edge(target[0], "press")
                r_ok = await h.edge(target[1], "press")
                await h.edge(target[0], "release")
                await h.edge(target[1], "release")
            assert r_ok["reason"] == "game_progress"
            assert h.app.led.exhibition_effects.wave_phase == "game_success"
            assert not h.app._active_audio
            await h.control("end")
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_handset_up_quiz_and_odd_one_out_rotate_praise_without_consecutive_repeats():
    h = Harness("3-5")
    try:
        for slot, game_id in ((2, "quiz"), (4, "odd_one_out")):
            await h.button(1); await h.release(1)
            await h.button(slot); await h.release(slot)
            await h.complete()  # PHRASE_020
            await h.complete()  # GAME_PROMPT round 0
            heard_praise = []
            for _ in range(len(PRAISE_PHRASES)):
                ch = current_challenge(h.state.game_engine_state)
                res = await h.button(ch.answer)
                rel = await h.release(ch.answer)
                if ch.answer == 7:
                    res = rel
                assert res["reason"] == "game_progress"
                prompt_eff = next(e for e in res["outputs"] if e.get("type") == "game_prompt")
                assert prompt_eff["feedback_phrase_id"] == "GAME_PRAISE"
                assert prompt_eff["feedback_text"] in PRAISE_PHRASES
                assert any(e.get("type") == "game_lighting" and e.get("animation") == "success" for e in res["outputs"])
                heard_praise.append(prompt_eff["feedback_text"])
                await h.complete()
            for prev, nxt in zip(heard_praise, heard_praise[1:]):
                assert prev != nxt
            assert set(heard_praise) == set(PRAISE_PHRASES)
            await h.button(7); await h.release(7)
            await h.send("HandsetPlaced")
            h.app.canonical_runtime.sessions.clear()
            from app.foundation.canonical_contract import CanonicalState
            h.app.canonical_runtime.sessions[h.sid] = CanonicalState(h.sid, mode="root_menu", handset="up", age_band="3-5")
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_handset_up_visual_game_rotates_praise_and_cancels_cleanly_on_rapid_answer_or_exit(tmp_path):
    h = PanelStand(tmp_path)
    try:
        # Enter catch_light on handset-down panel, then lift handset mid-game (clinical preserves game + audio!).
        h.app.canonical_runtime.exhibition_mode = False
        await h.control("start")
        await h.key(1)
        await h.key(2)
        assert h.state.mode == "game_active" and h.state.active_game_id == "catch_light"
        await h.simulator.action({"action": "handset", "state": "up"})
        assert h.app._active_audio["stand"]["content_id"] == "WELCOME_RING"
        await h.done()  # WELCOME_RING -> game_active capture_open
        praise_texts = []
        for _ in range(3):
            target = desired_buttons(h.state.game_engine_state)[0]
            r = await h.key(target)
            assert r["reason"] == "game_progress"
            assert h.app.led.exhibition_effects.wave_phase == "game_success"
            assert h.app._active_audio["stand"]["content_id"] == "GAME_PRAISE"
            praise_eff = next(e for e in r["outputs"] if e.get("content_id") == "GAME_PRAISE")
            praise_texts.append(praise_eff["text"])
        assert len(set(praise_texts)) == 3
        stale_praise = dict(h.app._active_audio["stand"])

        # Rapid exit to game_menu via hold-7 cancels audio and rejects stale GAME_PRAISE completion.
        await h.edge(7, "press")
        await h.harness.advance(EXIT_READY_S)
        await h.app.flush_game_timers()
        await h.edge(7, "release")
        assert h.state.mode == "game_menu"
        stale_cb = await h.app.receive_async(Event("AudioCompleted", "stand", h.stand._audio_event_sequence + 10,
            h.harness.clock.now(), "test", {**stale_praise, "response_id": "GAME_PRAISE"}))
        assert stale_cb["reason"] in {"game_praise_stale", "stale_exhibition_audio_completion", "stale_audio_callback"}
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_navigation_taps_and_free_lights_never_emit_praise(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()  # WELCOME_RING -> SECTION_ROOT
        await h.done()  # SECTION_ROOT -> ready
        r_nav = await h.key(1)  # MENU_GAME
        assert not any(e.get("content_id") == "GAME_PRAISE" or e.get("feedback_phrase_id") == "GAME_PRAISE"
                       for e in r_nav["outputs"])
        r_fl = await h.key(1)  # free_lights -> PHRASE_020
        await h.done()  # PHRASE_020 -> playing
        for b in (1, 2, 3):
            res = await h.key(b)
            assert not any(e.get("content_id") == "GAME_PRAISE" for e in res["outputs"])
            assert h.state.last_praise_text is None
    finally:
        await h.close()
