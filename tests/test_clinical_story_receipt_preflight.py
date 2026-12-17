"""Synthetic receipts only: not valid production artifacts."""
import importlib.util
import json
from pathlib import Path
import time

from app.foundation.story_context import load_story_contracts

_source = Path(__file__).resolve().parents[1] / "deploy/clinical/story_receipt_preflight.py"
_spec = importlib.util.spec_from_file_location("story_release_preflight", _source)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def test_no_config_and_missing_file(tmp_path):
    assert check.assess({}, load_story_contracts) == "receipt_unconfigured"
    assert check.assess({"MISHKA_STORY_BACKEND_RECEIPT_PATH": str(tmp_path / "absent")},
                        load_story_contracts) == "receipt_missing"


def test_stock_static_contract_required_but_never_implies_ready(tmp_path):
    path = tmp_path / "synthetic-only.json"
    config = {"MISHKA_STORY_BACKEND_RECEIPT_PATH": str(path), "MISHKA_PROFILE": "clinical",
              "LLM_MODEL": "synthetic-generator", "VALIDATION_MODEL": "synthetic-validator"}
    def role(name, expiration):
        return dict(base_url="http://127.0.0.1:11434", model=name, model_digest="a"*64,
                    server_version="0.0.0", context_ceiling=8192, template_reserve=512,
                    expires_at=expiration, runner="llamacpp", tokenizer_contract="utf8_byte_budget_v1",
                    truncate_false_verified=True, shift_false_verified=True)
    def put(expires):
        path.write_text(json.dumps({
            "generator": role("synthetic-generator", expires),
            "validator": role("synthetic-validator", expires),
        }))
    put(time.time() - 120)
    assert check.assess(config, load_story_contracts) == "receipt_invalid_or_expired"
    put(time.time() + 120)
    assert check.assess(config, load_story_contracts) == "static_pass_runtime_unverified"
    assert check.assess(dict(config, VALIDATION_MODEL="different"), load_story_contracts) == "receipt_invalid_or_expired"
    assert check.assess(dict(config, VALIDATION_PROVIDER="mock"), load_story_contracts) == "story_provider_unsupported"
    link = tmp_path / "link"
    link.symlink_to(path)
    assert check.assess(dict(config, MISHKA_STORY_BACKEND_RECEIPT_PATH=str(link)),
                        load_story_contracts) == "receipt_invalid_or_expired"


def test_cli_never_emits_profile_paths_or_credentials(tmp_path):
    import contextlib
    import io
    profile = tmp_path / ".env"
    profile.write_text("MISHKA_STORY_BACKEND_RECEIPT_PATH=/fake/private-sentinel\n"
                       "STAND_ACCESS_TOKEN=token-sentinel\n")
    profile.chmod(0o600)
    output = io.StringIO()
    original_root = check.ROOT
    try:
        check.ROOT = tmp_path
        with contextlib.redirect_stdout(output):
            assert check.main() == 2
    finally:
        check.ROOT = original_root
    assert json.loads(output.getvalue()) == {"story_release_preflight": "receipt_missing"}


def test_blank_settings_match_runtime_defaults_without_masking_invalid_values(tmp_path):
    path = tmp_path / "synthetic-defaults.json"
    model = "qwen3:14b"
    role = dict(base_url="http://127.0.0.1:11434", model=model, model_digest="a"*64,
                server_version="0.0.0", context_ceiling=8192, template_reserve=512,
                expires_at=time.time() + 120, runner="llamacpp",
                tokenizer_contract="utf8_byte_budget_v1",
                truncate_false_verified=True, shift_false_verified=True)
    path.write_text(json.dumps({"generator": role, "validator": role}))
    config = {"MISHKA_STORY_BACKEND_RECEIPT_PATH": str(path), "MISHKA_PROFILE": "local_gpu"}
    expected = "static_pass_runtime_unverified"
    assert check.assess(config, load_story_contracts) == expected
    controls = {
        "LLM_PROVIDER": ("ollama", "vllm", "story_provider_unsupported"),
        "VALIDATION_PROVIDER": ("ollama", "mock", "story_provider_unsupported"),
        "OLLAMA_BASE_URL": ("http://127.0.0.1:11434", "http://127.0.0.1:11435", "receipt_invalid_or_expired"),
        "LLM_MODEL": (model, "different", "receipt_invalid_or_expired"),
        "VALIDATION_MODEL": (model, "different", "receipt_invalid_or_expired"),
    }
    for key, (default, invalid, reason) in controls.items():
        for setting in ("", "  \t ", " " + default + " "):
            assert check.assess(dict(config, **{key: setting}), load_story_contracts) == expected, key
        assert check.assess(dict(config, **{key: invalid}), load_story_contracts) == reason, key
    for profile in ("", " \t ", " MoCk "):
        assert check.assess(dict(config, MISHKA_PROFILE=profile), load_story_contracts) == "story_provider_unsupported"
