from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from functools import lru_cache
import json
import hashlib
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import httpx
from typing import Any

logger = logging.getLogger(__name__)


def stand_timezone(profile: dict[str, Any] | None = None) -> ZoneInfo:
    """Resolve the stand/profile timezone locally without network access."""
    candidate = str((profile or {}).get("timezone") or os.getenv("MISHKA_TIMEZONE") or os.getenv("TZ") or "Europe/Moscow")
    try:
        return ZoneInfo(candidate)
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo("Europe/Moscow")


class ScheduleWeatherProviderError(RuntimeError):
    """The configured production schedule/weather provider failed or is absent."""


class ScheduleWeatherSchemaError(ScheduleWeatherProviderError):
    """A provider returned data outside the accepted report contract."""


def _city_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if (0 < len(value) <= 80
        and re.fullmatch(r"[^\W\d_]+(?:[\s\-‐‑–][^\W\d_]+){0,7}", value)) else None


@lru_cache(maxsize=1)
def _city_morphology():
    import pymorphy3
    return pymorphy3.MorphAnalyzer()


def _city_key(value: Any) -> str | None:
    city = _city_name(value)
    if city is None:
        return None
    words = re.sub(r"[\-‐‑–]", " ", city.casefold().replace("ё", "е")).split()
    try:
        morphology = _city_morphology()
    except ImportError:
        return " ".join(words)
    normalized = []
    for word in words:
        parses = morphology.parse(word)
        geographic = {item.normal_form for item in parses if "Geox" in item.tag}
        if len(geographic) > 1:
            return None  # An ambiguous place form grants no location authority.
        adjectives = {item.normal_form for item in parses if "ADJF" in item.tag}
        normalized.append(next(iter(geographic)) if geographic else
                          next(iter(adjectives)) if len(adjectives) == 1 else word)
    return " ".join(normalized)


def weather_city_matches(requested: str, actual: Any) -> bool:
    """Aliases apply only after the configured provider identifies its locality."""
    expected, question = _city_key(actual), _city_key(requested)
    if expected is None or question is None:
        return False
    aliases = {expected}
    if expected == "санкт петербург":
        aliases.update(("петербург", "питер", "спб"))
    return question in aliases


def weather_city_candidate(value: str, *, explicit_city: bool = False) -> bool:
    """Exclude ordinary objects/determiners, without requiring a known city list."""
    words = re.sub(r"[\-‐‑–]", " ", value.casefold().replace("ё", "е")).split()
    try:
        morphology = _city_morphology()
    except ImportError:
        return explicit_city
    ordinary_nouns = []
    for word in words:
        known = [item for item in morphology.parse(word) if item.is_known]
        if any("Geox" in item.tag for item in known):
            ordinary_nouns.append(False)
            continue
        if any(item.tag.POS == "NPRO" or "Apro" in item.tag for item in known):
            return False
        ordinary_nouns.append(bool(known) and all(item.tag.POS == "NOUN" for item in known))
    return bool(words) and (explicit_city or not all(ordinary_nouns))


