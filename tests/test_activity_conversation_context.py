"""Private conversation continuity; real APP contracts with synthetic providers."""
import json
import asyncio

import pytest

from test_contextual_game_flow import Harness
from test_stage1_nested_game_integrity import SyntheticVoice
from app.foundation.domain import Event
from app.foundation.schedule_weather import ProductionScheduleWeatherService
from test_card_doctors_profile import doctor_card, NAME
from test_profile_onboarding import Harness as ProfileHarness
from test_contextual_game_flow import Model
from app.foundation.system_prompt import build_system_prompt
from app.foundation.s2s import AudioTurnResult, STTResult
from test_game_audio_reminder_race import SPEECH, SILENCE
from app.foundation.s2s import MockSpeechRecognizer


def flow(*answers):
    h = Harness(*answers, band="6-7")
    h.voice = SyntheticVoice()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = h.voice
    return h


def prompt_data(prompt, label="APPROVED_FACTS_DATA"):
    return json.loads(next(line.split("=", 1)[1] for line in prompt.splitlines()
                           if line.startswith(label + "=")))


@pytest.mark.asyncio
@pytest.mark.parametrize("question,kind", [("Какое сегодня число?", "date"),
                                           ("Какая сейчас погода?", "weather")])
async def test_public_typed_result_retains_source_but_history_waits_for_owned_completion(question, kind):
    h = flow("<say>Мне нравятся облака.</say>", "<say>Весной бывает тепло.</say>")
    try:
        await h.send("SpeechReceived", text="Мне нравятся облака")
        await h.send("SpeechReceived", text=question)
        text = h.voice.texts[-1]
        context = h.app.conversation_contexts[h.state.session_id]
        assert (question, text) not in context.history
        facts = prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt)
        info = facts["information"][kind]
        assert info["status"] == "available" and info["text"] == text
        assert info["delivered"] is False
        await h.done()
        assert h.app.conversation_contexts[h.state.session_id].history[-1] == (question, text)
        await h.send("SpeechReceived", text="Я люблю весну")
        sent = h.model.calls[-1][0]["content"]
        assert prompt_data(sent)["information"][kind]["delivered"] is True
        assert question in repr(h.model.calls[-1]) and text in repr(h.model.calls[-1])
        assert kind.upper() not in json.dumps(h.state.snapshot(), ensure_ascii=False)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending,outcome", [("natural", "completed"), ("button", "cancelled"),
                                          ("failure", "failed")])
async def test_story_terminal_restores_caller_and_projects_only_confirmed_experience(ending, outcome):
    h = flow("<say>У кота мягкая шерсть.</say>",
             '<action type="play_story" story_id="fixed_aibolit_v1"/>')
    try:
        await h.send("SpeechReceived", text="Я люблю кота")
        first = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send("SpeechReceived", text="Хочу послушать Айболита")
        lease = dict(h.app._active_audio[h.state.session_id])
        payload = {**lease, "response_id": lease["content_id"]}
        await h.send("AudioStarted", payload)
        if ending == "natural":
            await h.done()
        elif ending == "button":
            await h.key(7)
        else:
            await h.send("AudioFailed", {**payload, "error_code": "synthetic_playback_failure"})
        assert h.state.mode == "bear_dialogue"
        assert h.app.conversation_contexts[h.state.session_id].history[:1] == first
        data = prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt,
                           "LAST_STORY_RESULT_DATA")
        assert data["story_id"] == "fixed_aibolit_v1" and data["outcome"] == outcome
        assert data["playback_started"] is True
        assert data["playback_completed"] is (ending == "natural")
        assert "last_story" not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        await h.send("AudioCompleted", payload)
        assert prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt,
                           "LAST_STORY_RESULT_DATA") == data
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_interrupted_typed_reply_never_becomes_delivered_from_old_callback():
    h = flow("<say>Облака бывают разными.</say>")
    try:
        question = "Какое сегодня число?"
        await h.send("SpeechReceived", text=question)
        old = dict(h.app._active_audio[h.state.session_id])
        await h.send("SpeechReceived", text="Расскажи про облака")
        await h.send("AudioCompleted", {**old, "response_id": old["content_id"]})
        context = h.app.conversation_contexts[h.state.session_id]
        assert not any(pair[0] == question for pair in context.history)
        assert prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt)["information"]["date"]["delivered"] is False
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_information_ttl_is_not_extended_by_playback_completion():
    h = flow()
    try:
        await h.send("SpeechReceived", text="Какое сегодня число?")
        h.clock += 1
        await h.done()
        assert "date" in prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt)["information"]
        h.clock += h.state.dialogue_memory.ttl_seconds - 1
        facts = prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt)
        assert "date" not in facts.get("information", {})
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_unavailable_weather_stays_unavailable_in_followup_context():
    h = flow()
    h.app.schedule_weather = ProductionScheduleWeatherService(None)
    try:
        await h.send("SpeechReceived", text="Какая сейчас погода?")
        assert h.state.active_audio_id == "PHRASE_100"
        await h.done()
        info = prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt)["information"]["weather"]
        assert info["status"] == "unavailable" and info["delivered"] is True
        assert "source" not in info and not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("followup", ["Повтори, пожалуйста", "А как его зовут?"])
