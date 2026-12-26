"""Real bounded/APP boundaries; only provider replies and PCM are synthetic."""
import asyncio
import json
import time

import pytest

from app.foundation.s2s import AudioChunk, ProfileContext
from test_activity_request_gate import classified, engine
from test_dialogue_attention import Voice, entered
from test_contextual_game_flow import Harness


GREETING = "Привет-привет, Роман!"
ANSWER = "Коты умеют тихо мурлыкать."
REPEAT = "Рад тебя слышать, я слушаю."


def wire(text, structured):
    return json.dumps({"type": "say", "text": text}, ensure_ascii=False) if structured else f"<say>{text}</say>"


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text", ["Мишка, расскажи про котов", "Здоровяк, почему коты мурлычут?",
                                  "Расскажи про котов"])
async def test_content_request_cannot_be_replaced_by_a_greeting_before_any_tts(text, structured):
    e, context, model, tts = engine(wire(GREETING, structured), wire(ANSWER, structured), structured=structured)
    context.profile = ProfileContext(display_name="Роман", age_band="6-7")
    try:
        result = await e.run_text_turn(text, context)
        assert result.chunks == (ANSWER,) and tts.texts == [ANSWER]
        assert len(model.calls) == 2 and all(call[-1]["content"] == text for call in model.calls)
        assert "GREETING_CONTEXT_DATA" in model.calls[0][0]["content"]
        assert not context.greeting_exchanged and context.history == [(text, ANSWER)]
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("reply", [REPEAT, "Привет ещё раз! Рад тебя слышать.",
                                 "Привет, Роман, ещё раз! Я слушаю."])
