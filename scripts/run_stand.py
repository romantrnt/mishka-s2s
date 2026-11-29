import copy
import logging
import os
import sys
import asyncio
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

class StandAccessLogRedactionFilter(logging.Filter):
    """Keep request method/status and exception class, never private targets/bodies."""

    _REQUEST_TARGET = re.compile(
        r'''((?:^|[\s"'])(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|CONNECT|TRACE|WebSocket)\s+)'''
        r'''(?:https?://|wss?://|/)\S+''', re.IGNORECASE)

    @classmethod
    def _redact_text(cls, value):
        if not isinstance(value, str):
            return value
        if value.startswith("/") or value.lower().startswith(("http://", "https://", "ws://", "wss://")):
            return "<redacted>"
        return cls._REQUEST_TARGET.sub(r"\1<redacted>", value)

    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = self._redact_text(record.msg)
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(self._redact_text(value) for value in args)
        elif isinstance(args, list):
            record.args = [self._redact_text(value) for value in args]
        elif isinstance(args, dict):
            record.args = {key: self._redact_text(value) for key, value in args.items()}
        if record.exc_info or record.exc_text:
            exception_class = type(record.exc_info[1]).__name__ if record.exc_info else "unknown"
            record.msg = f"{record.msg} exception_class={exception_class}"
            record.exc_info = record.exc_text = None
        record.stack_info = None
        return True

from app.foundation.runtime_env import (
    CANONICAL_PORT, _load_runtime_env, _parse_env_file, resolve_port,
)

_load_runtime_env()

from app.foundation.stand import create_stand_app


if __name__ == "__main__":
    import uvicorn

    from app.foundation.remote_access import build_browser_gateway
    from app.foundation.config import Settings
    from app.foundation.max_client_runtime import build_configured_app, MaxClientStartupError
    port = resolve_port()
    settings = Settings.from_env()
    try:
        application = build_configured_app(settings, create_stand_app)
    except MaxClientStartupError as error:
        print(f"MISHKA startup failed: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    if settings.max_client_source == "local_demo":
        print("MISHKA: local demo identity source; synthetic data, not production.", flush=True)
    host = os.getenv("MISHKA_HOST", "0.0.0.0")
    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config.setdefault("filters", {})["stand_access_redaction"] = {"()": StandAccessLogRedactionFilter}
    log_config["handlers"]["access"].setdefault("filters", []).append("stand_access_redaction")
    # Uvicorn's WebSocket handshake access lines are emitted through the
    # uvicorn.error logger, while HTTP access lines use uvicorn.access.
    log_config["handlers"]["default"].setdefault("filters", []).append("stand_access_redaction")
    try:
        gateway = build_browser_gateway(application, settings, port=port)
        uvicorn.run(
            gateway,
            host=host,
            port=port,
            log_level=os.getenv("MISHKA_LOG_LEVEL", "info"),
            log_config=log_config,
        )
    finally:
        if not application.state.stand._closed:
            asyncio.run(application.state.stand.aclose())
