"""Final public control hints versus actual APP actions; synthetic PCM/output.

No physical button timing, audibility or optical acceptance is implied.
"""
import asyncio
import json
import re
from dataclasses import replace

import pytest

from app.foundation.game_content import build_deck
from app.foundation.game_engine import EXIT_READY_S, current_challenge, game_answer_buttons
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, FakeLightingOutput
from app.foundation.stand import UARTLEDController
from test_immersive_game_runtime import GameRuntime
from test_panel_session_actions import PanelStand
from test_scene_menu_runtime import Harness, Render
from test_personal_story_service import engine as story_engine


MENUS = [(1, "game_menu", "SECTION_GAME"), (2, "fixed_story_menu", "SECTION_FIXED_STORY"),
         (3, "personal_story_theme", "SECTION_STORY_THEMES"), (4, "support_menu", "SECTION_SUPPORT"),
         (7, "schedule_weather", "SECTION_DAY")]


async def key(h, button):
    result = await h.button(button)
    await h.release(button)
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("button,scene,short", MENUS)
async def test_first_and_repeat_menu_exit_copy_matches_actual_short_arrow(button, scene, short, record_property):
    h = Harness()
    try:
        await key(h, button)
        assert h.state.mode == scene
        first = h.state.scene_menu_descriptor["spoken_text"]
        await h.complete()
        await h.complete()
        await h.send("SpeechReceived", text="Нет")
        await key(h, 7)
        assert h.state.mode == "root_menu"
        if button == 7:
            await asyncio.sleep(.66)  # Existing back-button bounce guard, then a fresh menu choice.
        await key(h, button)
        assert h.state.mode == scene and h.state.active_audio_id == short
        repeat = h.render.texts[-1]
        await key(h, 7)
        assert h.state.mode == "root_menu"
        record_property("public_exit_receipt", json.dumps({"scene": scene, "first": first,
            "repeat": repeat, "actual_gesture": "short_press", "destination": h.state.mode}, ensure_ascii=False))
        assert "удерживай" not in first.casefold(), first
        assert "нажми стрелочку" in first.casefold(), first
    finally:
        await h.app._cleanup_session_resources(h.sid)
        await h.close()


async def panel_up(h):
    await h.control("start")
    await h.simulator.action({"action": "handset", "state": "up"})
    for _ in range(3):
        if "stand" in h.app._active_audio:
            await h.done()


@pytest.mark.asyncio
async def test_story_pause_exit_copy_matches_actual_short_arrow(tmp_path, record_property):
    h = PanelStand(tmp_path)
    try:
        await panel_up(h)
        await h.key(2)
        await h.key(1)
        story = h.state.active_story_id

        async def pause():
            return {"story_id": story, "offset_ms": 50}

        h.app.audio.pause = pause
        await h.key(6)
        text = h.app.bounded_s2s.tts.texts[-1]
        assert h.state.active_audio_id == "PHRASE_062"
        await h.key(7)
        assert h.state.mode == "fixed_story_choice_wave"
        record_property("public_pause_receipt", json.dumps({"text": text, "actual_gesture": "short_press",
            "destination": h.state.mode}, ensure_ascii=False))
        assert "удерживай" not in text.casefold(), text
        assert "нажми стрелочку" in text.casefold(), text
    finally:
        await h.close()


class Voice24(Render):
    async def synthesize(self, text, token, cancelled):
        return replace(await super().synthesize(text, token, cancelled), sample_rate=24000)


def game_harness(band="6-7"):
    h = GameRuntime(band)
    h.voice = Voice24()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = h.voice
    h.app.led = UARTLEDController(None, output=FakeLightingOutput(),
        background_scheduler=False, monotonic_now=lambda: h.clock[0])
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize("slot,game", [(1, "free_lights"), (2, "quiz"), (3, "repeat_pattern"),
                                      (4, "odd_one_out"), (5, "word_game")])
async def test_game_exit_hint_matches_short_answer_and_automatic_hold_commit(slot, game, record_property):
    h = game_harness()
    try:
        await h.start(slot)
        spoken = " ".join(h.voice.texts)
        assert h.state.active_game_id == game and "удерживай стрелочку" in spoken.casefold()
        await h.complete()
        await h.key(7)
        assert h.state.mode == "game_active"
        await h.send("ButtonPressed", {"button_id": 7})
        h.clock[0] += EXIT_READY_S
        await h.app.flush_game_timers()
        assert h.state.mode == "game_menu" and h.state.game_engine_state is None
        await h.send("ButtonReleased", {"button_id": 7})
        assert h.state.mode == "game_menu"
        record_property("public_game_exit_receipt", json.dumps({"game": game,
            "spoken": spoken, "short_press_exits": False, "hold_commits_at_s": EXIT_READY_S,
            "release_cannot_repeat_exit": True}, ensure_ascii=False))
    finally:
        await h.close()


