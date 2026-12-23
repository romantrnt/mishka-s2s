"""Explicit, read-only operator browser role; never an API credential."""
from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import html
from http.cookies import CookieError, SimpleCookie
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from urllib.parse import parse_qsl

from .console_editions import CLASSIC_VIEW_ASSETS

LOGIN = "/stand/operator-login"
LOGOUT = "/stand/operator-logout"
PAGE = "/console/operator"
COOKIE = "stand_operator_view"
ROLE = "operator_view"
READ_PATHS = frozenset({PAGE, "/console/cad-v9.css", "/console/operator.js", "/console/operator.css",
                        "/console/vendor/ibmplexsans-latin.woff2", "/console/vendor/ibmplexsans-cyrillic.woff2", "/console/clinic.css", "/console/clinic.js", "/console/mishka-brand.svg", "/console/paper.js", "/console/console.css", "/console/mishka-brand-banner.png", "/stand/operator", "/console/edition.js", "/console/edition.css", "/console/legacy-i18n.js"}) | CLASSIC_VIEW_ASSETS
_FORWARDING = frozenset({b"forwarded", b"x-real-ip", b"x-forwarded-for",
                         b"x-forwarded-host", b"x-forwarded-proto", b"x-forwarded-port",
                         b"x-forwarded-prefix"})
_TTL = 1800
_ATTEMPTS = 5
_WINDOW = 60.
_MAX_SESSIONS = 8


