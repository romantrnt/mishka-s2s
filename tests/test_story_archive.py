"""Synthetic-only local archive boundaries; no providers or devices."""
import asyncio
import json
import os
import stat
import threading
from types import SimpleNamespace

import pytest

from app.foundation.config import Settings, SettingsError
from app.foundation.story_archive import close_story_archive, enqueue_created_story


def app(tmp_path, mode='file'):
    return SimpleNamespace(settings=Settings(story_archive_mode=mode, story_archive_dir=str(tmp_path / 'archive')))


def owner(**values):
    return SimpleNamespace(closed=False, failed=False, **values)


def inputs():
    return {
        'theme': {'bucket': 'лес', 'motifs': ['белая сова']},
        'profile': {'age_band': '3-5', 'interests': ['space', 'PRIVATE_PROFILE']},
        'session': {'motifs': ['маленькая лодка', 'PRIVATE_UTTERANCE']},
        'request_id': 'PRIVATE_REQUEST', 'identity': 'PRIVATE_IDENTITY',
    }


def submit(application, story_owner=None, **changes):
    kwargs = dict(source='individual', title='Сова и фонарик',
                  text='Белая сова Беляночка нашла фонарик. Маша, послушай её историю. Сова подарила Маше цветок.',
                  creative_inputs=inputs(), listener_name='Маша')
    kwargs.update(changes)
    return enqueue_created_story(application, story_owner or owner(), **kwargs)


def records(tmp_path):
    path = tmp_path / 'archive' / 'stories.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_default_off_is_independent_of_enabled_session_journal(monkeypatch):
    monkeypatch.delenv('STORY_ARCHIVE_MODE', raising=False)
    monkeypatch.setenv('SESSION_JOURNAL_MODE', 'file')
    settings = Settings.from_env(validate=False)
    assert settings.story_archive_mode == 'off' and settings.session_journal_mode == 'file'


def test_archive_env_and_redaction_do_not_change_journal(monkeypatch):
    monkeypatch.setenv('STORY_ARCHIVE_MODE', 'file')
    monkeypatch.setenv('STORY_ARCHIVE_DIR', '/private/synthetic-archive')
    monkeypatch.setenv('SESSION_JOURNAL_MODE', 'session')
    settings = Settings.from_env(validate=False)
    assert settings.story_archive_mode == 'file' and settings.session_journal_mode == 'session'
    assert settings.story_archive_dir == '/private/synthetic-archive'
    assert '/private/synthetic-archive' not in json.dumps(settings.redacted_snapshot())
    assert 'story_archive_dir' not in settings.redacted_snapshot()


@pytest.mark.parametrize('bad', [True, None, 'session', 'yes', ''])
def test_bad_archive_mode_fails_closed(bad):
    with pytest.raises(SettingsError, match='STORY_ARCHIVE_MODE'):
        Settings(story_archive_mode=bad).validate()


@pytest.mark.asyncio
async def test_off_does_not_create_directory_task_or_consume_owner(tmp_path):
    application, story_owner = app(tmp_path, 'off'), owner()
    assert submit(application, story_owner) is False
    await close_story_archive(application)
    assert not hasattr(application, '_story_archive')
    assert not hasattr(story_owner, '_story_archive_reserved')
    assert not (tmp_path / 'archive').exists()