QUESTIONS = [next(q for q in build_deck("quiz", band, seed=3) if fragment in q.prompt)
             for band, fragment in [("1-3", "Найди красный огонёк"), ("4-5", "лап у собаки"),
                                    ("6-7", "дней в неделе")]]


@pytest.mark.asyncio
@pytest.mark.parametrize("question", QUESTIONS, ids=lambda q: q.id)
async def test_quiz_public_prompt_and_narrowing_match_the_lit_answer_role(monkeypatch, question, record_property):
    monkeypatch.setattr("app.foundation.game_engine.build_deck", lambda *args, **kwargs: (question,))
    h = game_harness(question.age_band)
    receipts = []

    def receipt(stage):
        engine = h.state.game_engine_state
        buttons = game_answer_buttons(engine)
        mapping = BUTTON_FILL_ELEMENTS if question.display == "colors" else {
            button: pair[1] for button, pair in BUTTON_DIGIT_ELEMENTS.items()}
        lit = {int(element) for element, value in h.app.led.output.snapshot().items() if value}
        assert lit == {mapping[button] for button in buttons}
        receipts.append({"stage": stage, "display": question.display, "answer_buttons": list(buttons),
            "lit_count": len(lit), "lit_elements": sorted(lit), "synthetic_tts_text": h.voice.texts[-1]})

    try:
        await h.start(2)
        assert current_challenge(h.state.game_engine_state) == question
        await h.complete()
        receipt("question")
        assert len(game_answer_buttons(h.state.game_engine_state)) == 7
        for miss in range(3):
            wrong = next(button for button in game_answer_buttons(h.state.game_engine_state)
                         if button != question.answer)
            await h.key(wrong)
            await h.complete()
            receipt(f"miss_{miss + 1}")
            assert len(game_answer_buttons(h.state.game_engine_state)) == (3 if miss < 2 else 1)
        await h.key(question.answer)
        assert h.state.game_engine_state.round == 1
        asset = h.app.voice_manifest.resolve(question.phrase_id) if question.phrase_id else None
        record_property("public_quiz_receipt", json.dumps({"question": question.prompt,
            "asset_id": question.phrase_id, "asset_transcript": (asset or {}).get("transcript"),
            "correct_answer": question.answer, "stages": receipts}, ensure_ascii=False))
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", range(1, 6))
async def test_each_recorded_story_retains_selection_and_returns_without_old_audio(tmp_path, slot, record_property):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.key(2)
        selected = h.state.scene_menu_descriptor["items"][slot - 1]["id"]
        await h.key(slot)
        assert h.state.mode == "awaiting_handset" and h.state.active_story_id == selected
        invitation = dict(h.app._active_audio["stand"])
        assert invitation["content_id"] == "RINGTONE" and not h.state.audio_open
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        current = dict(h.app._active_audio["stand"])
        assert h.state.mode == "fixed_story_playing" and current["content_id"] == selected
        await h.done(invitation)
        assert h.app._active_audio["stand"] == current
        await h.key(7)
        assert h.state.mode == "fixed_story_choice_wave"
        await h.done(current)
        assert h.state.mode == "fixed_story_choice_wave"
        await h.simulator.action({"action": "handset", "state": "down"})
        assert h.state is None and not h.app._active_audio
        record_property("public_recorded_story_receipt", json.dumps({"slot": slot,
            "selected": selected, "retained_on_pickup": True, "tap_exit": True,
            "late_callbacks_ignored": True, "hangup_dark": True}))
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", range(1, 6))
async def test_root3_authored_slots_play_exact_catalogue_text_and_retain_the_set(slot, record_property):
    h = Harness("3-5")
    try:
        await key(h, 3)
        page = h.state.scene_menu_descriptor
        selection = [dict(item) for item in h.state.personal_story_selection]
        item = page["items"][slot - 1]
        selected = next(row for row in selection if row["id"] == item["id"])
        before = len(h.render.texts)
        result = await key(h, slot)
        assert result["reason"] == "personal_story_ready"
        assert h.state.mode == "personal_story_playing"
        assert h.app._active_audio[h.sid]["content_id"] == "PERSONAL_STORY"
        assert re.sub(r"\s+", "", "".join(h.render.texts[before:])) == re.sub(
            r"\s+", "", selected["text"].replace("{name}", "друг"))
        old = dict(h.app._active_audio[h.sid])
        await key(h, 7)
        assert h.state.mode == "root_menu" and not h.app._personal_stories
        await key(h, 3)
        assert h.state.personal_story_selection == selection
        assert h.state.scene_menu_descriptor["items"] == page["items"]
        current = dict(h.app._active_audio[h.sid])
        await h.send("AudioCompleted", {**old, "response_id": old["content_id"]})
        assert h.app._active_audio[h.sid] == current
        record_property("public_authored_story_receipt", json.dumps({"slot": slot,
            "id": item["id"], "title": item["title"], "exact_catalogue_text": True,
            "tap_returns_root": True, "same_set_on_reentry": True,
            "late_story_callback_ignored": True}, ensure_ascii=False))
    finally:
        await h.app._cleanup_session_resources(h.sid)
        await h.close()


