"""Create one local operator-view verifier with an unrecorded terminal prompt."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.foundation.operator_view_auth import make_verifier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("file", type=Path)
    parser.add_argument("--rotate", action="store_true", help="Explicitly replace an existing verifier")
    setting = parser.parse_args()
    target = setting.file
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        parser.error("run locally in a private, non-recorded interactive terminal")
    if (not target.is_absolute() or target.resolve() != target or target.is_relative_to(ROOT)
            or not target.parent.is_dir() or target.parent.stat().st_uid != os.geteuid()
            or target.parent.stat().st_mode & 0o077):
        parser.error("select a file in an existing owner-only directory, outside the repository")
    if target.exists() and not setting.rotate:
        parser.error("verifier exists; use explicit --rotate")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass("Пароль оператора: ")
            repeated = getpass.getpass("Повторите пароль: ")
    except (getpass.GetPassWarning, EOFError):
        parser.error("terminal could not hide password entry")
    if not secrets.compare_digest(secret.encode(), repeated.encode()):
        parser.error("пароли не совпадают")
    try:
        verifier = make_verifier(setting.username, secret)
    except (ValueError, UnicodeError):
        parser.error("нужен отдельный логин и пароль не короче 12 символов")
    del secret, repeated
    fd, name = tempfile.mkstemp(prefix=".operator-view-", dir=target.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(verifier, stream, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if setting.rotate:
            os.replace(staged, target)
        else:
            os.link(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    dir_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
    print("Проверочное значение сохранено. Пароль не записан.")


if __name__ == "__main__":
    main()
