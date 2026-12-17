"""Opt-in static feature preflight. No network, devices, or model calls."""
import errno
import json
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parents[2]


def assess(values, load_contracts):
    # Match Settings._text. Scheduled boot strips inherited overrides
    # to these settings before loading the same checkout .env.
    def value(key, default):
        return values.get(key, "").strip() or default

    path = value("MISHKA_STORY_BACKEND_RECEIPT_PATH", "")
    if not path:
        return "receipt_unconfigured"
    if not os.path.isabs(path):
        return "receipt_invalid_or_expired"
    try:
        st = os.lstat(path)
    except OSError as exc:
        return "receipt_missing" if exc.errno == errno.ENOENT else "receipt_invalid_or_expired"
    if not stat.S_ISREG(st.st_mode) or st.st_size > 16384:
        return "receipt_invalid_or_expired"
    mock = value("MISHKA_PROFILE", "mock").lower() == "mock"
    if (value("LLM_PROVIDER", "ollama") != "ollama"
            or value("VALIDATION_PROVIDER", "mock" if mock else "ollama").lower() != "ollama"):
        return "story_provider_unsupported"
    contracts = load_contracts(
        path, base_url=value("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
        generator_model=value("LLM_MODEL", "qwen3:14b"),
        validator_model=value("VALIDATION_MODEL", "qwen3:14b"),
    )
    if set(contracts) != {"generator", "validator"}:
        return "receipt_invalid_or_expired"
    return "static_pass_runtime_unverified"


def main():
    try:
        sys.path.insert(0, str(ROOT))
        from app.foundation.runtime_env import _parse_env_file
        from app.foundation.story_context import load_story_contracts
        reason = assess(_parse_env_file(ROOT / ".env"), load_story_contracts)
    except Exception:
        # Exception text may contain deployment paths or settings.
        reason = "preflight_unavailable"
    print(json.dumps({"story_release_preflight": reason}))
    return 0 if reason == "static_pass_runtime_unverified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
