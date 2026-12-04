"""Closed operator overrides; transport authentication and runtime hooks live elsewhere."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from types import MappingProxyType
from typing import Mapping

SCHEMA_VERSION = "1"
MAX_FILE_BYTES = 16_384
_REVISION = re.compile(r"[0-9a-f]{32}\Z")


class RuntimeSettingsError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ParameterSpec:
    key: str
    label: str
    group: str
    type: str
    default: int | float | None
    min: int | float | None = None
    max: int | float | None = None
    step: int | float | None = None
    unit: str = ""
    apply_mode: str = "next_action"
    description: str = ""
    supported: bool = True
    reason: str | None = None

    def validate(self, value):
        valid = (type(value) is int if self.type == "integer"
                 else type(value) in (int, float) if self.type == "number" else False)
        if (not self.supported or not valid
                or (self.min is not None and value < self.min)
                or (self.max is not None and value > self.max)
                or (type(value) is float and not math.isfinite(value))):
            raise RuntimeSettingsError("validation_error")
        # step is a UI increment, not a quantizer; retain exact valid startup defaults.
        return value


def parameter_specs(settings=None, *, microphone_gain: float = 1.0, runtime_values: Mapping | None = None):
    """Use injected startup defaults, never read or write process environment."""
    from .config import Settings
    base = settings if settings is not None else Settings()
    def spec(key, label, group, default, low, high, step, unit, mode, description=""):
        return ParameterSpec(key, label, group, "integer" if type(default) is int else "number",
                             default, low, high, step, unit, mode, description)
    specs = (
        spec("audio.output_volume_percent", "Громкость воспроизведения", "audio", 100, 20, 100, 5, "%", "next_playback", "Отдельное ослабление после калибровки голоса."),
        spec("audio.microphone_gain", "Усиление микрофона", "audio", float(microphone_gain), .5, 3., .1, "×", "next_capture", "Программное усиление; высокий уровень может ограничивать сигнал."),
        spec("lighting.breathing_phase_ms", "Плавный переход подсветки", "lighting", 1000, 500, 3000, 100, "мс", "next_effect"),
        spec("lighting.menu_wave_stage_ms", "Шаг волны меню", "lighting", 120, 60, 400, 20, "мс", "next_effect"),
        spec("lighting.story_wait_stage_ms", "Ожидание новой сказки", "lighting", 900, 300, 1800, 100, "мс", "next_effect"),
        spec("lighting.story_playback_stage_ms", "Волна во время сказки", "lighting", 620, 200, 1600, 20, "мс", "next_effect"),
        spec("lighting.story_choice_stage_ms", "Волна выбора сказки", "lighting", 420, 200, 1000, 20, "мс", "next_effect"),
        spec("lighting.dialogue_wait_stage_ms", "Ожидание ответа", "lighting", 520, 200, 1600, 20, "мс", "next_effect"),
        spec("lighting.game_ripple_stage_ms", "Волна от кнопки в игре", "lighting", 140, 80, 400, 20, "мс", "next_effect"),
        spec("lighting.game_success_stage_ms", "Световой ответ на успех", "lighting", 80, 40, 240, 10, "мс", "next_effect"),
        spec("lighting.game_retry_stage_ms", "Световой ответ на повтор", "lighting", 90, 40, 270, 10, "мс", "next_effect"),
        spec("llm.temperature", "Разнообразие ответов", "dialogue", base.llm_temperature, 0., 1., .1, "", "next_turn", "Не отключает проверки безопасности и содержания."),
        spec("llm.max_tokens", "Предел токенов ответа", "dialogue", base.llm_max_tokens, 32, 256, 8, "токенов", "next_turn", "Обычные ответы; отдельный бюджет новых сказок сохраняется."),
        spec("dialogue.max_response_chars", "Предел длины ответа", "dialogue", base.max_response_chars, 160, 640, 20, "символов", "next_turn"),
        spec("tts.max_chunk_chars", "Размер речевого блока", "audio", base.max_tts_chunk_chars, 80, 480, 20, "символов", "next_turn"),
        spec("tts.first_chunk_chars", "Первый речевой блок", "audio", base.max_tts_first_chunk_chars, 80, 480, 20, "символов", "next_turn"),
        spec("dialogue.history_entries", "Число реплик в контексте", "dialogue", base.max_history_entries, 4, 40, 1, "пар реплик", "next_turn", "Только ограниченная память разговора; приватность и срок жизни сохраняются."),
        spec("dialogue.history_chars", "Объём контекста разговора", "dialogue", base.max_history_chars, 1024, 16384, 256, "символов", "next_turn"),
        ParameterSpec("voice.pitch", "Высота голоса", "audio", "number", None, supported=False, reason="Текущий голосовой маршрут не поддерживает pitch; преобразование голоса выключено."),
        ParameterSpec("voice.rate", "Темп речи", "audio", "number", None, supported=False, reason="Текущий голосовой маршрут не поддерживает изменение темпа речи."),
        ParameterSpec("lighting.brightness", "Яркость подсветки", "lighting", "number", None, supported=False, reason="Плата поддерживает включение, выключение и плавный переход; команды яркости нет."),
    )
    if runtime_values is not None:
        allowed = {entry.key for entry in specs if entry.supported}
        if set(runtime_values) - allowed:
            raise RuntimeSettingsError("validation_error")
        specs = tuple(replace(entry, default=runtime_values.get(entry.key, entry.default)) for entry in specs)
    # Preserve a valid injected startup value outside the preferred adjustment range.
    specs = tuple(replace(entry, min=min(entry.min, entry.default), max=max(entry.max, entry.default))
                  if entry.supported and type(entry.default) in (int, float) and (type(entry.default) is int or math.isfinite(entry.default))
                  else entry for entry in specs)
    return specs


def _closed_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeSettingsError("settings_unavailable")
        result[key] = value
    return result


class RuntimeSettingsStore:
    """CAS transactions serialized across threads and cooperating local store instances.

    Give this store its own private directory under runtime, never the runtime
    directory itself. The API cannot select the path. Invalid storage fails closed.
    """
    def __init__(self, path, *, specs=None, allowed_root=None):
        self.path = Path(os.path.abspath(path))
        self.allowed_root = Path(os.path.abspath(allowed_root or self.path.parent.parent))
        if self.path.parent == self.allowed_root or not self.path.is_relative_to(self.allowed_root):
            raise RuntimeSettingsError("settings_unavailable")
        entries = tuple(parameter_specs() if specs is None else specs)
        self._specs = {spec.key: spec for spec in entries}
        if len(entries) != len(self._specs):
            raise RuntimeSettingsError("validation_error")
        self._defaults = {spec.key: spec.validate(spec.default) for spec in entries if spec.supported}
        self._validate_combined(self._defaults)
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._revision = secrets.token_hex(16)
        self._overrides = {}
        self._had_file = False
        self._publish()
        try:
            with self._directory(create=False) as directory:
                self._load(directory)
        except FileNotFoundError:
            pass
        except RuntimeSettingsError:
            raise
        except OSError:
            raise RuntimeSettingsError("settings_unavailable") from None

    def _publish(self):
        # Disk transactions hold _lock; realtime readers only take this short
        # publication lock, which never spans flock, serialization or fsync.
        published = (self._revision, MappingProxyType({**self._defaults, **self._overrides}))
        with self._state_lock:
            self._published = published

    def _read_published(self):
        with self._state_lock:
            return self._published

    @property
    def revision(self):
        return self._read_published()[0]

    def values(self):
        return self._read_published()[1]

    def snapshot(self, applied_values: Mapping | None = None):
        revision, values = self._read_published()
        parameters = []
        for spec in self._specs.values():
            value = values.get(spec.key)
            applied = applied_values.get(spec.key) if applied_values is not None else None
            if applied is not None:
                try:
                    applied = spec.validate(applied)
                except RuntimeSettingsError:
                    applied = None
            status = ("unsupported" if not spec.supported else "saved_for_next_action" if applied is None
                      else "applied" if applied == value else "pending_next_action")
            parameters.append({**spec.__dict__, "value": value, "applied_value": applied, "status": status})
        return {"schema_version": SCHEMA_VERSION, "revision": revision, "parameters": parameters}

    def _validate_changes(self, changes):
        if type(changes) is not dict or len(changes) > len(self._specs):
            raise RuntimeSettingsError("validation_error")
        for key, value in changes.items():
            spec = self._specs.get(key) if type(key) is str else None
            if spec is None:
                raise RuntimeSettingsError("validation_error")
            spec.validate(value)

    @staticmethod
    def _validate_combined(values):
        first, later = values.get("tts.first_chunk_chars"), values.get("tts.max_chunk_chars")
        if first is not None and later is not None and first > later:
            raise RuntimeSettingsError("validation_error")

    @contextmanager
    def _directory(self, *, create):
        # Open each component relative to a retained descriptor: no symlink traversal.
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        walked = Path("/")
        try:
            for part in self.path.parent.parts[1:]:
                walked /= part
                if create and walked.is_relative_to(self.allowed_root) and walked != self.allowed_root:
                    try:
                        os.mkdir(part, 0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise RuntimeSettingsError("settings_unavailable")
            yield descriptor
        finally:
            os.close(descriptor)

    @staticmethod
    def _private_regular(descriptor):
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise RuntimeSettingsError("settings_unavailable")
        return info

    def _load(self, directory):
        try:
            descriptor = os.open(self.path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            if self._had_file:
                raise RuntimeSettingsError("settings_unavailable") from None
            return
        try:
            if self._private_regular(descriptor).st_size > MAX_FILE_BYTES:
                raise RuntimeSettingsError("settings_unavailable")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                raw = source.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise RuntimeSettingsError("settings_unavailable")
            value = json.loads(raw, object_pairs_hook=_closed_object,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if (type(value) is not dict or set(value) != {"schema_version", "revision", "overrides"}
                    or type(value["schema_version"]) is not str or value["schema_version"] != SCHEMA_VERSION
                    or type(value["revision"]) is not str or not _REVISION.fullmatch(value["revision"])):
                raise RuntimeSettingsError("settings_unavailable")
            self._validate_changes(value["overrides"])
            self._validate_combined({**self._defaults, **value["overrides"]})
            self._revision, self._overrides, self._had_file = value["revision"], dict(value["overrides"]), True
            self._publish()
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise RuntimeSettingsError("settings_unavailable") from None
        finally:
            os.close(descriptor)

    def update(self, revision, changes, *, expected_etag=None):
        if type(revision) is not str or not _REVISION.fullmatch(revision):
            raise RuntimeSettingsError("revision_conflict")
        if expected_etag is not None and expected_etag != '"' + revision + '"':
            raise RuntimeSettingsError("revision_conflict")
        self._validate_changes(changes)
        with self._lock:
            try:
                with self._directory(create=True) as directory:
                    lockfd = os.open(".settings.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                                     0o600, dir_fd=directory)
                    try:
                        self._private_regular(lockfd)
                        deadline = time.monotonic() + 2.0
                        while True:
                            try:
                                fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                break
                            except BlockingIOError:
                                if time.monotonic() >= deadline:
                                    raise RuntimeSettingsError("settings_unavailable") from None
                                time.sleep(.01)
                        self._load(directory)
                        if revision != self._revision:
                            raise RuntimeSettingsError("revision_conflict")
                        combined = {**self._defaults, **self._overrides, **changes}
                        self._validate_combined(combined)
                        overrides = {key: value for key, value in combined.items() if value != self._defaults[key]}
                        if overrides == self._overrides:
                            return self.snapshot()
                        new_revision = secrets.token_hex(16)
                        encoded = json.dumps({"schema_version": SCHEMA_VERSION, "revision": new_revision,
                            "overrides": overrides}, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
                        if len(encoded) > MAX_FILE_BYTES:
                            raise RuntimeSettingsError("validation_error")
                        temporary = ".settings-" + secrets.token_hex(16) + ".tmp"
                        try:
                            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                         0o600, dir_fd=directory)
                            with os.fdopen(fd, "wb") as target:
                                target.write(encoded)
                                target.flush()
                                os.fsync(target.fileno())
                            os.replace(temporary, self.path.name, src_dir_fd=directory, dst_dir_fd=directory)
                            # Once replaced, any later fsync error is an uncertain durability result.
                            # Keep RAM aligned with the visible file, never claim the old revision.
                            self._revision, self._overrides, self._had_file = new_revision, overrides, True
                            self._publish()
                            os.fsync(directory)
                        finally:
                            try:
                                os.unlink(temporary, dir_fd=directory)
                            except FileNotFoundError:
                                pass
                        return self.snapshot()
                    finally:
                        os.close(lockfd)
            except RuntimeSettingsError:
                raise
            except OSError:
                raise RuntimeSettingsError("persistence_failed") from None
