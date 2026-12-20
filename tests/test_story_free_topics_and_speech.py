"""Req 2: open-vocabulary safe story topics, Godzilla+self co-protagonism, and non-silent ASR handling."""
import json
import pytest

from app.foundation import personal_story as ps
from app.foundation import story_creative_context as creative
from app.foundation.personal_story import STORY_ID, parse_story_topic_request, story_messages
from app.foundation.scene_menus import CATALOGUE_CLARIFY_TEXT
from test_child_button_access import ChildHarness
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_onboarding_voice_slots import speech
from test_personal_story_service import engine


def test_godzilla_unblocked_and_open_topics_fragments_repeats_partial_work():
    # Self + Godzilla from child phrasing
    assert parse_story_topic_request("Про меня и про Годзиллу", allow_bare=True) == ("лес", "меня и Годзиллу")
    assert parse_story_topic_request("Хочу сказку про меня и про Годзиллу", require_invent=True) == ("лес", "меня и Годзиллу")
    assert parse_story_topic_request("Сказку про меня и про Годзиллу", require_invent=True) == ("лес", "меня и Годзиллу")
    # Fictional unknown characters, fragments, repeats, multiple themes
    assert creative.sanitize_story_hint("Бубликс") == "Бубликс"
    assert creative.sanitize_story_hint("Звездокрыл и банан") == "Звездокрыл и банан"
    assert creative.sanitize_story_hint("мм кот, кот и ээ робот") == "кот и робот"
    assert creative.sanitize_story_hint("ракету, дракона, принцессу, море") == "ракету и дракона и принцессу и море"
    # Partial safe extraction keeps safe subjects without dropping whole request
    assert creative.sanitize_story_hint("меня, про сову и диагноз") == "меня и сову"
    assert creative.sanitize_story_hint("Годзиллу и уколы") == "Годзиллу"
    # Unsafe-only or self-only-after-unsafe-drop stays blocked
    assert creative.sanitize_story_hint("меня и врача") is None
    assert parse_story_topic_request("Хочу, чтобы про меня была история с врачом и уколами", require_invent=True) is None
    # Profile interests complement explicit topic while topic remains primary
    ctx = creative.story_prompt_context(
        "меня и Годзиллу",
        ["рыжий кот"],
        {"display_name": "Рома", "age_years": 6, "grammatical_gender": "masculine", "interests": ["space", "dinosaurs"]},
    )
    assert ctx["topic_request"] == "меня и Годзиллу"
    assert ctx["required_subjects"] == ["Годзиллу"]
    assert ctx["profile_hints"]["interests"] == ["space", "dinosaurs"]
    msgs = story_messages("лес", "6-7", (), custom_topic="меня и Годзиллу",
                          profile_hints={"age_years": 6, "grammatical_gender": "masculine", "interests": ["space"]})
    sys_prompt = msgs[0]["content"]
    assert "Годзиллу" in sys_prompt and "actively participate across setting, problem, attempt and resolution" in sys_prompt


def test_catalogue_clarify_never_falsely_claims_not_heard():
    assert "не расслышал" not in CATALOGUE_CLARIFY_TEXT.casefold()


