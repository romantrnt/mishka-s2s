"""Child-facing facts identify the selected topic without inventing missing data."""
from datetime import datetime, timedelta, timezone

import pytest

from app.foundation.canonical_services import TypedInfoRenderer, weather_request_scope
from app.foundation.schedule_weather import ProductionScheduleWeatherService, ScheduleWeatherProviderError
from test_weather_named_locality import service
from clinical_weather_fixtures import isolated_reserve


@pytest.mark.asyncio
async def test_spoken_day_menu_has_exactly_the_three_requested_topics_and_back():
    result = await TypedInfoRenderer(None, None, None).render("menu")
    assert result == {"kind": "menu", "text": "Один — расписание. Два — дата. Три — погода. Чтобы вернуться, нажми стрелочку."}


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ("Какая погода?", "Какая погода в Санкт-Петербурге?"))
async def test_current_weather_starts_with_the_requested_topic_and_keeps_observation_scope(question):
    weather, calls = service("Санкт-Петербург")
    result = await TypedInfoRenderer(weather, None, None).render("weather",
        weather_scope=weather_request_scope(question), weather_query=question)
    assert calls == [True]
    assert result["text"].startswith("Прогноз погоды на сегодня: сейчас ")
    assert "+3 °C" in result["text"] and "куртка" in result["text"]
    assert result["source"] == "yandex_weather"


@pytest.mark.asyncio
async def test_other_city_does_not_receive_a_local_forecast_label_or_facts():
    weather, calls = service("Санкт-Петербург")
    question = "Какая погода в Москве?"
    result = await TypedInfoRenderer(weather, None, None).render("weather",
        weather_scope=weather_request_scope(question), weather_query=question)
    assert calls == [True]
    assert result["text"] == "Погоду в этом месте проверить не могу."
    assert "source" not in result and "°C" not in result["text"]


@pytest.mark.asyncio
async def test_date_identifies_today_and_schedule_labels_its_real_dated_fact():
    now = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
    renderer = TypedInfoRenderer(ProductionScheduleWeatherService(), {"timezone": "UTC", "schedule": [
        {"time": "23:59", "title": "Тестовое занятие", "start_at": (now + timedelta(hours=1)).isoformat(),
         "status": "scheduled"}]}, "synthetic", now=lambda: now)
    date = await renderer.render("date")
    assert date["text"].startswith("Сегодня тридцатое ноября ")
    assert date["text"].endswith("года.")
    schedule = await renderer.render("what_next")
    assert schedule["text"] == "Твоё расписание: Сегодня в 11:00 — Тестовое занятие"
    assert "23:59" not in schedule["text"]


@pytest.mark.asyncio
async def test_missing_dated_schedule_and_unconfigured_weather_remain_unavailable():
    now = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
    renderer = TypedInfoRenderer(ProductionScheduleWeatherService(), {"schedule": [
        {"time": "11:00", "title": "Тестовый недатированный план"}]}, "synthetic", now=lambda: now)
    with pytest.raises(ScheduleWeatherProviderError, match="schedule_current_item_unavailable"):
        await renderer.render("what_next")
    with pytest.raises(ScheduleWeatherProviderError, match="not_configured"):
        await renderer.render("weather", weather_scope="configured_point")


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,expected", [
    (None, "Пока не могу сказать, что у тебя по расписанию."),
    ({}, "Я пока не вижу расписания на сегодня. Можно спросить взрослого рядом."),
    ({"card_doctor_names": ["Синтетический врач"], "card_doctors_source": "data14.v1",
      "card_visit_date": "2026-11-30"}, "Я пока не вижу расписания на сегодня. Можно спросить взрослого рядом."),
])
async def test_schedule_overview_handles_guest_and_partial_card_without_inventing_appointments(profile, expected):
    renderer = TypedInfoRenderer(ProductionScheduleWeatherService(), profile, None)
    assert await renderer.render("schedule") == {"kind": "schedule", "text": expected}


