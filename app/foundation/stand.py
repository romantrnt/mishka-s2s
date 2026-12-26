from __future__ import annotations

import base64
import binascii
import asyncio
import anyio
import contextlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import json
import hashlib
import logging
import math
import os
import numpy as np
import secrets
import re
import struct
import threading
import time
import wave
import weakref
from collections import deque
from io import BytesIO
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

logger = logging.getLogger("mishka.stand")

from .api import build_application, create_app
from .config import Settings, settings_with_compat_env
from .events import EventValidationError, parse_event
from .domain import EVENT_TYPES, Event, Lifecycle, PlaybackHandle
from .hardware import (HardwareFrame, PTYUARTSimulator, PosixSerialTransport,
                       SerialHardwareAdapter, decode_frame, encode_frame)
from .canonical_contract import CLINICAL_INTRO_SECONDS, FixedStoryManifest, canonical_state_nodes, is_information_dialogue, CanonicalEvent
from .s2s import (AudioChunk, PCMSourceError, SoundDeviceCaptureController, SoundDevicePlaybackController,
                  AUDIO_FAILURE_STAGES, AUDIO_FAILURE_EXCEPTION_CLASSES, AUDIO_FAILURE_CODES,
                  _AUDIO_OWNER_CANCELLED)
from .input_adapters import KeyboardHIDInputAdapter, NormalizedInputEvent
from .operator_monitor import OperatorMonitor, OperatorErrorBuffer
from .voice_controls import STORY_MODES
from .help_commands import HELP_AUDIO, HELP_PROMPTS, owns_prompt
from .led_contract import BUTTON_LED_COLORS, button_contract, canonical_led_state, canonical_led_state_from_lighting, fixed_button_colors
from .lighting import (
    LightingFaultLatchedError,
    uses_dark_standby,
    BUTTON_OUTPUT_ELEMENTS,
    FakeLightingOutput,
    PhysicalLightingOutput,
    SerialLightingAdapter,
    LightingCommand,
    LightingController,
    ExhibitionLightingEngine,
    EXHIBITION_WAVE_GROUPS,
    EXHIBITION_DIGIT_WAVE_GROUPS,
    READINESS_WAVE_DURATION_MS,
    READINESS_WAVE_GROUPS,
    LIGHTING_ELEMENT_IDS,
)


AUDIO_SAMPLE_RATES = {16000, 22050, 24000, 48000}
MAX_AUDIO_SECONDS = 15
HEADLESS_OUTPUT_TAIL_S = 0.550
_PHYSICAL_LIFT_RECEIPT = object()
_PHYSICAL_RELEASE_RECEIPT = object()
_SETTLED_DOWN_RECEIPT = object()

@dataclass(frozen=True)
class _RawStandbyArm:
    owner: tuple
    baseline: object
    edge_serial: int
    model_generation: int
    dark_generation: int
    armed_at: float

MAX_AUDIO_WAV_BYTES = 6 * 1024 * 1024
HEADLESS_AUDIO_NODES = frozenset({
    "root_menu", "menu_ready", "personal_story_playing",
    "personal_story_generating", "personal_story_validating",
    "personal_welcome_listen", "fixed_story_menu", "game_menu", "support_menu",
    "exhibition_menu_repeat_listen", "exhibition_menu_repeat_prompt", "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons", "exhibition_menu_wave",
    "exhibition_name_question", "exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_selection", "bear_dialogue", "support_intake",
    "personal_story_theme", "wellbeing_check", "schedule_weather",
    "fixed_story_playing", "story_paused", "story_speech_analysis", "game_active",
})
_AUTH_QUERY_KEYS = frozenset({"token", "access_token", "stand_token"})

# Diagnostic codes are application-owned, never model prose or exception text.
_DIALOGUE_FALLBACK_CODES = frozenset({
    "provider_or_validation_failure", "provider_unavailable", "dialogue_exit",
    "bounded_limit", "turn_timeout", "voice_generation_timeout", "tts_queue_overflow",
    "oversized_input", "safety_signal", "blocked_input", "unknown_topic",
    "stt_failure", "stt_busy", "stt_low_confidence", "vad_failure", "audio_too_long",
    "personal_story_unavailable",
})
_VALIDATION_SOURCES = frozenset({
    "response_validation", "stream_parser", "regex", "regex_trusted",
    "ollama_mini_llm", "mock_mini_llm", "validator_timeout", "validator_error",
})
_VALIDATION_REASONS = frozenset({
    "empty_text", "medical_advice", "self_harm_or_violence", "sexual_content", "personal_data",
    "secrecy_or_isolation", "unverified_external_contact",
    "regex_allow", "trusted_application_text", "mini_llm_allow", "mini_llm_block",
    "mini_llm_review", "mini_llm_suspicious", "mini_llm_uncertain_length",
    "mini_llm_quality_invalid", "mini_llm_quality_review",
    "mini_llm_timeout", "validation_exception",
    "dialogue_unbound_game_offer", "dialogue_greeting_mismatch",
})
_VALIDATION_ERRORS = frozenset({
    "TimeoutError", "ValueError", "TypeError", "JSONDecodeError", "KeyError",
    "OSError", "URLError", "HTTPError", "ConnectionError", "RuntimeError",
})
_PARSER_REASON_CODES = {
    "unknown or invalid model action": "invalid_model_action",
    "unknown or unclosed tag": "invalid_model_tag", "unknown model tag": "invalid_model_tag",
    "unclosed <say> tag": "unclosed_say_tag", "LLM stream exceeded limit": "model_stream_limit",
    "total model speech exceeded limit": "model_speech_limit",
    "unsafe or oversized model output": "unsafe_model_output",
    "age_word_budget_exceeded": "age_word_budget_exceeded",
    "game_offer_mixed_with_speech": "game_offer_mixed_with_speech",
    "game_offer_mixed_or_out_of_context": "game_offer_mixed_or_out_of_context",
    "game_offer_mixed_actions": "game_offer_mixed_actions",
    "empty_model_speech": "empty_model_speech",
}
_PIPELINE_EVENTS = frozenset({
    "audio_cancelled", "audio_cleanup_failed", "audio_cleanup_timeout", "audio_dropped", "audio_ready", "audio_generation_failed", "barge_in", "chunk_closed",
    "first_audio_gate_entered", "first_audio_gate_released", "input_completed",
    "json_complete", "json_validated", "llm_clean_terminal",
    "playback_cancelled", "playback_finished", "playback_started", "rvc_v2_fallback", "public_weather_audio_stage",
    "speech_end", "spoken_semantic_finished", "spoken_semantic_started", "spoken_quality_repair",
    "token_received", "tts_started", "turn_started", "vad_failure",
    "validation_block", "validation_error", "validation_failure", "voice_conversion_bypassed",
})


def _diagnostic_number(value):
    return type(value) in (int, float) and 0 <= value <= 2**53 - 1 and math.isfinite(value)


def _validation_reason_code(value):
    if not isinstance(value, str):
        return "validation_detail_redacted"
    if value in _VALIDATION_REASONS or value in _VALIDATION_ERRORS:
        return value
    if value in _PARSER_REASON_CODES:
        return _PARSER_REASON_CODES[value]
    if value.startswith("mini_llm_error:") and value.partition(":")[2] in _VALIDATION_ERRORS:
        return value
    return "validation_detail_redacted"


def _hid_diagnostics(adapter: Any) -> dict[str, Any]:
    diagnostics = getattr(adapter, "diagnostics", None)
    if callable(diagnostics):
        return dict(diagnostics())
    ready = bool(getattr(adapter, "is_ready", lambda: False)())
    return {
        "ready": ready,
        "semantic_input_accepted": ready,
        "physical_ready": False,
        "initial_level_sync": {"status": "unavailable", "error_code": "adapter_diagnostics_unavailable"},
    }


class StandAuthQueryRedactionMiddleware:
    """Remove auth values from the ASGI scope before access logging.

    Canonical auth is header/cookie based. A query token is accepted only for
    the explicitly enabled development console fallback; all other endpoints
    are sanitized defensively before downstream handling and access logging.
    """

    def __init__(self, app, allow_query_token: bool = False):
        self.app = app
        self.allow_query_token = bool(allow_query_token)

    async def __call__(self, scope, receive, send):
        query_token = ""
        console_query_fallback = False
        if scope.get("type") == "http":
            raw_query = scope.get("query_string", b"")
            if raw_query:
                pairs = parse_qsl(raw_query.decode("latin-1"), keep_blank_values=True)
                query_values = {key.lower(): value for key, value in pairs}
                path = str(scope.get("path", ""))
                console_query_fallback = (
                    self.allow_query_token
                    and scope.get("method") == "GET"
                    and path == "/console"
                    and bool(query_values.get("token") or query_values.get("access_token") or query_values.get("stand_token"))
                )
                query_token = (
                    query_values.get("token")
                    or query_values.get("access_token")
                    or query_values.get("stand_token")
                    or ""
                )
                sanitized = [
                    (key, "<redacted>" if key.lower() in _AUTH_QUERY_KEYS else value)
                    for key, value in pairs
                ]
                scope = dict(scope)
                if console_query_fallback:
                    headers = list(scope.get("headers", []))
                    if not any(key.lower() == b"x-stand-token" for key, _ in headers):
                        headers.append((b"x-stand-token", query_token.encode("latin-1")))
                    # Persist the credential that the downstream auth check
                    # actually uses; an explicit header outranks the query.
                    query_token = next(value.decode("latin-1") for key, value in headers
                                       if key.lower() == b"x-stand-token")
                    scope["headers"] = headers
                    scope["_stand_query_token"] = query_token
                if any(key.lower() in _AUTH_QUERY_KEYS for key, _ in pairs):
                    scope["query_string"] = urlencode(sanitized).encode("latin-1")
        async def send_with_cookie(message):
            if (console_query_fallback and message.get("type") == "http.response.start"
                    and message.get("status") == 200):
                headers = list(message.get("headers", []))
                for path in ("/console", "/stand"):
                    cookie = SimpleCookie()
                    cookie["stand_token"] = query_token
                    cookie["stand_token"]["path"] = path
                    cookie["stand_token"]["httponly"] = True
                    cookie["stand_token"]["samesite"] = "Strict"
                    if scope.get("scheme") == "https":
                        cookie["stand_token"]["secure"] = True
                    headers.append((b"set-cookie", cookie.output(header="").strip().encode("latin-1")))
                message = dict(message)
                message["headers"] = headers
            await send(message)
        await self.app(scope, receive, send_with_cookie)


class AudioInputError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


async def read_bounded_audio_body(request, limit: int) -> bytes:
    """Bound application buffering even for chunked requests without a length."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise AudioInputError("invalid_format", "invalid audio content length") from None
        if length < 0:
            raise AudioInputError("invalid_format", "invalid audio content length")
        if length > limit:
            raise AudioInputError("oversized_audio", "audio request body exceeds limit")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise AudioInputError("oversized_audio", "audio request body exceeds limit")
        body.extend(chunk)
    return bytes(body)


class StandHub:
    """Broadcast hub with one write lease for the active browser session."""
    MAX_CLIENTS = 16
    SEND_TIMEOUT_S = 0.75
    MAX_PENDING_PUBLICATIONS = 16

    def __init__(self):
        self.clients: set[Any] = set()
        self._owner: Any | None = None
        self._lease_generation = 0
        self._send_locks: dict[Any, asyncio.Lock] = {}
        self._publish_lock = asyncio.Lock()
        self._pending_state = None
        self._publication_sequence = 0
        self._ordered_publications = set()
        self._state_publish_task = None
        self._closed = False
        self._accepted = 0
        self._disconnected = 0
        self._send_failures = 0
        self._slow_clients = 0

    async def connect(self, websocket) -> bool:
        if len(self.clients) >= self.MAX_CLIENTS:
            try:
                await websocket.close(code=1013, reason="stand connection limit reached")
            except Exception:
                pass
            return False
        self.clients.add(websocket)
        self._send_locks[websocket] = asyncio.Lock()
        self._accepted += 1
        if self._owner is None:
            self._owner = websocket
            self._lease_generation += 1
        return self.is_owner(websocket)

    def disconnect(self, websocket):
        if websocket in self.clients:
            self.clients.discard(websocket)
            self._send_locks.pop(websocket, None)
            self._disconnected += 1
        if self._owner is websocket:
            self._owner = None
            self._lease_generation += 1

    def is_owner(self, websocket) -> bool:
        return self._owner is websocket

    def owner_binding(self):
        if self._closed or self._owner not in self.clients:
            return None
        return self._owner, self._lease_generation

    def owner_binding_current(self, binding) -> bool:
        return bool(binding is not None and self.owner_binding() == binding)

    async def send_private(self, payload, binding, current) -> bool:
        """Send ephemeral PCM to its original authenticated write lease only."""
        if not self.owner_binding_current(binding) or not current():
            return False
        websocket = binding[0]
        lock = self._send_locks.get(websocket)
        if lock is None:
            return False
        try:
            async with lock:
                if not self.owner_binding_current(binding) or not current():
                    return False
                await asyncio.wait_for(websocket.send_json(payload), timeout=self.SEND_TIMEOUT_S)
            return True
        except asyncio.CancelledError:
            raise
        except Exception:
            # A private send exception may retain the PCM envelope. Never
            # serialize its message, or retry on a replacement connection.
            self._send_failures += 1
            await self._evict_clients((websocket,))
            raise RuntimeError("private_pcm_transport_failed") from None

    def lease_snapshot(self) -> dict[str, Any]:
        return {
            "owner_connected": self._owner is not None,
            "client_count": len(self.clients),
            "max_clients": self.MAX_CLIENTS,
            "generation": self._lease_generation,
            "accepted": self._accepted,
            "disconnected": self._disconnected,
            "send_failures": self._send_failures,
            "slow_clients": self._slow_clients,
        }

    async def publish(self, payload: dict[str, Any]) -> list[dict[str, str]]:
        if self._closed or not self.clients:
            return []
        self._publication_sequence += 1
        sequence = self._publication_sequence
        # Observer snapshots are replaceable. A slow browser must not retain
        # one physical-input coroutine per obsolete snapshot. Audio and event
        # envelopes retain their ordered, awaited delivery contract.
        if set(payload) == {"type", "state"} and payload["type"] == "stand_state":
            if self._publish_lock.locked() or self._state_publish_task is not None:
                self._pending_state = (sequence, payload)
                if self._state_publish_task is None:
                    self._state_publish_task = asyncio.create_task(
                        self._drain_state(), name="mishka-observer-state")
                return []
        if len(self._ordered_publications) >= self.MAX_PENDING_PUBLICATIONS:
            # Ordered audio/event traffic cannot be coalesced. Drop lagging
            # connections at the bounded backlog instead of retaining tasks.
            clients = tuple(self.clients)
            self._slow_clients += len(clients)
            self._send_failures += len(clients)
            self._pending_state = None
            await self._evict_clients(clients)
            return [{"exception_class": "BufferError", "reason": "observer backlog exceeded"}]
        self._ordered_publications.add(sequence)
        try:
            async with self._publish_lock:
                return await self._publish_locked(payload)
        finally:
            self._ordered_publications.discard(sequence)

    async def _drain_state(self):
        try:
            while self._pending_state is not None and not self._closed:
                async with self._publish_lock:
                    pending = self._pending_state
                    if pending is None:
                        continue
                    sequence, payload = pending
                    if any(earlier < sequence for earlier in self._ordered_publications):
                        # A newer replaceable snapshot must not overtake an
                        # older event envelope that also carries state.
                        continue
                    self._pending_state = None
                    if not self._closed:
                        await self._publish_locked(payload)
        finally:
            self._state_publish_task = None

    def close(self):
        self._closed = True
        self._pending_state = None
        task = self._state_publish_task
        if task is not None and not task.done() and not task.get_loop().is_closed():
            task.get_loop().call_soon_threadsafe(task.cancel)

    async def aclose(self):
        task = self._state_publish_task
        self.close()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def _evict_clients(self, clients):
        for client in clients:
            self.disconnect(client)
        async def close_one(client):
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    await asyncio.wait_for(close(code=1013, reason="stand observer unavailable"),
                                           timeout=self.SEND_TIMEOUT_S)
                except Exception:
                    pass
        await asyncio.gather(*(close_one(client) for client in clients))

    async def _publish_locked(self, payload):
        failures: list[dict[str, str]] = []
        if not self._closed:
            clients = tuple(self.clients)

            async def send_one(client):
                lock = self._send_locks.get(client)
                if lock is None:
                    return client, {"exception_class": "UnknownClient", "reason": "client is not registered"}
                try:
                    async with lock:
                        await asyncio.wait_for(client.send_json(payload), timeout=self.SEND_TIMEOUT_S)
                except asyncio.TimeoutError:
                    self._slow_clients += 1
                    return client, {"exception_class": "TimeoutError", "reason": "client send timed out"}
                except Exception as exc:
                    return client, {"exception_class": type(exc).__name__, "reason": str(exc)[:160]}
                return client, None

            results = await asyncio.gather(*(send_one(client) for client in clients))
            evicted = []
            for client, failure in results:
                if failure is None:
                    continue
                self._send_failures += 1
                failures.append(failure)
                evicted.append(client)
            if evicted:
                await self._evict_clients(evicted)
        return failures


def _software_runtime_usable(stand: Any, lifecycle: Any) -> bool:
    """Allow fake/simulator diagnostics through resource-only degradation."""
    if str(getattr(stand, "hardware_mode", "physical")).lower() == "physical":
        return False
    snapshot = lifecycle.snapshot() if lifecycle is not None else {}
    return (
        str(snapshot.get("state", "")).upper() == "DEGRADED"
        and str(snapshot.get("reason", "")) == "resource_capacity_insufficient"
    )


def _operator_pickup_hint(snapshot, read_input, now):
    """A read-only hint, never an admission, simulated edge or hardware action."""
    h = snapshot.get("health") or {}
    if (h.get("hardware_mode") != "physical" or h.get("phone_connected") is not True
            or h.get("runtime") != "READY" or h.get("status") != "ready"
            or h.get("hid") != "active" or h.get("handset") != "down"
            or snapshot.get("mode") not in {"idle", "session_closed", "awaiting_handset"}
            or snapshot.get("alert") or snapshot.get("non_critical_alert")):
        return None
    try:
        item = read_input()
        if (not isinstance(item, dict) or item.get("level_source") != "last_observed_hid"
                or item.get("status") != "active" or item.get("space_pressed") is not False
                or item.get("input_desynchronized") is not False
                or not all(item.get(key) is True for key in
                           ("physical_ready", "reader_alive", "semantic_input_accepted"))
                or type(item.get("events")) is not int or item["events"] < 1):
            return None
        edge_at = (item.get("last_raw_key") or {}).get("at_monotonic")
        # Let a genuine pickup settle. An initial level without an observed
        # event is not enough to diagnose an early lift or start a visit.
        if type(edge_at) in (int, float) and math.isfinite(edge_at) and 0 <= edge_at <= now - 3.0:
            return "reseat_handset"
    except Exception:
        # Optional diagnostics must never suppress an operator safety alert.
        return None
    return None


def _admission_reason(snapshot: dict[str, Any]) -> str:
    state = str(snapshot.get("state", "DEGRADED")).upper()
    if state == "BOOTING":
        return "booting"
    if state == "WARMING_UP":
        return "warming_up"
    if state == "DEGRADED" and snapshot.get("reason") == "resource_capacity_insufficient":
        return "resource_capacity_insufficient"
    return "degraded"


async def _reject_websocket_admission(websocket, *, code: int, error_code: str, reason: str, state: str) -> None:
    """Complete the WebSocket handshake before sending a protocol rejection."""
    try:
        await websocket.accept()
        await websocket.send_json({
            "type": "admission_error",
            "error": {
                "code": error_code,
                "reason": reason,
                "state": state,
                "user_available": False,
                "retry_after_ms": 5000 if reason in {"booting", "warming_up"} else 30000,
            },
        })
        await websocket.close(code=code, reason=reason)
    except Exception:
        # A client may disconnect between handshake and rejection. There is
        # still no session or audio task to clean up in this path.
        return


class BrowserPlaybackController:
    """Streams real provider PCM to the browser console; no child audio is stored."""
    def __init__(self, hub: StandHub, checkpoint_request=None):
        self.hub=hub; self.active_token=0; self._generation=0; self.metrics=None
        self.checkpoint_request = checkpoint_request
    async def play(self, audio: AudioChunk):
        generation=self._generation
        if audio.token!=self.active_token: return
        for offset in range(0,len(audio.samples),4096):
            if generation!=self._generation or audio.token!=self.active_token: return
            values=audio.samples[offset:offset+4096]
            pcm=struct.pack("<"+"h"*len(values),*(round(value*32767) for value in values))
            if self.metrics is not None:
                self.metrics.mark_voice(audio.session_id, "proxy_send", generation_id=audio.generation_id)
            await self.hub.publish({"type":"audio_pcm_output","sample_rate":audio.sample_rate,
                                    "token":audio.token,"session_id":audio.session_id,"generation":generation,
                                    "data_b64":base64.b64encode(pcm).decode()})
    async def stop(self):
        self._generation+=1
        request = self.checkpoint_request() if callable(self.checkpoint_request) else None
        await self.hub.publish({"type":"audio_stop","generation":self._generation,
                                "checkpoint_request": request})
    def readiness(self): return {"ready":True,"provider":"browser_web_audio"}


def _pattern_button_ids(pattern_id: str) -> tuple[int, ...]:
    ids = tuple(sorted({int(char) for char in str(pattern_id) if char in "1234567"}))
    return ids or tuple(BUTTON_LED_COLORS)


class UARTLEDController:
    """Canonical fake lighting output plus an isolated legacy projection.

    pattern and pattern_map are retained for the existing application
    protocol, but legacy patterns are diagnostic-only. They must not mutate
    canonical element state; behavior code can use set_element(s) when it is
    ready to select individual elements explicitly.
    """
    def __init__(self, adapter: SerialHardwareAdapter, output=None, legacy_sink=None, stage_hook=None, effect_hook=None, monotonic_now=time.monotonic, background_scheduler: bool = True):
        self.adapter = adapter
        self.output = output or FakeLightingOutput()
        self.legacy_sink = legacy_sink
        self.stage_hook = stage_hook
        self.exhibition_effects = ExhibitionLightingEngine(
            self.output,
            monotonic_now=monotonic_now,
            background_scheduler=background_scheduler,
            frame_hook=effect_hook,
        )

    def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None:
        self.exhibition_effects.set_targets((LightingCommand(element_id, state, transition_ms),))

    def set_elements(self, commands) -> None:
        self.exhibition_effects.set_targets(commands)

    def clear_all(self, transition_ms: int = 0) -> None:
        self.exhibition_effects.end_pickup(restore=False)
        self.exhibition_effects.cancel_effects(clear=False)
        self.output.clear_all(transition_ms)

    def set_steady(self, *, now: float | None = None, elements=(), base_elements=(), phase: str = "output",
                   transition_ms: int = 180, follow_fill: bool = False):
        return self.exhibition_effects.set_steady(
            now=now, elements=elements, base_elements=base_elements, phase=phase,
            transition_ms=transition_ms, follow_fill=follow_fill,
        )

    def start_breathing(self, *, now: float | None = None, elements=None, base_elements=None, phase: str = "breathing", preserve_current: bool = False,
                        phase_duration_ms: int = 1000, follow_fill: bool = True, entry_rise_ms: int | None = None,
                        restart_phase: bool = False):
        return self.exhibition_effects.start_breathing(
            now=now, elements=elements, base_elements=base_elements, phase=phase, preserve_current=preserve_current,
            phase_duration_ms=phase_duration_ms, follow_fill=follow_fill, entry_rise_ms=entry_rise_ms,
            restart_phase=restart_phase,
        )

    def start_wave(self, *, now: float | None = None, groups=None, follow_up_groups=None,
                   hold_on_complete: bool = True, loop: bool = False, base_elements=None,
                   stage_duration_ms: int | None = None, preserve_current: bool = False, follow_fill: bool = True):
        return self.exhibition_effects.start_wave(
            now=now, groups=groups, follow_up_groups=follow_up_groups,
            hold_on_complete=hold_on_complete, loop=loop,
            base_elements=base_elements, stage_duration_ms=stage_duration_ms, preserve_current=preserve_current, follow_fill=follow_fill,
        )

    def start_game_ripple(self, origin_button: int, *, now: float | None = None, stage_duration_ms: int = 140,
                          next_commands=()):
        return self.exhibition_effects.start_game_ripple(origin_button, now=now, stage_duration_ms=stage_duration_ms,
                                                         next_commands=next_commands)

    def start_standby(self, *, now: float | None = None):
        return self.exhibition_effects.start_standby(now=now)

    def start_rfid_reading(self, *, now: float | None = None):
        return self.exhibition_effects.start_rfid_reading(now=now)

    def start_rfid_accepted(self, available_buttons=(6,), *, now: float | None = None):
        return self.exhibition_effects.start_rfid_accepted(available_buttons, now=now)

    def start_rfid_rejected(self, *, now: float | None = None):
        return self.exhibition_effects.start_rfid_rejected(now=now)

    def start_menu_transition(self, next_commands, *, direction: str = "enter", follow_fill: bool = True, stage_duration_ms: int = 50, now: float | None = None):
        return self.exhibition_effects.start_menu_transition(next_commands, direction=direction, follow_fill=follow_fill, stage_duration_ms=stage_duration_ms, now=now)

    def start_age_confirmation(self, button_id: int, *, now: float | None = None):
        return self.exhibition_effects.start_age_confirmation(button_id, now=now)

    def start_selection_ack(self, button_id: int, *, next_commands=(), now: float | None = None):
        return self.exhibition_effects.start_selection_ack(button_id, next_commands=next_commands, now=now)

    def start_thinking_wave(self, *, anchor_elements=(), now: float | None = None):
        return self.exhibition_effects.start_thinking_wave(anchor_elements=anchor_elements, now=now)

    def start_cancel_fade(self, *, next_commands=(), to_standby: bool = False, now: float | None = None):
        return self.exhibition_effects.start_cancel_fade(next_commands=next_commands, to_standby=to_standby, now=now)

    def start_error_return(self, *, next_commands=(), to_standby: bool = False, now: float | None = None):
        return self.exhibition_effects.start_error_return(next_commands=next_commands, to_standby=to_standby, now=now)

    def start_profile_ready(self, *, now: float | None = None):
        return self.exhibition_effects.start_profile_ready(now=now)

    def start_age_selection_wave(self, *, now: float | None = None, preserve_current: bool = False):
        return self.exhibition_effects.start_wave(
            now=now, groups=EXHIBITION_WAVE_GROUPS,
            follow_up_groups=EXHIBITION_DIGIT_WAVE_GROUPS, hold_on_complete=True,
            preserve_current=preserve_current,
        )

    def cancel_effects(self, *, clear: bool = True):
        return self.exhibition_effects.cancel_effects(clear=clear)

    def reset_to_standby(self, *, now: float | None = None):
        return self.exhibition_effects.reset_to_standby(now=now)

    def advance_effects(self, now: float | None = None, *, force: bool = False):
        return self.exhibition_effects.advance(now, force=force)

    def effect_snapshot(self):
        return self.exhibition_effects.snapshot()

    def readiness_wave(self, total_duration_ms: int = READINESS_WAVE_DURATION_MS) -> None:
        LightingController(self.output).readiness_wave(total_duration_ms)

    async def readiness_wave_async(self, total_duration_ms: int = READINESS_WAVE_DURATION_MS, *, cancelled=None) -> None:
        await LightingController(self.output).readiness_wave_async(
            total_duration_ms,
            stage_hook=self.stage_hook,
            cancelled=cancelled,
        )

    def complete_readiness_wave(self) -> None:
        if callable(self.stage_hook):
            owner = getattr(self.stage_hook, "__self__", None)
            complete = getattr(owner, "_complete_lighting_wave", None)
            if callable(complete):
                complete()

    def pattern(self, pattern_id, color, duration_ms, token):
        button_ids = ()
        if str(pattern_id) != "off" and str(color).lower() != "off":
            button_ids = _pattern_button_ids(pattern_id)
        if str(pattern_id).lower() == "off" or str(color).lower() == "off":
            self.clear_all(int(duration_ms))
        self._publish_legacy(pattern_id, button_ids, duration_ms, token)

    def pattern_map(self, pattern_id, colors, duration_ms, token):
        button_ids = [
            int(key) for key, value in (colors or {}).items()
            if str(key).isdigit() and int(key) in range(1, 8)
            and str(value).lower() != "off"
        ]
        if str(pattern_id).lower() == "off":
            self.clear_all(int(duration_ms))
        self._publish_legacy(pattern_id, button_ids, duration_ms, token)

    def set_button_compatibility(self, button_ids, state: int, transition_ms: int = 0) -> None:
        """Explicit compatibility helper for callers that really need a group."""
        commands = tuple(
            LightingCommand(element_id, state, transition_ms)
            for button_id in button_ids
            for element_id in BUTTON_OUTPUT_ELEMENTS.get(int(button_id), ())
        )
        self.set_elements(commands)

    def _publish_legacy(self, pattern_id, button_ids, duration_ms, token) -> None:
        # This is intentionally a snapshot/diagnostic projection only.  It is
        # not sent through SerialHardwareAdapter and cannot affect hardware.
        if self.legacy_sink is None:
            return
        self.legacy_sink({
            "pattern": pattern_id,
            "targets": list(button_ids),
            "duration_ms": int(duration_ms),
            "token": token,
        })


class UARTAudioOutput:
    private_pcm_supported = False
    def play_pcm_owned(self, handle: PlaybackHandle, audio: AudioChunk):
        raise RuntimeError("private_pcm_unsupported")

    def __init__(self, adapter: SerialHardwareAdapter): self.adapter=adapter
    def play_owned(self, handle: PlaybackHandle, asset_id: str, offset_ms: int = 0):
        self.adapter.send({"type": "audio_play", "payload": {
            "response_id": handle.response_id, "asset_id": asset_id,
            "asset_path": asset_id, "token": handle.token, "offset_ms": int(offset_ms),
            "session_id": handle.session_id, "generation": handle.generation,
            "playback_id": handle.playback_id, "playback_lease": handle.playback_lease,
        }})
    def play(self, response_id, asset_id, token):
        self.adapter.send({"type":"audio_play","payload":{"response_id":response_id,
                           "asset_id":asset_id,"token":token}})
    def play_from(self, response_id, asset_id, token, offset_ms=0):
        self.adapter.send({"type":"audio_play","payload":{"response_id":response_id,
                           "asset_id":asset_id,"token":token,"offset_ms":int(offset_ms)}})
    def play_text(self, response_id, text, token):
        self.adapter.send({"type":"audio_play","payload":{"response_id":response_id,"resolved_text":text,"content_kind":"action","token":token}})
    def pause(self): self.adapter.send({"type":"audio_pause","payload":{}})
    def resume(self): self.adapter.send({"type":"audio_resume","payload":{}})
    def cancel(self, token): self.adapter.send({"type":"audio_stop","payload":{"token":token}})


class BrowserUARTAudioOutput(UARTAudioOutput):
    """Keep public UART assets, with a separate lease-bound private PCM port."""
    menu_cues_supported = True
    browser_story_checkpoints = True

    @property
    def private_pcm_stream_supported(self):
        return callable(self._private_stream_play)

    def __init__(self, adapter, available, play_pcm, *, owned_render_timeout_s=8.,
                 owned_voice_timeout_s=1.5, play_pcm_stream=None):
        super().__init__(adapter)
        self._private_available = available
        self._private_play = play_pcm
        self._private_stream_play = play_pcm_stream
        self.owned_render_timeout_s = owned_render_timeout_s
        self.owned_voice_timeout_s = owned_voice_timeout_s

    @property
    def private_pcm_supported(self):
        return self._private_available()

    def play_pcm_owned(self, handle: PlaybackHandle, audio: AudioChunk):
        self._private_play(handle, audio)

    def play_pcm_stream_owned(self, handle: PlaybackHandle, stream_aiter, *, on_cue=None):
        if not callable(self._private_stream_play):
            raise RuntimeError("private_pcm_stream_unsupported")
        self._private_stream_play(handle, stream_aiter, on_cue=on_cue)

class UARTDisplayController:
    def __init__(self, adapter: SerialHardwareAdapter): self.adapter=adapter
    def show(self, asset_id, text, token):
        self.adapter.send({"type":"display","payload":{"asset_id":asset_id,"text":text,"token":token}})



def _calibrate_usb_audio_mixer() -> dict[str, Any]:
    """Calibrate C-Media USB Audio (0d8c:0014) mixer dynamically by VID:PID."""
    if str(os.getenv("MISHKA_USB_AUDIO_CALIBRATE", "")).strip().lower() not in {"1", "true", "yes", "on"}:
        return {"calibrated": False, "reason": "disabled"}
    import ctypes, glob
    card_idx = None
    for dev_link in sorted(glob.glob("/sys/class/sound/card*/device")):
        cur = os.path.realpath(dev_link)
        for _ in range(5):
            vid_p = os.path.join(cur, "idVendor")
            pid_p = os.path.join(cur, "idProduct")
            if os.path.exists(vid_p) and os.path.exists(pid_p):
                try:
                    vid = Path(vid_p).read_text(encoding="utf-8").strip().lower()
                    pid = Path(pid_p).read_text(encoding="utf-8").strip().lower()
                except OSError:
                    vid = pid = ""
                if vid == "0d8c" and pid == "0014":
                    card_name = os.path.basename(os.path.dirname(dev_link))
                    if card_name.startswith("card") and card_name[4:].isdigit():
                        card_idx = int(card_name[4:])
                        break
            cur = os.path.dirname(cur)
        if card_idx is not None:
            break
    if card_idx is None:
        return {"calibrated": False, "reason": "usb_audio_card_not_found"}
    vol_raw = os.getenv("MISHKA_EXPO_MIC_CAPTURE_VOL", "20").strip()
    target_vol = int(vol_raw) if vol_raw.isdigit() else 20
    try:
        alsa = ctypes.CDLL("libasound.so.2")
        # libasound returns a mixer-element pointer, not a platform C int.
        # Declare the boundary before invoking it to avoid pointer truncation.
        pointer = ctypes.c_void_p
        signatures = {
            "snd_mixer_open": (ctypes.c_int, (ctypes.POINTER(pointer), ctypes.c_int)),
            "snd_mixer_attach": (ctypes.c_int, (pointer, ctypes.c_char_p)),
            "snd_mixer_selem_register": (ctypes.c_int, (pointer, pointer, pointer)),
            "snd_mixer_load": (ctypes.c_int, (pointer,)),
            "snd_mixer_close": (ctypes.c_int, (pointer,)),
            "snd_mixer_selem_id_malloc": (ctypes.c_int, (ctypes.POINTER(pointer),)),
            "snd_mixer_selem_id_free": (None, (pointer,)),
            "snd_mixer_selem_id_set_index": (None, (pointer, ctypes.c_uint)),
            "snd_mixer_selem_id_set_name": (None, (pointer, ctypes.c_char_p)),
            "snd_mixer_find_selem": (pointer, (pointer, pointer)),
            "snd_mixer_selem_set_playback_switch_all": (ctypes.c_int, (pointer, ctypes.c_int)),
            "snd_mixer_selem_get_capture_volume_range": (
                ctypes.c_int, (pointer, ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_long))
            ),
            "snd_mixer_selem_set_capture_volume_all": (ctypes.c_int, (pointer, ctypes.c_long)),
        }
        for name, (result_type, argument_types) in signatures.items():
            fn = getattr(alsa, name)
            fn.restype = result_type
            fn.argtypes = argument_types
        handle = ctypes.c_void_p()
        if alsa.snd_mixer_open(ctypes.byref(handle), 0) != 0:
            return {"calibrated": False, "reason": "mixer_open_failed"}
        sid = ctypes.c_void_p()
        try:
            if (alsa.snd_mixer_attach(handle, f"hw:{card_idx}".encode()) != 0
                    or alsa.snd_mixer_selem_register(handle, None, None) != 0
                    or alsa.snd_mixer_load(handle) != 0):
                return {"calibrated": False, "reason": "mixer_attach_failed", "card": card_idx}
            if alsa.snd_mixer_selem_id_malloc(ctypes.byref(sid)) != 0 or not sid:
                return {"calibrated": False, "reason": "mixer_id_alloc_failed", "card": card_idx}
            def _find(name: str):
                alsa.snd_mixer_selem_id_set_index(sid, 0)
                alsa.snd_mixer_selem_id_set_name(sid, name.encode())
                return alsa.snd_mixer_find_selem(handle, sid)
            agc = _find("Auto Gain Control")
            if agc:
                alsa.snd_mixer_selem_set_playback_switch_all(agc, 0)
            mic = _find("Mic")
            if not mic:
                return {"calibrated": False, "reason": "mixer_mic_missing", "card": card_idx}
            lo, hi = ctypes.c_long(), ctypes.c_long()
            if alsa.snd_mixer_selem_get_capture_volume_range(mic, ctypes.byref(lo), ctypes.byref(hi)) != 0:
                return {"calibrated": False, "reason": "mixer_range_failed", "card": card_idx}
            clamped = max(int(lo.value), min(int(hi.value), target_vol))
            if alsa.snd_mixer_selem_set_capture_volume_all(mic, clamped) != 0:
                return {"calibrated": False, "reason": "mixer_capture_write_failed", "card": card_idx}
            return {"calibrated": True, "card": card_idx, "mic_capture_vol": clamped}
        finally:
            if sid:
                alsa.snd_mixer_selem_id_free(sid)
            alsa.snd_mixer_close(handle)
    except Exception as exc:
        return {"calibrated": False, "reason": type(exc).__name__, "card": card_idx}


class _QuietHintFirstContentWrite:
    """Exact owned native output; the I/O worker only sets its Event."""
    def __init__(self):
        self.output_owner = None
        self.started = threading.Event()

    def __call__(self):
        self.started.set()


class _HeadlessTurnTakingPlaybackController(SoundDevicePlaybackController):
    """Observe both recorded and generated physical PCM at the shared backend."""

    def __init__(self, device, output_started, output_finished):
        super().__init__(device)
        self.defer_usb = self.usb_confirmed = self.output_failed = False
        self.endpoint_allowed = None
        self._output_started = output_started
        self._output_finished = output_finished

    def readiness(self):
        if self.defer_usb and (not self.usb_confirmed or self.output_failed
                               or not self.endpoint_allowed()):
            return {"ready": False, "provider": "sounddevice", "reason": "usb_output_unavailable"}
        return super().readiness()

    async def _play_guarded(self, audio, owner_current=None, *, start_position_samples=None, on_started=None,
                            before_first_content_write=None, _recorded=False, phone_ring=None):
        owner = self._output_started(audio.session_id)
        if isinstance(before_first_content_write, _QuietHintFirstContentWrite):
            before_first_content_write.output_owner = owner
        try:
            options = {"start_position_samples": start_position_samples}
            if _recorded:
                options["_recorded"] = True
            if phone_ring is not None:
                options["phone_ring"] = phone_ring
            if on_started is not None:
                options["on_started"] = on_started
            if before_first_content_write is not None:
                options["before_first_content_write"] = before_first_content_write
            return await super()._play_guarded(audio, owner_current, **options)
        except Exception:
            if self.defer_usb:
                self.output_failed = True
            raise
        finally:
            self._output_finished(owner)

    async def play_stream(self, chunk_aiter, *, on_chunk=None, owner_current=None, on_first_pcm_written=None):
        owner = self._output_started(None)
        try:
            options = {} if on_first_pcm_written is None else {"on_first_pcm_written": on_first_pcm_written}
            return await super().play_stream(chunk_aiter, on_chunk=on_chunk, owner_current=owner_current, **options)
        except PCMSourceError:
            # AudioFailed still reaches the owner. A source error alone is
            # not evidence that the physical USB device disconnected.
            raise
        except Exception:
            if self.defer_usb:
                self.output_failed = True
            raise
        finally:
            self._output_finished(owner)


class HeadlessAudioOutput:
    """Scenario audio port that delegates playback to the local USB device."""

    menu_cues_supported = True
    recorded_start_callback = True

    private_pcm_supported = True

    def __init__(self):
        self.on_play = None
        self.on_asset_play = None
        self.on_pcm_play = None
        self.on_pcm_stream_play = None
        self.on_pause = None
        self.on_resume = None
        self.on_cancel = None
        self.owned_render_timeout_s = 45.0

    def play_pcm_owned(self, handle: PlaybackHandle, audio: AudioChunk):
        if not callable(self.on_pcm_play):
            raise RuntimeError("private_pcm_unavailable")
        self.on_pcm_play(handle, audio)

    def play_pcm_stream_owned(self, handle: PlaybackHandle, stream_aiter, *, on_cue=None):
        if not callable(self.on_pcm_stream_play):
            raise RuntimeError("private_pcm_stream_unsupported")
        self.on_pcm_stream_play(handle, stream_aiter, on_cue=on_cue)

    @property
    def private_pcm_stream_supported(self):
        return callable(self.on_pcm_stream_play)

    def play_owned(self, handle: PlaybackHandle, asset_id: str, offset_ms: int = 0):
        if not callable(self.on_asset_play):
            raise RuntimeError("physical asset playback is unavailable")
        self.on_asset_play(handle.response_id, str(asset_id), handle.token, int(offset_ms), handle)

    def play(self, response_id, asset_id, token):
        if asset_id and callable(self.on_asset_play):
            self.on_asset_play(str(response_id), str(asset_id), int(token), 0)
            return
        if callable(self.on_play):
            self.on_play(str(response_id), None)

    def play_from(self, response_id, asset_id, token, offset_ms=0):
        if asset_id and callable(self.on_asset_play):
            self.on_asset_play(str(response_id), str(asset_id), int(token), int(offset_ms))
            return
        if callable(self.on_play):
            self.on_play(str(response_id), None)

    def play_text(self, response_id, text, token):
        if callable(self.on_play):
            self.on_play(str(response_id), str(text))

    def pause(self):
        if callable(self.on_pause):
            return self.on_pause()

    def resume(self):
        if callable(self.on_resume):
            return self.on_resume()

    def cancel(self, token):
        if callable(self.on_cancel):
            self.on_cancel(token)


class HardwareIntegrationStand:
    """One simulated installation connected to the real serial protocol boundary."""
    def __init__(self, settings: Settings | None = None, content_root: str | Path | None = None, monotonic_now=None, background_scheduler: bool = True):
        self._stand_started_monotonic = time.monotonic()
        self._panel_snapshot_revision = 0
        self._panel_snapshot_lock = threading.Lock()
        self._panel_instance_id = secrets.token_hex(8)
        self.settings=settings or Settings.from_env(); self.hub=StandHub(); self.pty=PTYUARTSimulator()
        self.background_scheduler = bool(background_scheduler)
        self.monotonic_now = monotonic_now or time.monotonic
        self.hardware_mode = getattr(self.settings, "hardware_mode", "simulator")
        from .guest_guardian import GuestGuardian
        self._guardian = GuestGuardian.from_env() if self.hardware_mode == "physical" else None
        self._guardian_receipt_task = None
        self._guardian_lighting_key = None
        self._guardian_candidate_key = None
        self._guardian_candidate_at = None
        self._guardian_probe_task = None
        self._guardian_probe_scope = None
        self._guardian_probe_receipt = None
        # Explicit garage bench interlock; no new native reset authority.
        self._bench_admission_required = (self.hardware_mode == "physical" and
            os.getenv("MISHKA_BENCH_RESTART_ADMISSION_REQUIRED", "").strip().lower()
                not in {"", "0", "false", "no"})
        self._bench_admission_owner = self._bench_dark_owner = None
        self._bench_dark_receipt_generation = None
        self._bench_last_dark_light_output = None
        self._bench_admission_lock = threading.Lock()
        self._bench_admission_revision = 0
        self._bench_hook_task = self._bench_hook_scope = None
        self._bench_hook_stamp = None
        self._raw_standby_arm = None
        self._raw_hid_required = os.getenv("MISHKA_CLINICAL_HID_RAW_REQUIRED") == "1"
        self._raw_hid_reader = None
        self._raw_hid_confirmed_reader = None
        self._raw_control_attempts = set()
        self._raw_control_attempt_lock = threading.Lock()
        self._raw_hid_close_task = None
        self._raw_hid_closing_reader = None
        self._model_admission_generation = None
        from .lighting_role_recovery import LightingRoleRecovery
        self._lighting_role_recovery = LightingRoleRecovery(self._bench_admission_required)
        self.lighting_serial = None
        self.input_adapter = None
        self._physical_loop = None
        try:
            self._lighting_owner_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._lighting_owner_loop = None
        self._lighting_fault = None
        self._lighting_fault_generation = 0
        self._lighting_fault_future = None
        self._lighting_fault_cleanup_scope = None
        self._lighting_fault_cleanup_state = None
        self._lighting_device_stop_task = None
        self._clinical_cleanup_task = None
        self._clinical_cleanup_failures = 0
        self._clinical_cleanup_failed_task = None
        self._clinical_cleanup_retry_after = 0.0
        self._physical_sequence = 0
        self._physical_ingress_lock = threading.Lock()
        self._physical_pending = {}
        self._physical_pending_count = 0
        self._handset_down_timer = None
        self._handset_physical_edge_serial = 0
        self._handset_physical_down_generation = None
        self._settled_handset_downs = {}
        self.HANDSET_DOWN_SETTLE_S = 0.12
        self.HANDSET_SETTLED_DOWN_WAIT_S = 4.0
        self._capture_stop_task = self._hid_loss_future = self._capture_hid_fault = None
        self._usb = None
        self._audio_bound = self._audio_cleanup_due = False
        from .usb_host_recovery import HostAttachRecovery
        self._usb_host = HostAttachRecovery()
        self._usb_attach_task = None
        self._admits_physical_users = None
        self._hid_generation = 0
        self._lost_hook = None
        self._hid_status: dict[str, Any] = {"state": "not_started", "generation": 0}
        self._lighting_status: dict[str, Any] = {"state": "starting"}
        self.audio_input = None
        self._headless_audio_queue: asyncio.Queue[Any] | None = None
        self._headless_dispatching: tuple[asyncio.Queue[Any], str] | None = None
        self._headless_dialogue_drain: tuple[asyncio.Queue[Any], str, asyncio.Future[None]] | None = None
        self._headless_audio_task: asyncio.Task[Any] | None = None
        self._headless_audio_dropped = 0
        self._headless_capture_baseline = self._headless_capture_state = None
        self._headless_capture_discontinuities = self._headless_quarantined_frames = 0
        self._headless_output_epoch = 0
        self._panel_pcm_owner = None
        self._headless_output_owners: set[Any] = set()
        self._headless_output_resume_at = 0.0
        self._headless_audio_status: dict[str, Any] = {"state": "not_started"}
        self._startup_state = "starting"
        self._hotplug_task: asyncio.Task[Any] | None = None
        self._startup_diagnostics: deque[dict[str, Any]] = deque(maxlen=50)
        self._input_start_error: dict[str, Any] | None = None
        self._closed = False
        self._browser_pcm_binding = None
        self._browser_pcm_playback = None
        self._browser_story_playback = None
        self._browser_pcm_delivered = None
        self._browser_capture_owners = {}
        self._revoked_button_owners = set()
        self._audio_event_sequence = 0
        self._lighting_wave = {'active': False, 'stage': 0, 'total_stages': len(READINESS_WAVE_GROUPS), 'elements': []}
        # PTY writes/reads are a transport transaction.  Audio inference is
        # deliberately outside this lock so a long STT/LLM/TTS turn can never
        # block the next UART frame or interleave two JSONL transactions.
        self._transport_lock=asyncio.Lock()
        self._uart_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mishka-uart-io")
        self._audio_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mishka-audio-codec")
        # Serialize only the short PCM ingress/VAD section per session. The
        # expensive recognition and response work is detached afterwards.
        self._audio_ingress_locks: dict[str, asyncio.Lock] = {}
        self._audio_collection_leases: dict[str, dict[str, Any]] = {}
        self._audio_collection_epochs: dict[str, int] = {}
        self.raw_frames: deque[dict[str,Any]]=deque(maxlen=500); self.commands: deque[dict[str,Any]]=deque(maxlen=300)
        self.operator = OperatorMonitor()
        self.results: deque[dict[str,Any]]=deque(maxlen=200)
        self.errors: deque[dict[str,Any]]=OperatorErrorBuffer(self.operator, maxlen=100)
        self.latencies: deque[dict[str,Any]]=deque(maxlen=300); self.device_sequence=0; self.active_session_id="stand"
        self.transport=PosixSerialTransport(self.pty.slave_path)
        self.adapter=SerialHardwareAdapter(self.transport,raw_observer=self._observe_raw); self.adapter.connect()
        if self.hardware_mode == "physical":
            if self.settings.usb_best_effort:
                from .clinical_usb import ClinicalUSB
                self._usb = ClinicalUSB(self.settings)
            elif self._guardian is None:
                cal = _calibrate_usb_audio_mixer()
                logger.info("usb_audio_mixer_calibration %s", cal)
            self.playback = (
                _HeadlessTurnTakingPlaybackController(
                    self.settings.audio_output_device or None,
                    self._headless_output_started, self._headless_output_finished)

            )
            self.playback.hardware_current = lambda: (
                self._guardian_admission_permitted() and not self._physical_output_faulted())
            self.audio_input = SoundDeviceCaptureController(
                self.settings.audio_input_device or None,
                sample_rate=self.settings.audio_sample_rate,
                channels=1,
                blocksize=512,
            )
            if self._usb:
                self.playback.defer_usb = self.audio_input.require_frames = True
                self.audio_input.strict_native_retirement = self.playback.strict_native_retirement = True
                self.audio_input.endpoint_allowed = lambda: (
                    self._audio_bound and self._guardian_rebind_current(self._guardian_lighting_key)
                    and self._usb.audio_output_probe_current(self.playback.device))
                self.playback.endpoint_allowed = self.audio_input.endpoint_allowed
                self.playback.hardware_current = lambda: (
                    self._audio_bound and self.audio_input.is_ready() and not self.playback.output_failed
                    and self._guardian_admission_permitted() and not self._physical_output_faulted())
            from .native_echo import NativeEchoFrontend
            self.native_echo = NativeEchoFrontend(sample_rate=self.settings.audio_sample_rate)
            self.playback.native_echo = self.audio_input.native_echo = self.native_echo
            self.audio_output = HeadlessAudioOutput()
            try:
                if not getattr(self.settings, "lighting_device", ""):
                    raise RuntimeError("MISHKA_LIGHTING_DEVICE is required in physical hardware mode")
                guardian_key = self._guardian_owner_for_open()
                if self._lighting_role_recovery.blocked():
                    raise RuntimeError("lighting_role_host_reserved")
                light = self._usb.require("lighting") if self._usb else None
                self.lighting_serial = SerialLightingAdapter(self.settings.lighting_device, baudrate=self.settings.lighting_baudrate, timeout_s=self.settings.lighting_timeout_s, digit_mode=self.settings.lighting_digit_mode)
                if self._usb:
                    self.lighting_serial.verify_fd = lambda fd: self._guardian_check_fd("lighting", light, fd, guardian_key)
                self.lighting_serial.open()
                if self._usb:
                    try:
                        self._usb.confirm("lighting", light)
                        if not self._guardian_rebind_current(guardian_key):
                            raise RuntimeError("guardian owner revoked")
                    except Exception:
                        self.lighting_serial.close()
                        raise
                self.lighting_output = PhysicalLightingOutput(
                    self.lighting_serial, auto_dark_recovery=True, on_fault=self._on_lighting_fault,
                    require_initial_dark=bool(self._usb) and (uses_dark_standby() or self._guardian is not None
                                                            or self._bench_admission_required),
                    **self._guardian_writer_options(guardian_key))
                self._guardian_lighting_key = guardian_key
                self._lighting_status = {"state": "available", "backend": "physical_serial_lighting"}
            except Exception as exc:
                # The port may already be open even when the light output
                # factory fails. Retain the reference until its owner closes
                # successfully so the hotplug/shutdown path can retry cleanup.
                if self.lighting_serial is not None:
                    try:
                        self.lighting_serial.close()
                    except Exception:
                        pass
                    else:
                        self.lighting_serial = None
                self._lighting_status = {"state": "unavailable", "backend": "physical_serial_lighting", "error_code": "lighting_unavailable", "exception_type": type(exc).__name__}
                self._startup_diagnostics.append({"code": "lighting_unavailable", "component": "lighting"})
                if not getattr(self.settings, "allow_degraded_hardware", False):
                    raise
                # Keep the canonical application alive in degraded mode; no
                # physical write is claimed and health remains degraded.
                self.lighting_output = FakeLightingOutput()
        else:
            self.lighting_output = FakeLightingOutput()
            self._lighting_status = {"state": "simulated", "backend": "fake_lighting"}
            self.audio_input = None
            self.playback=BrowserPlaybackController(self.hub, self._browser_story_checkpoint_request)
            # Native Vox renders a full spoken menu before returning PCM.
            # Its configured budget applies only to this browser voice route.
            trained_voice = self.settings.tts_provider in {"voxcpm765", "vox555", "shtorm_ru"}
            self.audio_output = BrowserUARTAudioOutput(
                self.adapter, self._browser_private_pcm_available, self._browser_pcm_play,
                owned_render_timeout_s=(self.settings.tts_timeout_s + self.settings.rvc_timeout_s
                                        if trained_voice else 8.),
                owned_voice_timeout_s=(self.settings.rvc_timeout_s if trained_voice else 1.5),
                play_pcm_stream=self._browser_pcm_stream_play)
        self.application,self.scenarios,self.metrics,self.publisher=build_application(
            content_root,self.settings,audio_output=self.audio_output,
            led_controller=UARTLEDController(self.adapter, self.lighting_output, legacy_sink=self._record_legacy_led, stage_hook=self._publish_lighting_wave_stage, effect_hook=self._publish_lighting_effect_frame, monotonic_now=self.monotonic_now, background_scheduler=self.background_scheduler),display_controller=UARTDisplayController(self.adapter),playback_override=self.playback,monotonic_now=self.monotonic_now,background_scheduler=self.background_scheduler)
        from .public_menu_audio import (
            enable_public_menu_audio_cache, public_section_audio_readiness, warm_public_section_audio,
            warm_public_day_audio, warm_public_weather_audio,
        )
        enable_public_menu_audio_cache(self.application)
        manager = self.application.runtime_manager
        async def warm_public_audio():
            result = await warm_public_section_audio(self.application)
            await warm_public_weather_audio(self.application)
            await warm_public_day_audio(self.application)
            return result
        manager.public_menu_warmup = warm_public_audio
        manager.public_menu_status = lambda: public_section_audio_readiness(self.application)
        weather_service = self.application.schedule_weather
        if hasattr(weather_service, 'weather_audio_refresh'):
            async def refresh_public_facts():
                def current():
                    return (self.application.schedule_weather is weather_service
                            and bool(manager.last_warmup and manager.last_warmup.get('ok')))
                await warm_public_weather_audio(self.application, current=current)
                await warm_public_day_audio(self.application, current=current)
            weather_service.weather_audio_refresh = refresh_public_facts
        self._pending_listening = None
        self.application._defer_dialogue_listening = self._defer_dialogue_listening
        self.application.audio_update_hook=self._publish_audio_completion
        self.application.state_update_hook=self._publish_canonical_state_update
        self.application.technical_state_observer=self.operator.observe
        self.application.technical_reset_observer=self.operator.session_reset
        self.application._optional_name_ready = self._optional_name_ready
        self.application._dialogue_hint_transport_ready = self._dialogue_hint_transport_ready
        self.application._await_dialogue_hint_capture_drain = self._await_dialogue_hint_capture_drain
        self.application._native_unwritten_quiet_hint = self._native_unwritten_quiet_hint
        self._quiet_hint_first_content = None
        self.application._mic_unavailable_probe = lambda: (
            self.hardware_mode == "physical"
            and getattr(self, "_headless_audio_status", {}).get("state") == "unavailable"
        )
        reset_to_standby = getattr(self.application.led, "reset_to_standby", None)
        if callable(reset_to_standby):
            reset_to_standby(now=self.application.monotonic_now())
        if self.hardware_mode == "physical":
            self.application.dependency_identity = {"hardware_backend": {"name": "physical_serial_lighting", "state": "physical", "acceptance": "physical_hardware"}}
        else:
            self.application.dependency_identity = {"hardware_backend": {"name": "pty_uart_simulator", "state": "simulator", "acceptance": "not_physical_hardware"}}
        self.playback.metrics=self.application.runtime_manager.engine.metrics
        self._event_cursor=0; self._device_buffer=b""; self.responses,self.stories,self.games=self._load_content(content_root)
        if isinstance(self.audio_output, HeadlessAudioOutput):
            self.audio_output.on_play = self._headless_audio_play
            self.audio_output.on_pcm_play = self._headless_pcm_play
            self.audio_output.on_pcm_stream_play = self._headless_pcm_stream_play
            self.audio_output.on_asset_play = self._headless_asset_play
            self.audio_output.on_pause = self._pause_story_playback
            self.audio_output.on_resume = self._resume_story_playback
            self.audio_output.on_cancel = lambda _token: self._cancel_response_audio()
        self._startup_state = "degraded" if self.hardware_mode == "physical" and self._lighting_status.get("state") != "available" else "ready"
        self._story_wav_cache: dict[str, bytes] = {}
        self._story_audio_tasks: set[asyncio.Task[Any]] = set()
        self._response_audio_tasks: set[asyncio.Task[Any]] = set()
        self._notification_tasks: set[asyncio.Task[Any]] = set()
        self.graph={"contract": "canonical_product/v1", "nodes": sorted(canonical_state_nodes())}
        self.adapter.send({"type":"capabilities_request","payload":{"protocol_version":"1"}})
        self._drain_device_commands()
        self._device_write("capabilities",{"buttons":7,"led":True,"display":True,"audio_stop":True,
                           "firmware":"pty-simulator-1"})
        for frame in self._receive_frames_sync():
            if frame.type=="capabilities":
                self.adapter.capabilities=dict(frame.payload); self.adapter.firmware_version=str(frame.payload.get("firmware",""))

    def _headless_turn_taking_enabled(self) -> bool:
        record = self.application.sessions.get(self.active_session_id)
        state = self.application.canonical_runtime.sessions.get(self.active_session_id)
        node = getattr(record, "current_node", None)
        optional_scope = (node in {"bear_dialogue", "game_active", "root_menu", "menu_ready",
                                  "game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather", "support_menu"}
                          or (node == "support_intake" and state is not None
                              and state.mode == node and state.safety_severity == "none"))
        # Story output needs this fallback even when optional dialogue turn-taking is off.
        return bool(getattr(self, "hardware_mode", None) == "physical"
                    and (node in STORY_MODES
                         or (getattr(self.settings, "headless_turn_taking", False) and optional_scope)))

    def _listening_owner(self, sid, state):
        return (sid, self.application._session_epochs.get(sid, 0), state.state_version,
                self.application._profile_context_generations.get(sid, 0))

    @staticmethod
    def _is_dialogue_listening_scene(state) -> bool:
        if state is None:
            return False
        if state.mode == "bear_dialogue":
            return True
        if (state.mode == "game_active" and state.active_game_id == "word_game"
                and state.game_audio_stage in {"starting", "prompt", "playing"}):
            return True
        if state.mode == "support_intake" and is_information_dialogue(state.mode, state.safety_severity):
            return True
        return False

    def _defer_dialogue_listening(self, sid, state, phase):
        self._pending_listening = None
        if (phase != "listening" or self.hardware_mode != "physical" or sid != self.active_session_id
                or not self._is_dialogue_listening_scene(state)
                or state.safety_severity != "none" or state.pending_initiative or state.pending_game_offer):
            return False
        # A previous ring may finish after it has already queued the intro.
        if state.active_audio_id in {"DIALOGUE_INTRO", "DIALOGUE_RETURN", "CLINIC_INTRO"}:
            return True
        if (self._headless_audio_accepting() and not (self._headless_capture_state or {}).get("hold")
                and sid not in self._audio_collection_leases and self._headless_audio_status.get("state") == "active"):
            return False
        self._pending_listening = self._listening_owner(sid, state)
        return True

    async def _resume_listening_light(self, sid, guard):
        owner, self._pending_listening = self._pending_listening, None
        state = self.application.canonical_runtime.sessions.get(sid)
        if (not state or not self._is_dialogue_listening_scene(state) or state.active_audio_id
                or state.safety_severity != "none" or state.pending_initiative or state.pending_game_offer
                or self._listening_owner(sid, state) != owner or not guard()):
            return
        try:
            await self.application._set_dialogue_lighting_phase(sid, "listening", current=guard)
        except Exception:
            # A failed LED write must never invalidate a microphone frame.
            logger.warning("dialogue_listening_light_failed")

    def _headless_output_started(self, sid: str | None):
        sid = sid or self.active_session_id
        # Runs on the event loop, never on the sounddevice capture thread.
        # A fresh owner also fences frames already waiting in the ingress queue.
        owner = object()
        self._headless_output_epoch += 1
        self._pending_listening = None
        self._headless_output_owners.add(owner)
        engine = self.application.bounded_s2s
        queue = getattr(engine, "active_queues", {}).get(sid)
        worker = getattr(queue, "worker", None)
        if worker is not None and not worker.done() and worker not in self._headless_output_owners:
            # Keep the microphone closed across synthesis gaps between chunks
            # of this reply, beginning only when its first PCM reaches playback.
            self._headless_output_owners.add(worker)
            worker.add_done_callback(self._headless_output_finished)
        if sid == self.active_session_id and self._headless_turn_taking_enabled() and not self._native_duplex_ready():
            ingress = getattr(self.application.s2s_audio, "ingress", {}).get(sid)
            collection = self._audio_collection_leases.get(sid)
            task = collection.get('task') if collection else None
            # The active finished-upload lease owns this buffer through collection.
            file_collecting = (collection is not None and collection.get('ingress') is ingress
                               and isinstance(task, asyncio.Task) and not task.done())
            if ingress is not None and not file_collecting:
                ingress.reset()
        return owner

    def _headless_output_finished(self, owner) -> None:
        self._headless_output_owners.discard(owner)
        self._headless_output_epoch += 1
        self._headless_output_resume_at = time.monotonic() + HEADLESS_OUTPUT_TAIL_S

    def _optional_name_ready(self, sid: str) -> bool:
        """A scheduled skip must yield to physical speech waiting for admission."""
        if self.hardware_mode != "physical":
            return True
        wait = self.application._engagement_owners.get(sid, {}).get("name_wait")
        if wait and wait['stage'] == -1:
            # Missing capture is not silence. Require a whole recent physical
            # quiet window in this interview, not just an old sound-card flag.
            when, samples, token, collection = wait.get('quiet_pcm', (0., 0, None, None))
            capture = self._headless_capture_token()
            pipeline = getattr(self.application.s2s_audio, 'ingress', {}).get(sid)
            if (self._headless_audio_status.get('state') != 'active'
                    or any(getattr(pipeline, '_vad_pending', ()))
                    or not token or token[0] is not capture[0] or token[1:] != capture[1:]
                    or collection != self._audio_collection_epochs.get(sid, 0)
                    or self.application.monotonic_now() - when > .5
                    or samples < 5 * self.settings.audio_sample_rate):
                return False
        return (sid == self.active_session_id and self._headless_audio_accepting()
                and not (self._headless_capture_state or {}).get("hold")
                and sid not in self._audio_collection_leases
                and (self._headless_audio_queue is None or self._headless_audio_queue.empty()))

    def _dialogue_hint_transport_ready(self, sid: str) -> bool:
        """A native idle cue yields to capture even before VAD sees its first frame."""
        if self.hardware_mode != "physical":
            return True
        queue = self._headless_audio_queue
        return bool(queue is not None and queue.empty() and self._headless_dispatching != (queue, sid)
                    and self._dialogue_hint_capture_available(sid))

    def _dialogue_hint_capture_available(self, sid: str) -> bool:
        return bool(self.hardware_mode == "physical" and sid == self.active_session_id
            and self._headless_audio_status.get("state") == "active"
            and not (self._headless_capture_state or {}).get("hold")
            and sid not in self._audio_collection_leases and self._headless_audio_accepting())

    async def _await_dialogue_hint_capture_drain(self, sid: str, deadline: float):
        # The periodic timer can repeatedly observe the same phase of a
        # healthy reader. Wait for a drain edge, never grant the cue by time.
        queue = self._headless_audio_queue
        wait_s = min(.25, deadline - self.application.monotonic_now())
        if (queue is None or self._headless_dialogue_drain is not None or wait_s <= 0
                or not self._dialogue_hint_capture_available(sid)
                or (queue.empty() and self._headless_dispatching != (queue, sid))):
            return None
        def scope():
            return (self._hid_generation, getattr(self, "_capture_generation", 0),
                    self._audio_collection_epochs.get(sid, 0),
                    self.application._profile_context_generations.get(sid, 0))
        generations = scope()
        token = self._headless_capture_token()
        future = asyncio.get_running_loop().create_future()
        owner = self._headless_dialogue_drain = (queue, sid, future)
        try:
            await asyncio.wait_for(future, wait_s)
        except TimeoutError:
            return None
        finally:
            if self._headless_dialogue_drain is owner:
                self._headless_dialogue_drain = None

        def current():
            capture = self._headless_capture_token()
            return (self.hardware_mode == "physical" and self._headless_audio_queue is queue
                    and scope() == generations and capture[0] is token[0] and capture[1:] == token[1:]
                    and self._dialogue_hint_transport_ready(sid))

        return current if current() else None

    def _headless_io_ready(self) -> bool:
        if not self._guardian_admission_permitted():
            return False
        return not getattr(self, "_usb", None) or (
            self._audio_bound and self.audio_input.is_ready() and not self.playback.output_failed
        )

    def _headless_audio_accepting(self) -> bool:
        if not self._headless_io_ready():
            return False
        record = self.application.sessions.get(self.active_session_id)
        state = self.application.canonical_runtime.sessions.get(self.active_session_id)
        if not (record and record.handset_up and state and state.handset == "up"):
            return False
        if state.mode == "exhibition_name_capture" and state.active_audio_id == "NAME_CONFIRMATION" and state.playback_lease:
            # Not a general upload/remote gate. Never admit a fresh answer
            # over the private confirmation, only finish its native predecessor.
            return self._duplex_audio_accepting(guest_prefix=True)
        return self._owned_physical_safety_prefix() is not None or self._interaction_audio_accepting()

    def _owned_physical_safety_prefix(self):
        if (self.hardware_mode != "physical" or not self._native_duplex_ready()
                or self.active_session_id in getattr(self, "_audio_collection_leases", {})):
            return None
        candidate = getattr(self.application, "physical_safety_prefix", None)
        return candidate(self.active_session_id) if callable(candidate) else None

    def _native_duplex_ready(self) -> bool:
        frontend = getattr(self, "native_echo", None)
        if frontend is None:
            return False
        if getattr(frontend, "ready", False):
            return True
        successor = getattr(self, "_capture_successors", {}).get(self.active_session_id)
        token = self._headless_capture_token()
        # Only the already-admitted utterance survives the cancellation tail.
        return bool(getattr(frontend, "continuation_ready", False) and successor and len(successor) == 3
                    and successor[2][0] is token[0] and successor[2][1:] == token[1:]
                    and successor[1].current())

    def _duplex_audio_accepting(self, *, guest_prefix=False) -> bool:
        """Logical voice admission; each capture transport also protects echo."""
        session = self.application.sessions.get(self.active_session_id)
        state = self.application.canonical_runtime.sessions.get(self.active_session_id)
        if (session is None or state is None or not state.audio_open or state.handset != "up"
                or getattr(self, "_capture_hid_fault", None) is not None
                or self._physical_output_faulted() or state.interaction_idle
                or (getattr(session, "current_node", None) not in HEADLESS_AUDIO_NODES
                    and not self._menu_tour_continuation_owner())):
            return False
        if state.mode == "game_active":
            return self.application._game_capture_scope(self.active_session_id) is not None
        if state.mode == 'exhibition_age_hint':
            return False
        if (state.mode in {"exhibition_name_capture", "exhibition_age_selection"}
                and state.active_audio_id in {"NAME_BUTTON_HINT", "NAME_CONFIRMATION", "AGE_CLARIFY", "STT_BUSY", "PHRASE_074", "PHRASE_075"}
                and state.playback_lease):
            if guest_prefix and state.mode == 'exhibition_name_capture' and state.active_audio_id == 'NAME_CONFIRMATION':
                return bool(self.hardware_mode == "physical" and self._native_duplex_ready()
                            and self.application._guest_confirmation_continuation(self.active_session_id, state))
            if state.mode == 'exhibition_age_selection' and state.active_audio_id == 'PHRASE_075':
                return bool(self.hardware_mode == 'physical' and self._native_duplex_ready()
                            and self._age_retry_capture_owner())
            return bool(state.mode == "exhibition_name_capture"
                        and (state.active_audio_id == "NAME_BUTTON_HINT"
                             or (state.active_audio_id == "PHRASE_074"
                                 and state.substate == "exhibition_name_unrecognized"
                                 and state.safety_severity == "none" and not state.pending_name))
                        and self.hardware_mode == "physical" and self._native_duplex_ready())
        return True

    def _menu_tour_continuation_owner(self):
        return (self.application._menu_tour_continuation_owner(self.active_session_id, prefix_only=True)
                if self.hardware_mode == 'physical' and self._native_duplex_ready() else None)

    def _age_retry_capture_owner(self):
        state = self.application.canonical_runtime.sessions.get(self.active_session_id)
        if getattr(state, 'mode', None) != 'exhibition_age_selection':
            return None
        ingress = getattr(self.application.s2s_audio, 'ingress', {}).get(self.active_session_id)
        owner = getattr(ingress, '_canonical_private_owner', None)
        return (owner if owner and getattr(owner, 'lifecycle_current', lambda: False)()
            and getattr(owner, 'capture_current', lambda: False)()
            and self.application._age_retry_capture_current(self.active_session_id,
                getattr(owner, 'age_capture_origin', None)) else None)

    def _interaction_audio_accepting(self) -> bool:
        if self._native_duplex_ready() or self.hardware_mode != "physical":
            return self._duplex_audio_accepting()
        session = self.application.sessions.get(self.active_session_id)
        runtime = getattr(self.application, "canonical_runtime", None)
        state = runtime.sessions.get(self.active_session_id) if runtime is not None else None
        if state is not None and state.mode == "exhibition_name_question":
            return False  # This new early-listen phase requires an echo-protected transport.
        if state is not None and state.mode in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons',
                'exhibition_menu_wave', 'exhibition_age_prompt', 'exhibition_menu_repeat_prompt'}:
            return False  # Early question/tour answers require native echo protection.
        catalogue = self.application._catalogue_voice_scope(self.active_session_id) is not None
        from .scene_menus import SECTION_PCM_MODES
        return bool(
            session is not None
            and getattr(self, "_capture_hid_fault", None) is None
            and not self._physical_output_faulted()
            and (self._native_duplex_ready() or not self._headless_turn_taking_enabled()
                 or (not self._headless_output_owners
                     and time.monotonic() >= self._headless_output_resume_at))
            and bool(state and state.audio_open)
            and not (state.active_audio_id == "NAME_ANSWER" and state.playback_lease)
            # A section cue is output, never an answer to its own invitation.
            and not (state.active_audio_id in SECTION_PCM_MODES and state.playback_lease)
            and not (state.mode in {"root_menu", "menu_ready"}
                     and self.application._active_audio.get(self.active_session_id))
            and not getattr(state, "interaction_idle", False)
            # Canonical reserves this owned lease before private synthesis starts.
            # An obsolete application playback record cannot close a fresh listener.
            and not (state.mode in {"exhibition_name_capture", "exhibition_age_selection"}
                     and state.active_audio_id in {"NAME_BUTTON_HINT", "NAME_CONFIRMATION", "AGE_CLARIFY", "STT_BUSY", "PHRASE_074", "PHRASE_075"}
                     and state.playback_lease)
            and not (state.mode in {"bear_dialogue", "support_intake"}
                     and state.active_audio_id == "DIALOGUE_RECOVERY" and state.playback_lease)
            and not (state.mode == "bear_dialogue" and state.active_audio_id in {"ACTIVITY_UNAVAILABLE", "INITIATIVE_OFFER"}
                     and state.playback_lease)
            and getattr(session, "current_node", None) in HEADLESS_AUDIO_NODES
            and (getattr(session, "current_node", None) not in {"fixed_story_menu","game_menu","personal_story_theme","schedule_weather","support_menu"}
                 or catalogue
                 or (not self.application._active_audio.get(self.active_session_id)
                     and (getattr(state,"scene_menu_phase",None) == "repeat_listen"
                          or (getattr(state,"mode",None) in {"personal_story_theme","schedule_weather","game_menu","support_menu"}
                              and getattr(state,"scene_menu_phase",None)=="ready"
                              and bool(getattr(state,"scene_menu_descriptor",{}).get("items"))))))
            and (getattr(session, "current_node", None) != "game_active"
                 or (getattr(state, "game_audio_stage", None) == "playing"
                     and not self.application._active_audio.get(self.active_session_id)))
            and not (getattr(session, "current_node", None) == "personal_welcome_listen"
                     and (self.application._active_audio.get(self.active_session_id)
                          or getattr(state, "audio_status", None) == "failed"))
        )

    def _queued_press_guard(self, kind: str, payload: dict, sid: str | None = None):
        """Bind a queued press to what was visible before asynchronous output."""
        is_press = (kind == "button" or (kind == "simulator_action"
                    and payload.get("action") == "button" and payload.get("press", "press") == "press"))
        if not is_press:
            return lambda: True  # Releases still clean the gesture admitted before navigation.
        if sid is not None and not isinstance(sid, str):
            return lambda: False
        sid = sid or self.active_session_id
        state = self.application.canonical_runtime.sessions.get(sid)
        epoch = self.application._session_epochs.get(sid, 0)
        def scene(current):
            engine = getattr(current, "game_engine_state", None)
            return (getattr(current, "mode", None), getattr(current, "_navigation_epoch", 0),
                    getattr(current, "scene_menu_generation", None),
                    getattr(current, "scene_menu_descriptor", None),
                    getattr(engine, "run_id", None), getattr(engine, "round_generation", None))
        import copy
        admitted = copy.deepcopy(scene(state))
        consumed = False
        initial_replaced = False
        def current():
            nonlocal initial_replaced
            if state is None and self.application.canonical_runtime.sessions.get(sid) is not None:
                initial_replaced = True
            return consumed or (not initial_replaced and self.application.canonical_runtime.sessions.get(sid) is state
                and self.application._session_epochs.get(sid, 0) == epoch and scene(state) == admitted)
        def admit():
            nonlocal consumed, state, admitted
            candidate = self.application.canonical_runtime.sessions.get(sid)
            # handle() materializes idle synchronously before tracking this first UART edge.
            # Only admission may bind it; a replacement already seen by the queue stays stale.
            if (state is None and not initial_replaced and candidate is not None
                    and self.application._session_epochs.get(sid, 0) == epoch
                    and candidate.mode == candidate.substate == "idle" and candidate.state_version == 0
                    and scene(candidate) == ("idle", 0, 0, {}, None, None)
                    and candidate.handset == "down" and candidate.profile_status == "anonymous"
                    and candidate.profile_ref is None and candidate.identity_request_id is None
                    and candidate.active_audio_id is None and candidate.playback_lease is None
                    and not candidate.accepted_buttons_down and not hasattr(candidate, '_button_gesture_owners')
                    and set(candidate.last_sequence_by_source) == {"uart_pty"}):
                state = candidate
                admitted = copy.deepcopy(scene(candidate))
            if state is None:
                return False
            if not current():
                return False
            consumed = True  # Canonical accepted this edge; its own transition may now change the scene.
            return True
        current.admit = admit
        return current

    def _preparing_story_cancel(self, kind: str, payload: dict, sid: str | None = None) -> bool:
        if (payload.get('button_id') != 7 or (kind != 'button' and not (
                kind == 'simulator_action' and payload.get('action') == 'button'
                and payload.get('press', 'press') == 'press'))):
            return False
        if sid is not None and not isinstance(sid, str):
            return False
        state = self.application.canonical_runtime.sessions.get(sid or self.active_session_id)
        return bool(state and state.mode in {'personal_story_generating', 'personal_story_validating'})

    def _audio_owner_guard(self, sid: str, *, physical: bool = False):
        record = self.application.sessions.get(sid)
        # A callback/upload admitted while the handset was down must not
        # become owned by the next lift of this same mutable session record.
        state = self.application.canonical_runtime.sessions.get(sid)
        interaction_open = bool(state and state.audio_open)
        handset_up = bool(record and record.handset_up)
        epoch = self.application._session_epochs.get(sid, 0)
        hid_generation = getattr(self, "_hid_generation", 0)
        capture_generation = getattr(self, "_capture_generation", 0)
        lighting_generation = getattr(self, "_lighting_fault_generation", 0)

        def current():
            return (self.application.sessions.get(sid) is record
                    and bool(getattr(self.application.canonical_runtime.sessions.get(sid), "audio_open", False)) == interaction_open
                    and (not physical or bool(record and record.handset_up) == handset_up)
                    and self.application._session_epochs.get(sid, 0) == epoch
                    and (not physical or (
                        self.active_session_id == sid
                        and getattr(self, "_hid_generation", 0) == hid_generation
                        and getattr(self, "_capture_generation", 0) == capture_generation
                        and getattr(self, "_capture_hid_fault", None) is None
                        and getattr(self, "_lighting_fault_generation", 0) == lighting_generation
                        and self._guardian_admission_permitted() and not self._physical_output_faulted()
                        and getattr(self.application.canonical_runtime.sessions.get(sid), "handset", None) == "up"
                        and bool(record and record.handset_up))))
        # Keep lifecycle authority separate: stale consent must not hide urgent speech.
        scope = getattr(self.application, "_initiative_capture_scope", lambda _sid: None)
        current.initiative_scope = scope(sid)
        current.lifecycle_current = current
        if getattr(state, 'mode', None) == 'game_active':
            game_capture_scope = self.application._game_capture_scope(sid)
            current.game_voice_scope = self.application._game_voice_scope(sid)
            current.game_capture_current = lambda: (game_capture_scope is not None and current()
                and self.application._game_capture_scope(sid) == game_capture_scope)
        return current

    def _headless_frame_owner(self):
        # Called in the capture callback, before scheduling on the event loop.
        sid = self.active_session_id
        prefix = self._owned_physical_safety_prefix()
        if prefix is not None:
            def same_prefix():
                return self.active_session_id == sid and self._owned_physical_safety_prefix() is prefix
            same_prefix.lifecycle_current = prefix.lifecycle_current
            same_prefix.capture_token = self._headless_capture_token()
            same_prefix.capture_current = prefix.capture_current
            return sid, self._audio_capture_guard(sid, same_prefix)
        continuation = self._menu_tour_continuation_owner()
        if continuation is not None:
            return sid, self._audio_capture_guard(sid, continuation)
        owner_current = self._audio_owner_guard(sid, physical=True)
        output_epoch = getattr(self, "_headless_output_epoch", 0)
        accepting = self._headless_audio_accepting()
        turn_taking = self._headless_turn_taking_enabled() and not self._native_duplex_ready()
        record = self.application.sessions.get(sid)
        capture_token = self._headless_capture_token()
        capture_scope = (sid, self.application._session_epochs.get(sid, 0), getattr(self, '_capture_generation', 0))
        baseline = getattr(self, '_headless_capture_baseline', None)
        if baseline is None or baseline[0] != capture_scope:
            self._headless_capture_baseline = (capture_scope, capture_token)
        node = getattr(record, "current_node", None)
        runtime = getattr(self.application, "canonical_runtime", None)
        state = runtime.sessions.get(sid) if runtime is not None else None
        version = getattr(state, "state_version", None)
        lease = self.application._active_audio.get(sid)
        name_mode = getattr(state, 'mode', None)
        name_content = (getattr(state, 'active_audio_id', None)
            if state is not None and self.hardware_mode == 'physical' and self._native_duplex_ready()
            and ((name_mode == 'exhibition_name_question' and state.active_audio_id == 'PHRASE_099')
                 or (name_mode == 'exhibition_name_capture' and state.active_audio_id in {'NAME_BUTTON_HINT','PHRASE_074'}))
            and state.playback_lease and not state.pending_name else None)
        name_lease = getattr(state, 'playback_lease', None)
        profile_generation = self.application._profile_context_generations.get(sid, 0)
        root_origin = ((version, name_mode, state.active_audio_id, state.playback_lease, id(lease),
                        self.application._session_epochs.get(sid, 0), profile_generation,
                        getattr(state, '_navigation_epoch', 0))
            if state is not None and self.hardware_mode == 'physical' and self._native_duplex_ready()
            and name_mode in {'root_menu', 'menu_ready'} and state.active_audio_id in {'PHRASE_008', 'SECTION_ROOT'}
            and state.playback_lease and lease is not None else None)
        age_ingress = getattr(self.application.s2s_audio, 'ingress', {}).get(sid)
        age_origin = ((age_ingress, age_ingress.speech_confirmations, version)
            if name_mode == 'exhibition_age_selection' and age_ingress is not None
            and state.active_audio_id is None else None)
        if name_mode == 'exhibition_age_selection' and age_ingress is not None:
            prefix_owner = getattr(age_ingress, '_canonical_private_owner', None)
            prefix_origin = getattr(prefix_owner, 'age_capture_origin', None)
            if self.application._age_retry_capture_current(sid, prefix_origin):
                age_origin = prefix_origin
            elif state.active_audio_id in {'PHRASE_075', 'AGE_CLARIFY'}:
                candidate = (age_ingress, age_ingress.speech_confirmations, version)
                if self.application._age_retry_capture_current(sid, candidate):
                    age_origin = candidate
        catalogue_scope = self.application._catalogue_voice_scope(sid)
        menu_tour_scope = (self.application._menu_tour_capture_scope(sid)
            if self.hardware_mode == 'physical' and self._native_duplex_ready() else None)
        question_scope = (self.application._onboarding_question_capture_scope(sid)
            if self.hardware_mode == 'physical' and self._native_duplex_ready() else None)
        initiative_scope = owner_current.initiative_scope
        private_phase = (node in {"personal_welcome_listen","fixed_story_menu","game_menu","personal_story_theme","schedule_weather","support_menu",
                                  "exhibition_name_question", "exhibition_name_capture", "exhibition_age_selection", "root_menu", "menu_ready",
                                  "personal_story_generating", "personal_story_validating",
                                  "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons", "exhibition_menu_wave",
                                  "exhibition_age_prompt", "exhibition_menu_repeat_prompt"}
                         or bool(lease and lease.get("content_id") == "PERSONAL_WELCOME"))
        game_phase = node == "game_active"
        game_scope = self.application._game_voice_scope(sid) if game_phase else None
        def story_scope(current):
            mode = getattr(current, "mode", None)
            phase = ("playing" if mode in {"fixed_story_playing", "story_speech_analysis", "personal_story_playing"}
                     else "paused" if mode == "story_paused" else None)
            return ((id(current), current.active_story_id, current.playback_lease, phase)
                    if phase else None)
        story_owner = story_scope(state)
        frame_scope = (output_epoch, node, version, id(lease), game_scope, story_owner, catalogue_scope)
        if name_content is not None:
            name_scope = (version, name_lease)
            frame_scope = ('name_capture', id(state), profile_generation, *name_scope)
        elif age_origin is not None:
            frame_scope = ('age_capture', id(state), profile_generation,
                           id(age_origin[0]), *age_origin[1:])
        successors = getattr(self, "_capture_successors", None)
        if successors is None:
            self._capture_successors = successors = {}

        def capture_current():
            token = self._headless_capture_token()
            return token[0] is capture_token[0] and token[1:] == capture_token[1:]
        def name_capture_current():
            current = runtime.sessions.get(sid) if runtime is not None else None
            if (name_content is None or not accepting or not owner_current() or not capture_current()
                    or current is not state or state.pending_name or state.safety_severity != 'none'
                    or self.application._profile_context_generations.get(sid, 0) != profile_generation
                    or not self._native_duplex_ready() or not self._headless_audio_accepting()):
                return False
            # Canonical leases survive synthesis registration. Only these accepted
            # natural completions may carry the same answer into its listener.
            if (state.state_version == version and state.mode == name_mode
                    and state.active_audio_id == name_content and state.playback_lease == name_lease):
                return True
            if name_content == 'PHRASE_074':
                return (state.mode == 'exhibition_name_capture'
                        and getattr(state, '_name_retry_completed', None) == (version, name_lease, version + 1)
                        and state.state_version == version + 1 and state.substate == 'exhibition_name_retry_ready'
                        and state.active_audio_id is None and state.playback_lease is None
                        and self.application._active_audio.get(sid) is None)
            hint_version, hint_lease = version, name_lease
            if name_content == 'PHRASE_099':
                return (state.mode == 'exhibition_name_capture'
                        and getattr(state, '_name_question_completed', None) == (version, name_lease, version + 1, None)
                        and state.state_version == version + 1
                        and state.active_audio_id is None and state.playback_lease is None
                        and self.application._active_audio.get(sid) is None)
            if state.mode != 'exhibition_name_capture':
                return False
            if state.state_version == hint_version:
                return state.active_audio_id == 'NAME_BUTTON_HINT' and state.playback_lease == hint_lease
            return (getattr(state, '_name_hint_completed', None) == (hint_version, hint_lease, hint_version + 1)
                    and state.state_version == hint_version + 1 and state.substate == 'exhibition_name_hint_finished'
                    and state.active_audio_id is None and state.playback_lease is None
                    and self.application._active_audio.get(sid) is None)
        def root_capture_current():
            return bool(accepting and owner_current() and capture_current()
                and self._native_duplex_ready() and self._headless_audio_accepting()
                and self.application._root_menu_capture_current(sid, state, root_origin))
        def menu_tour_capture_current():
            return bool(menu_tour_scope is not None and accepting and owner_current() and capture_current()
                and self._native_duplex_ready()
                and self.application._menu_tour_capture_current(sid, (state, menu_tour_scope)))
        def question_capture_current():
            return bool(question_scope is not None and accepting and owner_current() and capture_current()
                and self._native_duplex_ready()
                and self.application._onboarding_question_capture_current(sid, (state, question_scope)))
        def age_retry_capture_current():
            current = runtime.sessions.get(sid) if runtime is not None else None
            return bool(age_origin is not None and current is state
                and accepting and owner_current() and capture_current()
                and self.application._profile_context_generations.get(sid, 0) == profile_generation
                and self._native_duplex_ready()
                and self.application._age_retry_capture_current(sid, age_origin))
        def submitted_age_current():
            # Only for the exact retry owner validated below. Endpointing
            # releases the PCM slot before recognition finishes, so another
            # frame is not admissible even though this answer is still owned.
            ingress, start_count, _ = age_origin
            return bool(self.hardware_mode == 'physical' and self._headless_io_ready()
                and state.active_audio_id == 'PHRASE_075' and state.playback_lease
                and record.current_node == 'exhibition_age_selection'
                and state.audio_open and not state.interaction_idle
                and not ingress.active and ingress.speech_confirmations == start_count + 1
                and getattr(ingress, '_canonical_private_owner', None) is None)
        chat_navigation = getattr(state, "_navigation_epoch", 0)
        prompt_reference = getattr(state, "_native_chat_public_prompt", None)
        # A known-name starter is rendered privately. The exact dispatched
        # text may be used for local echo comparison only under the same owner;
        # do not publish it through the public cue or widen the reply classifier.
        spoken_receipt = getattr(getattr(state, 'dialogue_memory', None), 'pending_spoken_prompt', None)
        prompt_owner = None
        if (spoken_receipt and lease is not None
                and (spoken_receipt.response_id, spoken_receipt.playback_lease, spoken_receipt.playback_id)
                    == (lease.get('content_id'), lease.get('playback_lease'), lease.get('playback_id'))
                and spoken_receipt.owner == self.application._chat_prompt_owner(sid, state)):
            prompt_owner = spoken_receipt.owner
            prompt_reference = (spoken_receipt.response_id, spoken_receipt.playback_lease, spoken_receipt.text)
        chat_prompt = (prompt_reference if prompt_reference
            and prompt_reference[:2] == (getattr(state, "active_audio_id", None), name_lease)
            and lease is not None and lease.get("playback_lease") == name_lease else None)
        originated_chat = bool(state is not None and node == "bear_dialogue"
            and state.mode == "bear_dialogue" and state.support_conversation_choice is None)
        def dialogue_safety_visit_current():
            # This protects an already-admitted decoder result, not speech
            # in a new scene. Leaving the menu doesn't change the physical
            # visit, while a hook/profile/device/AEC change always does.
            return bool(originated_chat and accepting and self.hardware_mode == "physical"
                and self.application.canonical_runtime is runtime
                and owner_current() and capture_current() and runtime.sessions.get(sid) is state
                and state.audio_open and state.handset == "up" and not state.interaction_idle
                and state.mode not in {"idle", "session_closed", "soft_end", "safety_stop"}
                and self.application._profile_context_generations.get(sid, 0) == profile_generation)
        def dialogue_native_current():
            # By contrast, ordinary chat owns exactly this scene/consent,
            # and only post-AEC native ingress may enter the new floor.
            return bool(dialogue_safety_visit_current()
                and getattr(getattr(self, "native_echo", None), "ready", False)
                and state.mode == "bear_dialogue"
                and getattr(state, "_navigation_epoch", 0) == chat_navigation
                and state.safety_severity == "none" and state.support_conversation_choice is None
                and not state.pending_initiative and not state.pending_game_offer)
        def dialogue_finished_prompt():
            return (chat_prompt[2] if chat_prompt is not None and dialogue_native_current()
                and (prompt_owner is None or prompt_owner == self.application._chat_prompt_owner(sid, state))
                and state.active_audio_id is None and state.playback_lease is None
                and self.application._active_audio.get(sid) is None
                and getattr(state, "_native_chat_natural_terminal", None)
                    == (chat_prompt[0], chat_prompt[1], state.state_version)
                else None)
        def ordinary_phase_current():
            current = runtime.sessions.get(sid) if runtime is not None else None
            age_retry_current = age_retry_capture_current()
            return (accepting and owner_current() and (self._headless_audio_accepting() or menu_tour_capture_current()
                    or (age_retry_current and submitted_age_current()))
                    and (not turn_taking or getattr(self, "_headless_output_epoch", 0) == output_epoch)
                    and (catalogue_scope is None or self.application._catalogue_voice_scope(sid) == catalogue_scope)
                    and (story_owner is None or story_scope(current) == story_owner)
                    and (not private_phase or catalogue_scope is not None or name_capture_current() or root_capture_current()
                        or menu_tour_capture_current() or question_capture_current() or age_retry_current or (name_content is None and
                        getattr(record, "current_node", None) == node
                        and getattr(current, "state_version", None) == version
                        and self.application._active_audio.get(sid) is lease))
                    and (not game_phase or (game_scope is not None
                        and self.application._game_voice_scope(sid) == game_scope)))
        def phase_current():
            if not capture_current():
                return False
            successor = successors.get(sid)
            return (bool(game_phase and accepting and game_capture_current() and self._native_duplex_ready()
                         and self._headless_audio_accepting())
                or ordinary_phase_current() or bool(accepting and owner_current() and successor
                and successor[0] == frame_scope and successor[1].current()))
        def game_capture_current():
            return bool(capture_current() and getattr(owner_current, 'game_capture_current', lambda: False)())
        def accept_interruption(ticket):
            successors[sid] = (frame_scope, ticket, capture_token)
        def release_interruption():
            successor = successors.get(sid)
            if successor and successor[0] == frame_scope:
                successors.pop(sid, None)
        phase_current.accept_interruption = accept_interruption
        phase_current.release_interruption = release_interruption
        # Distinguish a closed listening phase from a revoked physical owner.
        phase_current.lifecycle_current = owner_current
        phase_current.initiative_scope = initiative_scope
        phase_current.capture_token = capture_token
        phase_current.capture_current = capture_current
        phase_current.name_capture_current = name_capture_current
        if (state is not None and name_mode == 'exhibition_name_capture'
                and accepting and self.hardware_mode == 'physical' and self._native_duplex_ready()
                and not state.pending_name and state.safety_severity == 'none'):
            # Opaque capture witness, not permission to recognize or commit a name.
            # Only the native PCM worker may use it to identify digital-zero padding.
            phase_current.native_name_padding_origin = (state, version)
        phase_current.root_capture_current = root_capture_current
        phase_current.question_capture_current = question_capture_current
        if (name_mode in {'exhibition_menu_repeat_prompt', 'exhibition_menu_repeat_listen'}
                and accepting and self.hardware_mode == 'physical' and self._native_duplex_ready()):
            # An opaque equality marker only. This is not permission to
            # begin a capture or dispatch an utterance.
            phase_current.repeat_menu_capture = (
                id(runtime), id(record), getattr(self, '_hid_generation', 0), capture_scope,
                getattr(self, '_lighting_fault_generation', 0), id(capture_token[0]), *capture_token[1:])
        phase_current.menu_tour_capture_current = menu_tour_capture_current
        phase_current.age_retry_current = age_retry_capture_current
        phase_current.dialogue_native_current = dialogue_native_current
        phase_current.dialogue_safety_visit_current = dialogue_safety_visit_current
        phase_current.dialogue_finished_prompt = dialogue_finished_prompt
        if menu_tour_scope is not None:
            phase_current.menu_tour_capture_origin = (state, menu_tour_scope)
        if game_phase:
            phase_current.game_voice_scope = game_scope
            phase_current.game_capture_current = game_capture_current
        if age_origin is not None:
            phase_current.age_capture_origin = age_origin
        if catalogue_scope is not None:
            import copy
            phase_current.catalogue_descriptor = copy.deepcopy(state.scene_menu_descriptor)
        return sid, self._audio_capture_guard(sid, phase_current)

    def _audio_capture_guard(self, sid, original, *, collection=None):
        epochs = self.__dict__.setdefault('_audio_collection_epochs', {})
        leases = self.__dict__.setdefault('_audio_collection_leases', {})
        epoch = epochs.get(sid, 0)
        admitted = collection is not None or sid not in leases
        def current():
            return original() and (collection is not None or (admitted and epochs.get(sid, 0) == epoch))
        current.lifecycle_current = getattr(original, 'lifecycle_current', original)
        current.initiative_scope = getattr(original, 'initiative_scope', None)
        for name in ('accept_interruption', 'release_interruption', 'catalogue_descriptor', 'capture_token', 'capture_current', 'name_capture_current', 'native_name_padding_origin', 'root_capture_current', 'question_capture_current', 'repeat_menu_capture', 'menu_tour_capture_current', 'menu_tour_capture_origin', 'age_capture_origin', 'age_retry_current', 'game_voice_scope', 'game_capture_current', 'dialogue_native_current', 'dialogue_safety_visit_current', 'dialogue_finished_prompt'):
            if hasattr(original, name):
                setattr(current, name, getattr(original, name))
        game_current = getattr(original, 'game_capture_current', None)
        if callable(game_current):
            current.game_capture_current = lambda: (game_current() and epochs.get(sid, 0) == epoch
                and (collection is not None or admitted))
        current.collection_epoch = epoch
        current.collection_owner = collection
        return current

    def _headless_capture_token(self):
        frontend = getattr(self, 'native_echo', None)
        diagnostics = getattr(frontend, 'diagnostics', None)
        resets = diagnostics().get('resets', 0) if callable(diagnostics) else 0
        return frontend, resets, self._headless_audio_dropped

    def _release_audio_collection(self, sid, owned, *, abort=False):
        leases = self.__dict__.setdefault('_audio_collection_leases', {})
        if owned is None or leases.get(sid) is not owned:
            return
        leases.pop(sid, None)
        pipeline = getattr(getattr(self, 'application', None), 's2s_audio', None)
        ingress = getattr(pipeline, 'ingress', {}).get(sid)
        if abort and ingress is not None and ingress is owned['ingress']:
            ingress.reset()

    def _enqueue_headless_audio_frame(self, values: Any, owner=None) -> None:
        queue = self._headless_audio_queue
        if queue is None or not self._headless_audio_accepting():
            self._headless_capture_gap(owner)
            self._headless_quiet_gap()
            return
        sid, guard = owner if owner is not None else self._headless_frame_owner()
        if not guard():
            self._headless_capture_gap((sid, guard))
            self._headless_quiet_gap()
            return
        try:
            queue.put_nowait((values, sid, guard))
        except asyncio.QueueFull:
            self._headless_audio_dropped += 1

    def _headless_capture_gap(self, frame_owner):
        if frame_owner is not None and frame_owner[0] == self.active_session_id:
            owner = getattr(self.application, '_engagement_owners', {}).get(frame_owner[0], {})
            wait = owner.get('name_wait')
            if wait and wait['stage'] == -1:
                wait.pop('quiet_pcm', None)
        if (frame_owner is None or frame_owner[0] != self.active_session_id
                or frame_owner[0] in self._audio_collection_leases):
            return
        owner = self._age_retry_capture_owner()
        same_age = (owner is not None and getattr(frame_owner[1], 'age_capture_origin', None)
                    == getattr(owner, 'age_capture_origin', None))
        same_game = getattr(frame_owner[1], 'game_capture_current', lambda: False)()
        if same_age or same_game:
            # One real gated frame revokes the whole attempt, just like queue
            # loss; the existing worker then discards through measured quiet.
            self._headless_audio_dropped = min(2**63 - 1, self._headless_audio_dropped + 1)

    @staticmethod
    def _headless_frame_failed(result):
        return isinstance(result, dict) and (isinstance(result.get('error'), dict)
            or result.get('reason') in {'stale_session_generation', 'audio_capture_busy',
                'profile_replacing', 'stale_profile_context', 'interaction_idle_button_required',
                'audio_session_required', 'audio_unavailable', 'late_or_duplicate_audio',
                'audio_not_listening', 'runtime_unavailable'})

    def _name_quiet_frame(self, sid, wait, result, values, guard, pending):
        # Account for VAD-consumed frames only. Never copy or retain PCM/ASR.
        app = self.application
        if (self.hardware_mode != 'physical' or not wait or wait['stage'] != -1
                or app._engagement_owners.get(sid, {}).get('name_wait') is not wait):
            return
        pipeline = getattr(app.s2s_audio, 'ingress', {}).get(sid)
        if (not guard() or not isinstance(result, dict) or result.get('reason') != 'collecting'
                or pipeline is None or pipeline.active or getattr(pipeline, '_dialogue_cut', False)
                or sid in getattr(app.s2s_audio, '_background_queued', {})
                or self._headless_audio_status.get('state') != 'active'):
            wait.pop('quiet_pcm', None)
            return
        # Silero consumes blocks of 512, even if the driver delivers smaller
        # packets. A partial buffer must never count as a whole quiet block.
        consumed = pending + len(values) - len(getattr(pipeline, '_vad_pending', ()))
        if consumed <= 0 or consumed % 512:
            return
        now = app.monotonic_now()
        previous, samples, token, epoch = wait.get('quiet_pcm', (0., 0, None, None))
        capture = self._headless_capture_token()
        collection = self._audio_collection_epochs.get(sid, 0)
        if (now - previous > .5 or not token or token[0] is not capture[0]
                or token[1:] != capture[1:] or epoch != collection):
            samples = 0
        wait['quiet_pcm'] = (now, min(5 * self.settings.audio_sample_rate, samples + consumed),
                             capture, collection)

    def _headless_quiet_gap(self):
        state = getattr(self, '_headless_capture_state', None)
        if state is not None and state['hold']:
            state.update(quiet=0, pending=[])

    async def _headless_audio_worker(self) -> None:
        queue = self._headless_audio_queue
        if queue is None:
            return
        while True:
            item = await queue.get()
            if item is None:
                return
            values, sid, guard = item
            if not guard() or not self._headless_audio_accepting():
                self._headless_capture_gap((sid, guard))
                self._headless_quiet_gap()
                continue
            dispatching = self._headless_dispatching = (queue, sid)
            try:
                async with self._audio_ingress_locks.setdefault(sid, asyncio.Lock()):
                    # Finished uploads own their buffer and the shared VAD.
                    if sid in self._audio_collection_leases or not guard():
                        self._headless_capture_gap((sid, guard))
                        self._headless_quiet_gap()
                        continue
                    token = getattr(guard, 'capture_token', self._headless_capture_token())
                    scope = (sid, self.application._session_epochs.get(sid, 0), getattr(self, '_capture_generation', 0))
                    state = self._headless_capture_state
                    if state is None or state['scope'] != scope:
                        baseline = self._headless_capture_baseline
                        state = self._headless_capture_state = {
                            'scope': scope, 'token': baseline[1] if baseline and baseline[0] == scope else token,
                            'hold': False, 'quiet': 0, 'pending': [], 'collection_epoch': None}
                    changed = state['token'][0] is not token[0] or state['token'][1:] != token[1:]
                    pipeline = self.application.s2s_audio
                    ingress = pipeline.ingress.get(sid)
                    if changed:
                        if ingress is not None:
                            ingress.reset()
                        successor = self._capture_successors.get(sid)
                        if successor and (len(successor) != 3 or successor[2][0] is not token[0]
                                          or successor[2][1:] != token[1:]):
                            self._capture_successors.pop(sid, None)
                        state.update(token=token, hold=True, quiet=0, pending=[])
                        self._headless_capture_discontinuities = min(2**63 - 1, self._headless_capture_discontinuities + 1)
                    collection_epoch = self._audio_collection_epochs.get(sid, 0)
                    if state['collection_epoch'] != collection_epoch:
                        state.update(collection_epoch=collection_epoch, quiet=0, pending=[])
                    if state['hold']:
                        self._headless_quarantined_frames = min(2**63 - 1, self._headless_quarantined_frames + 1)
                        from .s2s import AudioIngressPipeline
                        if ingress is None:
                            ingress = pipeline.ingress.setdefault(sid, AudioIngressPipeline(pipeline.vad, pipeline.config))
                        try:
                            frame = np.asarray(values, dtype=np.float32).reshape(-1)
                        except Exception:
                            state.update(quiet=0, pending=[])
                            raise
                        if (not 0 < frame.size <= 512 or not np.isfinite(frame).all()
                                or np.max(np.abs(frame)) > 1):
                            state.update(quiet=0, pending=[])
                            continue
                        state['pending'].extend(float(value) for value in frame)
                        if len(state['pending']) >= 512:
                            window = tuple(state['pending'][:512])
                            del state['pending'][:512]
                            acquire = getattr(ingress.vad, 'acquire_capture', None)
                            try:
                                if callable(acquire):
                                    acquire(ingress._vad_capture_owner)
                                probability = ingress.vad.speech_probability(window, pipeline.config.sample_rate)
                            except Exception:
                                state.update(quiet=0, pending=[])
                                raise
                            quiet = (isinstance(probability, (int, float)) and math.isfinite(probability)
                                     and 0 <= probability < pipeline.config.vad_continue_threshold)
                            state['quiet'] = state['quiet'] + 512 if quiet else 0
                            if state['quiet'] * 1000 >= pipeline.config.vad_silence_ms * pipeline.config.sample_rate:
                                ingress.reset()
                                state.update(hold=False, quiet=0, pending=[])
                        continue  # Discard the whole interrupted utterance and its quiet boundary.
                name_wait = getattr(self.application, '_engagement_owners', {}).get(sid, {}).get('name_wait')
                if name_wait and name_wait['stage'] == -1:
                    pending = len(getattr(ingress, '_vad_pending', ()))
                # Stamp transport provenance in the protected worker (not
                # on arbitrary direct/API calls or by guessing block size).
                guard.headless_worker_pcm = True
                result = await self.inject_pcm(
                    tuple(float(value) for value in np.asarray(values, dtype=np.float32).reshape(-1)),
                    self.settings.audio_sample_rate,
                    sid,
                    flush_silence=False,
                    wait_for_turn=False,
                    _ingress_guard=guard,
                )
                if name_wait and name_wait['stage'] == -1:
                    self._name_quiet_frame(sid, name_wait, result, values, guard, pending)
                if self._headless_frame_failed(result):
                    self._headless_capture_gap((sid, guard))
                    self._headless_quiet_gap()
                elif (self._pending_listening is not None and isinstance(result, dict)
                      and result.get("reason") == "collecting"):
                    await self._resume_listening_light(sid, guard)
                if isinstance(result, dict) and isinstance(result.get("error"), dict):
                    self.errors.append({
                        "at": time.time(),
                        "stage": "headless_audio_input",
                        "error_code": result["error"].get("code", "audio_input_failed"),
                    })
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._headless_capture_gap((sid, guard))
                self._headless_quiet_gap()
                self.errors.append({
                    "at": time.time(),
                    "stage": "headless_audio_input",
                    "error_code": "capture_dispatch_failed",
                    "exception_type": type(exc).__name__,
                })
            finally:
                if self._headless_dispatching is dispatching:
                    self._headless_dispatching = None
                pending = self._headless_dialogue_drain
                if (pending is not None and pending[:2] == dispatching
                        and queue.empty() and not pending[2].done()):
                    pending[2].set_result(None)

    def _start_headless_audio_capture(self) -> None:
        capture = getattr(self, "audio_input", None)
        if capture is None or getattr(self, "_headless_audio_task", None) is not None:
            return
        pending_stop = getattr(self, "_capture_stop_task", None)
        if pending_stop is not None and not pending_stop.done():
            raise RuntimeError("audio capture cleanup is still pending")
        if getattr(self, "_usb", None) and not self._prepare_clinical_audio():
            return
        self._capture_stop_task = None
        loop = self._physical_loop or asyncio.get_running_loop()
        self._capture_generation = getattr(self, "_capture_generation", 0) + 1
        self._headless_audio_queue = asyncio.Queue(maxsize=64)
        self._headless_audio_dropped = 0
        self._headless_audio_task = asyncio.create_task(
            self._headless_audio_worker(),
            name="mishka-headless-audio-input",
        )
        try:
            capture.start(loop, self._enqueue_headless_audio_frame, frame_context=self._headless_frame_owner)
            self._headless_audio_status = {
                "state": "active",
                "device": capture.device if getattr(self, "_usb", None) else self.settings.audio_input_device or "default",
                "sample_rate": self.settings.audio_sample_rate,
                "channels": 1,
            }
        except Exception as exc:
            task, self._headless_audio_task = self._headless_audio_task, None
            if task is not None:
                task.cancel()
            self._headless_audio_queue = None
            self._headless_audio_status = {
                "state": "unavailable",
                "error_code": "audio_input_unavailable",
                "exception_type": type(exc).__name__,
            }
            if not self.settings.allow_degraded_hardware:
                raise
            self._startup_diagnostics.append({
                "code": "audio_input_unavailable",
                "component": "audio_input",
            })

    async def _stop_capture_device(self, capture) -> None:
        task = getattr(self, "_capture_stop_task", None)
        if task is not None and getattr(self, "_capture_stop_owner", None) is not capture:
            if not task.done():
                raise RuntimeError("previous audio capture cleanup is still pending")
            task = None
        if task is None:
            task = self._capture_stop_task = asyncio.create_task(
                asyncio.to_thread(capture.stop), name="mishka-capture-stop")
            self._capture_stop_owner = capture
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        timeout = getattr(getattr(self, "settings", None), "audio_cleanup_timeout_s", 1.0)
        await asyncio.wait_for(asyncio.shield(task), timeout=max(.01, min(2.0, timeout)))

    async def _stop_headless_audio_capture(self) -> None:
        self._capture_generation = getattr(self, "_capture_generation", 0) + 1
        capture = getattr(self, "audio_input", None)
        task, self._headless_audio_task = getattr(self, "_headless_audio_task", None), None
        self._headless_audio_queue = None
        try:
            if capture is not None:
                await self._stop_capture_device(capture)
        except Exception:
            self._headless_audio_status = {"state": "unavailable", "error_code": "capture_stop_failed"}
            raise
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if capture is not None:
            self._headless_audio_status = {"state": "stopped"}

    def _hardware_lifecycle_lock(self):
        lock = getattr(self, "_hid_lifecycle_lock", None)
        if lock is None:
            lock = self._hid_lifecycle_lock = asyncio.Lock()
        return lock

    async def start_hardware(self):
        async with self._hardware_lifecycle_lock():
            await self._start_hardware_locked()
        if self.hardware_mode == "physical" and self.background_scheduler:
            self._start_hardware_hotplug_monitor()

    def _guardian_owner_for_open(self):
        gate = getattr(self, "_guardian", None)
        if gate is None:
            return None
        key = gate.owner_key()
        if key is None or getattr(self,"_usb",None) is None:
            raise RuntimeError("guardian maintenance gate closed")
        return key

    def _guardian_revoke_native_owner(self):
        gate=getattr(self,"_guardian",None)
        key=getattr(self,"_guardian_lighting_key",None)
        # One native fault invalidates the previously admitted generation;
        # a later normal rebind needs a fresh host closed/rebind-dark epoch.
        # An old callback cannot revoke a newer guardian permit.
        if getattr(self,"_bench_admission_required",False):
            # Native callback and loop-owned open are serialized. A fault
            # cannot land just before opening the same sampled generation.
            with self._bench_admission_lock:
                self._bench_admission_revision += 1
                self._bench_admission_owner = self._bench_dark_owner = None
                self._bench_dark_receipt_generation = None
                self._bench_hook_stamp = None
                self._raw_standby_arm = None
            raw = self._raw_hid_owner()
            if raw is not None:
                raw.revoke_admission()
        if gate is not None and key is not None and gate.owner_key()==key:
            gate.revoke_local()

    def _guardian_rebind_current(self,key):
        gate=getattr(self,"_guardian",None)
        return gate is None or (key is not None and gate.permits_wire(key,dark=True))

    def _guardian_check_fd(self,role,candidate,fd,key):
        if not self._guardian_rebind_current(key):
            raise OSError("guardian owner revoked")
        self._usb.check_fd(role,candidate,fd)
        if not self._guardian_rebind_current(key):
            raise OSError("guardian owner revoked")

    def _guardian_writer_options(self, key):
        gate = getattr(self, "_guardian", None)
        return {} if gate is None else {"write_permitted": lambda dark: gate.permits_wire(key, dark=dark)}

    def _bench_owner_key(self):
        return (self.input_adapter, self.lighting_output, self._hid_generation,
                self._lighting_fault_generation, getattr(self, "_capture_generation", 0),
                self._bench_admission_revision)

    def _bench_admission_permitted(self):
        if not getattr(self,"_bench_admission_required",False):
            return True
        with self._bench_admission_lock:
            return (not self._closed and self._bench_admission_owner is not None
                    and self._bench_admission_owner == self._bench_owner_key())

    def _bench_hook_released(self):
        task = getattr(self,"_bench_hook_task",None)
        if task is None:
            return True
        if not task.done() or task.cancelled():
            return False
        try:
            return task.result().fd_closed is True
        except Exception:
            return False

    def _bench_current_dark_drain_generation(self):
        current = getattr(self.lighting_output,"current_full_dark_drain_generation",None)
        return current() if callable(current) else None

    def _bench_dark_current(self):
        diag = self._lighting_diagnostics()
        return (self._bench_current_dark_drain_generation() is not None
                and diag.get("wire_targets_known") == len(LIGHTING_ELEMENT_IDS)
                and set(diag.get("wire_state",{})) == {str(i) for i in LIGHTING_ELEMENT_IDS}
                and not any(diag["wire_state"].values()) and diag.get("initial_dark_pending") is False
                and not diag.get("owner_fault_latched") and diag.get("pending_batches") == 0
                and diag.get("in_flight") is False)

    def _bench_clean_context(self):
        # Do not clear/consume an existing alert or unresolved visit. This
        # gate is not a prior-protected-state receipt for an unreachable guest.
        app = self.application
        manager = getattr(self,"_manual_control_owner",None)
        return bool(self._usb and uses_dark_standby() and manager is not None
            and all(s.handset == "down" and not s.interaction_open and s.safety_severity == "none"
                    and not s.support_alert_kind and not s.non_critical_alert_kind
                    for s in app.canonical_runtime.sessions.values())
            and not self.operator.has_active_alerts() and manager.overlay is None and manager.lease is None
            and not manager.busy and not manager.lock.locked()
            and (manager.worker is None or manager.worker.done())
            and (manager.speech_receipt or {}).get("status") not in {"generating","playing"}
            and not app._active_audio and not self._headless_output_owners
            and not app.bounded_s2s.active_tasks and not app.bounded_s2s.active_queues
            and not self._physical_pending_count and not self._physical_pending
            and self._handset_down_timer is None)

    def _bench_clean_before_open(self):
        return self._bench_clean_context() and self._physical_endpoints_ready()

    async def _bench_prepare_dark(self,key,current):
        if (self._bench_dark_owner != key or not self._bench_dark_current()
                or self._bench_dark_receipt_generation != self._bench_current_dark_drain_generation()):
            output = self.lighting_output
            # A newly started/recovered lighting owner already had to drain
            # a real full18 initial frame before endpoints became ready. Reuse
            # that exact untouched receipt once; no gratuitous second burst on
            # a weak CDC. When only HID/audio changed on a previously used
            # lighting owner, do require a new actual full18 host drain.
            if output is self._bench_last_dark_light_output or not self._bench_dark_current():
                output.require_next_dark()
                self.application.led.reset_to_standby(now=self.application.monotonic_now())
                if not await self._settle_clinical_lighting(output):
                    return False
            if (key != self._bench_owner_key() or not current()
                    or not self._bench_dark_current()):
                return False
            generation = self._bench_current_dark_drain_generation()
            with self._bench_admission_lock:
                if key != self._bench_owner_key():
                    return False
                self._bench_dark_owner = key
                self._bench_dark_receipt_generation = generation
                self._bench_last_dark_light_output = output
        return True

    def _raw_hid_owner(self):
        reader = getattr(self,"_raw_hid_reader",None)
        return reader if reader is not None and reader is self.input_adapter else None

    def _raw_hid_current(self):
        reader = self._raw_hid_owner()
        return bool(reader is not None and not self._closed and self._usb is not None
            and self._bench_admission_required and self._guardian is None
            and self._capture_hid_fault is None and self._raw_hid_close_task is None
            and self._raw_hid_confirmed_reader is reader
            and self._usb.live("hid") and reader.transport_current())

    def _raw_hid_start_pending(self):
        reader = self._raw_hid_owner()
        return bool(reader is not None and not self._closed and self._capture_hid_fault is None
            and self._raw_hid_close_task is None and self._usb is not None
            and self._usb.inspect("hid") == reader.native_owner.expected
            and not reader.startup_terminal())

    def _confirm_raw_hid_startup(self):
        reader = self._raw_hid_owner()
        if (reader is None or self._capture_hid_fault is not None
                or self._raw_hid_close_task is not None or not reader.startup_terminal()
                or not reader.transport_current()):
            return False
        try:
            if self._raw_hid_confirmed_reader is not reader:
                self._usb.confirm("hid",reader.native_owner.expected)
                self._raw_hid_confirmed_reader = reader
            return self._raw_hid_current()
        except (OSError,ValueError,RuntimeError):
            return False

    def _raw_standby_common(self):
        # Raw transport is NEVER a substitute for public HID readiness.
        # Private current transport, other actual hardware and no protected work.
        if (not self._raw_hid_current() or not self._bench_clean_context()
                or self._physical_output_faulted() or self._clinical_cleanup_task is not None
                or self._lighting_role_recovery.phase != "idle" or not self._bench_hook_released()):
            return False
        try:
            light = self._lighting_diagnostics()
            return bool(self._usb.live("lighting") and self._clinical_audio_live()
                and self._lighting_status.get("state") == "available"
                and self.lighting_serial is not None and light.get("ready")
                and light.get("output_ready", True) and not light.get("initial_dark_pending")
                and self._headless_audio_status.get("state") == "active")
        except Exception:
            return False

    def _raw_standby_dependencies(self):
        return self._raw_standby_common() and not self._recoverable_hardware_stop()

    async def _settle_raw_initial_stop(self):
        """Close only an already-down, unprotected stop before first raw lift.

        An actual clean initial control baseline is not interrupt proof. It
        permits the already available internal SessionReset only, never
        HandsetPlaced, user/transport readiness or lost-up recovery.
        """
        from .lenovo_raw_owner import ControlBaseline
        reader = self._raw_hid_owner()
        model = self._raw_model_generation()
        if (reader is None or model is None or self._lost_hook is not None
                or not self._recoverable_hardware_stop() or not self._raw_standby_common()
                or self._bench_admission_permitted()):
            return False
        baseline = reader.arm_snapshot()
        if type(baseline) is not ControlBaseline:
            return False
        key = self._bench_owner_key()
        edge = self._handset_physical_edge_serial

        def scope_current():
            return (reader is self._raw_hid_owner() and key == self._bench_owner_key()
                and edge == self._handset_physical_edge_serial and self._lost_hook is None
                and model == self._raw_model_generation() and self._raw_standby_common()
                and reader.arm_snapshot() is baseline and not self._bench_admission_permitted())

        def down_stop_current():
            return scope_current() and self._recoverable_hardware_stop()

        # A replacement raw owner can invalidate the former owner's dark
        # receipt. Renew it through the ordinary full18 host-drain path,
        # without requiring interrupt readiness or using that receipt to admit.
        if (not down_stop_current()
                or not await self._bench_prepare_dark(key,down_stop_current)
                or not down_stop_current() or not self._bench_dark_current()):
            return False
        dark = self._bench_current_dark_drain_generation()

        def initial_guard():
            return (down_stop_current() and self._bench_dark_current()
                and self._bench_current_dark_drain_generation() == dark)

        if not await self._settle_interrupted_visit(missing=False,raw_initial_guard=initial_guard):
            return False
        # SessionReset writes the real dark frame; bind only the actual
        # resulting drain on the same owner, not the pre-reset generation.
        if (not scope_current() or self._recoverable_hardware_stop()
                or not self._bench_dark_current()):
            return False
        output = self.lighting_output
        settled_dark = self._bench_current_dark_drain_generation()
        if settled_dark is None:
            return False
        with self._bench_admission_lock:
            if (key != self._bench_owner_key() or self.lighting_output is not output
                    or self._bench_dark_owner != key or not self._bench_dark_current()
                    or self._bench_current_dark_drain_generation() != settled_dark):
                return False
            self._bench_dark_receipt_generation = settled_dark
            self._bench_last_dark_light_output = output
        return (scope_current() and not self._recoverable_hardware_stop()
            and self._bench_dark_current())

    def _raw_model_generation(self):
        current = self._model_admission_generation
        return current() if current is not None else None

    async def _bench_reconsider_raw(self):
        reader = self._raw_hid_owner()
        if reader is None:
            return False
        if self._bench_admission_permitted():
            return True
        key = self._bench_owner_key()
        generation = self._raw_model_generation()
        if generation is None or not self._raw_standby_dependencies():
            self._raw_standby_arm = None
            return False
        if not await self._bench_prepare_dark(key,self._raw_standby_dependencies):
            self._raw_standby_arm = None
            return False
        if (generation != self._raw_model_generation() or key != self._bench_owner_key()
                or not self._raw_standby_dependencies() or not self._bench_dark_current()):
            self._raw_standby_arm = None
            return False
        from .lenovo_raw_owner import ControlBaseline
        # The adapter's tracker rejects any retrospective control arm after
        # a raw packet/candidate. No new GET_REPORT is made here.
        baseline = reader.arm_snapshot()
        if type(baseline) is ControlBaseline:
            with self._physical_ingress_lock,self._bench_admission_lock:
                if (key != self._bench_owner_key() or self._bench_dark_owner != key
                        or self._physical_pending_count or self._physical_pending):
                    return False
                arm = self._raw_standby_arm
                if (arm is None or arm.owner != key or arm.baseline is not baseline
                        or arm.edge_serial != self._handset_physical_edge_serial
                        or arm.model_generation != generation
                        or arm.dark_generation != self._bench_dark_receipt_generation):
                    self._raw_standby_arm = _RawStandbyArm(key,baseline,
                        self._handset_physical_edge_serial,generation,
                        self._bench_dark_receipt_generation,time.monotonic())
            return False
        # A previous real raw onhook report can qualify transport without
        # replaying an old lift, provided the same tracker reads current
        # clean onhook state and issues a new nonsemantic ticket.
        candidate = reader.raw_onhook_snapshot()
        if candidate is not None:
            self._commit_raw_candidate(reader,self._hid_generation,candidate)
        return self._bench_admission_permitted()

    def _on_raw_candidate(self,reader,generation,candidate):
        # Reader callback carries a private report ticket, not a Linux key.
        loop = self._physical_loop
        if loop is not None and not loop.is_closed():
            try:loop.call_soon_threadsafe(self._commit_raw_candidate,reader,generation,candidate)
            except RuntimeError:pass

    def _commit_raw_candidate(self,reader,generation,candidate):
        from .lenovo_raw_owner import Candidate,Edge
        if (reader is not self._raw_hid_owner() or generation != self._hid_generation
                or type(candidate) is not Candidate):
            return
        def deny():
            reader.consume_candidate(candidate,runtime_guard=False,armed_baseline=None,armed_at=None)
        model = self._raw_model_generation()
        key = self._bench_owner_key()
        arm = self._raw_standby_arm
        first = candidate.kind == "actual_first_lift"
        if (candidate.kind not in {"actual_first_lift","raw_onhook_ready"}
                or model is None or self._bench_admission_permitted() or reader.admitted_raw_current()
                or not self._raw_standby_dependencies() or not self._bench_dark_current()
                or self._bench_dark_owner != key or self._bench_dark_receipt_generation is None
                or self._bench_dark_receipt_generation != self._bench_current_dark_drain_generation()
                or (first and (arm is None or arm.owner != key or arm.baseline is not candidate.baseline
                    or arm.model_generation != model or arm.dark_generation != self._bench_dark_receipt_generation
                    or arm.edge_serial != self._handset_physical_edge_serial
                    or arm.armed_at > candidate.observed_mono))):
            deny()
            return
        payload = None
        # Same lock order as evdev bench admission. No await/callback or
        # fake down event between rightful consume and admission publication.
        with self._physical_ingress_lock,self._bench_admission_lock:
            if (self._closed or reader is not self.input_adapter or key != self._bench_owner_key()
                    or model != self._raw_model_generation() or self._bench_dark_owner != key
                    or self._capture_hid_fault is not None or reader.admitted_raw_current() or self._physical_pending_count
                    or self._physical_pending or self._handset_down_timer is not None
                    or (first and (arm is not self._raw_standby_arm
                        or arm.edge_serial != self._handset_physical_edge_serial))):
                deny()
                return
            edges = reader.consume_candidate(candidate,runtime_guard=True,
                armed_baseline=arm.baseline if first else None,
                armed_at=arm.armed_at if first else None)
            expected = (Edge("SpaceReleased",None,candidate.observed_mono,candidate.sequence),) if first else ()
            diag = _hid_diagnostics(reader)
            if (edges != expected or not reader.admitted_raw_current()
                    or not reader.physical_ready() or not reader.semantic_input_accepted() or diag.get("physical_ready") is not True or diag.get("semantic_input_accepted") is not True):
                return # spent proof never replays
            self._hid_status = {"state":"active","generation":generation,
                "initial_level_sync":diag.get("initial_level_sync"),
                "semantic_input_accepted":True,"physical_ready":True}
            if first:
                self._handset_physical_edge_serial += 1
                self._handset_physical_down_generation = None
                self._physical_sequence += 1
                self._physical_pending_count += 1
                payload = {"type":"SpaceReleased","_source":"physical_hid",
                    "_hid_generation":generation,"_sequence":self._physical_sequence,
                    "_physical_lift_receipt":(_PHYSICAL_LIFT_RECEIPT,self._handset_physical_edge_serial,False)}
            self._bench_hook_stamp = arm.baseline.observed_mono if first else candidate.observed_mono
            self._bench_admission_owner = key
            self._raw_standby_arm = None
            self._startup_state = "ready"
        if payload is not None:
            self._dispatch_physical_payload(self._physical_loop,generation,payload,False)

    async def _retire_raw_hid(self,reader):
        if reader is not self._raw_hid_owner():
            return False
        if self._raw_hid_closing_reader is not reader:
            self._guardian_revoke_native_owner()
            self._capture_hid_fault = self._hid_generation
            self._cancel_pending_physical_inputs()
            self._raw_hid_closing_reader = reader
            self._raw_hid_close_task = asyncio.create_task(asyncio.to_thread(reader.close),
                name="clinical-raw-hid-retirement")
        task = self._raw_hid_close_task
        if task is not None and not task.done():
            await asyncio.wait((task,),timeout=.45)
        # One retained worker/reader, never a new fd behind uncertainty.
        if task is None or not task.done() or task.cancelled():
            return False
        task.exception()  # retrieve terminal worker outcome; native receipt is authoritative
        return reader.native_release_verified() is True

    def _forget_released_raw_hid(self,reader):
        if reader is not self._raw_hid_owner() or not reader.native_release_verified():
            return False
        self.input_adapter = self._raw_hid_reader = None
        self._raw_hid_confirmed_reader = None
        self._raw_hid_close_task = self._raw_hid_closing_reader = None
        return True

    async def _bench_reconsider_admission(self):
        if self._raw_hid_owner() is not None:
            return await self._bench_reconsider_raw()
        if self._bench_admission_permitted():
            return True
        if not self._bench_hook_released() or not self._bench_clean_before_open():
            return False
        key = self._bench_owner_key()
        if not await self._bench_prepare_dark(key,self._bench_clean_before_open):
            return False
        observe = getattr(self.input_adapter,"observe_admission_on_hook",None)
        if not callable(observe):
            return False
        scope = (key,self._handset_physical_edge_serial)
        task = self._bench_hook_task = asyncio.create_task(asyncio.to_thread(observe),
                                                          name="bench-current-hook-observation")
        self._bench_hook_scope = scope
        await asyncio.wait((task,),timeout=.45)  # retain unreturned native worker
        if not self._bench_hook_released():
            return False
        receipt = task.result()
        stamp = receipt.observed_monotonic
        if (receipt.status != "onhook" or type(stamp) not in (int,float)
                or not 0<=time.monotonic()-stamp<=.5 or not self._bench_clean_before_open()
                or not self._bench_dark_current()
                or self._bench_dark_receipt_generation != self._bench_current_dark_drain_generation()):
            return False
        # No await or semantic edge between exact owner/edge recheck and open.
        with self._physical_ingress_lock,self._bench_admission_lock:
            if (scope != (self._bench_owner_key(),self._handset_physical_edge_serial)
                    or self._bench_dark_owner != key or self._physical_pending_count or self._physical_pending):
                return False
            self._bench_hook_stamp = stamp
            self._bench_admission_owner = key
        return True

    def _bench_admission_status(self):
        with self._bench_admission_lock:
            key = self._bench_owner_key()
            opened = not self._closed and self._bench_admission_owner == key
            return {"schema":1,"required":True,"open":opened,
                    "phase":"open" if opened else "awaiting_current_hook_dark_owner",
                    "hid_generation":key[2],"lighting_fault_generation":key[3],"capture_generation":key[4],
                    "hook_sample_mono_us":int(self._bench_hook_stamp*1000000) if opened and self._bench_hook_stamp is not None else None,
                    "dark_host_written":bool(opened and self._bench_dark_owner == key),
                    "firmware_acknowledged":False}

    def _guardian_admission_permitted(self):
        gate = getattr(self, "_guardian", None)
        return ((gate is None or gate.permit_open(getattr(self, "_guardian_lighting_key", None)))
                and self._bench_admission_permitted())

    async def _guardian_receipt_loop(self):
        gate = self._guardian
        while not self._closed:
            # One bounded file read owner; never on the event loop, serial
            # writer or PortAudio callback. If it hangs, cached authority
            # expires by monotonic deadline; no second reader is spawned.
            await asyncio.to_thread(gate.refresh)
            await asyncio.sleep(.2)

    def _start_hardware_hotplug_monitor(self) -> None:
        if self._closed or self.hardware_mode != "physical":
            return
        if self._hotplug_task is not None and not self._hotplug_task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._hotplug_task = asyncio.create_task(self._hardware_hotplug_loop(), name="mishka-usb-hotplug")
        gate = getattr(self, "_guardian", None)
        if gate is not None and (self._guardian_receipt_task is None or self._guardian_receipt_task.done()):
            self._guardian_receipt_task = asyncio.create_task(
                self._guardian_receipt_loop(), name="mishka-guardian-receipt")

    async def _stop_hardware_hotplug_monitor(self) -> None:
        task, self._hotplug_task = getattr(self, "_hotplug_task", None), None
        reader, self._guardian_receipt_task = getattr(self, "_guardian_receipt_task", None), None
        for pending in (task, reader):
            if pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        gate = getattr(self, "_guardian", None)
        if gate is not None:
            gate.revoke_local()
            self._guardian_candidate_key = self._guardian_candidate_at = None

    async def _settle_clinical_lighting(self, output) -> bool:
        """Wait only on the new owner's submitted standby, without opening a second port."""
        flush = getattr(output, "flush", None)
        if callable(flush):
            try:
                await asyncio.to_thread(flush, timeout_s=1.6)
            except (ConnectionError, TimeoutError):
                return False
        return (not self._closed and self.lighting_output is output
                and not self._physical_output_faulted()
                and not self._lighting_diagnostics().get("initial_dark_pending")
                and self._usb.live("lighting"))

    async def _retire_lighting_ports(self, old_output, old_serial) -> bool:
        """Retire only the captured writer/descriptor; never open a replacement."""
        usb = getattr(self, "_usb", None)
        try:
            if old_output is not None and hasattr(old_output, "close"):
                await asyncio.to_thread(old_output.close)
        except ConnectionError:
            # PhysicalLightingOutput.flush reports a failed generation
            # after draining. A failed write alone must not prevent recovery.
            if usb:
                status = old_output.diagnostics()
                if not status.get("closed") or status.get("in_flight") or status.get("pending_batches"):
                    return False
        except Exception:
            # A timed-out writer still owns the serial adapter. Its close
            # can be retried on the next hotplug pass, after it drains.
            if usb:
                return False
        try:
            if old_serial is not None and hasattr(old_serial, "close"):
                await asyncio.to_thread(old_serial.close)
        except Exception:
            if usb:
                return False
        return True

    async def _recover_lighting_locked(self) -> bool:
        if self.hardware_mode != "physical":
            return True
        gate = getattr(self, "_guardian", None)
        guardian_key = gate.owner_key() if gate is not None else None
        if gate is not None and guardian_key is None:
            return False
        lighting_ready = (
            self.lighting_serial is not None
            and getattr(self, "_lighting_status", {}).get("state") == "available"
            and getattr(self, "_lighting_fault", None) is None
            and not self._physical_output_faulted()
            and (gate is None or self._guardian_lighting_key == guardian_key)
        )
        usb = getattr(self, "_usb", None)
        recovery = getattr(self,"_lighting_role_recovery",None)
        candidate = usb.inspect("lighting") if usb and recovery and (recovery.enabled or recovery.phase!="idle") else None
        if recovery is not None and recovery.blocked(candidate,actual_absent=bool(
                usb and candidate is None and usb.status.get("lighting")=="missing_or_unapproved")):
            return False
        if lighting_ready and (not usb or usb.live("lighting")):
            if usb and self._lighting_diagnostics().get("initial_dark_pending"):
                output = self.lighting_output
                output.retry_missing_dark()
                return await self._settle_clinical_lighting(output)
            return True
        device_path = getattr(self.settings, "lighting_device", "")
        if not device_path or not Path(device_path).exists():
            return False
        old_output = getattr(self, "lighting_output", None)
        old_serial = getattr(self, "lighting_serial", None)
        present_timeout = False
        if (recovery is not None and recovery.enabled and usb and candidate is not None
                and usb.bound.get("lighting")==candidate and self._lighting_fault is not None
                and old_output is not None and callable(getattr(old_output,"diagnostics",None))):
            from .lighting_role_recovery import initial_timeout,terminal_settled
            evidence=old_output.diagnostics()
            if initial_timeout(evidence):
                # Wait for the sole already-attempted dark terminal to finish.
                # Never replace its still-owned descriptor or enqueue another.
                if not terminal_settled(evidence) or getattr(old_output,"_draining",True):
                    return False
                present_timeout=recovery.note_failure(candidate,old_output,self._lighting_fault_generation,evidence)
        if not await self._retire_lighting_ports(old_output, old_serial):
            return False
        if present_timeout:
            self.lighting_serial=None  # old native close/drain actually settled
            if self._clinical_host_role_released("lighting") and usb.inspect("lighting")==candidate:
                recovery.hold_released(candidate)
            return False
        if not self._guardian_rebind_current(guardian_key):
            return False
        self.lighting_serial = None
        self._lighting_fault = None
        new_output = None
        try:
            light = usb.require("lighting") if usb else None
            # A failed write or RX disconnect may leave a partial CSV line in
            # the MCU even after USB re-enumeration changes the Linux devnum.
            # Carry only the boundary newline bit, never an old LED target.
            old_diag = (old_output.diagnostics()
                        if old_output is not None and hasattr(old_output, "diagnostics") else {})
            resume = bool(
                old_diag.get("framing_recovery_pending")
                or old_diag.get("failed_batches", 0) > 0
                or old_diag.get("read_failures", 0) > 0
            )
            serial_adapter = SerialLightingAdapter(
                device_path,
                baudrate=self.settings.lighting_baudrate,
                timeout_s=self.settings.lighting_timeout_s,
                digit_mode=self.settings.lighting_digit_mode,
                resume_incomplete_line=resume,
            )
            # Own the candidate before opening; an exception must not leave an
            # orphan descriptor or let another generation open behind it.
            self.lighting_serial = serial_adapter
            if usb:
                serial_adapter.verify_fd = lambda fd: self._guardian_check_fd("lighting", light, fd, guardian_key)
            if not self._guardian_rebind_current(guardian_key):
                raise RuntimeError("guardian owner revoked")
            serial_adapter.open()
            if usb:
                try:
                    usb.confirm("lighting", light)
                    if not self._guardian_rebind_current(guardian_key):
                        raise RuntimeError("guardian owner revoked")
                except Exception:
                    serial_adapter.close()
                    raise
            new_output = PhysicalLightingOutput(
                serial_adapter, auto_dark_recovery=True, on_fault=self._on_lighting_fault,
                require_initial_dark=bool(usb) and (uses_dark_standby() or gate is not None
                                                     or getattr(self,"_bench_admission_required",False)),
                **self._guardian_writer_options(guardian_key))
            self._guardian_lighting_key = guardian_key
            self.lighting_output = new_output
            if hasattr(self, "application") and hasattr(self.application, "led"):
                self.application.led.output = new_output
                effects = getattr(self.application.led, "exhibition_effects", None)
                if effects is not None:
                    effects.output = new_output
                reset_to_standby = getattr(self.application.led, "reset_to_standby", None)
                if callable(reset_to_standby):
                    reset_to_standby(now=self.application.monotonic_now())
            self._lighting_status = {"state": "available", "backend": "physical_serial_lighting"}
            if usb and not await self._settle_clinical_lighting(new_output):
                return False
            if recovery is not None and recovery.enabled and self._bench_dark_current():
                recovery.recovered()
            diag_after = serial_adapter.diagnostics()
            logger.info(
                "physical lighting recovered via hotplug framing_recovery=%s dtr_rts=%s sent=%s",
                resume,
                diag_after.get("dtr_rts_asserted"),
                diag_after.get("sent_commands"),
            )
            return True
        except Exception as exc:
            self._lighting_status = {
                "state": "unavailable", "backend": "physical_serial_lighting",
                "error_code": "lighting_unavailable", "exception_type": type(exc).__name__,
            }
            if new_output is not None:
                # A writer may have accepted work already. Let the usual
                # owner-fault path cancel and drain it; keep both references
                # for the next recovery tick, never close its live fd here.
                self._on_lighting_fault(new_output, {})
            elif self.lighting_serial is not None:
                try:
                    await asyncio.to_thread(self.lighting_serial.close)
                except Exception:
                    pass
                else:
                    self.lighting_serial = None
            return False

    def _clinical_audio_live(self):
        worker = self._headless_audio_task
        return bool(self._audio_bound and not self.playback.output_failed
                    and worker is not None and not worker.done()
                    and self.audio_input.is_ready() and self._usb.audio_output_probe_current(self.playback.device)
                    and self.playback.readiness().get("ready"))

    def _audio_retirement_receipts(self):
        # Immutable direction/incident receipt from an actual terminal
        # strict native close failure. No handle or user data leaves this.
        c,p,u=(getattr(self,"audio_input",None),getattr(self,"playback",None),getattr(self,"_usb",None))
        return {name:incident for name,incident in (
            ("capture",getattr(c,"_retirement_incident",None)),
            ("playback",getattr(p,"_retirement_incident",None)),
            ("probe",getattr(u,"_audio_probe_retirement_incident",None)))
            if isinstance(incident,str) and re.fullmatch(r"[a-f0-9]{32}",incident)}

    def _audio_retirement_terminal(self,*,include_cleanup=True):
        # Terminal uncertainty is NOT verified release. Retained worker or
        # native I/O still pending blocks any independent process recovery.
        if not self._audio_retirement_receipts() or self._audio_bound:
            return False
        tasks=(self._headless_audio_task,self._capture_stop_task)
        if include_cleanup:
            tasks+=(self._clinical_cleanup_task,)
        return bool(all(t is None or t.done() for t in tasks)
            and self.audio_input._stream is None and self.playback._stream is None
            and self.playback._io_future is None and not self.playback._play_lock.locked())

    async def _clinical_audio_loss(self):
        self._guardian_revoke_native_owner()
        self._audio_bound = self.playback.usb_confirmed = False
        self._usb.invalidate_audio_output_probe()
        self._startup_state = "degraded"
        self._cancel_pending_physical_inputs()
        self._cancel_response_audio()
        self._cancel_story_audio()
        sid = self.active_session_id
        self.application._cancel_game_timer(sid)
        self.application._cancel_welcome_timer(sid)
        self.application._cancel_menu_tutorial(sid)
        self.application._cancel_lighting_wave(sid)
        self.application._cancel_owned_text(sid)
        try:
            if sid in self.application.canonical_runtime.sessions:
                self._physical_sequence += 1
                result = await self.application.receive_async(Event(
                    "HardwareDisconnected", sid, self._physical_sequence, time.time(),
                    "physical_audio_loss", {}, f"audio-loss:{self._physical_sequence}"))
                for output in result.get("outputs", []):
                    if any(isinstance(output.get(key), dict) and output[key].get("status")
                           in {"failed", "timed_out", "timeout"}
                           for key in ("sync_cleanup", "audio_cleanup", "s2s_cleanup")):
                        raise RuntimeError("audio_loss_cleanup_failed")
            await self.playback.stop()
        finally:
            await self._stop_headless_audio_capture()
        self._audio_cleanup_due = False

    def _prepare_clinical_audio(self):
        key = getattr(self,"_guardian_lighting_key",None)
        if not self._guardian_rebind_current(key):
            return False
        if self._audio_retirement_receipts():
            return False
        if self._audio_bound:
            return True
        pending = self._capture_stop_task
        if (self._audio_cleanup_due or self.playback._play_lock.locked()
                or self.playback._io_future is not None or self.playback._stream is not None
                or (pending is not None and not pending.done()) or self.audio_input._stream is not None):
            return False
        try:
            index = self._usb.audio_devices(self.settings.audio_sample_rate)
            if self._usb.roles["audio"] == "0d8c:0014":
                _calibrate_usb_audio_mixer()
            if not self._usb.audio_output_probe_current(index) or not self._guardian_rebind_current(key):
                raise RuntimeError("audio_replaced")
            self.audio_input.device = self.playback.device = index
            self.playback.output_failed = False
            self._audio_bound = self.playback.usb_confirmed = True
            return True
        except Exception as exc:
            self._usb.invalidate_audio_output_probe()
            self._headless_audio_status = {"state": "unavailable", "error_code": "audio_bind_failed",
                                           "exception_type": type(exc).__name__}
            self._startup_state = "degraded"
            return False

    def _recoverable_hardware_stop(self):
        cur = self.application.canonical_runtime.sessions.get(self.active_session_id)
        return (cur is not None and cur.mode == "safety_stop" and cur.handset == "down"
                and cur.safety_severity == "none" and not cur.support_alert_kind
                and not cur.non_critical_alert_kind)

    def _missing_hangup(self):
        """Only the exact interrupted visit, with a new synchronized phone reader."""
        loss = getattr(self, "_lost_hook", None)
        if not loss or self._hid_generation <= loss[0] or self._capture_hid_fault is not None:
            return False
        cur = self.application.canonical_runtime.sessions.get(self.active_session_id)
        if (cur is None or loss[1]() is not cur or cur.mode != "safety_stop"
                or cur.substate != "hardware_disconnected" or cur.handset != "up"
                or cur.safety_severity != "none" or cur.support_alert_kind or cur.non_critical_alert_kind):
            return False
        try:
            diag = _hid_diagnostics(self.input_adapter)
        except Exception:
            return False
        synced = diag.get("initial_level_sync") or {}
        return (synced.get("status") == "synced" and synced.get("space_pressed") is True
                and diag.get("physical_ready") is True and diag.get("reader_alive") is True
                and diag.get("input_desynchronized") is False
                and callable(getattr(self.input_adapter, "confirmed_on_hook", None))
                and self._handset_physical_edge_serial == getattr(self, "_hook_at_open", None))

    async def _settle_interrupted_visit(self, *, missing, raw_initial_guard=None):
        if raw_initial_guard is not None and missing:
            return False
        # A re-opened hook already down cannot emit another down edge. Only
        # retire an interrupted visit, never start one or acknowledge a call.
        generation, reader = self._hid_generation, self.input_adapter
        sid, app = self.active_session_id, self.application
        edge = self._handset_physical_edge_serial
        output = self.lighting_output
        stopped = app.canonical_runtime.sessions.get(sid)

        def current():
            if (self._closed or self.active_session_id != sid or self.input_adapter is not reader
                    or self._hid_generation != generation or self._capture_hid_fault is not None
                    or self._handset_physical_edge_serial != edge or self.lighting_output is not output
                    or app.canonical_runtime.sessions.get(sid) is not stopped):
                return False
            if not missing:
                return (self._recoverable_hardware_stop()
                    and (raw_initial_guard is None or raw_initial_guard()))
            return (self._missing_hangup() and self._usb.live("hid") and reader.confirmed_on_hook())

        if missing:
            if not current():
                return False
            await asyncio.sleep(self.HANDSET_DOWN_SETTLE_S)
        if not current() or (raw_initial_guard is None and not self._physical_endpoints_ready()):
            return False
        self._physical_sequence += 1
        result = await app.receive_async(Event(
            "HandsetPlaced" if missing else "SessionReset", sid, self._physical_sequence, time.time(),
            "physical_hotplug", {}, f"hotplug:{self._physical_sequence}"), _action_guard=current)
        if result.get("reason") != "local_safety_closed":
            return False
        self._lost_hook = None
        return await self._settle_clinical_lighting(output)

    def _clinical_host_role_released(self, role: str) -> bool:
        """Local owner barrier for the existing allowlisted attach, NOT reset authority.

        A missing guest role does not itself close an old native descriptor.
        In particular, capture.stop detaches its Python stream pointer before
        its native abort/close finishes. Check those retained owners as well.
        """
        try:
            if role == "hid":
                if not self._guardian_probe_released():
                    return False
                reader = self.input_adapter
                if reader is not None and reader is getattr(self,"_raw_hid_reader",None):
                    task = self._raw_hid_close_task
                    return bool((task is None or (task.done() and not task.cancelled()))
                        and reader.native_release_verified())
                return reader is None or (not reader.is_ready()
                    and getattr(reader, "_fd", None) is None
                    and not _hid_diagnostics(reader).get("reader_alive"))
            if role == "lighting":
                serial = self.lighting_serial
                diagnostics = getattr(self.lighting_output, "diagnostics", None)
                status = diagnostics() if callable(diagnostics) else {}
                if status.get("in_flight") or status.get("pending_batches"):
                    return False
                if serial is None:
                    return status.get("backend") != "serial" or status.get("closed") is True
                return (not serial.is_ready()
                    and getattr(getattr(serial, "transport", None), "fd", None) is None
                    and (status.get("closed") is True or status.get("backend") != "serial"))
            if role == "audio":
                capture, playback = self.audio_input, self.playback
                tasks = (getattr(self, "_headless_audio_task", None),
                    getattr(self, "_capture_stop_task", None),
                    getattr(self, "_lighting_device_stop_task", None))
                def settled(task):
                    return task is None or (task.done() and not task.cancelled() and task.exception() is None)
                return (not self._audio_bound and all(settled(task) for task in tasks)
                    and (capture is None or getattr(capture, "_stream", None) is None)
                    and playback._stream is None and playback._io_future is None
                    and not playback._play_lock.locked()
                    and getattr(capture,"_retirement_unverified",None) is None
                    and getattr(playback,"_retirement_unverified",None) is None
                    and getattr(getattr(self,"_usb",None),"_audio_probe_retirement_unverified",None) is None)
            # The optional RFID vendor reader owns its own attachment; this
            # helper cannot confer any identity or visitor authority.
            return role == "rfid"
        except Exception:
            return False

    def _observe_clinical_host_attach(self, missing):
        if self._closed:
            return
        # The independent host guardian owns all USB/IP attachment when
        # enrolled; never run the old guest CLI dispatcher alongside it.
        selected = ([] if getattr(self, "_guardian", None) is not None else
                    [role for role in missing if self._clinical_host_role_released(role)])
        recovery=getattr(self,"_lighting_role_recovery",None)
        if recovery is not None and recovery.phase!="idle":
            candidate=self._usb.inspect("lighting")
            if recovery.blocked(candidate,actual_absent=(candidate is None and
                    self._usb.status.get("lighting")=="missing_or_unapproved")):
                selected=[role for role in selected if role!="lighting"]
        self._usb_host.observe(self._usb, selected)
        self._usb_attach_task = self._usb_host.task

    async def _retire_missing_clinical_ports(self, missing):
        # Only the existing lifecycle lock holder calls this. Ingress has
        # already been fenced for an absent HID, and this closes its reader
        # without touching capture or creating a new generation.
        if ("hid" in missing and self._bench_hook_released() and not self._clinical_host_role_released("hid")
                and self._capture_hid_fault == self._hid_generation):
            reader = self.input_adapter
            if reader is not None and reader is getattr(self,"_raw_hid_reader",None):
                await self._retire_raw_hid(reader)
            elif reader is not None:
                try:
                    await asyncio.to_thread(reader.close)
                except Exception:
                    pass  # keep the descriptor gate closed
        # Do not close the light object while its old canonical fault handler
        # may still address it. Never try to detach or reset a host device.
        future = self._lighting_fault_future
        light_settled = (future is None or (future.done() and not future.cancelled()
                                            and future.exception() is None))
        if ("lighting" in missing and self._lighting_fault is not None and light_settled
                and self._clinical_cleanup_task is None and self._hid_loss_future is None
                and not self._audio_cleanup_due
                and not self._clinical_host_role_released("lighting")):
            await self._retire_lighting_ports(self.lighting_output, self.lighting_serial)

    async def _settle_clinical_cleanup(self):
        pending = self._lighting_fault_future
        if pending is not None:
            try:
                await asyncio.shield(asyncio.wrap_future(pending))
            except Exception:
                # A completed failed future must not poison every later
                # monitor pass. Retry only its exact original fault owner,
                # never a newer output, session or urgent acknowledgment.
                scope = self._lighting_fault_cleanup_scope
                def owns_retry():
                    return (scope is not None and self._lighting_fault_cleanup_scope is scope
                            and self._lighting_fault_future is pending and self.lighting_output is scope[0]
                            and self._lighting_fault is scope[1] and self.active_session_id == scope[2]
                            and not self._closed and self._lighting_fault_session_current(scope[2]))
                if not owns_retry():
                    raise
                stop = self._lighting_device_stop_task
                if stop is not None and not stop.done():
                    await asyncio.shield(stop)
                if not owns_retry():
                    raise RuntimeError("stale lighting cleanup owner")
                await self._handle_lighting_fault(*scope)
            if self._lighting_fault_future is pending:
                self._lighting_fault_future = None
                self._lighting_fault_cleanup_scope = None
                self._lighting_fault_cleanup_state = None
        stop = self._lighting_device_stop_task
        if stop is not None and not stop.done():
            await asyncio.shield(stop)
        if self._hid_loss_future is not None:
            await self._settle_hid_loss(self._hid_loss_future)
        if self._audio_bound and not self._clinical_audio_live():
            self._audio_cleanup_due = True
        if self._audio_cleanup_due and not self._audio_retirement_terminal(include_cleanup=False):
            await self._clinical_audio_loss()

    def _record_clinical_cleanup_failure(self, task):
        if self._clinical_cleanup_failed_task is task:
            return
        self._clinical_cleanup_failed_task = task
        self._clinical_cleanup_failures += 1
        self._clinical_cleanup_retry_after = time.monotonic() + min(
            30., 5. * (2 ** min(3, self._clinical_cleanup_failures - 1)))
        self.errors.append({"at": time.time(), "stage": "physical_hotplug",
                            "error_code": "old_owner_cleanup_failed"})

    def _clear_clinical_cleanup_receipt(self):
        self._clinical_cleanup_task = None
        self._clinical_cleanup_failed_task = None
        self._clinical_cleanup_failures = 0
        self._clinical_cleanup_retry_after = 0.0

    async def _await_clinical_cleanup(self) -> bool:
        # Keep a single retained task, even if the native driver stalls.
        # The five-second monitor may observe other released roles without
        # cancelling it or accumulating additional cleanup/fd owners.
        task = self._clinical_cleanup_task
        if (self._audio_retirement_terminal() and self._lighting_fault_future is None
                and self._hid_loss_future is None
                and (self._lighting_device_stop_task is None or self._lighting_device_stop_task.done())):
            # PortAudio discarded the pointer after a real failed close.
            # Do not keep rescheduling that impossible local retirement.
            return False
        if task is not None and task.done():
            if not task.cancelled() and task.exception() is None:
                self._clear_clinical_cleanup_receipt()
                task = None
            else:
                # A failure may complete *after* a prior bounded wait.
                # Account for it once, before scheduling any retry.
                self._record_clinical_cleanup_failure(task)
                if time.monotonic() < self._clinical_cleanup_retry_after:
                    return False
                task = None
        stop = self._lighting_device_stop_task
        needs_cleanup = (self._lighting_fault_future is not None or self._hid_loss_future is not None
                         or self._audio_cleanup_due or (stop is not None and not stop.done()))
        if task is None and not needs_cleanup and self._clinical_cleanup_task is None:
            return True
        if task is None:
            task = self._clinical_cleanup_task = asyncio.create_task(
                self._settle_clinical_cleanup(), name="clinical-old-owner-cleanup")
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        done, _ = await asyncio.wait((task,), timeout=1.6)
        if not done:
            return False
        if task.cancelled() or task.exception() is not None:
            self._record_clinical_cleanup_failure(task)
            return False
        self._clear_clinical_cleanup_receipt()
        return not (self._lighting_fault_future is not None or self._hid_loss_future is not None
                    or self._audio_cleanup_due)

    def _guardian_probe_released(self):
        if not self._bench_hook_released():
            return False
        task = getattr(self,"_guardian_probe_task",None)
        if task is None:
            return True
        if not task.done() or task.cancelled():
            return False
        try:
            return task.result().fd_closed is True
        except Exception:
            return False

    def _guardian_staged_hid_endpoint(self,key):
        gate = self._guardian
        if (key is None or gate.owner_key()!=key
                or gate.snapshot()["phase"]!="rebind-dark" or self._closed):
            return None
        usb = self._usb
        # The host guardian must first stage only the approved HID. The
        # guest independently checks that no output-role endpoints exist.
        for role in ("lighting","audio"):
            if (usb.inspect(role) is not None or usb.status.get(role)!="missing_or_unapproved"
                    or usb.roles.get(role) not in usb.approved
                    or list(usb.roles.values()).count(usb.roles[role]) != 1):
                return None
        return usb.inspect("hid")

    async def _guardian_observe_staged_hid(self,key,candidate):
        from .input_adapters import observe_verified_on_hook
        if (candidate is None or not all(self._clinical_host_role_released(role)
                                        for role in ("hid","audio","lighting"))):
            return
        gate = self._guardian
        scope=(key,candidate)
        previous=self._guardian_probe_receipt
        if previous is not None and previous[0]==scope and 0<=time.monotonic()-previous[1]<.5:
            return
        # One retained native worker, never cancel an active descriptor or
        # open another on timeout. No application/semantic reader is created.
        task=self._guardian_probe_task
        if task is not None and not task.done():
            return
        def current():
            return (gate.owner_key()==key and not self._closed
                    and self._guardian_staged_hid_endpoint(key)==candidate)
        def verify(fd):
            if not current():
                raise OSError("guardian probe revoked")
            self._usb.check_fd("hid",candidate,fd)
        self._guardian_probe_scope=scope
        task=self._guardian_probe_task=asyncio.create_task(asyncio.to_thread(
            observe_verified_on_hook,self.settings.hid_device,verify_fd=verify,current=current),
            name="guardian-observation-only-hid")
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        done,_=await asyncio.wait((task,),timeout=.5)
        if done:
            self._guardian_store_probe_receipt()

    def _guardian_store_probe_receipt(self):
        task=getattr(self,"_guardian_probe_task",None)
        if task is None or not task.done() or task.cancelled():
            return
        try:
            receipt=task.result()
        except Exception:
            self._guardian_probe_receipt=None
            return
        if not receipt.fd_closed:
            self._guardian_probe_receipt=None
            return
        sample=receipt.observed_monotonic
        if self._guardian_probe_scope is None or sample is None:
            self._guardian_probe_receipt=None
            return
        key,candidate=self._guardian_probe_scope
        if self._guardian_staged_hid_endpoint(key)!=candidate:
            self._guardian_probe_receipt=None
            return
        self._guardian_probe_receipt=(self._guardian_probe_scope,sample,receipt.status)

    async def _retire_guardian_hardware(self):
        # Called under the same normal lifecycle lock, only AFTER the
        # canonical/native old-owner cleanup task completed.
        reader = self.input_adapter
        if reader is not None and not self._clinical_host_role_released("hid"):
            try:
                await asyncio.to_thread(reader.close)
            except Exception:
                return False
        if self.lighting_serial is not None and not self._clinical_host_role_released("lighting"):
            if not await self._retire_lighting_ports(self.lighting_output, self.lighting_serial):
                return False
        return all(self._clinical_host_role_released(role) for role in ("hid","lighting","audio"))

    def _guardian_new_owner_candidate(self, key):
        # This is real guest evidence, not an external reset lease. Require
        # known full18 dark host targets and actual freshly queried on-hook,
        # not a cached panel state or a manufactured key edge.
        gate = self._guardian
        if key is None or gate.owner_key()!=key or self._guardian_lighting_key!=key:
            return False
        diag = self._lighting_diagnostics()
        if (diag.get("wire_targets_known") != len(LIGHTING_ELEMENT_IDS)
                or set(diag.get("wire_state",{})) != {str(i) for i in LIGHTING_ELEMENT_IDS}
                or any(diag["wire_state"].values()) or diag.get("initial_dark_pending")
                or diag.get("owner_fault_latched")):
            return False
        reader = self.input_adapter
        if not callable(getattr(reader,"confirmed_on_hook",None)) or not reader.confirmed_on_hook():
            return False
        cur = self.application.canonical_runtime.sessions.get(self.active_session_id)
        if cur is not None and (cur.handset!="down" or cur.interaction_open or cur.safety_severity!="none"
                                or cur.support_alert_kind or cur.non_critical_alert_kind):
            return False
        return not self.operator.has_active_alerts()

    def _guardian_status(self):
        gate = getattr(self,"_guardian",None)
        if gate is None:
            return None
        result = gate.snapshot()
        elapsed = (time.monotonic()-self._guardian_candidate_at
                   if self._guardian_candidate_at is not None else None)
        result["native_rebind_candidate"] = bool(
            elapsed is not None and 0<=elapsed<=2
            and self._guardian_candidate_key is not None
            and self._guardian_candidate_key==gate.owner_key())
        result["candidate_age_ms"] = round(elapsed*1000) if result["native_rebind_candidate"] else None
        # Explicitly not optical confirmation, host maintenance/reset lease
        # or authority to clear a persistent prior urgent incident.
        result["firmware_acknowledged"] = False
        probe=self._guardian_probe_receipt
        result["hid_probe_owner_released"]=self._guardian_probe_released()
        result["hid_probe_status"]="unknown"
        result["hid_probe_age_ms"]=None
        if probe is not None and result["hid_probe_owner_released"]:
            (key,candidate),sample,status=probe
            elapsed=time.monotonic()-sample
            if 0<=elapsed<=2 and self._guardian_staged_hid_endpoint(key)==candidate:
                result["hid_probe_status"]=status
                result["hid_probe_age_ms"]=round(elapsed*1000)
        return result

    async def _clinical_hardware_once(self):
        usb = self._usb
        # A Windows attachment is not proof of a usable Linux endpoint.
        missing = [role for role in usb.roles if usb.inspect(role) is None]
        gate = getattr(self, "_guardian", None)
        guardian_key = gate.owner_key() if gate is not None else None
        guardian_retiring = gate is not None and (
            guardian_key is None or guardian_key != self._guardian_lighting_key)
        if guardian_retiring:
            self._guardian_candidate_key = self._guardian_candidate_at = None
            if self.lighting_serial is not None:
                self._on_lighting_fault(self.lighting_output, {"stage":"guardian_fence"})
            if self._hid_status.get("state") == "active":
                self._on_hid_error({"kind":"guardian_fence"}, self._hid_generation)
            if self._audio_bound:
                self._audio_cleanup_due = True
        hid_diag = _hid_diagnostics(self.input_adapter)
        hid_ok = (self.input_adapter is not None and self.input_adapter.is_ready()
                  and hid_diag.get("physical_ready") is True
                  and hid_diag.get("semantic_input_accepted") is True
                  and self._hid_status.get("state") == "active"
                  and self._capture_hid_fault is None and usb.live("hid"))
        raw_maintained = self._confirm_raw_hid_startup() or self._raw_hid_start_pending()
        if raw_maintained:
            hid_ok = True
        if self.lighting_serial is not None and not usb.live("lighting"):
            self._on_lighting_fault(self.lighting_output, {})
        if not hid_ok and (self._hid_status.get("state") == "active"
                or (self._raw_hid_owner() is not None and self._raw_hid_close_task is None)):
            self._on_hid_error({"kind": "device_disconnected"}, self._hid_generation)
        if self._audio_bound and not self._clinical_audio_live():
            self._guardian_revoke_native_owner()
            self._audio_cleanup_due = True
        # The independent host attach request is deliberately ahead of old
        # cleanup waits, but only for demonstrably retired role owners.
        self._observe_clinical_host_attach(missing)
        await self._retire_missing_clinical_ports(missing)
        self._observe_clinical_host_attach(missing)
        if not await self._await_clinical_cleanup():
            self._startup_state = "degraded"
            return
        if self._closed:
            return
        if not self._bench_hook_released():
            self._startup_state = "degraded"
            return
        if gate is not None:
            # A timed-out observation-only fd still owns this role.
            # Do not let any subsequent native open get behind it.
            if not self._guardian_probe_released():
                self._startup_state = "degraded"
                return
            self._guardian_store_probe_receipt()
            # A permit may have been revoked during the old cleanup.
            if guardian_retiring or gate.owner_key()!=guardian_key:
                if not await self._retire_guardian_hardware() or gate.owner_key() is None:
                    self._startup_state = "degraded"
                    return
            if gate.owner_key()!=guardian_key:
                self._startup_state = "degraded"
                return
            staged_hid=self._guardian_staged_hid_endpoint(guardian_key)
            if staged_hid is not None:
                await self._guardian_observe_staged_hid(guardian_key,staged_hid)
                self._startup_state = "degraded"
                return
        # Cleanup can release another exact role (or the guest can enumerate
        # again). Select from a new discovery, never the pre-cleanup list.
        missing = [role for role in usb.roles if usb.inspect(role) is None]
        await self._retire_missing_clinical_ports(missing)
        self._observe_clinical_host_attach(missing)
        lighting_ok = await self._recover_lighting_locked()
        if not lighting_ok and self._physical_output_faulted():
            # No new capture or speaker owner on a failed light generation.
            self._startup_state = "degraded"
            return
        if not hid_ok:
            await self._start_hardware_locked()
        elif not self._audio_bound and (not raw_maintained or self._raw_hid_current()):
            self._start_headless_audio_capture()
        if self._raw_hid_owner() is not None and not self._physical_endpoints_ready():
            if lighting_ok and self._recoverable_hardware_stop() and not await self._settle_raw_initial_stop():
                self._startup_state = "degraded"
                return
            if lighting_ok and await self._bench_reconsider_raw():
                self._startup_state = "ready"
            else:
                self._startup_state = "degraded"
            return
        if not lighting_ok or not self._physical_endpoints_ready():
            self._startup_state = "degraded"
            return
        missing = self._missing_hangup()
        if missing or self._recoverable_hardware_stop():
            if not await self._settle_interrupted_visit(missing=missing):
                self._startup_state = "degraded"
                return
        if gate is not None and not gate.permit_open(guardian_key):
            if self._guardian_new_owner_candidate(guardian_key):
                self._guardian_candidate_key = guardian_key
                self._guardian_candidate_at = time.monotonic()
                gate.confirm_local_open(guardian_key)
            else:
                self._guardian_candidate_key = self._guardian_candidate_at = None
            if not gate.permit_open(guardian_key):
                self._startup_state = "degraded"
                return
        if not await self._bench_reconsider_admission():
            self._startup_state = "degraded"
            return
        self._startup_state = "ready"

    async def _observe_audio_terminal_restart(self) -> bool:
        """Existing hardware monitor owns both actual onhook samples.

        Canonical down is not a physical hook report when admission is closed.
        Never terminate on HID silence or a present but retired reader.
        """
        restart = getattr(self, "_audio_terminal_restart", None)
        if restart is None or self._closed:
            return False
        if restart.requested:
            return True
        if restart.blocked:
            return False
        def current_hid_onhook():
            raw = _hid_diagnostics(self.input_adapter)
            return bool(self.input_adapter is not None and self.input_adapter.is_ready()
                and self._hid_status.get("state") == "active" and self._capture_hid_fault is None
                and raw.get("reader_alive") is True and raw.get("physical_ready") is True
                and raw.get("semantic_input_accepted") is True and raw.get("input_desynchronized") is False
                and raw.get("initial_level_sync", {}).get("status") == "synced"
                and raw.get("pressed_buttons") == [57])
        def native_scope():
            usb = self._usb
            attach = self._usb_attach_task
            return bool(self._bench_admission_required and usb is not None
                and getattr(self, "_guardian", None) is None
                and usb.live("hid") and usb.live("lighting") and current_hid_onhook()
                and not self._physical_output_faulted()
                and (attach is None or (attach.done() and not attach.cancelled() and attach.exception() is None))
                and self._lighting_role_recovery.phase == "idle" and self._bench_hook_released())
        try:
            g = self.audio_recovery_guard_snapshot()
            usb = self._usb
            healthy = bool(g["phase"] == "idle" and self._physical_endpoints_ready()
                and self._bench_admission_permitted() and self._admits_physical_users
                and self._admits_physical_users()
                and usb.audio_output_probe_current(self.playback.device))
            terminal_scope = False
            if (g["phase"] == "terminal_close_unverified"
                    and (self._raw_hid_required or self._raw_hid_owner() is not None)):
                # Raw HID owns the only semantic descriptor. Its startup
                # GET_REPORT and last interrupt packet are not two independent
                # fresh retirement-level observations. The change-only boot
                # keyboard can legitimately NAK indefinitely while onhook.
                # Explicitly deny this mode until a separately qualified
                # incident-scoped physical onhook evidence contract exists;
                # never translate its diagnostics into a legacy EV_KEY probe.
                incident = g["incident_id"]
                if getattr(self,"_audio_restart_raw_denied_incident",None) != incident:
                    self._audio_restart_raw_denied_incident = incident
                    logging.getLogger("mishka").warning(
                        "Audio terminal restart withheld: raw HID onhook evidence unqualified")
                restart.observe(g,healthy=False,terminal_scope=False)
                return False
            if (g["phase"] == "terminal_close_unverified" and g["known_unprotected"] is True
                    and g["bench_admission_closed"] is True and native_scope()):
                observe = getattr(self.input_adapter, "observe_admission_on_hook", None)
                raw = _hid_diagnostics(self.input_adapter)
                denied_key = (g["incident_id"], self._hid_generation,
                              raw.get("raw_presses"), raw.get("raw_releases"))
                if callable(observe) and getattr(self, "_audio_restart_hook_denied", None) != denied_key:
                    scope = (self._bench_owner_key(), self._handset_physical_edge_serial)
                    # Same existing verified duplicated-reader proof, lifecycle
                    # ownership and bounded wait as admission itself. No input
                    # event, no separate device fd or synthetic hook generated.
                    task = self._bench_hook_task = asyncio.create_task(asyncio.to_thread(observe),
                        name="bench-audio-terminal-hook-observation")
                    self._bench_hook_scope = scope
                    await asyncio.wait((task,), timeout=.45)
                    if self._bench_hook_released():
                        receipt = task.result(); stamp = receipt.observed_monotonic
                        terminal_scope = bool(receipt.status == "onhook"
                            and type(stamp) in (int,float) and 0 <= time.monotonic()-stamp <= .5
                            and scope == (self._bench_owner_key(), self._handset_physical_edge_serial)
                            and native_scope())
                    if not terminal_scope:
                        # One failed/unsupported probe for this unchanged raw
                        # owner/edge context. A genuine fresh physical edge or
                        # owner may qualify later; never retry a retained fd.
                        self._audio_restart_hook_denied = denied_key
                    # Re-sample actual canonical/native cleanup state AFTER
                    # the bounded observation, not the pre-await guard.
                    g = self.audio_recovery_guard_snapshot()
            result = restart.observe(g, healthy=healthy, terminal_scope=terminal_scope)
            if result == "requested":
                logging.getLogger("mishka").warning("Audio native retirement unverified; one graceful process exit reserved")
                return True
        except Exception:
            # Unavailable evidence also breaks continuity of the first sample.
            # Never retry a spent callback or modify the native role dispatcher.
            try:restart.observe({}, healthy=False, terminal_scope=False)
            except Exception:pass
            return False
        return False

    async def _hardware_hotplug_loop(self) -> None:
        from .runtime_env import attach_wsl_usb
        while not self._closed and self.hardware_mode == "physical":
            try:
                await asyncio.sleep(5.0)
                if self._closed:
                    return
                if getattr(self, "_usb", None):
                    async with self._hardware_lifecycle_lock():
                        await self._clinical_hardware_once()
                        if await self._observe_audio_terminal_restart():
                            return
                    continue
                if getattr(self, "_guardian", None) is not None:
                    # Opt-in requires the verified Clinical USB role path.
                    # Never fall through to legacy blind recovery.
                    self._startup_state = "degraded"
                    continue
                lighting_ok = (
                    self.lighting_serial is not None
                    and getattr(self, "_lighting_status", {}).get("state") == "available"
                    and getattr(self, "_lighting_fault", None) is None
                    and not self._physical_output_faulted()
                )
                hid_ok = (
                    self.input_adapter is not None
                    and self.input_adapter.is_ready()
                    and getattr(self, "_hid_status", {}).get("state") == "active"
                    and getattr(self, "_capture_hid_fault", None) is None
                )
                audio_ok = (
                    getattr(self, "_headless_audio_status", {}).get("state") == "active"
                    and getattr(self, "_headless_audio_task", None) is not None
                    and not self._headless_audio_task.done()
                )
                if lighting_ok and hid_ok and audio_ok:
                    continue
                if os.getenv("MISHKA_USB_BEST_EFFORT", "").strip().lower() in {"1", "true", "yes"}:
                    await asyncio.to_thread(attach_wsl_usb, best_effort=True)
                async with self._hardware_lifecycle_lock():
                    if self._closed:
                        return
                    lighting_ok = await self._recover_lighting_locked()
                    if not (hid_ok and audio_ok):
                        try:
                            await self._start_hardware_locked()
                        except Exception:
                            pass
                    hid_diag = _hid_diagnostics(self.input_adapter) if self.input_adapter is not None else {}
                    audio_now = getattr(self, "_headless_audio_status", {}).get("state") == "active"
                    if lighting_ok and hid_diag.get("physical_ready") and audio_now:
                        self._startup_state = "ready"
                        cur = self.application.canonical_runtime.sessions.get(self.active_session_id)
                        if cur is not None and cur.mode == "safety_stop" and cur.support_alert_kind != "urgent_safety":
                            self._physical_sequence += 1
                            await self.application.receive_async(Event(
                                "HardwareReconnected", self.active_session_id,
                                self._physical_sequence, time.time(), "physical_hotplug", {},
                                f"hotplug:{self._physical_sequence}",
                            ))
                            reset_to_standby = getattr(self.application.led, "reset_to_standby", None)
                            if callable(reset_to_standby):
                                reset_to_standby(now=self.application.monotonic_now())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("hotplug monitor iteration error: %s", type(exc).__name__)

    async def _start_hardware_locked(self):
        if self.hardware_mode != "physical":
            return
        if not self._bench_hook_released():
            self._startup_state = "degraded"
            return
        gate = getattr(self, "_guardian", None)
        guardian_key=gate.owner_key() if gate is not None else None
        if gate is not None and (not self._guardian_probe_released() or guardian_key is None
                or guardian_key!=self._guardian_lighting_key or self._physical_output_faulted()
                or self._lighting_diagnostics().get("initial_dark_pending")):
            self._startup_state = "degraded"
            return
        pending = getattr(self, "_clinical_cleanup_task", None)
        if pending is not None:
            if (not pending.done() or pending.cancelled() or pending.exception() is not None
                    or self._lighting_fault_future is not None or self._hid_loss_future is not None
                    or self._audio_cleanup_due):
                raise RuntimeError("clinical old-owner cleanup is still pending")
            self._clear_clinical_cleanup_receipt()
        if getattr(self, "_lighting_fault", None) is not None:
            # The first dark write is asynchronous. It can fail between
            # constructing the physical stand and the ASGI lifespan. Keep
            # diagnostics and the monitored rebind path alive in that case.
            if (getattr(self, "_usb", None) and not self._hid_generation
                    and self.settings.allow_degraded_hardware):
                self._startup_state = "degraded"
                return
            raise RuntimeError("lighting fault requires a new hardware lifecycle")
        pending_loss = getattr(self, "_hid_loss_future", None)
        if pending_loss is not None:
            await self._settle_hid_loss(pending_loss)
        pending_stop = getattr(self, "_capture_stop_task", None)
        if pending_stop is not None and not pending_stop.done():
            raise RuntimeError("audio capture cleanup is still pending")
        usb = getattr(self, "_usb", None)
        hid_diag = _hid_diagnostics(self.input_adapter)
        raw = self._raw_hid_owner()
        if self._raw_hid_required:
            # Explicit required mode never silently falls back to evdev.
            if not self._bench_admission_required or usb is None or gate is not None:
                self._startup_state = "degraded"
                return
            if raw is not None:
                if self._raw_hid_start_pending():
                    self._startup_state = "degraded"
                    return
                if self._confirm_raw_hid_startup():
                    if not self._audio_bound:
                        self._start_headless_audio_capture()
                    return
                if not await self._retire_raw_hid(raw) or not self._forget_released_raw_hid(raw):
                    self._startup_state = "degraded"
                    return
            elif self.input_adapter is not None:
                # A legacy reader cannot prove strict raw conversion in this
                # process. Raw opt-in is selected before any evdev owner opens.
                self._startup_state = "degraded"
                return
            raw_endpoint = usb.inspect("hid")
            if raw_endpoint is None:
                self._startup_state = "degraded"
                return
            raw_incarnation = (raw_endpoint.parent,raw_endpoint.generation[:3])
            with self._raw_control_attempt_lock:
                if raw_incarnation in self._raw_control_attempts or len(self._raw_control_attempts) >= 128:
                    self._startup_state = "degraded"
                    return
        # A successfully opened evdev fd can still have no verified level
        # baseline. An already-running audio capture cannot certify the HID
        # reader or suppress its retry on the next hardware monitor pass.
        if (self.input_adapter is not None and self.input_adapter.is_ready()
                and hid_diag.get("physical_ready") is True
                and hid_diag.get("semantic_input_accepted") is True
                and (usb is None or usb.live("hid"))
                and getattr(self, "_capture_hid_fault", None) is None
                and getattr(self, "_headless_audio_task", None) is not None
                and not self._headless_audio_task.done()
                and getattr(self, "_headless_audio_status", {}).get("state") == "active"):
            self._hid_status = {"state": "active", "generation": getattr(self, "_hid_generation", 0), "initial_level_sync": hid_diag.get("initial_level_sync"), "semantic_input_accepted": bool(hid_diag.get("semantic_input_accepted")), "physical_ready": bool(hid_diag.get("physical_ready"))}
            return
        if not getattr(self.settings, "hid_device", ""):
            self._input_start_error = {"exception_type": "RuntimeError", "detail": "MISHKA_HID_DEVICE is required in physical hardware mode"}
            self._hid_status = {"state": "device_unavailable", "generation": getattr(self, "_hid_generation", 0), "error_code": "hid_unavailable", **self._input_start_error}
            if hasattr(self, "errors"):
                self.errors.append({"at": time.time(), "stage": "hid_start", **self._input_start_error})
            self._startup_state = "degraded"
            if getattr(self.settings, "allow_degraded_hardware", False):
                self._startup_diagnostics.append({"code": "hid_unavailable", "component": "hid"})
                return
            raise RuntimeError(self._input_start_error["detail"])
        self._physical_loop = asyncio.get_running_loop()
        self._lighting_owner_loop = self._physical_loop
        old_adapter = self.input_adapter
        self.input_adapter = None
        self._hid_generation = getattr(self, "_hid_generation", 0) + 1
        generation = self._hid_generation
        self._capture_hid_fault = None
        self._hid_status = {"state": "starting", "generation": generation}
        if old_adapter is not None:
            old_adapter.close()
        if not self._raw_hid_required:
            self.input_adapter = KeyboardHIDInputAdapter(
                self.settings.hid_device,
                lambda event, reader_generation=generation: self._on_physical_input(event, reader_generation),
            )
            setattr(self.input_adapter, "on_error", lambda diagnostic, reader_generation=generation: self._on_hid_error(diagnostic, reader_generation))
        try:
            hid = usb.require("hid") if usb else None
            if self._raw_hid_required:
                from .clinical_hidraw import RawHIDOwner
                from .clinical_raw_input import RawHIDInputAdapter
                if hid != raw_endpoint:
                    raise RuntimeError("raw HID incarnation changed before open")
                epoch = object()
                def current_guard():
                    return (not self._closed and self.input_adapter is adapter
                        and self._raw_hid_reader is adapter and self._hid_generation == generation
                        and self._capture_hid_fault is None)
                def claim_control_attempt():
                    with self._raw_control_attempt_lock:
                        if (not current_guard() or raw_incarnation in self._raw_control_attempts
                                or len(self._raw_control_attempts) >= 128):
                            return False
                        self._raw_control_attempts.add(raw_incarnation)
                        return True
                native = RawHIDOwner(usb,hid,current_guard)
                adapter = RawHIDInputAdapter(native,epoch,
                    lambda event: self._on_physical_input(event,generation),
                    lambda candidate: self._on_raw_candidate(adapter,generation,candidate),
                    lambda: current_guard() and self._bench_clean_context(),
                    lambda diagnostic: self._on_hid_error(diagnostic,generation),
                    claim_control_attempt=claim_control_attempt)
                self.input_adapter = self._raw_hid_reader = adapter
                self._hook_at_open = self._handset_physical_edge_serial
                adapter.open() # one worker; control transfer never blocks owner loop
                if self._confirm_raw_hid_startup():
                    self._start_headless_audio_capture()
                self._startup_state = "degraded"
                return
            if usb:
                self.input_adapter.verify_fd = lambda fd: self._guardian_check_fd("hid",hid,fd,guardian_key)
                self._hook_at_open = self._handset_physical_edge_serial
            if not self._guardian_rebind_current(guardian_key):
                raise RuntimeError("guardian owner revoked")
            self.input_adapter.open()
            if usb:
                try:
                    usb.confirm("hid", hid)
                    if not self._guardian_rebind_current(guardian_key):
                        raise RuntimeError("guardian owner revoked")
                except Exception:
                    self.input_adapter.close()
                    raise
        except Exception as exc:
            raw = self._raw_hid_owner()
            if raw is not None:
                await self._retire_raw_hid(raw)
            self._input_start_error = {"exception_type": type(exc).__name__, "detail": "HID device open failed"}
            self._hid_status = {"state": "device_unavailable", "generation": generation, "error_code": "hid_unavailable", **self._input_start_error}
            self.errors.append({"at": time.time(), "stage": "hid_start", "generation": generation, **self._input_start_error})
            self._startup_state = "degraded"
            if getattr(self.settings, "allow_degraded_hardware", False):
                self._startup_diagnostics.append({"code": "hid_unavailable", "component": "hid"})
                return
            raise
        self._input_start_error = None
        if self._capture_hid_fault is not None:
            # The reader can fail from its thread before open() returns.
            # Its pending cleanup owns this generation; never reopen capture.
            self._startup_state = "degraded"
            return
        hid_diag = _hid_diagnostics(self.input_adapter)
        level_sync = hid_diag.get("initial_level_sync") or {}
        hid_state = "active" if hid_diag.get("physical_ready") else ("initial_level_unavailable" if level_sync.get("status") == "unavailable" else "degraded")
        self._hid_status = {"state": hid_state, "generation": generation, "initial_level_sync": level_sync, "semantic_input_accepted": bool(hid_diag.get("semantic_input_accepted")), "physical_ready": bool(hid_diag.get("physical_ready"))}
        if hid_state != "active" or not hid_diag.get("semantic_input_accepted"):
            self._startup_state = "degraded"
            return
        self._start_headless_audio_capture()
        self._startup_state = "ready" if (not usb or self._clinical_audio_live()) and getattr(self, "_lighting_status", {"state": "available"}).get("state") == "available" and hid_diag.get("physical_ready") and getattr(self, "_headless_audio_status", {}).get("state") == "active" else "degraded"

    async def stop_hardware(self):
        await self._stop_hardware_hotplug_monitor()
        pending = getattr(self, "_usb_attach_task", None)
        if pending is not None and not pending.done():
            await asyncio.shield(pending)
        async with self._hardware_lifecycle_lock():
            await self._stop_hardware_locked()

    def _shutdown_lighting_already_retired(self) -> bool:
        # A previous hotplug pass may have closed/drained the exact output
        # and released its serial fd. No additional dark write is possible,
        # and skipping it proves nothing about physical brightness.
        output = getattr(self,"lighting_output",None)
        diagnostics = getattr(output,"diagnostics",None)
        serial = getattr(self,"lighting_serial",None)
        try:
            d = diagnostics() if callable(diagnostics) else {}
            return (d.get("closed") is True and d.get("in_flight") is False
                    and d.get("pending_batches")==0
                    and (serial is None or (not serial.is_ready()
                         and getattr(getattr(serial,"transport",None),"fd",None) is None)))
        except Exception:
            return False

    def _cancel_shutdown_lighting_effects(self, led):
        cancel = getattr(led,"cancel_effects",None)
        if callable(cancel):
            output = getattr(self,"lighting_output",None)
            same = (getattr(led,"output",None) is output or
                    getattr(getattr(led,"exhibition_effects",None),"output",None) is output)
            return cancel(clear=not (same and self._shutdown_lighting_already_retired()))

    async def _stop_hardware_locked(self):
        probes = (getattr(self,"_guardian_probe_task",None),getattr(self,"_bench_hook_task",None))
        pending_probes = tuple(p for p in probes if p is not None and not p.done())
        if pending_probes:
            await asyncio.wait(pending_probes,timeout=.5)
        if not self._guardian_probe_released():
            raise RuntimeError("guardian HID observation owner release unproven")
        pending = getattr(self, "_clinical_cleanup_task", None)
        if pending is not None and not pending.done():
            done, _ = await asyncio.wait((pending,), timeout=1.6)
            if not done:
                raise RuntimeError("clinical old-owner cleanup is still pending")
        if pending is not None and not pending.cancelled() and pending.exception() is None:
            self._clear_clinical_cleanup_receipt()
        failures = []
        if getattr(self, "_usb", None):
            self._audio_bound = self.playback.usb_confirmed = False
            self._usb.invalidate_audio_output_probe()
            self._startup_state = "degraded"
        pending_loss = getattr(self, "_hid_loss_future", None)
        if pending_loss is not None:
            try:
                await self._settle_hid_loss(pending_loss)
            except BaseException as exc:
                failures.append(exc)
        try:
            await self._stop_headless_audio_capture()
        except BaseException as exc:
            failures.append(exc)
        self._cancel_pending_handset_down()
        led = getattr(getattr(self, "application", None), "led", None)
        try:
            self._cancel_shutdown_lighting_effects(led)
        except BaseException as exc:
            failures.append(exc)
        raw = self._raw_hid_owner()
        if raw is not None:
            try:
                if not await self._retire_raw_hid(raw) or not self._forget_released_raw_hid(raw):
                    raise RuntimeError("raw HID native retirement unverified")
            except BaseException as exc:
                failures.append(exc)
        self._hid_generation = getattr(self, "_hid_generation", 0) + 1
        stopped_generation = self._hid_generation
        self._cancel_pending_handset_down()
        if self.input_adapter is not None and raw is None:
            try:
                await asyncio.to_thread(self.input_adapter.close)
                self.input_adapter = None
            except BaseException as exc:
                failures.append(exc)
        self._hid_status = {"state": "stopped", "generation": stopped_generation}
        self._physical_loop = None
        lighting_output_close = getattr(getattr(self, "lighting_output", None), "close", None)
        try:
            if callable(lighting_output_close) and not self._shutdown_lighting_already_retired():
                await asyncio.to_thread(lighting_output_close)
        except BaseException as exc:
            failures.append(exc)
        if self.lighting_serial is not None:
            try:
                await asyncio.to_thread(self.lighting_serial.close)
                self.lighting_serial = None
            except BaseException as exc:
                failures.append(exc)
        if failures:
            raise failures[0]

    def _headless_audio_play(self, response_id: str, text: str | None):
        resolved = text
        if not resolved:
            response = self.responses.get(response_id, {})
            if isinstance(response, dict):
                resolved = response.get("text")
        if resolved:
            self._schedule_response_audio(self.active_session_id, str(resolved))

    def _pcm_owner_current(self, handle: PlaybackHandle, identity_binding) -> bool:
        # Reader faults revoke output synchronously, before owner-loop teardown.
        if getattr(self, "_capture_hid_fault", None) is not None or self._physical_output_faulted():
            return False
        from .owned_speech import OWNED_PCM_IDS, PRIVATE_TYPED_AUDIO_IDS
        lease = self.application._active_audio.get(handle.session_id)
        state = self.application.canonical_runtime.sessions.get(handle.session_id)
        if not (state is not None and state.audio_open and handle.response_id in OWNED_PCM_IDS
                and state.active_audio_id == handle.response_id and state.playback_lease == handle.playback_lease
                and lease and self.active_session_id == handle.session_id
                and self.application._session_epochs.get(handle.session_id,0) == handle.generation
                and all(lease.get(key) == value for key,value in {
                    "content_id":handle.response_id,"token":handle.token,"generation":handle.generation,
                    "playback_id":handle.playback_id,"playback_lease":handle.playback_lease}.items())):
            return False
        if handle.response_id == "PERSONAL_STORY":
            owner = self.application._personal_stories.get(handle.session_id)
            return self.application._personal_story_scope(handle.session_id, owner, playback=True)
        if handle.response_id == "PERSONAL_STORY_STARTING":
            owner = self.application._personal_stories.get(handle.session_id)
            return (state.mode == "personal_story_generating" and state.safety_severity == "none"
                    and (state.profile_ref, state.identity_request_id) == identity_binding
                    and self.application._personal_story_scope(handle.session_id, owner))
        if handle.response_id == "PERSONAL_STORY_TOPIC":
            return (state.mode == "personal_story_theme" and state.substate == "individual_story_topic"
                    and state.safety_severity == "none")
        if handle.response_id == "NAME_CONFIRMATION":
            return (state.mode == "exhibition_name_capture" and bool(state.pending_name)
                    and not state.name_confirmation_ready and state.safety_severity == "none")
        if handle.response_id == "DIALOGUE_GOODBYE":
            return (state.mode == "bear_dialogue" and state.safety_severity == "none"
                    and (state.profile_ref, state.identity_request_id) == identity_binding
                    and (lease.get('_goodbye_without_name') is True or state.profile_status != "identified"
                         or self.application._identity_scope_live(handle.session_id, "personalize")))
        if handle.response_id == "NAME_GREETING":
            return bool(lease.get("_guest_generation") == self.application._profile_context_generations.get(handle.session_id, 0)
                    and (state.profile_ref, state.identity_request_id) == (identity_binding or (None, None))
                    and self.application.canonical_runtime.guest_greeting_name(state))
        if handle.response_id == "NAME_ANSWER":
            from .name_understanding import NAME_ANSWER_MODES
            binding = identity_binding or (None, None)
            return (state.mode in NAME_ANSWER_MODES and state.safety_severity == "none"
                    and (state.profile_ref, state.identity_request_id) == binding
                    and (not any(binding) or not self.application.optional_identity
                         or self.application._identity_scope_live(handle.session_id, "personalize")))
        if handle.response_id == "MENU_CLARIFY":
            return (state.mode in {"root_menu", "menu_ready", "support_menu"}
                    and state.safety_severity == "none")
        if handle.response_id == "DAY_CLARIFY":
            return (state.safety_severity == "none" and (state.mode == "schedule_weather"
                    or is_information_dialogue(state.mode, state.safety_severity)))
        if handle.response_id == 'STORY_GUIDE':
            return (state.mode in {'root_menu', 'menu_ready', 'personal_story_theme',
                                   'fixed_story_menu', 'support_menu', 'schedule_weather', 'game_menu'}
                    and state.substate != 'individual_story_topic'
                    and state.safety_severity == 'none' and state.handset == 'up')
        if handle.response_id == "AGE_ACCEPTED":
            return (state.mode == "exhibition_age_complete" and state.reported_age is not None
                    and state.safety_severity == "none")
        if handle.response_id == "AGE_CLARIFY":
            return state.mode == "exhibition_age_selection" and state.safety_severity == "none"
        if handle.response_id == "STT_BUSY":
            return state.mode in {"exhibition_name_capture", "exhibition_age_selection"} and state.safety_severity == "none"
        if handle.response_id == "NAME_BUTTON_HINT":
            return state.mode == "exhibition_name_capture" and state.safety_severity == "none"
        if handle.response_id == 'TYPED_SCHEDULE' and lease.get('_schedule_public') is True:
            # Only two local no-data templates can acquire this public lease.
            return ((state.profile_ref, state.identity_request_id) == identity_binding
                and (state.mode == 'schedule_weather' or (is_information_dialogue(
                    state.mode, state.safety_severity) and state.dialogue_information_kind == 'schedule')))
        if handle.response_id == "PERSONAL_WELCOME" or handle.response_id in PRIVATE_TYPED_AUDIO_IDS:
            if (handle.response_id in PRIVATE_TYPED_AUDIO_IDS and state.mode != "schedule_weather"
                    and not (is_information_dialogue(state.mode, state.safety_severity)
                             and handle.response_id == 'TYPED_'+str(state.dialogue_information_kind).upper())):
                return False
            capability = "personalize" if handle.response_id in {"PERSONAL_WELCOME", 'TYPED_CARD_DOCTORS'} else "schedule"
            return bool(identity_binding and all(identity_binding)
                and (state.profile_ref,state.identity_request_id) == identity_binding
                and self.application._identity_scope_live(handle.session_id,capability))
        if handle.response_id == "DIALOGUE_OFFER":
            return (state.mode == "bear_dialogue" and state.pending_game_offer is not None
                    and not state.game_offer_ready)
        if handle.response_id == "INITIATIVE_OFFER":
            offer = getattr(state, "pending_initiative", None)
            scope = getattr(self.application, "_dialogue_initiative_scope", lambda _sid: None)(handle.session_id)
            return bool(state.mode == "bear_dialogue" and state.safety_severity == "none"
                        and offer is not None and not offer.ready and scope
                        and scope[2:] == (offer.nonce, "offer")
                        and getattr(self.application.conversation_contexts.get(handle.session_id),
                                    "initiative", None) is offer
                        and "button_1" not in state.expected_inputs)
        if handle.response_id == "DIALOGUE_RECOVERY":
            return state.mode in {"bear_dialogue", "support_intake"} and state.safety_severity == "none"
        if handle.response_id in HELP_AUDIO:
            return (state.mode == "wellbeing_check" and state.safety_severity == "none"
                    and state.audio_open and owns_prompt(state.support_question_kind, handle.response_id))
        if handle.response_id == "CONCERN_GUIDE":
            return state.mode == "support_intake" and state.safety_severity == "concern"
        if handle.response_id == "ACTIVITY_UNAVAILABLE":
            return state.mode == "bear_dialogue" and state.safety_severity == "none"
        if handle.response_id in {"CLINIC_INTRO", "PROCEDURE_PAIN_QUESTION", "PROCEDURE_PAIN_CLARIFY", "PAIN_CLARIFY", "FEAR_CLARIFY"}:
            return state.mode == "bear_dialogue" and state.safety_severity == "none"
        if handle.response_id == "PHRASE_062":
            return state.safety_severity == "none" and (state.mode == "story_pause_announcement"
                or (state.mode == "game_active" and state.substate == "game_exit_confirmation"))
        if handle.response_id == "DIALOGUE_INTRO":
            return state.mode == "bear_dialogue" or (state.mode == "support_intake"
                and is_information_dialogue(state.mode, state.safety_severity))
        if handle.response_id == "DIALOGUE_RETURN":
            return state.mode == "bear_dialogue"
        if handle.response_id == "DIALOGUE_FINISH":
            return (state.mode == "root_menu" or (state.mode == "personal_story_theme"
                and state.scene_menu_phase == "ready" and state.substate != "individual_story_topic"
                and state.safety_severity == "none"))
        if handle.response_id in {"GAME_PRAISE", "GAME_HINT"} and state.game_audio_stage == "playing":
            # Success and retry are spoken over the current visual round, not
            # a new question. A stale lease must never revive a previous run.
            engine = state.game_engine_state
            return (state.mode == "game_active" and state.safety_severity == "none"
                    and state.substate != "game_exit_confirmation" and engine is not None
                    and engine.game_id == state.active_game_id
                    and engine.game_id in {"catch_light", "find_pair", "press_together", "repeat_pattern"})
        if handle.response_id in {"GAME_PROMPT", "GAME_HINT"}:
            return state.mode == "game_active" and state.game_audio_stage == "prompt"
        from .scene_menus import MENU_PCM_MODES, SECTION_PCM_MODES, CATALOGUE_CLARIFY
        if handle.response_id in SECTION_PCM_MODES:
            return state.mode in SECTION_PCM_MODES[handle.response_id] and state.safety_severity == "none"
        if handle.response_id == CATALOGUE_CLARIFY:
            return (lease.get('_catalogue_choice_scope') is not None
                and lease['_catalogue_choice_scope'] == self.application._catalogue_voice_scope(handle.session_id)
                and lease.get('_catalogue_choice_descriptor') == state.scene_menu_descriptor)
        if handle.response_id in MENU_PCM_MODES:
            return state.mode == MENU_PCM_MODES[handle.response_id]
        # A new owned ID does not automatically become a day-menu response.
        return (handle.response_id in {"TYPED_MENU", "TYPED_WEATHER", "TYPED_DATE"}
            and (state.mode == "schedule_weather" or (is_information_dialogue(state.mode, state.safety_severity)
                and handle.response_id == 'TYPED_'+str(state.dialogue_information_kind).upper())))

    def _personal_story_checkpoint_current(self, handle, story_owner, hid_generation) -> bool:
        # A paused lease grants one position update, never renewed PCM authority.
        app = self.application
        paused = app._paused_story_playback.get(handle.session_id)
        return bool(handle.response_id == "PERSONAL_STORY" and paused
            and self.active_session_id == handle.session_id
            and getattr(self, "_capture_hid_fault", None) is None
            and not self._physical_output_faulted()
            and getattr(self, "_hid_generation", 0) == hid_generation
            and app._session_epochs.get(handle.session_id, 0) == handle.generation
            and app._personal_story_scope(handle.session_id, story_owner, checkpoint=True)
            and all(paused.get(key) == value for key, value in {
                "content_id": handle.response_id, "token": handle.token,
                "generation": handle.generation, "playback_id": handle.playback_id,
                "playback_lease": handle.playback_lease}.items()))

    def _browser_private_pcm_available(self) -> bool:
        app = getattr(self, "application", None)
        if app is None or self._closed:
            return False
        from .owned_speech import TYPED_AUDIO_IDS
        scope = (self.active_session_id, app._session_epochs.get(self.active_session_id, 0))
        state = app.canonical_runtime.sessions.get(self.active_session_id)
        if state is not None and state.active_audio_id in TYPED_AUDIO_IDS and state.playback_lease:
            scope += (state.playback_lease,)
        saved = self._browser_pcm_binding
        if saved is None or saved[0] != scope:
            binding = self.hub.owner_binding()
            if binding is None:
                return False
            self._browser_pcm_binding = (scope, binding)
            saved = self._browser_pcm_binding
        # A fresh typed lease may recover; reconnecting cannot retarget prepared PCM.
        return self.hub.owner_binding_current(saved[1])

    def _browser_pcm_play(self, handle: PlaybackHandle, audio: AudioChunk) -> None:
        from .owned_speech import OWNED_PCM_IDS, TYPED_AUDIO_IDS
        from .private_welcome import valid_pcm
        saved = self._browser_pcm_binding
        scope = (handle.session_id, handle.generation)
        if handle.response_id in TYPED_AUDIO_IDS:
            scope += (handle.playback_lease,)
        if (handle.response_id not in OWNED_PCM_IDS or not valid_pcm(audio)
                or not 8000 <= audio.sample_rate <= 96000
                or len(audio.samples) > 300 * audio.sample_rate
                or audio.token != handle.token or audio.session_id != handle.session_id
                or saved is None or saved[0] != scope
                or not self.hub.owner_binding_current(saved[1])):
            raise RuntimeError("private_pcm_invalid_owner")
        state = self.application.canonical_runtime.sessions.get(handle.session_id)
        identity_binding = (state.profile_ref, state.identity_request_id) if state is not None else None
        story_owner = self.application._personal_stories.get(handle.session_id) if handle.response_id == "PERSONAL_STORY" else None
        # The pending welcome must survive draining its preceding ring-stop
        # UART command. It joins cancellable output tasks after that drain.
        self._schedule_notification(
            self._play_browser_pcm_audio(handle, audio, saved[1], identity_binding, story_owner),
            operation="browser_private_pcm", session_id=handle.session_id)

    def _browser_pcm_stream_play(self, handle: PlaybackHandle, stream_aiter, *, on_cue=None) -> None:
        from .owned_speech import OWNED_PCM_IDS, TYPED_AUDIO_IDS
        saved = self._browser_pcm_binding
        scope = (handle.session_id, handle.generation)
        if handle.response_id in TYPED_AUDIO_IDS:
            scope += (handle.playback_lease,)
        if (handle.response_id not in OWNED_PCM_IDS or saved is None
                or saved[0] != scope
                or not self.hub.owner_binding_current(saved[1])):
            raise RuntimeError("private_pcm_invalid_owner")
        state = self.application.canonical_runtime.sessions.get(handle.session_id)
        identity_binding = (state.profile_ref, state.identity_request_id) if state is not None else None
        self._schedule_notification(
            self._play_browser_pcm_stream(handle, stream_aiter, saved[1], identity_binding, on_cue=on_cue),
            operation="browser_private_pcm_stream", session_id=handle.session_id)

    def _browser_pcm_callback_current(self, payload, *, require_delivered=False) -> bool:
        from .owned_speech import OWNED_PCM_IDS
        if self.hardware_mode == "physical" or payload.get("response_id") not in OWNED_PCM_IDS:
            return True
        saved = self._browser_pcm_playback
        if saved is None:
            return False
        handle, binding, identity_binding, story_owner = saved
        identity = {"session_id": handle.session_id, "response_id": handle.response_id,
                    "playback_id": handle.playback_id, "playback_lease": handle.playback_lease,
                    "generation": handle.generation, "token": handle.token}
        return bool(all(payload.get(key) == value for key, value in identity.items())
                    and (not require_delivered or self._browser_pcm_delivered is saved)
                    and self.hub.owner_binding_current(binding)
                    and (handle.response_id != "PERSONAL_STORY" or self.application._personal_stories.get(handle.session_id) is story_owner)
                    and self._pcm_owner_current(handle, identity_binding))

    async def _cleanup_interrupted_browser_offer(self, saved):
        if self._closed or saved is None:
            return False
        handle, binding, identity_binding, _story_owner = saved
        if handle.response_id != "INITIATIVE_OFFER" or self.hub.owner_binding_current(binding):
            return False
        app = self.application
        lease = app._active_audio.get(handle.session_id)
        def owned():
            return (lease is not None and app._active_audio.get(handle.session_id) is lease
                    and self._pcm_owner_current(handle, identity_binding))
        if not owned():
            return False
        self._audio_event_sequence += 1
        result = await app._receive_canonical_event(Event("AudioFailed", handle.session_id,
            self._audio_event_sequence, time.time(), "browser_offer_interrupted", {
                "response_id": handle.response_id, "token": handle.token,
                "generation": handle.generation, "playback_id": handle.playback_id,
                "playback_lease": handle.playback_lease, "error_code": "private_pcm_interrupted",
            }, "interrupted-offer:" + handle.playback_id), _action_guard=owned)
        if result.get("reason") != "initiative_offer_failed":
            return False
        if app._active_audio.get(handle.session_id) is lease:
            app._cancel_audio_timeout(handle.session_id)
            lease["status"] = "failed"
            app._active_audio.pop(handle.session_id, None)
        self._collect_events()
        await self._publish_panel_state()
        return True

    async def _play_browser_pcm_audio(self, handle, audio, binding, identity_binding, story_owner=None):
        task = asyncio.current_task()
        def current():
            return bool(not self._closed and self.hub.owner_binding_current(binding)
                        and (handle.response_id != "PERSONAL_STORY" or self.application._personal_stories.get(handle.session_id) is story_owner)
                        and self._pcm_owner_current(handle, identity_binding))
        try:
            if not current():
                return
            async with self._transport_lock:
                await self._flush_device_commands(timeout=1.0)
            if not current():
                return
            previous = tuple(self._response_audio_tasks)
            for previous_task in previous:
                previous_task.cancel()
            if previous:
                await asyncio.gather(*previous, return_exceptions=True)
            if not current():
                return
            self._response_audio_tasks.add(task)
            self._browser_pcm_playback = (handle, binding, identity_binding, story_owner)
            if story_owner is not None:
                self._browser_story_playback = self._browser_pcm_playback
            self._browser_pcm_delivered = None
            self.playback.active_token = handle.token
            transport_generation = self.playback._generation
            playback = {"session_id": handle.session_id, "response_id": handle.response_id,
                        "playback_id": handle.playback_id, "playback_lease": handle.playback_lease,
                        "generation": handle.generation, "token": handle.token}
            story_position = ({"story_offset_ms": story_owner.offset_ms,
                "story_duration_ms": int(1000 * len(story_owner.audio.samples) / story_owner.audio.sample_rate)}
                if story_owner is not None else {})
            # The owner consumes preceding UART stops before accepting PCM.
            if not await self.hub.send_private(
                    {"type": "stand_state", "state": self.panel_snapshot()}, binding, current):
                return
            for offset in range(0, len(audio.samples), 4096):
                if not current() or transport_generation != self.playback._generation:
                    return
                values = audio.samples[offset:offset + 4096]
                pcm = struct.pack("<" + "h" * len(values), *(round(value * 32767) for value in values))
                if not await self.hub.send_private({
                    "type": "audio_pcm_output", "private": True, "playback": playback,
                    "sample_rate": audio.sample_rate, "token": handle.token,
                    "session_id": handle.session_id, "generation": transport_generation,
                    "first": offset == 0, "final": offset + len(values) == len(audio.samples),
                    **story_position,
                    "data_b64": base64.b64encode(pcm).decode("ascii"),
                }, binding, current):
                    return
            if current() and transport_generation == self.playback._generation:
                self._browser_pcm_delivered = self._browser_pcm_playback
            # Delivery is not playback completion. Only the browser's final
            # source.onended may submit the immutable AudioCompleted identity.
        except asyncio.CancelledError:
            raise
        except Exception:
            if current():
                self._audio_event_sequence += 1
                await self.application.receive_async(Event("AudioFailed", handle.session_id,
                    self._audio_event_sequence, time.time(), "browser_private_pcm", {
                        "response_id": handle.response_id, "token": handle.token,
                        "generation": handle.generation, "playback_id": handle.playback_id,
                        "playback_lease": handle.playback_lease, "error_code": "private_pcm_failed",
                    }, "private-pcm:" + handle.playback_id))
        finally:
            self._response_audio_tasks.discard(task)
            audio = None
            await self._cleanup_interrupted_browser_offer((handle, binding, identity_binding, story_owner))

    async def _play_browser_pcm_stream(self, handle, stream_aiter, binding, identity_binding, *, on_cue=None):
        from .private_welcome import valid_pcm
        task = asyncio.current_task()
        cue_tasks = []
        story_owner = self.application._personal_stories.get(handle.session_id) if handle.response_id == 'PERSONAL_STORY' else None
        story_position = ({'story_offset_ms':story_owner.offset_ms, 'story_duration_ms':None,
                           'story_streaming':True, 'story_duration_limit_ms':180000} if story_owner is not None else {})
        def current():
            return bool(not self._closed and self.hub.owner_binding_current(binding)
                        and self._pcm_owner_current(handle, identity_binding))
        try:
            if not current():
                return
            async with self._transport_lock:
                await self._flush_device_commands(timeout=1.0)
            if not current():
                return
            previous = tuple(self._response_audio_tasks)
            for previous_task in previous:
                previous_task.cancel()
            if previous:
                await asyncio.gather(*previous, return_exceptions=True)
            if not current():
                return
            self._response_audio_tasks.add(task)
            self._browser_pcm_playback = (handle, binding, identity_binding, story_owner)
            if story_owner is not None:
                self._browser_story_playback = self._browser_pcm_playback
            self._browser_pcm_delivered = None
            self.playback.active_token = handle.token
            transport_generation = self.playback._generation
            playback = {"session_id": handle.session_id, "response_id": handle.response_id,
                        "playback_id": handle.playback_id, "playback_lease": handle.playback_lease,
                        "generation": handle.generation, "token": handle.token}
            if not await self.hub.send_private(
                    {"type": "stand_state", "state": self.panel_snapshot()}, binding, current):
                return
            first_frame = True
            sent_any = False
            last_rate = 24000
            stream_started = None
            queued_s = 0.0
            async for chunk_audio, cue_buttons in stream_aiter:
                if not current() or transport_generation != self.playback._generation:
                    return
                if not valid_pcm(chunk_audio):
                    raise RuntimeError("invalid_stream_game_pcm")
                last_rate = chunk_audio.sample_rate
                if stream_started is None:
                    stream_started = self.monotonic_now()
                # Game streams use () for a real segment boundary that
                # restores the full answer frame; None is PCM continuation.
                # Other media keep the historical first/nonempty cue contract.
                game_prompt = handle.response_id in {"GAME_PROMPT", "GAME_HINT"}
                cue_due = cue_buttons is not None if game_prompt else (first_frame or bool(cue_buttons))
                if callable(on_cue) and cue_due:
                    target_at = max(self.monotonic_now(), stream_started + queued_s)
                    stream_started = target_at - queued_s
                    async def _fire_cue(at_t, btns):
                        delay = at_t - self.monotonic_now()
                        if delay > 0:
                            await asyncio.sleep(delay)
                        if current() and transport_generation == self.playback._generation:
                            on_cue(btns)
                    cue_tasks.append(asyncio.create_task(_fire_cue(target_at, cue_buttons)))
                for offset in range(0, len(chunk_audio.samples), 4096):
                    if not current() or transport_generation != self.playback._generation:
                        return
                    values = chunk_audio.samples[offset:offset + 4096]
                    pcm = struct.pack("<" + "h" * len(values), *(round(value * 32767) for value in values))
                    if not await self.hub.send_private({
                        "type": "audio_pcm_output", "private": True, "playback": playback,
                        "sample_rate": chunk_audio.sample_rate, "token": handle.token,
                        "session_id": handle.session_id, "generation": transport_generation,
                        "first": first_frame, "final": False,
                        **story_position,
                        "data_b64": base64.b64encode(pcm).decode("ascii"),
                    }, binding, current):
                        return
                    first_frame = False
                    sent_any = True
                queued_s += len(chunk_audio.samples) / chunk_audio.sample_rate
            if not sent_any:
                raise RuntimeError("empty_game_prompt_stream")
            if current() and transport_generation == self.playback._generation:
                delivered = await self.hub.send_private({
                    "type": "audio_pcm_output", "private": True, "playback": playback,
                    "sample_rate": last_rate, "token": handle.token,
                    "session_id": handle.session_id, "generation": transport_generation,
                    "first": False, "final": True,
                    "stream_end": True,
                    **story_position,
                    "data_b64": base64.b64encode(b"\x00\x00").decode("ascii"),
                }, binding, current)
                if delivered and current() and transport_generation == self.playback._generation:
                    self._browser_pcm_delivered = self._browser_pcm_playback
        except asyncio.CancelledError:
            for ct in cue_tasks:
                ct.cancel()
            raise
        except Exception:
            for ct in cue_tasks:
                ct.cancel()
            if current():
                self._audio_event_sequence += 1
                await self.application.receive_async(Event("AudioFailed", handle.session_id,
                    self._audio_event_sequence, time.time(), "browser_private_pcm", {
                        "response_id": handle.response_id, "token": handle.token,
                        "generation": handle.generation, "playback_id": handle.playback_id,
                        "playback_lease": handle.playback_lease, "error_code": "private_pcm_failed",
                    }, "private-pcm:" + handle.playback_id))
        finally:
            if hasattr(stream_aiter, "aclose"):
                with contextlib.suppress(Exception):
                    await stream_aiter.aclose()
            self._response_audio_tasks.discard(task)

    def _headless_pcm_stream_play(self, handle: PlaybackHandle, stream_aiter, *, on_cue=None) -> None:
        from .owned_speech import OWNED_PCM_IDS
        if handle.response_id not in OWNED_PCM_IDS:
            raise RuntimeError("private_pcm_invalid_owner")
        state = self.application.canonical_runtime.sessions.get(handle.session_id)
        identity_binding = (state.profile_ref, state.identity_request_id) if state is not None else None
        previous = tuple(self._response_audio_tasks)
        task = asyncio.create_task(
            self._play_pcm_stream_audio(handle, stream_aiter, previous, identity_binding,
                hid_generation=getattr(self, "_hid_generation", 0), on_cue=on_cue),
            name="mishka-private-pcm-stream",
        )
        self._response_audio_tasks.add(task)
        if handle.response_id == 'PERSONAL_STORY':
            self._story_pause_requested = False
            self._active_story_task, self._active_story_id = task, handle.response_id
        def observe(done):
            self._response_audio_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(observe)

    async def _play_pcm_stream_audio(self, handle: PlaybackHandle, stream_aiter, previous=(),
                                     identity_binding=None, *, hid_generation=None, on_cue=None):
        from .private_welcome import valid_pcm
        from .s2s import PCMPlaybackResult
        story_owner = self.application._personal_stories.get(handle.session_id) if handle.response_id == 'PERSONAL_STORY' else None
        offset_samples = (int(story_owner.offset_ms * story_owner.audio.sample_rate / 1000)
                          if story_owner is not None else 0)
        def current():
            return bool((hid_generation is None or getattr(self, "_hid_generation", 0) == hid_generation)
                and self._pcm_owner_current(handle, identity_binding))
        async def report(kind):
            if not current():
                return
            self._audio_event_sequence += 1
            payload = {"response_id": handle.response_id, "token": handle.token,
                       "generation": handle.generation, "playback_id": handle.playback_id,
                       "playback_lease": handle.playback_lease}
            if kind == "AudioFailed":
                payload["error_code"] = "private_pcm_failed"
            await self.application.receive_async(Event(kind, handle.session_id,
                self._audio_event_sequence, time.time(), "physical_audio", payload,
                "private-pcm:" + handle.playback_id))
        def diagnostic(code):
            recorder = getattr(self.application, "record_audio_diagnostic", None)
            if callable(recorder):
                recorder(code, session_id=handle.session_id, response_id=handle.response_id)
        async def drain(work, *, cancel=False):
            if cancel and not work.done():
                work.cancel()
            interrupted = False
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    interrupted |= bool(asyncio.current_task().cancelling())
                except Exception:
                    break
            with contextlib.suppress(asyncio.CancelledError, Exception):
                work.result()
            return interrupted
        journal_handle = None
        try:
            if not current():
                return
            for task in previous:
                task.cancel()
            if previous:
                await asyncio.gather(*previous, return_exceptions=True)
            if not current():
                return
            journal_handle = self._journal_playback_capture(handle)
            self.playback.active_token = handle.token
            self._panel_pcm_owner = (handle, asyncio.current_task())
            diagnostic("private_pcm_started")
            play_stream = getattr(self.playback, "play_stream", None)
            if not callable(play_stream):
                raise RuntimeError("private_pcm_stream_unsupported")
            cues_by_idx: dict[int, tuple[int, ...] | None] = {}
            game_prompt = handle.response_id in {"GAME_PROMPT", "GAME_HINT"}
            sent_any = False

            async def audio_chunks():
                nonlocal sent_any
                idx = 0
                iterator = stream_aiter.__aiter__()
                async def checked_next():
                    if not current():
                        return None
                    try:
                        chunk_audio, cue_buttons = await anext(iterator)
                    except StopAsyncIteration:
                        return None
                    if not current():
                        return None
                    # The exact strict scan can exceed the DAC buffer. Validate
                    # one next chunk while the previous chunk is being written.
                    check = asyncio.get_running_loop().run_in_executor(
                        self._audio_executor, valid_pcm, chunk_audio)
                    try:
                        valid = await asyncio.shield(check)
                    except asyncio.CancelledError:
                        await drain(check)
                        raise
                    if not current():
                        return None
                    if not valid:
                        raise RuntimeError("invalid_stream_game_pcm")
                    return chunk_audio, cue_buttons
                pending = asyncio.create_task(checked_next())
                try:
                    while current():
                        item = await asyncio.shield(pending)
                        if item is None or not current():
                            return
                        chunk_audio, cue_buttons = item
                        pending = asyncio.create_task(checked_next())
                        cues_by_idx[idx] = None if cue_buttons is None else tuple(cue_buttons)
                        idx += 1
                        sent_any = True
                        yield replace(chunk_audio, token=handle.token, session_id=handle.session_id,
                                      generation_id=handle.generation)
                finally:
                    if await drain(pending, cancel=True):
                        raise asyncio.CancelledError

            # Only personal-story playback on the native DAC switches its
            # animation on write. Game and menu cues keep their dispatch clock.
            wait_for_write = (story_owner is not None and callable(on_cue)
                              and isinstance(self.playback, SoundDevicePlaybackController))

            def first_story_write():
                if (current() and self.application._personal_stories.get(handle.session_id) is story_owner
                        and not story_owner.closed and not story_owner.failed):
                    on_cue(())

            async def on_chunk(idx, _audio):
                if idx == 0 and handle.response_id in {"GAME_PROMPT", "GAME_HINT"} and current():
                    self.application._game_audio_started(
                        handle.session_id, handle.playback_id, handle.playback_lease, handle.generation)
                btns = cues_by_idx.pop(idx, None)
                cue_due = btns is not None if game_prompt else (idx == 0 or bool(btns))
                if not wait_for_write and callable(on_cue) and cue_due and current():
                    on_cue(btns if game_prompt else tuple(btns or ()))

            async with contextlib.aclosing(audio_chunks()) as chunks:
                options = {"on_first_pcm_written": first_story_write} if wait_for_write else {}
                result = await play_stream(chunks, on_chunk=on_chunk, owner_current=current, **options)
            if (story_owner is not None and isinstance(result, PCMPlaybackResult)
                    and getattr(self, '_story_pause_requested', False)
                    and self._personal_story_checkpoint_current(handle, story_owner, hid_generation)):
                self._story_pause_requested = False
                position = offset_samples + result.written_samples
                total = story_owner.available_samples
                tail = max(2, int(story_owner.audio.sample_rate * .003)) if story_owner.complete else 0
                if not offset_samples <= position <= total + tail:
                    raise RuntimeError('personal_story_progress_invalid')
                position = min(position, total)
                return {'story_id':'PERSONAL_STORY',
                        'offset_ms':int(position * 1000 / story_owner.audio.sample_rate)}
            completed = (sent_any and isinstance(result, PCMPlaybackResult) and result.completed)
            if not current():
                return
            if not completed:
                self._journal_playback_state(journal_handle, 'failed')
                diagnostic("private_pcm_incomplete")
                await report("AudioFailed")
                return
            self._journal_playback_state(journal_handle, 'completed')
            diagnostic("private_pcm_finished")
            await report("AudioCompleted")
        except asyncio.CancelledError:
            self._journal_playback_state(journal_handle, 'cancelled')
            raise
        except Exception:
            if current():
                self._journal_playback_state(journal_handle, 'failed')
                diagnostic("private_pcm_failed")
                try:
                    await report("AudioFailed")
                except Exception:
                    pass
        finally:
            if self._panel_pcm_owner and self._panel_pcm_owner[1] is asyncio.current_task():
                self._panel_pcm_owner = None
            aclose = getattr(stream_aiter, "aclose", None)
            if callable(aclose):
                closing = asyncio.ensure_future(aclose())
                if await drain(closing) or closing.cancelled():
                    raise asyncio.CancelledError

    def _owns_quiet_hint_marker(self, sid, lease):
        app = self.application
        state = app.canonical_runtime.sessions.get(sid)
        return bool(self.hardware_mode == 'physical' and self.active_session_id == sid
            and type(self.playback) is _HeadlessTurnTakingPlaybackController
            and type(self.audio_output) is HeadlessAudioOutput and app.audio is self.audio_output
            and self.audio_output.on_pcm_play == self._headless_pcm_play
            and state is not None and state.mode == 'bear_dialogue' and state.handset == 'up'
            and state.safety_severity == 'none' and state.audio_open and not state.interaction_idle
            and not state.pending_game_offer and not state.pending_initiative
            and state.active_audio_id == 'DIALOGUE_RECOVERY' and state.playback_lease == lease
            and getattr(state, '_native_quiet_hint_lease', None) == (
                lease, app._session_epochs.get(sid, 0), app._profile_context_generations.get(sid, 0)))

    def _native_unwritten_quiet_hint(self, sid, lease):
        if (not self._owns_quiet_hint_marker(sid, lease)
                or not self._native_duplex_ready() or not self._headless_audio_accepting()):
            return False
        registered = self.application._active_audio.get(sid)
        if registered is None:
            # Rendering has not acquired the speaker. Any other output
            # already using it keeps the normal overlap policy.
            return not self._headless_output_owners
        pending = self._quiet_hint_first_content
        if not pending or pending[0] != registered.get('playback_id') or registered.get('playback_lease') != lease:
            return False
        marker = pending[1]
        return not marker.started.is_set() and not (self._headless_output_owners - {marker.output_owner})

    def _headless_pcm_play(self, handle: PlaybackHandle, audio: AudioChunk) -> None:
        from .owned_speech import OWNED_PCM_IDS
        if (handle.response_id not in OWNED_PCM_IDS or audio.token != handle.token
                or audio.session_id != handle.session_id or not audio.samples):
            raise RuntimeError("private_pcm_invalid_owner")
        state = self.application.canonical_runtime.sessions.get(handle.session_id)
        identity_binding = (state.profile_ref, state.identity_request_id) if state is not None else None
        previous = tuple(self._response_audio_tasks)
        story_owner = (self.application._personal_stories.get(handle.session_id)
                       if handle.response_id in {"PERSONAL_STORY", "PERSONAL_STORY_STARTING"} else None)
        marker = None
        if self._owns_quiet_hint_marker(handle.session_id, handle.playback_lease):
            marker = self._quiet_hint_first_content = (handle.playback_id, _QuietHintFirstContentWrite())
        task = asyncio.create_task(self._play_pcm_audio(handle, audio, previous, identity_binding,
            hid_generation=getattr(self, "_hid_generation", 0), story_owner=story_owner,
            before_first_content_write=marker[1] if marker is not None else None),
            name="mishka-private-pcm")
        self._response_audio_tasks.add(task)
        if handle.response_id == "PERSONAL_STORY":
            self._story_pause_requested = False
            self._active_story_task, self._active_story_id = task, handle.response_id
        def observe(done):
            self._response_audio_tasks.discard(done)
            if marker is not None and self._quiet_hint_first_content is marker:
                self._quiet_hint_first_content = None
            if not done.cancelled():
                # Never retain or report exception messages from private PCM.
                done.exception()
        task.add_done_callback(observe)

    async def _play_pcm_audio(self, handle: PlaybackHandle, audio: AudioChunk,
                              previous=(), identity_binding=None, *, hid_generation=None,
                              story_owner=None, before_first_content_write=None):
        def current():
            return bool((hid_generation is None or getattr(self, "_hid_generation", 0) == hid_generation)
                and self._pcm_owner_current(handle, identity_binding)
                and (handle.response_id not in {"PERSONAL_STORY", "PERSONAL_STORY_STARTING"}
                     or self.application._personal_stories.get(handle.session_id) is story_owner))
        async def report(kind):
            if not current():
                return
            self._audio_event_sequence += 1
            payload = {"response_id": handle.response_id, "token": handle.token,
                       "generation": handle.generation, "playback_id": handle.playback_id,
                       "playback_lease": handle.playback_lease}
            if kind == "AudioFailed":
                payload["error_code"] = "private_pcm_failed"
            await self.application.receive_async(Event(kind, handle.session_id,
                self._audio_event_sequence, time.time(), "physical_audio", payload,
                "private-pcm:" + handle.playback_id))
        def diagnostic(code):
            recorder = getattr(self.application, "record_audio_diagnostic", None)
            if callable(recorder):
                recorder(code, session_id=handle.session_id, response_id=handle.response_id)
        journal_handle = None
        started_cue = False
        try:
            # Registration may follow the synchronous port call before yield.
            # Stale PCM must never cancel a newer owner's playback.
            if not current():
                return
            for task in previous:
                task.cancel()
            if previous:
                await asyncio.gather(*previous, return_exceptions=True)
            if not current():
                return
            journal_handle = self._journal_playback_capture(handle)
            self.playback.active_token = handle.token
            self._panel_pcm_owner = (handle, asyncio.current_task())
            diagnostic("private_pcm_started")
            play_owned = getattr(self.playback, "play_owned_pcm", None)
            if not callable(play_owned):
                raise RuntimeError("private_pcm_guard_unavailable")
            if handle.response_id == "PERSONAL_STORY":
                from .s2s import PCMPlaybackResult
                offset = int(story_owner.offset_ms * audio.sample_rate / 1000)
                result = await play_owned(audio, current, start_position_samples=offset,
                    **self._journal_started_kwargs(play_owned, journal_handle, current))
                if not isinstance(result, PCMPlaybackResult):
                    raise RuntimeError("personal_story_progress_unavailable")
                if (getattr(self, "_story_pause_requested", False)
                        and self._personal_story_checkpoint_current(handle, story_owner, hid_generation)):
                    self._story_pause_requested = False
                    total = len(story_owner.audio.samples)
                    if not offset <= result.position_samples <= total:
                        raise RuntimeError("personal_story_progress_invalid")
                    return {"story_id": "PERSONAL_STORY",
                            "offset_ms": int(result.position_samples * 1000 / audio.sample_rate)}
                completed = result.completed
            else:
                if handle.response_id in {"GAME_PROMPT", "GAME_HINT"}:
                    def started():
                        if current():
                            self._journal_playback_state(journal_handle, 'started')
                            self.application._game_audio_started(handle.session_id, handle.playback_id,
                                handle.playback_lease, handle.generation)
                    result = await play_owned(audio, current, on_started=started)
                elif handle.response_id == "PERSONAL_STORY_STARTING" and story_owner is not None:
                    def cue_started():
                        nonlocal started_cue
                        if current():
                            started_cue = True
                            self._journal_playback_state(journal_handle, "started")
                            pads = (getattr(self.playback, "leading_silence_ms", 0)
                                    + getattr(self.playback, "trailing_silence_ms", 0))
                            story_owner.cue_until = (self.application.monotonic_now()
                                + len(audio.samples) / audio.sample_rate + pads / 1000)
                    result = await play_owned(audio, current, on_started=cue_started)
                else:
                    options = self._journal_started_kwargs(play_owned, journal_handle, current)
                    if before_first_content_write is not None:
                        options["before_first_content_write"] = before_first_content_write
                    result = await play_owned(audio, current, **options)
                from .s2s import PCMPlaybackResult
                completed = (result.completed if isinstance(result, PCMPlaybackResult)
                             else bool(getattr(self.playback, "last_playback_completed", False)))
            if not current():
                return
            if not completed:
                self._journal_playback_state(journal_handle, 'failed')
                diagnostic("private_pcm_incomplete")
                await report("AudioFailed")
                return
            self._journal_playback_state(journal_handle, 'completed')
            diagnostic("private_pcm_finished")
            await report("AudioCompleted")
        except asyncio.CancelledError:
            self._journal_playback_state(journal_handle, 'cancelled')
            # Backend cancellation owns its stream cleanup. Never stop shared
            # playback here: a newer owner may already be using it.
            raise
        except Exception:
            if current():
                self._journal_playback_state(journal_handle, 'failed')
                diagnostic("private_pcm_failed")
                try:
                    await report("AudioFailed")
                except Exception:
                    pass
        finally:
            if self._panel_pcm_owner and self._panel_pcm_owner[1] is asyncio.current_task():
                self._panel_pcm_owner = None
            if started_cue:
                story_owner.cue_finished.set()

    def _headless_asset_play(self, response_id: str, asset_id: str, token: int, offset_ms: int = 0,
                             handle: PlaybackHandle | None = None) -> None:
        """Play an immutable canonical WAV through the physical speaker."""
        self._cancel_response_audio()
        is_story = response_id in self.stories or response_id.startswith("placeholder:fixed_story:")
        self._story_pause_requested = False if is_story else getattr(self, "_story_pause_requested", False)
        session_id = handle.session_id if handle is not None else self.active_session_id
        task = asyncio.create_task(
            self._play_asset_audio(session_id, response_id, asset_id, token, int(offset_ms), handle),
            name=f"mishka-asset-audio-{response_id}",
        )
        self._response_audio_tasks.add(task)
        if is_story:
            self._active_story_task = task
            self._active_story_id = response_id
        task.add_done_callback(
            lambda done: self._observe_detached_audio_task(
                done, self._response_audio_tasks, operation="asset_audio",
                session_id=session_id,
            )
        )

    async def _pause_story_playback(self):
        task = getattr(self, "_active_story_task", None)
        if task is None or task.done():
            return
        self._story_pause_requested = True
        if self._active_story_id == 'PERSONAL_STORY':
            owner = self.application._personal_stories.get(self.active_session_id)
            if owner is not None:owner.changed.set()
        await self.playback.stop()
        return await task

    async def _resume_story_playback(self):
        return

    def _journal_playback_capture(self, handle, *, recorded=False, rendered=None):
        app = self.application
        if handle is None or getattr(app, '_dialogue_journal', None) is None:
            return None
        try:
            captured = app._journal_audio_capture(handle)
            asset = app.voice_manifest.resolve(handle.response_id) if recorded else None
            text = None
            if isinstance(asset, dict) and isinstance(rendered, bytes):
                import hashlib
                if hashlib.sha256(rendered).hexdigest() == asset.get('asset_sha256'):
                    text = asset.get('transcript')
                elif captured is not None:
                    # The planned catalogue phrase is not the bytes dispatched.
                    self._journal_playback_state(captured, 'cancelled')
                    captured = None
            if captured is None:
                label = None
                if recorded and handle.response_id in self.stories:
                    title = self.stories[handle.response_id].get('title', 'Записанная сказка')
                    label = f'{title}: точный текст записи недоступен'
                elif recorded and handle.response_id in {'RINGTONE', 'WELCOME_RING'}:
                    label = 'Звонок трубки'
                app._journal_audio_plan(handle.session_id, handle.response_id, text,
                    'recorded' if recorded else 'generated', private=not recorded, label=label)
                captured = app._journal_audio_capture(handle)
            self._journal_playback_state(captured, 'dispatch_started')
            return captured
        except Exception:
            return None

    def _journal_playback_state(self, captured, state):
        if captured is not None:
            try:
                self.application._journal_audio_state(captured, state)
            except Exception:
                pass  # An optional operator journal never owns playback.

    def _journal_started_kwargs(self, play, captured, current):
        if captured is None:
            return {}
        import inspect
        try:
            parameters = inspect.signature(play).parameters
        except (TypeError, ValueError):
            return {}
        if 'on_started' not in parameters:
            return {}
        def started():
            if current():
                self._journal_playback_state(captured, 'started')
        return {'on_started': started}

    @staticmethod
    def _playback_lifecycle_identity(handle: PlaybackHandle | None) -> dict[str, Any]:
        if handle is None:
            return {}
        return {
            "session_id": handle.session_id, "generation": handle.generation,
            "playback_id": handle.playback_id, "playback_lease": handle.playback_lease,
        }

    async def _play_asset_audio(self, session_id: str, response_id: str, asset_id: str, token: int,
                                offset_ms: int = 0, handle: PlaybackHandle | None = None) -> None:
        hid_generation = getattr(self, "_hid_generation", 0)
        physical = getattr(self, "hardware_mode", None) == "physical"
        def current():
            if (getattr(self, "_capture_hid_fault", None) is not None
                    or self._physical_output_faulted()
                    or getattr(self, "_hid_generation", 0) != hid_generation):
                return False
            if not physical:
                return True  # Preserve simulator/legacy audio port behavior.
            if handle is None or self.active_session_id != session_id:
                return False
            lease = self.application._active_audio.get(session_id)
            state = self.application.canonical_runtime.sessions.get(session_id)
            return bool(lease and state and state.interaction_open
                and self.application._session_epochs.get(session_id, 0) == handle.generation
                and state.active_audio_id == response_id and state.playback_lease == handle.playback_lease
                and all(lease.get(key) == value for key, value in {
                    "content_id": response_id, "token": token, "generation": handle.generation,
                    "playback_id": handle.playback_id, "playback_lease": handle.playback_lease}.items()))
        def checkpoint_current():
            # Pause changes the canonical active lease to its announcement.
            # The retained old lease grants only one checkpoint, never PCM.
            if not physical:
                return current()
            state = self.application.canonical_runtime.sessions.get(session_id)
            paused = self.application._paused_story_playback.get(session_id)
            return bool(handle and paused and state and state.interaction_open
                and state.mode in {"story_pause_announcement", "story_paused"}
                and state.active_story_id == response_id
                and self.active_session_id == session_id
                and getattr(self, "_capture_hid_fault", None) is None
                and not self._physical_output_faulted()
                and getattr(self, "_hid_generation", 0) == hid_generation
                and self.application._session_epochs.get(session_id, 0) == handle.generation
                and all(paused.get(key) == value for key, value in {
                    "content_id": response_id, "token": token, "generation": handle.generation,
                    "playback_id": handle.playback_id, "playback_lease": handle.playback_lease}.items()))
        is_story = response_id in self.stories or response_id.startswith("placeholder:fixed_story:")
        def pause_owned():
            return bool(is_story and getattr(self, "_story_pause_requested", False) and checkpoint_current())
        def remember_position(position, start_sample, total, rate):
            # Report only the retained lease's position. No authority to play is implied.
            if not start_sample <= position <= total:
                raise RuntimeError("physical_asset_progress_invalid")
            self._story_pause_requested = False
            checkpoint_ms = int(position * 1000 / rate)
            self.commands.append({"at": time.time(), "type": "story_audio_paused", "story_id": response_id, "offset_ms": checkpoint_ms})
            self.application._mark_audio_effect_lifecycle(response_id, "paused", **HardwareIntegrationStand._playback_lifecycle_identity(handle))
            return {"story_id": response_id, "offset_ms": checkpoint_ms}
        journal_handle = None
        try:
            if not current() and not pause_owned():
                return
            path = Path(asset_id).expanduser()
            if not path.is_absolute():
                project_root = Path(__file__).resolve().parents[2]
                candidates = (
                    project_root / path,
                    project_root / "content" / "audio" / path,
                    project_root / "content" / path,
                )
                path = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
            rendered = await self._offload_audio(path.read_bytes)
            if not current() and not pause_owned():
                return
            with wave.open(BytesIO(rendered), "rb") as source:
                rate = source.getframerate()
                channels = source.getnchannels()
                width = source.getsampwidth()
                raw_pcm = source.readframes(source.getnframes())
            if channels != 1 or width != 2 or not raw_pcm:
                raise ValueError("canonical WAV must be mono PCM16")
            if (physical and response_id == "WELCOME_RING" and not offset_ms
                    and getattr(self.application.audio, "recorded_start_callback", False)
                    and self.settings.venue_context == "clinical"):
                # Cold greeting owns the full clinical onboarding intro budget.
                # Quiet-to-handset transitions use one clean audible strike so
                # the opening line starts right as the bell resonance decays.
                from .handset_ring import STRIKE_END, approved_welcome, taper_pcm16_tail
                if approved_welcome(rendered):
                    owner = self.application.canonical_runtime.sessions.get(session_id)
                    if owner is not None and owner.mode == "voice_welcome":
                        raw_pcm = raw_pcm[:round(CLINICAL_INTRO_SECONDS * rate) * width]
                        self.application._active_audio[session_id]["_clinical_intro"] = True
                    else:
                        raw_pcm = taper_pcm16_tail(raw_pcm[:STRIKE_END * width], rate)
            total = len(raw_pcm) // width
            start_sample = min(total, max(0, int(int(offset_ms) * rate / 1000)))
            if not current():
                return remember_position(start_sample, start_sample, total, rate) if pause_owned() else None
            samples = await self._decode_recorded_pcm(raw_pcm)
            # A pause can retain only the start offset while decoding, before
            # any native write. Hangup, replacement or a lost endpoint retains nothing.
            if not current():
                return remember_position(start_sample, start_sample, total, rate) if pause_owned() else None
            journal_handle = self._journal_playback_capture(handle, recorded=True, rendered=rendered)
            self.playback.active_token = int(token)
            self.commands.append({
                "at": time.time(), "type": "asset_audio_play", "response_id": response_id,
                "asset_id": str(path), "samples": len(samples) - start_sample, "rate": rate,
                "token": int(token), "offset_ms": int(offset_ms),
            })
            self.application._mark_audio_effect_lifecycle(response_id, "playing", **HardwareIntegrationStand._playback_lifecycle_identity(handle))
            recorder = getattr(self.application, "record_audio_diagnostic", None)
            if callable(recorder):
                recorder("audio_playback_started", session_id=session_id, response_id=response_id,
                         content_id=response_id, asset_ref=str(path), playback_id=f"{session_id}:{response_id}:{token}")
            audio = AudioChunk(samples[start_sample:], rate, int(token), session_id)
            guarded_play = getattr(self.playback, "play_recorded_pcm", None)
            if not callable(guarded_play):
                guarded_play = getattr(self.playback, "play_owned_pcm", None)
            from .s2s import PCMPlaybackResult
            result = None
            if callable(guarded_play):
                options = self._journal_started_kwargs(guarded_play, journal_handle, current)
                if (physical and not start_sample and response_id in {"RINGTONE", "WELCOME_RING"}
                        and isinstance(self.playback, SoundDevicePlaybackController)):
                    from .handset_ring import RingOutput, invitation_windows
                    def lifted():
                        owner = self.application.canonical_runtime.sessions.get(session_id)
                        return bool(owner and owner.handset == "up" and owner.safety_severity == "none")
                    invitation = response_id == "RINGTONE"
                    self._ring_count = getattr(self, "_ring_count", 0) + 1
                    self._ring_epoch = (session_id, handle.generation)
                    self._ring_output = options["phone_ring"] = RingOutput(
                        index=self._ring_count, lifted=lifted if invitation else None,
                        windows=invitation_windows(rendered) if invitation else (),
                        total_frames=len(samples))
                if response_id == "PHRASE_008" and handle is not None:
                    journal_started = options.get("on_started")
                    def root_started():
                        if current():
                            if journal_started:
                                journal_started()
                            self.application._schedule_menu_tutorial_steps(
                                session_id, token, int(1000 * len(samples) / rate))
                    options["on_started"] = root_started
                result = await guarded_play(audio, current, start_position_samples=start_sample, **options)
                if options.get("phone_ring") and current() and getattr(result, "completed", False):
                    options["phone_ring"].finished()
                if physical and not isinstance(result, PCMPlaybackResult):
                    raise RuntimeError("physical_asset_progress_unavailable")
            elif physical:
                raise RuntimeError("physical_asset_guard_unavailable")
            else:
                self.playback.start_position_samples = start_sample
                await self.playback.play(audio)
            completed = (result.completed if isinstance(result, PCMPlaybackResult)
                         else bool(getattr(self.playback, "last_playback_completed", True)))
            if pause_owned():
                position = (result.position_samples if isinstance(result, PCMPlaybackResult)
                            else int(getattr(self.playback, "position_samples", start_sample)))
                return remember_position(position, start_sample, len(samples), rate)
            if not current():
                return
            if not completed:
                raise RuntimeError("physical_asset_playback_incomplete")
            self._journal_playback_state(journal_handle, 'completed')
            self.application._mark_audio_effect_lifecycle(response_id, "finished", **HardwareIntegrationStand._playback_lifecycle_identity(handle))
            if callable(recorder):
                recorder("audio_playback_finished", session_id=session_id, response_id=response_id,
                         content_id=response_id, asset_ref=str(path), playback_id=f"{session_id}:{response_id}:{token}")
            # Physical playback owns completion for fixed stories.  Without
            # this event the canonical state would remain PLAYING forever;
            # browser playback reports the same event through its observer.
            if (response_id in self.stories
                    or response_id.startswith("placeholder:fixed_story:")
                    or response_id.startswith("PHRASE_")
                    or response_id in {"RINGTONE", "WELCOME_RING"}):
                self._audio_event_sequence += 1
                if handle is None:
                    return
                await self.application.receive_async(
                    Event("AudioCompleted", session_id, self._audio_event_sequence,
                          time.time(), "physical_audio",
                          {"response_id": response_id, "token": int(token),
                           "playback_lease": handle.playback_lease,
                           "generation": handle.generation,
                           "playback_id": handle.playback_id},
                          f"audio-complete:{handle.playback_id}"),
                )
                self._collect_events()
        except asyncio.CancelledError:
            self._journal_playback_state(journal_handle, 'cancelled')
            self.application._mark_audio_effect_lifecycle(response_id, "cancelled", **HardwareIntegrationStand._playback_lifecycle_identity(handle))
            recorder = getattr(self.application, "record_audio_diagnostic", None)
            if callable(recorder):
                recorder("audio_playback_cancelled", session_id=session_id, response_id=response_id,
                         content_id=response_id, asset_ref=asset_id, playback_id=f"{session_id}:{response_id}:{token}")
            raise
        except Exception as exc:
            if not current():
                return
            self._journal_playback_state(journal_handle, 'failed')
            self.application._mark_audio_effect_lifecycle(response_id, "failed", reason=type(exc).__name__, **HardwareIntegrationStand._playback_lifecycle_identity(handle))
            recorder = getattr(self.application, "record_audio_diagnostic", None)
            if callable(recorder):
                recorder("audio_playback_failed", session_id=session_id, response_id=response_id,
                         content_id=response_id, asset_ref=asset_id, error=type(exc).__name__, detail=str(exc)[:200],
                         playback_id=f"{session_id}:{response_id}:{token}")
            self.errors.append({
                "at": time.time(), "stage": "asset_playback", "response_id": response_id,
                "asset_id": asset_id, "error": type(exc).__name__, "detail": str(exc)[:200],
            })
            if not (response_id in self.stories
                    or response_id.startswith("placeholder:fixed_story:")
                    or response_id.startswith("PHRASE_")
                    or response_id in {"RINGTONE", "WELCOME_RING"}):
                return
            self._audio_event_sequence += 1
            if handle is None:
                return
            await self.application.receive_async(
                Event("AudioFailed", session_id, self._audio_event_sequence, time.time(),
                      "physical_audio",
                      {"response_id": response_id, "token": int(token),
                       "playback_lease": handle.playback_lease,
                       "generation": handle.generation,
                       "playback_id": handle.playback_id,
                       "error_code": "audio_playback_failed"},
                      f"audio-failed:{handle.playback_id}"),
            )

    def _physical_output_faulted(self) -> bool:
        if getattr(self, "_lighting_fault", None) is not None:
            return True
        if getattr(self, "hardware_mode", None) != "physical":
            return False
        diagnostics = getattr(getattr(self, "lighting_output", None), "diagnostics", None)
        if not callable(diagnostics):
            return False
        try:
            return not diagnostics().get("output_ready", True)
        except Exception:
            return True

    def _on_lighting_fault(self, output, diagnostic) -> None:
        # Called on the sole serial writer. The latch revokes already-issued
        # capture/playback guards before scheduling any asynchronous teardown.
        if (output is not getattr(self, "lighting_output", None) or getattr(self, "_closed", False)
                or getattr(output, "_closing", False) or getattr(output, "_closed", False)):
            return
        if getattr(self, "_lighting_fault", None) is not None:
            return
        self._guardian_revoke_native_owner()
        self._lighting_fault_generation = getattr(self, "_lighting_fault_generation", 0) + 1
        diag = diagnostic if isinstance(diagnostic, dict) else {}
        fault = {"owner_generation": self._lighting_fault_generation,
                 "output_generation": diag.get("generation"),
                 "stage": "physical_lighting_loss",
                 "diagnostic_stage": diag.get("stage"),
                 "cause_type": diag.get("cause_type"),
                 "errno": diag.get("errno"),
                 "at_monotonic": time.monotonic()}
        self._lighting_fault = fault
        loop = getattr(self, "_physical_loop", None) or getattr(self, "_lighting_owner_loop", None)
        if loop is None or loop.is_closed():
            return
        scope = self._lighting_fault_cleanup_scope = (output, fault, self.active_session_id)
        runtime = getattr(getattr(self, "application", None), "canonical_runtime", None)
        state = runtime.sessions.get(scope[2]) if runtime is not None else None
        self._lighting_fault_cleanup_state = weakref.ref(state) if state is not None else None
        self._lighting_fault_future = asyncio.run_coroutine_threadsafe(
            self._handle_lighting_fault(*scope), loop)
        self._lighting_fault_future.add_done_callback(self._observe_lighting_fault_cleanup)

    def _lighting_fault_session_current(self, sid) -> bool:
        current = self.application.canonical_runtime.sessions.get(sid)
        ref = self._lighting_fault_cleanup_state
        return current is None if ref is None else ref() is not None and ref() is current

    def _observe_lighting_fault_cleanup(self, done) -> None:
        if done.cancelled():
            return
        try:
            done.result()
        except Exception:
            self.errors.append({"at": time.time(), "stage": "physical_lighting_loss",
                                "error_code": "lighting_cleanup_failed"})

    async def _handle_lighting_fault(self, output, fault, sid: str) -> None:
        if (getattr(self, "_closed", False) or self._lighting_fault is not fault
                or self.lighting_output is not output):
            return
        app = self.application
        self._cancel_response_audio(); self._cancel_story_audio()
        app._cancel_game_timer(sid); app._cancel_welcome_timer(sid)
        app._cancel_menu_tutorial(sid); app._cancel_lighting_wave(sid)
        app._cancel_owned_text(sid)
        # Capture queues are revoked synchronously on the owner loop. The
        # potentially blocking device stop is bounded and kept off that loop.
        self._capture_generation = getattr(self, "_capture_generation", 0) + 1
        capture, playback = self.audio_input, self.playback
        task, self._headless_audio_task = self._headless_audio_task, None
        self._headless_audio_queue = None
        if task is not None:
            task.cancel(); task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        self._headless_audio_status = {"state": "unavailable", "error_code": "lighting_unavailable"}
        try:
            # Losing light before the first visitor must not manufacture
            # an ACTIVE stop session that then prevents startup maintenance.
            # The hardware latch and audio cleanup apply in both cases.
            session_active = sid in app.canonical_runtime.sessions
            logger.warning(
                "physical lighting fault latched stage=%s cause=%s errno=%s session_active=%s",
                (fault.get("diagnostic_stage") or fault.get("stage")) if isinstance(fault, dict) else None,
                fault.get("cause_type") if isinstance(fault, dict) else None,
                fault.get("errno") if isinstance(fault, dict) else None,
                session_active,
            )
            if getattr(self, "_usb", None) and not session_active:
                return
            # A lighting-device failure is a generic hardware fault, not an
            # invented HID edge. This transition preserves any urgent incident.
            await app._receive_canonical_event(Event("HardwareDisconnected", sid,
                fault["owner_generation"], time.time(), "physical_lighting_loss", {},
                "lighting-loss:" + str(fault["owner_generation"])))
        except LightingFaultLatchedError:
            # SAFE_STOP's lit frame is deliberately forbidden by the physical
            # fault latch. Canonical fault/epoch transition already committed.
            pass
        finally:
            def owns_fault():
                return (not self._closed and self._lighting_fault is fault
                        and self.lighting_output is output and self.application is app)
            if owns_fault():
                app._cancel_game_timer(sid); app._invalidate_audio_lease(sid)
            async def stop_resource(resource):
                if not owns_fault() or (resource == "capture" and capture is None):
                    return
                try:
                    if resource == "playback":
                        await playback.stop()
                    else:
                        await self._stop_capture_device(capture)
                except Exception:
                    if owns_fault():
                        self.errors.append({"at": time.time(), "stage": "physical_lighting_loss",
                                            "error_code": "lighting_device_stop_failed", "resource": resource})
            async def stop_owned():
                # Independent attempts on captured objects: a broken or slow
                # speaker must not leave microphone stop unattempted (or vice versa).
                await asyncio.gather(stop_resource("playback"), stop_resource("capture"),
                                     return_exceptions=True)
            stop = asyncio.create_task(stop_owned(), name="mishka-lighting-fault-stop")
            self._lighting_device_stop_task = stop
            stop.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            try:
                await asyncio.wait_for(asyncio.shield(stop), timeout=1.0)
            except asyncio.TimeoutError:
                if owns_fault():
                    self.errors.append({"at": time.time(), "stage": "physical_lighting_loss",
                                        "error_code": "lighting_cleanup_timeout"})

    def _on_hid_error(self, diagnostic: dict[str, Any], generation: int) -> None:
        if generation != getattr(self, "_hid_generation", 0):
            return
        self._hid_status = {"state": str(diagnostic.get("kind") or "reader_exception"), "generation": generation, "semantic_input_accepted": False, "physical_ready": False, **diagnostic}
        self.errors.append({"at": time.time(), "stage": "hid_reader", "generation": generation, **diagnostic})
        if getattr(self, "_capture_hid_fault", None) == generation:
            return
        # Close ingress immediately, including queued callbacks and frames
        # already waiting for UART/audio locks. Cleanup runs on the owner loop.
        self._capture_hid_fault = generation
        self._guardian_revoke_native_owner()
        self._cancel_pending_physical_inputs()
        loop = getattr(self, "_physical_loop", None)
        if loop is not None and not loop.is_closed():
            self._hid_loss_future = asyncio.run_coroutine_threadsafe(
                self._handle_hid_loss(self.active_session_id, generation), loop)
            self._hid_loss_future.add_done_callback(
                lambda done, owner=generation: self._observe_physical_input_future(done, owner, cleanup=True))

    async def _settle_hid_loss(self, pending_loss) -> None:
        # Bind ownership before yielding. A completed old future must never
        # dispatch teardown against a replacement reader/session.
        generation = getattr(self, "_hid_generation", 0)
        sid = self.active_session_id

        def owns_loss():
            return (getattr(self, "_hid_loss_future", None) is pending_loss
                    and getattr(self, "_hid_generation", 0) == generation)

        if not owns_loss():
            return
        try:
            await asyncio.shield(asyncio.wrap_future(pending_loss))
        except Exception:
            if not owns_loss():
                return
            # Public start/stop hold the lifecycle lock through this retry.
            await self._handle_hid_loss(sid, generation)
        if owns_loss():
            self._hid_loss_future = None

    async def _handle_hid_loss(self, sid: str, generation: int) -> None:
        if generation != getattr(self, "_hid_generation", 0):
            return
        try:
            # Ingress was already fenced by _on_hid_error. Commit the fault
            # transition before waiting for any native capture-driver cleanup.
            self._hid_cleanup_sequence = getattr(self, "_hid_cleanup_sequence", 0) + 1
            before = (self.application.canonical_runtime.sessions.get(sid)
                      if getattr(self, "_usb", None) else None)
            sequence = self._hid_cleanup_sequence
            result = await self.application.receive_async(Event(
                "HardwareDisconnected", sid, sequence, time.time(), "physical_hid_loss",
                {}, f"hid-loss:{generation}:{sequence}",
            ))
            if (before is not None and result.get("reason") == "hardware_disconnected"
                    and before.handset == "up" and before is self.application.canonical_runtime.sessions.get(sid)):
                self._lost_hook = (generation, weakref.ref(before))
            for effect in result.get("outputs", []):
                if any(isinstance(effect.get(key), dict)
                       and effect[key].get("status") in {"failed", "timed_out", "timeout"}
                       for key in ("sync_cleanup", "audio_cleanup", "s2s_cleanup")):
                    raise RuntimeError("hid_cleanup_failed")
        finally:
            await self._stop_headless_audio_capture()

    MAX_PENDING_PHYSICAL_INPUTS = 64

    def _cancel_pending_physical_inputs(self, *, include_cleanup=False):
        lock = getattr(self, "_physical_ingress_lock", None)
        if lock is None:
            return []
        with lock:
            pending = [task for task, cleanup in self._physical_pending.items()
                       if include_cleanup or not cleanup]
        for task in pending:
            if not task.get_loop().is_closed():
                task.get_loop().call_soon_threadsafe(task.cancel)
        return pending

    def _cancel_pending_handset_down(self) -> None:
        timer = getattr(self, "_handset_down_timer", None)
        if timer is not None:
            self._handset_down_timer = None
            timer.cancel()

    def _dispatch_physical_payload(self, loop, owner: int, payload: dict, cleanup: bool) -> None:
        if (self._closed or owner != self._hid_generation
                or (getattr(self, "_capture_hid_fault", None) is not None and not cleanup)):
            with self._physical_ingress_lock:
                self._physical_pending_count -= 1
            return
        down_disposition = None
        if cleanup and payload["type"] in {"SpacePressed", "handset_down", "HandsetPlaced"}:
            settled = getattr(self, "_settled_handset_downs", None)
            if settled is None:
                settled = self._settled_handset_downs = {}
            key = (owner, payload["_sequence"])
            down_disposition = loop.create_future()
            settled[key] = down_disposition
            payload["_settled_down_disposition"] = (_SETTLED_DOWN_RECEIPT, down_disposition)

            def prune_settled(_done):
                latest = max((candidate for candidate in settled if candidate[0] == self._hid_generation),
                             default=None)
                for candidate, pending in tuple(settled.items()):
                    if candidate != latest and pending.done():
                        settled.pop(candidate, None)

            down_disposition.add_done_callback(prune_settled)
        def completed(done):
            if down_disposition is not None and not down_disposition.done():
                down_disposition.set_result(False)
            with self._physical_ingress_lock:
                self._physical_pending.pop(done, None)
                self._physical_pending_count -= 1
            self._observe_physical_input_future(done, owner)
        task = loop.create_task(self.inject_physical(payload), name="mishka-physical-input")
        with self._physical_ingress_lock:
            self._physical_pending[task] = cleanup
        task.add_done_callback(completed)

    def _schedule_handset_down(self, loop, owner: int, event_type: str, event_payload: dict,
                               edge_serial: int) -> None:
        self._cancel_pending_handset_down()
        if self._closed or owner != self._hid_generation:
            return
        def fire():
            if self._handset_down_timer is not timer:
                return
            self._handset_down_timer = None
            if self._closed or owner != self._hid_generation:
                return
            with self._physical_ingress_lock:
                if edge_serial != self._handset_physical_edge_serial:
                    return  # The observed down never settled before its successor.
                limit = self.MAX_PENDING_PHYSICAL_INPUTS + 1
                if self._physical_pending_count >= limit:
                    overflow = True
                else:
                    overflow = False
                    self._physical_pending_count += 1
                    self._physical_sequence += 1
                    sequence = self._physical_sequence
            if overflow:
                self._on_hid_error({"kind": "dispatch_failure", "error_code": "hid_input_overflow"}, owner)
                self._cancel_pending_physical_inputs()
                return
            payload = dict(event_payload)
            payload.update(type=event_type, _source="physical_hid", _sequence=sequence,
                           _hid_generation=owner)
            self._dispatch_physical_payload(loop, owner, payload, True)
        timer = loop.call_later(self.HANDSET_DOWN_SETTLE_S, fire)
        self._handset_down_timer = timer

    def _on_physical_input(self, event: NormalizedInputEvent, generation: int | None = None):
        owner = self._hid_generation if generation is None else generation
        cleanup = event.type in {"SpacePressed", "handset_down", "HandsetPlaced"}
        lift = event.type in {"SpaceReleased", "handset_up", "HandsetLifted"}
        if owner != self._hid_generation or self._closed:
            return
        if getattr(self, "_capture_hid_fault", None) is not None and not cleanup:
            return
        loop = self._physical_loop
        if loop is None or loop.is_closed():
            return
        # Require a same-reader observed down/up pair, not a level captured at
        # initial sync or an old reader's press. Posted/simulator events cannot
        # manufacture the private receipt by claiming source=physical_hid.
        receipt = None
        if cleanup or lift:
            with self._physical_ingress_lock:
                self._handset_physical_edge_serial = getattr(self, "_handset_physical_edge_serial", 0) + 1
                if event.type == "SpacePressed":
                    self._handset_physical_down_generation = owner
                elif lift:
                    if event.type == "SpaceReleased":
                        receipt = (_PHYSICAL_LIFT_RECEIPT, self._handset_physical_edge_serial,
                                   getattr(self, "_handset_physical_down_generation", None) == owner)
                    self._handset_physical_down_generation = None
                else:
                    self._handset_physical_down_generation = None
                edge_serial = self._handset_physical_edge_serial
        # Observe hook edges above to invalidate any pending boot sample, but
        # do not queue a pre-admission lift/key and replay it after reopening.
        if not cleanup and not self._bench_admission_permitted():
            return
        if cleanup and getattr(self, "_capture_hid_fault", None) is None and getattr(self, "HANDSET_DOWN_SETTLE_S", 0.0) > 0:
            try:
                loop.call_soon_threadsafe(self._schedule_handset_down, loop, owner,
                                          event.type, dict(event.payload), edge_serial)
            except RuntimeError:
                pass
            return
        if lift:
            try:
                loop.call_soon_threadsafe(self._cancel_pending_handset_down)
            except RuntimeError:
                pass
        with self._physical_ingress_lock:
            # One extra slot is reserved for hangup when ordinary work is full.
            limit = self.MAX_PENDING_PHYSICAL_INPUTS + int(cleanup)
            overflow = self._physical_pending_count >= limit
            if not overflow:
                self._physical_pending_count += 1
                self._physical_sequence += 1
                sequence = self._physical_sequence
        if overflow:
            self._on_hid_error({"kind": "dispatch_failure", "error_code": "hid_input_overflow"}, owner)
            self._cancel_pending_physical_inputs()
            return
        payload = dict(event.payload)
        payload.update(type=event.type, _source="physical_hid", _sequence=sequence,
                       _hid_generation=owner)
        if receipt is not None:
            payload["_physical_lift_receipt"] = receipt
        if event.type == "ButtonReleased":
            # Internal reader callback receipt; an untrusted source label or a
            # direct injected payload cannot author a blocked-gate cleanup.
            payload["_physical_release_receipt"] = (_PHYSICAL_RELEASE_RECEIPT, owner,
                sequence, event.payload.get("button_id"))
        try:
            loop.call_soon_threadsafe(self._dispatch_physical_payload, loop, owner, payload, cleanup)
        except RuntimeError:
            with self._physical_ingress_lock:
                self._physical_pending_count -= 1

    def _observe_physical_input_future(self, future, generation=None, *, cleanup=False) -> None:
        if future.cancelled():
            return
        try:
            future.result()
        except Exception:
            owner = getattr(self, "_hid_generation", 0) if generation is None else generation
            if owner != getattr(self, "_hid_generation", 0):
                return
            diagnostic = {"kind": "dispatch_failure", "error_code": "hid_cleanup_failed" if cleanup else "hid_dispatch_failed"}
            # The existing fault path revokes capture immediately. A failed
            # cleanup observer must not recursively schedule another cleanup.
            self._on_hid_error(diagnostic, owner)
            logger.error("physical HID dispatch failed: %s", diagnostic["error_code"])

    def _physical_lift_guard(self, event, input_generation, receipt):
        if (event.event_type != "HandsetLifted" or type(receipt) is not tuple
                or len(receipt) != 3 or receipt[0] is not _PHYSICAL_LIFT_RECEIPT
                or input_generation is None):
            return None

        def physical_edge_current():
            return (not self._closed and self.active_session_id == event.session_id
                    and input_generation == self._hid_generation
                    and receipt[1] == self._handset_physical_edge_serial
                    and getattr(self, "_capture_hid_fault", None) is None
                    and not self._physical_output_faulted())

        return physical_edge_current

    async def _settled_handset_down_before_lift(self, generation, sequence) -> bool:
        predecessors = sorted((key[1], future) for key, future in
            getattr(self, "_settled_handset_downs", {}).items()
            if key[0] == generation and key[1] < sequence)
        if not predecessors:
            return True
        _, pending = await asyncio.wait(tuple(future for _, future in predecessors),
            timeout=self.HANDSET_SETTLED_DOWN_WAIT_S)
        # A timeout is fail-closed. In-flight cleanup is not cancelled and an
        # older down is never turned into permission to enter a fresh visit.
        return not pending and predecessors[-1][1].result()

    async def _recover_physical_idle_relift(self, event, physical_edge_current):
        """Close the old visit before a real stale-up pickup; never reset active or safety visits."""
        app = self.application
        runtime = app.canonical_runtime
        if runtime is None or not runtime.exhibition_mode:
            return None
        session_id = event.session_id
        stale_visit = runtime.sessions.get(session_id)

        def old_idle_visit_current():
            return (physical_edge_current() and stale_visit is not None
                    and runtime.sessions.get(session_id) is stale_visit
                    and stale_visit.handset == "up" and stale_visit.interaction_idle
                    and stale_visit.mode == "root_menu" and stale_visit.safety_severity == "none"
                    and stale_visit.active_audio_id is None and not stale_visit.pickup_ring_pending)

        if not old_idle_visit_current():
            return None
        # Reuse the canonical hang-up boundary (RFID/identity, capture, timers,
        # provider/history/epoch cleanup), not a direct mode/handset mutation.
        down = replace(event, event_type="HandsetPlaced", source="physical_hid_idle_recovery",
            payload={}, correlation_id=f"{event.correlation_id}:idle-relift-reset")
        result = await app._receive_canonical_event(down, _action_guard=old_idle_visit_current)
        if result.get("reason") != "exhibition_reset":
            return result
        if not physical_edge_current():
            return result  # A newer physical edge owns the pickup decision.
        lifted = await app.receive_async(event, _action_guard=physical_edge_current)
        if lifted.get("reason") == "exhibition_handset_lifted":
            lifted["handset_recovery"] = {"kind": "idle_stale_up", "previous_visit_reset": True}
        return lifted

    def _retire_blocked_physical_release(self, event, input_generation, receipt):
        # The active reader must actually have delivered this exact edge. A
        # dead HID reader, other source, old generation or forged source label
        # is NOT evidence that the formerly held key has physically released.
        if (self._closed or event.event_type != "ButtonReleased"
                or event.source != "physical_hid" or type(input_generation) is not int
                or input_generation != self._hid_generation
                or getattr(self, "_capture_hid_fault", None) is not None
                or type(receipt) is not tuple or len(receipt) != 4
                or receipt[0] is not _PHYSICAL_RELEASE_RECEIPT
                or receipt[1:] != (input_generation, event.sequence, event.payload.get("button_id"))):
            return False
        app = self.application
        runtime = app.canonical_runtime if app is not None else None
        state = runtime.sessions.get(event.session_id) if runtime is not None else None
        if state is None or event.session_id != self.active_session_id:
            return False
        scope = (input_generation, app._session_epochs.get(event.session_id, 0),
                 app._profile_context_generations.get(event.session_id, 0))
        candidate = CanonicalEvent(event.event_type, event.session_id, event.sequence,
            state.state_version, event.source, dict(event.payload), event.correlation_id,
            event.timestamp, event.monotonic_timestamp)
        with runtime.button_input_scope(f'physical:{input_generation}:physical_hid',
                                        physical_menu_scope=scope):
            retired = runtime.retire_blocked_physical_release(candidate)
        if retired:
            # Retire only that actual key. No new engagement owner, activity
            # deadline, journal event, audio/lighting action or timer callback.
            app._engagement_pressed.get(event.session_id, set()).discard(event.payload["button_id"])
        return retired

    async def inject_physical(self, payload: dict):
        normalized = dict(payload)
        source = str(normalized.pop("_source", "hid"))
        input_generation = normalized.pop("_hid_generation", None)
        lift_receipt = normalized.pop("_physical_lift_receipt", None)
        release_receipt = normalized.pop("_physical_release_receipt", None)
        settled_receipt = normalized.pop("_settled_down_disposition", None)
        down_disposition = (settled_receipt[1] if type(settled_receipt) is tuple
            and len(settled_receipt) == 2 and settled_receipt[0] is _SETTLED_DOWN_RECEIPT else None)
        if input_generation is not None and input_generation != getattr(self, "_hid_generation", 0):
            return {"state": "idle", "reason": "stale_hid_generation", "outputs": []}
        sequence = normalized.pop("_sequence", None)
        if sequence is None:
            self._physical_sequence += 1
            sequence = self._physical_sequence
        edge = normalized.get("type")
        if edge == "SpacePressed":
            normalized = {"type": "handset_down", "_input_type": edge, "_normalized_event": "handset_down"}
        elif edge == "SpaceReleased":
            normalized = {"type": "handset_up", "_input_type": edge, "_normalized_event": "handset_up"}
        event = parse_event(normalized, self.active_session_id, int(sequence), source)
        # The HID path must obey the same admission gate as HTTP/WebSocket.
        # Hangup remains a cleanup operation during warmup, failure and shutdown.
        if event.event_type not in {"HandsetPlaced", "HardwareDisconnected"}:
            if getattr(self, "_capture_hid_fault", None) is not None:
                return {"state": "idle", "reason": "hid_unavailable", "outputs": []}
            reason = None
            if self._physical_output_faulted():
                reason = "lighting_unavailable"
            elif not self._guardian_admission_permitted():
                reason = "runtime_unavailable"
            else:
                admits = self._admits_physical_users
                if admits is None or not admits():
                    reason = "runtime_unavailable"
            if reason is not None:
                result = {"state": "idle", "reason": reason, "outputs": []}
                if self._retire_blocked_physical_release(event, input_generation, release_receipt):
                    result["button_release_retired"] = True
                return result
        try:
            if event.event_type in {'ButtonPressed', 'ButtonReleased', 'ButtonHeld', 'ButtonLongHeld'}:
                # Numeric, visit-local epochs only: not a device serial or visitor ID.
                physical_menu_scope = ((input_generation,
                    self.application._session_epochs.get(event.session_id, 0),
                    self.application._profile_context_generations.get(event.session_id, 0))
                    if source == "physical_hid" and type(input_generation) is int else None)
                # Only the canonical decision may publish game feedback. A
                # generic "button" affordance is not answer admission: a key
                # may be wrong, stale, staged, held, or a pending exit gesture.
                # Accepted plays already start their owned success/ripple frame.
                with self.application.canonical_runtime.button_input_scope(
                        f'physical:{getattr(self, "_hid_generation", 0)}:{source}',
                        physical_menu_scope=physical_menu_scope):
                    result = await self.application.receive_async(event, None)
            else:
                lift_guard = self._physical_lift_guard(event, input_generation, lift_receipt)
                if lift_guard is None:
                    if down_disposition is None:
                        result = await self.application.receive_async(event, None)
                    else:
                        def down_committed(reason):
                            if not down_disposition.done():
                                # A genuine return from local safety publishes a
                                # different reason after the same privacy reset.
                                # Never grant a pickup while that visit is live.
                                closed_local_stop = (
                                    reason == "local_safety_closed"
                                    and event.session_id not in self.application.canonical_runtime.sessions
                                )
                                down_disposition.set_result(closed_local_stop or reason in {
                                    "exhibition_reset", "handset_already_placed", "handset_down", "handset_already_down"})
                        result = await self.application.receive_async(event, _settled_handset_down=down_committed)
                        down_committed(result.get("reason"))
                elif not lift_guard():
                    result = self.application._identity_result(event.session_id, "stale_physical_handset_edge")
                elif not await self._settled_handset_down_before_lift(input_generation, event.sequence):
                    result = self.application._identity_result(event.session_id, "pending_physical_hangup")
                elif not lift_guard():
                    result = self.application._identity_result(event.session_id, "stale_physical_handset_edge")
                else:
                    result = (await self._recover_physical_idle_relift(event, lift_guard)
                              if lift_receipt[2] else None)
                    if result is None:
                        result = await self.application.receive_async(event, _action_guard=lift_guard)
        except LightingFaultLatchedError:
            # The native writer may latch after admission, including for an
            # ordinary button. Report that known lighting failure, not HID loss.
            current = self.application.canonical_runtime.sessions.get(event.session_id)
            reason = ("lighting_unavailable_cleanup" if event.event_type in
                      {"HandsetPlaced", "HardwareDisconnected"} else "lighting_unavailable")
            result = {"reason": reason, "outputs": [],
                      "canonical_state": current.snapshot() if current else {"mode": "idle", "handset": "down"},
                      "host_write_completed": False, "firmware_acknowledged": False}
        self._collect_events()
        if event.event_type in {"HandsetLifted", "HandsetPlaced", "ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld", "HardwareDisconnected"}:
            snap = result.get("canonical_state") if isinstance(result, dict) else None
            cur_s = self.application.canonical_runtime.sessions.get(event.session_id) if self.application and self.application.canonical_runtime else None
            logger.info(
                "physical_event type=%s button=%s reason=%s mode=%s handset=%s interaction_idle=%s",
                event.event_type,
                event.payload.get("button_id") if isinstance(event.payload, dict) else None,
                result.get("reason") if isinstance(result, dict) else None,
                snap.get("mode") if isinstance(snap, dict) else None,
                snap.get("handset") if isinstance(snap, dict) else None,
                getattr(cur_s, "interaction_idle", None),
            )
        await self._publish_panel_state()
        return result

    async def _offload_uart(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._uart_executor, fn, *args)

    async def _decode_recorded_pcm(self, raw: bytes) -> memoryview:
        # HID, light and conversation timers share the main event loop.
        from .recorded_pcm import normalized_mono16
        return await asyncio.get_running_loop().run_in_executor(
            self._audio_executor, normalized_mono16, raw)

    async def _offload_audio(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._audio_executor, fn, *args)

    def _load_content(self, content_root):
        # The stand reads only canonical manifests. Legacy response/story/game
        # obsolete JSON is intentionally not a runtime source.
        project_root = Path(__file__).resolve().parents[2]
        candidate = Path(content_root).expanduser() if content_root else project_root / "content"
        root = candidate if candidate.is_absolute() else project_root / candidate
        manifest = FixedStoryManifest(root / "stories" / "fixed_manifest.json", root.parent)
        stories: dict[str, Any] = {}
        for story_id in manifest.stories:
            verified = manifest.get_verified(story_id)
            if verified is not None:
                stories[story_id] = verified
            elif getattr(self.settings, "profile", "mock") in {"mock", "local_cpu", "local_gpu"}:
                placeholder = manifest.get_development_placeholder()
                if placeholder is not None:
                    stories[story_id] = {**placeholder, "story_id": story_id}
        return {}, stories, {}

    async def phrase_wav(self, phrase_id: str) -> bytes | None:
        asset = self.application.voice_manifest.resolve(str(phrase_id))
        if not asset:
            return None
        path = Path(str(asset["asset_path"]))
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / "content" / "audio" / path
        try:
            return await self._offload_audio(path.read_bytes)
        except OSError:
            return None

    async def asset_wav(self, asset_id: str) -> bytes | None:
        """Serve only the small allowlisted exhibition assets."""
        filename = {"RINGTONE": "ringtone.wav", "WELCOME_RING": "welcome_ring.wav"}.get(str(asset_id))
        if filename is None:
            return None
        path = Path(__file__).resolve().parents[2] / "assets" / "sounds" / filename
        try:
            data = await self._offload_audio(path.read_bytes)
            if asset_id == "RINGTONE":
                from .handset_ring import invitation_windows
                if not invitation_windows(data):
                    return None
            elif self.settings.venue_context == "clinical":
                from .handset_ring import STRIKE_END, approved_welcome, taper_pcm16_tail
                if approved_welcome(data):
                    session = self.application.canonical_runtime.sessions.get(self.active_session_id)
                    target = BytesIO()
                    with wave.open(BytesIO(data), "rb") as src, wave.open(target, "wb") as dst:
                        dst.setparams(src.getparams())
                        if session is not None and session.mode != "voice_welcome":
                            raw = src.readframes(STRIKE_END)
                            dst.writeframes(taper_pcm16_tail(raw, src.getframerate()))
                        else:
                            dst.writeframes(src.readframes(round(CLINICAL_INTRO_SECONDS * src.getframerate())))
                    return target.getvalue()
            return data
        except OSError:
            return None

    async def story_wav(self, story_id: str) -> bytes | None:
        """Serve only the immutable verified WAV or explicit dev placeholder."""
        if str(story_id).startswith("placeholder:fixed_story:"):
            story_id = str(story_id).split(":", 2)[-1]
        story = self.stories.get(story_id)
        if not isinstance(story, dict):
            return None
        filename = story.get("audio_file")
        if not isinstance(filename, str):
            return None
        path = Path(filename)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[2] / path
        try:
            return await self._offload_audio(path.read_bytes)
        except OSError:
            return None

    def _cancel_story_audio(self) -> None:
        for task in tuple(self._story_audio_tasks):
            task.cancel()
        self._story_audio_tasks.clear()

    def _cancel_response_audio(self) -> None:
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        for task in tuple(self._response_audio_tasks):
            if task is not current:
                task.cancel()
        self._response_audio_tasks.intersection_update({current} if current is not None else set())

    def _observe_detached_audio_task(self, task: asyncio.Task[Any], owner: set[asyncio.Task[Any]], *,
                                      operation: str, session_id: str | None = None) -> None:
        """Consume every detached audio/notification task outcome exactly once."""
        owner.discard(task)
        recorder = getattr(self.application, "_record_audio_completion_diagnostic", None)
        if task.cancelled():
            if callable(recorder):
                recorder("detached_audio_task_cancelled", session_id=session_id,
                         operation=operation, hook_name=operation, mandatory=False)
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            if callable(recorder):
                recorder("detached_audio_task_cancelled", session_id=session_id,
                         operation=operation, hook_name=operation, mandatory=False)
            return
        if error is not None and callable(recorder):
            recorder("detached_audio_task_error", session_id=session_id,
                     operation=operation, hook_name=operation, mandatory=False,
                     exception_type=type(error).__name__, exception_class=type(error).__name__,
                     reason=str(error))

    def _schedule_notification(self, coro: Any, *, operation: str,
                               session_id: str | None = None) -> None:
        task = asyncio.create_task(coro, name=f"mishka-{operation}")
        self._notification_tasks.add(task)
        task.add_done_callback(
            lambda done: self._observe_detached_audio_task(
                done, self._notification_tasks, operation=operation, session_id=session_id,
            )
        )

    async def _play_response_audio(self, session_id: str, text: str) -> None:
        engine = getattr(self.application, "bounded_s2s", None)
        if engine is None or not text:
            return
        try:
            result = await engine.speak_text(session_id, text)
            if getattr(result, "fallback_reason", None):
                self.errors.append({
                    "at": time.time(),
                    "stage": "response_audio",
                    "error": "fallback",
                    "detail": str(result.fallback_reason),
                })
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.errors.append({
                "at": time.time(),
                "stage": "response_audio",
                "error": type(exc).__name__,
                "detail": str(exc)[:200],
            })

    def _schedule_response_audio(self, session_id: str, text: str) -> None:
        self._cancel_response_audio()
        task = asyncio.create_task(self._play_response_audio(session_id, text), name=f"mishka-response-audio-{session_id}")
        self._response_audio_tasks.add(task)
        task.add_done_callback(
            lambda done: self._observe_detached_audio_task(
                done, self._response_audio_tasks, operation="response_audio", session_id=session_id,
            )
        )

    async def _play_story_audio(self, story_id: str) -> None:
        try:
            rendered = await self.story_wav(story_id)
            if not rendered:
                self.commands.append({"at": time.time(), "type": "story_audio_empty", "story_id": story_id})
                return
            self.commands.append({"at": time.time(), "type": "story_audio_rendered", "story_id": story_id, "bytes": len(rendered)})
            with wave.open(BytesIO(rendered), "rb") as source:
                rate = source.getframerate()
                channels = source.getnchannels()
                width = source.getsampwidth()
                raw_pcm = source.readframes(source.getnframes())
            if channels != 1 or width != 2 or not raw_pcm:
                raise ValueError("story WAV must be mono PCM16")
            samples = await self._decode_recorded_pcm(raw_pcm)
            token = int(time.time() * 1000)
            self.playback.active_token = token
            self.commands.append({"at": time.time(), "type": "story_audio_play", "story_id": story_id, "samples": len(samples), "rate": rate, "token": token})
            await self.playback.play(AudioChunk(samples, rate, token))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.errors.append({"at": time.time(), "stage": "story_playback", "error": type(exc).__name__, "detail": str(exc)[:200]})

    def _schedule_story_audio(self, story_id: str) -> None:
        self.commands.append({"at": time.time(), "type": "story_audio_schedule", "story_id": story_id})
        self._cancel_story_audio()
        task = asyncio.create_task(self._play_story_audio(story_id), name=f"mishka-story-audio-{story_id}")
        self._story_audio_tasks.add(task)
        task.add_done_callback(
            lambda done: self._observe_detached_audio_task(
                done, self._story_audio_tasks, operation="story_audio", session_id=self.active_session_id,
            )
        )

    def _observe_raw(self, direction: str, raw: bytes):
        item={"at":time.time(),"direction":direction,"raw":"[UART payload omitted from diagnostics]"}
        try:
            frame=decode_frame(raw)
            if frame.type == "audio_pcm":
                # The UART boundary still validates every byte and CRC. A
                # browser does not need hundreds of base64 PCM copies in the
                # diagnostic snapshot; they made each subsequent WS update
                # larger and larger and stalled microphone ingress.
                payload={key:value for key,value in frame.payload.items() if key!="data_b64"}
                payload["pcm_bytes"]=len(str(frame.payload.get("data_b64", "")))*3//4
                item["decoded"]={"type":frame.type,"sequence":frame.sequence,
                                 "payload":{"pcm_bytes":payload["pcm_bytes"]}}
            else:
                allowed = {"button_id", "state", "duration_ms", "encoding",
                           "sample_rate", "channels"}
                payload = {key: value for key, value in frame.payload.items()
                           if key in allowed and isinstance(value, (str, int, float, bool))}
                item["decoded"]={"type":frame.type,"sequence":frame.sequence,"payload":payload}
        except ValueError as exc: item["error"]=str(exc)
        self.raw_frames.append(item)

    def _device_write(self, message_type: str, payload: dict[str,Any]) -> bytes:
        self.device_sequence+=1; raw=encode_frame(message_type,self.device_sequence,payload); self.pty.write_device(raw); return raw

    def _receive_frames_sync(self) -> list[HardwareFrame]:
        for _ in range(20):
            frames=self.adapter.receive_available()
            if frames: return frames
            time.sleep(.001)
        return []

    def _browser_story_checkpoint_request(self):
        transfer = self.application._public_story_transfer(self.active_session_id)
        if transfer is None:
            return None
        return {"session_id": self.active_session_id, "story_id": transfer["story_id"],
                **transfer["old"], "target_generation": transfer["epoch"]}

    def _drain_device_commands(self):
        data=self.pty.read_device_available()
        if data: self._device_buffer+=data
        while b"\n" in self._device_buffer:
            raw,self._device_buffer=self._device_buffer.split(b"\n",1)
            try:
                frame=decode_frame(raw+b"\n"); payload=dict(frame.payload)
                if frame.type=="audio_play":
                    response_id = str(payload.get("response_id") or "")
                    response=self.responses.get(response_id,{})
                    story=self.stories.get(str(payload.get("response_id")),{})
                    if response:
                        text=str(response.get("text","")); session=self.application.sessions.get(self.active_session_id)
                        if session and session.child_id and "{name}" in text:
                            profile = self.application._canonical_profiles.get(self.active_session_id) or {}; text = text.replace("{name}", str(profile.get("display_name", "")) if self.application._identity_scope_live(self.active_session_id, "personalize") else "")
                        payload["resolved_text"]=text
                        payload["content_kind"]="response"
                        # Static response ids are metadata/telemetry at the
                        # UART boundary.  Browser playback must use the same
                        # bounded Silero/PCM path as conversational audio;
                        # otherwise the event looks successful but produces
                        # no sound because the console deliberately ignores
                        # non-story resolved_text commands.
                        self._schedule_response_audio(self.active_session_id, text)
                    elif story:
                        payload["resolved_text"]=str(story.get("text",""))
                        payload["asset_path"] = str(payload.get("asset_id") or story.get("audio_file") or "")
                        payload["content_kind"]="story"
                    elif str(payload.get("response_id", "")).startswith("placeholder:fixed_story:"):
                        payload["asset_path"] = str(payload.get("asset_id") or "")
                        payload["content_kind"] = "story"
                    elif str(payload.get("response_id", "")).startswith("PHRASE_"):
                        phrase = self.application.voice_manifest.resolve(str(payload["response_id"]))
                        if phrase:
                            payload["asset_path"] = str(phrase["asset_path"])
                            payload["content_kind"] = "phrase"
                    elif str(payload.get("response_id", "")) in {"RINGTONE", "WELCOME_RING"}:
                        payload["asset_path"] = str(payload["response_id"])
                        payload["content_kind"] = "asset"
                if frame.type in {"audio_pause", "audio_resume"}:
                    self._schedule_notification(
                        self.hub.publish({"type": frame.type, "payload": dict(frame.payload)}),
                        operation=f"{frame.type}_notification", session_id=self.active_session_id,
                    )
                if frame.type=="audio_stop":
                    request = self._browser_story_checkpoint_request()
                    if request is not None:
                        payload["checkpoint_request"] = request
                    self._cancel_story_audio()
                    self._cancel_response_audio()
                    self.playback._generation += 1
                    self._schedule_notification(
                        self.hub.publish({"type":"audio_stop","generation":self.playback._generation,
                                          "command_sequence":frame.sequence,
                                          "checkpoint_request":payload.get("checkpoint_request")}),
                        operation="audio_stop_notification", session_id=self.active_session_id,
                    )
                # Story playback has one browser-owned path: the console fetches
                # the allowlisted WAV endpoint for the audio_play command.  Do not
                # also synthesize and publish the same story as PCM here; that
                # created deterministic double playback in child mode.
                command = {"at":time.time(),"type":frame.type,"sequence":frame.sequence,"payload":payload}
                self.commands.append(command)
                remote = getattr(self, "remote_devices", None)
                if remote is not None:
                    remote.record_command(command)
            except ValueError as exc: self.errors.append({"at":time.time(),"stage":"device_command","error":str(exc)})

    async def _flush_device_commands(self, timeout=1.0):
        # The simulated UART peer is owned by this loop. Drain it while the
        # writer flushes: waiting for all writes before reading can fill the
        # PTY buffer and make both sides wait for each other under a burst.
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            self._drain_device_commands()
            try:
                self.adapter.flush(timeout=0)
                break
            except TimeoutError:
                if asyncio.get_running_loop().time() >= deadline:
                    raise
                await asyncio.sleep(.001)
        self._drain_device_commands()

    async def _publish_panel_state(self, **fields):
        desk_signal = getattr(self, "_desk_signal", None)
        if desk_signal is not None:
            desk_signal.notify()
        # The physical event loop must not query PortAudio or build/redact diagnostics
        # for an empty room. A newly connected desktop gets its own fresh initial frame.
        clients = getattr(self.hub, "clients", None)
        if clients is not None and not clients:
            return []
        return await self.hub.publish({"type": "stand_state", "state": self.panel_snapshot(), **fields})

    async def _publish_canonical_state_update(self, _session_id: str, _result: dict[str, Any]) -> None:
        # Canonical timers and browser audio callbacks enter the application
        # without going through inject().  Flush their UART effects here so a
        # timer-fired phrase is visible to the WebPanel immediately.
        async with self._transport_lock:
            await self._flush_device_commands(timeout=1.0)
            self._drain_device_commands()
        self._collect_events()
        await self._publish_panel_state()

    async def _publish_audio_completion(self, session_id: str, payload: dict[str, Any]) -> None:
        public = self._public_result(payload)
        self.results.append({"at":time.time(),"input":"audio_completion","result":public})
        failures = await self._publish_panel_state(audio_completion=public)
        if failures:
            recorder = getattr(self.application, "_record_audio_completion_diagnostic", None)
            if callable(recorder):
                first = failures[0]
                recorder(
                    "audio_update_hook_error", session_id=session_id,
                    correlation_id=payload.get("correlation_id"),
                    operation="audio_update_hook", hook_name="StandHub.publish",
                    exception_type=first.get("exception_class"),
                    reason=first.get("reason"), mandatory=False,
                    chunk_index=payload.get("chunk_index"), token=payload.get("token"),
                )

    async def session_action(self, action, *, ownership_guard, state_version=None):
        try:
            result = await self.application.session_action(self.active_session_id, action,
                ownership_guard=ownership_guard, state_version=state_version)
            await self._flush_device_commands(timeout=1.0)
        except Exception as exc:
            self.errors.append({"at": time.time(), "stage": "panel_session",
                                "error": type(exc).__name__})
            result = {"error": {"code": "internal_error", "message": "screen session action failed"}}
        self._drain_device_commands()
        self._collect_events()
        await self._publish_panel_state()
        return result

    async def inject(self, message_type: str, payload: dict[str,Any], session_id: str | None = None, *, wait_for_audio: bool = True, _ingress_guard=None, _button_input=None):
        if message_type in {'button', 'button_released', 'button_hold', 'button_long_hold'}:
            owner, gesture = _button_input or ('operator_http', None)
            if message_type == 'button_released' and payload.get('cancelled') is True and gesture:
                state = self.application.canonical_runtime.sessions.get(session_id or self.active_session_id)
                record = getattr(state, '_button_gesture_owners', {}).get(payload.get('button_id'))
                if record and record[0] in self._revoked_button_owners and record[1] == gesture:
                    owner = record[0]
            try:
                with self.application.canonical_runtime.button_input_scope(owner, gesture, current=_ingress_guard):
                    return await self._inject_transport(message_type, payload, session_id,
                        wait_for_audio=wait_for_audio, _ingress_guard=_ingress_guard)
            except ValueError:
                return {'error': {'code': 'validation_error', 'message': 'invalid button gesture'}}
        return await self._inject_transport(message_type, payload, session_id,
            wait_for_audio=wait_for_audio, _ingress_guard=_ingress_guard)

    async def _inject_transport(self, message_type: str, payload: dict[str,Any], session_id: str | None = None, *, wait_for_audio: bool = True, _ingress_guard=None):
        sid = session_id or self.active_session_id
        if message_type == "audio_pcm":
            _ingress_guard = _ingress_guard or self._audio_owner_guard(sid)
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            blocked = await remote.before_input(message_type, payload)
            if blocked is not None:
                return blocked
            from .remote_devices import is_cleanup
            if not is_cleanup(message_type, payload):
                remote_epoch = remote.epoch
                prior_guard = _ingress_guard
                _ingress_guard = lambda: (remote.epoch == remote_epoch and remote.connected
                                          and (prior_guard is None or prior_guard()))
                _ingress_guard.initiative_scope = getattr(prior_guard, "initiative_scope", None)
                if hasattr(prior_guard, "accept_interruption"):
                    _ingress_guard.accept_interruption = prior_guard.accept_interruption
                    _ingress_guard.release_interruption = prior_guard.release_interruption
                for name in ('collection_epoch', 'collection_owner', 'game_voice_scope'):
                    if hasattr(prior_guard, name):
                        setattr(_ingress_guard, name, getattr(prior_guard, name))
                lifecycle_guard = getattr(prior_guard, "lifecycle_current", prior_guard)
                _ingress_guard.lifecycle_current = lambda: (remote.epoch == remote_epoch and remote.connected
                    and (lifecycle_guard is None or lifecycle_guard()))
                game_current = getattr(prior_guard, 'game_capture_current', None)
                if callable(game_current):
                    _ingress_guard.game_capture_current = lambda: (remote.epoch == remote_epoch
                        and remote.connected and game_current())
        if message_type == "audio_pcm":
            _ingress_guard = _ingress_guard or self._audio_owner_guard(sid)
            if not _ingress_guard():
                return {"reason": "stale_session_generation", "outputs": []}
        if self.application.max_json:
            boundary = self.application._max_client_boundary
            if boundary is None or sid != boundary.session_id:
                return {"error": {"code": "validation_error", "message": "max_json requires its owned session and no RFID ingress"}}
        requested_session_id = session_id
        started=time.perf_counter()
        result=None
        # Text input is a hard browser-audio boundary.  A static response
        # scheduled by the previous device event may still be in the detached
        # response task even after its application turn completed.  Cancel that
        # owned task before dispatching the new input so it cannot enter
        # BoundedConversationEngine.speak_text() and invalidate the foreground
        # text generation.
        if message_type == "text":
            self._cancel_response_audio()
        try:
            async with self._transport_lock:
                if _ingress_guard is not None and not _ingress_guard():
                    return {"reason": "stale_session_generation", "outputs": []}
                await self._offload_uart(self._device_write, message_type, payload)
                frames=await self._offload_uart(self._receive_frames_sync)
            if not frames: raise RuntimeError("serial adapter received no frame from PTY")
            for frame in frames:
                if _ingress_guard is not None and not _ingress_guard():
                    return {"reason": "stale_session_generation", "outputs": []}
                result=await self._dispatch(frame, sid, wait_for_audio=wait_for_audio, _ingress_guard=_ingress_guard)
            if _ingress_guard is not None and not _ingress_guard():
                return {"reason": "stale_session_generation", "outputs": []}
            # Do not let a rejected concurrent session steal the stand's
            # active-session cursor.  Otherwise a follow-up handset event
            # could be routed to the rejected id and bypass the installation
            # lock as anonymous input.
            if requested_session_id and not (isinstance(result, dict) and result.get("reason") == "installation_busy"):
                self.active_session_id = requested_session_id
        except Exception as exc:
            self.errors.append({"at":time.time(),"stage":"uart_ingress","error":type(exc).__name__,"detail":str(exc)[:200]})
            if isinstance(exc, EventValidationError):
                result={"error":{"type":type(exc).__name__,"code":"validation_error","message":str(exc)}}
            elif isinstance(exc, AudioInputError):
                result={"error":{"type":"audio_input","code":exc.code,"message":str(exc)}}
            else:
                result={"error":{"type":type(exc).__name__,"code":"internal_error","message":"stand input processing failed"}}
        try:
            await self._flush_device_commands(timeout=1.0)
        except Exception as exc:
            self.errors.append({"at":time.time(),"stage":"uart_egress","error":type(exc).__name__,"detail":str(exc)[:200]})
            result={"error":{"type":type(exc).__name__,"code":"internal_error","message":"stand output processing failed"}}
        async with self._transport_lock:
            self._drain_device_commands()
        self._collect_events()
        quiet_pcm = (
            message_type == "audio_pcm"
            and isinstance(result, dict)
            and result.get("reason") in {"collecting", "audio_session_required"}
        )
        if requested_session_id and (_ingress_guard is None or _ingress_guard()) and not (isinstance(result, dict) and result.get("reason") == "installation_busy"):
            self.active_session_id = requested_session_id
        is_transport_error = isinstance(result, dict) and isinstance(result.get("error"), dict)
        if not quiet_pcm:
            self.latencies.append({"at":time.time(),"operation":message_type,"ms":round((time.perf_counter()-started)*1000,2)})
            if result is not None: self.results.append({"at":time.time(),"input":message_type,"result":self._public_result(result)})
            if not is_transport_error:
                await self._publish_panel_state()
        return result

    async def inject_raw(self, raw: bytes):
        sid = self.active_session_id
        ingress_guard = self._audio_owner_guard(sid)
        if not raw.endswith(b"\n"): raw+=b"\n"
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            try:
                frame = decode_frame(raw)
            except ValueError:
                return {"error": {"code": "invalid_frame", "message": "raw UART frame is invalid"}}
            blocked = await remote.before_input(frame.type, frame.payload)
            if blocked is not None:
                return blocked
            from .remote_devices import is_cleanup
            if is_cleanup(frame.type, frame.payload):
                ingress_guard = lambda: True
            else:
                remote_epoch = remote.epoch
                audio_guard = ingress_guard
                ingress_guard = lambda: (remote.epoch == remote_epoch and remote.connected and audio_guard())
                ingress_guard.initiative_scope = getattr(audio_guard, "initiative_scope", None)
                ingress_guard.lifecycle_current = lambda: (remote.epoch == remote_epoch and remote.connected
                    and getattr(audio_guard, "lifecycle_current", audio_guard)())
                if hasattr(audio_guard, 'game_voice_scope'):
                    ingress_guard.game_voice_scope = audio_guard.game_voice_scope
                game_current = getattr(audio_guard, 'game_capture_current', None)
                if callable(game_current):
                    ingress_guard.game_capture_current = lambda: (remote.epoch == remote_epoch
                        and remote.connected and game_current())
        started=time.perf_counter()
        try:
            async with self._transport_lock:
                if not ingress_guard() and remote is not None:
                    return {"reason": "stale_session_generation", "outputs": []}
                await self._offload_uart(self.pty.write_device, raw)
                frames=await self._offload_uart(self._receive_frames_sync)
            results=[]
            for frame in frames:
                if not ingress_guard() and remote is not None:
                    return {"reason": "stale_session_generation", "outputs": []}
                results.append(await self._dispatch(frame, sid, _ingress_guard=ingress_guard))
            if frames: self.device_sequence=max(self.device_sequence,max(frame.sequence for frame in frames))
            if not frames: raise RuntimeError("no complete UART frame")
            result=results[-1] if results else None
        except EventValidationError as exc:
            self.errors.append({"at":time.time(),"stage":"raw_uart","error":type(exc).__name__,"detail":str(exc)[:200]})
            result={"error":{"type":type(exc).__name__,"code":"validation_error","message":str(exc)}}
        except (binascii.Error, TypeError, ValueError, struct.error) as exc:
            self.errors.append({"at":time.time(),"stage":"raw_uart","error":type(exc).__name__,"detail":str(exc)[:200]})
            result={"error":{"type":type(exc).__name__,"code":"invalid_frame","message":"raw UART frame is invalid"}}
        except Exception as exc:
            self.errors.append({"at":time.time(),"stage":"raw_uart","error":type(exc).__name__,"detail":str(exc)[:200]})
            result={"error":{"type":type(exc).__name__,"code":"internal_error","message":"stand raw input processing failed"}}
        try:
            await self._flush_device_commands(timeout=1.0)
        except Exception as exc:
            self.errors.append({"at":time.time(),"stage":"uart_egress","error":type(exc).__name__,"detail":str(exc)[:200]})
            result={"error":{"type":type(exc).__name__,"code":"internal_error","message":"stand output processing failed"}}
        async with self._transport_lock:
            self._drain_device_commands()
        self._collect_events()
        self.latencies.append({"at":time.time(),"operation":"raw_uart","ms":round((time.perf_counter()-started)*1000,2)})
        await self._publish_panel_state()
        return result

    async def _dispatch(self, frame: HardwareFrame, session_id: str | None = None, *, wait_for_audio: bool = True, _ingress_guard=None):
        sid = session_id or self.active_session_id
        if frame.type=="capabilities":
            self.adapter.capabilities=dict(frame.payload); self.adapter.firmware_version=str(frame.payload.get("firmware","")); return {"capabilities":frame.payload}
        if frame.type=="heartbeat": return {"heartbeat":True}
        if frame.type=="audio_pcm": return await self._dispatch_pcm(frame, sid, wait_for_turn=wait_for_audio, _ingress_guard=_ingress_guard)
        event_payload={"type":frame.type,**frame.payload}
        event=parse_event(event_payload,sid,frame.sequence,"uart_pty")
        if frame.type != "text":
            return await self.application.receive_async(event)
        # Audio barge-in may cancel this domain task without cancelling its transport.
        dispatch = asyncio.create_task(self.application.receive_async(event, frame.payload.get("text")),
                                       name="mishka-text-dispatch")
        try:
            return await dispatch
        except asyncio.CancelledError as exc:
            parent = asyncio.current_task()
            if (not dispatch.cancelled() or parent is None or parent.cancelling()
                    or not exc.args or exc.args[0] is not _AUDIO_OWNER_CANCELLED
                    or self._closed or self.application._identity_shutdown):
                raise
            return {"session_id": sid, "reason": "text_turn_cancelled", "outputs": [],
                    "audio_status": "cancelled", "pending": False}

    async def _dispatch_pcm(self, frame: HardwareFrame, session_id: str | None = None, *, wait_for_turn: bool = True, _ingress_guard=None):
        sid = session_id or self.active_session_id
        _ingress_guard = _ingress_guard or self._audio_owner_guard(sid)
        payload=frame.payload
        if payload.get("encoding")!="f32le" or payload.get("channels")!=1 or payload.get("sample_rate")!=16000:
            raise ValueError("audio_pcm must be mono f32le at 16000 Hz")
        try: raw=base64.b64decode(str(payload.get("data_b64","")),validate=True)
        except Exception as exc: raise ValueError("invalid audio base64") from exc
        if not raw or len(raw)%4 or len(raw)>2048: raise ValueError("audio PCM frame must contain 1..512 float32 samples")
        samples=struct.unpack("<"+"f"*(len(raw)//4),raw)
        if not all(math.isfinite(value) and -1.0<=value<=1.0 for value in samples): raise ValueError("audio samples must be finite -1..1")
        lock = self._audio_ingress_locks.setdefault(sid, asyncio.Lock())
        await lock.acquire()
        held = True
        collection = getattr(_ingress_guard, 'collection_owner', None)
        def release_frame():
            nonlocal held
            if held:
                held = False
                lock.release()
        def on_ingress_end():
            self._release_audio_collection(sid, collection)
            release_frame()
        try:
            if not _ingress_guard():
                return {'reason': 'stale_session_generation', 'outputs': []}
            active = self._audio_collection_leases.get(sid)
            if active is not None and active is not collection:
                return {'reason': 'audio_capture_busy', 'outputs': [], 'pending': False}
            if collection is not None and collection['task'] is not asyncio.current_task():
                return {'reason': 'stale_session_generation', 'outputs': []}
            # A newer onset cancels this domain turn, not its HTTP transport.
            dispatch = asyncio.create_task(self.application.receive_audio_async(sid,tuple(samples),frame.sequence,
                wait_for_turn=wait_for_turn, _ingress_guard=_ingress_guard, _on_ingress_end=on_ingress_end),
                name="mishka-pcm-dispatch")
            try:
                return await dispatch
            except asyncio.CancelledError as exc:
                parent = asyncio.current_task()
                if (not dispatch.cancelled() or parent is None or parent.cancelling()
                        or not exc.args or exc.args[0] is not _AUDIO_OWNER_CANCELLED
                        or self._closed or self.application._identity_shutdown):
                    raise
                return {"session_id": sid, "reason": "audio_turn_cancelled", "outputs": [],
                        "audio_status": "cancelled", "pending": False}
        finally:
            release_frame()

    async def inject_pcm(self, samples: tuple[float,...], sample_rate: int, session_id: str | None = None, flush_silence: bool = True, *, wait_for_turn: bool = True, _ingress_guard=None, _finished_upload: bool | None = None):
        sid = session_id or self.active_session_id
        _ingress_guard = _ingress_guard or self._audio_owner_guard(sid)
        finished = flush_silence if _finished_upload is None else _finished_upload
        if not finished and not hasattr(_ingress_guard, 'collection_epoch'):
            _ingress_guard = self._audio_capture_guard(sid, _ingress_guard)
        if sample_rate not in AUDIO_SAMPLE_RATES:
            raise AudioInputError("unsupported_format", "sample rate is not supported")
        if not samples:
            raise AudioInputError("empty_audio", "audio payload is empty")
        if len(samples)>sample_rate*MAX_AUDIO_SECONDS:
            raise AudioInputError("oversized_audio", "audio exceeds 15 seconds")
        values = np.asarray(samples, dtype=np.float32)
        if not np.isfinite(values).all() or np.any(values < -1.0) or np.any(values > 1.0):
            raise AudioInputError("decode_error", "audio samples must be finite and within -1..1")
        def attention_owner():
            runtime = getattr(getattr(self, 'application', None), 'canonical_runtime', None)
            state = runtime.sessions.get(sid) if runtime is not None else None
            return ((id(state), state.mode, state.state_version, getattr(state, '_navigation_epoch', 0),
                     state.scene_menu_generation, state.profile_ref, state.identity_request_id, state.playback_lease)
                    if state is not None else None)
        def turn_finished(result):
            # A low-confidence transcript may still carry an explicit plea.
            # Its decision is final even when the recognizer labels it unknown.
            # Do not consume more of this upload or hide the decision under
            # a subsequent silent frame, including in the generated VAD tail.
            return isinstance(result, dict) and (
                result.get("pending")
                or result.get("audio_status") in {"speech_end", "stt_unknown", "stt_low_confidence", "stt_failure"}
                or result.get("reason") in {"bounded_s2s_audio", "quick_reply_audio", "s2s_return", "audio_retry"})

        admitted_attention_owner = attention_owner()
        if sample_rate!=16000:
            samples=await self._offload_audio(resample, tuple(float(value) for value in values), sample_rate, 16000)
            sample_rate=16000
        collection = None
        original_guard = _ingress_guard
        leases = self.__dict__.setdefault('_audio_collection_leases', {})
        epochs = self.__dict__.setdefault('_audio_collection_epochs', {})
        locks = self.__dict__.setdefault('_audio_ingress_locks', {})
        repository = getattr(getattr(self, 'application', None), 'sessions', None)
        collect_file = finished and (repository is None or repository.get(sid) is not None)
        async def feed(chunk):
            nonlocal collection, _ingress_guard
            if collect_file and (collection is None or leases.get(sid) is not collection):
                async with locks.setdefault(sid, asyncio.Lock()):
                    if (not original_guard() or not getattr(original_guard, 'game_capture_current', lambda: True)()):
                        return {'reason': 'stale_session_generation', 'outputs': []}
                    from .s2s import AudioIngressPipeline, LocalS2SPipeline
                    pipeline = getattr(getattr(self, 'application', None), 's2s_audio', None)
                    ingress = (pipeline.ingress.setdefault(sid, AudioIngressPipeline(pipeline.vad, pipeline.config))
                               if isinstance(pipeline, LocalS2SPipeline) else None)
                    if sid in leases:
                        logger.warning('finished_upload_busy cause=other_finished_upload')
                        return {'reason': 'audio_capture_busy', 'outputs': [], 'pending': False}
                    if ingress is not None and ingress.active:
                        previous_owner = getattr(ingress, '_canonical_private_owner', None)
                        try:
                            revoked = (callable(previous_owner) and previous_owner() is False
                                and not getattr(previous_owner, 'game_capture_current', lambda: False)())
                        except Exception:
                            revoked = False
                        if not revoked:
                            logger.warning('finished_upload_busy cause=active_capture confirmed=%s span_ms=%d owner_present=%s',
                                ingress._speech_confirmed, int(ingress.buffer.duration_ms), callable(previous_owner))
                            return {'reason': 'audio_capture_busy', 'outputs': [], 'pending': False}
                    if ingress is not None:
                        ingress.reset()
                    collection = {'token': object(), 'task': asyncio.current_task(), 'ingress': ingress}
                    leases[sid] = collection
                    epochs[sid] = epochs.get(sid, 0) + 1
                    _ingress_guard = self._audio_capture_guard(sid, original_guard, collection=collection)
            raw=struct.pack("<"+"f"*len(chunk),*chunk)
            try:
                result = await self.inject("audio_pcm",{"encoding":"f32le","sample_rate":16000,"channels":1,
                    "data_b64":base64.b64encode(raw).decode()},sid,wait_for_audio=wait_for_turn, _ingress_guard=_ingress_guard)
            except Exception:
                self._headless_capture_gap((sid, original_guard))
                self._headless_quiet_gap()
                raise
            if self._headless_frame_failed(result):
                self._headless_capture_gap((sid, original_guard))
                self._headless_quiet_gap()
            return result
        try:
            result=None
            turn_completed=False
            attention_result = None
            for offset in range(0,len(samples),512):
                if attention_result is not None and attention_owner() != admitted_attention_owner:
                    return {"reason": "stale_session_generation", "outputs": []}
                chunk=samples[offset:offset+512]
                result=await feed(chunk)
                if isinstance(result, dict) and result.get('reason') in {'audio_capture_busy', 'audio_turn_cancelled'}:
                    return result
                if not _ingress_guard():
                    return {"reason": "stale_session_generation", "outputs": []}
                if (isinstance(result, dict) and result.get('reason') == 'voice_attention_ignored'
                        and result.get('audio_status') == 'speech_end' and not result.get('pending')):
                    if admitted_attention_owner is None or attention_owner() != admitted_attention_owner:
                        return {"reason": "stale_session_generation", "outputs": []}
                    attention_result = result
                    continue
                if attention_result is not None and (not isinstance(result, dict) or result.get('pending')
                        or result.get('reason') not in {'collecting', 'too_short'}):
                    turn_completed = True
                    break
                # A completed turn changes the scenario node. Stop feeding the
                # remainder of the same upload so it cannot be mistaken for a new
                # turn or overwrite the useful result with a stale tail frame.
                if turn_finished(result):
                    turn_completed=True
                    break
            if flush_silence and not turn_completed:
                silence=tuple(0.0 for _ in range(320))
                config=getattr(getattr(getattr(self,"application",None),"s2s_audio",None),"config",None)
                silence_ms=min(1200,max(200,getattr(config,"vad_silence_ms",250)))
                # A mixed residual window and frame rounding cannot consume the
                # configured all-silent VAD hangover of this finished upload.
                flush_samples=math.ceil(silence_ms*16)+2*512
                for _ in range(math.ceil(flush_samples/len(silence))):
                    if attention_result is not None and attention_owner() != admitted_attention_owner:
                        return {"reason": "stale_session_generation", "outputs": []}
                    result=await feed(silence)
                    if isinstance(result, dict) and result.get('reason') in {'audio_capture_busy', 'audio_turn_cancelled'}:
                        return result
                    if not _ingress_guard():
                        return {"reason": "stale_session_generation", "outputs": []}
                    if (isinstance(result, dict) and result.get('reason') == 'voice_attention_ignored'
                            and result.get('audio_status') == 'speech_end' and not result.get('pending')):
                        if admitted_attention_owner is None or attention_owner() != admitted_attention_owner:
                            return {"reason": "stale_session_generation", "outputs": []}
                        attention_result = result
                        continue
                    if attention_result is not None and (not isinstance(result, dict) or result.get('pending')
                            or result.get('reason') not in {'collecting', 'too_short'}):
                        turn_completed = True
                        break
                    if turn_finished(result):
                        turn_completed=True
                        break
            if wait_for_turn and isinstance(result, dict) and result.get("reason") == "audio_retry":
                await self._publish_audio_completion(sid, result)
            if attention_result is not None and not turn_completed and attention_owner() != admitted_attention_owner:
                return {"reason": "stale_session_generation", "outputs": []}
            return attention_result if attention_result is not None and not turn_completed else result
        finally:
            self._release_audio_collection(sid, collection, abort=True)

    def _collect_events(self):
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            for event in self.publisher.events[self._event_cursor:]:
                remote.record_event(event)
        self._event_cursor=len(self.publisher.events)

    async def _publish_lighting_effect_frame(self, _frame: dict[str, Any]) -> None:
        # Background lighting transitions are canonical state changes too.
        # Publish them immediately so the WebPanel cannot remain stuck on the
        # first red wave stage or on the initial breathing phase.
        await self._publish_panel_state()

    async def reset(self, session_id: str | None = None):
        boundary = self.application._max_client_boundary
        if self.application.max_json:
            if boundary is None or (session_id is not None and session_id != boundary.session_id):
                return {"error": {"code": "validation_error", "message": "max_json reset requires its owned session"}}
            session_id = boundary.session_id
            # Fence before the Stand's own playback cleanup can yield.
            self.application._revoke_local_profile(session_id)
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            remote.invalidate("reset")
        self._cancel_story_audio()
        self._cancel_response_audio()
        await self.playback.stop()
        # Reset is an explicit installation-level operator action.  The UI
        # normally sends its stable session id ("stand"), while an API/WS
        # smoke test may have left another id active.  Reset both sides of
        # that binding and make the requested id the fresh cursor; otherwise
        # the next profile is rejected as installation_busy and the panel looks
        # personalized while the runtime is actually waiting for a profile.
        sid=session_id or self.active_session_id
        # The browser uses one stable id ("stand"), while API/WS smoke runs
        # may have created another id in the same installation. Reset is an
        # installation-level operator action: clear every orphan active
        # session before creating the fresh cursor.
        repository_items = getattr(self.application.sessions, "items", {})
        stale_ids = [
            current_id
            for current_id, current in list(repository_items.items())
            if current.installation_id == self.application.installation_id
            and current_id != sid
            and current.state not in {Lifecycle.ENDED, Lifecycle.IDLE}
        ]
        for stale_id in stale_ids:
            stale_result = await self.application.reset_session(stale_id)
            if stale_result.get("reset") is False:
                return stale_result
        result=await self.application.reset_session(sid)
        if result.get("reset") is False:
            return result
        self.active_session_id=sid
        self.results.clear(); self.errors.clear(); self.commands.clear(); self.latencies.clear()
        self.raw_frames.clear()
        self._complete_lighting_wave()
        reset_to_standby = getattr(self.application.led, "reset_to_standby", None)
        if callable(reset_to_standby):
            reset_to_standby(now=self.application.monotonic_now())
        else:
            self.lighting_output.clear_all()
        self.application.publisher.clear()
        self._event_cursor = 0
        # Each successful reset already retired its own episode. A new
        # request may have arrived while another session drained audio.
        self.operator.reset(clear_alerts=False)
        metrics=getattr(getattr(self.application, "runtime_manager", None), "engine", None)
        if metrics is not None and hasattr(metrics, "metrics"):
            metrics.metrics.clear()
        self.adapter.send({"type":"audio_stop","payload":{"token":0}})
        self._drain_device_commands(); await self._publish_panel_state(); return result

    def _enabled_buttons(self, session):
        """Derive affordances from the canonical mode, never from obsolete JSON."""
        if session is None:
            # A cold start has no visit yet. Presses do not select Home
            # items until a real lift, panel start, or completed hold.
            return [6]
        mode = str(session.current_node or "idle")
        state = self.application.canonical_runtime.sessions.get(session.session_id)
        if (state is not None and state.mode == mode and not state.interaction_open and state.handset == "down"
                and (mode in {"idle", "profile_ready"}
                     or (mode == "session_closed" and state.substate == "soft_end"))):
            # Before entry, six means hold-to-start silently, not conversation.
            return [6]
        if mode in {"exhibition_name_question", "exhibition_name_capture", "exhibition_age_prompt",
                    "exhibition_age_hint", "exhibition_age_selection", "exhibition_age_complete",
                    "exhibition_onboarding_complete"}:
            state = self.application.canonical_runtime.sessions.get(session.session_id)
            if state is None or state.mode != mode or state.safety_severity != "none":
                return []
            return [button for button in range(1, 8) if f"button_{button}" in state.expected_inputs]
        if mode in {"game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather", "support_menu"}:
            state = self.application.canonical_runtime.sessions.get(session.session_id)
            if (state is None or state.mode != mode or state.scene_menu_active != mode
                    or state.safety_severity != "none"):
                return []
            page = state.scene_menu_descriptor
            if not isinstance(page, dict) or page.get("scene") != mode:
                return []
            buttons = page.get("buttons")
            if not isinstance(buttons, (list, tuple)):
                return []
            # Reuse the committed mapping; rebuilding it here would verify
            # story files on every panel/PCM snapshot.
            return [button for button in buttons
                    if type(button) is int and 1 <= button <= 7
                    and f"button_{button}" in state.expected_inputs]
        if mode in {"personal_story_generating", "personal_story_validating", "fixed_story_choice_wave"}:
            if state is None or state.mode != mode or state.safety_severity != "none":
                return []
            # Match the handset and the public state. A fifth catalogue slot
            # still works; Help is not an action while preparing a story.
            return [button for button in range(1, 8)
                    if f"button_{button}" in state.expected_inputs
                    and (button != 5 or state.five_available())]
        if mode in {"fixed_story_playing", "personal_story_playing", "story_speech_analysis",
                    "story_pause_announcement", "story_paused", "story_resume_announcement"}:
            state = self.application.canonical_runtime.sessions.get(session.session_id)
            if state is None or state.mode != mode or state.safety_severity != "none":
                return []
            return [button for button in (6, 7) if f"button_{button}" in state.expected_inputs]
        if mode == "game_active" and state is not None and state.mode == mode:
            if state.substate == "game_exit_confirmation":
                return [6, 7]
            engine = state.game_engine_state
            if engine and engine.quiet_start and engine.game_id == state.active_game_id:
                # The silent rules survive a lift mid-game. Never make a
                # game answer (including a playable seven) into a menu key.
                from .game_engine import game_answer_buttons
                return sorted({*game_answer_buttons(engine), 7})
        if mode in {"bear_dialogue", "support_intake"}:
            state = self.application.canonical_runtime.sessions.get(session.session_id)
            if state is None or state.mode != mode or state.safety_severity == "urgent":
                return []
            if mode == "bear_dialogue" and state.pending_initiative:
                return [button for button in (1, 7)
                        if f"button_{button}" in state.expected_inputs
                        and (button != 1 or not state.active_audio_id)]
            # Consent becomes available only after its owned audio terminates.
            if mode == "bear_dialogue" and state.pending_game_offer:
                return ([1, 7] if state.game_offer_ready and not state.active_audio_id else [7])
            return [7]
        if mode == "wellbeing_check":
            # Back remains available even if speech is unavailable or interrupted.
            state = self.application.canonical_runtime.sessions.get(session.session_id)
            return [5, 7] if state and state.audio_open and not state.active_audio_id else [7]
        if mode in {"session_closed", "safety_stop"}:
            return []
        state = self.application.canonical_runtime.sessions.get(session.session_id)
        return [button for button in range(1, 8)
                if state is None or ((button != 5 or state.five_available())
                    and self.application.canonical_runtime.handset_button_available(state, button))]

    async def _publish_lighting_wave_stage(self, stage_index: int, commands) -> None:
        self._lighting_wave = {'active': True, 'stage': stage_index + 1, 'total_stages': len(READINESS_WAVE_GROUPS), 'elements': [command.element_id for command in commands]}
        await self._publish_panel_state(lighting_wave=dict(self._lighting_wave))

    def _complete_lighting_wave(self) -> None:
        self._lighting_wave = {'active': False, 'stage': len(READINESS_WAVE_GROUPS), 'total_stages': len(READINESS_WAVE_GROUPS), 'elements': []}

    def _record_legacy_led(self, payload: dict[str, Any]) -> None:
        self.commands.append({
            "at": time.time(),
            "type": "led_pattern",
            "sequence": len(self.commands) + 1,
            "payload": dict(payload),
        })

    @staticmethod
    def _safe_trace_item(item: dict[str, Any]) -> dict[str, Any]:
        """Only project fixed protocol names and numeric timing metadata."""
        event_names = EVENT_TYPES | {
            "handset_up", "handset_down", "button", "text",
            "anonymous", "anonymous_start", "button_pressed",
            "button_released", "button_hold", "button_long_hold",
        }
        states = set(canonical_state_nodes()) | {"idle"}
        result: dict[str, Any] = {}
        for key in ("input", "normalized_event", "canonical_event"):
            if item.get(key) in event_names:
                result[key] = item[key]
        for key in ("state_before", "state_after"):
            if item.get(key) in states:
                result[key] = item[key]
        for key in ("monotonic_timestamp", "timer_started", "timer_deadline"):
            value = item.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                result[key] = value
        effects = item.get("effects")
        if isinstance(effects, list):
            safe_effects = {"speak", "speak_dynamic", "stop_audio", "play_story",
                            "led_pattern", "led", "audio", "display"}
            result["effects"] = [effect for effect in effects if effect in safe_effects]
        audio = item.get("audio")
        if isinstance(audio, str) and audio.startswith("PHRASE_") and audio[7:].isdigit():
            result["audio"] = audio
        return result

    @staticmethod
    def _safe_cleanup_failure(item: dict[str, Any]) -> dict[str, Any]:
        result = {"type": "cleanup_failed", "status": "failed"}
        enums = {"resource": {"audio", "lighting"},
                 "operation": {"exhibition_reset", "interaction_idle", "profile_ready_expiry"},
                 "exception_type": {"RuntimeError", "OSError", "ConnectionError",
                                    "TimeoutError", "ValueError", "TypeError", "AttributeError"}}
        for key, allowed in enums.items():
            value = item.get(key)
            result[key] = value if isinstance(value, str) and value in allowed else "unknown"
        return result

    @staticmethod
    def _safe_diagnostic_item(item: dict[str, Any]) -> dict[str, Any]:
        if item.get("type") == "cleanup_failed":
            return HardwareIntegrationStand._safe_cleanup_failure(item)
        if item.get('kind') == 'audio_admission_rejected':
            result = {'kind': 'audio_admission_rejected'}
            enums = {
                'stage': {'lifecycle_before_safety', 'reservation', 'lifecycle_after_safety',
                          'phase_after_safety', 'stt_untrusted'},
                'code': {'stale_session_generation', 'stale_state_version', 'stale_sequence',
                         'handset_changed', 'stt_low_confidence', 'idempotent_duplicate'},
            }
            for key, values in enums.items():
                result[key] = item.get(key) if isinstance(item.get(key), str) and item[key] in values else 'unknown'
            for key in ('capture_current', 'phase_current', 'revision_current',
                        'sequence_current', 'lifecycle_current', 'stt_trusted'):
                if type(item.get(key)) is bool:
                    result[key] = item[key]
            at = item.get('at_monotonic')
            if type(at) in (int, float) and math.isfinite(at) and at >= 0:
                result['at_monotonic'] = at
            return result
        allowed = {
            "kind", "code", "status", "component", "stage", "error_code",
            "content_id", "asset_ref", "operation", "source",
            "generation", "at_monotonic",
        }
        result = {key: item[key] for key in allowed if key in item}
        if item.get("kind") == "input_safety_decision":
            # Never expose arbitrary adapter strings through diagnostic fields.
            codes = {"deterministic", "semantic", "mock_deterministic",
                     "input_safety_uncertain", "input_safety_timeout",
                     "input_safety_invalid", "input_safety_unavailable"}
            result["code"] = item.get("code") if item.get("code") in codes else "unknown"
            if item.get("safety_severity") in {"none", "concern", "urgent"}:
                result["safety_severity"] = item["safety_severity"]
            for key in ("safety_verified", "stt_trusted"):
                if type(item.get(key)) is bool:
                    result[key] = item[key]
            latency = item.get("latency_ms")
            if type(latency) in (int, float) and math.isfinite(latency) and latency >= 0:
                result["latency_ms"] = latency
        return result

    @staticmethod
    def _safe_input_diagnostics(value: Any) -> dict[str, Any]:
        """Fixed, bounded HID evidence; never paths, tokens or arbitrary text."""
        if not isinstance(value, dict):
            return {}
        result = {"level_source": "last_observed_hid"}
        for key in ("ready", "reader_alive", "input_desynchronized",
                    "semantic_input_accepted", "physical_ready"):
            if type(value.get(key)) is bool:
                result[key] = value[key]
        for key in ("events", "raw_key_events", "errors", "unverified_events", "raw_presses",
                    "raw_releases", "raw_repeats", "suppressed_duplicates", "read_attempts",
                    "read_batches", "full_read_batches"):
            item = value.get(key)
            if type(item) is int and 0 <= item < 2 ** 63:
                result[key] = item
        for key in ("read_attempt_gap_max_ms", "sleep_overshoot_max_ms"):
            item = value.get(key)
            if type(item) in (int, float) and 0 <= item <= 60000 and math.isfinite(item):
                result[key] = item
        read_at = value.get("last_read_attempt_monotonic")
        if type(read_at) in (int, float) and 0 <= read_at <= 10 ** 15 and math.isfinite(read_at):
            result["last_read_attempt_monotonic"] = read_at
        status = value.get("status")
        if isinstance(status, str) and status in {"active", "stopped", "device_unavailable", "device_disconnected",
                      "reader_exception", "dispatch_failure", "input_desynchronized"}:
            result["status"] = status
        levels = value.get("pressed_buttons")
        if (isinstance(levels, (list, tuple)) and len(levels) <= 8
                and all(type(item) is int and item in (*range(1, 8), 57) for item in levels)):
            result["pressed_buttons"] = sorted({item for item in levels
                if type(item) is int and item in range(1, 8)})
            result["space_pressed"] = any(type(item) is int and item == 57 for item in levels)
        edge = value.get("last_raw_key")
        if (isinstance(edge, dict) and isinstance(edge.get("kind"), str)
                and edge["kind"] in {"press", "release", "repeat"}):
            control = edge.get("control")
            if isinstance(control, str) and control in {"button", "handset"}:
                safe = {"kind": edge["kind"], "control": control}
                if control == "button" and type(edge.get("button_id")) is int and edge["button_id"] in range(1, 8):
                    safe["button_id"] = edge["button_id"]
                at = edge.get("at_monotonic")
                if type(at) in (int, float) and 0 <= at <= 10 ** 15:
                    safe["at_monotonic"] = at
                result["last_raw_key"] = safe
        raw = value.get("raw_transport")
        raw_fields = {"state","owner_current","control_onhook_verified","interrupt_verified",
                      "standby_armed","report_count","semantic_event_count","last_report_age_s"}
        if isinstance(raw,dict) and set(raw)==raw_fields:
            states = {"control_onhook_waiting_raw_interrupt","raw_onhook_ready","actual_first_lift",
                      "admitted_raw_owner","waiting_raw_onhook","waiting_control","fenced"}
            booleans = ("owner_current","control_onhook_verified","interrupt_verified")
            age_s = raw.get("last_report_age_s")
            if (raw.get("state") in states and all(type(raw.get(k)) is bool for k in booleans)
                    and (raw["standby_armed"] is None or type(raw["standby_armed"]) is bool)
                    and all(type(raw.get(k)) is int and 0<=raw[k]<2**63 for k in ("report_count","semantic_event_count"))
                    and (age_s is None or (type(age_s) in (int,float) and math.isfinite(age_s) and 0<=age_s<=86400))):
                result["raw_transport"] = dict(raw)
        return result

    def _project_input_diagnostics(self,value):
        safe = self._safe_input_diagnostics(value)
        raw = safe.get("raw_transport")
        if raw is not None:
            arm = self._raw_standby_arm
            key = self._bench_owner_key()
            raw["standby_armed"] = bool(arm is not None and arm.owner == key
                and self._raw_hid_owner() is not None and raw["owner_current"]
                and raw["state"] == "control_onhook_waiting_raw_interrupt"
                and self._capture_hid_fault is None and self._bench_dark_owner == key
                and arm.dark_generation == self._bench_dark_receipt_generation
                and arm.dark_generation == self._bench_current_dark_drain_generation()
                and arm.model_generation == self._raw_model_generation()
                and arm.edge_serial == self._handset_physical_edge_serial and self._bench_clean_context())
            qualified = bool(raw["owner_current"] and raw["interrupt_verified"]
                and raw["state"] == "admitted_raw_owner" and self._hid_status.get("state") == "active")
            safe["physical_ready"] = qualified
            safe["semantic_input_accepted"] = qualified and self._bench_admission_permitted()
        return safe

    def _input_diagnostics(self) -> dict[str, Any]:
        return self._project_input_diagnostics(_hid_diagnostics(self.input_adapter))

    def _lighting_diagnostics(self) -> dict[str, Any]:
        runtime = (self.lighting_serial.diagnostics() if self.lighting_serial is not None
                   else dict(getattr(self, "_lighting_status", {})))
        output_diagnostics = getattr(self.lighting_output, "diagnostics", None)
        if callable(output_diagnostics):
            output = output_diagnostics()
            for key in ("output_ready", "initial_dark_pending", "generation_failed", "pending_batches", "in_flight",
                        "max_pending_batches", "submitted_batches", "written_batches",
                        "dropped_batches", "failed_batches", "overflow_batches", "generation",
                        "last_failure", "first_failure", "dark_recovery_attempts", "dark_recovery", "fault_latched"):
                if key in output:
                    runtime[key] = output[key]
        runtime["owner_fault_latched"] = getattr(self, "_lighting_fault", None) is not None
        runtime["state_kind"] = "desired_targets"
        # A completed host write is not a firmware acknowledgement or optical
        # measurement. Do not claim observed physical brightness from targets.
        runtime["firmware_acknowledged"] = False
        return runtime

    def physical_hardware_ready(self) -> bool:
        """Live host-side controls/audio readiness, not acoustic/firmware acceptance."""
        if getattr(self, "_usb", None) and (self._recoverable_hardware_stop() or self._missing_hangup()):
            # A pickup here would only change the hook, without a greeting.
            return False
        return self._guardian_admission_permitted() and self._physical_endpoints_ready()

    def _physical_endpoints_ready(self) -> bool:
        if (self.hardware_mode != "physical" or self._closed or self._physical_output_faulted()
                or getattr(self, "_clinical_cleanup_task", None) is not None):
            return False
        try:
            usb = getattr(self, "_usb", None)
            if usb and not (
                    self._usb.live("hid") and self._usb.live("lighting") and self._clinical_audio_live()
                    and self._capture_hid_fault is None and self.input_adapter.is_ready()):
                return False
            hid = _hid_diagnostics(self.input_adapter)
            raw = self._raw_hid_owner()
            if raw is not None and not raw.admitted_raw_current():
                return False
            return bool(
                self._hid_status.get("state") == "active"
                and hid.get("physical_ready")
                and self._lighting_status.get("state") == "available"
                and self.lighting_serial is not None
                and (light := self._lighting_diagnostics()).get("ready")
                and light.get("output_ready", True) and not light.get("initial_dark_pending")
                # The verified USB path above already checked this same live
                # PortAudio output and capture. Do not query devices twice
                # for one synchronous admission decision. No cross-call cache.
                and (usb or (self.playback.readiness().get("ready")
                             and self.audio_input is not None and self.audio_input.is_ready()))
                and self._headless_audio_status.get("state") == "active"
            )
        except Exception:
            return False

    def admission_dependencies_ready(self) -> bool:
        # Anonymous use may continue without RFID. All physical sessions
        # require usable audio, handset and lighting, regardless of identity.
        return self.hardware_mode != "physical" or self.physical_hardware_ready()

    def usb_recovery_guard_snapshot(self) -> dict[str, Any]:
        """Current local retirement receipt; never a reset or physical-dark lease.

        Called by the authenticated async route on the owner loop. No
        sysfs/PortAudio/ioctl, mutations, cleanup, or semantic dispatch.
        The native owner separately verifies exact absent USB topology.
        """
        stamp = time.monotonic_ns() // 1000
        negative = {
            "schema": 1, "sampled_mono_us": stamp, "known": False,
            "active_visit": True, "urgent": True, "alerts": True,
            "manual": True, "speech": True, "cleanup_complete": False,
            "hid_released": False, "lighting_released": False, "audio_released": False,
            "pending_writes": None, "in_flight": None,
            "physical_admission_closed": False, "canonical_handset": "unknown",
            "canonical_mode": "unknown", "session_generation": None,
            "hid_generation": None, "lighting_fault_generation": None,
            "firmware_acknowledged": False,
        }
        try:
            if self.hardware_mode != "physical" or self._closed or self._usb is None:
                return negative
            app = self.application
            states = tuple(app.canonical_runtime.sessions.values())
            cur = app.canonical_runtime.sessions.get(self.active_session_id)
            active = any(s.interaction_open or s.handset != "down" for s in states)
            urgent = any(s.safety_severity != "none" or s.support_alert_kind
                         or s.non_critical_alert_kind for s in states)
            alerts = self.operator.has_active_alerts()
            manager = self._manual_control_owner
            manual = bool(manager.overlay is not None or manager.lease is not None
                          or manager.busy or manager.lock.locked())
            speech = bool((manager.worker is not None and not manager.worker.done())
                          or (manager.speech_receipt or {}).get("status") in {"generating", "playing"})
            released = {role: self._clinical_host_role_released(role)
                        for role in ("hid", "lighting", "audio")}
            diag = getattr(self.lighting_output, "diagnostics", None)
            light = diag() if callable(diag) else {}
            pending = light.get("pending_batches")
            inflight = light.get("in_flight")
            # Serial owner can be absent after its verified close. Only the
            # same actual release predicate licenses zero pending in this case.
            if released["lighting"] and self.lighting_serial is None and light.get("backend") != "serial":
                pending, inflight = 0, False
            if type(pending) is not int or pending < 0:
                pending = None
            if type(inflight) is not bool:
                inflight = None
            def settled(task):
                return task is None or (task.done() and not task.cancelled() and task.exception() is None)
            no_cleanup = (
                self._clinical_cleanup_task is None and self._lighting_fault_future is None
                and self._hid_loss_future is None and not self._audio_cleanup_due
                and all(settled(t) for t in (self._capture_stop_task, self._lighting_device_stop_task,
                                             self._headless_audio_task))
                and not self._headless_output_owners
                and not app._active_audio
                and not app.bounded_s2s.active_tasks and not app.bounded_s2s.active_queues
                and self._physical_pending_count == 0
                and self._handset_down_timer is None
                and not self._physical_pending)
            cleanup = bool(no_cleanup and all(released.values()) and pending == 0 and inflight is False)
            # No admitted reader or current native output remains. This says
            # nothing about physical hook level or brightness after loss.
            ingress_closed = bool(all(released.values())
                and (self._capture_hid_fault is not None
                     or self._hid_status.get("semantic_input_accepted") is False)
                and self._physical_pending_count == 0)
            mode = cur.mode if cur is not None else "idle"
            handset = cur.handset if cur is not None else "down"
            if mode not in {"idle", "safety_stop"}:mode = "other"
            if handset not in {"up", "down"}:handset = "unknown"
            return {
                **negative, "known": True, "active_visit": bool(active), "urgent": bool(urgent),
                "alerts": bool(alerts), "manual": manual, "speech": speech,
                "cleanup_complete": cleanup, "hid_released": released["hid"],
                "lighting_released": released["lighting"], "audio_released": released["audio"],
                "pending_writes": pending, "in_flight": inflight,
                "physical_admission_closed": ingress_closed, "canonical_handset": handset,
                "canonical_mode": mode, "session_generation": int(cur.state_version) if cur is not None else 0,
                "hid_generation": int(self._hid_generation),
                "lighting_fault_generation": int(self._lighting_fault_generation),
            }
        except Exception:
            return negative

    def audio_recovery_guard_snapshot(self):
        guard=self.usb_recovery_guard_snapshot()
        receipts=self._audio_retirement_receipts()
        if self.hardware_mode!="physical" or self._usb is None:
            return {"schema":1,"phase":"idle","incident_id":None,"failed_directions":[],
                "sampled_mono_us":time.monotonic_ns()//1000,"capture_generation":getattr(self,"_capture_generation",0),
                "terminal_close_uncertain":False,"audio_io_in_flight":True,"audio_cleanup_pending":True,
                "local_work_pending":True,"known_unprotected":False,"bench_admission_closed":False,
                **{k:guard[k] for k in ("known","active_visit","urgent","alerts","manual","speech","canonical_handset","canonical_mode","hid_generation","lighting_fault_generation","session_generation","audio_released","pending_writes","in_flight","firmware_acknowledged")}}
        terminal=self._audio_retirement_terminal()
        app=self.application
        pending_audio=bool(self.playback._io_future is not None or self.playback._play_lock.locked()
            or any(t is not None and not t.done() for t in (self._headless_audio_task,self._capture_stop_task)))
        cleanup_pending=bool(any(t is not None and not t.done() for t in (self._clinical_cleanup_task,self._lighting_device_stop_task))
            or self._lighting_fault_future is not None or self._hid_loss_future is not None
            or (self._audio_cleanup_due and not terminal))
        queue=self._headless_audio_queue
        drain=self._headless_dialogue_drain
        local_work=bool(self._headless_output_owners or app._active_audio
            or self._headless_dispatching is not None or (queue is not None and not queue.empty())
            or (drain is not None and not drain[2].done())
            or app.bounded_s2s.active_tasks or app.bounded_s2s.active_queues or self._physical_pending_count
            or self._physical_pending or self._handset_down_timer is not None)
        known_unprotected=(guard["known"] is True and guard["canonical_handset"]=="down"
            and guard["canonical_mode"] in {"idle","safety_stop"}
            and all(guard[k] is False for k in ("active_visit","urgent","alerts","manual","speech")))
        return {"schema":1,"phase":"terminal_close_unverified" if terminal else ("native_retirement_pending" if receipts or self._audio_cleanup_due else "idle"),
            "incident_id":hashlib.sha256(json.dumps(receipts,sort_keys=True,separators=(",",":")).encode("ascii")).hexdigest()[:32] if receipts else None,
            "failed_directions":sorted(receipts),"sampled_mono_us":time.monotonic_ns()//1000,
            "capture_generation":self._capture_generation,"terminal_close_uncertain":terminal,
            "audio_io_in_flight":pending_audio,"audio_cleanup_pending":cleanup_pending,"local_work_pending":local_work,
            "known_unprotected":known_unprotected,"bench_admission_closed":bool(self._bench_admission_required and not self._bench_admission_permitted()),
            **{k:guard[k] for k in ("known","active_visit","urgent","alerts","manual","speech","canonical_handset","canonical_mode","hid_generation","lighting_fault_generation","session_generation","audio_released","pending_writes","in_flight","firmware_acknowledged")}}

    def lighting_recovery_guard_snapshot(self):
        """Actual local release/hold receipt, never native detach authority."""
        recovery=self._lighting_role_recovery
        guard=self.usb_recovery_guard_snapshot()
        candidate=self._usb.inspect("lighting") if self._usb else None
        attach=getattr(self,"_usb_attach_task",None)
        same=bool(candidate is not None and candidate==recovery.candidate)
        known_unprotected=(guard["known"] is True and guard["canonical_handset"]=="down"
            and guard["canonical_mode"] in {"idle","safety_stop"}
            and all(guard[k] is False for k in ("active_visit","urgent","alerts","manual","speech")))
        result={**recovery.identity(),"phase":recovery.phase,
                "sampled_mono_us":time.monotonic_ns()//1000,
                "failed_fresh_dark_count":recovery.failures,
                "diagnostic_stage":"output_batch_write" if recovery.failures>=3 else None,
                "cause_type":"TimeoutError" if recovery.failures>=3 else None,
                "lighting_role_present":candidate is not None,"same_guest_incarnation":same,
                "lighting_released":guard["lighting_released"],"pending_writes":guard["pending_writes"],
                "in_flight":guard["in_flight"],"bench_admission_closed":bool(self._bench_admission_required
                    and not self._bench_admission_permitted()),"attach_in_flight":bool(attach and not attach.done()),
                "hold_remaining_ms":max(0,int((recovery.until-recovery.clock())*1000))
                    if recovery.phase=="retired_wait_host_detach" else None,
                "known_unprotected":known_unprotected,"firmware_acknowledged":False}
        result.update({k:guard[k] for k in ("known","active_visit","urgent","alerts","manual","speech",
                     "canonical_handset","canonical_mode","hid_generation","lighting_fault_generation","session_generation")})
        return result

    async def lighting_recovery_transition(self,body,*,complete=False):
        async with self._hardware_lifecycle_lock():
            recovery=self._lighting_role_recovery
            status=self.lighting_recovery_guard_snapshot()
            if (not recovery.enabled or status["known_unprotected"] is not True
                    or status["lighting_released"] is not True or status["pending_writes"]!=0
                    or status["in_flight"] is not False or status["bench_admission_closed"] is not True
                    or status["attach_in_flight"] is not False):
                return None
            if complete:
                accepted=recovery.complete(body)
            else:
                if (status["phase"]!="retired_wait_host_detach" or status["same_guest_incarnation"] is not True
                        or status["lighting_role_present"] is not True or status["failed_fresh_dark_count"]<3):
                    return None
                accepted=recovery.reserve(body)
            return self.lighting_recovery_guard_snapshot() if accepted else None

    def health_snapshot(self) -> dict[str, Any]:
        """Bounded, read-only operational contract with no session content."""
        state = dict(getattr(self.application, "last_canonical_state", {}) or {})
        mode = str(state.get("mode") or "idle")
        handset = "up" if state.get("handset") == "up" else "down"
        audio = dict(self.playback.readiness()) if hasattr(self.playback, "readiness") else {"ready": True}
        audio_state = "available" if audio.get("ready") else "unavailable"
        if self.hardware_mode != "physical" and audio.get("ready"):
            audio_state = "simulated"
        hid_status = dict(getattr(self, "_hid_status", {}) or {})
        hid_state = str(hid_status.get("state") or "unavailable")
        try:
            live_hid = _hid_diagnostics(self.input_adapter) if self.hardware_mode == "physical" else {}
        except Exception:
            live_hid = {}
        raw_status = None
        if self._raw_hid_owner() is not None:
            projected = self._project_input_diagnostics(live_hid)
            raw_status = projected.get("raw_transport")
            live_hid = {**live_hid,"physical_ready":projected.get("physical_ready") is True}
            hid_status["semantic_input_accepted"] = projected.get("semantic_input_accepted") is True
        if self.hardware_mode != "physical":
            hid_state = "simulated"
        lighting_state = str(getattr(self, "_lighting_status", {}).get("state") or "unavailable")
        lighting_runtime = self._lighting_diagnostics()
        light_check = None
        if self.hardware_mode == "physical" and self.lighting_serial is not None and (
                not lighting_runtime.get("ready", False) or not lighting_runtime.get("output_ready", True)
                or lighting_runtime.get("initial_dark_pending", False)
                or lighting_runtime.get("owner_fault_latched", False)):
            # A serial adapter can open successfully and fail later while a
            # USB CDC device is busy.  Readiness must reflect the live
            # transport, otherwise the panel claims production readiness
            # while effects are only being retained in memory.
            lighting_state = "unavailable"
        report = self.scenarios.report() if hasattr(self, "scenarios") else {}
        voice = report.get("voice", {}) if isinstance(report, dict) else {}
        errors = int(voice.get("summary", {}).get("error_count", 0)) if isinstance(voice, dict) else 0
        warnings = int(voice.get("summary", {}).get("warning_count", 0)) if isinstance(voice, dict) else 0
        content_status = "invalid" if errors else "warning" if warnings or int(voice.get("approved_recorded_count", 0)) == 0 else "valid"
        degraded = self._startup_state == "degraded" or any(value == "unavailable" for value in (audio_state, hid_state, lighting_state)) or (self.hardware_mode == "physical" and hid_state != "active")
        last_error = None
        if self._startup_diagnostics:
            last_error = self._startup_diagnostics[-1].get("code")
        if last_error is None and self.errors:
            last_error = self.errors[-1].get("error_code") or self.errors[-1].get("stage")
        if last_error is None and lighting_state == "unavailable" and self.hardware_mode == "physical":
            last_error = "lighting_unavailable"
        local_demo = self.settings.max_client_source == "local_demo"
        managed_max = self.settings.max_client_source in {"local_demo", "expo_phone"}
        hardware_ready = self.physical_hardware_ready()
        runtime_admitted = bool(self._admits_physical_users and self._admits_physical_users())
        usb = getattr(self, "_usb", None)
        if usb:
            if not self._clinical_audio_live():
                audio_state = "unavailable"
            if not usb.live("hid"):
                hid_state = "device_unavailable"
            if hid_state != "active" or not live_hid.get("physical_ready", False):
                hid_status["semantic_input_accepted"] = False
            if not usb.live("lighting") or self.lighting_serial is None:
                lighting_state = "unavailable"
            elif lighting_state == "unavailable":
                # Do not diagnose a missing speaker when the safety stop
                # has revoked audio after a light-controller write failure.
                if self._physical_output_faulted():
                    last = lighting_runtime.get("last_failure") or {}
                    light_check = ("write_timeout" if last.get("cause_type") == "TimeoutError"
                                   and last.get("stage") == "output_batch_write" else "transport")
                elif lighting_runtime.get("initial_dark_pending"):
                    light_check = "checking"
            worker = self._headless_audio_task
            capture_running = worker is not None and not worker.done()
            degraded = degraded or not hardware_ready
        if managed_max or usb:
            degraded = degraded or not runtime_admitted
        return {
            "status": "degraded" if degraded else "ready",
            "hardware_mode": self.hardware_mode,
            "venue_context": getattr(self.application.settings, "venue_context", "clinical"),
            "phone_connected": hardware_ready,
            "physical_hardware_ready": hardware_ready,
            **({"guardian":self._guardian_status()} if getattr(self,"_guardian",None) is not None else {}),
            **({"bench_restart_admission":self._bench_admission_status()}
               if getattr(self,"_bench_admission_required",False) else {}),
            **({"lighting_role_recovery":{"phase":self._lighting_role_recovery.phase,
                    "failed_fresh_dark_count":self._lighting_role_recovery.failures}}
               if getattr(self,"_lighting_role_recovery",None) is not None and
                    (self._lighting_role_recovery.enabled or self._lighting_role_recovery.phase!="idle") else {}),
            **({"software_runtime_usable": runtime_admitted,
                "production_ready": False,
                "identity": self.application.identity_status(),
                "production_blockers": (["synthetic_demo_data"] if local_demo else [])
                    + ["max_client_production_acceptance_pending"]}
               if managed_max else {}),
            "mode": self.settings.runtime_mode,
            "canonical_state": mode,
            "handset": handset,
            **({"usb_roles": dict(usb.status), "usb_host_recovery": self._usb_host.snapshot(),
                "audio_input_ready": bool(self._audio_bound and capture_running and self.audio_input.is_ready() and usb.live("audio")),
                "audio_output_ready": bool(self._audio_bound and audio.get("ready") and not self.playback.output_failed
                    and usb.audio_output_probe_current(self.playback.device)),
                "audio_fault": self._headless_audio_status.get("error_code")} if usb else {}),
            "audio": {"status": audio_state, "provider": audio.get("provider")},
            "hid": {"status": hid_state, "generation": int(hid_status.get("generation") or 0), "semantic_input_accepted": bool(hid_status.get("semantic_input_accepted", self.hardware_mode != "physical" or hid_state == "active")), "initial_level_sync": hid_status.get("initial_level_sync", {"status": "simulated" if self.hardware_mode != "physical" else "not_attempted"}), "physical_ready": bool(self.hardware_mode == "physical" and hid_state == "active" and live_hid.get("physical_ready", False)), "restart_allowed": bool(self.hardware_mode == "physical" and hid_state in {"device_unavailable", "initial_level_unavailable", "device_disconnected", "input_desynchronized", "reader_exception", "dispatch_failure", "stopped"}), **({"raw_transport":raw_status} if raw_status is not None else {})},
            "lighting": {"status": lighting_state, **({"check": light_check} if light_check else {})},
            "content": {
                "status": content_status,
                "catalog_version": voice.get("catalog_version"),
                "valid_count": voice.get("valid_count"),
                "approved_count": voice.get("approved_count", voice.get("approved_recorded_count")),
                "pending_count": len(voice.get("pending_approval", [])),
                "placeholder_count": voice.get("status_counts", {}).get("placeholder", 0),
                "error_count": errors,
                "warning_count": warnings,
                "simulator_usable": voice.get("simulator_usable"),
                "catalog_technically_valid": voice.get("catalog_technically_valid"),
                "physical_audio_verified": False,
                "production_ready": False,
                "required_exact_contract": [
                    {
                        key: item[key]
                        for key in ("requirement", "phrase_id", "status", "asset_exists", "approved", "exact")
                        if isinstance(item, dict) and key in item
                    }
                    for item in voice.get("required_exhibition_contract", [])
                    if isinstance(item, dict)
                ],
            },
            "config": self.settings.operational_snapshot(),
            "session": {
                "active": bool(handset == "up"),
                "generation": int(state.get("state_version") or 0),
            },
            "diagnostics": {
                "last_error_code": last_error,
                "startup_diagnostics": [self._safe_diagnostic_item(item) for item in list(self._startup_diagnostics)[-10:]],
            },
        }

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """Read-only bounded trace projection for WebPanel/CI smoke."""
        trace = [self._safe_trace_item(item) for item in list(getattr(self.application, "canonical_trace", ()))[:-51:-1]]
        diagnostics = [self._safe_diagnostic_item(item) for item in list(getattr(self.application, "canonical_diagnostics", ()))[:-51:-1]]
        diagnostic_items = list(reversed(diagnostics))
        diagnostic_items.append({"connection": self.hub.lease_snapshot()})
        return {
            "health": self.health_snapshot(),
            "trace": list(reversed(trace)),
            "diagnostics": diagnostic_items,
            "lighting_hardware": self._lighting_diagnostics(),
            "input_hardware": self._input_diagnostics(),
            # Bounded and redacted, but lossless for every physical lighting ID.
            "physical_lighting": dict(self.lighting_output.snapshot()),
        }

    def _current_host_output(self):
        """A current owner's content reached the host writer; never proof of sound at the handset."""
        native = self.playback
        if not isinstance(native, SoundDevicePlaybackController):
            return None
        app, sid = self.application, self.active_session_id
        state = app.canonical_runtime.sessions.get(sid)
        if state is None or not state.interaction_open:
            return None
        lease = app._active_audio.get(sid)
        if (lease and state.playback_lease and lease.get("playback_lease") == state.playback_lease
                and lease.get("generation") == app._session_epochs.get(sid, 0)
                and lease.get("content_id") == state.active_audio_id
                and native.content_written_for(sid, lease.get("token"))):
            return {"kind": "host_pcm_written", "status": "playing"}
        queue = getattr(getattr(app, "bounded_s2s", None), "active_queues", {}).get(sid)
        worker = getattr(queue, "worker", None)
        if (state.audio_open and worker is not None and worker in self._headless_output_owners
                and not worker.done() and not worker.cancelling()
                and native.content_written_for(sid, queue.token, worker)):
            return {"kind": "host_pcm_written", "status": "playing"}
        return None

    def _panel_audio_status(self):
        """Follow the current playback across light, hook and button-only events."""
        app = self.application
        sid = self.active_session_id
        lease = getattr(app, "_active_audio", {}).get(sid)
        runtime = getattr(app, "canonical_runtime", None)
        state = getattr(runtime, "sessions", {}).get(sid)
        # A drained invitation can still be in the completion callback
        # while the next answer is being rendered. Match by lease.
        if (state is not None and state.interaction_open and state.audio_open
                and state.playback_lease and state.audio_status == "queued"
                and (not lease or lease.get("playback_lease") != state.playback_lease)
                and (state.active_audio_id or "").startswith("TYPED_")
                and (state.mode == "schedule_weather" or (
                    is_information_dialogue(state.mode, state.safety_severity)
                    and state.dialogue_information_kind))):
            return "preparing"
        if lease:
            if (state is not None and state.interaction_open and state.playback_lease
                    and state.playback_lease == lease.get("playback_lease")
                    and state.active_audio_id == lease.get("content_id")
                    and app._session_epochs.get(sid, 0) == lease.get("generation")
                    and lease.get("status") in {"queued", "playing", "paused", "finished",
                                               "failed", "unavailable", "cancelled"}):
                # Observe output without injecting graph events or opening capture.
                owner = getattr(self, "_panel_pcm_owner", None)
                if (lease["status"] == "queued" and owner and state.audio_open
                        and owner[0] == PlaybackHandle(sid, lease.get("generation"),
                            lease.get("playback_id"), state.playback_lease,
                            state.active_audio_id, lease.get("token"))
                        and isinstance(self.playback, SoundDevicePlaybackController)
                        and self.playback.content_written_for(sid, owner[0].token, owner[1])):
                    return "playing"
                return lease["status"]
        elif (state is not None and state.interaction_open and state.audio_open
              and isinstance(getattr(self, "playback", None), SoundDevicePlaybackController)):
            # Ordinary generated speech belongs to the bounded turn's queue,
            # with no separate recorded-asset lease.
            queue = getattr(getattr(app, "bounded_s2s", None), "active_queues", {}).get(sid)
            worker = getattr(queue, "worker", None)
            if (worker in self._headless_output_owners and not worker.done()
                    and not worker.cancelling() and self.playback.content_written_for(sid, queue.token)):
                return "playing"
        # Keep terminal diagnostics and effects with their own delivery path.
        effects = getattr(app, "last_canonical_effects", ()) or ()
        return next((e["audio_status"] for e in reversed(effects) if e.get("audio_status")
                     and not (e.get("playback_lease") and e["audio_status"] in {"queued", "playing"})),
                    "idle")

    def snapshot(self):
        # Freeze bounded buffers before Python-level redaction: UART callbacks
        # may append while a projection runs. Never iterate a live deque here.
        session=self.application.sessions.get(self.active_session_id)
        lighting = self.lighting_output.snapshot()
        # Lossless physical projection. The led field below is intentionally
        # only a UI/menu compatibility projection and must not be used as
        # hardware state because it aggregates away the physical channel layout.
        physical_lighting = {str(element_id): int(lighting[str(element_id)]) for element_id in LIGHTING_ELEMENT_IDS}
        led_projection = canonical_led_state_from_lighting(lighting)
        input_diagnostics = self.input_adapter.diagnostics() if self.input_adapter is not None else {"backend": "hid" if self.hardware_mode == "physical" else "fake", "ready": self.hardware_mode != "physical"}
        input_diagnostics["stand_status"] = dict(getattr(self, "_hid_status", {"state": "not_started"}))
        if self._input_start_error is not None:
            input_diagnostics["startup_error"] = dict(self._input_start_error)
        audio_readiness = dict(self.playback.readiness()) if hasattr(self.playback, "readiness") else {"ready": True, "backend": "browser"}
        audio_input = dict(self.audio_input.diagnostics()) if self.audio_input is not None else {"ready": True, "backend": "browser", "direction": "input", "state": "webpanel"}
        audio_input["stand_status"] = dict(self._headless_audio_status)
        audio_input["dropped_frames"] = int(self._headless_audio_dropped)
        audio_input['capture_discontinuities'] = int(self._headless_capture_discontinuities)
        audio_input['quarantined_frames'] = int(self._headless_quarantined_frames)
        audio_readiness["runtime_diagnostics"] = [
            self._safe_diagnostic_item(item) for item in
            list(getattr(self.application, "audio_runtime_diagnostics", ()))[-20:]
            if isinstance(item, dict)
        ]
        # Dispatch history is not a live speaker. A completed or superseded
        # recording must not keep an old item on screen during an idle visit.
        audio_readiness["active_playback"] = self._current_host_output()
        audio_readiness["last_audio_error"] = next((item for item in reversed(audio_readiness["runtime_diagnostics"])
                                                    if item.get("kind") in {"audio_playback_failed", "audio_dispatch_failed", "recorded_phrase_unavailable"}), None)
        identity_status = self.application.identity_status() if hasattr(self.application, "identity_status") else {"identity_ready": False, "reader_ready": False}
        return {"identity": identity_status, "identity_ready": bool(identity_status.get("identity_ready")), "reader_ready": bool(identity_status.get("reader_ready")),
                "transport":{"kind":"pty_uart_jsonl_crc32","slave_path":self.pty.slave_path,
                             "protocol_version":"1","story_audio_mode":"catalog_wav","hardware":self.adapter.health()},
                "session":{"session_id":self.active_session_id,"state":session.state.value if session else "NONE",
                           "node":session.current_node if session else None,"scenario":session.scenario_id if session else None,
                           "handset_up":session.handset_up if session else False,
        "enabled_buttons":self._enabled_buttons(session),
                           "anonymous":session.anonymous if session else None,"retries":session.retries if session else 0},
                "visual_only": session.visual_only if session else False,
                "raw_frames":[{"at":item.get("at"), "direction":item.get("direction"),
                               "raw":"[UART payload omitted from diagnostics]",
                               "decoded":{"type":(item.get("decoded") or {}).get("type"),
                                          "sequence":(item.get("decoded") or {}).get("sequence"),
                                          "payload":self._panel_payload((item.get("decoded") or {}).get("payload"))}}
                              for item in tuple(self.raw_frames)],
                "commands":[{"at":item.get("at"), "type":item.get("type"),
                             "sequence":item.get("sequence"),
                             "payload":self._panel_payload(item.get("payload"))}
                            for item in tuple(self.commands)],
                "events":[{key: item[key] for key in ("type", "event_type", "sequence", "timestamp", "source")
                           if key in item} for item in self.publisher.events[-300:] if isinstance(item, dict)],
                "results":list(self.results),
                # lighting is canonical; led is UI compatibility derived
                # from it, never from legacy led_pattern commands.
                "led":led_projection,
                "lighting":lighting,
                "physical_lighting":physical_lighting,
                "lighting_wave": dict(self._lighting_wave),
                "lighting_effects": (self.application.led.effect_snapshot() if callable(getattr(self.application.led, "effect_snapshot", None)) else {}),
                "hardware": {"transport_mode": self.hardware_mode, "lighting": self._lighting_diagnostics(), "input": input_diagnostics, "audio": audio_readiness, "audio_input": audio_input, "acceptance": "physical" if self.hardware_mode == "physical" else "simulator"},
                "button_contract":button_contract(),
                "latencies":list(self.latencies),"pipeline_metrics":self.application.runtime_manager.engine.metrics.snapshot(),
                "graph":self.graph,
                "errors":[self._safe_diagnostic_item(item) for item in tuple(self.errors) if isinstance(item, dict)],
                "profile":self.settings.profile,
                "canonical_state":dict(getattr(self.application, "last_canonical_state", {}) or {}),
                "last_canonical_event":{key: value for key, value in
                    (getattr(self.application, "last_canonical_event", {}) or {}).items()
                    if key in {"type", "sequence", "timestamp", "source"}},
                "effects":[self._panel_payload(item) for item in
                    (getattr(self.application, "last_canonical_effects", []) or [])],
                "canonical_trace":[self._safe_trace_item(item) for item in
                    tuple(getattr(self.application, "canonical_trace", ()) or ()) if isinstance(item, dict)],
                "canonical_diagnostics":[self._safe_diagnostic_item(item) for item in
                    tuple(getattr(self.application, "canonical_diagnostics", ()) or ()) if isinstance(item, dict)],
                "audio_status": self._panel_audio_status()}

    @classmethod
    def _public_result(cls, value: Any) -> dict[str, Any]:
        """One allowlist for stored results and WebSocket completions."""
        if not isinstance(value, dict):
            return {}
        allowed = {
            "session_id", "state", "state_version", "reason", "auth_status",
            "audio_status", "pending", "barge_in", "correlation_id",
        }
        result = {key: value[key] for key in allowed if key in value
                  and isinstance(value[key], (str, int, float, bool, type(None)))}
        state = value.get("canonical_state")
        if isinstance(state, dict):
            result["canonical_state"] = {
                key: state[key] for key in (
                    "mode", "state_version", "handset", "interaction_active", "interaction_route", "audio_status",
                    "safety_severity",
                ) if key in state
            }
        if isinstance(value.get("outputs"), list):
            result["outputs"] = [
                cls._panel_payload(item) for item in value["outputs"][-20:]
                if isinstance(item, dict)
            ]
        error = value.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            result["error"] = {"code": error["code"]}
        return result

    @staticmethod
    def _panel_payload(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        if value.get("type") == "cleanup_failed":
            return HardwareIntegrationStand._safe_cleanup_failure(value)
        allowed = {
            "button_id", "node_id", "from", "to", "reason", "status",
            "response_id", "session_id", "playback_lease", "playback_id", "token", "offset_ms", "duration_ms",
            "phrase_id", "content_kind", "asset_id", "asset_path",
            "audio_status", "asset_status", "effect",
            "pattern", "state", "generation", "sequence", "source",
            "action", "type", "resolution", "targets", "pcm_bytes",
        }
        result = {key: item for key, item in value.items() if key in allowed}
        request = value.get("checkpoint_request")
        if isinstance(request, dict):
            result["checkpoint_request"] = {key: request[key] for key in (
                "session_id", "story_id", "generation", "token", "playback_id",
                "playback_lease", "target_generation",
            ) if key in request}
        fallback = value.get("fallback_reason")
        if isinstance(fallback, str) and fallback in _DIALOGUE_FALLBACK_CODES:
            result["fallback_reason"] = fallback
        return result

    @staticmethod
    def _panel_metrics(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        result: dict[str, Any] = {}
        pipeline = value.get("pipeline")
        if isinstance(pipeline, dict):
            safe_pipeline = {}
            for field, allowed in (
                ("tts_provider", {"silero", "vox555", "voxcpm765", "shtorm_ru", "mock"}),
                ("voice_conversion", {"rvc_v2", "off", "disabled"}),
            ):
                item = pipeline.get(field)
                if isinstance(item, str) and item in allowed:
                    safe_pipeline[field] = item
            if safe_pipeline:
                result["pipeline"] = safe_pipeline
        stages = {"llm", "stt", "queue", "silero_tts", "rvc_v2", "playback",
                  "warmup_silero_vad", "warmup_faster_whisper", "warmup_llm",
                  "warmup_silero", "warmup_shtorm_ru", "warmup_vox555", "warmup_voxcpm765",
                  "warmup_tts", "warmup_rvc_v2"}
        for key in stages:
            item = value.get(key)
            if isinstance(item, dict):
                result[key] = {field: item[field] for field in (
                    "count", "last_ms", "max_ms", "avg_ms", "current_sample_count",
                    "failures", "evicted_sample_count", "limit",
                ) if _diagnostic_number(item.get(field))}
        for key in ("chunk_trace_evicted_count", "chunk_trace_limit"):
            if _diagnostic_number(value.get(key)):
                result[key] = value[key]
        if isinstance(value.get("events"), list):
            events = []
            for event in value["events"][-80:]:
                if not isinstance(event, dict):
                    continue
                name = event.get("event")
                if not isinstance(name, str) or name not in _PIPELINE_EVENTS:
                    continue
                projected = {"event": name}
                for field in ("at", "timestamp", "token_index", "chunk_index"):
                    if _diagnostic_number(event.get(field)):
                        projected[field] = event[field]
                if name == "public_weather_audio_stage":
                    for field, allowed in (
                        ("stage", {"data_start", "data_ready", "validation_start", "validation_ready",
                                   "cache_hit", "voice_idle_wait", "voice_idle_ready", "first_pcm", "pcm_ready"}),
                        ("origin", {"request", "warmup"}),
                    ):
                        if isinstance(event.get(field), str) and event[field] in allowed:
                            projected[field] = event[field]
                if name == "audio_generation_failed":
                    for field, allowed in (("stage", AUDIO_FAILURE_STAGES),
                                           ("exception_class", AUDIO_FAILURE_EXCEPTION_CLASSES),
                                           ("cause_class", AUDIO_FAILURE_EXCEPTION_CLASSES),
                                           ("code", AUDIO_FAILURE_CODES)):
                        if isinstance(event.get(field), str) and event[field] in allowed:
                            projected[field] = event[field]
                    if _diagnostic_number(event.get("text_chars")):
                        projected["text_chars"] = event["text_chars"]
                if name in {"validation_block", "validation_error", "validation_failure"}:
                    projected["reason"] = _validation_reason_code(event.get("reason"))
                    source = event.get("source")
                    projected["source"] = source if isinstance(source, str) and source in _VALIDATION_SOURCES else "unknown"
                    for field in ("latency_ms", "timeout_ms"):
                        if _diagnostic_number(event.get(field)):
                            projected[field] = event[field]
                events.append(projected)
            result["events"] = events
        # Configuration references, voice-turn IDs and arbitrary scalar keys
        # are intentionally not promoted to public diagnostics.
        return result

    @staticmethod
    def _panel_fallback_effect(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        if value.get("type") == "cleanup_failed":
            return HardwareIntegrationStand._safe_cleanup_failure(value)
        result = {}
        for key in ("type", "action"):
            if isinstance(value.get(key), str) and value[key] in {
                "bounded_dialogue_turn", "speak", "audio_retry", "dialogue_fallback",
            }:
                result[key] = value[key]
        if value.get("phrase_id") in ("PHRASE_095", "PHRASE_104"):
            result["phrase_id"] = value["phrase_id"]
        if value.get("resolution") in ("bounded_dialogue_completed", "bounded_dialogue_fallback",
                                        "bounded_dialogue_unavailable_visual_only"):
            result["resolution"] = value["resolution"]
        fallback = value.get("fallback_reason")
        if isinstance(fallback, str) and fallback in _DIALOGUE_FALLBACK_CODES:
            result["fallback_reason"] = fallback
        reason = value.get("reason")
        if isinstance(reason, str) and reason in _DIALOGUE_FALLBACK_CODES:
            result["reason"] = reason
        return result

    @classmethod
    def _panel_result_item(cls, item: Any) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {}
        # inject/audio_completion store {at, input, result}; do not mistake
        # the envelope for its actual result, or publish its raw nested value.
        payload = item.get("result") if isinstance(item.get("result"), dict) else item
        result = {}
        operation = item.get("input")
        if isinstance(operation, str) and operation in {
            "audio_completion", "audio_pcm", "handset", "button", "button_released",
            "button_hold", "button_long_hold", "text", "reset",
        }:
            result["input"] = operation
        for key in ("at", "sequence"):
            if _diagnostic_number(item.get(key)):
                result[key] = item[key]
        reason = payload.get("reason")
        if isinstance(reason, str) and reason in _DIALOGUE_FALLBACK_CODES | {
            "dialogue_turn", "dialogue_fallback", "dialogue_fallback_ignored",
            "bounded_s2s_audio", "audio_retry", "audio_processing", "s2s_return",
        }:
            result["reason"] = reason
        if payload.get("state") in tuple(state.value for state in Lifecycle):
            result["state"] = payload["state"]
        result.update(cls._panel_fallback_effect(payload))
        if isinstance(payload.get("outputs"), list):
            result["outputs"] = [projection for output in payload["outputs"][-20:]
                                 if (projection := cls._panel_fallback_effect(output))]
        return result

    def _panel_scene_menu(self, canonical):
        """Expose only chooser labels from public catalogues, never context."""
        from .game_engine import IMMERSIVE_GAME_SPECS, ALL_GAME_SPECS
        mode = canonical.get("mode")
        page = canonical.get("scene_menu_descriptor")
        # The return animation keeps the exact public page pinned by the runtime.
        scene = "fixed_story_menu" if mode == "fixed_story_choice_wave" else mode
        if not isinstance(page, dict) or page.get("scene") != scene:
            return None
        if mode == "game_menu":
            titles = {item.game_id: item.display_title for item in ALL_GAME_SPECS if item.available}
        elif scene == "fixed_story_menu":
            titles = {key: item.get("display_title") for key, item in self.application.canonical_runtime.stories.stories.items()
                      if isinstance(item, dict)}
        elif mode == "personal_story_theme":
            from .demo_story_catalog import load_catalog
            try:
                titles = {entry["id"]: entry["title"] for entry in load_catalog()}
            except (OSError, ValueError):
                return None
        elif mode == "schedule_weather":
            titles = {"schedule": "Расписание", "date": "Дата", "weather": "Погода", "what_next": "Следующее занятие", "where_now": "Текущее занятие",
                      "card_doctors": "Врачи в моей карточке"}
        elif mode == "support_menu":
            from .clinic_content import SUPPORT_MENU_ITEMS
            titles = dict(SUPPORT_MENU_ITEMS)
        else:
            return None
        items, buttons = page.get("items"), page.get("buttons")
        if not isinstance(items, list) or len(items) > 5 or not isinstance(buttons, list):
            return None
        if any(type(button) is not int or not 1 <= button <= 7 for button in buttons):
            return None
        safe = []
        for item in items:
            if (not isinstance(item, dict) or type(item.get("slot")) is not int
                    or not 1 <= item["slot"] <= 5 or item["slot"] not in buttons
                    or not isinstance(item.get("id"), str)
                    or not isinstance(item.get("title"), str)
                    or titles.get(item["id"]) != item["title"]):
                return None
            safe.append({"slot": item["slot"], "title": item["title"]})
        if mode == "fixed_story_choice_wave":
            expected = canonical.get("expected_inputs", ())
            buttons = [b for b in buttons if b != 6 and f"button_{b}" in expected]
            safe = [item for item in safe if item["slot"] in buttons]
        public = {"scene": mode, "items": safe, "buttons": list(buttons)}
        if (mode == 'personal_story_theme' and type(page.get('page')) is int
                and page['page'] == 0 and type(page.get('page_count')) is int
                and page['page_count'] == 1):
            public.update(page=0, page_count=1)
        return public

    def panel_snapshot(self) -> dict[str, Any]:
        """Bounded/redacted state projection for WebPanel observers."""
        # Order capture, not delivery: a delayed HTTP response must not replace
        # a newer WS animation frame that has the same input-journal cursor.
        with self._panel_snapshot_lock:
            self._panel_snapshot_revision += 1
            return self._capture_panel_snapshot(self._panel_snapshot_revision)

    def _capture_panel_snapshot(self, snapshot_revision: int) -> dict[str, Any]:
        source = self.snapshot()
        session = source.get("session") if isinstance(source.get("session"), dict) else {}
        canonical = source.get("canonical_state") if isinstance(source.get("canonical_state"), dict) else {}
        canonical_safe = {key: canonical[key] for key in (
            "mode", "handset", "expected_inputs", "node", "onboarding_step",
            "menu_tutorial_step", "active_effect", "lighting_effect",
            "public_story_checkpoint_pending",
            "silent_hold_active", "silent_hold_step", "silent_mode",
            "pending_mode", "pending_game_id",
        ) if key in canonical}
        if canonical.get("pickup_ring_pending") and canonical.get("handset") == "up":
            if canonical.get("active_audio_id") == "RINGTONE":
                canonical_safe["ring_phase"] = "finishing"
                if self.hardware_mode == "simulator":
                    # Only the browser that already owns playback needs its lease.
                    canonical_safe["finishing_ring"] = canonical.get("playback_lease")
            elif canonical.get("active_audio_id") == "WELCOME_RING":
                canonical_safe["ring_phase"] = "joining"
        if canonical.get("mode") == "schedule_weather" and canonical.get("pending_tool") in {"date", "weather", "schedule", "card_doctors", "what_next", "where_now"}:
            # Report the visible menu item even when the same key resolves
            # to a different source inside this visit.
            tool = canonical["pending_tool"]
            canonical_safe["pending_information_kind"] = "schedule" if tool == "card_doctors" else tool
        if canonical.get("mode") == "wellbeing_check" and canonical.get("support_question_kind") in HELP_PROMPTS:
            canonical_safe["support_question"] = ("listen" if canonical["support_question_kind"] == "listen" else "clarify")
        if canonical.get("mode") == "support_intake" and canonical.get("support_question_kind") == "sharing":
            canonical_safe["support_question"] = "sharing"
        alert_kind = canonical.get("support_alert_kind")
        if canonical.get("mode") == "safety_stop" and alert_kind in {"help_requested", "urgent_safety"}:
            canonical_safe["support_alert"] = {
                "level": "urgent",
                "kind": alert_kind,
                "message": "Нужна помощь взрослого рядом.",
                "adult_acknowledged": False,
            }
        elif canonical.get("mode") == "wellbeing_check" and alert_kind in {"help_button", "help_voice"}:
            canonical_safe["support_alert"] = {
                "level": "provisional",
                "kind": alert_kind,
                "message": "Ребёнок нажал помощь" if alert_kind == "help_button" else "Открыт раздел помощи",
                "adult_acknowledged": False,
            }
        elif canonical.get("non_critical_alert_kind") in {"child_complaint", "ambiguous_distress", "help_shared"}:
            canonical_safe["support_alert"] = {
                "level": "non_critical",
                "kind": canonical["non_critical_alert_kind"],
                "seq": int(canonical.get("non_critical_alert_seq") or 1),
                "message": ("Ребёнок рассказал о себе в разделе помощи."
                            if canonical["non_critical_alert_kind"] == "help_shared"
                            else "Ребёнок поделился переживанием в разговоре."),
                "adult_acknowledged": False,
            }
        if (canonical.get("mode") == "personal_story_theme"
                and canonical.get("substate") == "individual_story_topic"):
            # Only the public question state, never the visitor's chosen subject.
            canonical_safe["story_topic_requested"] = True
        if canonical.get('mode') in {'personal_story_generating', 'personal_story_playing'}:
            owner = self.application._personal_stories.get(self.active_session_id)
            canonical_safe['story_audio_phase'] = ('accepted' if owner is None else
                'playing' if owner.started else 'preparing')
        from .game_engine import IMMERSIVE_GAME_SPECS, ALL_GAME_SPECS
        if canonical.get("pending_game_offer") in tuple(spec.game_id for spec in IMMERSIVE_GAME_SPECS):
            canonical_safe["pending_game_offer"] = canonical["pending_game_offer"]
            canonical_safe["game_offer_ready"] = canonical.get("game_offer_ready") is True
        if (canonical.get("active_story_id") == "PERSONAL_STORY"
                and canonical.get("mode") in {"story_pause_announcement", "story_paused"}):
            canonical_safe["personal_story_checkpoint_pending"] = not canonical.get("story_checkpoint_confirmed", False)
        if canonical.get("mode") in {"fixed_story_playing", "personal_story_playing", "story_speech_analysis",
                                      "story_pause_announcement", "story_paused", "story_resume_announcement"}:
            story_id = canonical.get("active_story_id")
            # self.stories contains startup-verified public assets; snapshots do not re-read audio.
            fixed = self.stories.get(story_id) if isinstance(story_id, str) else None
            if story_id == "PERSONAL_STORY" or (isinstance(fixed, dict)
                    and fixed.get("rights_status") in {"licensed", "public_domain", "owner_authored", "operator_approved"}):
                canonical_safe["active_story_id"] = story_id
        menu = self._panel_scene_menu(canonical)
        if menu is not None:
            canonical_safe["scene_menu_descriptor"] = menu
        if canonical.get("mode") == "game_active":
            from .game_engine import IMMERSIVE_GAME_SPECS, ALL_GAME_SPECS
            if canonical.get("active_game_id") in tuple(spec.game_id for spec in ALL_GAME_SPECS):
                canonical_safe["active_game_id"] = canonical["active_game_id"]
                if canonical.get("game_seven_action") in ("confirm", "play", "hold", "back"):
                    canonical_safe["game_seven_action"] = canonical["game_seven_action"]
            if canonical.get("game_audio_stage") in ("idle", "starting", "prompt", "playing", "prompt_failed"):
                canonical_safe["game_audio_stage"] = canonical["game_audio_stage"]
            game = canonical.get("game_engine_state")
            if (isinstance(game, dict) and game.get("quiet_start") is True
                    and canonical_safe.get("active_game_id") in {"free_lights", "catch_light", "repeat_pattern",
                                                                  "find_pair", "press_together"}):
                # Guide only. Do not expose the drawing, pattern, answer or keys held.
                canonical_safe["game_light_rules"] = True
            round_number = game.get("round") if isinstance(game, dict) else None
            if type(round_number) is int and 0 <= round_number < 8:
                canonical_safe["game_round"] = round_number
            phase = game.get("phase") if isinstance(game, dict) else None
            if phase in ("instruction", "awaiting_prompt", "demonstrate", "playing", "completed"):
                canonical_safe["game_phase"] = phase
            if (isinstance(game, dict) and game.get('seven_exit_phase') in ('pending','progress','ready')
                    and type(game.get('seven_exit_step')) is int and 0 <= game['seven_exit_step'] <= 7):
                canonical_safe['game_exit_hold'] = {'phase':game['seven_exit_phase'],'step':game['seven_exit_step']}
        # The operator guide needs the actual exit choice, not arbitrary
        # internal substate strings or private model/profile metadata.
        if (canonical.get("mode") == "game_active"
                and canonical.get("substate") == "game_exit_confirmation"):
            canonical_safe["substate"] = "game_exit_confirmation"

        def event_item(item):
            if not isinstance(item, dict):
                return {}
            result = {key: item[key] for key in ("type", "event_type", "sequence", "timestamp", "at") if key in item}
            payload = self._panel_payload(item.get("payload"))
            if payload:
                result["payload"] = payload
            return result

        def command_item(item):
            if not isinstance(item, dict):
                return {}
            result = {key: item[key] for key in ("type", "sequence", "at") if key in item}
            payload = item.get("payload")
            if isinstance(payload, dict):
                allowed = {"response_id", "session_id", "playback_lease",
                           "generation", "playback_id", "token", "offset_ms", "duration_ms", "content_kind", "asset_id", "asset_path",
                           "audio_status", "asset_status", "story_audio_mode", "checkpoint_request"}
                result["payload"] = {key: payload[key] for key in allowed if key in payload}
                if (payload.get("response_id") == "RINGTONE" and payload.get("content_kind") == "asset"
                        and payload.get("asset_path") == "RINGTONE"):
                    from .handset_ring import MIN_POST_LIFT_MS, WINDOWS, RATE
                    result["payload"]["ring_windows"] = [[start / RATE, end / RATE] for start, end in WINDOWS]
                    result["payload"]["ring_min_post_lift_s"] = MIN_POST_LIFT_MS / 1000.0
            return result

        def result_item(item):
            return self._panel_result_item(item)

        panel = {
            "identity": dict(source.get("identity") or {}),
            "identity_ready": bool(source.get("identity_ready")),
            "reader_ready": bool(source.get("reader_ready")),
            "transport": {"kind": source.get("transport", {}).get("kind"), "story_audio_mode": source.get("transport", {}).get("story_audio_mode"), "hardware": {"connected": source.get("transport", {}).get("hardware", {}).get("connected"),
                "transport_mode": self.hardware_mode,
                "acceptance": "physical" if self.hardware_mode == "physical" else "simulator"}},
            "session": {key: session[key] for key in ("state", "node", "scenario", "handset_up", "enabled_buttons", "visual_only", "retries") if key in session},
            "visual_only": bool(source.get("visual_only")),
            "raw_frames": [{"direction": item.get("direction"), "decoded": {key: item.get("decoded", {}).get(key) for key in ("type", "sequence") if isinstance(item.get("decoded"), dict) and key in item.get("decoded", {})}, "error": item.get("error")} for item in source.get("raw_frames", [])[-80:] if isinstance(item, dict)],
            "led": dict(source.get("led") or {}),
            "commands": [command_item(item) for item in source.get("commands", [])[-80:]],
            "events": [event_item(item) for item in source.get("events", [])[-100:]],
            "results": [result_item(item) for item in source.get("results", [])[-50:]],
            "lighting": dict(source.get("lighting") or {}),
            "physical_lighting": dict(source.get("physical_lighting") or source.get("lighting") or {}),
            "lighting_hardware": dict((source.get("hardware") or {}).get("lighting") or {}),
            "input_hardware": self._safe_input_diagnostics((source.get("hardware") or {}).get("input")),
            "audio_input": dict((source.get("hardware") or {}).get("audio_input") or {}),
            "lighting_wave": dict(source.get("lighting_wave") or {}),
            "lighting_effects": dict(source.get("lighting_effects") or {}),
            "button_contract": source.get("button_contract"),
            "latencies": [{key: item[key] for key in ("operation", "ms", "at") if key in item} for item in source.get("latencies", [])[-50:] if isinstance(item, dict)],
            "pipeline_metrics": self._panel_metrics(source.get("pipeline_metrics")),
            "graph": {"contract": source.get("graph", {}).get("contract"), "nodes": list(source.get("graph", {}).get("nodes", []))},
            "errors": [{key: item[key] for key in ("stage", "error_code", "at") if key in item} for item in source.get("errors", [])[-30:] if isinstance(item, dict)],
            "canonical_state": canonical_safe,
            "last_canonical_event": {key: source.get("last_canonical_event", {}).get(key) for key in ("type", "sequence", "source", "at") if key in source.get("last_canonical_event", {})},
            "effects": [result_item(item) for item in source.get("effects", [])[-30:]],
            "canonical_trace": [self._safe_trace_item(item) for item in source.get("canonical_trace", [])[-50:] if isinstance(item, dict)],
            "audio_status": source.get("audio_status", "idle"),
        }
        ring = getattr(self, "_ring_output", None)
        if (ring is not None and canonical.get("interaction_active")
                and self._ring_epoch == (self.active_session_id,
                    self.application._session_epochs.get(self.active_session_id, 0))):
            panel["ring_output"] = dict(ring.stats)
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            panel["simulator"] = remote.projection(source)
            panel["simulator"]["snapshot_revision"] = snapshot_revision
            panel["simulator"]["instance_id"] = self._panel_instance_id
        return panel

    async def aclose(self, *, hardware_stopped: bool = False):
        """Revoke loop-owned work; attempt every independent resource cleanup."""
        if getattr(self, "_closed", False):
            return
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            remote.connected = False
            remote.invalidate("shutdown_started")
        failures = []
        if getattr(self,"_guardian",None) is not None or getattr(self,"_bench_admission_required",False):
            try:
                await self._stop_hardware_hotplug_monitor()
                probes=(self._guardian_probe_task,self._bench_hook_task)
                pending_probes=tuple(p for p in probes if p is not None and not p.done())
                if pending_probes:
                    await asyncio.wait(pending_probes,timeout=.5)
                if not self._guardian_probe_released():
                    raise RuntimeError("guardian HID observation owner release unproven")
            except BaseException as exc:
                failures.append(exc)
        controls = getattr(self, "runtime_controls", None)
        if controls is not None:
            try:
                await controls.aclose()
            except BaseException as exc:
                failures.append(exc)
        if remote is not None:
            try:
                await remote.aclose()
            except BaseException as exc:
                failures.append(exc)
        raw = self._raw_hid_owner()
        if raw is not None:
            try:
                if not await self._retire_raw_hid(raw) or not self._forget_released_raw_hid(raw):
                    raise RuntimeError("raw HID native retirement unverified")
            except BaseException as exc:
                failures.append(exc)
        self._hid_generation = getattr(self, "_hid_generation", 0) + 1
        self._physical_loop = None
        physical_tasks = self._cancel_pending_physical_inputs(include_cleanup=True)
        if physical_tasks:
            try:
                await asyncio.gather(*physical_tasks, return_exceptions=True)
            except BaseException as exc:
                failures.append(exc)
        shutdown_identity = getattr(self.application, "shutdown_identity", None)
        try:
            if callable(shutdown_identity):
                await shutdown_identity()
        except BaseException as exc:
            failures.append(exc)
        self._cancel_pending_handset_down()
        led = getattr(getattr(self, "application", None), "led", None)
        cancel_effects = getattr(led, "cancel_effects", None)
        actions = [self._cancel_story_audio, self._cancel_response_audio]
        if callable(cancel_effects) and not hardware_stopped:
            actions.insert(0, lambda: self._cancel_shutdown_lighting_effects(led))
        for action in actions:
            try:
                action()
            except BaseException as exc:
                failures.append(exc)
        if not hardware_stopped:
            try:
                await self._stop_headless_audio_capture()
            except BaseException as exc:
                failures.append(exc)
        try:
            await self.hub.aclose()
        except BaseException as exc:
            failures.append(exc)
        try:
            await asyncio.to_thread(self.close, cancel_tasks=False, hardware_stopped=hardware_stopped)
        except BaseException as exc:
            failures.append(exc)
        if failures:
            raise failures[0]

    def close(self, *, cancel_tasks: bool = True, hardware_stopped: bool = False):
        frontend = getattr(self, "native_echo", None)
        if frontend is not None:
            frontend.close()
        if getattr(self, "_closed", False):
            return
        self._closed = True
        gate = getattr(self,"_guardian",None)
        if gate is not None:
            gate.revoke_local()
        remote = getattr(self, "remote_devices", None)
        if remote is not None:
            remote.invalidate("shutdown")
        failures = []
        if not self._guardian_probe_released():
            failures.append(RuntimeError("guardian HID observation owner release unproven"))
        def attempt(operation, action):
            try:
                action()
            except BaseException as exc:
                failures.append(exc)
                if hasattr(self, "errors"):
                    self.errors.append({"at": time.time(), "stage": "shutdown",
                                        "error_code": operation + "_close_failed"})
        self._cancel_pending_physical_inputs(include_cleanup=True)
        close_hub = getattr(getattr(self, "hub", None), "close", None)
        if callable(close_hub):
            attempt("hub", close_hub)
        cancel_identity = getattr(self.application, "cancel_identity_work", None)
        if callable(cancel_identity):
            attempt("identity", cancel_identity)
        if cancel_tasks:
            led = getattr(getattr(self, "application", None), "led", None)
            cancel_effects = getattr(led, "cancel_effects", None)
            if callable(cancel_effects) and not hardware_stopped:
                attempt("led", lambda: self._cancel_shutdown_lighting_effects(led))
            attempt("story", self._cancel_story_audio)
            attempt("response", self._cancel_response_audio)
        self._hid_generation = getattr(self, "_hid_generation", 0) + 1
        self._physical_loop = None
        if (not hardware_stopped and getattr(self, "audio_input", None) is not None
                and getattr(self, "_capture_stop_task", None) is None):
            attempt("capture", self.audio_input.stop)
        raw = self._raw_hid_owner()
        if raw is not None:
            if self._raw_hid_closing_reader is not raw:
                self._raw_hid_closing_reader = raw
                attempt("hid", raw.close)
            if raw.native_release_verified():
                self._forget_released_raw_hid(raw)
            else:
                failures.append(RuntimeError("raw HID native retirement unverified"))
        elif self.input_adapter is not None:
            attempt("hid", self.input_adapter.close)
        if not hardware_stopped:
            close_lighting = getattr(getattr(self, "lighting_output", None), "close", None)
            if callable(close_lighting) and not self._shutdown_lighting_already_retired():
                attempt("lighting", close_lighting)
        if self.lighting_serial is not None:
            attempt("serial", self.lighting_serial.close)
        attempt("uart", self.adapter.close)
        attempt("uart_executor", lambda: self._uart_executor.shutdown(wait=True, cancel_futures=True))
        attempt("audio_executor", lambda: self._audio_executor.shutdown(wait=True, cancel_futures=True))
        attempt("pty", self.pty.close)
        if failures:
            raise failures[0]


def decode_wav(raw: bytes) -> tuple[tuple[float, ...], int]:
    if not raw:
        raise AudioInputError("empty_audio", "WAV payload is empty")
    if len(raw) > MAX_AUDIO_WAV_BYTES:
        raise AudioInputError("oversized_audio", "WAV payload exceeds 6 MiB")
    try:
        with wave.open(BytesIO(raw), "rb") as source:
            channels=source.getnchannels(); width=source.getsampwidth(); rate=source.getframerate(); frames=source.getnframes()
            if channels not in {1, 2}:
                raise AudioInputError("unsupported_channels", "WAV channels must be mono or stereo")
            if width not in {2, 4}:
                raise AudioInputError("unsupported_sample_width", "WAV sample width must be PCM16 or PCM32")
            if rate not in AUDIO_SAMPLE_RATES:
                raise AudioInputError("unsupported_format", "WAV sample rate is not supported")
            if frames < 1 or frames > rate * MAX_AUDIO_SECONDS:
                raise AudioInputError("oversized_audio", "WAV exceeds 15 seconds")
            expected = frames * channels * width
            data = source.readframes(frames)
            if len(data) != expected:
                raise AudioInputError("truncated_audio", "WAV payload is truncated")
    except AudioInputError:
        raise
    except (wave.Error, EOFError, struct.error) as exc:
        raise AudioInputError("invalid_format", "invalid WAV header or payload") from exc
    if width == 2:
        values = np.frombuffer(data, dtype="<i2").astype(np.float32) / np.float32(32768.0)
    else:
        values = np.frombuffer(data, dtype="<i4").astype(np.float32) / np.float32(2147483648.0)
    if channels == 2:
        values = values.reshape(-1, 2).mean(axis=1, dtype=np.float32)
    values = values.astype(np.float32, copy=False)
    return tuple(float(value) for value in values), rate


def resample(samples: tuple[float, ...], source_rate: int, target_rate: int) -> tuple[float, ...]:
    if source_rate not in AUDIO_SAMPLE_RATES or target_rate not in AUDIO_SAMPLE_RATES:
        raise AudioInputError("unsupported_format", "sample rate is not supported")
    if not samples:
        return ()
    source = np.asarray(samples, dtype=np.float32)
    if not np.isfinite(source).all() or np.any(source < -1.0) or np.any(source > 1.0):
        raise AudioInputError("decode_error", "audio samples must be finite and within -1..1")
    if source_rate == target_rate:
        return tuple(float(value) for value in source)
    length = max(1, round(source.size * target_rate / source_rate))
    positions = np.linspace(0.0, source.size - 1, num=length, dtype=np.float32)
    result = np.interp(positions, np.arange(source.size, dtype=np.float32), source).astype(np.float32, copy=False)
    return tuple(float(value) for value in result)


def create_stand_app(settings: Settings | None = None, *, phone_client=None, simulator_scan=None):
    from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
    globals()["WebSocket"] = WebSocket
    globals()["Request"] = Request
    # Keep a blank explicitly constructed token compatible with the legacy
    # launcher/tests, while never overriding an explicitly configured secret.
    if settings is not None and not settings.stand_access_token and "STAND_ACCESS_TOKEN" in os.environ:
        settings = settings_with_compat_env(settings, ("STAND_ACCESS_TOKEN",))
    settings = settings if settings is not None else Settings.from_env()
    settings.validate()
    if settings.identity_mode == "max_json" and phone_client is None:
        raise ValueError("max_json_requires_explicit_phone_client")
    if settings.identity_mode != "max_json" and phone_client is not None:
        raise ValueError("phone_client_requires_max_json_mode")
    stand=HardwareIntegrationStand(settings); api=create_app(stand.application, admission_guard=stand.admission_dependencies_ready); api.add_middleware(StandAuthQueryRedactionMiddleware, allow_query_token=stand.settings.allow_query_token); api.state.stand=stand
    stand._admits_physical_users = api.state.lifecycle.admits_users
    stand._model_admission_generation = api.state.lifecycle.model_admission_generation
    from .runtime_settings_control import install_runtime_settings
    install_runtime_settings(api, stand)
    from .manual_control import install_manual
    install_manual(api,stand)
    if phone_client is not None:
        from .max_json import MaxJsonBoundary
        MaxJsonBoundary(stand.application, phone_client, session_id=stand.active_session_id,
                        admits_users=api.state.lifecycle.admits_users,
                        observed_admission_denial_epoch=api.state.lifecycle.observed_admission_denial_epoch,
                        reader_endpoint=(lambda: stand._usb.inspect("rfid")) if stand._usb else None)
    from .remote_devices import install_remote_devices
    install_remote_devices(api, stand, scan_callback=simulator_scan,
                           admits_users=lambda: (api.state.lifecycle.admits_users()
                                                  or _software_runtime_usable(stand, api.state.lifecycle)))
    console_root=Path(__file__).with_name("console")
    access_token=stand.settings.stand_access_token
    mutation_policy=stand.settings.mutation_auth_policy

    def _mutation_policy_error(request):
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None
        if mutation_policy != "token_required" or not access_token:
            return JSONResponse({"error": {"code": "mutation_auth_unconfigured", "message": "stand mutation authentication is unavailable"}}, status_code=503)
        return None

    def transport_response(result):
        if not isinstance(result, dict) or not isinstance(result.get("error"), dict):
            return result
        error = result["error"]
        code = str(error.get("code") or "")
        status = {"validation_error":422,"invalid_frame":422,"empty_audio":400,"invalid_format":400,"unsupported_format":400,"decode_error":400,"oversized_audio":413,"runtime_unavailable":503,"conflict":409,"internal_error":500,"simulated_input_disconnected":409,"stale_simulator_epoch":409,"simulator_backpressure":409}.get(code, 500)
        if code == "validation_error":
            message = str(error.get("message") or "invalid stand event")
        elif code == "invalid_frame":
            message = "raw UART frame is invalid"
        elif code in {"empty_audio","invalid_format","unsupported_format","decode_error","oversized_audio"}:
            message = str(error.get("message") or "invalid audio input")
        elif code == "runtime_unavailable":
            message = "stand runtime is not ready"
        elif code == "conflict":
            message = "stand input conflicts with the current session"
        else:
            message = "stand input processing failed"
        return JSONResponse({"error":{"code":code or "internal_error","message":message}},status_code=status)

    @api.exception_handler(AudioInputError)
    async def audio_input_error(request: Request, exc: AudioInputError):
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=400)

    @api.middleware("http")
    async def stand_auth(request:Request,call_next):
        operator_request = (request.url.path.startswith("/console/operator")
                            or request.url.path == "/stand/operator"
                            or request.url.path.startswith("/stand/operator/"))
        if operator_request and not access_token:
            return JSONResponse({"error": {"code": "operator_auth_unconfigured",
                                "message": "operator authentication is unavailable"}}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        mutation_request = request.method in {"POST", "PUT", "PATCH", "DELETE"}
        protected=(mutation_request
                   or request.url.path.startswith("/stand")
                   or request.url.path.startswith("/console")
                   or request.url.path.startswith("/internal/"))
        supplied=request.headers.get("x-stand-token") or request.cookies.get("stand_token") or ""
        query_fallback = (
            stand.settings.allow_query_token
            and request.method == "GET"
            and request.url.path == "/console"
            and not supplied
        )
        if query_fallback:
            supplied = (
                request.query_params.get("token")
                or request.query_params.get("access_token")
                or request.query_params.get("stand_token")
                or ""
            )
        viewer = getattr(request.state, "operator_auth_mode", None) == "operator_view"
        if viewer:
            from .operator_view_auth import READ_PATHS
            if not access_token or request.method not in {"GET", "HEAD"} or request.url.path not in READ_PATHS:
                return JSONResponse({"error": {"code": "auth_failure", "message": "stand authentication required"}},
                                    status_code=401, headers={"Cache-Control": "no-store"})
        if protected and access_token and not viewer and not secrets.compare_digest(supplied,access_token):
            return JSONResponse({"error":{"code":"auth_failure","message":"stand authentication required"}},status_code=401,
                headers={"Cache-Control": "no-store"} if request.url.path == "/stand/operator/public-menu-audio" else None)
        mutation_error = _mutation_policy_error(request)
        if mutation_error is not None:
            return mutation_error
        lifecycle = getattr(api.state, "lifecycle", None)
        if (request.url.path.startswith("/stand/")
                and request.url.path not in {
                    "/stand/reset", "/stand/state", "/stand/graph",
                    "/stand/health", "/stand/usb-recovery-guard", "/stand/audio-recovery-guard", "/stand/lighting-recovery-guard",
                    "/stand/lighting-recovery-guard/reserve", "/stand/lighting-recovery-guard/complete",
                    "/stand/diagnostics", "/stand/trace", "/stand/operator", "/stand/telemetry", "/stand/telemetry/events",
                    "/stand/operator/session-journal", "/stand/operator/public-menu-audio", "/stand/operator/settings", "/stand/operator/venue-context",
                    "/stand/simulator/state", "/stand/simulator/journal",
                    "/stand/simulator/action", "/stand/simulator/fault",
                }
                and lifecycle is not None
                and not lifecycle.admits_users()
                and not _software_runtime_usable(stand, lifecycle)):
            snapshot = lifecycle.snapshot()
            return JSONResponse({"error":{"code":"runtime_unavailable","message":"stand runtime is not ready","reason":_admission_reason(snapshot),"state":snapshot.get("state")}},status_code=503)
        response=await call_next(request)
        return response

    if stand.settings.webpanel_enabled:
        operator_headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                            "Content-Security-Policy": "default-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"}
        from .console_editions import CLASSIC_ASSETS, V12_PRIVATE_ASSETS, edition_document
        @api.get("/console/operator", include_in_schema=False)
        def operator_console(request: Request):
            return HTMLResponse(edition_document(console_root, operator=True,
                viewer=getattr(request.state, "operator_auth_mode", None) == "operator_view",
                edition=request.query_params.get("edition", "new"),
                private_assets_allowed=bool(access_token and access_token.strip())), headers=operator_headers)
        @api.get("/console/operator.js", include_in_schema=False)
        def operator_js():
            return FileResponse(console_root/"operator.js", media_type="application/javascript", headers=operator_headers)
        @api.get("/console/operator-settings.js", include_in_schema=False)
        def operator_settings_js():
            return FileResponse(console_root/"operator-settings.js", media_type="application/javascript", headers=operator_headers)
        @api.get("/console/operator-settings.css", include_in_schema=False)
        def operator_settings_css():
            return FileResponse(console_root/"operator-settings.css", media_type="text/css", headers=operator_headers)
        @api.get("/console/operator.css", include_in_schema=False)
        def operator_css():
            return FileResponse(console_root/"operator.css", media_type="text/css", headers=operator_headers)
        @api.get("/console",include_in_schema=False)
        def console(request: Request):
            return HTMLResponse(edition_document(console_root, operator=False, viewer=False,
                edition=request.query_params.get("edition", "new"),
                private_assets_allowed=bool(access_token and access_token.strip())), headers={"Cache-Control": "no-store"})
        @api.get("/console/console.js",include_in_schema=False)
        def console_js(): return FileResponse(console_root/"console.js",media_type="application/javascript", headers={"Cache-Control": "no-store"})
        @api.get("/console/console.css",include_in_schema=False)
        def console_css(): return FileResponse(console_root/"console.css",media_type="text/css", headers={"Cache-Control": "no-store"})
        @api.get("/console/button-cap.svg",include_in_schema=False)
        def console_button_cap(): return FileResponse(console_root/"button-cap.svg",media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
        @api.get("/console/mishka-brand-banner.png", include_in_schema=False)
        def console_brand_banner(): return FileResponse(console_root / "mishka-brand-banner.png", media_type="image/png", headers={"Cache-Control": "no-store"})
        # Exact build-owned assets only; never expose the console directory.
        def phone_asset_endpoint(name, content_type):
            def serve():
                if name in V12_PRIVATE_ASSETS and not (access_token and access_token.strip()):
                    return Response(status_code=401, headers={"Cache-Control": "no-store"})
                if not (console_root/name).is_file():
                    return Response(status_code=404, headers={"Cache-Control": "no-store"})
                return FileResponse(console_root/name, media_type=content_type, headers={"Cache-Control": "no-store"})
            return serve
        for asset_name, media_type in CLASSIC_ASSETS.items():
            api.add_api_route("/console/classic/" + asset_name,
                phone_asset_endpoint("classic/" + asset_name, media_type), methods=["GET"], include_in_schema=False)
        for asset_name, media_type in (
            ("edition.js", "application/javascript"), ("edition.css", "text/css"),
            ("legacy-i18n.js", "application/javascript"),
            ("phone.js", "application/javascript"), ("phone.css", "text/css"),
            ("phone-model.js", "application/javascript"), ("cad-phone.js","application/javascript"), ("cad-v9.css","text/css"), ("device-studio-up.webp","image/webp"), ("device-studio-down.webp","image/webp"), ("paper.js", "application/javascript"), ("mishka-brand.svg", "image/svg+xml"), ("clinic.js", "application/javascript"), ("clinic.css", "text/css"), ("vendor/ibmplexsans-latin.woff2","font/woff2"), ("vendor/ibmplexsans-cyrillic.woff2","font/woff2"),
            ("vendor/three.module.min.js", "application/javascript"),
            ("vendor/three.core.min.js", "application/javascript"),
            ("vendor/LICENSE.three", "text/plain"),
        ):
            api.add_api_route("/console/" + asset_name, phone_asset_endpoint(asset_name, media_type), methods=["GET"], include_in_schema=False)
    @api.get("/stand/state")
    def state(): return stand.panel_snapshot()
    @api.get("/stand/operator")
    async def operator_state(request: Request, after: int = 0, stream: str = "",
                             observation_revision: int = -1, wait_ms: int = 0):
        if (after < 0 or after > 2**63 - 1 or len(stream) > 64
                or not -1 <= observation_revision <= 2**53 - 1
                or not 0 <= wait_ms <= OperatorMonitor.MAX_WAIT_MS):
            raise HTTPException(status_code=422, detail="invalid operator cursor or wait")
        viewer = getattr(request.state, "operator_auth_mode", None) == "operator_view"
        # Status-only viewers do not receive technical revisions or event
        # timing. Keep their original projection and request cadence.
        wait_supported = not viewer
        if wait_ms and not viewer:
            wait_supported = await stand.operator.wait_for_change(
                stream=stream, after=after, revision=observation_revision, wait_ms=wait_ms)

        def snapshot():
            value = stand.operator.snapshot(
                after=after, stream=stream, health=stand.health_snapshot(),
                runtime=api.state.lifecycle.snapshot().get("state"),
                lighting=stand.lighting_output.snapshot())
            value["health"]["pickup_hint"] = _operator_pickup_hint(value, stand._input_diagnostics, time.monotonic())
            headers = {"Cache-Control": "no-store"}
            if viewer:
                from .operator_view_auth import public_view_snapshot
                value = public_view_snapshot(value)
            else:
                headers["X-Operator-Wait"] = "1" if wait_supported else "0"
                if mutation_policy == "token_required" and access_token and access_token.strip():
                    from .personal_story import story_renewal_window
                    value["health"]["story_renewal"] = story_renewal_window(stand.application)
            return JSONResponse(value, headers=headers)

        # Exactly as with the previous sync endpoint, readiness, projection
        # and serialization stay in the worker pool. No thread/health probe is
        # held while waiting for an observation to be committed.
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(snapshot)
    @api.post("/stand/operator/venue-context", include_in_schema=False)
    async def operator_set_venue_context(request: Request):
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid json") from exc
        value = str((body or {}).get("venue_context") or "").strip().lower()
        # Legacy clients may confirm the fixed venue, never switch it.
        if value != "clinical":
            raise HTTPException(status_code=422, detail="venue_context is fixed to clinical")
        return JSONResponse({"ok": True, "venue_context": value}, headers={"Cache-Control": "no-store"})

    @api.get("/stand/operator/session-journal", include_in_schema=False)
    async def operator_session_journal():
        application = stand.application
        sid = stand.active_session_id
        visit = getattr(application, '_journal_visits', {}).get(sid)
        snapshot = getattr(application, "_journal_snapshot", None)
        # File-mode snapshots may wait on the journal's storage lock, never
        # on the event loop that owns the child's controls and audio.
        value = (await asyncio.to_thread(snapshot, sid) if callable(snapshot)
                 else {"mode": "off", "events": [], "error": None, "unsaved": False})
        # A storage thread may return the old visit after end/reset. Recheck on
        # the event loop before making any private text visible to the operator.
        if (stand.application is not application or stand.active_session_id != sid
                or getattr(application, '_journal_visits', {}).get(sid) is not visit
                or (visit is not None and visit.get('closed'))):
            journal = getattr(application, '_dialogue_journal', None)
            value = {"mode": journal.mode if journal else "off", "events": [],
                     "error": None, "unsaved": False, "visit_id": None}
        return JSONResponse(value, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    @api.get("/stand/operator/public-menu-audio", include_in_schema=False)
    async def operator_public_menu_audio(request: Request, content_id: str,
                                         age_band: str = '3-5', page: int = 0, format: str = 'metadata'):
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                   "X-Content-Type-Options": "nosniff"}
        if (set(request.query_params) - {'content_id', 'age_band', 'page', 'format'}
                or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params)):
            return JSONResponse({'error': 'invalid_public_menu_export'}, status_code=422, headers=headers)
        try:
            application = stand.application
            body = await application._export_public_menu_audio(content_id, age_band, page, format)
        except ValueError:
            return JSONResponse({'error': 'invalid_public_menu_export'}, status_code=422, headers=headers)
        if body is None or stand.application is not application:
            return JSONResponse({'error': 'public_menu_audio_not_cached'}, status_code=404, headers=headers)
        if format == 'wav':
            headers['X-PCM-Stage'] = 'cache_pcm_before_playback_gain'
            return Response(body, media_type='audio/wav', headers=headers)
        return JSONResponse(body, headers=headers)
    telemetry_cache = [None, None]
    from .http_outcomes import CountHTTPFailures, HTTPFailures
    http_failures = HTTPFailures()

    @api.get("/stand/telemetry", include_in_schema=False)
    async def engineering_telemetry():
        # Legacy unconfigured read routes must not expose this engineering feed.
        if mutation_policy != "token_required" or not access_token or not access_token.strip():
            return JSONResponse({"error": {"code": "telemetry_auth_required"}}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        from .desk_telemetry import projection
        now = time.monotonic()
        if telemetry_cache[0] is None or now - telemetry_cache[0] >= .20:
            telemetry_cache[:] = [now, {**projection(stand, now=now),
                                      "http_failures_since_boot": http_failures.snapshot()}]
        return JSONResponse(telemetry_cache[1], headers={"Cache-Control": "no-store"})

    from .desk_realtime import DeskSignal
    stand._desk_signal = DeskSignal()

    @api.get("/stand/telemetry/events", include_in_schema=False)
    async def engineering_events(request: Request):
        # The engineering broker is local loopback; no operator viewer, query
        # token, or control methods are authorized by adding this feed.
        if mutation_policy != "token_required" or not access_token or not access_token.strip():
            return JSONResponse({"error": {"code": "telemetry_auth_required"}}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
            return JSONResponse({"error": {"code": "loopback_required"}}, status_code=403,
                                headers={"Cache-Control": "no-store"})
        if stand._desk_signal.active >= DeskSignal.MAX_CLIENTS:
            return JSONResponse({"error": {"code": "observer_limit"}}, status_code=429,
                                headers={"Cache-Control": "no-store"})
        return StreamingResponse(stand._desk_signal.frames(stand), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @api.get("/stand/health")
    def operational_health(): return stand.health_snapshot()
    @api.get("/stand/usb-recovery-guard", include_in_schema=False)
    async def operational_usb_recovery_guard(request: Request):
        # Full explicit stand credential only; viewer/cookie/no-token legacy
        # reads cannot mint native maintenance evidence.
        tokens = request.headers.getlist("x-stand-token")
        if (mutation_policy != "token_required" or not access_token
                or len(tokens) != 1 or not secrets.compare_digest(tokens[0], access_token)
                or getattr(request.state, "operator_auth_mode", None) == "operator_view"):
            return JSONResponse({"error":{"code":"auth_failure"}}, status_code=401,
                                headers={"Cache-Control":"no-store"})
        return JSONResponse(stand.usb_recovery_guard_snapshot(), headers={"Cache-Control":"no-store"})
    def lighting_recovery_auth(request):
        tokens=request.headers.getlist("x-stand-token")
        return bool(mutation_policy=="token_required" and access_token and len(tokens)==1
                and secrets.compare_digest(tokens[0],access_token)
                and getattr(request.state,"operator_auth_mode",None) in {None,"api"})

    @api.get("/stand/audio-recovery-guard", include_in_schema=False)
    async def operational_audio_recovery_guard(request: Request):
        if not lighting_recovery_auth(request):
            return JSONResponse({"error":{"code":"auth_failure"}},status_code=401,headers={"Cache-Control":"no-store"})
        return JSONResponse(stand.audio_recovery_guard_snapshot(),headers={"Cache-Control":"no-store"})

    @api.get("/stand/lighting-recovery-guard", include_in_schema=False)
    async def operational_lighting_recovery_guard(request: Request):
        if not lighting_recovery_auth(request):
            return JSONResponse({"error":{"code":"auth_failure"}},status_code=401,headers={"Cache-Control":"no-store"})
        return JSONResponse(stand.lighting_recovery_guard_snapshot(),headers={"Cache-Control":"no-store"})

    async def lighting_recovery_action(request,complete):
        headers={"Cache-Control":"no-store"}
        if not lighting_recovery_auth(request):return JSONResponse({"error":{"code":"auth_failure"}},status_code=401,headers=headers)
        try:
            from .runtime_settings_control import _unique_object
            raw=bytearray()
            async with asyncio.timeout(1):
                async for part in request.stream():
                    raw.extend(part)
                    if len(raw)>1024:raise ValueError
            body=json.loads(raw,object_pairs_hook=_unique_object)
            # This mutation only records local owner hold/completion; no
            # device command or generated evidence is performed here.
            result=await stand.lighting_recovery_transition(body,complete=complete)
        except (ValueError,TypeError,TimeoutError,RecursionError):
            return JSONResponse({"error":{"code":"invalid_request"}},status_code=422,headers=headers)
        return JSONResponse(result if result is not None else {"error":{"code":"role_recovery_denied"}},
                            status_code=200 if result is not None else 409,headers=headers)

    @api.post("/stand/lighting-recovery-guard/reserve", include_in_schema=False)
    async def operational_lighting_recovery_reserve(request: Request):
        return await lighting_recovery_action(request,False)

    @api.post("/stand/lighting-recovery-guard/complete", include_in_schema=False)
    async def operational_lighting_recovery_complete(request: Request):
        return await lighting_recovery_action(request,True)

    @api.get("/stand/diagnostics")
    def operational_diagnostics():
        diagnostics = stand.diagnostics_snapshot()
        # The existing stand middleware authenticates this request with the
        # full stand credential. It deliberately allows legacy read-only
        # diagnostics with no configured token; never attach feature detail
        # in that mode. The operator-view role is not admitted to this route.
        if mutation_policy == "token_required" and access_token and access_token.strip():
            from .personal_story import own_story_readiness
            diagnostics["feature_readiness"] = {"own_story_6": own_story_readiness(stand.application)}
            return JSONResponse(diagnostics, headers={"Cache-Control": "no-store"})
        return diagnostics
    @api.get("/stand/trace")
    def operational_trace(): return {"trace": stand.diagnostics_snapshot().get("trace", [])}
    @api.get("/stand/graph")
    def graph(): return stand.graph
    @api.get("/stand/audio/phrase/{phrase_id}")
    async def phrase_audio(phrase_id: str):
        try:
            rendered = await stand.phrase_wav(phrase_id)
        except Exception as exc:
            stand.errors.append({"at": time.time(), "stage": "phrase_audio", "error": type(exc).__name__})
            raise HTTPException(status_code=503, detail="phrase audio temporarily unavailable") from exc
        if rendered is None:
            raise HTTPException(status_code=404, detail="unknown phrase")
        return Response(content=rendered, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @api.get("/stand/audio/asset/{asset_id}")
    async def asset_audio(asset_id: str):
        rendered = await stand.asset_wav(asset_id)
        if rendered is None:
            raise HTTPException(status_code=404, detail="unknown audio asset")
        return Response(rendered, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @api.get("/stand/audio/story/{story_id}")
    async def story_audio(story_id: str):
        try:
            rendered = await stand.story_wav(story_id)
        except Exception as exc:
            stand.errors.append({"at":time.time(),"stage":"story_audio","error":type(exc).__name__})
            raise HTTPException(status_code=503, detail="story audio temporarily unavailable") from exc
        if rendered is None:
            raise HTTPException(status_code=404, detail="unknown story")
        return Response(rendered, media_type="audio/wav", headers={"Cache-Control":"private, max-age=3600"})
    @api.post("/stand/audio/lifecycle")
    async def audio_lifecycle(payload: dict):
        sid = str(payload.get("session_id") or "")
        response_id = str(payload.get("response_id") or "")
        status = str(payload.get("status") or "")
        playback_id = str(payload.get("playback_id") or "")
        playback_lease = str(payload.get("playback_lease") or "")
        try:
            generation = int(payload["generation"])
        except (KeyError, TypeError, ValueError, OverflowError):
            generation = None
        if (not sid or not response_id or not playback_id or not playback_lease
                or generation is None
                or status not in {"queued", "playing", "paused", "finished", "cancelled", "failed", "unavailable"}):
            return JSONResponse({"error": {"code": "validation_error", "message": "playback identity and valid audio status are required"}}, status_code=422)
        if not stand._browser_pcm_callback_current(payload, require_delivered=status == "finished"):
            return {"response_id": response_id, "reason": "stale_audio_lifecycle"}
        projected = stand.application._mark_audio_effect_lifecycle(
            response_id, status, session_id=sid, generation=generation,
            playback_id=playback_id, playback_lease=playback_lease,
            reason=payload.get("reason"),
        )
        if not projected:
            return {"response_id": response_id, "reason": "stale_audio_lifecycle"}
        await stand._publish_panel_state()
        return {"response_id": response_id, "audio_status": status}
    @api.post("/stand/audio/checkpoint")
    async def audio_checkpoint(payload: dict):
        sid = str(payload.get("session_id") or "")
        story_id = str(payload.get("story_id") or "")
        playback_id = str(payload.get("playback_id") or "")
        playback_lease = str(payload.get("playback_lease") or "")
        try:
            generation = int(payload["generation"])
            offset_ms = int(payload["offset_ms"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return JSONResponse({"error": {"code": "validation_error", "message": "complete story checkpoint is required"}}, status_code=422)
        app = stand.application
        if "target_generation" in payload:
            result = await app.accept_public_story_checkpoint(sid, payload)
            stand._collect_events()
            await stand._publish_panel_state()
            return result
        owner = app._paused_story_playback.get(sid)
        state = app.canonical_runtime.sessions.get(sid)
        if (not owner or not state or not story_id or not playback_id or not playback_lease
                or generation != app._session_epochs.get(sid, 0)
                or owner.get("generation") != generation
                or owner.get("content_id") != story_id
                or owner.get("playback_id") != playback_id
                or owner.get("playback_lease") != playback_lease
                or state.active_story_id != story_id
                or state.mode not in {"story_pause_announcement", "story_paused"}
                or offset_ms < 0):
            return {"reason": "stale_story_checkpoint"}
        verified = app.canonical_runtime.stories.get_verified(story_id)
        personal = None
        checkpoint_guard = None
        if story_id == "PERSONAL_STORY":
            # The pause guide owns its own PCM lease; retain the story's
            # transport binding solely for its guarded position receipt.
            saved = stand._browser_story_playback
            if saved is None:
                return {"reason": "stale_story_checkpoint"}
            handle, binding, identity_binding, personal = saved
            if (type(payload.get("offset_ms")) is not int or type(payload.get("generation")) is not int
                    or type(payload.get("token")) is not type(handle.token)
                    or payload.get("session_id") != handle.session_id or payload.get("generation") != handle.generation
                    or payload.get("response_id") != story_id or payload.get("token") != handle.token
                    or payload.get("playback_id") != handle.playback_id or payload.get("playback_lease") != handle.playback_lease
                    or not stand.hub.owner_binding_current(binding)
                    or not stand._personal_story_checkpoint_current(handle, personal, getattr(stand, "_hid_generation", 0))
                    or not personal.offset_ms <= offset_ms <= int(1000 * len(personal.audio.samples) / personal.audio.sample_rate)):
                return {"reason": "stale_story_checkpoint"}
            if owner.get("checkpoint_claimed"):
                return {"reason": "stale_story_checkpoint"}
            owner["checkpoint_claimed"] = True
            # Resume requires this exact acknowledged position in the private RAM owner.
            personal.checkpoint_ms = offset_ms
            hid_generation = getattr(stand, "_hid_generation", 0)
            def checkpoint_guard():
                return (stand._browser_story_playback is saved and stand.hub.owner_binding_current(binding)
                    and stand._personal_story_checkpoint_current(handle, personal, hid_generation))
        if verified is not None:
            offset_ms = min(offset_ms, int(verified.get("duration_ms") or offset_ms))
        stand._audio_event_sequence += 1
        try:
            result = await app.receive_async(Event(
                "StoryPositionUpdated", sid, stand._audio_event_sequence, time.time(),
                "browser_audio_checkpoint", {"story_id": story_id, "offset_ms": offset_ms,
                    **({key: payload[key] for key in ("generation", "token", "playback_id", "playback_lease")}
                       if personal is not None else {})},
                f"story-position:{playback_id}",
            ), **({"_story_checkpoint_guard": checkpoint_guard} if personal is not None else {}))
        finally:
            if personal is not None and app._paused_story_playback.get(sid) is owner:
                owner.pop("checkpoint_claimed", None)
                if app._personal_stories.get(sid) is personal:
                    committed = (app.canonical_runtime.sessions.get(sid) is state
                        and app._session_epochs.get(sid, 0) == generation and state.story_checkpoint_confirmed
                        and state.dialogue_memory.story_checkpoint == {"story_id": story_id, "offset_ms": offset_ms})
                    if committed:
                        app._paused_story_playback.pop(sid, None)
                    elif personal.checkpoint_ms == offset_ms:
                        personal.checkpoint_ms = None
        if result.get("reason") == "story_checkpoint_updated" and app._paused_story_playback.get(sid) is owner:
            app._paused_story_playback.pop(sid, None)
        stand._collect_events()
        await stand._publish_panel_state()
        return result
    @api.post("/stand/audio/failed")
    async def audio_failed(payload: dict):
        sid = str(payload.get("session_id") or "")
        response_id = str(payload.get("response_id") or "")
        playback_lease = payload.get("playback_lease")
        playback_id = str(payload.get("playback_id") or "")
        generation = payload.get("generation")
        callback_token = payload.get("token")
        active_lease = stand.application._active_audio.get(sid)
        # A legacy completion can be enriched only when its unique lease
        # identifies the exact current execution. Lifecycle status never
        # uses this fallback and always requires the supplied playback ID.
        if (not playback_id and isinstance(active_lease, dict)
                and response_id == str(active_lease.get("content_id") or "")
                and playback_lease == active_lease.get("playback_lease")
                and generation is not None
                and int(generation) == int(active_lease.get("generation", -1))):
            playback_id = str(active_lease.get("playback_id") or "")
        if (callback_token is None and isinstance(active_lease, dict)
                and response_id == str(active_lease.get("content_id") or "")
                and playback_lease == active_lease.get("playback_lease")
                and generation is not None
                and int(generation) == int(active_lease.get("generation", -1))):
            callback_token = active_lease.get("token")
        if (not sid or not response_id or not playback_id or callback_token is None
                or playback_lease is None or generation is None):
            return JSONResponse({"error": {"code": "validation_error", "message": "complete playback identity is required"}}, status_code=422)
        if not stand._browser_pcm_callback_current(payload):
            return {"reason": "stale_private_pcm_callback"}
        stand._audio_event_sequence += 1
        result = await stand.application.receive_async(
            Event("AudioFailed", sid, stand._audio_event_sequence, time.time(), "browser_audio",
                  {"response_id": response_id, "token": callback_token,
                   "playback_id": playback_id, "playback_lease": playback_lease,
                   "generation": generation,
                   "error_code": str(payload.get("error_code") or "audio_playback_failed")[:80]},
                  str(payload.get("correlation_id") or f"browser-audio-failed:{playback_id}"))
        )
        stand._collect_events()
        await stand._publish_panel_state()
        return result

    @api.post("/stand/audio/completed")
    async def audio_completed(payload: dict):
        sid = str(payload.get("session_id") or "")
        response_id = str(payload.get("response_id") or "")
        playback_lease = payload.get("playback_lease")
        playback_id = str(payload.get("playback_id") or "")
        generation = payload.get("generation")
        callback_token = payload.get("token")
        active_lease = stand.application._active_audio.get(sid)
        # A legacy completion can be enriched only when its unique lease
        # identifies the exact current execution. Lifecycle status never
        # uses this fallback and always requires the supplied playback ID.
        if (not playback_id and isinstance(active_lease, dict)
                and response_id == str(active_lease.get("content_id") or "")
                and playback_lease == active_lease.get("playback_lease")
                and generation is not None
                and int(generation) == int(active_lease.get("generation", -1))):
            playback_id = str(active_lease.get("playback_id") or "")
        if (callback_token is None and isinstance(active_lease, dict)
                and response_id == str(active_lease.get("content_id") or "")
                and playback_lease == active_lease.get("playback_lease")
                and generation is not None
                and int(generation) == int(active_lease.get("generation", -1))):
            callback_token = active_lease.get("token")
        if (not sid or not response_id or not playback_id or callback_token is None
                or playback_lease is None or generation is None):
            return JSONResponse({"error": {"code": "validation_error", "message": "complete playback identity is required"}}, status_code=422)
        if not stand._browser_pcm_callback_current(payload, require_delivered=True):
            return {"reason": "stale_private_pcm_callback"}
        stand._audio_event_sequence += 1
        result = await stand.application.receive_async(
            Event("AudioCompleted", sid, stand._audio_event_sequence, time.time(), "browser_audio",
                  {"response_id": response_id, "token": callback_token,
                   "playback_id": playback_id, "playback_lease": playback_lease,
                   "generation": generation},
                  str(payload.get("correlation_id") or f"browser-audio-complete:{playback_id}"))
        )
        stand._collect_events()
        await stand._publish_panel_state()
        return result
    @api.post("/stand/handset")
    async def handset(payload:dict):
        sid = payload.get("session_id")
        if str(payload.get("state", "")) == "up" and sid:
            existing = stand.application.sessions.get(str(sid))
            if existing is not None and getattr(existing, "current_node", None) and bool(getattr(existing, "handset_up", False)) and str(getattr(existing, "state", "")) in {"Lifecycle.ACTIVE", "ACTIVE"}:
                return {"session_id": str(sid), "state": getattr(existing.state, "value", existing.state), "node": existing.current_node, "reason": "idempotent_duplicate", "outputs": []}
        return transport_response(await stand.inject("handset",{"state":payload.get("state")},sid))
    @api.post("/stand/button")
    async def button(payload:dict): return transport_response(await stand.inject("button",{"button_id":payload.get("button_id"),"state":"pressed"},payload.get("session_id"),_button_input=('operator_http',payload.get('gesture_id'))))
    @api.post("/stand/button-released")
    async def button_released(payload:dict): return transport_response(await stand.inject("button_released",{"button_id":payload.get("button_id"),"state":"released",**({'cancelled':payload['cancelled']} if 'cancelled' in payload else {})},payload.get("session_id"),_button_input=('operator_http',payload.get('gesture_id'))))
    @api.post("/stand/button-hold")
    async def button_hold(payload:dict): return transport_response(await stand.inject("button_hold",{"button_id":payload.get("button_id"),"duration_ms":payload.get("duration_ms")},payload.get("session_id"),_button_input=('operator_http',payload.get('gesture_id'))))
    @api.post("/stand/button-long-hold")
    async def button_long_hold(payload:dict): return transport_response(await stand.inject("button_long_hold",{"button_id":payload.get("button_id"),"duration_ms":payload.get("duration_ms")},payload.get("session_id"),_button_input=('operator_http',payload.get('gesture_id'))))
    @api.post("/stand/text")
    async def text(payload:dict): return transport_response(await stand.inject("text",{"text":str(payload.get("text",""))},payload.get("session_id")))
    @api.post("/stand/raw")
    async def raw(payload:dict): return transport_response(await stand.inject_raw(str(payload.get("frame","")).encode()))
    @api.post("/stand/audio/wav")
    async def audio_wav(request:Request,session_id:str="stand"):
        guard = stand._audio_owner_guard(session_id)
        raw = await read_bounded_audio_body(request, MAX_AUDIO_WAV_BYTES)
        samples,rate=await stand._offload_audio(decode_wav, raw)
        return transport_response(await stand.inject_pcm(samples,rate,session_id, _ingress_guard=guard))
    @api.post("/stand/audio/pcm")
    async def audio_pcm(request:Request,session_id:str="stand",sample_rate:int=16000):
        guard = stand._audio_owner_guard(session_id)
        raw=await read_bounded_audio_body(request, 4 * 16000 * MAX_AUDIO_SECONDS)
        if not raw or len(raw)%4: raise AudioInputError("invalid_format", "PCM body must be little-endian float32")
        if len(raw) > 4 * 16000 * MAX_AUDIO_SECONDS: raise AudioInputError("oversized_audio", "PCM exceeds 15 seconds")
        samples=struct.unpack("<"+"f"*(len(raw)//4),raw)
        return transport_response(await stand.inject_pcm(tuple(samples),sample_rate,session_id, _ingress_guard=guard))
    @api.post("/stand/reset")
    async def reset_stand(payload:dict):
        if payload.get("restart_hid") is True and stand.hardware_mode == "physical":
            hid_state = str(getattr(stand, "_hid_status", {}).get("state") or "")
            if hid_state in {"device_unavailable", "initial_level_unavailable", "device_disconnected", "input_desynchronized", "reader_exception", "dispatch_failure", "stopped"}:
                await stand.start_hardware()
        return transport_response(await stand.reset(payload.get("session_id")))
    @api.websocket("/stand/ws")
    async def stand_ws(websocket:WebSocket):
        supplied=websocket.headers.get("x-stand-token") or websocket.cookies.get("stand_token") or ""
        if mutation_policy != "token_required" or not access_token:
            await _reject_websocket_admission(websocket, code=1013, error_code="mutation_auth_unconfigured", reason="mutation_auth_unconfigured", state="CONFIGURATION_REQUIRED")
            return
        if access_token and not secrets.compare_digest(supplied,access_token):
            await _reject_websocket_admission(
                websocket,
                code=1008,
                error_code="auth_failure",
                reason="invalid_token",
                state="AUTH_REQUIRED",
            )
            return
        # The WebPanel is an authenticated observer. Keep its read-only
        # connection available while runtime warmup or hardware is degraded;
        # mutation messages are rejected below with a structured error.
        await websocket.accept()
        owner = await stand.hub.connect(websocket)
        if websocket not in stand.hub.clients:
            return
        await websocket.send_json({"type":"stand_state","state":stand.panel_snapshot(),"lease":stand.hub.lease_snapshot(),"write_owner":owner})
        session_ids: set[str] = set()
        # Never await STT/LLM/TTS from the WebSocket receive loop.  A
        # browser microphone keeps sending PCM while a previous turn is
        # being recognized or spoken; blocking here used to create a blind
        # window in which barge-in frames accumulated in the socket and were
        # processed only after the old response finished.
        audio_tasks: set[asyncio.Task[Any]] = set()
        max_pending_audio = 16  # includes both PCM frames and flush requests
        control_queue: asyncio.Queue = asyncio.Queue(maxsize=32)
        button_owner = 'browser_ws:' + secrets.token_hex(12)

        async def button_ack(payload, stage, result=None):
            request_id = payload.get('request_id')
            if isinstance(request_id, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', request_id):
                await websocket.send_json({'type': 'button_ack', 'request_id': request_id,
                    'button_id': payload.get('button_id'), 'gesture_id': payload.get('gesture_id'),
                    'stage': stage, 'error': (result or {}).get('error'),
                    'reason': (result or {}).get('reason')})

        async def run_control(item_kind, queued, binding, scene_current) -> None:
            item_payload = dict(queued)
            item_payload.pop('request_id', None)
            try:
                if not stand.hub.owner_binding_current(binding):
                    await button_ack(queued, 'rejected', {'error': {'code': 'stale_input_owner'}})
                    return
                if not scene_current():
                    await button_ack(queued, 'rejected', {'reason': 'stale_input_scene'})
                    return
                def input_current(binding=binding, scene_current=scene_current):
                    return stand.hub.owner_binding_current(binding) and scene_current()
                input_current.admit = lambda binding=binding, scene_current=scene_current: (
                    stand.hub.owner_binding_current(binding)
                    and getattr(scene_current, 'admit', scene_current)())
                if item_kind == "simulator_action":
                    result = await stand.remote_devices.action(item_payload, input_owner=button_owner,
                        input_guard=input_current)
                else:
                    sid_arg = item_payload.pop("_session_id", None)
                    gesture = item_payload.pop('gesture_id', None)
                    result = await stand.inject(item_kind, item_payload, sid_arg,
                        _button_input=(button_owner, gesture), _ingress_guard=input_current)
                await button_ack(queued, 'rejected' if isinstance(result, dict) and result.get('error') else 'completed', result)
                if isinstance(result, dict) and result.get("error"):
                    error = result["error"]
                    await websocket.send_json({"type": "error", "error": {
                        "code": error.get("code", "internal_error"),
                        "message": error.get("message", "stand input processing failed"),
                    }})
            except Exception:
                pass

        async def run_control_queue() -> None:
            while not asyncio.current_task().cancelling():
                item = await control_queue.get()
                try:
                    await run_control(*item)
                finally:
                    control_queue.task_done()

        control_task = asyncio.create_task(run_control_queue(), name="mishka-ws-simulator-actions")
        priority_control = None
        capture_owners = {}
        audio_upload_lock = asyncio.Lock()

        def capture_current(sid, owned):
            return stand._browser_capture_owners.get(sid) is owned and owned[1]()

        async def browser_audio(samples, sample_rate, sid, flush_silence, binding, session_guard):
            # One upload may contain several UART frames; preserve their wire order.
            async with audio_upload_lock:
                return await receive_browser_audio(samples, sample_rate, sid, flush_silence, binding, session_guard)

        async def receive_browser_audio(samples, sample_rate, sid, flush_silence, binding, session_guard):
            # Serialize replacement cleanup with PCM admission, not the control loop.
            lock = stand._audio_ingress_locks.setdefault(sid, asyncio.Lock())
            async with lock:
                if not stand.hub.owner_binding_current(binding) or not session_guard():
                    return
                owned = stand._browser_capture_owners.get(sid)
                if owned is None or owned[0] != binding or not owned[1]():
                    previous = owned
                    owned = (binding, session_guard)
                    stand._browser_capture_owners[sid] = owned
                    capture_owners[sid] = owned
                    if previous is not None and previous[1]():
                        stand.application.s2s_audio.close_capture(sid)
                        await stand.application._cancel_audio_owner(
                            stand.application.s2s_audio, sid, operation="browser_capture_replaced",
                            ownership_guard=lambda: capture_current(sid, owned))
                capture_owners[sid] = owned
            def current():
                return capture_current(sid, owned) and stand.hub.owner_binding_current(binding)
            current.lifecycle_current = lambda: (stand._browser_capture_owners.get(sid) is owned
                and stand.hub.owner_binding_current(binding)
                and getattr(session_guard, 'lifecycle_current', session_guard)())
            current.initiative_scope = getattr(session_guard, "initiative_scope", None)
            if hasattr(session_guard, 'game_voice_scope'):
                current.game_voice_scope = session_guard.game_voice_scope
            game_current = getattr(session_guard, 'game_capture_current', None)
            if callable(game_current):
                current.game_capture_current = lambda: (capture_current(sid, owned)
                    and stand.hub.owner_binding_current(binding) and game_current())
            if current():
                return await stand.inject_pcm(samples, sample_rate, sid, flush_silence,
                                              wait_for_turn=False, _ingress_guard=current, _finished_upload=False)

        def forget_audio_task(task: asyncio.Task[Any]) -> None:
            audio_tasks.discard(task)
            if task.cancelled():
                return
            try:
                error = task.exception()
            except asyncio.CancelledError:
                return
            if error is not None:
                recorder = getattr(stand.application, "_record_audio_completion_diagnostic", None)
                if callable(recorder):
                    recorder("stand_audio_task_error",
                             session_id=next(iter(session_ids), stand.active_session_id),
                             operation="runtime", exception_type=type(error).__name__,
                             reason=str(error))

        def schedule_audio(coro: Any) -> None:
            task = asyncio.create_task(coro)
            audio_tasks.add(task)
            task.add_done_callback(forget_audio_task)
        try:
            while True:
                try:
                    message = await websocket.receive_json()
                    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
                        await websocket.send_json({"type": "error", "error": {
                            "code": "invalid_message", "message": "WebSocket message must be an object with a string type"}})
                        continue
                    kind = message["type"]
                    if kind == "ping":
                        await websocket.send_json({"type": "pong"})
                        continue
                    if kind in {"audio_pcm", "flush_audio", "handset", "button", "button_released", "button_hold", "button_long_hold", "simulator_action", "text", "reset"}:
                        lifecycle = getattr(api.state, "lifecycle", None)
                        if (lifecycle is not None
                                and not lifecycle.admits_users()
                                and not _software_runtime_usable(stand, lifecycle)):
                            snapshot = lifecycle.snapshot()
                            await websocket.send_json({"type": "error", "error": {
                                "code": "runtime_unavailable",
                                "message": "stand runtime is not ready",
                                "reason": _admission_reason(snapshot),
                                "state": snapshot.get("state"),
                            }})
                            continue
                    session_id = message.get("session_id")
                    if session_id:
                        # Only the latest session is needed for cleanup diagnostics.
                        session_ids.clear()
                        session_ids.add(str(session_id))
                    if kind in {"audio_pcm", "flush_audio", "handset", "button", "button_released", "button_hold", "button_long_hold", "simulator_action", "text", "reset"} and not stand.hub.is_owner(websocket):
                        await websocket.send_json({"type":"error","error":{"code":"conflict","message":"stand input lease is owned by another client"}})
                        continue
                    # Reject before decoding/retaining PCM or creating a task.
                    # Controls still use the receive loop independently of this backlog.
                    if kind in {"audio_pcm", "flush_audio"} and len(audio_tasks) >= max_pending_audio:
                        await websocket.send_json({"type": "error", "error": {
                            "code": "audio_backpressure", "message": "audio input is busy; retry later"}})
                        continue
                    if kind=="audio_pcm":
                        sid = str(session_id or stand.active_session_id)
                        audio_pipeline = getattr(stand.application, "s2s_audio", None)
                        trace_generation = getattr(audio_pipeline, "generations", {}).get(sid, 0)
                        stand.application.runtime_manager.engine.metrics.begin_voice_turn(sid, generation_id=trace_generation)
                        stand.application.runtime_manager.engine.metrics.mark_voice(sid, "proxy_receive", generation_id=trace_generation)
                        encoded = message.get("data_b64", "")
                        if not isinstance(encoded, str) or len(encoded) > 4 * ((8192 + 2) // 3):
                            raise ValueError("audio PCM frame exceeds limit")
                        raw=base64.b64decode(encoded,validate=True)
                        sample_rate=int(message.get("sample_rate",16000))
                        if sample_rate<=0 or len(raw)==0 or len(raw)%4 or len(raw)>8192:
                            raise ValueError("audio PCM frame must be finite float32 and <= 2048 samples")
                        samples=struct.unpack("<"+"f"*(len(raw)//4),raw)
                        if not all(math.isfinite(value) and -1.0<=value<=1.0 for value in samples):
                            raise ValueError("audio samples must be finite -1..1")
                        schedule_audio(browser_audio(tuple(samples), sample_rate, sid, False,
                                                     stand.hub.owner_binding(), stand._audio_capture_guard(sid, stand._audio_owner_guard(sid))))
                    elif kind=="flush_audio":
                        # Flush the VAD boundary with one bounded silence frame;
                        # empty payloads remain invalid for the PCM contract.
                        sid = str(session_id or stand.active_session_id)
                        schedule_audio(browser_audio(tuple(0.0 for _ in range(320)), 16000, sid, True,
                                                     stand.hub.owner_binding(), stand._audio_capture_guard(sid, stand._audio_owner_guard(sid))))
                    elif kind == "simulator_action":
                        cancel_preparation = (stand._preparing_story_cancel(kind, message)
                            and (priority_control is None or priority_control.done()))
                        if stand.remote_devices is None:
                            await websocket.send_json({"type": "error", "error": {"code": "validation_error", "message": "simulator is not enabled"}})
                        elif control_queue.full() and not cancel_preparation:
                            await websocket.send_json({"type": "error", "error": {"code": "simulator_backpressure", "message": "simulator input queue is full"}})
                        else:
                            item = ("simulator_action", {k: v for k, v in message.items() if k != "type"}, stand.hub.owner_binding(), stand._queued_press_guard("simulator_action", message))
                            await button_ack(message, 'queued')
                            if cancel_preparation:
                                # The existing cancel must not wait behind the provider it cancels.
                                priority_control = asyncio.create_task(run_control(*item), name="mishka-ws-story-cancel")
                            else:
                                control_queue.put_nowait(item)
                    elif kind in {"button", "button_released", "button_hold", "button_long_hold"}:
                        cancel_preparation = (stand._preparing_story_cancel(kind, message, message.get('session_id'))
                            and (priority_control is None or priority_control.done()))
                        if control_queue.full() and not cancel_preparation:
                            await websocket.send_json({"type": "error", "error": {"code": "simulator_backpressure", "message": "simulator input queue is full"}})
                        else:
                            item = (kind, {
                                **{k: v for k, v in message.items() if k not in {"type", "session_id"}},
                                "_session_id": message.get("session_id"),
                            }, stand.hub.owner_binding(), stand._queued_press_guard(kind, message, message.get("session_id")))
                            await button_ack(message, 'queued')
                            if cancel_preparation:
                                priority_control = asyncio.create_task(run_control(*item), name="mishka-ws-story-cancel")
                            else:
                                control_queue.put_nowait(item)
                    elif kind in {"handset", "text"}:
                        result = await stand.inject(kind,{k:v for k,v in message.items() if k not in {"type","session_id"}},message.get("session_id"))
                        if isinstance(result, dict) and result.get("error"):
                            error = result["error"]
                            await websocket.send_json({"type":"error","error":{"code":error.get("code","internal_error"),"message":error.get("message","stand input processing failed")}})
                    elif kind=="reset":
                        await stand.reset(message.get("session_id"))
                    else: await websocket.send_json({"type":"error","error":{"code":"unknown_message_type","message":"unknown stand WebSocket message"}})
                except json.JSONDecodeError:
                    await websocket.send_json({"type":"error","error":{"code":"invalid_json","message":"WebSocket message must be valid JSON"}})
                except EventValidationError:
                    await websocket.send_json({"type":"error","error":{"code":"validation_error","message":"invalid stand event"}})
                except (binascii.Error,TypeError,ValueError,struct.error):
                    # A malformed microphone frame must not tear down the
                    # browser session. Return a structured transport error
                    # and keep accepting later valid frames.
                    await websocket.send_json({"type":"error","error":{"code":"invalid_audio_frame","message":"audio PCM frame is invalid"}})
        except WebSocketDisconnect: pass
        finally:
            runtime = stand.application.canonical_runtime
            if any(runtime.owned_button_gestures(sid, button_owner) for sid in runtime.sessions):
                stand._revoked_button_owners.add(button_owner)
            saved_playback = stand._browser_pcm_playback
            stand.hub.disconnect(websocket)
            # Starlette may already have cancelled the enclosing AnyIO scope.
            with anyio.CancelScope(shield=True):
                try:
                    control_task.cancel()
                    if priority_control is not None:
                        priority_control.cancel()
                    await asyncio.gather(control_task, *([priority_control] if priority_control is not None else []),
                                         return_exceptions=True)
                    # A cancelled connection can abandon only its own admitted keys.
                    # Always cancel; a normal seven release could complete an exit.
                    for sid in tuple(runtime.sessions):
                        for button_id, gesture in runtime.owned_button_gestures(sid, button_owner):
                            stand._physical_sequence += 1
                            with runtime.button_input_scope(button_owner, gesture):
                                await stand.application.receive_async(Event('ButtonReleased', sid,
                                    stand._physical_sequence, time.time(), 'browser_button_cleanup',
                                    {'button_id': button_id, 'cancelled': True}))
                    if not any(runtime.owned_button_gestures(sid, button_owner) for sid in runtime.sessions):
                        stand._revoked_button_owners.discard(button_owner)
                    # Finished collecting tasks no longer exist in audio_tasks, but
                    # their RAM capture still belongs to this write lease.
                    for sid, owned in capture_owners.items():
                        if capture_current(sid, owned):
                            stand.application.s2s_audio.close_capture(sid)
                    owned_audio_tasks = tuple(audio_tasks)
                    for task in owned_audio_tasks:
                        task.cancel()
                    if owned_audio_tasks:
                        results = await asyncio.gather(*owned_audio_tasks, return_exceptions=True)
                        failed = [result for result in results
                                  if isinstance(result, BaseException)
                                  and not isinstance(result, asyncio.CancelledError)]
                        cleanup = {
                            "session_id": next(iter(session_ids), stand.active_session_id),
                            "operation": "disconnect",
                            "task_count": len(owned_audio_tasks),
                            "cancelled": sum(isinstance(result, asyncio.CancelledError) for result in results),
                            "completed": sum(not isinstance(result, BaseException) for result in results),
                            "failed": len(failed),
                            "timed_out": 0,
                            "remaining": 0,
                            "cleanup_completed": True,
                        }
                        stand.application._last_audio_cleanup = cleanup
                        recorder = getattr(stand.application, "_record_audio_completion_diagnostic", None)
                        if callable(recorder):
                            for error in failed:
                                recorder("stand_audio_task_error", session_id=cleanup["session_id"],
                                         operation="disconnect", exception_type=type(error).__name__)
                            recorder("stand_audio_cleanup", **cleanup)
                    for sid, owned in capture_owners.items():
                        try:
                            if capture_current(sid, owned):
                                await stand.application._cancel_audio_owner(
                                    stand.application.s2s_audio, sid, operation="browser_capture_disconnect",
                                    ownership_guard=lambda sid=sid, owned=owned: capture_current(sid, owned))
                        finally:
                            if stand._browser_capture_owners.get(sid) is owned:
                                stand._browser_capture_owners.pop(sid, None)
                finally:
                    if saved_playback is not None and saved_playback[1][0] is websocket:
                        await stand._cleanup_interrupted_browser_offer(saved_playback)
                # WebPanel is an observer. Its disconnect is not a physical
                # handset-down event and must never reset the exhibition session.
                # Per-connection audio ingress tasks are cancelled above; the
                # canonical session/effects remain owned by the runtime.
    api.add_middleware(CountHTTPFailures, counts=http_failures)
    return api
