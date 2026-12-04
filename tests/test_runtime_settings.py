"""Pure settings transactions: no providers, hardware, or environment mutation."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import stat
import threading
import pytest
from app.foundation.config import Settings
from app.foundation.runtime_settings import MAX_FILE_BYTES, RuntimeSettingsError, RuntimeSettingsStore, parameter_specs


def store(tmp_path, **kwargs):
    return RuntimeSettingsStore(tmp_path / "operator-settings" / "settings.json", allowed_root=tmp_path, **kwargs)


def test_defaults_projection_and_injected_values(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_TEMPERATURE", "1.9")
    value = store(tmp_path, specs=parameter_specs(Settings(llm_temperature=.3), runtime_values={"audio.microphone_gain": 2.5}))
    assert value.values()["llm.temperature"] == .3
    assert value.values()["audio.microphone_gain"] == 2.5
    assert len(value.values()) == 18
    assert not value.path.exists()
    snapshot = value.snapshot({"llm.temperature": .2, "audio.microphone_gain": 2.5})
    rows = {r["key"]: r for r in snapshot["parameters"]}
    assert snapshot["schema_version"] == "1"
    assert rows["llm.temperature"]["status"] == "pending_next_action"
    assert rows["audio.microphone_gain"]["status"] == "applied"
    assert rows["lighting.menu_wave_stage_ms"]["applied_value"] is None
    assert rows["voice.pitch"]["status"] == "unsupported"
    with pytest.raises(TypeError): value.values()["llm.temperature"] = .9
    assert os.environ["LLM_TEMPERATURE"] == "1.9"
    assert not any(word in json.dumps(snapshot) for word in ("stand_access_token", "manifest", "reference_sha256"))


def test_preserves_accepted_legacy_default_outside_preferred_range(tmp_path):
    value = store(tmp_path, specs=parameter_specs(Settings(llm_temperature=1.5), microphone_gain=4.))
    rows = {r["key"]: r for r in value.snapshot()["parameters"]}
    assert rows["audio.microphone_gain"]["default"] == 4.
    assert rows["audio.microphone_gain"]["max"] == 4.
    assert rows["llm.temperature"]["default"] == 1.5


def test_save_reload_reset_and_noop(tmp_path):
    value = store(tmp_path); old = value.revision
    saved = value.update(old, {"lighting.menu_wave_stage_ms": 200}, expected_etag='"'+old+'"')
    assert saved["revision"] != old
    assert stat.S_IMODE(value.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(value.path.stat().st_mode) == 0o600
    reloaded = store(tmp_path)
    assert reloaded.revision == value.revision
    assert reloaded.values()["lighting.menu_wave_stage_ms"] == 200
    assert reloaded.update(reloaded.revision, {})["revision"] == saved["revision"]
    reloaded.update(reloaded.revision, {"lighting.menu_wave_stage_ms": 120})
    assert json.loads(value.path.read_text())["overrides"] == {}
    with pytest.raises(RuntimeSettingsError, match="revision_conflict"):
        value.update(saved["revision"], {"lighting.menu_wave_stage_ms": 240})


@pytest.mark.parametrize("changes", [{"unknown":1},{"voice.pitch":1},{"lighting.menu_wave_stage_ms":True},
    {"lighting.menu_wave_stage_ms":120.0},{"lighting.menu_wave_stage_ms":0},{"lighting.menu_wave_stage_ms":10**400},
    {"llm.temperature":float("nan")},{"llm.temperature":float("inf")},{"llm.temperature":".2"},
    {"tts.first_chunk_chars":300},[],None])
def test_invalid_transaction_never_partly_writes(tmp_path, changes):
    value = store(tmp_path); revision = value.revision
    with pytest.raises(RuntimeSettingsError, match="validation_error"): value.update(revision, changes)
    assert value.revision == revision and not value.path.exists()


def test_pair_constraint_and_etag(tmp_path):
    value = store(tmp_path)
    with pytest.raises(RuntimeSettingsError, match="revision_conflict"):
        value.update(value.revision, {"tts.max_chunk_chars":320}, expected_etag='"wrong"')
    value.update(value.revision, {"tts.first_chunk_chars":300,"tts.max_chunk_chars":320})
    assert value.values()["tts.first_chunk_chars"] == 300


def test_concurrent_cas_one_writer_wins(tmp_path):
    first = store(tmp_path); first.update(first.revision, {"lighting.menu_wave_stage_ms":140})
    second = store(tmp_path); revision = first.revision; barrier = threading.Barrier(2)
    def write(value, stage):
        barrier.wait()
        try: return value.update(revision, {"lighting.menu_wave_stage_ms":stage})["revision"]
        except RuntimeSettingsError as exc: return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, first, 180),pool.submit(write, second, 200)]
        results = [f.result(timeout=3) for f in futures]
    assert results.count("revision_conflict") == 1
    assert store(tmp_path).values()["lighting.menu_wave_stage_ms"] in {180,200}


@pytest.mark.parametrize("kind", ["schema","unknown","duplicate","oversize","json","nan","mode","fifo"])
def test_invalid_storage_fails_closed(tmp_path, kind):
    value = store(tmp_path); value.update(value.revision, {"lighting.menu_wave_stage_ms":200})
    original = value.path.read_text()
    if kind == "schema":
        data=json.loads(original);data["schema_version"]="2";value.path.write_text(json.dumps(data))
    elif kind == "unknown":
        data=json.loads(original);data["overrides"]["patient_name"]="private";value.path.write_text(json.dumps(data))
    elif kind == "duplicate": value.path.write_text(original[:-1]+',"schema_version":"1"}')
    elif kind == "oversize": value.path.write_bytes(b" "*(MAX_FILE_BYTES+1))
    elif kind == "json": value.path.write_text("{")
    elif kind == "nan": value.path.write_text(original.replace("200","NaN"))
    elif kind == "mode": value.path.chmod(0o644)
    else: value.path.unlink();os.mkfifo(value.path,0o600)
    with pytest.raises(RuntimeSettingsError, match="settings_unavailable"): store(tmp_path)


def test_symlinks_and_insecure_parent_rejected(tmp_path):
    private=tmp_path/"private";private.mkdir(mode=0o700)
    folder=tmp_path/"operator-settings";folder.symlink_to(private,target_is_directory=True)
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"): store(tmp_path)
    folder.unlink();folder.mkdir(mode=0o700)
    target=private/"other";target.write_text("keep");target.chmod(0o600)
    (folder/"settings.json").symlink_to(target)
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"): store(tmp_path)
    (folder/"settings.json").unlink();value=store(tmp_path)
    (folder/".settings.lock").symlink_to(target)
    with pytest.raises(RuntimeSettingsError,match="persistence_failed"):
        value.update(value.revision,{"llm.temperature":.4})
    assert target.read_text()=="keep"
    (folder/".settings.lock").unlink();folder.chmod(0o755)
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"): store(tmp_path)


def test_replace_failure_preserves_old_state(tmp_path, monkeypatch):
    value=store(tmp_path);value.update(value.revision,{"llm.temperature":.4})
    previous,revision=value.path.read_bytes(),value.revision
    def fail(*args,**kwargs): raise OSError("private detail must not escape")
    monkeypatch.setattr(os,"replace",fail)
    with pytest.raises(RuntimeSettingsError,match="^persistence_failed$"): value.update(revision,{"llm.temperature":.5})
    assert value.revision==revision and value.path.read_bytes()==previous
    assert not list(value.path.parent.glob("*.tmp"))


def test_directory_fsync_uncertain_commit_keeps_visible_revision(tmp_path, monkeypatch):
    value=store(tmp_path);original=os.fsync
    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode): raise OSError("fsync failed")
        return original(fd)
    monkeypatch.setattr(os,"fsync",fail_directory);old=value.revision
    with pytest.raises(RuntimeSettingsError,match="persistence_failed"): value.update(old,{"llm.temperature":.4})
    assert value.revision!=old and store(tmp_path).revision==value.revision
    assert value.values()["llm.temperature"]==.4


def test_external_deletion_not_overwritten(tmp_path):
    value=store(tmp_path);value.update(value.revision,{"llm.temperature":.4});value.path.unlink()
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"): value.update(value.revision,{"llm.temperature":.5})
    assert not value.path.exists()


def test_path_cannot_escape_root(tmp_path):
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"):
        RuntimeSettingsStore(tmp_path/".."/"elsewhere"/"settings.json",allowed_root=tmp_path)


def test_busy_storage_lock_is_bounded_and_never_writes(tmp_path, monkeypatch):
    import app.foundation.runtime_settings as module
    value=store(tmp_path);ticks=iter((0.,3.))
    monkeypatch.setattr(module.time,"monotonic",lambda:next(ticks))
    def blocked(*args): raise BlockingIOError()
    monkeypatch.setattr(module.fcntl,"flock",blocked)
    with pytest.raises(RuntimeSettingsError,match="settings_unavailable"):
        value.update(value.revision,{"llm.temperature":.4})
    assert not value.path.exists()
