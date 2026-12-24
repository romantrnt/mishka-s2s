"""Since-boot HTTP failure counts. Labels never come from request content."""
from collections import Counter
import threading

_EXACT = {
    "/ready": "readiness", "/health": "health", "/stand/health": "health",
    "/stand/telemetry": "telemetry", "/stand/telemetry/events": "telemetry", "/stand/state": "state",
}
_PREFIX = (("/stand/diagnostics", "diagnostics"), ("/stand/operator", "operator"),
           ("/console", "console"))
_STATUS = {401, 403, 404, 405, 409, 422, 429, 500, 502, 503, 504}


def _family(path):
    if path in _EXACT:
        return _EXACT[path]
    for base, name in _PREFIX:
        if path == base or path.startswith(base + "/"):
            return name
    return "stand_other" if path.startswith("/stand/") else "other"


class HTTPFailures:
    def __init__(self):
        self._counts = Counter()
        self._lock = threading.Lock()

    def record(self, path, status):
        if not (400 <= status <= 599):
            return
        key = (_family(path), str(status) if status in _STATUS else f"{status // 100}xx")
        with self._lock:
            self._counts[key] += 1

    def snapshot(self):
        with self._lock:
            values = list(self._counts.items())
        result = {}
        for (area, status), count in values:
            result.setdefault(area, {})[status] = count
        return result


class CountHTTPFailures:
    def __init__(self, app, *, counts):
        self.app, self.counts = app, counts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def emit(message):
            nonlocal started
            if message["type"] == "http.response.start" and not started:
                started = True
                self.counts.record(scope["path"], message["status"])
            await send(message)

        try:
            await self.app(scope, receive, emit)
        except Exception:
            # Starlette's outer ServerErrorMiddleware emits 500 only if no response began.
            if not started:
                self.counts.record(scope["path"], 500)
            raise