def _digest(password: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(password, salt=salt, n=32768, r=8, p=1, dklen=32,
                          maxmem=64 * 1024 * 1024)


def make_verifier(username: str, password: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", username) or username.casefold() == "mishka":
        raise ValueError("invalid_operator_view_username")
    raw = password.encode("utf-8")
    if len(password) < 12 or len(raw) > 512:
        raise ValueError("invalid_operator_view_password_length")
    salt = secrets.token_bytes(16)
    return {"version": 1, "username": username, "salt_hex": salt.hex(),
            "digest_hex": _digest(raw, salt).hex()}


def load_verifier(filename: str) -> dict:
    path = Path(filename)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("invalid_operator_view_file")
    # A link/FIFO/shared file must not leak hashes or stall startup. Load once.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or not 0 < info.st_size <= 2048):
            raise ValueError("invalid_operator_view_file")
        raw = source.read(2049)
    item = json.loads(raw)
    if (not isinstance(item, dict)
            or set(item) != {"version", "username", "salt_hex", "digest_hex"}
            or type(item["version"]) is not int or item["version"] != 1
            or not all(isinstance(item[k], str) for k in ("username", "salt_hex", "digest_hex"))
            or not re.fullmatch(r"[A-Za-z0-9_.-]{3,64}", item["username"])
            or item["username"].casefold() == "mishka"
            or not re.fullmatch(r"[a-f0-9]{32}", item["salt_hex"])
            or not re.fullmatch(r"[a-f0-9]{64}", item["digest_hex"])):
        raise ValueError("invalid_operator_view_file")
    return item


def _loopback(peer):
    if not isinstance(peer, (tuple, list)) or len(peer) < 2:
        return False
    try:
        return ipaddress.ip_address(peer[0]).is_loopback
    except (TypeError, ValueError):
        return False


def _single(headers, name):
    values = [v for k, v in headers if k.lower() == name]
    return values[0] if len(values) == 1 else None


def _local_origin(scope, headers, allowed_origins, normalizer):
    if (not _loopback(scope.get("client")) or not _loopback(scope.get("server"))
            or any(k.lower() in _FORWARDING or k.lower().startswith(b"x-forwarded-") for k, _ in headers)):
        return None
    host = _single(headers, b"host")
    scheme = scope.get("scheme")
    if host is None or scheme not in {"http", "https"}:
        return None
    try:
        origin = normalizer(scheme + "://" + host.decode("ascii"))
        port = scope["server"][1]
        if origin in allowed_origins and origin in {
            normalizer(f"{scheme}://{address}:{port}")
            for address in ("localhost", "127.0.0.1", "[::1]")
        }:
            return origin
    except (UnicodeError, ValueError):
        return None
    return None


def _sid(headers):
    try:
        value = b"; ".join(v for k, v in headers if k.lower() == b"cookie")
        raw = value.decode("latin-1")
        if len(raw) > 8192 or sum(p.strip().split("=", 1)[0] == COOKIE for p in raw.split(";")) != 1:
            return None
        cookies = SimpleCookie(raw)
        sid = cookies.get(COOKIE)
        return sid.value if sid is not None and re.fullmatch(r"[A-Za-z0-9_-]{43}", sid.value) else None
    except (CookieError, ValueError):
        return None


class OperatorView:
    def __init__(self, verifier):
        self._username = verifier["username"].encode()
        self._salt = bytes.fromhex(verifier["salt_hex"])
        self._digest = bytes.fromhex(verifier["digest_hex"])
        self._sessions = {}
        self._attempts = deque()
        self._verifying = False
        self._clock = time.monotonic

    async def _reply(self, send, status, body=b"", *, media=b"text/plain; charset=utf-8", extra=()):
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", media), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"), (b"referrer-policy", b"same-origin"), *extra]})
        await send({"type": "http.response.body", "body": body})

    async def _form(self, send, template, status=200, error="", *, head=False):
        page = template.replace('action="/stand/login"', f'action="{LOGIN}"').replace(
            "__RETURN_TO__", PAGE).replace("__ERROR__",
            f'<p role="alert">{html.escape(error)}</p>' if error else "")
        page = page.replace("Телефон Мишки — вход", "Оператор Мишки — вход (просмотр)").replace(
            "<h1>Телефон Мишки</h1>", "<h1>Оператор Мишки · просмотр</h1>")
        await self._reply(send, status, b"" if head else page.encode(),
                          media=b"text/html; charset=utf-8")

    def _cookie(self, scheme, sid):
        secure = "; Secure" if scheme == "https" else ""
        return (f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Strict; "
                f"Max-Age={_TTL if sid else 0}{secure}").encode()

    async def _create_login(self, scope, receive, send, template, headers, origin):
        if _single(headers, b"content-type") not in {
                b"application/x-www-form-urlencoded", b"application/x-www-form-urlencoded; charset=UTF-8"}:
            await self._reply(send, 415)
            return
        raw = bytearray()
        try:
            async with asyncio.timeout(4):
                while True:
                    msg = await receive()
                    if msg["type"] != "http.request":
                        return
                    raw.extend(msg.get("body", b""))
                    if len(raw) > 4096:
                        await self._reply(send, 413)
                        return
                    if not msg.get("more_body", False):
                        break
            pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=3,
                              encoding="utf-8", errors="strict")
            fields = dict(pairs)
            if len(fields) != len(pairs) or not {"username", "password"} <= set(fields) or (
                    set(fields) - {"username", "password", "return_to"}):
                raise ValueError
            username = fields["username"].encode()
            password = fields["password"].encode()
            if len(username) > 64 or len(password) > 512:
                raise ValueError
        except (UnicodeError, ValueError, TimeoutError):
            await self._reply(send, 400)
            return
        now = self._clock()
        while self._attempts and self._attempts[0] <= now - _WINDOW:
            self._attempts.popleft()
        if self._verifying or len(self._attempts) >= _ATTEMPTS:
            await self._reply(send, 429, extra=((b"retry-after", b"60"),))
            return
        self._attempts.append(now)
        self._verifying = True
        # A disconnected client cannot release the CPU slot until native KDF finishes.
        task = asyncio.create_task(asyncio.to_thread(_digest, password, self._salt))
        def _finished(job):
            self._verifying = False
            if not job.cancelled():
                job.exception()
        task.add_done_callback(_finished)
        actual = await asyncio.shield(task)
        if not (secrets.compare_digest(username, self._username)
                & secrets.compare_digest(actual, self._digest)):
            await self._form(send, template, 401, "Неверный логин или пароль.")
            return
        self._attempts.clear()
        now = self._clock()
        self._sessions = {sid: record for sid, record in self._sessions.items() if record[0] > now}
        self._sessions.pop(_sid(headers), None)
        while len(self._sessions) >= _MAX_SESSIONS:
            self._sessions.pop(next(iter(self._sessions)))
        sid = secrets.token_urlsafe(32)
        self._sessions[sid] = (now + _TTL, origin)
        await self._reply(send, 303, extra=((b"location", PAGE.encode()),
                                          (b"set-cookie", self._cookie(scope["scheme"], sid))))

    async def route(self, scope, receive, send, *, app, origins, normalizer, template, no_full_auth):
        """Return True only when viewer routing handled this HTTP request."""
        if scope["type"] != "http":
            return False
        headers = scope.get("headers", [])
        path, method = scope.get("path"), scope.get("method", "GET")
        if path not in READ_PATHS and path not in {LOGIN, LOGOUT}:
            return False
        origin = _local_origin(scope, headers, origins, normalizer)
        if path in {LOGIN, LOGOUT}:
            if origin is None or scope.get("query_string"):
                await self._reply(send, 403)
            elif method in {"GET", "HEAD"} and path == LOGIN:
                await self._form(send, template, head=method == "HEAD")
            elif method != "POST":
                await self._reply(send, 405, extra=((b"allow", b"POST"),))
            elif _single(headers, b"origin") != origin.encode():
                await self._reply(send, 403)
            elif path == LOGOUT:
                self._sessions.pop(_sid(headers), None)
                await self._reply(send, 303, extra=((b"location", LOGIN.encode()),
                    (b"set-cookie", self._cookie(scope["scheme"], ""))))
            else:
                await self._create_login(scope, receive, send, template, headers, origin)
            return True
        if not (no_full_auth and origin and method in {"GET", "HEAD"}):
            return False
        # Do not use the viewer as a fallback when an explicit admin credential failed.
        if any(k.lower() in {b"authorization", b"x-stand-token"} for k, _ in headers):
            return False
        sid = _sid(headers)
        record = self._sessions.get(sid)
        if record is None or record[0] <= self._clock() or record[1] != origin:
            if record is not None and record[0] <= self._clock():
                self._sessions.pop(sid, None)
            if path == PAGE and any(k.lower() == b"accept" and b"text/html" in v.lower() for k, v in headers):
                await self._form(send, template, head=method == "HEAD")
                return True
            return False
        internal = dict(scope)
        internal["headers"] = [(k, v) for k, v in headers if k.lower() not in
                               {b"cookie", b"authorization", b"x-stand-token"}]
        internal["state"] = dict(scope.get("state") or {}, operator_auth_mode=ROLE,
                                 operator_origin_verified=False)

        async def private_send(message):
            if message["type"] == "http.response.start":
                # A native form POST must retain its Origin for strict logout.
                # Static resources and the JSON poller never need a referrer.
                policy = b"same-origin" if path == PAGE else b"no-referrer"
                message = dict(message)
                message["headers"] = [(k, v) for k, v in message.get("headers", [])
                                      if k.lower() not in {b"set-cookie", b"cache-control", b"referrer-policy"}]
                message["headers"].extend([(b"cache-control", b"no-store"), (b"referrer-policy", policy)])
            await send(message)
        await app(internal, receive, private_send)
        return True