class YandexWeatherProvider:
    """Current observations from the configured Yandex Weather REST endpoint."""

    _endpoint = "https://api.weather.yandex.ru/v2/forecast"
    _city_request_lock = threading.Lock()
    _city_last_request = float('-inf')
    CITY_TTL_S = 24 * 60 * 60
    CITY_RETRY_S = 5 * 60
    _conditions = {
        "clear": "ясно",
        "partly-cloudy": "переменная облачность",
        "cloudy": "облачно",
        "overcast": "пасмурно",
        "drizzle": "морось",
        "light-rain": "небольшой дождь",
        "rain": "дождь",
        "moderate-rain": "умеренный дождь",
        "heavy-rain": "сильный дождь",
        "continuous-heavy-rain": "сильный продолжительный дождь",
        "showers": "ливень",
        "wet-snow": "мокрый снег",
        "light-snow": "небольшой снег",
        "snow": "снег",
        "snow-showers": "снегопад",
        "hail": "град",
        "thunderstorm": "гроза",
        "thunderstorm-with-rain": "гроза с дождём",
        "thunderstorm-with-hail": "гроза с градом",
    }

    def __init__(self, api_key: str | None, latitude: float | None, longitude: float | None,
                 timeout_s: float = 2.0, *, endpoint: str | None = None,
                 city_cache_path: str | Path | None = None, now_fn=None):
        self.api_key = api_key.strip() if isinstance(api_key, str) else None
        self.latitude = latitude
        self.longitude = longitude
        self.timeout_s = timeout_s
        self._http_slots = asyncio.Semaphore(2)
        self.endpoint = (endpoint or self._endpoint).rstrip("?")
        self._now_fn = now_fn
        self._city_lock = asyncio.Lock()
        self._city_cache: dict[str, Any] = {}
        self._city_cache_path = Path(city_cache_path) if city_cache_path is not None else (
            Path(__file__).resolve().parents[2] / 'runtime/cache/weather-city.json')

    async def configured_city(self, *, allow_network: bool = True) -> str | None:
        """Resolve only this configured point, lazily; weather never depends on it."""
        endpoint = os.getenv('MISHKA_WEATHER_GEOCODER_URL', 'https://nominatim.openstreetmap.org/reverse')
        parsed = urlsplit(endpoint)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or self.latitude is None or self.longitude is None):
            return None
        point = (self.latitude, self.longitude)
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in point)
                or not -90 <= point[0] <= 90 or not -180 <= point[1] <= 180):
            return None
        key = hashlib.sha256(json.dumps((endpoint, *point)).encode()).hexdigest()
        async with self._city_lock:
            now = time.time()
            if not self._city_cache:
                try:
                    if self._city_cache_path.stat().st_size <= 8192:
                        saved = json.loads(self._city_cache_path.read_text())
                        if isinstance(saved, dict) and len(saved) <= 8:
                            self._city_cache = saved
                except (OSError, ValueError):
                    pass
            cached = self._city_cache.get(key)
            if (isinstance(cached, dict) and type(cached.get('until')) in (int, float)
                    and now < cached['until'] <= now + self.CITY_TTL_S):
                return _city_name(cached.get('city'))
            if not allow_network or _is_offline_mode():
                return _city_name(cached.get('city')) if isinstance(cached, dict) else None
            # One shared budget for all configured providers in this application.
            with self._city_request_lock:
                monotonic = time.monotonic()
                if monotonic - YandexWeatherProvider._city_last_request < 1.:
                    return None
                YandexWeatherProvider._city_last_request = monotonic
            city = None
            try:
                async with asyncio.timeout(min(2., self.timeout_s)):
                    async with httpx.AsyncClient(timeout=min(2., self.timeout_s), follow_redirects=False) as client:
                        async with client.stream('GET', endpoint, params={
                            'lat': point[0], 'lon': point[1], 'format': 'jsonv2', 'zoom': 10,
                            'addressdetails': 1, 'accept-language': 'ru', 'layer': 'address'},
                            headers={'User-Agent': 'MISHKA/0.1 (https://github.com/romantrnt/mishka-s2s)',
                                     'Accept': 'application/json', 'Accept-Encoding': 'identity'}) as response:
                            response.raise_for_status()
                            body = bytearray()
                            async for chunk in response.aiter_raw():
                                if len(body) + len(chunk) > 64 * 1024:
                                    raise ValueError('weather_city_response_too_large')
                                body.extend(chunk)
                data = json.loads(body)
                address = data.get('address') if isinstance(data, dict) else None
                if isinstance(address, dict):
                    city = next((name for field in ('city', 'town', 'village')
                                 if (name := _city_name(address.get(field))) is not None), None)
                if city is None and isinstance(data, dict) and data.get('addresstype') in {'city', 'town', 'village'}:
                    city = _city_name(data.get('name'))
            except Exception:
                # No provider output, addresses, coordinates or credentials in diagnostics.
                pass
            self._city_cache = {k: v for k, v in self._city_cache.items()
                                if isinstance(v, dict) and type(v.get('until')) in (int, float)
                                and now < v['until'] <= now + self.CITY_TTL_S}
            self._city_cache[key] = {'city': city, 'until': now + (self.CITY_TTL_S if city else self.CITY_RETRY_S)}
            self._city_cache = dict(list(self._city_cache.items())[-8:])
            temporary = None
            try:
                self._city_cache_path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile('w', dir=self._city_cache_path.parent, delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(self._city_cache, output, ensure_ascii=False)
                temporary.replace(self._city_cache_path)
            except OSError:
                pass
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
            return city

    @classmethod
    def from_settings(cls, settings) -> "YandexWeatherProvider":
        config = settings.weather_configuration()
        return cls(config.api_key, config.latitude, config.longitude,
                   config.timeout_s, endpoint=config.endpoint)

    @classmethod
    def from_env(cls) -> "YandexWeatherProvider":
        # Compatibility shim only; production construction receives validated
        # values explicitly from Settings through the canonical API factory.
        from .config import Settings
        settings = Settings.from_env()
        return cls.from_settings(settings)

    async def current(self, profile: dict[str, Any], schedule_ref: str) -> dict[str, Any]:
        if not self.api_key:
            raise ScheduleWeatherProviderError("yandex_weather_api_key_not_configured")
        if self.latitude is None or self.longitude is None:
            raise ScheduleWeatherProviderError("yandex_weather_coordinates_not_configured")
        if not -90 <= self.latitude <= 90 or not -180 <= self.longitude <= 180:
            raise ScheduleWeatherProviderError("yandex_weather_coordinates_invalid")
        return await self._fetch()

    MAX_RESPONSE_BYTES = 256 * 1024
    # Local current-weather policy, not an upstream freshness guarantee.
    MAX_OBSERVATION_AGE_S = 2 * 60 * 60
    MAX_FUTURE_SKEW_S = 5 * 60

    async def _fetch_payload(self) -> dict[str, Any]:
        params = {"lat": self.latitude, "lon": self.longitude, "lang": "ru_RU"}
        if urlsplit(self.endpoint).path.rstrip("/") != "/v2/informers":
            params.update(limit=2, hours="true")
        query = urlencode(params)
        try:
            async with asyncio.timeout(self.timeout_s):
                async with self._http_slots:
                    async with httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=False) as client:
                        async with client.stream(
                            "GET", f"{self.endpoint}?{query}",
                            headers={"X-Yandex-Weather-Key": self.api_key or "",
                                     "Accept": "application/json", "Accept-Encoding": "identity"},
                        ) as response:
                            if response.status_code == 429:
                                retry_raw = response.headers.get("Retry-After", "").strip()
                                try:
                                    retry_s = max(60.0, float(retry_raw))
                                except ValueError:
                                    retry_s = 1800.0
                                self._retry_after_monotonic = time.monotonic() + retry_s
                                raise ScheduleWeatherProviderError("yandex_weather_rate_limited")
                            response.raise_for_status()
                            if int(response.headers.get("content-length", "0")) > self.MAX_RESPONSE_BYTES:
                                raise ScheduleWeatherProviderError("yandex_weather_response_too_large")
                            body = bytearray()
                            async for chunk in response.aiter_raw():
                                if len(body) + len(chunk) > self.MAX_RESPONSE_BYTES:
                                    raise ScheduleWeatherProviderError("yandex_weather_response_too_large")
                                body.extend(chunk)
            return json.loads(body.decode("utf-8"))
        except ScheduleWeatherProviderError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ScheduleWeatherProviderError("weather_provider_timeout") from None
        except Exception:
            raise ScheduleWeatherProviderError("yandex_weather_network_failure") from None

    async def _fetch(self) -> dict[str, Any]:
        payload = await self._fetch_payload()
        return self._normalize(payload)

    async def fetch_bundle(self) -> dict[str, Any]:
        if not self.api_key:
            raise ScheduleWeatherProviderError("yandex_weather_api_key_not_configured")
        if self.latitude is None or self.longitude is None:
            raise ScheduleWeatherProviderError("yandex_weather_coordinates_not_configured")
        if not -90 <= self.latitude <= 90 or not -180 <= self.longitude <= 180:
            raise ScheduleWeatherProviderError("yandex_weather_coordinates_invalid")
        payload = await self._fetch_payload()
        now_epoch = float(self._now_fn()) if callable(self._now_fn) else None
        now_dt = datetime.fromtimestamp(now_epoch, timezone.utc) if now_epoch is not None else None
        current = None
        try:
            current = self._normalize(payload, now_epoch=now_epoch)
        except ScheduleWeatherProviderError as exc:
            if str(exc) != "yandex_weather_observation_not_current":
                raise
        city = current.get("city") if isinstance(current, dict) else None
        if city is None and isinstance(payload, dict):
            geography = payload.get("geo_object")
            locality = geography.get("locality") if isinstance(geography, dict) else None
            city = _city_name(locality.get("name")) if isinstance(locality, dict) else None
        forecasts_by_date: dict[str, dict[str, Any]] = {}
        raw_forecasts = payload.get("forecasts") if isinstance(payload, dict) else None
        if isinstance(raw_forecasts, list):
            for idx in range(len(raw_forecasts)):
                sub_payload = {**payload, "forecasts": [raw_forecasts[idx]]}
                fc_item = self._normalize_forecast(sub_payload, city=city, now_dt=now_dt)
                if isinstance(fc_item, dict) and fc_item.get("date"):
                    day_raw = raw_forecasts[idx]
                    if isinstance(day_raw, dict) and isinstance(day_raw.get("hours"), list):
                        hours_map = {}
                        for h_item in day_raw["hours"]:
                            if isinstance(h_item, dict) and str(h_item.get("hour", "")).isdigit():
                                h_temp = h_item.get("temp")
                                h_cond = h_item.get("condition")
                                if type(h_temp) in (int, float) and isinstance(h_cond, str) and h_cond in self._conditions:
                                    hours_map[int(h_item["hour"])] = {
                                        "temperature_c": h_temp,
                                        "condition": h_cond,
                                        "summary": f"{self._conditions[h_cond]}, {h_temp:+g} °C",
                                    }
                        if hours_map:
                            fc_item["hours"] = hours_map
                    forecasts_by_date[fc_item["date"]] = fc_item
        forecast = forecasts_by_date.get(
            (now_dt or datetime.now(timezone.utc)).astimezone(stand_timezone()).date().isoformat()
        ) or (next(iter(forecasts_by_date.values())) if forecasts_by_date else None)
        if forecast is None:
            forecast = self._normalize_forecast(payload, city=city, now_dt=now_dt)
            if isinstance(forecast, dict) and forecast.get("date"):
                forecasts_by_date[forecast["date"]] = forecast
        coverage_until = max(forecasts_by_date.keys()) if forecasts_by_date else None
        if current is None and forecast is None:
            raise ScheduleWeatherProviderError("yandex_weather_observation_not_current")
        return {"current": current, "forecast": forecast, "forecasts_by_date": forecasts_by_date, "coverage_until": coverage_until}

    @classmethod
    def _normalize_forecast(cls, payload: Any, *, city: str | None = None,
                            now_dt: datetime | None = None) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return None
        forecasts = payload.get("forecasts")
        day_entry = None
        if isinstance(forecasts, list) and forecasts:
            day_entry = forecasts[0]
        elif isinstance(payload.get("forecast"), dict):
            # Yandex /v2/informers returns a single "forecast" object instead of "forecasts[]".
            day_entry = payload["forecast"]
        if not isinstance(day_entry, dict):
            return None
        raw_date = day_entry.get("date")
        if not isinstance(raw_date, str):
            return None
        try:
            forecast_date = date.fromisoformat(raw_date.strip()).isoformat()
        except ValueError:
            return None
        parts = day_entry.get("parts")
        part = None
        if isinstance(parts, dict):
            part = next((parts.get(k) for k in ("day_short", "day", "day_night", "morning", "evening")
                         if isinstance(parts.get(k), dict)), None)
        elif isinstance(parts, list):
            by_name = {
                str(item.get("part_name")): item
                for item in parts
                if isinstance(item, dict) and isinstance(item.get("part_name"), str)
            }
            part = next((by_name.get(k) for k in ("day_short", "day", "day_night", "morning", "evening")
                         if isinstance(by_name.get(k), dict)), None)
            if part is None:
                part = next((item for item in parts if isinstance(item, dict)), None)
        if not isinstance(part, dict):
            return None
        condition = part.get("condition")
        if not isinstance(condition, str) or condition not in cls._conditions:
            return None
        temp_min = part.get("temp_min")
        temp_max = part.get("temp_max")
        temp_avg = part.get("temp_avg", part.get("temp"))
        temps = [t for t in (temp_min, temp_max, temp_avg) if t is not None]
        if (not temps or any(type(t) not in (int, float) or not -100 <= t <= 70
                             for t in temps)):
            return None
        if (temp_min is not None and temp_max is not None and temp_min > temp_max
                or temp_avg is not None and temp_min is not None and temp_avg < temp_min
                or temp_avg is not None and temp_max is not None and temp_avg > temp_max):
            return None
        rep_temp = temp_avg if temp_avg is not None else temps[0]
        if temp_min is not None and temp_max is not None and temp_min != temp_max:
            summary = f"{cls._conditions[condition]}, от {temp_min:+g} до {temp_max:+g} °C"
        else:
            summary = f"{cls._conditions[condition]}, {rep_temp:+g} °C"
        fetched = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        result: dict[str, Any] = {
            "date": forecast_date,
            "summary": summary,
            "temperature_c": rep_temp,
            "condition": condition,
            "source": "yandex_weather",
            "fetched_at": fetched,
            "kind": "forecast",
        }
        if isinstance(temp_min, (int, float)) and not isinstance(temp_min, bool):
            result["temp_min"] = temp_min
        if isinstance(temp_max, (int, float)) and not isinstance(temp_max, bool):
            result["temp_max"] = temp_max
        if city is not None:
            result["city"] = city
        return result

    @classmethod
    def _normalize(cls, payload: Any, *, now_epoch: float | None = None) -> dict[str, Any]:
        # Current observations use fact; forecast/informers have different
        # prediction envelopes, neither of which supplies current authority.
        if not isinstance(payload, dict) or not isinstance(payload.get("info"), dict):
            raise ScheduleWeatherSchemaError("malformed_yandex_weather_response")
        fact = payload.get("fact")
        if not isinstance(fact, dict):
            raise ScheduleWeatherSchemaError("malformed_yandex_weather_response")
        condition = fact.get("condition")
        temperature = fact.get("temp")
        observed = fact.get("obs_time")
        if (not isinstance(condition, str) or condition not in cls._conditions
                or not isinstance(temperature, (int, float)) or isinstance(temperature, bool)
                or not isinstance(observed, (int, float)) or isinstance(observed, bool)):
            raise ScheduleWeatherSchemaError("malformed_yandex_weather_response")
        try:
            finite = math.isfinite(temperature) and math.isfinite(observed)
        except OverflowError:
            finite = False
        # Our conservative outdoor Celsius plausibility policy, not Yandex bounds.
        if not finite or not -100 <= temperature <= 70:
            raise ScheduleWeatherSchemaError("malformed_yandex_weather_response")
        # now/now_dt describe the API server clock, not the age of the measurement.
        reference = time.time() if now_epoch is None else now_epoch
        if not -cls.MAX_FUTURE_SKEW_S <= reference - observed <= cls.MAX_OBSERVATION_AGE_S:
            raise ScheduleWeatherProviderError("yandex_weather_observation_not_current")
        result = {
            "summary": f"{cls._conditions[condition]}, {temperature:+g} °C",
            "temperature_c": temperature,
            "condition": condition,
            "source": "yandex_weather",
            "observed_at": datetime.fromtimestamp(observed, timezone.utc).isoformat(),
        }
        geography = payload.get("geo_object")
        locality = geography.get("locality") if isinstance(geography, dict) else None
        city = _city_name(locality.get("name")) if isinstance(locality, dict) else None
        if city is not None:
            result["city"] = city
        return result