@pytest.mark.asyncio
async def test_root3_authored_failure_allows_back_and_same_selection_recovery(record_property):
    h = Harness()
    original = h.render.synthesize
    try:
        await key(h, 3)
        selection = [dict(item) for item in h.state.personal_story_selection]

        async def unavailable(*args):
            return None

        h.render.synthesize = unavailable
        result = await key(h, 2)
        assert result["reason"] == "personal_story_unavailable"
        assert h.state.mode == "fixed_story_menu" and not h.app._personal_stories
        await key(h, 7)
        assert h.state.mode == "root_menu"
        h.render.synthesize = original
        await key(h, 3)
        assert h.state.personal_story_selection == selection
        assert (await key(h, 2))["reason"] == "personal_story_ready"
        assert h.state.mode == "personal_story_playing"
        await h.complete()
        assert h.state.mode == "root_menu" and not h.app._personal_stories
        record_property("public_authored_recovery_receipt", "unavailable→back→same slot→PCM→finish")
    finally:
        h.render.synthesize = original
        await h.app._cleanup_session_resources(h.sid)
        await h.close()


@pytest.mark.asyncio
async def test_root3_authored_down_selection_survives_pickup(tmp_path, record_property):
    h = PanelStand(tmp_path)
    # This fixture implements buffered synthetic output, as in its existing authored tests.
    h.app.audio._private_stream_play = None
    try:
        await h.control("start")
        await h.key(3)
        selected = h.state.scene_menu_descriptor["items"][4]["id"]
        await h.key(5)
        assert h.state.mode == "awaiting_handset" and h.state.pending_story_theme == selected
        assert h.app._active_audio["stand"]["content_id"] == "RINGTONE"
        assert not h.app._personal_stories
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.done()
        assert h.state.mode == "personal_story_playing"
        assert h.app._active_audio["stand"]["content_id"] == "PERSONAL_STORY"
        assert h.app._personal_stories["stand"].audio.samples
        await h.key(7)
        assert h.state.mode == "root_menu" and not h.app._personal_stories
        record_property("public_authored_pickup_receipt", json.dumps({"slot": 5,
            "id": selected, "retained_on_pickup": True, "tap_returns_root": True}))
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_root3_own_six_asks_subject_and_generates_without_catalogue_substitution(record_property):
    h = Harness("1-3")
    fixture = story_engine("1-3")
    bounded = h.app.bounded_s2s
    bounded.llm, bounded.response_validator = fixture.llm, fixture.response_validator
    try:
        await key(h, 3)
        assert 6 in h.state.scene_menu_descriptor["buttons"]
        assert (await key(h, 6))["reason"] == "personal_story_topic_requested"
        assert h.state.active_audio_id == "PERSONAL_STORY_TOPIC"
        assert h.render.texts[-1] == "Про что хочешь сказку?"
        await h.complete()
        bounded.tts, bounded.voice = fixture.tts, fixture.voice
        result = await h.send("SpeechReceived", text="Придумай сказку про лес")
        assert result["reason"] == "personal_story_ready"
        assert h.state.mode == "personal_story_playing" and len(fixture.llm.calls) == 1
        brief = json.loads(fixture.llm.calls[0][0]["content"].split("Brief: ", 1)[1])
        assert brief["topic_request"] == "лес"
        await key(h, 7)
        assert h.state.mode == "root_menu" and not h.app._personal_stories
        record_property("public_own_six_receipt", "root3→6→subject question→forest subject→synthetic generation→tap back")
    finally:
        await h.app._cleanup_session_resources(h.sid)
        await h.close()

