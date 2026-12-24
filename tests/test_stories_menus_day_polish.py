"""Regression tests for personal story switching, voice-pause lease cleanup, scene-menu mic, and Day AudioFailed."""
from __future__ import annotations

import asyncio
import pytest

from app.foundation.api import build_application
from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.personal_story import parse_story_topic_request
from test_personal_story_service import engine as story_engine


def test_story_starting_acknowledgement_and_fairy_tale_digit_counts():
    ack = CanonicalRuntime._story_starting_acknowledgement
    assert ack("меня и Годзиллу") == "Хорошо, придумаю сказку про тебя и Годзиллу."
    assert ack("Собачка") == "Хорошо, придумаю сказку про собачку."
    assert ack("белую сову") == "Хорошо, придумаю сказку про белую сову."
    assert ack("лес") == "Хорошо, придумаю сказку про лес."

    assert parse_story_topic_request("Про 3 поросят", allow_bare=True) == ("лес", "трёх поросят")
    assert parse_story_topic_request("Хочу сказку про 7 гномов", require_invent=True) == ("лес", "семи гномов")
    assert parse_story_topic_request("Про сов 123", allow_bare=True) is None


def test_story_topic_clarification_breaks_out_after_two_misses():
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.personal_story_capable = True
    rt.personal_story_individual_capable = True
    rt.handle(CanonicalEvent("HandsetLifted", "s1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["s1"]
    st.mode = "personal_story_theme"
    st.scene_menu_phase = "ready"
    st.substate = "individual_story_topic"
    st.active_audio_id = None
    for seq in (2, 3):
        r = rt.handle(
            CanonicalEvent("VoiceIntentReady", "s1", seq, st.state_version, "uart_audio", {"intent": "free_speech"}, f"c{seq}", float(seq), float(seq)),
            transient_text="непонятно",
            personal_welcome_answer_verified=True,
        )
        assert r["reason"] == "personal_story_topic_requested"
    r3 = rt.handle(
        CanonicalEvent("VoiceIntentReady", "s1", 4, st.state_version, "uart_audio", {"intent": "free_speech"}, "c4", 4.0, 4.0),
        transient_text="непонятно",
        personal_welcome_answer_verified=True,
    )
    assert r3["reason"] == "story_topic_clarification_exhausted"
    assert st.substate != "individual_story_topic"


@pytest.mark.parametrize("scene_mode", ["game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather", "support_menu"])
def test_all_voice_scene_menus_reopen_capture_after_repeat_no_or_finish(scene_mode):
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", "m1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["m1"]
    st.mode = scene_mode
    st.scene_menu_active = scene_mode
    st.scene_menu_phase = "repeat_listen"
    st.active_audio_id = None
    assert st.audio_open
    res = rt.handle(
        CanonicalEvent("VoiceIntentReady", "m1", 2, st.state_version, "uart_audio", {"intent": "no"}, "c2", 2.0, 2.0),
        transient_text="Нет",
        personal_welcome_answer_verified=True,
    )
    assert res["reason"] == "scene_menu_repeat_no"
    assert any(e.get("type") == "capture_open" for e in res["effects"]), f"missing capture_open for {scene_mode}"


def test_day_menu_audio_failed_recovers_cleanly_and_reopens_capture():
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", "d1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["d1"]
    st.mode = "schedule_weather"
    st.active_audio_id = "TYPED_WEATHER"
    st.playback_lease = "lease-1"
    assert st.audio_open
    res = rt.handle(
        CanonicalEvent("AudioFailed", "d1", 2, st.state_version, "audio", {"response_id": "TYPED_WEATHER", "playback_lease": "lease-1"}, "c2", 2.0, 2.0),
    )
    assert res["reason"] == "typed_information_finished"
    assert st.mode == "schedule_weather"
    assert any(e.get("type") == "capture_open" for e in res["effects"])


@pytest.mark.asyncio
async def test_personal_story_cancelling_job_does_not_reject_switch_as_jobs_busy():
    app, *_ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"), background_scheduler=False)
    fixture = story_engine("3-5")
    app.bounded_s2s.llm = fixture.llm
    app.bounded_s2s.tts = fixture.tts
    app.bounded_s2s.voice = fixture.voice
    app.bounded_s2s.response_validator = fixture.response_validator
    app.audio.private_pcm_supported = True
    app.audio.play_pcm_owned = lambda h, a: None

    async def slow():
        await asyncio.sleep(30)

    old_task = asyncio.create_task(slow())
    app._personal_story_jobs.add(old_task)
    old_task.cancel()  # Simulates _discard_personal_story cancelling the superseded task right before re-prepare.

    try:
        await app.receive_async(Event("HandsetLifted", "sw1", 1, 1.0, "test", {}, "c1", 1.0))
        st = app.canonical_runtime.sessions["sw1"]
        st.mode = "personal_story_generating"
        owner = await app._prepare_personal_story("sw1", {"theme": "лес", "custom_topic": "белую сову"}, 7)
        assert owner is not None
    finally:
        await app._cleanup_session_resources("sw1")
        if not old_task.done():
            old_task.cancel()
            await asyncio.gather(old_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_story_pause_checkpoint_clears_stale_story_audio_lease():
    clock = [10.0]
    app, *_ = build_application(
        settings=Settings(profile="mock", runtime_mode="clinical"),
        monotonic_now=lambda: clock[0],
        background_scheduler=False,
    )
    app.audio.pause = lambda: {"story_id": "story_1", "offset_ms": 1500}
    try:
        await app.receive_async(Event("HandsetLifted", "vp1", 1, clock[0], "test", {}, "c1", clock[0]))
        st = app.canonical_runtime.sessions["vp1"]
        st.mode = "fixed_story_playing"
        st.active_story_id = "story_1"
        st.active_audio_id = "story_1"
        st.playback_lease = "lease-story"
        st.audio_status = "playing"
        app._register_audio_lease("vp1", "story_1", 1, "pb-story", "lease-story", duration_ms=60000)
        assert "vp1" in app._active_audio
        # Direct voice pause ("Пауза") enters story_pause_announcement; when PHRASE_062 finishes
        # or if StoryPositionUpdated confirms pause in story_paused, no stale story lease may remain.
        st.mode = "story_paused"
        st.audio_status = "paused"
        res = await app._receive_canonical_event(Event(
            "StoryPositionUpdated", "vp1", 2, clock[0], "audio_pause",
            {"story_id": "story_1", "offset_ms": 1500}, "c2", clock[0],
        ))
        assert res["reason"] == "story_checkpoint_updated"
        assert st.mode == "story_paused" and st.active_audio_id is None
        assert "vp1" not in app._active_audio
    finally:
        await app._cleanup_session_resources("vp1")


def test_personal_story_natural_phrasing_relative_clauses_and_theme_clarification():
    from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
    from app.foundation.personal_story import parse_story_topic_request

    assert parse_story_topic_request("Мишка, пожалуйста, придумай сказку про котёнка", require_invent=True) == ("лес", "котёнка")
    assert parse_story_topic_request("Расскажи, пожалуйста, сказку про дракона", require_invent=True) is not None
    assert parse_story_topic_request("Давай придумаем сказку про космонавта", require_invent=True) is not None
    assert parse_story_topic_request("Хочу, чтобы ты придумал сказку про котёнка", require_invent=True) == ("лес", "котёнка")
    assert parse_story_topic_request("Про 1 зайчика", allow_answer=True) == ("лес", "одного зайчика")
    assert parse_story_topic_request("Про 10 котят", allow_answer=True) == ("лес", "десяти котят")
    assert parse_story_topic_request("Хочу другую сказку про дракона", require_switch=True) is not None
    assert parse_story_topic_request("А давай лучше про космос", require_switch=True) is not None
    sw = parse_story_topic_request("Поменяй на дракона", require_switch=True)
    assert sw is not None and not sw[1].startswith("на ")
    rel = parse_story_topic_request("Сказку про котёнка, который летал", allow_answer=True)
    assert rel is not None and "и который" not in rel[1]

    # Addressed unrecognized speech in personal_story_theme clarifies instead of silent stripped PHRASE_075.
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.personal_story_capable = True
    rt.handle(CanonicalEvent("HandsetLifted", "ps1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["ps1"]
    st.mode = "personal_story_theme"
    st.scene_menu_active = "personal_story_theme"
    st.scene_menu_phase = "ready"
    st.expected_inputs = ["button", "speech", "handset_down"]
    res_bg = rt.handle(
        CanonicalEvent("VoiceIntentReady", "ps1", 2, st.state_version, "uart_audio", {"intent": "unsupported_story_theme"}, "c2", 2.0, 2.0),
        transient_text="какую сказку выбрать",
        personal_welcome_answer_verified=True,
    )
    assert res_bg["reason"] == "background_speech_ignored"
    res_addr = rt.handle(
        CanonicalEvent("VoiceIntentReady", "ps1", 3, st.state_version, "uart_audio", {"intent": "unsupported_story_theme"}, "c3", 3.0, 3.0),
        transient_text="Мишка, какую сказку выбрать?",
        personal_welcome_answer_verified=True,
    )
    assert res_addr["reason"] == "scene_menu_choice_clarification"
    assert any(e.get("type") == "dialogue_prompt" and e.get("content_id") == "CATALOGUE_CLARIFY" for e in res_addr["effects"])


def test_weather_city_lookup_variants_and_zero_normalization(monkeypatch):
    import asyncio
    from app.foundation import schedule_weather as sw

    assert "нижний новгород" in sw._city_lookup_variants("нижнем новгороде")
    assert sw._city_lookup_variants("питере") == ["Санкт-Петербург"]
    assert len(sw._city_lookup_variants("абракадабрия")) <= 4

    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "current": {"temperature_2m": -0.04, "weather_code": 3},
                "daily": {
                    "time": ["2026-12-22"],
                    "temperature_2m_min": [-0.04],
                    "temperature_2m_max": [2.0],
                    "weather_code": [3],
                },
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(sw.httpx, "AsyncClient", _FakeClient)
    norm = asyncio.run(sw.fetch_open_meteo_7day(59.93, 30.33))
    assert "-0" not in norm["current"]["summary"]
    assert "-0" not in norm["daily"]["2026-12-22"]["summary"]
