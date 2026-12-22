"""Regression tests for word_game, quiz, odd_one_out, and repeat_pattern UX fixes."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import pytest

from app.foundation.game_content import build_deck
from app.foundation.game_engine import (
    current_challenge,
    desired_buttons,
    game_answer_buttons,
    next_deadline,
    start,
    timer_step,
)
from app.foundation.game_presentation import GamePresentationMixin, _NUMERIC_WORDS
from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, PICTOGRAM_ELEMENTS
from app.foundation.word_game import CHAIN_WORDS, WordState, noun
from app.foundation.word_game_hints import example_for, hint_for, local_hint_request
from test_voice_game_lighting_ux import VoiceGameHarness


def test_word_game_pediatric_hint_guard_homograph_and_vocabulary():
    # 'рак' must never be offered as a bare hint example in a pediatric clinic.
    used_r = tuple(w for w in CHAIN_WORDS if w.startswith("р") and w != "рак")
    st_only_rak = WordState(used=used_r, required="р")
    assert example_for(st_only_rak, "5-7") is None

    # 'небо' must not become 'нёбо'.
    assert noun("небо", "5-7") == ("небо", None)

    # Every word in the expanded bank must be a valid noun.
    for word in ("ананас",
                 "альбом", "автомобиль", "насос", "нитка", "ножницы", "носок",
                 "нота", "радуга", "ракета", "ручка", "рюкзак", "юбка"):
        lemma, err = noun(word, "5-7")
        assert err is None and lemma == word, f"bank word failed noun(): {word!r} -> {lemma!r}, {err!r}"

    # Uncertain word without required letter uses calm retry; with required letter reminds of letter.
    msg0, level0 = hint_for(WordState(), "1-3", 0, reason="uncertain")
    assert "Не понял" in msg0 and len(msg0.split()) <= 8 and level0 == 1
    msg, level = hint_for(WordState(("кот",), "т"), "1-3", 0, reason="uncertain")
    assert "букву Т" in msg and len(msg.split()) <= 8 and level == 1
    assert local_hint_request("Подскажи мне")


@pytest.mark.asyncio
async def test_word_game_panel_stays_lit_after_accepted_turn():
    h = VoiceGameHarness(digit_mode="fill_color")
    try:
        await h.send("HandsetLifted")
        h.state.mode = "menu_ready"
        h.state.expected_inputs = [f"button_{i}" for i in range(1, 8)] + ["speech", "handset_down"]
        await h.tap(1)
        await h.tap(5)  # word_game
        assert h.state.active_game_id == "word_game"
        await h.complete()  # PHRASE_020
        await h.complete()  # GAME_PROMPT
        await h.send("SpeechReceived", text="Трактор")
        # Advance past the 320ms 4-stage success wave; panel must breathe, not go dark.
        h.advance(0.5)
        h.led.advance_effects(h.clock)
        lv = h.wire.levels()
        assert h.led.exhibition_effects.effect == "breathing"
        assert lv[PICTOGRAM_ELEMENTS[6]] == 1  # bear emblem lit
        assert lv[BUTTON_DIGIT_ELEMENTS[7][1]] == 0  # exit-only 7 never white
        assert any(lv[BUTTON_FILL_ELEMENTS[b]] == 1 for b in range(1, 7))
    finally:
        await h.app._cleanup_session_resources(h.sid)


def test_quiz_color_wait_hint_narrows_to_three_buttons():
    deck = build_deck("quiz", "1-3", seed=1)
    color_q = next(q for q in deck if q.display == "colors" and q.hints and q.hints[0].startswith("Осталось три огонька"))
    st = start("quiz", sequence=0, now=1.0, selection_button=2, age_band="1-3", immersive=True, seed=1)
    st = replace(st, deck=(color_q,), challenge_index=0, phase="playing",
                 response_deadline=21.0, hint_deadline=21.0)
    assert len(game_answer_buttons(st)) == 7
    out = timer_step(st, 21.5)
    assert out.status == "wait_hint"
    assert out.speech_text.startswith("Осталось три огонька")
    assert len(game_answer_buttons(out.state)) == 3
    assert color_q.answer in game_answer_buttons(out.state)


def test_odd_one_out_numeric_words_cover_6_7_deck():
    for word, value in (("восемь", 8), ("десять", 10), ("двенадцать", 12), ("двадцать", 20), ("тридцать", 30)):
        assert _NUMERIC_WORDS.get(word) == value
    deck = build_deck("odd_one_out", "6-7", seed=0)
    for q in deck:
        if any(lbl in {"восемь", "десять", "двенадцать", "двадцать", "тридцать"} for _, lbl in q.options):
            segs = GamePresentationMixin._game_prompt_segments(None, {
                "game_id": "odd_one_out", "display": q.display, "prompt": q.prompt, "options": q.options,
            })
            spoken_texts = [t for t, _, _ in segs]
            # Must use ordinal wording ("Первый вариант: десять.") instead of colliding "Один: десять".
            assert not any(t.startswith("Один:") for t in spoken_texts), f"collision in {q.id}: {spoken_texts}"


@pytest.mark.asyncio
async def test_repeat_pattern_voice_mode_defers_demo_until_praise_finishes_and_marks_collected():
    from test_owned_sequence_game import sequence_game
    h = VoiceGameHarness(digit_mode="fill_color")
    try:
        await h.send("HandsetLifted")
        h.state.mode = "menu_ready"
        h.state.expected_inputs = [f"button_{i}" for i in range(1, 8)] + ["speech", "handset_down"]
        await h.tap(1)
        await h.tap(3)  # repeat_pattern
        assert h.state.active_game_id == "repeat_pattern"
        await h.complete()  # PHRASE_020
        await h.complete()  # GAME_PROMPT
        assert h.state.game_engine_state.phase == "demonstrate"
        pattern = h.state.game_engine_state.pattern
        for _ in range(1 + 2 * len(pattern)):
            scope = h.app._game_timer_scopes[h.sid]
            h.clock = scope[-1]
            await h.app.flush_game_timers()
        assert h.state.game_engine_state.phase == "playing"
        await h.complete()  # PHRASE_042
        # First correct tap exposes collected feedback even in voice mode.
        first = pattern[0]
        r_first = await h.send("ButtonPressed", {"button_id": first})
        if first == 7:
            r_first = await h.send("ButtonReleased", {"button_id": first})
        else:
            await h.send("ButtonReleased", {"button_id": first})
        light_eff = next((e for e in r_first["outputs"] if e.get("type") == "lighting_preset" and e.get("preset") == "GAME_OUTPUT"), None)
        assert light_eff is not None and light_eff.get("collected") == [first]
        # Wrong press on next step: GAME_HINT plays BEFORE demonstration replays.
        wrong = next(b for b in range(1, 7) if b != pattern[1])
        await h.send("ButtonPressed", {"button_id": wrong})
        await h.send("ButtonReleased", {"button_id": wrong})
        assert h.state.active_audio_id == "GAME_HINT"
        assert h.state.game_engine_state.phase == "instruction"
        assert h.sid not in h.app._game_timer_scopes
        await h.complete()  # GAME_HINT finishes -> now demonstration begins
        assert h.state.game_engine_state.phase == "demonstrate"
        assert h.sid in h.app._game_timer_scopes
    finally:
        await h.app._cleanup_session_resources(h.sid)