async def test_first_greeting_is_allowed_and_repeat_gets_a_warm_generated_acknowledgement(structured, reply):
    e, context, model, tts = engine(*(wire(text, structured) for text in (GREETING, GREETING, reply)), structured=structured)
    context.profile = ProfileContext(display_name="Роман", age_band="6-7")
    try:
        first = await e.run_text_turn("Привет, Мишка!", context)
        assert first.chunks == (GREETING,) and len(model.calls) == 1
        assert context.greeting_exchanged
        repeated = await e.run_text_turn("Мишка, привет!", context)
        assert repeated.chunks == (reply,) and tts.texts == [GREETING, reply]
        assert len(model.calls) == 3 and context.greeting_exchanged
        assert context.history == [("Привет, Мишка!", GREETING), ("Мишка, привет!", reply)]
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
async def test_unsolicited_greeting_repair_is_bounded_and_never_reaches_tts_or_marks_exchange():
    e, context, model, tts = engine(f"<say>{GREETING}</say>", f"<say>{GREETING}</say>")
    try:
        result = await e.run_text_turn("Мишка, расскажи про котов", context)
        assert result.fallback_reason == "provider_or_validation_failure" and len(model.calls) == 2
        assert not tts.texts and not context.history and not context.greeting_exchanged
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
async def test_current_greeting_instruction_has_one_explicit_policy_for_content_first_and_repeat():
    e, context, model, tts = engine(f"<say>{ANSWER}</say>", f"<say>{GREETING}</say>", f"<say>{REPEAT}</say>")
    try:
        for text, policy in (("Мишка, расскажи про котов", "reply_to_content"),
                             ("Привет, Мишка!", "first_greeting"),
                             ("Привет ещё раз, Мишка!", "repeat_greeting")):
            result = await e.run_text_turn(text, context)
            assert not result.fallback_reason
            assert f"CURRENT_GREETING_POLICY={policy}" in model.calls[-1][0]["content"]
            assert model.calls[-1][-1]["content"] == text
        assert tts.texts == [ANSWER, GREETING, REPEAT]
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_repeat_marker_never_authorizes_a_greeting_for_a_content_question(structured):
    e, context, model, tts = engine(wire("Привет, Роман, ещё раз!", structured), wire(ANSWER, structured), structured=structured)
    context.profile = ProfileContext(display_name="Роман", age_band="6-7")
    context.greeting_exchanged = True
    try:
        result = await e.run_text_turn("Мишка, расскажи про котов", context)
        assert result.chunks == (ANSWER,) and tts.texts == [ANSWER] and len(model.calls) == 2
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_content_greeting_repair_preserves_the_actual_requested_activity_and_its_gate(structured):
    from app.foundation.activity_requests import catalogue_request_candidate
    action = json.dumps({"type": "open_catalog", "catalog": "games"}) if structured else '<action type="open_catalog" catalog="games"/>'
    e, context, model, tts = engine(wire(GREETING, structured), action, structured=structured)
    e.activity_request_gate, requests = classified()
    # The original wording now takes the early candidate path. Use an
    # ordinary request that still needs a proposal and the semantic gate.
    text = "Мишка, предложи мне игру"
    try:
        assert catalogue_request_candidate(text, context) is None
        result = await e.run_text_turn(text, context)
        assert not result.fallback_reason and not result.chunks and not tts.texts
        assert len(result.actions) == 1 and result.actions[0].value == "open_catalog"
        assert result.activity_request.matches(text, result.actions[0], context)
        assert len(requests) == 1 and len(model.calls) == 2
        assert all(call[-1]["content"] == text for call in model.calls)
        assert not context.greeting_exchanged
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("decision", ["allow", "deny"])
async def test_early_greeting_candidate_still_needs_independent_authority(structured, decision):
    from app.foundation.activity_requests import catalogue_request_candidate
    text = "Мишка, давай попробуем какую-нибудь игру"
    e, context, model, tts = engine(wire(ANSWER, structured), structured=structured)
    e.activity_request_gate, requests = classified(decision)
    try:
        assert catalogue_request_candidate(text, context) == "games"
        result = await e.run_text_turn(text, context)
        assert requests and not context.greeting_exchanged
        if decision == "allow":
            assert not result.chunks and not tts.texts and not model.calls
            assert len(result.actions) == 1 and result.actions[0].value == "open_catalog"
            assert result.activity_request.matches(text, result.actions[0], context)
        else:
            assert not result.actions and not result.activity_request
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["window", "game_return", "root_reentry"])
async def test_actual_conversation_retains_greeting_across_renewal_or_same_visit_activity(boundary,monkeypatch):
    # This fixture is about the FIRST model greeting; select an ordinary
    # non-greeting authored question rather than randomly pre-greeting.
    monkeypatch.setattr('app.foundation.clinic_content.choice',
        lambda lines:'Что тебя сегодня удивило?' if 'Что тебя сегодня удивило?' in lines else lines[0])
    greeting = "Привет, рад тебя слышать!"
    h = await entered(f"<say>{greeting}</say>", f"<say>{greeting}</say>", f"<say>{REPEAT}</say>")
    try:
        await h.send("SpeechReceived", text="Привет, Мишка!")
        context = h.app.conversation_contexts[h.state.session_id]
        assert context.greeting_exchanged
        if boundary == "window":
            context.started_at = time.monotonic() - 121
        elif boundary == "game_return":
            h.app._load_game_asset = lambda phrase, token: AudioChunk((.1,) * 2400, 24000, token)
            await h.launch("free_lights")
            await h.key(7, duration=6.)
            await h.done()
        else:
            await h.key(7)
            assert h.state.mode == "root_menu" and h.state.session_id not in h.app.conversation_contexts
            await h.key(6)
            await h.done()
        await h.send("SpeechReceived", text="Мишка, привет!")
        context = h.app.conversation_contexts[h.state.session_id]
        assert context.greeting_exchanged and context.history[-1] == ("Мишка, привет!", REPEAT)
        assert h.render.texts.count(greeting) == 1
        await h.send("SessionReset")
        assert h.state.session_id not in h.app.conversation_contexts
        assert not h.state.dialogue_memory.greeting_exchanged
    finally:
        await h.close()


@pytest.mark.parametrize("text", ["Мишка, расскажи про приветливого кота", "Я сказал привет",
                                 "«Привет, Мишка!»", "Мишка, что значит слово «привет»?"])
def test_name_or_quoted_greeting_does_not_make_the_current_utterance_a_greeting(text):
    from app.foundation.system_prompt import greeting_request
    assert not greeting_request(text)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["AudioCompleted", "AudioFailed"])