@pytest.mark.asyncio
async def test_schedule_overview_uses_only_current_dated_facts_and_does_not_depend_on_weather():
    now = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
    def item(offset, title, **extra):
        return {"time": "23:59", "title": title, "start_at": (now + timedelta(hours=offset)).isoformat(),
                "status": "scheduled", **extra}
    rows = [item(2, "Позднее занятие"), item(1, "Ближайшее занятие"),
            item(-24, "PRIVATE_YESTERDAY"), item(24, "PRIVATE_TOMORROW"),
            item(3, "PRIVATE_CANCELLED", status="cancelled"),
            {"time": "11:00", "title": "PRIVATE_UNDATED", "status": "scheduled"}]
    renderer = TypedInfoRenderer(ProductionScheduleWeatherService(), {"timezone": "UTC", "schedule": rows},
                                 "synthetic", now=lambda: now)
    result = await renderer.render("schedule")
    assert result == {"kind": "schedule", "text":
        "Твоё расписание: сегодня в 11:00 — Ближайшее занятие; в 12:00 — Позднее занятие."}
    assert "PRIVATE_" not in result["text"] and "23:59" not in result["text"]


@pytest.mark.asyncio
async def test_schedule_overview_labels_its_bounded_preview_and_never_reads_a_foreign_profile_for_guest():
    class Provider:
        calls = 0
        async def schedule(self, profile, schedule_ref):
            self.calls += 1
            raise AssertionError("guest must not query a private schedule")
    service = Provider()
    result = await TypedInfoRenderer(service, None, "PRIVATE_STALE_REF").render("schedule")
    assert service.calls == 0 and "PRIVATE" not in result["text"]
    now = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
    profile = {"schedule": [{"time": "11:00", "title": f"Тестовое занятие {index}",
                            "start_at": (now + timedelta(hours=index)).isoformat(), "status": "scheduled"}
                           for index in range(1, 7)]}
    result = await TypedInfoRenderer(ProductionScheduleWeatherService(), profile, "synthetic",
                                     now=lambda: now).render("schedule")
    assert "занятие 4" in result["text"] and "занятие 5" not in result["text"]
    assert result["text"].endswith("Это часть твоего расписания.")


@pytest.mark.asyncio
async def test_schedule_today_uses_profile_timezone_and_ignores_naive_or_invalid_instants():
    now = datetime(2026, 11, 30, 22, tzinfo=timezone.utc)
    rows = [
        {"time": "23:59", "title": "Утренний план", "start_at": "2026-12-01T06:00:00+00:00", "status": "scheduled"},
        {"time": "23:59", "title": "PRIVATE_PREVIOUS_LOCAL_DAY", "start_at": "2026-11-30T20:00:00+00:00", "status": "scheduled"},
        {"time": "23:59", "title": "PRIVATE_NAIVE", "start_at": "2026-12-01T09:00:00", "status": "scheduled"},
        {"time": "23:59", "title": "PRIVATE_BAD_DATE", "start_at": "2026-13-01T09:00:00Z", "status": "scheduled"},
    ]
    from zoneinfo import ZoneInfo
    renderer = TypedInfoRenderer(ProductionScheduleWeatherService(), {"timezone": "Europe/Moscow", "schedule": rows},
                                 "synthetic", now=lambda: now.astimezone(ZoneInfo("Europe/Moscow")))
    result = await renderer.render("schedule")
    assert result["text"] == "Твоё расписание: сегодня в 09:00 — Утренний план."


@pytest.mark.asyncio
async def test_schedule_provider_failure_cannot_fall_back_to_card_names_or_undated_plan():
    class Unavailable:
        async def schedule(self, *_args):
            raise ScheduleWeatherProviderError("synthetic_schedule_provider_outage")
    renderer = TypedInfoRenderer(Unavailable(), {"display_name": "PRIVATE_NAME", "card_doctor_names": ["PRIVATE_DOCTOR"]},
                                 "synthetic")
    with pytest.raises(ScheduleWeatherProviderError, match="synthetic_schedule_provider_outage"):
        await renderer.render("schedule")
