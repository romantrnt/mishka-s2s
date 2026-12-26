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

# Match existing source files exactly; arbitrary traceback filenames are private.
_PROJECT_SOURCE_FILES = {
    str(path): path.name
    for directory in (PROJECT_ROOT / "app", PROJECT_ROOT / "scripts")
    for path in directory.rglob("*.py") if path.is_file() and not path.is_symlink()
}

class StandAccessLogRedactionFilter(logging.Filter):
    """Keep status/classes and bounded source sites, never private targets/bodies."""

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

    @staticmethod
    def _exception_diagnostics(exc_info):
        error = exc_info[1] if exc_info else None
        summary = f"exception_class={type(error).__name__ if error is not None else 'unknown'}"
        sites, causes, seen = [], [], set()
        for depth in range(3):
            if error is None or id(error) in seen:
                break
            seen.add(id(error))
            if depth:
                causes.append(type(error).__name__)
            trace = exc_info[2] if depth == 0 else error.__traceback__
            while trace is not None:
                source = _PROJECT_SOURCE_FILES.get(trace.tb_frame.f_code.co_filename)
                if source is not None:
                    sites = (sites + [f"{source}:{trace.tb_lineno}"])[-2:]
                trace = trace.tb_next
            nested = error.__cause__
            if nested is None and isinstance(error, BaseExceptionGroup):
                nested = error.exceptions[0]
            if nested is None and not error.__suppress_context__:
                nested = error.__context__
            error = nested
        if sites:
            summary += f" exception_sites={','.join(sites)}"
        if causes:
            summary += f" cause_classes={','.join(causes)}"
        return summary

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
            record.msg = f"{record.msg} {self._exception_diagnostics(record.exc_info)}"
            record.exc_info = record.exc_text = None
        record.stack_info = None
        return True

from app.foundation.runtime_env import (
    CANONICAL_PORT, _load_runtime_env, _parse_env_file, resolve_port,
)

_load_runtime_env()
# Pin the venue for both console and simulator, including legacy getenv consumers.
# Session policy and identity are validated separately by Settings.
os.environ["MISHKA_VENUE_CONTEXT"] = "clinical"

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
    log_config.setdefault("loggers", {})["mishka"] = {
        "handlers": ["default"],
        "level": os.getenv("MISHKA_LOG_LEVEL", "INFO").upper(),
        "propagate": False,
    }
    owned_bench_runner = False
    try:
        gateway = build_browser_gateway(application, settings, port=port)
        stand = application.state.stand
        # Only the existing exact launcher plus explicit bench physical policy.
        # No new native control task or WSL client. Same verified parent waits for explicit terminal child.
        from app.foundation.audio_boot_supervisor import parent_qualified
        if (getattr(stand, "_bench_admission_required", False)
                and getattr(stand, "_usb", None) is not None
                and getattr(stand, "_guardian", None) is None
                and os.getenv("MISHKA_ENV_FILE") == str(PROJECT_ROOT / ".env")
                and Path.cwd().resolve() == PROJECT_ROOT and parent_qualified(PROJECT_ROOT)):
            from app.foundation.audio_terminal_restart import AudioTerminalRestart, Journal, run_server
            server = uvicorn.Server(uvicorn.Config(
                gateway, host=host, port=port,
                log_level=os.getenv("MISHKA_LOG_LEVEL", "info"), log_config=log_config,
            ))
            def request_audio_exit():
                server.should_exit = True
                return True
            stand._audio_terminal_restart = AudioTerminalRestart(
                Journal(PROJECT_ROOT / "runtime"), request_audio_exit,
            )
            owned_bench_runner = True
            raise SystemExit(run_server(server, stand, stand._audio_terminal_restart))
        uvicorn.run(
            gateway,
            host=host,
            port=port,
            log_level=os.getenv("MISHKA_LOG_LEVEL", "info"),
            log_config=log_config,
        )
    finally:
        if not owned_bench_runner and not application.state.stand._closed:
            asyncio.run(application.state.stand.aclose())