@pytest.mark.asyncio
async def test_full_success_once_anonymizes_listener_preserves_fiction_and_safe_inputs(tmp_path):
    application, story_owner = app(tmp_path), owner(request_id='PRIVATE_REQUEST', identity='PRIVATE_IDENTITY')
    assert submit(application, story_owner) is True
    assert submit(application, story_owner) is False  # replay/resume cannot append again
    await close_story_archive(application)
    saved, = records(tmp_path)
    assert saved['source'] == 'individual'
    assert saved['title'] == 'Сова и фонарик'
    assert saved['text'] == ('Белая сова Беляночка нашла фонарик. Слушатель, послушай её историю. '
                             'Сова подарила слушателю цветок.')
    assert saved['creative_inputs'] == {
        'theme': {'bucket': 'forest', 'motifs': ['белая сова']},
        'profile': {'age_band': '3-5', 'interests': ['space']},
        'session': {'motifs': ['маленькая лодка']},
    }
    assert saved['created_at'].endswith('+00:00')
    assert set(saved) == {'version', 'source', 'created_at', 'title', 'text', 'creative_inputs'}
    assert not any(word in json.dumps(saved, ensure_ascii=False) for word in ('PRIVATE_', 'Маша', 'Маше'))
    assert stat.S_IMODE((tmp_path / 'archive').stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / 'archive' / 'stories.jsonl').stat().st_mode) == 0o600


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['catalogue', 'authored', 'replay', 'resume', 'individual '])
async def test_only_new_individual_source_is_admitted(tmp_path, source):
    application = app(tmp_path)
    assert submit(application, source=source) is False
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('flag', ['closed', 'failed'])
async def test_closed_or_failed_owner_is_not_admitted(tmp_path, flag):
    application, story_owner = app(tmp_path), owner()
    setattr(story_owner, flag, True)
    assert submit(application, story_owner) is False
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('private_text', [
    'Сова записала телефон +79991234567.', 'Письмо отправили на child@example.org.',
    'Карта UID ABCDEF12.', 'Врач назначил лекарство.', 'Я живу на улице Лесной.',
    'Открой https://example.org.', 'Пароль от двери секретный.',
    'У совы диабет.', 'Лисёнку нужен инсулин.', 'Встреча со стоматологом.',
])
async def test_private_or_medical_story_never_reaches_disk(tmp_path, private_text):
    application = app(tmp_path)
    assert submit(application, text=private_text)
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title', 'text'])
@pytest.mark.parametrize('contact', [
    'Мой телефон восемь девятьсот один двадцать два тридцать три.',
    'Моя почта сова собака пример точка орг.',
    'Мой номер восемь девятьсот один.',
    'My phone eight nine one two three.',
    'My telephone eight nine one two three.',
    'My email owl at example dot org.',
    'My e-mail owl at example dot org.',
])
async def test_spelled_contacts_in_complete_title_or_story_are_not_archived(tmp_path, field, contact):
    application = app(tmp_path)
    assert submit(application, **{field: contact})
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title', 'text'])
@pytest.mark.parametrize('medical', [
    'У совы астма.', 'У лисёнка эпилепсия.', 'Лечение аллергии.',
    'Перелом ноги.', 'Операция на сердце.', 'Онкология.', 'Аденовирусная инфекция.',
])
async def test_reviewed_medical_families_in_title_or_full_story_are_not_archived(tmp_path, field, medical):
    application = app(tmp_path)
    assert submit(application, **{field: medical})
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
async def test_common_creative_homonym_stays_exact_unless_it_is_the_known_listener(tmp_path):
    application = app(tmp_path)
    creative = inputs()
    creative['session']['motifs'] = ['рыжих котов']
    text = 'Сова встретила рыжих котов. Саша, послушай её историю.'
    assert submit(application, text=text, listener_name='Саша', creative_inputs=creative)
    await close_story_archive(application)
    saved, = records(tmp_path)
    assert saved['text'] == 'Сова встретила рыжих котов. Слушатель, послушай её историю.'
    assert saved['creative_inputs']['session']['motifs'] == ['рыжих котов']


@pytest.mark.asyncio
async def test_listener_homonym_is_also_anonymized_in_archived_creative_inputs(tmp_path):
    application = app(tmp_path)
    creative = inputs()
    creative['theme']['motifs'] = ['лев']
    assert submit(application, text='Лев нашёл цветок. Льву понравился подарок.',
                  listener_name='Лев', creative_inputs=creative)
    await close_story_archive(application)
    saved, = records(tmp_path)
    assert saved['creative_inputs']['theme']['motifs'] == ['слушатель']
    assert not any(word in json.dumps(saved, ensure_ascii=False).casefold() for word in ('лев', 'льву'))


@pytest.mark.asyncio
async def test_privacy_pass_failure_drops_record_without_story_error(tmp_path, monkeypatch):
    from app.foundation import word_game
    monkeypatch.setattr(word_game, '_morphology', lambda: None)
    application = app(tmp_path)
    assert submit(application)
    await close_story_archive(application)
    assert not records(tmp_path)


@pytest.mark.asyncio
async def test_uncommon_listener_forms_and_other_personal_names_are_anonymized(tmp_path):
    application = app(tmp_path)
    assert submit(application, listener_name='Зорлянд',
                  text='Сова подарила Зорлянду цветок. Иван Иванович Петров принёс фонарик.')
    await close_story_archive(application)
    saved, = records(tmp_path)
    serialized = json.dumps(saved, ensure_ascii=False)
    assert not any(word in serialized for word in ('Зорлянд', 'Иван', 'Петров'))
    assert 'слушател' in saved['text'] and 'персонаж' in saved['text']


@pytest.mark.asyncio
@pytest.mark.parametrize(('listener', 'mention'), [('Анна-Мария', 'Анне-Марии'), ('Фёдор', 'Федору')])
async def test_compound_and_yo_listener_declensions_do_not_leak(tmp_path, listener, mention):
    application = app(tmp_path)
    assert submit(application, listener_name=listener, text=f'Сова подарила {mention} цветок.')
    await close_story_archive(application)
    saved, = records(tmp_path)
    assert mention not in saved['text'] and 'слушател' in saved['text']


