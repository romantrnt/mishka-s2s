"""Authenticated operator controls and explicit, non-disruptive runtime owners."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
from pathlib import Path
import secrets
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from .runtime_settings import MAX_FILE_BYTES, RuntimeSettingsError, RuntimeSettingsStore, parameter_specs
from .s2s import OllamaLLMProvider, RetryingLLMProvider, StreamingTokenConsumer, VLLMLLMProvider

_CONFIG_KEYS = {
    "dialogue.max_response_chars": "max_response_chars",
    "tts.max_chunk_chars": "max_chunk_chars",
    "tts.first_chunk_chars": "first_chunk_chars",
    "dialogue.history_entries": "max_history_entries",
    "dialogue.history_chars": "max_history_chars",
}
_LLM_KEYS = {"llm.temperature": "temperature", "llm.max_tokens": "max_tokens"}
_RESTART = {"supported": False, "reason": "Безопасный перезапуск процесса не подключён к супервизору; настройки выше применяются без перезапуска."}


def _unfinished(jobs):
    values = jobs.values() if isinstance(jobs, dict) else jobs
    return any(not task.done() for task in values)


class RuntimeSettingsControl:
    def __init__(self, stand):
        self.stand, self.application = stand, stand.application
        self.engine = getattr(self.application, "bounded_s2s", None)
        llm = getattr(self.engine, "llm", None)
        self.llm = llm.delegate if isinstance(llm, RetryingLLMProvider) else llm
        self.playback = getattr(stand, "playback", None)
        self.capture = getattr(stand, "audio_input", None)
        self.csrf_token = secrets.token_urlsafe(32)
        self._task = None
        self._closed = False
        self.applied = {}
        self.unsupported = {}
        config = getattr(self.engine, "config", None)
        if config is not None:
            # The operator's dialogue cap must not shorten authored menus or game cues.
            self.application._authored_speech_max_chars = config.max_response_chars
            self.engine._authored_speech_max_chars = config.max_response_chars
        defaults = {key: getattr(config, field) for key, field in _CONFIG_KEYS.items()} if config else {}
        if isinstance(self.llm, (OllamaLLMProvider, VLLMLLMProvider)):
            defaults.update({key: getattr(self.llm, field) for key, field in _LLM_KEYS.items()})
        else:
            self.unsupported.update({key: "Текущий поставщик ответов не поддерживает эту настройку." for key in _LLM_KEYS})
        if config is None:
            self.unsupported.update({key: "Разговорный движок недоступен." for key in _CONFIG_KEYS})
        if not (callable(getattr(self.playback, "configure_output_volume", None))
                and type(getattr(self.playback, "applied_output_volume_percent", None)) is int):
            self.unsupported["audio.output_volume_percent"] = "Этот выход звука не поддерживает управление громкостью на сервере."
        if self.capture is None or type(getattr(self.capture, "gain", None)) not in (int, float):
            self.unsupported["audio.microphone_gain"] = "Локальный микрофон не подключён; усиление браузерного микрофона здесь недоступно."
        microphone_gain = float(getattr(self.capture, "gain", 1.))
        self.specs = parameter_specs(stand.settings, microphone_gain=microphone_gain, runtime_values=defaults)
        root = Path(stand.settings.history_db).absolute().parent
        self.store = None
        try:
            self.store = RuntimeSettingsStore(root / "operator-settings" / "settings.json", specs=self.specs, allowed_root=root)
        except (RuntimeSettingsError, OSError, ValueError):
            pass
        if config is not None:
            self.applied.update({key: getattr(config, field) for key, field in _CONFIG_KEYS.items()})
        if not any(key in self.unsupported for key in _LLM_KEYS):
            self.applied.update({key: getattr(self.llm, field) for key, field in _LLM_KEYS.items()})
        if "audio.microphone_gain" not in self.unsupported:
            self.applied["audio.microphone_gain"] = self.capture.gain
        if self.store is not None:
            self.apply_pending()

    def _work_busy(self):
        app = self.application
        frames = getattr(self.stand, "_headless_audio_queue", None)
        if (getattr(app, "_runtime_maintenance", None) is not None
                or getattr(app, "_runtime_ingress", {})
                or any(getattr(app, "_engagement_ingress", {}).values())
                or getattr(app, "_session_reset_waiters", {})
                or getattr(app, "_active_audio", {})
                or getattr(self.stand, "_audio_collection_leases", {})
                or (frames is not None and not frames.empty())):
            return True
        for name in ("_owned_text_jobs", "_private_welcome_tasks", "_personal_story_jobs"):
            if _unfinished(getattr(app, name, ())):
                return True
        if any(_unfinished(jobs) for jobs in getattr(app, "_audio_completions", {}).values()):
            return True
        for owner in (self.engine, getattr(app, "s2s_audio", None)):
            for name in ("active_tasks", "pending_tasks"):
                if _unfinished(getattr(owner, name, {})):
                    return True
            if _unfinished(tuple(getattr(owner, "retiring_tasks", {}))):
                return True
            if getattr(owner, "active_queues", {}):
                return True
            if any(getattr(pipeline, "active", False) for pipeline in getattr(owner, "ingress", {}).values()):
                return True
        if (_unfinished(tuple(getattr(app, "_game_speech_checks", {})))
                or getattr(self.stand, "_headless_output_owners", set())
                or _unfinished(getattr(self.stand, "_story_audio_tasks", ()))
                or getattr(self.stand, "_physical_pending_count", 0)):
            return True
        runtime = getattr(app, "runtime_manager", None)
        if (getattr(runtime, "_recovery_running", False)
                or any(lock is not None and lock.locked() for lock in
                       (getattr(runtime, "_probe_lock", None), getattr(runtime, "_recovery_lock", None)))):
            return True
        for provider in (getattr(getattr(app, "s2s_audio", None), "recognizer", None),
                         getattr(runtime, "stt", None), getattr(runtime, "tts", None),
                         getattr(runtime, "voice", None)):
            snapshot = getattr(provider, "native_worker_snapshot", None)
            if callable(snapshot):
                try:
                    state = snapshot()
                    if state.get("active_jobs") or state.get("queued_jobs"):
                        return True
                except Exception:
                    return True
        return False

    def apply_pending(self):
        if self._closed or self.store is None:
            return
        values = self.store.values()
        if "audio.output_volume_percent" not in self.unsupported:
            self.playback.configure_output_volume(values["audio.output_volume_percent"])
        # No await between the work check and config swap: the next turn sees one snapshot.
        if not self._work_busy():
            config_changes = {field: values[key] for key, field in _CONFIG_KEYS.items() if key not in self.unsupported}
            if any(self.applied.get(key) != values[key] for key in _CONFIG_KEYS if key not in self.unsupported):
                config = replace(self.engine.config, **config_changes).validate()
                self.engine.config = config
                self.engine.consumer = StreamingTokenConsumer(config.max_response_chars * 4)
                self.applied.update({key: values[key] for key in _CONFIG_KEYS if key not in self.unsupported})
            for key, field in _LLM_KEYS.items():
                if key not in self.unsupported:
                    setattr(self.llm, field, values[key])
                    self.applied[key] = getattr(self.llm, field)
        if ("audio.microphone_gain" not in self.unsupported
                and not self._work_busy() and not self.application.maintenance_busy()):
            self.capture.gain = values["audio.microphone_gain"]
            self.applied["audio.microphone_gain"] = self.capture.gain

    def _safe_pending(self):
        if self.store is None:
            return False
        values = self.store.values()
        return any(self.applied.get(key) != values[key] for key in (*_CONFIG_KEYS, *_LLM_KEYS, "audio.microphone_gain")
                   if key not in self.unsupported)

    def _schedule(self):
        if self._closed or not self._safe_pending() or self._task is not None:
            return
        try:
            self._task = asyncio.get_running_loop().create_task(self._apply_when_quiet())
        except RuntimeError:
            pass

    async def _apply_when_quiet(self):
        try:
            while not self._closed and self._safe_pending():
                self.apply_pending()
                if self._safe_pending():
                    await asyncio.sleep(.2)
        finally:
            self._task = None

    def effect_value(self, key, default):
        if self.store is None or self._closed or not key.startswith("lighting."):
            return default
        value = self.store.values().get(key, default)
        self.applied[key] = value
        return value

    def snapshot(self):
        if self.store is None:
            raise RuntimeSettingsError("settings_unavailable")
        self.apply_pending()
        self._schedule()
        if "audio.output_volume_percent" not in self.unsupported:
            self.applied["audio.output_volume_percent"] = self.playback.applied_output_volume_percent
        result = self.store.snapshot(self.applied)
        for row in result["parameters"]:
            if row["key"] in self.unsupported:
                row.update(supported=False, reason=self.unsupported[row["key"]], status="unsupported", applied_value=None)
            if row["key"] == "audio.microphone_gain" and row["supported"]:
                row["description"] += " Изменение применяется после завершения визита, при опущенной трубке."
        return {**result, "csrf_token": self.csrf_token, "restart": dict(_RESTART)}

    async def update(self, revision, changes, *, expected_etag):
        if self.store is None:
            raise RuntimeSettingsError("settings_unavailable")
        if type(changes) is dict and any(key in self.unsupported for key in changes):
            raise RuntimeSettingsError("validation_error")
        await asyncio.to_thread(self.store.update, revision, changes, expected_etag=expected_etag)
        return self.snapshot()

    async def aclose(self):
        self._closed = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _error(code, status):
    return JSONResponse({"error": {"code": code}}, status_code=status, headers={"Cache-Control": "no-store"})


def _origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError()
    return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def install_runtime_settings(api, stand):
    manager = RuntimeSettingsControl(stand)
    stand.runtime_controls = stand.application.runtime_controls = manager

    def authenticated(request):
        configured = stand.settings.stand_access_token
        if not configured:
            return False
        tokens = request.headers.getlist("x-stand-token")
        supplied = tokens[0] if len(tokens) == 1 else request.cookies.get("stand_token", "") if not tokens else ""
        return secrets.compare_digest(supplied.encode(), configured.encode())

    def response(snapshot):
        return JSONResponse(snapshot, headers={"Cache-Control": "no-store", "ETag": '"' + snapshot["revision"] + '"'})

    @api.get("/stand/operator/settings")
    async def get_settings(request: Request):
        if not authenticated(request):
            return _error("auth_failure", 401)
        try:
            return response(manager.snapshot())
        except RuntimeSettingsError:
            return _error("settings_unavailable", 503)

    @api.patch("/stand/operator/settings")
    async def patch_settings(request: Request):
        if not authenticated(request):
            return _error("auth_failure", 401)
        if stand.settings.mutation_auth_policy != "token_required":
            return _error("mutation_auth_unconfigured", 503)
        origins = request.headers.getlist("origin")
        state = request.scope.get("state", {})
        try:
            if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
                raise ValueError()
            if origins:
                if len(origins) != 1:
                    raise ValueError()
                supplied_origin = _origin(origins[0])
                if state.get("operator_origin_verified") is not True:
                    if supplied_origin != _origin(f"{request.url.scheme}://{request.url.netloc}"):
                        raise ValueError()
            elif (state.get("operator_auth_mode") == "cookie"
                  or not request.headers.get("x-stand-token")):
                raise ValueError()
        except ValueError:
            return _error("origin_rejected", 403)
        csrf = request.headers.getlist("x-operator-csrf")
        if len(csrf) != 1 or not secrets.compare_digest(csrf[0].encode(), manager.csrf_token.encode()):
            return _error("csrf_rejected", 403)
        matches = request.headers.getlist("if-match")
        if not matches:
            return _error("precondition_required", 428)
        if len(matches) != 1:
            return _error("revision_conflict", 409)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return _error("validation_error", 422)
        raw = bytearray()
        try:
            async with asyncio.timeout(5):
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > MAX_FILE_BYTES:
                        return _error("validation_error", 422)
                    raw.extend(chunk)
            body = json.loads(raw, object_pairs_hook=_unique_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if type(body) is not dict or set(body) != {"revision", "changes"}:
                raise ValueError()
        except (ValueError, UnicodeError, RecursionError, TimeoutError):
            return _error("validation_error", 422)
        etag = matches[0]
        if not etag.startswith('"'):
            etag = '"' + etag + '"'
        try:
            return response(await manager.update(body["revision"], body["changes"], expected_etag=etag))
        except RuntimeSettingsError as exc:
            return _error(exc.code, {"revision_conflict": 409, "validation_error": 422}.get(exc.code, 503))

    return manager
