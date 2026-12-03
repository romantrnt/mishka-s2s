"""Bounded source locations, never exception contents or private paths."""
import logging
import sys

from scripts.run_stand import PROJECT_ROOT, StandAccessLogRedactionFilter


PRIVATE = "SYNTHETIC_PRIVATE_TRANSCRIPT_SECRET"


def compiled(source, relative):
    namespace = {"PRIVATE": PRIVATE}
    exec(compile(source, str(PROJECT_ROOT / relative), "exec"), namespace)
    return namespace["fail"]


def record_for(call):
    try:
        call()
    except Exception:
        record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1,
            "Exception in ASGI application", (), sys.exc_info())
    record.exc_text = PRIVATE
    record.stack_info = PRIVATE
    return record


def filtered(record):
    assert StandAccessLogRedactionFilter().filter(record)
    text = logging.Formatter().format(record)
    assert PRIVATE not in text
    assert str(PROJECT_ROOT) not in text
    assert record.exc_info is None and record.exc_text is None and record.stack_info is None
    return text


def test_last_two_project_sites_survive_without_source_or_private_locals():
    inner = compiled("def fail():\n    secret = PRIVATE\n    raise RuntimeError(secret)\n",
                     "app/foundation/s2s.py")
    middle = compiled("def fail():\n    inner()\n", "app/foundation/stand.py")
    middle.__globals__["inner"] = inner
    outer = compiled("def fail():\n    middle()\n", "scripts/run_stand.py")
    outer.__globals__["middle"] = middle
    record = record_for(outer)
    text = filtered(record)
    assert "exception_class=RuntimeError" in text
    assert "exception_sites=stand.py:2,s2s.py:3" in text
    assert "run_stand.py:" not in text
    assert filtered(record) == text


def test_non_source_and_external_private_filenames_are_never_emitted():
    for filename in ("data/SYNTHETIC_PRIVATE_TRANSCRIPT_SECRET.py",
                     "../SYNTHETIC_PRIVATE_TRANSCRIPT_SECRET.py", "<SYNTHETIC_PRIVATE_TRANSCRIPT_SECRET>"):
        text = filtered(record_for(compiled("def fail():\n    raise ValueError(PRIVATE)\n", filename)))
        assert "exception_class=ValueError" in text
        assert "exception_sites=" not in text


def test_nested_cause_classes_and_sites_are_bounded_without_messages():
    failure = compiled(
        "def fail():\n"
        "    try:\n"
        "        try:\n"
        "            raise OSError(PRIVATE)\n"
        "        except OSError as error:\n"
        "            raise ValueError(PRIVATE) from error\n"
        "    except ValueError as error:\n"
        "        raise RuntimeError(PRIVATE) from error\n", "app/foundation/stand.py")
    text = filtered(record_for(failure))
    assert "exception_class=RuntimeError" in text
    assert "cause_classes=ValueError,OSError" in text
    assert "exception_sites=stand.py:6,stand.py:4" in text


def test_exception_group_reaches_bounded_inner_project_site():
    failure = compiled(
        "def fail():\n"
        "    try:\n"
        "        raise RuntimeError(PRIVATE)\n"
        "    except RuntimeError as error:\n"
        "        raise ExceptionGroup(PRIVATE, [error])\n", "app/foundation/s2s.py")
    text = filtered(record_for(failure))
    assert "exception_class=ExceptionGroup" in text
    assert "cause_classes=RuntimeError" in text
    assert "exception_sites=s2s.py:5,s2s.py:3" in text


def test_cached_traceback_without_exception_keeps_no_untrusted_location():
    record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1,
        "ASGI operation failed", (), None)
    record.exc_text = PRIVATE
    record.stack_info = PRIVATE
    assert filtered(record) == "ASGI operation failed exception_class=unknown"
