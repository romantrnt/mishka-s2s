"""Verify the eight private runtime display files against a trusted manifest."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
FILES = frozenset(
    f"app/foundation/console/{name}"
    for name in (
        "cad-outline.json",
        "cad-phone.js",
        "clinic-login-device.svg",
        "clinic.js",
        "device-studio-down.webp",
        "device-studio-up.webp",
        "mishka-brand.svg",
        "studio-registration.json",
    )
)


def verify(root: Path, manifest: Path) -> None:
    document = json.loads(manifest.read_text(encoding="utf-8"))
    hashes = document.get("sha256") if isinstance(document, dict) else None
    if not isinstance(hashes, dict) or set(hashes) != FILES:
        raise ValueError("display manifest must contain exactly the eight runtime files")
    root = root.resolve()
    for name in sorted(FILES):
        digest = hashes[name]
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise ValueError("invalid SHA-256 field: " + name)
        file = root / name
        if not file.is_file() or file.resolve() != file or not file.stat().st_size:
            raise ValueError("missing, empty or redirected display file: " + name)
        if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError("display file checksum mismatch: " + name)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: verify_display_kit.py PRIVATE_DISPLAY_MANIFEST.json", file=sys.stderr)
        return 2
    try:
        verify(ROOT, Path(argv[0]))
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print("Private display kit: 8/8 files verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
