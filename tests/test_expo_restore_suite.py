import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from app.foundation.canonical_contract import (
    CanonicalEvent,
    CanonicalRuntime,
    normalize_exhibition_repeat_answer,
    SILENT_HOLD_STEP_SECONDS,
    SILENT_HOLD_SECONDS,
)
from app.foundation.canonical_services import (
    conversational_information_intent,
    weather_request_scope,
    _named_weather_city,
)
from app.foundation.game_engine import _exit_recognition_s, GameState
from app.foundation.remote_access import build_browser_gateway
from app.foundation.config import Settings
from app.foundation.schedule_weather import WeatherCacheStore, YandexWeatherProvider, wmo_to_yandex_condition
from app.foundation.voice_controls import navigation_intent
from app.foundation.word_game import next_letter


def _sv(rt: CanonicalRuntime, sid: str) -> int:
    return rt.sessions[sid].state_version if sid in rt.sessions else 0


def _run_hold_6(rt: CanonicalRuntime, sid: str, t0: float, *, full: bool = True, seq_start: int = 1):
    seq = seq_start
    res = rt.handle(CanonicalEvent("ButtonPressed", sid, seq, _sv(rt, sid), "local_panel", {"button_id": 6}, f"b6:{seq}", t0, t0))
    assert res["reason"] == "silent_hold_started"
    state = rt.sessions[sid]
    if not full:
        rel = rt.handle(CanonicalEvent("ButtonReleased", sid, seq + 1, _sv(rt, sid), "local_panel", {"button_id": 6}, f"b6rel:{seq}", t0 + 0.1, t0 + 0.1))
        return rel
    for i in range(1, 8):
        t = t0 + i * SILENT_HOLD_STEP_SECONDS + 0.001
        res = rt.handle(
            CanonicalEvent("SilentHoldTick", sid, seq + i, _sv(rt, sid), "canonical_silent_hold_timer",
                           {"generation": state.silent_hold_generation, "deadline": t}, f"b6tick:{seq}:{i}", t, t),
            interaction_idle_authorized=True,
        )
        if res["reason"] == "silent_hold_6_started":
            return res
    raise AssertionError("silent_hold_6_started did not fire")


def test_button6_silent_hold_across_idle_rfid_exit_and_timeout():
    rt = CanonicalRuntime(exhibition_mode=True)
    # 1. Early release restores standby_started (fill-only)
    rel = _run_hold_6(rt, "s1", 10.0, full=False)
    assert rel["reason"] == "silent_hold_cancelled"
    assert any(e.get("type") == "standby_started" for e in rel["effects"])

    # 2. Full hold from cold idle opens menu_ready immediately
    res = _run_hold_6(rt, "s1", 20.0, full=True, seq_start=10)
    assert res["reason"] == "silent_hold_6_started"
    assert rt.sessions["s1"].mode == "menu_ready"

    # 3. After InteractionIdleExpired (idle timeout), button 6 still works
    idle_res = rt.handle(
        CanonicalEvent("InteractionIdleExpired", "s1", 200, _sv(rt, "s1"), "idle_timer", {}, "idle:200", 50.0, 50.0),
        interaction_idle_authorized=True,
    )
    assert idle_res["reason"] == "interaction_idle"
    rt.handle(CanonicalEvent("ButtonReleased", "s1", 201, _sv(rt, "s1"), "local_panel", {"button_id": 6}, "b6:201", 55.0, 55.0))
    res2 = _run_hold_6(rt, "s1", 60.0, full=True, seq_start=202)
    assert res2["reason"] == "silent_hold_6_started"

    # 4. After RFID (profile_ready), early release restores profile_ready_lighting; full hold opens menu_ready
    rt2 = CanonicalRuntime(exhibition_mode=True, optional_identity=True)
    rt2.handle(
        CanonicalEvent("ClientProfileReady", "s2", 1, _sv(rt2, "s2"), "max_json", {"request_id": "rfid-request", "expires_monotonic": 120.0, "ready_deadline": 80.0}, "rfid:1", 10.0, 10.0),
        identity_event_authorized=True, profile={"display_name": "Алиса", "age_years": 5},
    )
    assert rt2.sessions["s2"].mode == "profile_ready"
    rel2 = _run_hold_6(rt2, "s2", 20.0, full=False, seq_start=10)
    assert any(e.get("type") == "profile_ready_lighting" for e in rel2["effects"])
    res3 = _run_hold_6(rt2, "s2", 30.0, full=True, seq_start=20)
    assert res3["reason"] == "silent_hold_6_started"


def test_repeat_menu_yes_no_command_and_noise():
    assert normalize_exhibition_repeat_answer("да") == "yes"
    assert normalize_exhibition_repeat_answer("повтори") == "yes"
    assert normalize_exhibition_repeat_answer("ещё раз") == "yes"
    assert normalize_exhibition_repeat_answer("нет") == "no"
    assert normalize_exhibition_repeat_answer("не надо") == "no"
    assert normalize_exhibition_repeat_answer("да не надо, хочу сказку") is None
    assert normalize_exhibition_repeat_answer("про белочку") is None
    assert normalize_exhibition_repeat_answer("шум на фоне просто разговор") is None

    rt = CanonicalRuntime(exhibition_mode=True)
    s = rt._new_state("srep", None)
    s.handset = "up"
    s.interaction_route = "handset"
    s.mode = "exhibition_menu_repeat_listen"
    rt.sessions["srep"] = s

    # Unrelated speech is ignored silently
    r_noise = rt.handle(CanonicalEvent("VoiceIntentReady", "srep", 1, _sv(rt, "srep"), "asr", {"intent": "yes"}, "vi:1", 10.0, 10.0), transient_text="случайная речь на фоне")
    assert r_noise["reason"] == "exhibition_menu_repeat_noise_ignored"
    assert r_noise["effects"] == []

    # Mixed refusal + command executes command without repeating menu
    r_cmd = rt.handle(
        CanonicalEvent("VoiceIntentReady", "srep", 2, _sv(rt, "srep"), "asr", {"intent": "unknown"}, "vi:2", 11.0, 11.0),
        transient_text="да не надо, хочу играть",
        personal_welcome_answer_verified=True,
    )
    assert r_cmd["reason"] != "exhibition_menu_replay_started"
    assert rt.sessions["srep"].mode == "game_menu"


