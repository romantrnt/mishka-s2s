"""Opt-in local story archive. No visit identifiers, reader, web view or network."""
from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat


_THEMES = {'dinosaurs': 'dinosaurs', 'динозавры': 'dinosaurs', 'космос': 'space',
           'space': 'space', 'лес': 'forest', 'forest': 'forest',
           'дружелюбные машины': 'cars', 'cars': 'cars', 'море': 'sea', 'sea': 'sea'}
_BANDS = {'1-3', '3-5', '4-5', '5-7', '6-7'}
_WORDS = re.compile(r'[A-Za-zА-Яа-яЁё]+(?:-[A-Za-zА-Яа-яЁё]+)*')
_PRIVATE = re.compile(
    r'\d|[@<>`{}\[\]_/\\]|https?\s*:|www\.|'
    r'\b(?:uid|uuid|rfid|token|password|session_id|profile_id|'
    r'телефон\w*|почт\w*|номер\w*|email|e-mail|phone\w*|telephone\w*|address\w*|contact\w*|'
    r'адрес\w*|улиц\w*|проспект\w*|переул\w*|фамили\w*|отчеств\w*|'
    r'паспорт\w*|парол\w*|контакт\w*|диагноз\w*|лекарств\w*|таблет\w*|'
    r'лечени\w*|лечить|болезн\w*|болит|болен|больна|укол\w*|процедур\w*|'
    r'больниц\w*|клиник\w*|поликлин\w*|врач\w*|доктор\w*|медсестр\w*)\b|'
    r'\b(?:диабет\w*|инсулин\w*|медицин\w*|ортопед\w*|неврол\w*|хирург\w*|'
    r'перелом\w*|операци\w*|аллерги\w*|астм\w*|онколог\w*|аденовирус\w*|эпилепс\w*|'
    r'стоматол\w*|логопед\w*|психолог\w*|нейропсих\w*|diagnos\w*|medicin\w*|'
    r'doctor\w*|clinic\w*|hospital\w*|treatment\w*|insulin\w*|diabet\w*)\b|'
    r'\b(?:меня зовут|я живу|моя фамилия)\b', re.I)
_CASES = {'nomn': 'слушатель', 'gent': 'слушателя', 'datv': 'слушателю',
          'accs': 'слушателя', 'ablt': 'слушателем', 'loct': 'слушателе'}
_CHARACTERS = {'nomn': 'персонаж', 'gent': 'персонажа', 'datv': 'персонажу',
               'accs': 'персонажа', 'ablt': 'персонажем', 'loct': 'персонаже'}


def _safe_inputs(value):
    """Persist actual checked motifs, never the full prompting/profile mapping."""
    from .story_creative_context import SAFE_CREATIVE_INTERESTS, sanitize_creative_input
    if type(value) is not dict:
        return None
    theme, profile, session = (value.get(key) for key in ('theme', 'profile', 'session'))
    if not all(type(part) is dict for part in (theme, profile, session)):
        return None
    bucket, band = theme.get('bucket'), profile.get('age_band')
    if type(bucket) is not str or bucket not in _THEMES or type(band) is not str or band not in _BANDS:
        return None
    def motifs(items):
        result = []
        for item in items[:12] if type(items) in (tuple, list) else ():
            safe = sanitize_creative_input(item)
            if safe and safe not in result:
                result.append(safe)
        return result
    interests = profile.get('interests')
    interests = list(dict.fromkeys(item for item in interests[:4]
                     if type(item) is str and item in SAFE_CREATIVE_INTERESTS)) if type(interests) in (list, tuple) else []
    return {'theme': {'bucket': _THEMES[bucket], 'motifs': motifs(theme.get('motifs'))},
            'profile': {'age_band': band, 'interests': interests},
            'session': {'motifs': motifs(session.get('motifs'))}}


def _anonymize(title, text, listener_name, *, generic_people=True):
    # The render already passed normal safety validation. This separate local
    # privacy pass must not call a provider or affect spoken story delivery.
    from .word_game import _morphology
    if _PRIVATE.search(title + ' ' + text) or any(ord(char) < 32 and char not in '\n\t' for char in title + text):
        return None
    morph = _morphology()
    if morph is None:
        return None  # Cannot establish name forms; keep the story only in RAM.
    name = listener_name.casefold().replace('ё', 'е').strip()
    if name and (len(name) > 40 or _WORDS.fullmatch(name) is None):
        return None
    listener_forms = {name: 'nomn'} if name else {}
    if name:
        for component in name.split('-'):
            listener_forms[component] = 'nomn'
            for parsed in morph.parse(component):
                # Include guessed declensions for uncommon authorized names.
                if parsed.tag.POS in {'NOUN', 'ADJF'}:
                    for form in parsed.lexeme:
                        listener_forms.setdefault(form.word.replace('ё', 'е'), form.tag.case or 'nomn')
    stems = [part.rstrip('аяеёийь') for part in name.split('-')] if name else []
    def replace_word(match):
        word = match[0]
        normalized = word.casefold().replace('ё', 'е')
        components = normalized.split('-')
        cases = [listener_forms[part] for part in components if part in listener_forms]
        if cases and len(cases) == len(components):
            replacement = _CASES.get(cases[0], 'слушатель')
        else:
            if cases or any(len(stem) >= 3 and part.startswith(stem) for stem in stems for part in components):
                raise ValueError('story_archive_uncertain_listener_form')
            if not generic_people:
                return word  # Motifs already passed the closed creative vocabulary.
            if word[0].islower():
                from .story_creative_context import sanitize_creative_input
                if sanitize_creative_input(word):
                    return word  # e.g. lowercase котов is also parsed as a surname.
            parses = morph.parse(word)
            named = [part for part in parses if part.is_known and part.score >= .2
                     and any(tag in part.tag for tag in ('Name', 'Surn', 'Patr'))]
            if not named:
                return word  # Invented fictional names are not private identity.
            replacement = _CHARACTERS.get(named[0].tag.case, 'персонаж')
        prefix = match.string[:match.start()].rstrip()
        return replacement.capitalize() if word[0].isupper() and (not prefix or prefix[-1] in '.!?…') else replacement
    return _WORDS.sub(replace_word, title), _WORDS.sub(replace_word, text)