def public_view_snapshot(value):
    """Status only; operator statements, journals, cursors and logs are not viewer data."""
    from .operator_monitor import LIGHT_CHECKS, RUNTIME_STATES, STATUSES, STATE_NAMES
    source = value.get("health") or {}
    def bounded(item, choices):
        return item if isinstance(item, str) and item in choices else "unknown"
    health = {k: bounded(source.get(k), STATUSES) for k in ("audio", "hid", "lighting")}
    check = bounded(source.get("lighting_check"), LIGHT_CHECKS)
    if health["lighting"] == "unavailable" and check != "unknown":
        health["lighting_check"] = check
    health["runtime"] = bounded(source.get("runtime"), RUNTIME_STATES)
    health["handset"] = bounded(source.get("handset"), {"up", "down"})
    health["hardware_mode"] = bounded(source.get("hardware_mode"), {"physical", "simulator"})
    health["pickup_hint"] = bounded(source.get("pickup_hint"), {"reseat_handset"})
    for key in ("phone_connected", "audio_input_ready", "audio_output_ready"):
        health[key] = source[key] if type(source.get(key)) is bool else None
    lit = source.get("lit_channels")
    health["lit_channels"] = lit if type(lit) is int and 0 <= lit <= 18 else None
    def alert(item, kinds):
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or item["kind"] not in kinds:
            return None
        episode = item.get("episode")
        return {"kind": item["kind"], "episode": episode if type(episode) is int and 0 <= episode < 2**53 else None}
    urgent = {"help_requested", "urgent_safety"}
    notice = {"child_complaint", "ambiguous_distress", "help_shared"}
    mode = value.get("mode")
    when = value.get("sampled_at")
    return {"health": health,
            "mode": bounded(mode, STATE_NAMES),
            "sampled_at": when if type(when) in (int, float) and 0 < when < 1e12 else None,
            "alert": alert(value.get("alert"), urgent | {"help_button", "help_voice"}),
            "alerts": [a for item in (value.get("alerts") or [])[:32] if (a := alert(item, urgent))],
            "non_critical_alert": alert(value.get("non_critical_alert"), notice),
            "items": [], "stream": "operator-view", "cursor": 0, "gap": False,
            "transcripts_enabled": False, "storage": "view_only_status"}
