"""Exercise the physical-capture shaped path with synthetic ASR/AEC only."""
import asyncio

import pytest

from clinical_menu_guide_helpers import say, scene
from test_game_prompt_capture_continuity import complete, completions, game_capture, started
from test_headless_capture_discontinuity import frames


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "Мишка, подскажи, что такое своя история?",
    "Мишка подскажи что такое своя история",
    "Здоровяк, объясни, пожалуйста, что значит новая сказка?",
    "Мишка, а можешь подсказать, как работает своя сказка?",
])
async def test_addressed_story_explanation_during_menu(text):
    async with scene("story") as (h, stand):
        old = h.state.playback_lease
        assert h.state.scene_menu_phase == "narrating"
        result = await say(h, stand, text)
        assert result["updates"] == ["story_menu_guide"]
        assert h.state.active_audio_id == "STORY_GUIDE"
        assert h.state.playback_lease != old
        assert h.state.mode == "personal_story_theme"


@pytest.mark.asyncio
@pytest.mark.parametrize("text,confidence", [
    ("Подскажи, что такое своя история?", .99),
    ("Мама, подскажи, что такое своя история?", .99),
    ("Мишка сказал, подскажи, что такое своя история?", .99),
    ('Мишка цитирует «подскажи, что такое своя история?»', .99),
    ("Мишка, подскажи, что такое своя история?", .4),
])
async def test_story_menu_not_interrupted_by_unowned_or_uncertain_text(text, confidence):
    async with scene("story") as (h, stand):
        lease = h.state.playback_lease
        result = await say(h, stand, text, confidence)
        assert "story_menu_guide" not in result["updates"]
        assert h.state.active_audio_id == "MENU_STORY_THEMES"
        assert h.state.playback_lease == lease


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "Мишка, повтори вопрос",
    "Мишка, повтори, пожалуйста, вопрос ещё раз",
    "Здоровяк, задай вопрос ещё раз",
    "Мишка я не расслышал вопрос",
])
async def test_repeat_recovers_the_same_question_and_one_actual_lease(text):
    async with game_capture() as (h, stand, *_):
        old = dict(h.app._active_audio[h.sid])
        game = h.state.game_engine_state
        before = (game.run_id, game.round, game.challenge_index, game.challenge_attempts)
        result = await say(h, stand, text)
        assert result["updates"] == ["game_voice_repeated"]
        assert h.state.active_audio_id == "GAME_PROMPT"
        repeated = h.state.playback_lease
        assert repeated != old["playback_lease"]
        await started(h)
        assert h.state.audio_status == "playing"
        dont_restart = await say(h, stand, text)
        assert dont_restart["updates"] == ["game_repeat_prompt_playing"]
        assert h.state.playback_lease == repeated
        game = h.state.game_engine_state
        assert (game.run_id, game.round, game.challenge_index, game.challenge_attempts) == before
        await h.send("AudioCompleted", {**old, "response_id": "GAME_PROMPT"})
        assert h.state.playback_lease == repeated
        await complete(h, stand)
        assert h.state.game_audio_stage == "playing"
        assert h.state.playback_lease is None
        again = await say(h, stand, text)
        assert again["updates"] == ["game_voice_repeated"]
        assert h.state.playback_lease != repeated


@pytest.mark.asyncio
@pytest.mark.parametrize("text,confidence", [
    ("Повтори вопрос", .99),
    ("Мама повтори вопрос", .99),
    ("Мишка сказал повтори вопрос", .99),
    ("Мишка, не повторяй вопрос", .99),
    ('«Мишка, повтори вопрос»', .99),
    ("Мишка, повтори вопрос", .4),
])
async def test_question_playback_ignores_echo_shape_other_addressee_and_untrusted_asr(text, confidence):
    async with game_capture() as (h, stand, *_):
        lease = h.state.playback_lease
        result = await say(h, stand, text, confidence)
        assert "game_voice_repeated" not in result["updates"]
        assert h.state.playback_lease == lease
        assert h.state.active_audio_id == "GAME_PROMPT"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["next_question", "back", "hangup"])
async def test_late_question_repeat_never_crosses_boundary(boundary):
    async with game_capture("Мишка, повтори вопрос", held=True) as (h, stand, _, results, entered, done):
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(entered.wait(), 2)
        if boundary == "next_question":
            await complete(h, stand)
            await h.button(2)
            await h.release(2)
            assert h.state.game_engine_state.round == 1
        elif boundary == "hangup":
            await h.send("HandsetPlaced")
        else:
            await h.button(7)
            advanced = h.app.monotonic_now() + 6.
            h.app.monotonic_now = lambda: advanced
            navigate = await h.release(7)
            assert navigate["reason"] == "game_exited_by_long_button"
            assert h.state.mode == "game_menu"
        done.set()
        await completions(h)
        assert "game_voice_repeated" not in results
        assert not getattr(h.app.canonical_runtime.sessions.get(h.sid), "_game_repeated_prompt_lease", None)


@pytest.mark.asyncio
async def test_simulator_intent_payload_cannot_replay_owned_question_during_playback():
    async with game_capture() as (h, _stand, *_):
        lease = h.state.playback_lease
        result = await h.send("SpeechReceived", {"intent": "game_question_repeat"},
                              "Мишка, повтори вопрос")
        assert result["reason"] != "game_voice_repeated"
        assert h.state.playback_lease == lease