async def test_private_clinic_followup_uses_typed_contract_without_sending_names_to_models(followup):
    h = ProfileHarness(doctor_card())
    model = Model("<say>Облака бывают разными.</say>")
    h.app.bounded_s2s.llm = model
    async def say(text):
        h.sequence += 1
        return await h.app.receive_async(Event("SpeechReceived", h.boundary.session_id, h.sequence,
            1., "test", {}, str(h.sequence), h.clock[0]), text)
    try:
        await h.ready()
        h.state.mode, h.state.handset = "bear_dialogue", "up"
        await say("Кто мой врач?")
        await h.complete()
        context = h.app.conversation_contexts[h.boundary.session_id]
        assert NAME not in repr(context.__dict__)
        info = prompt_data(h.app._canonical_audio_context(h.boundary.session_id).system_prompt)["information"]["card_doctors"]
        assert info == {"status": "available", "delivered": True, "private_values": "withheld"}
        await say(followup)
        assert h.state.active_audio_id == "TYPED_CARD_DOCTORS" and not model.calls
        await h.complete()
        await say("Поговорим про облака")
        assert len(model.calls) == 1 and NAME not in repr(model.calls)
        h.clock[0] = h.state.identity_expires_monotonic
        await h.app.expire_identity_leases()
        assert not h.app.conversation_contexts and not h.app._game_callers
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_ordinary_or_quoted_repeat_is_not_a_typed_tool_command():
    h = flow("<say>Хорошо, я слушаю.</say>", "<say>Расскажи ещё.</say>")
    try:
        await h.send("SpeechReceived", text="Какое сегодня число?")
        await h.done()
        for text in ("Я попросил повторить слово", "Он сказал «повтори»"):
            await h.send("SpeechReceived", text=text)
        assert len(h.model.calls) == 2 and h.state.dialogue_information_kind is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_guest_stale_profile_cache_cannot_supply_names_or_private_facts():
    h = flow()
    h.app._canonical_profiles[h.state.session_id] = {"display_name": "PRIVATE_GUEST_CACHE",
                                                   "card_doctor_names": [NAME]}
    try:
        prompt = h.app._canonical_audio_context(h.state.session_id).system_prompt
        assert "PRIVATE_GUEST_CACHE" not in prompt and NAME not in prompt
        await h.send("SpeechReceived", text="Кто мой врач?")
        await h.done()
        prompt = h.app._canonical_audio_context(h.state.session_id).system_prompt
        assert "PRIVATE_GUEST_CACHE" not in prompt and NAME not in prompt
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending,outcome", [("natural", "completed"), ("button", "cancelled"),
                                          ("failure", "failed")])
