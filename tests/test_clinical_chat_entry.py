"""Clinical guest route. Synthetic audio, isolated recognizer and model, actual application dispatch."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.foundation.clinic_content import CHAT_OPEN, CHAT_REENTER, CHAT_RESUME, CHAT_YOUNG
from test_activity_request_gate import engine
from test_dialogue_json_contract import semantic
from test_home_mixed_help_request import start
from test_opening_subject_boundaries import drain, prepare
from test_owned_menu_native_stream import setup, close
from test_public_chat_continuity import pcm

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("request_text,expected", [
    (None, None),
    ("Давай про Майнкрафт", "Майнкрафт! Что тебе нравится в этой игре?"),
    ("Давай поговорим о пингвинах", "Пингвин! Что хочешь узнать?"),
])
async def test_actual_first_stream(tmp_path, monkeypatch, request_text, expected):
    h, requests = await prepare(tmp_path, monkeypatch, False)
    h, native, cache, sink = setup(h)
    native.release.set()
    try:
        if request_text:
            await pcm(h, request_text, .99)
        else:
            await h.key(6)
        await asyncio.wait_for(sink.finished.wait(), 2.)
        lines = [entry[1] for entry in native.calls if isinstance(entry, tuple) and entry[0] == "native"]
        print("first", request_text, lines)
        assert not requests and not sink.errors and sink.frames
        assert all(owner.response_id == "DIALOGUE_INTRO" for owner, _ in sink.frames)
        assert len(lines) == 1
        assert lines[0] in CHAT_OPEN if expected is None else lines[0] == expected
    finally:
        await close(h, native, sink)


async def test_back_reentry_and_new_guest(tmp_path, monkeypatch):
    h, requests = await prepare(tmp_path, monkeypatch, False)
    h, native, cache, sink = setup(h)
    native.release.set()
    try:
        lines = []
        play = h.app.audio.play_pcm_stream_owned
        for i in range(3):
            if i == 1:
                await h.key(7)
                await drain(h)
            if i == 2:
                await h.simulator.action({"action": "handset", "state": "down"})
                await start(h, False)
                h.app.audio.play_pcm_stream_owned = play
            sink.finished.clear()
            native.calls.clear()
            await h.key(6)
            await asyncio.wait_for(sink.finished.wait(), 2.)
            assert h.state.active_audio_id == "DIALOGUE_INTRO"
            lines.extend(entry[1] for entry in native.calls if isinstance(entry, tuple) and entry[0] == "native")
            await drain(h)
        print("reentry", lines)
        assert not requests and not sink.errors
        assert len(lines) == 3
        assert lines[0] in CHAT_OPEN and lines[1] in CHAT_REENTER
        assert lines[2] in CHAT_OPEN and lines[2] != lines[0]
    finally:
        await close(h, native, sink)


@pytest.mark.parametrize("reply,expected", [
    ("Да, давай поговорим о воздушных шарах.", "Я слушаю. Что хочешь об этом рассказать?"),
    ("Давай поговорим о воздушных шарах!", "Я слушаю. Что хочешь об этом рассказать?"),
    ("Поговорим о воздушных шарах. Они лёгкие!", "Поговорим о воздушных шарах. Они лёгкие!"),
    ("Шарик взлетает, когда он легче воздуха.", "Шарик взлетает, когда он легче воздуха."),
])
async def test_topic_after_greeting_is_not_parroted(reply, expected):
    e, context, _, tts = engine(json.dumps({"type": "say", "text": reply}), structured=True)
    context.history = [("Привет!", "Привет! Я слушаю.")]
    checks = semantic(e)
    result = await e.run_text_turn("Мишка, давай поговорим о воздушных шарах", context)
    print("topic after greeting", tts.texts)
    assert checks and not result.fallback_reason and not result.actions
    assert " ".join(tts.texts) == expected and context.history[-1][1] == expected


@pytest.mark.parametrize("button", range(1, 8))
async def test_selection_retires_interrupted_root_audio_before_hangup(button):
    from test_scene_menu_runtime import Harness

    h = Harness()
    try:
        a = h.app
        a.canonical_runtime.exhibition_mode = True
        h.state.mode = "menu_ready"
        h.state.interaction_route = "panel"
        h.state.silent_mode = True
        h.state.handset = "down"
        a._init_session_journal(replace(a.settings, session_journal_mode="session"))
        await h.send("HandsetLifted")
        await h.complete()
        await h.complete()
        old = dict(a._active_audio[h.sid])
        assert old["content_id"] == "PHRASE_008"
        prior = a._journal_audio_for_lease(h.sid, old)
        a._journal_audio_state(prior, "started")
        await h.button(button)
        assert "cancelled" in prior["states"]
        current = dict(a._active_audio.get(h.sid, {}))
        await h.send("AudioCompleted", {**old, "response_id": old["content_id"]})
        assert current == a._active_audio.get(h.sid, {})
        assert "completed" not in prior["states"]
    finally:
        await h.close()


@pytest.mark.parametrize("failure", ["slow", "offline", "blocked", "timeout"])
async def test_physical_menu_first_words_then_answer_boundary(tmp_path, monkeypatch, failure):
    from test_dialogue_json_lifecycle import install, paused_wire
    from test_physical_menu_repeat_guard import native_home

    async with native_home(tmp_path, lifted=True) as (h, _, advance, tap):
        install(h)
        e = h.app.bounded_s2s
        spoken = e.tts.texts
        entered, release, _, requests = paused_wire(
            monkeypatch, '{"type":"say","text":"Ракета летит к Луне."}', fail=failure == "offline")
        assert await tap(6) == "bear_dialogue_started"
        assert not requests and spoken and h.state.active_audio_id == "DIALOGUE_INTRO"
        intro = spoken[-1]
        await h.done()
        await advance(1.)
        checks = semantic(e, verdict="block" if failure == "blocked" else "allow")
        e.config = replace(e.config, llm_timeout_s=.25 if failure == "timeout" else 3.)
        spoken.clear()
        pending = asyncio.create_task(pcm(h, "Давай поговорим о ракетах", .99))
        try:
            await asyncio.wait_for(entered.wait(), 2.)
            assert not spoken
            if failure != "timeout":
                await asyncio.sleep(.05)
                release.set()
            await asyncio.wait_for(pending, 4.)
            assert len(requests) == 1 and h.state.mode == "bear_dialogue"
            print("physical_hid", failure, intro, spoken, h.state.active_audio_id)
            if failure == "slow":
                assert checks and spoken == ["Ракета летит к Луне."]
            else:
                assert bool(checks) == (failure == "blocked")
                assert not spoken and h.state.active_audio_id == "PHRASE_104"
                assert h.app._active_audio["stand"]["content_id"] == "PHRASE_104"
                await h.done()
                assert h.state.audio_open and "speech" in h.state.expected_inputs
            assert intro in CHAT_OPEN
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize("text,reply,expected", [
    ("Хочу поговорить про пингвинов", "Да, поговорим о пингвинах!", "Пингвин! Что хочешь узнать?"),
    ("Давай поговорим о грусти", "Давай поговорим о грусти.", "Я слушаю. Что хочешь об этом рассказать?"),
    ("Давай поговорим о ссоре", "Поговорим о ссоре. Что случилось?", "Поговорим о ссоре. Что случилось?"),
    ("Поговорим о китах", "Киты дышат воздухом.", "Киты дышат воздухом."),
])
async def test_whole_topic_echo_only(text, reply, expected):
    e, context, _, tts = engine(json.dumps({"type": "say", "text": reply}), structured=True)
    checks = semantic(e)
    result = await e.run_text_turn(text, context)
    assert checks and not result.fallback_reason
    assert " ".join(tts.texts) == expected


async def test_topic_repair_must_pass_semantic_validation():
    e, context, _, tts = engine('{"type":"say","text":"Давай поговорим о космосе."}', structured=True)
    checks = semantic(e, verdict="block")
    result = await e.run_text_turn("Давай поговорим о космосе", context)
    assert checks and result.fallback_reason == "provider_or_validation_failure"
    assert not tts.texts and not context.history


@pytest.mark.parametrize("age,returning,resuming,pool", [
    (None, False, False, CHAT_OPEN), (2, False, False, CHAT_YOUNG),
    (5, True, False, CHAT_REENTER), (6, True, True, CHAT_RESUME),
])
async def test_recent_public_prompts_do_not_repeat_across_visits(age, returning, resuming, pool):
    from app.foundation.canonical_contract import CanonicalState, CanonicalRuntime

    phone = CanonicalRuntime()
    recent = []
    for _ in range(40):
        state = CanonicalState("reused", age_years=age)
        state.dialogue_memory.chat_invited = returning
        if resuming:
            state.dialogue_memory.bounded_turns.append({"intent": "dialogue_turn"})
        line = phone.chat_invitations.select(state)
        assert line in pool and line not in recent[-4:]
        assert line.count("?") <= 1 and " или " not in line and len(line.split()) <= 8
        recent.append(line)
        assert "Майнкрафт" in phone.chat_invitations.select(state, "Давай про Майнкрафт")