@pytest.mark.asyncio
@pytest.mark.parametrize("via_root", [False, True])
async def test_godzilla_and_self_plays_via_button6_and_root_menu(monkeypatch, via_root):
    import asyncio
    from app.foundation.stand import UARTLEDController
    h = ChildHarness()
    h.app.led = UARTLEDController(None, monotonic_now=h.app.monotonic_now, background_scheduler=False)
    fixture = engine("6-7")
    entered, release = asyncio.Event(), asyncio.Event()
    orig_stream = fixture.llm.stream_story

    async def gated(messages, token, cancelled):
        entered.set()
        await release.wait()
        async for chunk in orig_stream(messages, token, cancelled):
            yield chunk

    fixture.llm.stream_story = gated
    queued = asyncio.Event()
    play = h.app._play_typed_audio

    def trace(sid, audio, effect, *args, **kwargs):
        result = play(sid, audio, effect, *args, **kwargs)
        if effect.get("content_id") == "PERSONAL_STORY_STARTING":
            queued.set()
        return result

    h.app._play_typed_audio = trace
    h.app.bounded_s2s.llm = fixture.llm
    h.app.bounded_s2s.tts = fixture.tts
    h.app.bounded_s2s.voice = fixture.voice
    h.app.bounded_s2s.response_validator = fixture.response_validator

    async def no_cat(*a, **kw):
        raise AssertionError("custom Godzilla story must not render catalogue story")
    monkeypatch.setattr("app.foundation.demo_story_audio.render", no_cat)

    task = None
    try:
        await h.name(); await h.complete()
        await speech(h, "recognized_pcm", "Меня зовут Рома"); await h.complete()
        await speech(h, "recognized_pcm", "Мне шесть годиков"); await h.complete()
        await h.send("ExhibitionOnboardingComplete")
        await h.button(1); await h.release(1)
        await h.send("SpeechReceived", text="В главное меню")
        if via_root:
            task = asyncio.create_task(speech(h, "recognized_pcm", "Хочу сказку про меня и про Годзиллу"))
        else:
            await h.button(3); await h.release(3)
            assert (await h.button(6))["reason"] == "personal_story_topic_requested"
            await h.release(6)
            await h.complete()
            task = asyncio.create_task(speech(h, "recognized_pcm", "Про меня и про Годзиллу"))
        await asyncio.wait_for(entered.wait(), 3)
        # Story planning and the spoken confirmation use independent tasks.
        await asyncio.wait_for(queued.wait(), 3)
        assert h.state.mode == "personal_story_generating"
        assert h.state.active_audio_id == "PERSONAL_STORY_STARTING"
        assert h.app._active_audio[h.sid]["content_id"] == "PERSONAL_STORY_STARTING"
        assert h.app.led.exhibition_effects.snapshot()["effect"] == "wave"
        release.set()
        res = await asyncio.wait_for(task, 3)
        assert res["reason"] == "personal_story_ready"
        assert h.state.mode == "personal_story_playing" and h.state.active_story_id == STORY_ID
        assert any(handle.response_id == STORY_ID for handle in h.played)
        brief = json.loads(fixture.llm.calls[0][0]["content"].split("Brief: ", 1)[1])
        assert brief["topic_request"] == "меня и Годзиллу"
        assert brief["required_subjects"] == ["Годзиллу"]
    finally:
        release.set()
        if task is not None and not task.done():
            await asyncio.gather(task, return_exceptions=True)
        h.app.led.cancel_effects(clear=True)
        if h.sid in h.app.canonical_runtime.sessions:
            await h.send("HandsetPlaced")
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("via_root", [False, True])
async def test_pick_one_topic_after_a_hesitation_through_recognized_pcm(monkeypatch, via_root):
    h = ChildHarness()
    fixture = engine("6-7")
    h.app.bounded_s2s.llm = fixture.llm
    h.app.bounded_s2s.tts = fixture.tts
    h.app.bounded_s2s.voice = fixture.voice
    h.app.bounded_s2s.response_validator = fixture.response_validator

    try:
        await h.name()
        await h.complete()
        await speech(h, "recognized_pcm", "Меня зовут Саша")
        await h.complete()
        await speech(h, "recognized_pcm", "Мне шесть лет")
        await h.complete()
        await h.send("ExhibitionOnboardingComplete")
        await h.button(1)
        await h.release(1)
        await h.send("SpeechReceived", text="В главное меню")
        if not via_root:
            for button in (3, 6):
                await h.button(button)
                await h.release(button)
            await h.complete()
        mode = h.state.mode
        tentative = "Мишка, хочу историю про космос либо про море" if via_root else "Про космос или про море"
        await speech(h, "recognized_pcm", tentative)
        assert h.state.mode == mode
        assert not h.state.active_story_id and not fixture.llm.calls and not h.app._personal_stories
        assert h.state.active_audio_id == ("MENU_CLARIFY" if via_root else "PERSONAL_STORY_TOPIC")
        await h.complete()
        choice = "Мишка, придумай историю про белую сову" if via_root else "Про белую сову"
        await speech(h, "recognized_pcm", choice)
        assert h.state.mode == "personal_story_playing" and h.state.active_story_id == STORY_ID
        assert len(fixture.llm.calls) == 1
        brief = json.loads(fixture.llm.calls[0][0]["content"].split("Brief: ", 1)[1])
        assert brief["topic_request"] == "белую сову"
        assert sum(handle.response_id == STORY_ID for handle in h.played) == 1
    finally:
        await h.send("HandsetPlaced")
        await h.close()


@pytest.mark.asyncio
async def test_recognized_speech_in_menus_is_never_silently_dropped():
    from app.foundation.scene_menus import CATALOGUE_CLARIFY_TEXT, DAY_CLARIFY_TEXT, MENU_CLARIFY_ROOT_TEXT
    h = Harness("<say>Привет, я люблю сказки.</say>", mode="root_menu")
    render = quick_public_audio(h)
    try:
        # Unmatched ordinary child phrase in root_menu routes to dialogue instead of event_ignored
        r1 = await h.send("SpeechReceived", text="Привет мишка как дела")
        assert r1["reason"] == "dialogue_turn" and h.state.mode == "bear_dialogue"
        assert len(h.model.calls) == 1

        # Back to root_menu, quoted speech stays local and plays polite MENU_CLARIFY (never silent)
        await h.key(7); await h.done()
        r2 = await h.send("SpeechReceived", text="Мама сказала «я хочу кое-что рассказать»")
        assert h.state.mode == "root_menu" and len(h.model.calls) == 1
        assert any(MENU_CLARIFY_ROOT_TEXT[:14] in t for t in render.texts)

        # Unmatched request in schedule_weather still keeps reason='info_request_ignored' but plays DAY_CLARIFY
        h.state.root_menu_back_guard_until = None
        await h.key(7)
        assert h.state.mode == "schedule_weather"
        await h.done(); await h.done()
        assert h.state.scene_menu_phase == "repeat_listen"
        r3_unknown = await h.send("SpeechReceived", text="Непонятное слово")
        assert r3_unknown["reason"] == "scene_menu_repeat_noise_ignored"
        assert h.state.scene_menu_phase == "repeat_listen" and not h.state.active_audio_id
        await h.send("SpeechReceived", text="Нет")
        assert h.state.scene_menu_phase == "ready"
        await h.send("SpeechReceived", text="Мишка, непонятное слово.")
        assert any(DAY_CLARIFY_TEXT[:14] in t for t in render.texts)
        r3 = await h.send("SpeechReceived", text="Сколько градусов в треугольнике?")
        assert r3["reason"] in {"info_request_ignored", "clarify_audio_ready"}
        assert any(DAY_CLARIFY_TEXT[:14] in t for t in render.texts)
    finally:
        await h.close()