async def test_authored_catalogue_story_keeps_same_caller_and_reports_actual_terminal(ending, outcome):
    h = flow("<say>У кота мягкая шерсть.</say>", '<action type="open_catalog" catalog="new_stories"/>')
    try:
        await h.send("SpeechReceived", text="Я люблю кота")
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send("SpeechReceived", text="Хочу новую сказку")
        assert h.state.mode == "personal_story_theme" and h.app._game_callers
        await h.key(h.state.scene_menu_descriptor["items"][0]["slot"])
        assert h.state.mode == "personal_story_playing" and h.app._game_callers
        old = dict(h.app._active_audio[h.state.session_id])
        payload = {**old, "response_id": old["content_id"]}
        await h.send("AudioStarted", payload)
        if ending == "natural":
            await h.done()
        elif ending == "button":
            await h.key(7)
        else:
            await h.send("AudioFailed", {**payload, "error_code": "synthetic_playback_failure"})
        assert h.state.mode == "bear_dialogue" and not h.app._game_callers
        assert h.app.conversation_contexts[h.state.session_id].history[:1] == history
        data = prompt_data(h.app._canonical_audio_context(h.state.session_id).system_prompt,
                           "LAST_STORY_RESULT_DATA")
        assert data["kind"] == "authored" and data["outcome"] == outcome
        assert data["playback_completed"] is (ending == "natural")
    finally:
        await h.close()


@pytest.mark.parametrize("field", ["kind", "outcome", "caller", "information_status"])
def test_malformed_receipt_enums_are_omitted_without_exposing_private_values(field):
    story = {"story_id": "fixed_aibolit_v1", "kind": "recorded", "outcome": "completed",
             "caller": "bear_dialogue", "playback_started": True, "playback_completed": True}
    info = {"weather": {"status": "available", "text": "Погода известна.", "delivered": True},
            "card_doctors": {"status": "available", "text": "PRIVATE_CARD_VALUE", "delivered": True}}
    if field == "information_status":
        info["weather"]["status"] = {}
    else:
        story[field] = {}
    prompt = build_system_prompt(profile=None, state={"mode": "bear_dialogue",
        "dialogue_memory": {"last_story": story}}, approved_info=info)
    assert "PRIVATE_CARD_VALUE" not in prompt
    if field == "information_status":
        assert "weather" not in prompt_data(prompt)["information"]
    else:
        assert "LAST_STORY_RESULT_DATA=" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["root", "story"])
@pytest.mark.parametrize("urgent", [False, True])
async def test_pcm_semantic_owner_cannot_cross_root_reentry_or_story_replacement_but_safety_survives(scene, urgent):
    h = flow('<action type="play_story" story_id="fixed_aibolit_v1"/>',
             '<action type="play_story" story_id="fixed_neznayka_v1"/>')
    entered, release = asyncio.Event(), asyncio.Event()
    task = None

    class HeldSpeech:
        """STT protocol double without native-generation fences: test the APP fence itself."""
        async def feed_audio(self, sid, samples, context, **kwargs):
            entered.set()
            await release.wait()
            return AudioTurnResult("speech_end", stt=STTResult(
                "Пожар!" if urgent else "Игры" if scene == "root" else "Стоп", .99, 1.))

        async def cancel_session(self, sid):
            pass

    try:
        if scene == "root":
            await h.key(7)
            assert h.state.mode == "root_menu"
        else:
            await h.send("SpeechReceived", text="Хочу послушать Айболита")
            assert h.state.active_story_id == "fixed_aibolit_v1"
        h.app.s2s_audio = HeldSpeech()
        h.seq += 1
        task = asyncio.create_task(h.app.receive_audio_async(h.state.session_id, (.1,) * 512, h.seq))
        await asyncio.wait_for(entered.wait(), 2)
        if scene == "root":
            await h.key(2)
            await h.key(7)
            assert h.state.mode == "root_menu"
        else:
            await h.key(7)
            await h.done()
            await h.send("SpeechReceived", text="Хочу послушать Телефон")
            assert h.state.active_story_id == "fixed_neznayka_v1"
        release.set()
        result = await task
        if urgent:
            assert h.state.mode == "safety_stop" and h.state.safety_severity == "urgent"
        else:
            assert result["reason"].startswith("stale_"), result
            assert h.state.mode == ("root_menu" if scene == "root" else "fixed_story_playing")
            if scene == "story":
                assert h.state.active_story_id == "fixed_neznayka_v1"
    finally:
        release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