def validate_schedule(value: Any) -> list[dict[str, Any]]:
    """Validate and minimize typed schedule facts without dropping navigation fields."""
    if not isinstance(value, list) or not value:
        raise ScheduleWeatherSchemaError("schedule_data_unavailable")
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("time"), str) or not isinstance(item.get("title"), str):
            raise ScheduleWeatherSchemaError("malformed_schedule_response")
        if not item["time"].strip() or not item["title"].strip() or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item["time"].strip()):
            raise ScheduleWeatherSchemaError("malformed_schedule_response")
        normalized: dict[str, Any] = {"time": item["time"].strip(), "title": item["title"].strip()}
        for key in ("room", "floor", "start_at", "minutes_until", "status", "priority"):
            value = item.get(key)
            if value is None:
                continue
            if key in {"room", "start_at", "status"} and isinstance(value, str) and value.strip():
                normalized[key] = value.strip()[:80]
            elif key in {"floor", "minutes_until", "priority"} and isinstance(value, int) and not isinstance(value, bool):
                normalized[key] = value
        result.append(normalized)
    return result


def validate_weather(value: Any, *, allow_demo: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict) or not isinstance(value.get("summary"), str) or not value["summary"].strip():
        raise ScheduleWeatherSchemaError("malformed_weather_response")
    source = value.get("source")
    if not isinstance(source, str) or not source.strip() or (not allow_demo and source in {"demo", "mock", "weather_fallback"}):
        raise ScheduleWeatherSchemaError("non_production_weather_source")
    temperature = value.get("temperature_c")
    if temperature is not None and not isinstance(temperature, (int, float)):
        raise ScheduleWeatherSchemaError("malformed_weather_response")
    return dict(value)


