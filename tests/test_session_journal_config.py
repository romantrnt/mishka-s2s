"""One explicit journal setting; legacy flags never activate collection."""
import pytest

from app.foundation.config import Settings, SettingsError


@pytest.mark.parametrize("legacy", ["true", "false", "invalid-old-value"])
def test_default_off_ignores_every_legacy_enable_value(monkeypatch, legacy):
    monkeypatch.delenv("SESSION_JOURNAL_MODE", raising=False)
    monkeypatch.setenv("DIALOGUE_JOURNAL_ENABLED", legacy)
    settings = Settings.from_env(validate=False)
    assert settings.session_journal_mode == "off" and settings.dialogue_journal_enabled is False


@pytest.mark.parametrize("mode", ["off", "session", "file"])
def test_new_mode_is_the_only_environment_control_and_private_directory_stays_redacted(monkeypatch, mode):
    monkeypatch.setenv("SESSION_JOURNAL_MODE", mode)
    monkeypatch.setenv("DIALOGUE_JOURNAL_ENABLED", "true")
    monkeypatch.setenv("DIALOGUE_JOURNAL_DIR", "/private/synthetic-journal")
    settings = Settings.from_env(validate=False)
    assert settings.session_journal_mode == mode and settings.dialogue_journal_enabled is False
    assert settings.dialogue_journal_dir == "/private/synthetic-journal"
    assert "dialogue_journal_dir" not in settings.redacted_snapshot()
    assert settings.redacted_snapshot()["session_journal_mode"] == mode


@pytest.mark.parametrize("mode", [False, None, "enabled", "session,file", ""])
def test_invalid_mode_fails_closed(mode):
    with pytest.raises(SettingsError, match="SESSION_JOURNAL_MODE"):
        Settings(session_journal_mode=mode).validate()


def test_legacy_direct_setting_cannot_change_default_mode():
    assert Settings(dialogue_journal_enabled=True).session_journal_mode == "off"