def hold_authored_preparation(h):
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.voice.synthesize
    async def synthesize(*args, **kwargs):
        if h.state.mode in {"personal_story_generating", "personal_story_validating"}:
            entered.set()
            await release.wait()
        return await original(*args, **kwargs)
    h.voice.synthesize = synthesize
    return entered, release


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Отмена", "Назад"])
async def test_quiet_authored_preparation_can_be_cancelled_by_actual_pcm_without_losing_caller(text):
    h = flow("<say>У кота мягкая шерсть.</say>", '<action type="open_catalog" catalog="new_stories"/>')
    pending = None
    entered, release = hold_authored_preparation(h)
    try:
        await h.send("SpeechReceived", text="Я люблю кота")
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send("SpeechReceived", text="Хочу новую сказку")
        pending = asyncio.create_task(h.key(h.state.scene_menu_descriptor["items"][0]["slot"]))
        await asyncio.wait_for(entered.wait(), 2)
        assert h.state.mode == "personal_story_generating"
        h.app.s2s_audio.recognizer = MockSpeechRecognizer(text, .99)
        h.seq += 1
        await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert h.state.mode == "bear_dialogue" and not h.app._game_callers
        assert h.app.conversation_contexts[h.state.session_id].history[:1] == history
        assert not h.app._personal_stories
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("urgent", [False, True])
async def test_preparing_pcm_owner_cannot_cancel_a_later_preparation_but_safety_survives(urgent):
    h = flow('<action type="open_catalog" catalog="new_stories"/>',
             '<action type="open_catalog" catalog="new_stories"/>')
    render_entered, render_release = hold_authored_preparation(h)
    speech_entered, speech_release = asyncio.Event(), asyncio.Event()
    requests, pending = [], None

    class HeldSpeech:
        async def feed_audio(self, sid, samples, context, **kwargs):
            speech_entered.set()
            await speech_release.wait()
            return AudioTurnResult("speech_end", stt=STTResult("Пожар!" if urgent else "Отмена", .99, 1.))
        async def cancel_session(self, sid):
            pass

    try:
        await h.send("SpeechReceived", text="Хочу новую сказку")
        requests.append(asyncio.create_task(h.key(h.state.scene_menu_descriptor["items"][0]["slot"])))
        await asyncio.wait_for(render_entered.wait(), 2)
        first = h.app._personal_stories[h.state.session_id].request_id
        h.app.s2s_audio = HeldSpeech()
        h.seq += 1
        pending = asyncio.create_task(h.app.receive_audio_async(h.state.session_id, (.1,) * 512, h.seq))
        await asyncio.wait_for(speech_entered.wait(), 2)
        await h.key(7)
        await requests[0]
        await h.done()
        await h.send("SpeechReceived", text="Хочу новую сказку")
        render_entered.clear()
        requests.append(asyncio.create_task(h.key(h.state.scene_menu_descriptor["items"][0]["slot"])))
        await asyncio.wait_for(render_entered.wait(), 2)
        current = h.app._personal_stories[h.state.session_id]
        assert current.request_id != first and h.state.mode == "personal_story_generating"
        speech_release.set()
        result = await pending
        if urgent:
            assert h.state.mode == "safety_stop" and h.state.safety_severity == "urgent"
        else:
            assert result["reason"].startswith("stale_"), result
            assert h.state.mode == "personal_story_generating" and h.app._personal_stories[h.state.session_id] is current
    finally:
        speech_release.set()
        render_release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await asyncio.gather(*requests, return_exceptions=True)
        await h.close()