@pytest.mark.asyncio
async def test_slow_background_write_is_bounded_and_never_blocks_story(tmp_path, monkeypatch):
    from app.foundation import story_archive
    application = app(tmp_path)
    started, release = threading.Event(), threading.Event()
    def held_write(*args):
        started.set()
        release.wait(5)
    monkeypatch.setattr(story_archive, '_append_private', held_write)
    assert submit(application)
    await asyncio.to_thread(started.wait, 2)
    assert started.is_set()
    assert [submit(application) for _ in range(5)] == [True, True, True, False, False]
    # Event loop and story caller remain usable while the only disk job is held.
    await asyncio.wait_for(asyncio.sleep(0), .1)
    release.set()
    await close_story_archive(application)
    assert application._story_archive._pending_count == 0


@pytest.mark.asyncio
async def test_write_failure_does_not_raise_retry_duplicate_or_poison_next_story(tmp_path, monkeypatch):
    from app.foundation import story_archive
    application, story_owner = app(tmp_path), owner()
    calls = []
    def failing_write(*args):
        calls.append(True)
        raise OSError('PRIVATE_PATH_OR_TEXT')
    monkeypatch.setattr(story_archive, '_append_private', failing_write)
    assert submit(application, story_owner)
    assert not submit(application, story_owner)
    await asyncio.sleep(.01)
    assert submit(application)
    await close_story_archive(application)
    assert len(calls) == 2
    assert not records(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['directory_symlink', 'file_symlink', 'file_hardlink', 'public_file', 'fifo'])
async def test_unsafe_storage_is_rejected_without_touching_target(tmp_path, kind):
    destination = tmp_path / 'archive'
    external = tmp_path / 'synthetic-target'
    external.write_text('UNCHANGED')
    if kind == 'directory_symlink':
        real = tmp_path / 'real'
        real.mkdir(mode=0o700)
        destination.symlink_to(real, target_is_directory=True)
    else:
        destination.mkdir(mode=0o700)
        filename = destination / 'stories.jsonl'
        if kind == 'file_symlink': filename.symlink_to(external)
        if kind == 'file_hardlink': os.link(external, filename)
        if kind == 'public_file': filename.write_text('UNCHANGED'); filename.chmod(0o644)
        if kind == 'fifo': os.mkfifo(filename, 0o600)
    application = app(tmp_path)
    assert submit(application)
    await asyncio.wait_for(close_story_archive(application), 3)
    assert external.read_text() == 'UNCHANGED'
    if kind == 'public_file': assert filename.read_text() == 'UNCHANGED'


@pytest.mark.asyncio
async def test_shutdown_stops_new_admission_and_keeps_already_created_story(tmp_path):
    application = app(tmp_path)
    assert submit(application)
    await close_story_archive(application)
    assert not submit(application)
    assert len(records(tmp_path)) == 1


@pytest.mark.asyncio
async def test_partial_append_failure_rolls_back_without_corrupting_prior_story(tmp_path, monkeypatch):
    from app.foundation import story_archive
    application = app(tmp_path)
    assert submit(application)
    await asyncio.shield(application._story_archive._task)
    path = tmp_path / 'archive' / 'stories.jsonl'
    original = path.read_bytes()
    real_write = os.write
    calls = []
    def partial_then_fail(descriptor, payload):
        calls.append(True)
        if len(calls) == 1:
            return real_write(descriptor, payload[:20])
        raise OSError('synthetic_disk_failure')
    monkeypatch.setattr(story_archive.os, 'write', partial_then_fail)
    assert submit(application)
    await close_story_archive(application)
    assert len(calls) == 2 and path.read_bytes() == original


@pytest.mark.asyncio
async def test_cancelled_actor_does_not_release_native_writer_or_allow_overlap(tmp_path, monkeypatch):
    from app.foundation import story_archive
    application = app(tmp_path)
    started, release = threading.Event(), threading.Event()
    calls = []
    def held_write(*args):
        calls.append(True)
        started.set()
        release.wait(5)
    monkeypatch.setattr(story_archive, '_append_private', held_write)
    assert submit(application)
    await asyncio.to_thread(started.wait, 2)
    actor = application._story_archive._task
    actor.cancel()
    await asyncio.sleep(.01)
    assert not actor.done() and not submit(application)
    assert calls == [True]
    release.set()
    await close_story_archive(application)
    assert application._story_archive._pending_count == 0
