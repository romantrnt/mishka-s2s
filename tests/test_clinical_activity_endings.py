"""Synthetic child speech through the real VAD, activity gate, catalogue and return."""
import json

import pytest

from test_activity_request_gate import classified
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_dialogue_json_lifecycle import catalogue
from test_home_mixed_help_confidence import ConfidenceRecognizer, SPEECH, SILENCE


pytestmark = pytest.mark.asyncio


async def speak(h, text):
    await h.key(6)
    assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
    await h.done()
    recognizer = ConfidenceRecognizer(text, .99)
    h.app.s2s_audio.recognizer = recognizer
    h.seq += 1
    result = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
    assert recognizer.calls == 1
    return result


@pytest.mark.parametrize("text,story", [
    ("Мишка, включи Айболита, пожалуйста", "fixed_aibolit_v1"),
    ("Мишка, включи пожалуйста Айболита", "fixed_aibolit_v1"),
    ("Мишка, включи, пожалуйста, Айболита", "fixed_aibolit_v1"),
    ("Можно мне, пожалуйста, Айболита?", "fixed_aibolit_v1"),
    ("Включи, пожалуйста, сказку про Айболита", "fixed_aibolit_v1"),
    ("Хочу послушать, эээ, Айболита", "fixed_aibolit_v1"),
    ("Почитай, пожалуйста, про бельчонка", "fixed_squirrel_v1"),
    ("Включи, пожалуйста, «У Лукоморья дуб зелёный»", "fixed_lukomorye_v1"),
])
async def test_story_request_keeps_title_across_asr_pause(tmp_path, text, story):
    h = Harness(mode="root_menu")
    try:
        quick_public_audio(h)
        h.app.canonical_runtime.stories = catalogue(tmp_path)
        h.app.bounded_s2s.activity_request_gate, checks = classified()
        result = await speak(h, text)
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == story
        assert not h.model.calls and len(checks) == 1
        check = json.loads(checks[0]["messages"][1]["content"])
        assert check["target"] == story and check["proposed_action"] == "play_story"
        assert [e["asset"] for e in result["outputs"] if e["type"] == "play_fixed_story"] == [story + ".wav"]
        assert not any(e["type"] == "narrate_scene_menu" for e in result["outputs"])
        await h.done()
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_RETURN"
        assert not h.app._game_callers
    finally:
        await h.close()


@pytest.mark.parametrize("text,decision", [
    ("Мишка, включи, пожалуйста, Айболита", "block"),
    ("Мишка, не включай, пожалуйста, Айболита", "allow"),
    ("Мама сказала «Мишка, включи, пожалуйста, Айболита»", "allow"),
    ("«Включи, пожалуйста, Айболита»", "allow"),
    ("Я не хочу, пожалуйста, не надо Айболита", "allow"),
    ("Хочу послушать, эээ, не Айболита", "allow"),
    ("Мишка, включи, пожалуйста, не Айболита", "allow"),
    ("Включи, пожалуйста, Айболита или Лукоморье", "allow"),
    ("Включи, пожалуйста, Айболита, сказала мама", "allow"),
    ("Включи, пожалуйста, Айболита, отмена", "allow"),
    ("Включи, пожалуйста, Айболита, хватит", "allow"),
])
async def test_politeness_never_grants_story_consent(tmp_path, text, decision):
    # A provider proposing the title cannot replace current evidence or approval.
    h = Harness('<action type="play_story" story_id="fixed_aibolit_v1"/>',
                '<say>Хочешь поговорить?</say>', mode='root_menu')
    try:
        quick_public_audio(h)
        h.app.canonical_runtime.stories = catalogue(tmp_path)
        h.app.bounded_s2s.activity_request_gate, checks = classified(decision)
        result = await speak(h, text)
        assert not h.state.active_story_id and not h.app._game_callers
        assert not any(e["type"] == "play_fixed_story" for e in result["outputs"])
        assert h.state.mode == "bear_dialogue"
        assert len(checks) == (1 if decision == "block" else 0)
    finally:
        await h.close()


@pytest.mark.parametrize("text", [
    "Включи, пожалуйста, викторину, отмена",
    "Включи, пожалуйста, игру со светом, сказала мама",
    "Хочу поиграть, эээ, в слова, хватит",
])
async def test_interrupted_choice_cannot_start_game(text):
    h = Harness('<say>Я слушаю.</say>', mode="root_menu")
    try:
        quick_public_audio(h)
        h.app.bounded_s2s.activity_request_gate, checks = classified("allow")
        result = await speak(h, text)
        assert not h.state.active_game_id and not h.app._game_callers
        assert not any(e["type"] == "game_started" for e in result["outputs"])
        assert not checks and h.state.mode == "bear_dialogue"
    finally:
        await h.close()
