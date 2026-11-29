"""Canonical launch wires section prewarming, with synthetic providers/no devices."""
import pytest

from app.foundation.config import Settings
from app.foundation.public_menu_audio import PublicMenuAudioCache
from app.foundation.scene_menus import SECTION_TEXTS
from app.foundation.stand import HardwareIntegrationStand
from test_public_menu_audio import Validator, Voice


@pytest.mark.asyncio
async def test_canonical_stand_warms_only_public_sections_before_first_visit():
    stand = HardwareIntegrationStand(Settings(profile='mock', runtime_mode='clinical'),
                                     background_scheduler=False)
    app = stand.application
    try:
        manager = app.runtime_manager
        assert callable(manager.public_menu_warmup), 'canonical launcher must prepare short cues too'
        assert callable(manager.public_menu_status)
        assert isinstance(app._public_menu_audio_cache, PublicMenuAudioCache)
        voice = Voice()
        app.bounded_s2s.tts = app.bounded_s2s.voice = voice
        app.bounded_s2s.response_validator = Validator()
        before = tuple(app.canonical_runtime.sessions)
        first = await manager.public_menu_warmup()
        assert first['ok'] and first['rendered'] == len(SECTION_TEXTS) == 5
        assert voice.tts_calls == voice.voice_calls == 5
        assert manager.public_menu_status()['missing'] == 0
        second = await manager.public_menu_warmup()
        assert second['ok'] and second['rendered'] == 0 and second['hits'] == 5
        assert voice.tts_calls == 5 and tuple(app.canonical_runtime.sessions) == before
        # Public catalogues remain lazy; warming them would delay physical startup.
        assert app._public_menu_audio_cache.snapshot()['entries'] == 5
    finally:
        await stand.aclose()
