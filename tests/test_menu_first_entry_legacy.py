"""Point 6: legacy first-entry menu narration, 'Повторить?', silence, and per-menu memory."""
import pytest

from app.foundation.scene_menus import SECTION_TEXTS
from story_catalogue_fixtures import tiny_stories
from test_panel_session_actions import PanelStand
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["yes", "no", "silence_timeout", "silence_retry"])
async def test_first_entry_full_narration_then_repeat_prompt_handles_yes_no_and_silence(tmp_path, answer):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    clock = [50.0]
    h.app.monotonic_now = lambda: clock[0]
    try:
        # First entry into game_menu plays full MENU_GAME matching descriptor['spoken_text'].
        await h.button(1); await h.release(1)
        assert h.state.mode == "game_menu"
        assert h.state.active_audio_id == "MENU_GAME"
        assert h.state.scene_menu_phase == "narrating"
        assert "game_menu" not in h.state.scene_menu_seen  # Only a completed narration counts as heard.
        spoken = h.state.scene_menu_descriptor["spoken_text"]
        assert h.render.texts[-1] == spoken
        assert all(item["title"] in spoken for item in h.state.scene_menu_descriptor["items"])

        # Complete full narration -> marks game_menu seen and asks PHRASE_009 ("Повторить меню?").
        res_q = await h.complete()
        assert res_q["reason"] == "scene_menu_repeat_question"
        assert "game_menu" in h.state.scene_menu_seen
        assert h.state.active_audio_id == "PHRASE_009"
        assert h.state.scene_menu_phase == "repeat_prompt"

        # Complete PHRASE_009 -> enters repeat_listen.
        res_l = await h.complete()
        assert res_l["reason"] == "scene_menu_repeat_listen"
        assert h.state.scene_menu_phase == "repeat_listen"

        if answer == "yes":
            res_yes = await h.send("SpeechReceived", text="Давай")
            assert res_yes["reason"] == "scene_menu_repeat_yes"
            assert h.state.active_audio_id == "MENU_GAME"
            # Completing replay finishes to ready cleanly without asking PHRASE_009 a second time.
            res_fin = await h.complete()
            assert res_fin["reason"] == "scene_menu_finished"
            assert h.state.scene_menu_phase == "ready"
            assert h.state.active_audio_id is None
        elif answer == "no":
            res_no = await h.send("SpeechReceived", text="Нет")
            assert res_no["reason"] == "scene_menu_repeat_no"
            assert h.state.scene_menu_phase == "ready"
            assert h.state.active_audio_id is None
        elif answer == "silence_timeout":
            assert h.sid in h.app._menu_repeat_deadlines
            clock[0] += h.app.MENU_REPEAT_TIMEOUT_S + 0.1
            fired = await h.app.flush_menu_repeat_timers()
            assert len(fired) == 1 and fired[0]["reason"] == "scene_menu_repeat_silence"
            assert h.state.scene_menu_phase == "ready" and h.state.active_audio_id is None
            # No second repeat question or timer scheduled.
            assert h.sid not in h.app._menu_repeat_deadlines
        else:
            res_sil = await h.send("VoiceIntentReady", {"intent": "input_retry", "safety_severity": "none"})
            assert res_sil["reason"] == "scene_menu_repeat_silence"
            assert h.state.scene_menu_phase == "ready" and h.state.active_audio_id is None

        # Return to root, then re-enter game_menu -> short orientation only; stories remain unseen!
        await h.button(7); await h.release(7)
        assert h.state.mode == "root_menu"
        await h.button(1); await h.release(1)
        assert h.state.mode == "game_menu"
        assert h.state.active_audio_id == "SECTION_GAME"
        assert h.render.texts[-1] == SECTION_TEXTS["SECTION_GAME"]
        await h.complete()

        await h.button(7); await h.release(7)
        await h.button(2); await h.release(2)
        assert h.state.mode == "fixed_story_menu"
        assert h.state.active_audio_id == "MENU_FIXED_STORY"
        assert "fixed_story_menu" not in h.state.scene_menu_seen
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_early_interruption_keeps_menu_unheard_and_rapid_exit_blocks_stale_repeat(tmp_path):
    h = Harness()
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        # Enter game_menu and interrupt immediately before MENU_GAME finishes.
        await h.button(1); await h.release(1)
        first_lease = dict(h.app._active_audio[h.sid])
        assert first_lease["content_id"] == "MENU_GAME"
        await h.button(7); await h.release(7)
        assert h.state.mode == "root_menu"
        assert "game_menu" not in h.state.scene_menu_seen

        # Late completion of interrupted MENU_GAME must NOT emit PHRASE_009 in root_menu.
        stale = await h.send("AudioCompleted", {**first_lease, "response_id": "MENU_GAME"})
        assert stale["reason"] in {"stale_exhibition_audio_completion", "stale_audio_callback", "scene_menu_stale_audio"}
        assert (h.app._active_audio.get(h.sid) or {}).get("content_id") != "PHRASE_009"

        # Re-entry is deliberately brief after an interrupted attempt, but
        # only exact completed narration counts as hearing the numbered map.
        await h.button(1); await h.release(1)
        assert h.state.active_audio_id == "SECTION_GAME"
        assert "game_menu" not in h.state.scene_menu_seen
        await h.complete()
        assert "game_menu" not in h.state.scene_menu_seen

        await h.narrate()
        assert h.state.active_audio_id == "MENU_GAME"
        repeated = dict(h.app._active_audio[h.sid])
        assert repeated["playback_lease"] != first_lease["playback_lease"]
        await h.send("AudioCompleted", {**first_lease, "response_id": "MENU_GAME"})
        assert h.app._active_audio[h.sid] == repeated
        assert "game_menu" not in h.state.scene_menu_seen
        res_q = await h.complete()
        assert res_q["reason"] == "scene_menu_finished"
        assert "game_menu" in h.state.scene_menu_seen
        await h.button(7); await h.release(7)
        await h.button(2); await h.release(2)
        res_q = await h.complete()
        assert res_q["reason"] == "scene_menu_repeat_question"
        assert h.state.active_audio_id == "PHRASE_009" and "game_menu" in h.state.scene_menu_seen

        # Rapidly leave the fresh menu while PHRASE_009 is queued.
        p9_lease = dict(h.app._active_audio[h.sid])
        await h.button(7); await h.release(7)
        await h.button(1); await h.release(1)
        assert h.state.mode == "game_menu"
        assert h.state.active_audio_id == "SECTION_GAME"
        stale_p9 = await h.send("AudioCompleted", {**p9_lease, "response_id": "PHRASE_009"})
        assert stale_p9["reason"] in {"stale_exhibition_audio_completion", "stale_audio_callback", "scene_menu_stale_audio"}
        assert h.state.mode == "game_menu" and h.state.active_audio_id == "SECTION_GAME"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_session_reset_clears_seen_while_clinical_silent_to_voice_lift_preserves_seen(tmp_path):
    h = PanelStand(tmp_path)
    # This fixture consumes complete synthetic PCM, not a browser stream.
    h.app.audio._private_stream_play = None
    try:
        # Session 1: complete fixed_story_menu narration, then return -> short SECTION_FIXED_STORY.
        await h.control("start")
        await h.key(2)
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()  # WELCOME_RING
        assert h.app._active_audio["stand"]["content_id"] == "MENU_FIXED_STORY"
        await h.done()  # MENU_FIXED_STORY -> PHRASE_009
        assert h.app._active_audio["stand"]["content_id"] == "PHRASE_009"
        await h.done()  # PHRASE_009 -> repeat_listen
        assert "fixed_story_menu" in h.state.scene_menu_seen
        await h.key(7)  # Back to root
        await h.done()  # First heard root tour
        await h.key(2)  # Re-enter fixed_story_menu -> short SECTION_FIXED_STORY!
        assert h.app._active_audio["stand"]["content_id"] == "SECTION_FIXED_STORY"
        await h.done()

        # Clinical silent->voice transition within the same session keeps seen memory.
        h.app.canonical_runtime.exhibition_mode = False
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is not None and "fixed_story_menu" in h.state.scene_menu_seen
        await h.control("end")
        h.app.canonical_runtime.exhibition_mode = True
        await h.simulator.action({"action": "handset", "state": "down"})

        # New session starts prompts fresh.
        await h.control("start")
        await h.key(2)
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()  # WELCOME_RING
        assert h.app._active_audio["stand"]["content_id"] == "MENU_FIXED_STORY"
    finally:
        await h.close()
