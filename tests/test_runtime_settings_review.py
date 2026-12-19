"""Independent runtime settings acceptance checks; synthetic storage only."""
import asyncio
import threading
import time

import pytest

from app.foundation.runtime_settings_control import RuntimeSettingsControl
from test_runtime_settings_control import make_stand, save


@pytest.mark.asyncio
async def test_settings_storage_wait_does_not_block_loop_owned_effects(tmp_path, monkeypatch):
    import app.foundation.runtime_settings as storage

    manager = RuntimeSettingsControl(make_stand(tmp_path))
    entered, release = threading.Event(), threading.Event()
    original_fsync = storage.os.fsync

    def held_fsync(descriptor):
        entered.set()
        assert release.wait(2)
        return original_fsync(descriptor)

    monkeypatch.setattr(storage.os, "fsync", held_fsync)
    mutation = asyncio.create_task(save(manager, {"lighting.menu_wave_stage_ms": 240}))
    timer = None
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        # A local disk stall is permitted, but a synchronous effect lookup must
        # continue using the last published value while the write is pending.
        timer = threading.Timer(.3, release.set)
        timer.start()
        before = time.monotonic()
        value = manager.effect_value("lighting.menu_wave_stage_ms", 120)
        elapsed = time.monotonic() - before
        assert elapsed < .1, f"event-loop effect lookup blocked {elapsed:.3f}s on settings storage"
        assert value == 120  # The uncommitted file must not replace the published snapshot.
    finally:
        release.set()
        if timer is not None:
            timer.cancel()
        await mutation
        await manager.aclose()


@pytest.mark.asyncio
async def test_minimum_dialogue_length_preserves_authored_menu_audio(tmp_path):
    from test_public_menu_audio import setup, render

    h, voice, cache, page = setup()
    stand = make_stand(tmp_path)
    stand.application = h.app
    manager = RuntimeSettingsControl(stand)
    try:
        assert len(page.spoken_text) > 160  # Longer than the dialogue limit applied below.
        assert await render(h, page) is not None
        result = await save(manager, {"dialogue.max_response_chars": 160})
        row = next(item for item in result["parameters"] if item["key"] == "dialogue.max_response_chars")
        assert row["status"] == "applied"
        assert await render(h, page) is not None, "Short dialogue setting disabled the authored game menu"
    finally:
        await manager.aclose()
        await h.close()


@pytest.mark.asyncio
async def test_minimum_dialogue_length_keeps_first_menu_entry_audible(tmp_path):
    from test_scene_menu_runtime import Harness

    h = Harness()
    stand = make_stand(tmp_path)
    stand.application = h.app
    manager = RuntimeSettingsControl(stand)
    try:
        await save(manager, {"dialogue.max_response_chars": 160})
        assert h.app.bounded_s2s.config.max_response_chars == 160
        await h.button(1)
        assert h.state.mode == "game_menu"
        assert h.state.active_audio_id == "MENU_GAME"
        assert h.played and h.played[-1].response_id == "MENU_GAME"
        assert h.render.texts[-1] == h.state.scene_menu_descriptor["spoken_text"]
        assert "game_menu" not in h.state.scene_menu_seen
    finally:
        await manager.aclose()
        await h.close()
