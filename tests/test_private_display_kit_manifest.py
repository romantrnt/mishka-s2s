"""Private deployment receipts verify bytes, not presence or physical readiness."""
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "deploy/clinical/verify_display_kit.py"
spec = importlib.util.spec_from_file_location("verify_display_kit", MODULE)
kit = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(kit)


def fixture(root):
    hashes = {}
    for name in kit.FILES:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = name.encode()
        target.write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    manifest = root / "display-manifest.json"
    manifest.write_text(json.dumps({"sha256": hashes}))
    return manifest, hashes


def test_exact_manifest(tmp_path):
    manifest, _ = fixture(tmp_path)
    kit.verify(tmp_path, manifest)


def test_refuse_mutated_file(tmp_path):
    manifest, hashes = fixture(tmp_path)
    (tmp_path / next(iter(hashes))).write_bytes(b"not the approved asset")
    with pytest.raises(ValueError, match="checksum mismatch"):
        kit.verify(tmp_path, manifest)


def test_refuse_symlink_even_at_matching_hash(tmp_path):
    manifest, hashes = fixture(tmp_path)
    target = tmp_path / next(iter(hashes))
    outside = tmp_path / "substitute"
    outside.write_bytes(target.read_bytes())
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="redirected"):
        kit.verify(tmp_path, manifest)


@pytest.mark.parametrize("mode", ["missing", "extra", "invalid_digest"])
def test_manifest_requires_exact_paths_and_digests(tmp_path, mode):
    manifest, hashes = fixture(tmp_path)
    name = next(iter(hashes))
    if mode == "missing":
        hashes.pop(name)
    elif mode == "extra":
        hashes["../other.txt"] = hashes[name]
    else:
        hashes[name] = "not-a-digest"
    manifest.write_text(json.dumps({"sha256": hashes}))
    with pytest.raises(ValueError):
        kit.verify(tmp_path, manifest)