async def test_actual_welcome_queued_stale_or_failed_is_not_a_completed_greeting(terminal):
    h = Harness(mode="idle")
    h.state.handset = "down"  # Valid pre-visit hardware state, before actual ingress.
    try:
        await h.send("HandsetLifted")
        h.clock += 6
        await h.app.flush_welcome_timers()
        owner = dict(h.app._active_audio[h.state.session_id])
        assert owner["content_id"] == "PHRASE_099" and not h.state.dialogue_memory.greeting_exchanged
        await h.send("AudioCompleted", {**owner, "response_id": owner["content_id"], "playback_lease": "stale"})
        assert not h.state.dialogue_memory.greeting_exchanged
        await h.send(terminal, {**owner, "response_id": owner["content_id"], "error_code": "synthetic_failure"})
        assert h.state.dialogue_memory.greeting_exchanged is (terminal == "AudioCompleted")
        assert "greeting_exchanged" not in json.dumps(h.state.snapshot())
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["reset", "replacement"])
async def test_cancelled_or_replaced_greeting_cannot_commit_the_visit_flag(boundary,monkeypatch):
    monkeypatch.setattr('app.foundation.clinic_content.choice',
        lambda lines:'Что тебя сегодня удивило?' if 'Что тебя сегодня удивило?' in lines else lines[0])
    h = await entered("<say>Привет, рад тебя слышать!</say>", f"<say>{ANSWER}</say>")
    spoken_intro = h.render.texts[-1]
    ready, release = asyncio.Event(), asyncio.Event()
    pending = None

    class HeldVoice(Voice):
        calls = 0
        async def synthesize(self, text, token, cancelled):
            self.calls += 1
            if self.calls == 1:
                ready.set()
                await release.wait()
            return await super().synthesize(text, token, cancelled)

    voice = HeldVoice()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = voice
    try:
        pending = asyncio.create_task(h.send("SpeechReceived", text="Привет, Мишка!"))
        await asyncio.wait_for(ready.wait(), 2)
        assert not h.state.dialogue_memory.greeting_exchanged
        if boundary == "reset":
            await h.send("SessionReset")
        else:
            await h.send("SpeechReceived", text="Мишка, расскажи про котов")
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        assert not h.state.dialogue_memory.greeting_exchanged
        if boundary == "reset":
            assert h.state.session_id not in h.app.conversation_contexts
        else:
            context = h.app.conversation_contexts[h.state.session_id]
            assert not context.greeting_exchanged and context.history == [('', spoken_intro),
                ("Мишка, расскажи про котов", ANSWER)]
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()


def test_strip_unsolicited_greeting_handles_comma_prefixes_and_preserves_pure_greetings():
    from app.foundation.system_prompt import strip_unsolicited_greeting

    assert strip_unsolicited_greeting("Привет, Рома, я тут!", "Рома") == "Я тут!"
    assert strip_unsolicited_greeting("Привет, у кота четыре лапы.", "Рома") == "У кота четыре лапы."
    assert strip_unsolicited_greeting("Привет! Я здесь, слушаю тебя.", "Рома") == "Я здесь, слушаю тебя."
    for pure in (
        GREETING,
        "Привет, Роман!",
        "Привет, Роман, ещё раз!",
        "Привет, друг!",
        "Привет! Рад тебя слышать.",
        "Привет, я Мишка!",
    ):
        assert strip_unsolicited_greeting(pure, "Роман") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_attention_turn_strips_leading_greeting_prefix_without_mismatch_repair(structured):
    reply = "Привет! Я здесь, слушаю тебя."
    e, context, model, tts = engine(wire(reply, structured), structured=structured)
    context.profile = ProfileContext(display_name="Рома", age_band="6-7")
    try:
        result = await e.run_text_turn("Мишка?", context)
        assert not result.fallback_reason
        assert result.chunks == ("Я здесь, слушаю тебя.",)
        assert tts.texts == ["Я здесь, слушаю тебя."]
        assert len(model.calls) == 1
        assert not context.greeting_exchanged
    finally:
        await e.cancel_session(context.session_id)
