"""Synthetic visit events and isolated storage; never a production journal root."""
import concurrent.futures
import json
import os
import re
import stat
import threading

import pytest

from app.foundation import session_journal as module
from app.foundation.session_journal import SessionJournal


VISIT = "f69eaa47-51de-49e1-bc60-001a671bab24"
START = {"kind": "lifecycle", "state": "started"}
TEXT = {"kind": "input", "source": "voice", "recognized": True,
        "confidence": .91, "text": "  Синтетическая реплика.\nБез изменения пробелов! "}


def begin(journal, visit=VISIT):
    return journal.append_event(visit, START)


def records(root):
    paths = list(root.glob("*.jsonl"))
    assert len(paths) == 1
    return [json.loads(line) for line in paths[0].read_text().splitlines()]


def assert_private_error(journal, code="file_unavailable", visit=VISIT):
    snapshot = journal.snapshot(visit)
    assert snapshot["error"] == {"code": code, "message": module._ERRORS[code]}
    return snapshot


def test_off_retains_nothing_and_never_touches_storage_or_randomness(tmp_path, monkeypatch, caplog, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("disabled journal operation")
    for name in ("open", "mkdir", "write", "fsync"):
        monkeypatch.setattr(module.os, name, forbidden)
    monkeypatch.setattr(module.secrets, "token_bytes", forbidden)
    journal = SessionJournal(root=tmp_path / "absent")
    for _ in range(3):
        assert not begin(journal) and not journal.append_event(VISIT, TEXT)
        assert not journal.append_turn(VISIT, "user", TEXT["text"])
        assert not journal.finish(VISIT)
        assert journal.snapshot(VISIT) == {"mode": "off", "events": [], "error": None, "unsaved": False}
    assert not journal.close()
    assert not journal._sessions and journal._key is None and journal._root is None
    assert not (tmp_path / "absent").exists()
    assert not caplog.records and capsys.readouterr() == ("", "")


def test_session_is_ram_only_and_finish_rejects_late_events_without_reopening(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("session journal disk/random operation")
    for name in ("open", "mkdir", "write", "fsync"):
        monkeypatch.setattr(module.os, name, forbidden)
    monkeypatch.setattr(module.secrets, "token_bytes", forbidden)
    journal = SessionJournal(root=tmp_path / "absent", mode="session")
    assert begin(journal) and journal.append_event(VISIT, TEXT)
    before = journal.snapshot(VISIT)
    assert before["events"][1]["text"] == TEXT["text"] and not before["unsaved"]
    before["events"][1]["text"] = "Изменённая копия"
    assert journal.snapshot(VISIT)["events"][1]["text"] == TEXT["text"]
    assert journal.finish(VISIT) and not journal._sessions
    assert not journal.append_event(VISIT, TEXT) and not journal._sessions
    assert_private_error(journal, "invalid_visit")
    assert begin(journal, "fresh-visit") and journal.snapshot("fresh-visit")["events"][0]["sequence"] == 1
    assert journal.close() and not journal._sessions and journal._root is None
    assert not (tmp_path / "absent").exists()


def test_file_and_ui_share_exact_chronological_records_without_summaries_or_redaction(tmp_path):
    root = tmp_path / "runtime" / "private" / "journal"
    journal = SessionJournal(root=root, mode="file")
    events = [START, TEXT,
        {"kind": "input", "source": "button", "button_id": 3, "edge": "pressed"},
        {"kind": "input", "source": "handset", "handset": "up"},
        {"kind": "decision", "accepted": True, "action": "story", "reason": "selected",
         "from_mode": "root", "to_mode": "story_theme"},
        {"kind": "output", "source": "recorded", "response_id": "PHRASE_079", "state": "started", "text": "Сейчас подготовлю сказку"},
        {"kind": "output", "source": "generated", "state": "started", "label": "Личная реплика: текст не сохраняется"},
        {"kind": "playback", "state": "completed", "response_id": "PHRASE_079", "duration_ms": 1503},
        {"kind": "game", "phase": "question", "game_id": "quiz", "game_name": "Викторина", "round": 1, "question": "Кто живёт в лесу?"},
        {"kind": "game", "phase": "result", "game_id": "quiz", "answer": "Зайчик", "result": "correct", "text": "Верно!"},
        {"kind": "error", "code": "tts_failed", "stage": "tts", "reaction": "return_to_menu", "label": "Не удалось произнести ответ"},
        {"kind": "lifecycle", "state": "ended"}]
    for event in events:
        assert journal.append_event(VISIT, event)
    snapshot = journal.snapshot(VISIT)
    assert snapshot["events"] == records(root)
    assert not snapshot["unsaved"] and snapshot["error"] is None
    assert [r["sequence"] for r in snapshot["events"]] == list(range(1, len(events) + 1))
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT.+\+00:00", r["at"]) for r in snapshot["events"])
    assert [{k: v for k, v in r.items() if k not in {"sequence", "at"}} for r in snapshot["events"]] == events
    for directory in (root, root.parent, root.parent.parent):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    path, = root.iterdir()
    assert re.fullmatch(r"[0-9a-f]{64}\.jsonl", path.name) and stat.S_IMODE(path.stat().st_mode) == 0o600
    data = path.read_bytes()
    assert journal.finish(VISIT) and not journal.snapshot(VISIT)["events"]
    assert path.read_bytes() == data and list(root.iterdir()) == [path]
    assert journal.close()


def test_finished_visits_release_capacity_for_unlimited_sequential_visits(tmp_path):
    journal = SessionJournal(root=tmp_path / "absent", mode="session")
    journal.MAX_ACTIVE_VISITS = 2
    for index in range(100):
        visit = f"synthetic-{index}"
        assert begin(journal, visit) and journal.append_event(visit, TEXT)
        assert journal.finish(visit) and not journal._sessions
    assert begin(journal, "one") and begin(journal, "two")
    assert not begin(journal, "three")
    assert_private_error(journal, "overflow", "three")
    assert journal.finish("one") and begin(journal, "three")
    assert journal.close()


@pytest.mark.parametrize("limit", ["events", "characters"])
def test_memory_overflow_is_visible_and_never_truncates_old_events(tmp_path, limit):
    journal = SessionJournal(root=tmp_path, mode="session")
    assert begin(journal) and journal.append_event(VISIT, TEXT)
    before = journal.snapshot(VISIT)["events"]
    if limit == "events":
        journal.MAX_EVENTS = 2
    else:
        journal.MAX_VISIT_CHARS = journal._sessions[VISIT]["characters"]
    assert not journal.append_event(VISIT, TEXT)
    assert assert_private_error(journal, "overflow")["events"] == before
    assert journal.finish(VISIT) and begin(journal, "fresh")


@pytest.mark.parametrize("event", [
    {**TEXT, "uid": "PRIVATE_UID"}, {**TEXT, "profile": {"name": "PRIVATE_NAME"}},
    {**TEXT, "raw_audio": b"private"}, {**TEXT, "token": "PRIVATE_TOKEN"},
    {"kind": "error", "code": "tts_failed", "exception": "PRIVATE_ERROR"},
    {"kind": "error", "code": "failure with PRIVATE_ERROR"},
    {"kind": "input", "source": "voice", "recognized": False, "text": "Invented words"},
    {"kind": "input", "source": "voice", "recognized": True},
    {**TEXT, "confidence": float("nan")}, {**TEXT, "confidence": True}, {**TEXT, "confidence": 10**400},
    {"kind": "input", "source": "button", "button_id": True},
    {"kind": "input", "source": "button", "button_id": 8},
    {"kind": "game", "phase": "result", "game_id": "quiz", "result": "guessed"},
    {"kind": "playback", "state": "heard"}, {**TEXT, "sequence": 3},
    {**TEXT, "at": "forged"}, {**TEXT, "text": "x" * 16001},
])
def test_schema_rejects_unknown_private_fields_invalid_types_and_forged_envelopes(tmp_path, event, caplog, capsys):
    journal = SessionJournal(root=tmp_path, mode="session")
    assert begin(journal)
    assert not journal.append_event(VISIT, event)
    snapshot = assert_private_error(journal, "invalid_event")
    assert snapshot["events"] == journal.snapshot(VISIT)["events"] and len(snapshot["events"]) == 1
    assert not caplog.records and capsys.readouterr() == ("", "")


def test_unrecognized_voice_has_no_invented_text_and_no_object_stringification(tmp_path):
    class PrivateObject:
        def __str__(self):
            raise AssertionError("must not stringify arbitrary values")
    journal = SessionJournal(root=tmp_path, mode="session")
    assert begin(journal)
    assert journal.append_event(VISIT, {"kind": "input", "source": "voice", "recognized": False})
    assert not journal.append_event(VISIT, {"kind": "error", "code": PrivateObject()})
    assert not journal.append_event(None, TEXT)
    assert_private_error(journal, "invalid_visit", None)


def test_observation_timestamp_survives_deferred_write_while_sequence_remains_backend_owned(tmp_path):
    journal = SessionJournal(root=tmp_path / "journal", mode="file")
    assert begin(journal)
    observed = "2026-12-02T15:40:00.123Z"
    assert journal.append_event(VISIT, {**TEXT, "at": observed})
    assert journal.snapshot(VISIT)["events"][1]["at"] == observed
    assert records(journal._root) == journal.snapshot(VISIT)["events"]
    for bad in ("2026-13-02T15:40:00Z", "2026-12-02T15:40:00+03:00", True):
        assert not journal.append_event(VISIT, {**TEXT, "at": bad})
    assert not journal.append_event(VISIT, {**TEXT, "at": observed, "sequence": 90})
    assert journal.close()


@pytest.mark.parametrize("parent_link", [False, True])
def test_symlink_directory_rejected_but_event_remains_in_ram_with_readable_error(tmp_path, parent_link):
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    journal = SessionJournal(root=link / "journal" if parent_link else link, mode="file")
    assert not begin(journal)
    snapshot = assert_private_error(journal)
    assert snapshot["unsaved"] and len(snapshot["events"]) == 1 and not list(target.iterdir())
    assert not journal.finish(VISIT) and not journal._sessions
    assert journal.close()


def test_nonprivate_directory_is_not_chmodded_or_written(tmp_path):
    root = tmp_path / "journal"
    root.mkdir()
    root.chmod(0o755)
    assert stat.S_IMODE(root.stat().st_mode) == 0o755
    journal = SessionJournal(root=root, mode="file")
    assert not begin(journal) and assert_private_error(journal)["unsaved"]
    assert stat.S_IMODE(root.stat().st_mode) == 0o755 and not list(root.iterdir())


@pytest.mark.parametrize("replacement", ["symlink", "fifo", "hardlink", "nonprivate"])
def test_unsafe_log_file_never_modifies_unrelated_data(tmp_path, replacement):
    root = tmp_path / "journal"
    journal = SessionJournal(root=root, mode="file")
    assert begin(journal)
    path, = root.iterdir()
    outside = tmp_path / "outside"
    outside.write_text("original")
    if replacement == "nonprivate":
        path.chmod(0o644)
    else:
        path.unlink()
        if replacement == "symlink":
            path.symlink_to(outside)
        elif replacement == "fifo":
            os.mkfifo(path, 0o600)
        else:
            outside.chmod(0o600)
            os.link(outside, path)
    assert not journal.append_event(VISIT, TEXT)
    assert assert_private_error(journal)["unsaved"] and outside.read_text() == "original"
    journal.close()


def test_partial_write_rollback_and_retry_preserve_all_ram_events_exactly_once(tmp_path, monkeypatch, caplog):
    root = tmp_path / "journal"
    journal = SessionJournal(root=root, mode="file")
    write = module.os.write
    def partial_failure(descriptor, payload):
        write(descriptor, payload[:2])
        raise OSError("PRIVATE_ERROR_TEXT")
    with monkeypatch.context() as patch:
        patch.setattr(module.os, "write", partial_failure)
        assert not begin(journal)
    assert not list(root.iterdir()) and assert_private_error(journal)["unsaved"]
    assert journal.append_event(VISIT, TEXT)
    assert records(root) == journal.snapshot(VISIT)["events"]
    original = next(root.iterdir()).read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(module.os, "write", partial_failure)
        assert not journal.append_event(VISIT, {"kind": "decision", "accepted": False, "reason": "rejected"})
    assert next(root.iterdir()).read_bytes() == original
    assert assert_private_error(journal)["unsaved"]
    assert journal.append_event(VISIT, {"kind": "lifecycle", "state": "ended"})
    assert records(root) == journal.snapshot(VISIT)["events"] and len(records(root)) == 4
    assert journal.snapshot(VISIT)["error"] is None and not journal.snapshot(VISIT)["unsaved"]
    assert "PRIVATE_ERROR_TEXT" not in caplog.text and journal.close()


@pytest.mark.parametrize("change", ["truncate", "replace"])
def test_changed_private_file_cannot_silently_break_ram_file_equivalence(tmp_path, change):
    journal = SessionJournal(root=tmp_path / "journal", mode="file")
    assert begin(journal)
    path, = journal._root.iterdir()
    original = path.read_bytes()
    if change == "replace":
        path.rename(path.with_suffix(".old"))
        path.touch(mode=0o600)
        path.write_bytes(original)
    else:
        path.write_text("")
    assert not journal.append_event(VISIT, TEXT)
    assert assert_private_error(journal)["unsaved"]
    assert len(journal.snapshot(VISIT)["events"]) == 2
    assert path.read_bytes() == (original if change == "replace" else b"")
    assert not journal.close()


def test_failed_rollback_poison_stops_disk_writes_but_preserves_new_ram_events(tmp_path, monkeypatch):
    journal = SessionJournal(root=tmp_path / "journal", mode="file")
    assert begin(journal)
    real_write = module.os.write
    def partial_failure(descriptor, payload):
        real_write(descriptor, payload[:2])
        raise OSError("private failure")
    def rollback_failure(*args):
        raise OSError("private rollback failure")
    with monkeypatch.context() as patch:
        patch.setattr(journal, "_write", partial_failure)
        patch.setattr(module.os, "ftruncate", rollback_failure)
        assert not journal.append_event(VISIT, TEXT)
    assert not journal.append_event(VISIT, TEXT)
    assert len(assert_private_error(journal)["events"]) == 3
    assert not journal.finish(VISIT) and not journal._sessions
    assert journal.close()


def test_parallel_events_have_one_order_in_snapshot_and_file_and_close_clears_ram(tmp_path):
    journal = SessionJournal(root=tmp_path / "journal", mode="file")
    assert begin(journal)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(lambda index: journal.append_event(VISIT,
            {"kind": "input", "source": "text", "text": f"Синтетическое событие {index}"}), range(40)))
    assert all(accepted)
    assert records(journal._root) == journal.snapshot(VISIT)["events"]
    assert [r["sequence"] for r in records(journal._root)] == list(range(1, 42))
    assert journal.close() and not journal._sessions and journal._key is None and journal._directory_fd is None
    assert_private_error(journal, "closed")
    assert not journal.append_event(VISIT, TEXT) and not journal.close()


def test_private_file_names_are_unlinkable_across_runtime_keys(tmp_path):
    names = []
    for index in range(2):
        root = tmp_path / str(index)
        journal = SessionJournal(root=root, mode="file")
        assert begin(journal)
        names.append(next(root.iterdir()).name)
        assert journal.close()
    assert names[0] != names[1]


@pytest.mark.parametrize("mode", ["session", "file"])
def test_append_waiting_for_lock_cannot_reopen_after_close(tmp_path, mode):
    journal = SessionJournal(root=tmp_path / "journal", mode=mode)
    base = journal._lock
    entered = threading.Event()
    main = threading.get_ident()
    class ObservedLock:
        def __enter__(self):
            if threading.get_ident() != main:
                entered.set()
            base.acquire()
        def __exit__(self, *args):
            base.release()
    journal._lock = ObservedLock()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        base.acquire()
        try:
            pending = pool.submit(begin, journal)
            assert entered.wait(1)
            assert journal.close()
        finally:
            base.release()
        assert pending.result(timeout=1) is False
    assert not journal._sessions and journal._key is None


@pytest.mark.parametrize("mode", [None, False, "enabled", "FILE"])
def test_unknown_mode_is_never_an_enable_alias(tmp_path, mode):
    with pytest.raises(ValueError):
        SessionJournal(root=tmp_path, mode=mode)
