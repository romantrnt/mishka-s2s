#!/usr/bin/env python3
"""Check the recorded-story distribution against its runtime manifest."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.foundation.canonical_contract import FixedStoryManifest


def main() -> None:
    manifest = FixedStoryManifest(ROOT / "content/stories/fixed_manifest.json", ROOT)
    if not manifest.stories:
        raise SystemExit("Recorded-story manifest is empty or unreadable")
    listed = set()
    for story_id in manifest.stories:
        item = manifest.get_verified(story_id)
        if item is None:
            raise SystemExit(f"Missing or unverified recording: {story_id}")
        path = (ROOT / item["audio_file"]).resolve()
        listed.add(path)
        with wave.open(str(path), "rb") as source:
            expected = source.getnframes() * source.getnchannels() * source.getsampwidth()
            if len(source.readframes(source.getnframes())) != expected:
                raise SystemExit(f"Truncated WAV frames: {item['audio_file']}")
        print(json.dumps({"id": story_id, "file": item["audio_file"],
                          "duration_ms": item["duration_ms"]}, ensure_ascii=False))
    shipped = {path.resolve() for path in (ROOT / "assets/stories").rglob("*") if path.is_file()}
    extra = sorted(str(path.relative_to(ROOT)) for path in shipped - listed)
    if extra:
        raise SystemExit("Unlisted recorded-story files: " + ", ".join(extra))
    print(f"Recorded stories: {len(listed)} verified files, no unlisted files")


if __name__ == "__main__":
    main()