def test_story_stop_word_game_and_game_exit_delay():
    assert navigation_intent("я не хочу больше сказку слушать", mode="fixed_story_playing") == "stop_story"
    assert next_letter("ветвь") == "в"
    st = GameState(game_id="catch_light", age_band="3-5", level=1)
    assert _exit_recognition_s(st) == 0.50


def test_weather_city_aliases_and_open_meteo_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "exhibition")
    assert weather_request_scope("Какая погода в Москве?") == "configured_point"
    assert weather_request_scope("Какая погода в Красногорске?") == "configured_point"
    assert weather_request_scope("Какая погода в Петербурге?") == "unresolved_request"
    assert _named_weather_city("Сколько градусов в Самаре?") == "самаре"
    assert _named_weather_city("А в Люксембурге?") == "люксембурге"
    assert _named_weather_city("Скок в Люксмебурге?") == "люксмебурге"
    assert wmo_to_yandex_condition(0) == "clear"
    assert wmo_to_yandex_condition(63) == "rain"

    cache_file = tmp_path / "weather_cache.json"
    now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    prov = YandexWeatherProvider("k", 55.824582, 37.388286)
    store = WeatherCacheStore(cache_file, now_fn=lambda: now.timestamp())
    store.bind_provider(prov)
    cache_file.write_text(json.dumps({
        "configuration_id": store._configuration_id(),
        "open_meteo": {
            "source": "open_meteo",
            "lat": 55.824582,
            "lon": 37.388286,
            "fetched_at": now.isoformat(),
            "daily": {
                "2026-12-07": {
                    "date": "2026-12-07",
                    "summary": "пасмурно, от -3 до +1 °C",
                    "temperature_c": -1.0,
                    "condition": "overcast",
                    "source": "open_meteo",
                    "fetched_at": now.isoformat(),
                    "kind": "forecast",
                }
            },
        }
    }), encoding="utf-8")
    store._data = None
    w = store.read_weather(now_dt=now)
    assert w["source"] == "open_meteo"
    assert w["kind"] == "forecast"


def test_console_gateway_only_exact_configured_lan_origin():
    settings = Settings(stand_access_token="synthetic-test-only", allow_query_token=False, mutation_auth_policy="token_required")
    async def dummy(scope, receive, send):
        pass
    gw = build_browser_gateway(dummy, settings, port=18025, environ={
        "MISHKA_BROWSER_ORIGINS": "http://127.0.0.1:18024,http://127.0.0.1:18025,http://10.77.77.118:18025",
        "MISHKA_ALLOW_LAN_CONSOLE": "true",
    })
    assert gw.secure_cookie is False
    assert gw._allowed_origin([(b"origin", b"http://10.77.77.118:18025")]) is True
    assert gw._allowed_origin([(b"origin", b"http://127.0.0.1:18024")]) is True
    assert gw._allowed_origin([(b"origin", b"https://evil.example:18025")]) is False
    assert gw._allowed_origin([(b"origin", b"http://10.77.77.119:18025")]) is False


def test_weather_keeps_seven_day_fallback_when_primary_fails(tmp_path, monkeypatch):
    import asyncio
    from datetime import timedelta
    from app.foundation import schedule_weather

    monkeypatch.delenv("MISHKA_OFFLINE_MODE", raising=False)
    now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
    provider = YandexWeatherProvider("dummy-key", 55.824582, 37.388286)
    store = WeatherCacheStore(tmp_path / "weather.json")
    calls = []

    async def open_meteo(lat, lon, **kwargs):
        calls.append("fallback")
        days = [(now.date() + timedelta(days=i)).isoformat() for i in range(7)]
        return {"lat": lat, "lon": lon, "fetched_at": now.isoformat(),
                "daily": {day: {"date": day, "summary": "пасмурно, +2 °C",
                "temperature_c": 2, "condition": "overcast", "source": "open_meteo"} for day in days}}

    async def yandex():
        calls.append("primary")
        raise OSError("fake provider unavailable")

    monkeypatch.setattr(schedule_weather, "fetch_open_meteo_7day", open_meteo)
    monkeypatch.setattr(provider, "fetch_bundle", yandex)
    assert asyncio.run(store.refresh_if_due(provider, now_dt=now))
    assert calls == ["fallback", "primary"]
    monkeypatch.setenv("MISHKA_OFFLINE_MODE", "true")
    restored = WeatherCacheStore(tmp_path / "weather.json")
    restored.bind_provider(provider)
    assert not asyncio.run(restored.refresh_if_due(provider, now_dt=now + timedelta(days=6)))
    assert restored.read_weather(now_dt=now + timedelta(days=6))["source"] == "open_meteo"
    assert calls == ["fallback", "primary"]
    with pytest.raises(schedule_weather.ScheduleWeatherProviderError, match="weather_cache_unavailable"):
        restored.read_weather(now_dt=now + timedelta(days=7))