def validate_report(value: Any, *, allow_demo: bool = False) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScheduleWeatherSchemaError("malformed_schedule_weather_response")
    schedule = validate_schedule(value.get("schedule"))
    weather = validate_weather(value.get("weather"), allow_demo=allow_demo)
    spoken = value.get("spoken_text")
    if not isinstance(spoken, str) or not spoken.strip():
        raise ScheduleWeatherSchemaError("malformed_schedule_weather_response")
    return {"spoken_text": spoken.strip(), "schedule": schedule, "weather": weather, "source": weather["source"]}


def _is_offline_mode() -> bool:
    return os.environ.get("MISHKA_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}



_WMO_TO_CONDITION: dict[int, str] = {
    0: "clear",
    1: "partly-cloudy",
    2: "cloudy",
    3: "overcast",
    45: "overcast",
    48: "overcast",
    51: "drizzle",
    53: "drizzle",
    55: "light-rain",
    56: "drizzle",
    57: "light-rain",
    61: "light-rain",
    63: "rain",
    65: "heavy-rain",
    66: "wet-snow",
    67: "wet-snow",
    71: "light-snow",
    73: "snow",
    75: "snow",
    77: "light-snow",
    80: "showers",
    81: "showers",
    82: "heavy-rain",
    85: "light-snow",
    86: "snow",
    95: "thunderstorm",
    96: "thunderstorm-with-rain",
    99: "thunderstorm-with-hail",
}


def wmo_to_yandex_condition(code: Any) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return "cloudy"
    return _WMO_TO_CONDITION.get(c, "cloudy")


def _expo_weather_point_alias(text: str) -> bool:
    if os.getenv("MISHKA_VENUE_CONTEXT", "clinical").strip().lower() == "clinical":
        return False
    key = _city_key(text) or ""
    return key in {"москва", "красногорск", "крокус", "крокус экспо", "выставка", "на выставке", "у нас"}


async def fetch_open_meteo_7day(latitude: float, longitude: float, *, tz_name: str = "Europe/Moscow", timeout_s: float = 4.0) -> dict[str, Any]:
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "daily": "temperature_2m_max,weather_code,temperature_2m_min",
        "hourly": "temperature_2m",
        "current": "temperature_2m,weather_code",
        "timezone": tz_name,
        "wind_speed_unit": "ms",
        "forecast_days": 7,
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urlencode(params)
    async with asyncio.timeout(timeout_s):
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
            resp = await client.get(url, headers={"Accept": "application/json"})
            resp.raise_for_status()
            payload = resp.json()
    now_iso = datetime.now(timezone.utc).isoformat()
    cond_names = YandexWeatherProvider._conditions
    cur_raw = payload.get("current") if isinstance(payload, dict) else None
    current_entry = None
    if isinstance(cur_raw, dict) and type(cur_raw.get("temperature_2m")) in (int, float):
        c_cond = wmo_to_yandex_condition(cur_raw.get("weather_code"))
        c_temp = round(float(cur_raw["temperature_2m"]), 1) + 0.0
        current_entry = {
            "summary": f"{cond_names[c_cond]}, {c_temp:+g} °C",
            "temperature_c": c_temp,
            "condition": c_cond,
            "source": "open_meteo",
            "fetched_at": now_iso,
            "observed_at": now_iso,
            "kind": "current",
        }
    daily_raw = payload.get("daily") if isinstance(payload, dict) else None
    daily_map: dict[str, dict[str, Any]] = {}
    if isinstance(daily_raw, dict):
        dates = daily_raw.get("time") or []
        tmax = daily_raw.get("temperature_2m_max") or []
        tmin = daily_raw.get("temperature_2m_min") or []
        wcodes = daily_raw.get("weather_code") or []
        for idx, d_str in enumerate(dates):
            if not isinstance(d_str, str):
                continue
            hi = tmax[idx] if idx < len(tmax) else None
            lo = tmin[idx] if idx < len(tmin) else None
            wc = wcodes[idx] if idx < len(wcodes) else None
            if type(hi) not in (int, float) or type(lo) not in (int, float):
                continue
            d_cond = wmo_to_yandex_condition(wc)
            lo_r, hi_r = round(float(lo), 1) + 0.0, round(float(hi), 1) + 0.0
            rep = round((lo_r + hi_r) / 2.0, 1) + 0.0
            summary = f"{cond_names[d_cond]}, от {lo_r:+g} до {hi_r:+g} °C" if lo_r != hi_r else f"{cond_names[d_cond]}, {rep:+g} °C"
            daily_map[d_str] = {
                "date": d_str,
                "summary": summary,
                "temperature_c": rep,
                "temp_min": lo_r,
                "temp_max": hi_r,
                "condition": d_cond,
                "source": "open_meteo",
                "fetched_at": now_iso,
                "kind": "forecast",
            }
    if current_entry is None and not daily_map:
        raise ScheduleWeatherSchemaError("malformed_open_meteo_response")
    return {
        "source": "open_meteo",
        "lat": latitude,
        "lon": longitude,
        "fetched_at": now_iso,
        "coverage_until": max(daily_map.keys()) if daily_map else None,
        "current": current_entry,
        "daily": daily_map,
    }


def _city_lookup_variants(raw_city: str) -> list[str]:
    clean = " ".join(str(raw_city or "").replace("ё", "е").split()).strip(" .!?…")
    if not clean:
        return []
    low = clean.casefold()
    if low in {"питер", "спб", "петербург"}:
        return ["Санкт-Петербург"]
    variants: list[str] = []
    try:
        morph = _city_morphology()
        words = low.split()
        norm_words = []
        for w in words:
            parsed = [p for p in morph.parse(w) if "Geox" in p.tag or p.tag.POS in {"NOUN", "ADJF"}]
            norm_words.append(parsed[0].normal_form if parsed else w)
        norm_phrase = " ".join(norm_words)
        if norm_phrase in {"питер", "спб", "петербург"}:
            return ["Санкт-Петербург"]
        if norm_phrase and norm_phrase not in variants:
            variants.append(norm_phrase)
    except Exception:
        pass
    if low not in variants:
        variants.append(low)
    # Bounded adjacent-character transposition typo candidates (e.g. Люксмебург -> Люксембург)
    # capped so unknown/fictional cities fail fast as not_found instead of timing out as offline.
    base = variants[0]
    if len(base) >= 5 and " " not in base:
        for i in range(1, len(base) - 1):
            swapped = base[:i] + base[i + 1] + base[i] + base[i + 2:]
            if swapped not in variants:
                variants.append(swapped)
            if len(variants) >= 4:
                break
    return variants[:4]


async def lookup_city_weather_open_meteo(requested_city: str, *, timeout_s: float = 4.0) -> dict[str, Any]:
    if _is_offline_mode():
        raise ScheduleWeatherProviderError("weather_city_offline")
    variants = _city_lookup_variants(requested_city)
    if not variants:
        raise ScheduleWeatherProviderError("weather_city_not_found")
    results: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(timeout_s):
            async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
                for cand in variants:
                    url = "https://geocoding-api.open-meteo.com/v1/search?" + urlencode({
                        "name": cand, "count": 5, "language": "ru", "format": "json"
                    })
                    resp = await client.get(url, headers={"Accept": "application/json"})
                    resp.raise_for_status()
                    data = resp.json()
                    found = data.get("results") if isinstance(data, dict) else None
                    if isinstance(found, list) and found:
                        results = [r for r in found if isinstance(r, dict) and r.get("latitude") is not None and r.get("longitude") is not None]
                        if results:
                            break
                if not results:
                    raise ScheduleWeatherProviderError("weather_city_not_found")
                if len(results) > 1:
                    top, second = results[0], results[1]
                    top_name = str(top.get("name") or "").casefold()
                    sec_name = str(second.get("name") or "").casefold()
                    top_pop = float(top.get("population") or 0)
                    sec_pop = float(second.get("population") or 0)
                    top_fc = str(top.get("feature_code") or "")
                    if (top_name == sec_name and top_fc != "PPLC"
                            and (top.get("country_code") != second.get("country_code") or top.get("admin1") != second.get("admin1"))
                            and sec_pop > 0 and top_pop < sec_pop * 3.0):
                        opts = [f"{r.get('name')} ({r.get('admin1') or r.get('country')})" for r in results[:3] if r.get("name")]
                        return {"kind": "clarify", "city": requested_city, "options": opts, "source": "open_meteo", "summary": "Уточнение города"}
                chosen = results[0]
                lat, lon = float(chosen["latitude"]), float(chosen["longitude"])
                city_label = str(chosen.get("name") or requested_city)
                w_url = "https://api.open-meteo.com/v1/forecast?" + urlencode({
                    "latitude": lat, "longitude": lon, "current": "temperature_2m,weather_code",
                    "timezone": "auto", "wind_speed_unit": "ms",
                })
                w_resp = await client.get(w_url, headers={"Accept": "application/json"})
                w_resp.raise_for_status()
                w_data = w_resp.json()
    except ScheduleWeatherProviderError:
        raise
    except Exception:
        raise ScheduleWeatherProviderError("weather_city_offline") from None
    cur = w_data.get("current") if isinstance(w_data, dict) else None
    if not isinstance(cur, dict) or type(cur.get("temperature_2m")) not in (int, float):
        raise ScheduleWeatherProviderError("weather_city_not_found")
    cond = wmo_to_yandex_condition(cur.get("weather_code"))
    temp = round(float(cur["temperature_2m"]), 1)
    return {
        "summary": f"{YandexWeatherProvider._conditions[cond]}, {temp:+g} °C",
        "temperature_c": temp,
        "condition": cond,
        "source": "open_meteo",
        "city": city_label,
        "kind": "current",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


class WeatherCacheStore:
    """Disk-backed weather cache distinguishing fresh observations from daily forecasts."""

    CURRENT_REFRESH_S = 43200.0
    FORECAST_REFRESH_S = 43200.0
    OPEN_METEO_REFRESH_S = 86400.0
    OPEN_METEO_RETRY_S = 300.0
    PRIMARY_RETRY_S = 300.0
    MAX_CURRENT_AGE_S = 5400.0

    def __init__(
        self,
        cache_path: str | Path,
        *,
        current_refresh_s: float = CURRENT_REFRESH_S,
        forecast_refresh_s: float = FORECAST_REFRESH_S,
        max_current_age_s: float = MAX_CURRENT_AGE_S,
        now_fn=None,
    ) -> None:
        self.cache_path = Path(cache_path)
        self.current_refresh_s = float(current_refresh_s)
        self.forecast_refresh_s = float(forecast_refresh_s)
        self.max_current_age_s = float(max_current_age_s)
        self.now_fn = now_fn or (lambda: datetime.now(stand_timezone()))
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] | None = None
        self._provider: YandexWeatherProvider | None = None
        self._open_meteo_retry_at = 0.0
        self._primary_retry_at = 0.0

    def bind_provider(self, provider: YandexWeatherProvider | None) -> None:
        if provider is not self._provider:
            self._data = None
            self._provider = provider
            self._open_meteo_retry_at = 0.0
            self._primary_retry_at = 0.0

    def _configuration_id(self) -> str | None:
        provider = self._provider
        if provider is None:
            return None
        point = (provider.latitude, provider.longitude)
        if (any(type(value) not in (int, float) for value in point)
                or not -90 <= point[0] <= 90 or not -180 <= point[1] <= 180):
            return None
        # A credential rotation keeps the same location authority; no secret is persisted.
        source = (provider.endpoint, *(float(value) for value in point))
        return hashlib.sha256(json.dumps(source).encode()).hexdigest()

    def _current_now(self, now_dt: datetime | None = None) -> datetime:
        value = now_dt if now_dt is not None else self.now_fn()
        if value.tzinfo is None:
            return value.replace(tzinfo=stand_timezone())
        return value

    def _load(self) -> dict[str, Any]:
        configuration = self._configuration_id()
        if configuration is None:
            self._data = {}
            return self._data
        if self._data is not None and self._data.get("configuration_id") == configuration:
            return self._data
        loaded: dict[str, Any] = {"configuration_id": configuration}
        try:
            if self.cache_path.is_file() and self.cache_path.stat().st_size <= 524288:
                raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                # Legacy caches have no evidence of their point and need a fresh response.
                if isinstance(raw, dict) and raw.get("configuration_id") == configuration:
                    if isinstance(raw.get("current"), dict):
                        loaded["current"] = dict(raw["current"])
                    if isinstance(raw.get("forecast"), dict):
                        loaded["forecast"] = dict(raw["forecast"])
                    if isinstance(raw.get("forecasts_by_date"), dict):
                        loaded["forecasts_by_date"] = dict(raw["forecasts_by_date"])
                    if isinstance(raw.get("coverage_until"), str):
                        loaded["coverage_until"] = raw["coverage_until"]
                    if isinstance(raw.get("open_meteo"), dict):
                        loaded["open_meteo"] = dict(raw["open_meteo"])
                    if isinstance(raw.get("forecast_attempted_at"), str):
                        loaded["forecast_attempted_at"] = raw["forecast_attempted_at"]
                    if isinstance(raw.get("forecast_attempted_date"), str):
                        loaded["forecast_attempted_date"] = raw["forecast_attempted_date"]
        except (OSError, ValueError):
            pass
        self._data = loaded
        return self._data

    def _save(self, data: dict[str, Any]) -> None:
        configuration = self._configuration_id()
        if configuration is None:
            raise ScheduleWeatherProviderError("weather_cache_provider_unbound")
        data = {**data, "configuration_id": configuration}
        self._data = data
        temporary = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.cache_path.parent, delete=False) as out:
                temporary = Path(out.name)
                json.dump(data, out, ensure_ascii=False)
            temporary.replace(self.cache_path)
        except OSError:
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _parse_iso(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    def should_refresh(self, *, now_dt: datetime | None = None, force: bool = False) -> bool:
        if force:
            return True
        now = self._current_now(now_dt)
        now_utc = now.astimezone(timezone.utc)
        data = self._load()
        current = data.get("current")
        forecast = data.get("forecast")
        cur_fetched = self._parse_iso(current.get("fetched_at") if isinstance(current, dict) else None)
        if cur_fetched is None or (now_utc - cur_fetched.astimezone(timezone.utc)).total_seconds() >= self.current_refresh_s:
            return True
        today_iso = now.date().isoformat()
        fc_fetched = self._parse_iso(forecast.get("fetched_at") if isinstance(forecast, dict) else None)
        fc_valid = (isinstance(forecast, dict) and forecast.get("date") == today_iso
                    and fc_fetched is not None
                    and (now_utc - fc_fetched.astimezone(timezone.utc)).total_seconds() < self.forecast_refresh_s)
        if fc_valid:
            return False
        # Avoid hammering the API every minute when the endpoint omits forecast.
        fc_attempted = self._parse_iso(data.get("forecast_attempted_at"))
        if (fc_attempted is not None
                and data.get("forecast_attempted_date") == today_iso
                and (now_utc - fc_attempted.astimezone(timezone.utc)).total_seconds() < self.forecast_refresh_s):
            return False
        return True

    async def refresh_if_due(self, provider: YandexWeatherProvider, *, now_dt: datetime | None = None,
                             force: bool = False) -> bool:
        if _is_offline_mode():
            return False
        self.bind_provider(provider)
        async with self._lock:
            configuration = self._configuration_id()
            now = self._current_now(now_dt)
            data_pre = dict(self._load())
            om = data_pre.get("open_meteo")
            om_fetched = self._parse_iso(om.get("fetched_at") if isinstance(om, dict) else None)
            om_same_coords = (
                isinstance(om, dict)
                and om.get("lat") == provider.latitude
                and om.get("lon") == provider.longitude
            )
            om_due = (
                force or not om_same_coords or om_fetched is None
                or (now.astimezone(timezone.utc) - om_fetched.astimezone(timezone.utc)).total_seconds() >= self.OPEN_METEO_REFRESH_S
            )
            om_updated = False
            if (om_due and time.monotonic() >= self._open_meteo_retry_at
                    and provider.latitude is not None and provider.longitude is not None):
                try:
                    om_bundle = await fetch_open_meteo_7day(
                        provider.latitude, provider.longitude,
                        tz_name=stand_timezone().key if hasattr(stand_timezone(), "key") else "Europe/Moscow",
                        timeout_s=max(4.0, float(provider.timeout_s)),
                    )
                    if provider is not self._provider or configuration != self._configuration_id():
                        return False
                    data_pre["open_meteo"] = om_bundle
                    self._save(data_pre)
                    om_updated = True
                except Exception as exc:
                    self._open_meteo_retry_at = time.monotonic() + self.OPEN_METEO_RETRY_S
                    logger.warning("weather_open_meteo_refresh_failed reason=%s", type(exc).__name__)
            retry_until = getattr(provider, "_retry_after_monotonic", None)
            effective_retry = max(float(retry_until or 0.0), self._primary_retry_at)
            if effective_retry > 0.0 and time.monotonic() < effective_retry and not force:
                return om_updated
            if not self.should_refresh(now_dt=now, force=force):
                return om_updated
            try:
                bundle = await provider.fetch_bundle()
            except Exception as exc:
                self._primary_retry_at = time.monotonic() + self.PRIMARY_RETRY_S
                logger.warning("weather_scheduled_refresh_failed reason=%s", type(exc).__name__)
                return om_updated
            self._primary_retry_at = 0.0
            if provider is not self._provider or configuration != self._configuration_id():
                return False
            data = dict(self._load())
            updated = False
            now_iso = now.astimezone(timezone.utc).isoformat()
            cur = bundle.get("current") if isinstance(bundle, dict) else None
            fc = bundle.get("forecast") if isinstance(bundle, dict) else None
            # Warm configured city in background so reply-time city checks never hit network.
            city = (cur.get("city") if isinstance(cur, dict) else None) or (fc.get("city") if isinstance(fc, dict) else None)
            if city is None:
                resolver = getattr(provider, "configured_city", None)
                if callable(resolver):
                    try:
                        city = await resolver()
                    except Exception:
                        city = None
            if isinstance(cur, dict) and cur.get("summary"):
                entry = {**cur, "fetched_at": now_iso, "kind": "current"}
                if city and not entry.get("city"):
                    entry["city"] = city
                data["current"] = entry
                updated = True
            if isinstance(fc, dict) and fc.get("summary") and fc.get("date"):
                entry = {**fc, "fetched_at": now_iso, "kind": "forecast"}
                if city and not entry.get("city"):
                    entry["city"] = city
                data["forecast"] = entry
                updated = True
            fc_by_date = bundle.get("forecasts_by_date") if isinstance(bundle, dict) else None
            if isinstance(fc_by_date, dict) and fc_by_date:
                merged_fc = dict(data.get("forecasts_by_date") or {})
                for d_key, d_val in fc_by_date.items():
                    if isinstance(d_val, dict) and d_val.get("summary"):
                        merged_fc[d_key] = {**d_val, "fetched_at": now_iso, "kind": "forecast"}
                data["forecasts_by_date"] = merged_fc
                data["coverage_until"] = bundle.get("coverage_until") or max(merged_fc.keys())
                updated = True
            data["forecast_attempted_at"] = now_iso
            data["forecast_attempted_date"] = now.date().isoformat()
            if provider is not self._provider or configuration != self._configuration_id():
                return False
            if updated or "current" in data or "forecast" in data:
                self._save(data)
            if updated:
                logger.info("weather_scheduled_refresh current=%s forecast=%s",
                            bool(cur), bool(fc))
            return updated

    def read_weather(self, *, now_dt: datetime | None = None) -> dict[str, Any]:
        now = self._current_now(now_dt)
        now_utc = now.astimezone(timezone.utc)
        data = self._load()
        current = data.get("current")
        if isinstance(current, dict) and current.get("summary"):
            observed = self._parse_iso(current.get("observed_at"))
            if observed is not None:
                age_s = (now_utc - observed.astimezone(timezone.utc)).total_seconds()
                if -300.0 <= age_s <= self.max_current_age_s:
                    return {**current, "kind": "current"}
        today_iso = now.date().isoformat()
        fc_by_date = data.get("forecasts_by_date")
        if isinstance(fc_by_date, dict) and isinstance(fc_by_date.get(today_iso), dict):
            day_fc = fc_by_date[today_iso]
            hours = day_fc.get("hours")
            if isinstance(hours, dict):
                hr = hours.get(str(now.hour)) or hours.get(now.hour)
                if isinstance(hr, dict) and hr.get("summary"):
                    return {**day_fc, **hr, "kind": "forecast"}
            if day_fc.get("summary"):
                return {**day_fc, "kind": "forecast"}
        forecast = data.get("forecast")
        if isinstance(forecast, dict) and forecast.get("summary") and forecast.get("date") == today_iso:
            return {**forecast, "kind": "forecast"}
        om = data.get("open_meteo")
        if isinstance(om, dict):
            om_cur = om.get("current")
            if isinstance(om_cur, dict) and om_cur.get("summary"):
                om_obs = self._parse_iso(om_cur.get("observed_at") or om_cur.get("fetched_at"))
                if om_obs is not None:
                    age_s = (now_utc - om_obs.astimezone(timezone.utc)).total_seconds()
                    if -300.0 <= age_s <= self.max_current_age_s:
                        return {**om_cur, "kind": "current"}
            om_daily = om.get("daily")
            if isinstance(om_daily, dict) and isinstance(om_daily.get(today_iso), dict):
                om_day = om_daily[today_iso]
                if om_day.get("summary"):
                    return {**om_day, "kind": "forecast"}
        for candidate, keys in ((current, ("observed_at", "fetched_at")), (forecast, ("fetched_at",))):
            if isinstance(candidate, dict) and candidate.get("summary"):
                for k in keys:
                    stamp_raw = candidate.get(k)
                    parsed = self._parse_iso(stamp_raw)
                    if parsed is not None:
                        age_s = (now_utc - parsed.astimezone(timezone.utc)).total_seconds()
                        if -300.0 <= age_s <= 48 * 3600.0:
                            return {**candidate, "kind": "cached_stale", "cached_at": stamp_raw}
        raise ScheduleWeatherProviderError("weather_cache_unavailable")


class ProductionScheduleWeatherService:
    """Production schedule/weather service backed by the configured RU adapter."""

    def __init__(self, weather_provider: YandexWeatherProvider | None = None, timeout_s: float = 2.0,
                 *, cache_store: WeatherCacheStore | None = None):
        self.weather_provider = weather_provider
        self.timeout_s = timeout_s
        self.cache_store = cache_store
        if cache_store is not None:
            cache_store.bind_provider(weather_provider)
        self._refresh_task: asyncio.Task[None] | None = None
        self.weather_audio_refresh = None

    async def refresh_weather_cache(self, *, force: bool = False) -> bool:
        if self.weather_provider is None or self.cache_store is None:
            return False
        return await self.cache_store.refresh_if_due(self.weather_provider, force=force)

    def start_background_refresh(self, *, interval_s: float = 60.0) -> None:
        if self.weather_provider is None or self.cache_store is None:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        async def _loop() -> None:
            while True:
                try:
                    await self.refresh_weather_cache(force=False)
                    # Also prepare an existing offline cache; this hook must never fetch data.
                    if callable(self.weather_audio_refresh):
                        await self.weather_audio_refresh()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("weather_background_loop_error reason=%s", type(exc).__name__)
                await asyncio.sleep(max(1.0, float(interval_s)))
        self._refresh_task = asyncio.create_task(_loop(), name="mishka-weather-refresh")

    async def stop_background_refresh(self) -> None:
        task = self._refresh_task
        self._refresh_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def schedule(self, profile: Any, schedule_ref: str) -> list[dict[str, Any]]:
        if not isinstance(profile, dict):
            raise ScheduleWeatherProviderError("profile_data_unavailable")
        return validate_schedule(profile.get("schedule"))

    async def weather(self, profile: Any, schedule_ref: str, *, allow_demo: bool = False) -> dict[str, Any]:
        if self.weather_provider is None:
            raise ScheduleWeatherProviderError("ru_weather_provider_not_configured")
        if not isinstance(profile, dict):
            raise ScheduleWeatherProviderError("profile_data_unavailable")
        if self.cache_store is not None:
            self.cache_store.bind_provider(self.weather_provider)
            try:
                cached = self.cache_store.read_weather()
                if cached.get("kind") == "cached_stale" and not _is_offline_mode():
                    try:
                        await asyncio.wait_for(self.cache_store.refresh_if_due(self.weather_provider, force=True), timeout=max(4.0, float(self.timeout_s)))
                        cached = self.cache_store.read_weather()
                    except Exception:
                        pass
                return validate_weather(cached, allow_demo=allow_demo)
            except ScheduleWeatherProviderError:
                if not _is_offline_mode():
                    try:
                        await asyncio.wait_for(self.cache_store.refresh_if_due(self.weather_provider, force=True), timeout=max(4.0, float(self.timeout_s)))
                    except Exception:
                        pass
                return validate_weather(self.cache_store.read_weather(), allow_demo=allow_demo)
        try:
            value = await asyncio.wait_for(self.weather_provider.current(profile, schedule_ref), timeout=self.timeout_s)
        except asyncio.TimeoutError as exc:
            raise ScheduleWeatherProviderError("weather_provider_timeout") from exc
        except ScheduleWeatherProviderError:
            raise
        except Exception as exc:
            raise ScheduleWeatherProviderError("weather_provider_network_failure") from exc
        return validate_weather(value, allow_demo=allow_demo)

    async def weather_for_city(self, requested: str, profile: Any, schedule_ref: str,
                               *, allow_demo: bool = False) -> dict[str, Any] | None:
        provider = self.weather_provider
        # A seven-day offline forecast may have coordinates but no locality.
        # Recognize aliases only at the actual Petersburg point.
        if (os.getenv("MISHKA_VENUE_CONTEXT", "clinical").strip().lower() == "clinical"
                and (getattr(provider, "latitude", None), getattr(provider, "longitude", None)) == (59.9343, 30.3351)
                and weather_city_matches(requested, "Санкт-Петербург")):
            return await self.weather(profile, schedule_ref, allow_demo=allow_demo)
        if _expo_weather_point_alias(requested):
            return await self.weather(profile, schedule_ref, allow_demo=allow_demo)
        def point():
            return (getattr(provider, 'latitude', None), getattr(provider, 'longitude', None),
                    getattr(provider, 'endpoint', None))
        admitted = point()
        try:
            weather = await self.weather(profile, schedule_ref, allow_demo=allow_demo)
        except ScheduleWeatherProviderError:
            weather = None
        if weather is not None:
            if provider is not self.weather_provider or point() != admitted:
                return None
            city = weather.get('city')
            resolver = getattr(provider, 'configured_city', None)
            if city is None and callable(resolver):
                if self.cache_store is not None:
                    try:
                        city = await resolver(allow_network=False)
                    except TypeError:
                        city = await resolver()
                else:
                    city = await resolver()
            if provider is not self.weather_provider or point() != admitted:
                return None
            if weather_city_matches(requested, city):
                return weather
        return await lookup_city_weather_open_meteo(requested, timeout_s=max(4.0, float(self.timeout_s)))

    async def build(self, profile: Any, schedule_ref: str) -> dict[str, Any]:
        schedule = await self.schedule(profile, schedule_ref)
        weather = await self.weather(profile, schedule_ref)
        items = ", ".join(f"{item['time']} — {item['title']}" for item in schedule[:4])
        return validate_report({
            "spoken_text": f"Расписание: {items}. Погода: {weather['summary']}.",
            "schedule": schedule, "weather": weather, "source": weather["source"],
        })


class DemoScheduleWeatherService:
    """Development-only service. Never use this in a production profile."""

    async def schedule(self, profile: Any, schedule_ref: str) -> list[dict[str, Any]]:
        profile = profile if isinstance(profile, dict) else {}
        return validate_schedule(profile.get("schedule") or [{"time": "09:00", "title": "Занятие"}])

    async def weather(self, profile: Any, schedule_ref: str, *, allow_demo: bool = False) -> dict[str, Any]:
        return validate_weather({"summary": "ясно, без осадков", "temperature_c": 15, "source": "demo"}, allow_demo=True)

    async def build(self, profile: Any, schedule_ref: str) -> dict[str, Any]:
        profile = profile if isinstance(profile, dict) else {}
        schedule = profile.get("schedule") or [{"time": "09:00", "title": "Занятие"}]
        weather = {"summary": "clear, no precipitation", "temperature_c": 15, "source": "demo"}
        return {"spoken_text": "Расписание и погода доступны в демонстрационном режиме.", "schedule": schedule, "weather": weather, "source": "demo"}