def _private_directory(root):
    # Descriptor walk rejects symlinks in every parent, including concurrent creation.
    parts = Path(os.path.abspath(root)).parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(parts[0], flags)
    try:
        for part in parts[1:]:
            try:
                next_descriptor = os.open(part, flags, dir_fd=descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                next_descriptor = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError('story_archive_directory_not_private')
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _append_private(root, payload):
    directory = _private_directory(root)
    try:
        descriptor = os.open('stories.jsonl', os.O_RDWR | os.O_APPEND | os.O_CREAT |
                             os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=directory)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise PermissionError('story_archive_file_not_private')
            if info.st_size and os.pread(descriptor, 1, info.st_size - 1) != b'\n':
                raise ValueError('story_archive_incomplete_file')
            try:
                pending = memoryview(payload)
                while pending:
                    written = os.write(descriptor, pending)
                    if written <= 0:
                        raise OSError('story_archive_write_incomplete')
                    pending = pending[written:]
                os.fsync(descriptor)
            except BaseException:
                os.ftruncate(descriptor, info.st_size)
                raise
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)


def _save(root, record, listener_name):
    record['creative_inputs'] = _safe_inputs(record['creative_inputs'])
    if record['creative_inputs'] is None:
        return
    safe = _anonymize(record['title'], record['text'], listener_name)
    if safe is None:
        return
    record['title'], record['text'] = safe
    # A common animal noun can also be the listener's name (e.g. Лев).
    for group in ('theme', 'session'):
        phrases = record['creative_inputs'][group]['motifs']
        for index, phrase in enumerate(phrases):
            safe_phrase = _anonymize('', phrase, listener_name, generic_people=False)
            if safe_phrase is None:
                return
            phrases[index] = safe_phrase[1]
    payload = (json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
    if len(payload) <= 32_000:
        _append_private(root, payload)


class _StoryArchive:
    MAX_PENDING = 4

    def __init__(self, root):
        self._root = root
        self._pending = deque()
        self._pending_count = 0
        self._task = None
        self._closed = False

    def submit(self, record, listener_name):
        if self._closed or self._pending_count >= self.MAX_PENDING:
            return False
        loop = asyncio.get_running_loop()
        self._pending.append((record, listener_name))
        self._pending_count += 1
        if self._task is None:
            self._task = loop.create_task(self._drain(), name='mishka-story-archive-write')
        return True

    async def _drain(self):
        try:
            while self._pending:
                record, listener_name = self._pending.popleft()
                operation = asyncio.create_task(asyncio.to_thread(_save, self._root, record, listener_name))
                try:
                    # A cancelled coroutine must not release its single writer
                    # slot while the native file operation is still running.
                    while not operation.done():
                        try:
                            await asyncio.shield(operation)
                        except asyncio.CancelledError:
                            self._closed = True
                    operation.result()
                except Exception:
                    pass  # Private content/paths never enter operational logs.
                finally:
                    self._pending_count -= 1
        finally:
            self._task = None

    async def close(self):
        self._closed = True
        if self._task is not None:
            await asyncio.shield(self._task)


def enqueue_created_story(app, owner, *, source, title, text, creative_inputs, listener_name=''):
    """Call synchronously once after complete validated generation and current guard.

    True means admitted to the bounded background queue, not persisted. An
    unavailable/private-uncertain record is dropped without changing playback.
    """
    try:
        settings = app.settings
        if (getattr(settings, 'story_archive_mode', 'off') != 'file' or source != 'individual'
                or getattr(app, '_identity_shutdown', False) or getattr(app, '_story_archive_closed', False)
                or owner.closed or owner.failed or getattr(owner, '_story_archive_reserved', False)):
            return False
        if (type(title) is not str or not title.strip() or len(title) > 160
                or type(text) is not str or not text.strip() or len(text) > 6000
                or type(listener_name) is not str or len(listener_name) > 40):
            return False
        # Bound and copy only the agreed fields. No raw context/profile mapping
        # or mutable owner reference may reach the background queue.
        if type(creative_inputs) is not dict:
            return False
        copied = {}
        for group, fields in (('theme', ('bucket', 'motifs')), ('profile', ('age_band', 'interests')),
                              ('session', ('motifs',))):
            item = creative_inputs.get(group)
            if type(item) is not dict:
                return False
            copied[group] = {}
            for key in fields:
                value = item.get(key)
                if key in {'bucket', 'age_band'}:
                    copied[group][key] = value if type(value) is str and len(value) <= 40 else None
                else:
                    copied[group][key] = [part for part in value[:12]
                                         if type(part) is str and len(part) <= 80] if type(value) in (list, tuple) else []
        archive = getattr(app, '_story_archive', None)
        if archive is None:
            archive = app._story_archive = _StoryArchive(settings.story_archive_dir)
        admitted = archive.submit({'version': 1, 'source': 'individual',
            'created_at': datetime.now(timezone.utc).isoformat(), 'title': title, 'text': text,
            'creative_inputs': copied}, listener_name)
        if admitted:
            owner._story_archive_reserved = True
        return admitted
    except (Exception, asyncio.CancelledError):
        return False


async def close_story_archive(app):
    app._story_archive_closed = True
    archive = getattr(app, '_story_archive', None)
    if archive is not None:
        await archive.close()
