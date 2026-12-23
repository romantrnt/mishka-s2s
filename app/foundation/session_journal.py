"""Private opt-in visit events: disabled, RAM only, or RAM plus secure JSONL."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading


_ERRORS = {
    "file_unavailable": "Файл журнала недоступен. Несохранённые события остаются только в памяти.",
    "overflow": "Журнал заполнен. Новые события больше не сохраняются.",
    "invalid_event": "Не удалось добавить событие журнала: неверный формат.",
    "invalid_visit": "Не удалось определить активный визит журнала.",
    "closed": "Журнал завершён.",
}
_FIELDS = {
    "input": {"source", "text", "button_id", "edge", "handset", "recognized", "confidence"},
    "decision": {"accepted", "action", "reason", "code", "from_mode", "to_mode"},
    "output": {"source", "text", "response_id", "state"},
    "playback": {"state", "response_id", "duration_ms"},
    "lifecycle": {"state"},
    "error": {"code", "stage", "reaction"},
    "game": {"phase", "game_id", "game_name", "round", "question", "answer", "hint", "text", "result"},
}
_REQUIRED = {"input": {"source"}, "decision": {"accepted"}, "output": {"source"},
             "playback": {"state"}, "lifecycle": {"state"}, "error": {"code"}, "game": {"phase", "game_id"}}
_ENUMS = {
    ("input", "source"): {"voice", "text", "button", "handset"},
    ("input", "edge"): {"pressed", "released", "hold"},
    ("input", "handset"): {"up", "down"},
    ("output", "source"): {"recorded", "generated", "authored", "dialogue", "operator"},
    ("output", "state"): {"planned", "queued", "dispatch_started", "started", "completed", "cancelled", "failed"},
    ("playback", "state"): {"queued", "dispatch_started", "started", "completed", "failed", "cancelled"},
    ("lifecycle", "state"): {"started", "ended", "reset"},
    ("game", "phase"): {"started", "question", "answer", "result", "hint", "round", "completed", "cancelled"},
    ("game", "result"): {"correct", "incorrect", "accepted", "rejected", "unknown", "skipped"},
}
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


class SessionJournal:
    MAX_ACTIVE_VISITS = 32
    MAX_EVENTS = 2048
    MAX_TEXT_CHARS = 16000
    MAX_VISIT_CHARS = 1_000_000

    def __init__(self, *, root: Path, mode: str = "off"):
        if type(mode) is not str or mode not in {"off", "session", "file"}:
            raise ValueError("invalid_session_journal_mode")
        self.mode = mode
        self._root = Path(root) if mode == "file" else None
        self._key = secrets.token_bytes(32) if mode == "file" else None
        self._sessions: dict[str, dict] = {}
        self._last_error = None
        self._directory_fd = None
        self._closed = False
        self._lock = threading.RLock()

    def _session_key(self, visit_id):
        if type(visit_id) is not str or not visit_id or len(visit_id) > 512:
            return None
        try:
            raw = visit_id.encode("utf-8")
        except UnicodeError:
            return None
        return hmac.new(self._key, raw, hashlib.sha256).hexdigest() if self.mode == "file" else visit_id

    def _valid_event(self, event):
        if type(event) is not dict or type(event.get("kind")) is not str:
            return False
        kind = event["kind"]
        if kind not in _FIELDS or not _REQUIRED[kind] <= event.keys() or not event.keys() <= _FIELDS[kind] | {"kind", "label", "at"}:
            return False
        for key, value in event.items():
            if key == "kind":
                continue
            if key == "at":
                if type(value) is not str or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", value) is None:
                    return False
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    return False
            elif (kind, key) in _ENUMS:
                if type(value) is not str or value not in _ENUMS[kind, key]:
                    return False
            elif key in {"text", "question", "answer", "hint", "label", "game_name"}:
                maximum = 256 if key in {"label", "game_name"} else self.MAX_TEXT_CHARS
                if type(value) is not str or not value.strip() or len(value) > maximum:
                    return False
            elif key in {"accepted", "recognized"}:
                if type(value) is not bool:
                    return False
            elif key == "confidence":
                if type(value) not in {int, float} or not 0 <= value <= 1 or not math.isfinite(value):
                    return False
            elif key in {"button_id", "duration_ms", "round"}:
                low, high = (1, 7) if key == "button_id" else (0, 3_600_000)
                if type(value) is not int or not low <= value <= high:
                    return False
            elif type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
                return False
        if kind == "input":
            source = event["source"]
            if source == "voice" and ("recognized" not in event or (event["recognized"] and "text" not in event)):
                return False
            if source == "voice" and not event["recognized"] and "text" in event:
                return False
            if source == "text" and "text" not in event:
                return False
            if source == "button" and "button_id" not in event:
                return False
            if source == "handset" and "handset" not in event:
                return False
        try:
            json.dumps(event, ensure_ascii=False).encode("utf-8")
        except (ValueError, UnicodeError):
            return False
        return True

    def _directory(self):
        if self._directory_fd is not None:
            return self._directory_fd
        # Walk directory descriptors so no parent or final symlink is followed.
        parts = Path(os.path.abspath(self._root)).parts
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        descriptor = os.open(parts[0], flags)
        try:
            for part in parts[1:]:
                try:
                    next_descriptor = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass  # Re-open with O_NOFOLLOW after a concurrent creator.
                    next_descriptor = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = next_descriptor
            info = os.fstat(descriptor)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise PermissionError("journal_directory_not_private")
            self._directory_fd = descriptor
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    @staticmethod
    def _write(descriptor, payload):
        pending = memoryview(payload)
        while pending:
            written = os.write(descriptor, pending)
            if written <= 0:
                raise OSError("journal_write_incomplete")
            pending = pending[written:]
        os.fsync(descriptor)

    def _persist(self, key, session):
        if session["poisoned"]:
            session["error"] = "file_unavailable"
            return False
        directory = None
        created = False
        filename = key + ".jsonl"
        try:
            directory = self._directory()
            flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            flags |= os.O_APPEND if session["saved"] else os.O_CREAT | os.O_EXCL
            descriptor = os.open(filename, flags, 0o600, dir_fd=directory)
            created = not session["saved"]
            try:
                info = os.fstat(descriptor)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    raise PermissionError("journal_file_not_private")
                if session["saved"] and (session["file_identity"] != (info.st_dev, info.st_ino)
                        or session["file_size"] != info.st_size):
                    raise PermissionError("journal_file_changed")
                payload = "".join(json.dumps(event, ensure_ascii=False) + "\n"
                                  for event in session["events"][session["saved"]:]).encode("utf-8")
                try:
                    self._write(descriptor, payload)
                except OSError:
                    try:
                        os.ftruncate(descriptor, info.st_size)
                    except OSError:
                        session["poisoned"] = True
                    raise
                session["file_identity"] = (info.st_dev, info.st_ino)
                session["file_size"] = info.st_size + len(payload)
            finally:
                os.close(descriptor)
            session["saved"] = len(session["events"])
            session["error"] = None
            return True
        except (OSError, ValueError, UnicodeError):
            if created:
                try:
                    os.unlink(filename, dir_fd=directory)
                except OSError:
                    session["poisoned"] = True
            session["error"] = "file_unavailable"
            return False

    def append_event(self, visit_id: str, event: dict) -> bool:
        if self.mode == "off" or self._closed:
            return False
        with self._lock:
            if self._closed:
                return False
            key = self._session_key(visit_id)
            if key is None:
                return False
            session = self._sessions.get(key)
            if not self._valid_event(event):
                if session is not None:
                    session["error"] = "invalid_event"
                self._last_error = (key, "invalid_event")
                return False
            if session is None:
                if event["kind"] != "lifecycle" or event["state"] != "started":
                    self._last_error = (key, "invalid_visit")
                    return False
                if len(self._sessions) >= self.MAX_ACTIVE_VISITS:
                    self._last_error = (key, "overflow")
                    return False
                session = self._sessions[key] = {"events": [], "characters": 0, "saved": 0,
                                                 "poisoned": False, "error": None}
            characters = sum(len(value) for value in event.values() if type(value) is str)
            if len(session["events"]) >= self.MAX_EVENTS or session["characters"] + characters > self.MAX_VISIT_CHARS:
                session["error"] = "overflow"
                return False
            record = {**event, "sequence": len(session["events"]) + 1,
                      "at": event.get("at", datetime.now(timezone.utc).isoformat(timespec="milliseconds"))}
            session["events"].append(record)
            session["characters"] += characters
            session["error"] = None
            self._last_error = None
            return self._persist(key, session) if self.mode == "file" else True

    def snapshot(self, visit_id: str) -> dict:
        with self._lock:
            result = {"mode": self.mode, "events": [], "error": None, "unsaved": False}
            if self.mode == "off":
                return result
            if self._closed:
                result["error"] = {"code": "closed", "message": _ERRORS["closed"]}
                return result
            key = self._session_key(visit_id)
            session = self._sessions.get(key)
            code = "closed" if self._closed else ("invalid_visit" if key is None else None)
            if session is not None:
                result["events"] = [dict(event) for event in session["events"]]
                result["unsaved"] = self.mode == "file" and session["saved"] != len(session["events"])
                code = session["error"] or code
            elif self._last_error is not None and self._last_error[0] == key:
                code = self._last_error[1]
            if code is not None:
                result["error"] = {"code": code, "message": _ERRORS[code]}
            return result

    def finish(self, visit_id: str) -> bool:
        if self.mode == "off" or self._closed:
            return False
        with self._lock:
            if self._closed:
                return False
            key = self._session_key(visit_id)
            if key is None:
                return False
            session = self._sessions.pop(key, None)
            if self._last_error is not None and self._last_error[0] == key:
                self._last_error = None
            return session is None or self.mode != "file" or session["saved"] == len(session["events"])

    def append_turn(self, visit_id: str, role: str, text: str) -> bool:
        """Legacy call shape only; the mode and active visit still govern recording."""
        if role == "user":
            return self.append_event(visit_id, {"kind": "input", "source": "text", "text": text})
        if role == "assistant":
            return self.append_event(visit_id, {"kind": "output", "source": "dialogue", "text": text})
        return False

    def close(self) -> bool:
        if self.mode == "off" or self._closed:
            return False
        with self._lock:
            if self._closed:
                return False
            success = self.mode != "file" or all(s["saved"] == len(s["events"]) for s in self._sessions.values())
            self._sessions.clear()
            self._last_error = None
            self._closed = True
            if self._directory_fd is not None:
                try:
                    os.close(self._directory_fd)
                except OSError:
                    success = False
                self._directory_fd = None
            self._key = None
            return success
