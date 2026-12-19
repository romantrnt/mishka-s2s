"""Synthetic PCM receipts: exact produced text, ordinary names, no future parts."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.foundation.demo_story_audio import render
from app.foundation import demo_story_audio
from app.foundation.personal_story import PersonalStoryService, STORY_ID
from app.foundation.session_journal import SessionJournal
from app.foundation.visit_profile import VisitProfile
from test_personal_story_app import enter, send, start_app
from test_personal_story_service import TEXT, engine
from test_private_welcome import deadline, setup, start


async def journal_events(app, sid):
    await asyncio.gather(*(asyncio.shield(task) for task in tuple(app._journal_jobs)))
    return app._journal_snapshot(sid)['events']


def assert_storage(root, mode, events):
    if mode == 'file':
        files = list(root.glob('*.jsonl'))
        assert len(files) == 1
        assert [json.loads(line) for line in files[0].read_text().splitlines()] == events
    else:
        assert not root.exists()


def authored_fixture(monkeypatch, text):
    async def actual_renderer(engine, entry, *args, **kwargs):
        return await render(engine, {**entry, 'text': text}, *args, **kwargs)
    monkeypatch.setattr(demo_story_audio, 'render', actual_renderer)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['session', 'file'])
async def test_named_welcome_receipt_is_exact_current_validated_pcm_and_is_consumed(tmp_path, mode, caplog):
    h, provider = setup('Люси-Анна')
    root = tmp_path / 'journal'
    h.app._dialogue_journal = SessionJournal(root=root, mode=mode)
    try:
        await start(h)
        owner = h.app._private_welcomes[h.boundary.session_id]
        assert owner.journal_text == 'Привет, Люси-Анна. Я Мишка.'
        assert not any(e['kind'] == 'output' and e.get('source') == 'generated'
                       for e in await journal_events(h.app, h.boundary.session_id))
        await deadline(h)
        events = await journal_events(h.app, h.boundary.session_id)
        spoken = [e for e in events if e['kind'] == 'output' and e.get('source') == 'generated']
        assert [e['text'] for e in spoken] == provider.texts == ['Привет, Люси-Анна. Я Мишка.']
        assert h.pcm and owner.closed and owner.journal_text is None
        assert_storage(root, mode, events)
        assert 'Люси-Анна' not in caplog.text + repr(h.app.last_canonical_effects) + repr(h.state.snapshot())
        await h.send('HandsetPlaced')
        assert h.app._journal_snapshot(h.boundary.session_id)['events'] == []
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_welcome_receipt_never_survives_discard_or_records_failed_audio(tmp_path, enabled):
    h, provider = setup('Люси-Анна')
    if enabled:
        h.app._dialogue_journal = SessionJournal(root=tmp_path / 'absent', mode='session')
    try:
        provider.stage, provider.block, provider.resist = 'tts', asyncio.Event(), True
        await start(h)
        await provider.entered.wait()
        owner = h.app._private_welcomes[h.boundary.session_id]
        assert owner.journal_text is None
        await h.send('HandsetPlaced')
        provider.block.set()
        await asyncio.gather(owner.task, return_exceptions=True)
        assert owner.closed and owner.journal_text is None and not h.pcm
        assert not h.app._journal_snapshot(h.boundary.session_id)['events']
        if not enabled:
            assert not h.app._journal_visits and not h.app._journal_jobs
    finally:
        provider.block.set()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['session', 'file'])
@pytest.mark.parametrize('authored', [False, True])
async def test_named_story_receipt_contains_only_actual_accepted_text(tmp_path, mode, authored, caplog, monkeypatch):
    app = await start_app()
    root = tmp_path / 'journal'
    app._dialogue_journal = SessionJournal(root=root, mode=mode)
    try:
        await enter(app)
        state = app.canonical_runtime.sessions['story-test']
        state.display_name, state.onboarding_name_collected = 'Люси-Анна', True
        if authored:
            authored_fixture(monkeypatch, 'Сначала {name} нашла коробку. Потом друзья увидели звезду. Вместе они украсили сад.')
            story_tts_start = len(app.bounded_s2s.tts.calls)
            ready = await send(app, 'ButtonPressed', {'button_id': 1})
        else:
            assert (await send(app, 'ButtonPressed', {'button_id': 6}))['reason'] == 'personal_story_topic_requested'
            await send(app, 'ButtonReleased', {'button_id': 6})
            lease = app._active_audio['story-test']
            assert lease['content_id'] == 'PERSONAL_STORY_TOPIC'
            assert (await send(app, 'AudioCompleted', {'response_id': lease['content_id'],
                'token': lease['token'], 'generation': lease['generation'],
                'playback_id': lease['playback_id'], 'playback_lease': lease['playback_lease']}))['reason'] == 'personal_story_topic_ready'
            before = await journal_events(app, 'story-test')
            prior_outputs = {e['response_id'] for e in before if e['kind'] == 'output'}
            assert not app._personal_stories
            app.bounded_s2s.llm.text = TEXT.replace('Зайчик', 'Люси-Анна', 1)
            story_tts_start = len(app.bounded_s2s.tts.calls)
            ready = await send(app, 'SpeechReceived', text='Придумай сказку про лес')
        assert ready['reason'] == 'personal_story_ready'
        owner = app._personal_stories['story-test']
        calls = app.bounded_s2s.tts.calls[story_tts_start:]
        if not authored:
            # The preparation notice and the story own different output receipts.
            assert calls[0] == 'Хорошо, придумаю сказку про лес.'
            calls = calls[1:]
        expected = ' '.join(calls)
        events = await journal_events(app, 'story-test')
        receipt_id = owner.journal_handle['response_id']
        outputs = [e for e in events if e['kind'] == 'output' and e.get('response_id') == receipt_id
                   and e.get('source') == ('authored' if authored else 'generated')]
        assert [e.get('text') for e in outputs] == [expected]
        assert outputs[0]['state'] == 'planned'
        if not authored:
            assert receipt_id not in prior_outputs
        assert 'Люси-Анна' in expected and owner.audio is not None
        assert any(command.get('response_id') == STORY_ID for command in app.audio.commands)
        assert len(app.bounded_s2s.llm.calls) == (0 if authored else 1)
        assert_storage(root, mode, events)
        public = repr(app.last_canonical_effects) + repr(state.snapshot()) + caplog.text
        assert 'Люси-Анна' not in public
        await send(app, 'HandsetPlaced')
        assert owner.closed and not hasattr(owner, 'journal_text') and not hasattr(owner, 'journal_handle')
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('name,spoken', [('Люси-Анна', 'Люси-Анна'), ('Скажи', 'друг')])
async def test_authored_receipt_uses_actual_name_realization_and_valid_converted_part(name, spoken):
    e = engine()
    texts = []
    template = 'Сначала {name} открыл коробку. Потом друзья нашли звезду.'
    result = await render(e, {'text': template}, VisitProfile(display_name=name), 7, lambda: True, on_text=texts.append)
    assert result is not None and ' '.join(texts) == template.replace('{name}', spoken)
    assert texts == e.tts.calls
    texts.clear()
    async def invalid_voice(audio, cancelled):
        return replace(audio, samples=(float('nan'),))
    e.voice.convert_private = invalid_voice
    assert await render(e, {'text': template}, VisitProfile(display_name=name), 7, lambda: True, on_text=texts.append) is None
    assert not texts


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_authored_stream_receipt_is_produced_prefix_then_current_parts_only(tmp_path, cancel, monkeypatch):
    app = await start_app()
    app._dialogue_journal = SessionJournal(root=tmp_path / 'absent', mode='session')
    app.audio.private_pcm_stream_supported = True
    app.audio.play_pcm_stream_owned = lambda *args, **kwargs: None
    entered, release = asyncio.Event(), asyncio.Event()
    original = app.bounded_s2s.tts.synthesize
    calls = 0
    async def blocked(text, token, cancelled):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        return await original(text, token, cancelled)
    app.bounded_s2s.tts.synthesize = blocked
    try:
        await enter(app)
        state = app.canonical_runtime.sessions['story-test']
        state.display_name, state.onboarding_name_collected = 'Люси-Анна', True
        sentences = ['Люси-Анна нашла коробку.', 'Потом друзья увидели звезду.', 'Вечером сад засиял.']
        authored_fixture(monkeypatch, ' '.join(sentences))
        assert (await send(app, 'ButtonPressed', {'button_id': 1}))['reason'] == 'personal_story_ready'
        await entered.wait()
        owner = app._personal_stories['story-test']
        before = await journal_events(app, 'story-test')
        parts = [e for e in before if e['kind'] == 'output' and e.get('source') == 'authored']
        assert [e['text'] for e in parts] == sentences[:1]
        assert owner.journal_text == sentences[0] and not owner.complete
        task = owner.task
        if cancel:
            await send(app, 'HandsetPlaced')
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        events = await journal_events(app, 'story-test')
        if cancel:
            assert events == [] and owner.closed and not hasattr(owner, 'journal_text')
        else:
            parts = [e for e in events if e['kind'] == 'output' and e.get('source') == 'authored']
            assert [e['text'] for e in parts] == sentences
            assert len({e['response_id'] for e in parts}) == 1
            assert all(e['state'] == 'planned' for e in parts)
    finally:
        release.set()
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('duration', [59, 101])
async def test_genuine_receipt_requires_entire_actual_pcm_within_duration_bounds(duration):
    e, texts = engine(duration=duration), []
    service = PersonalStoryService(e)
    service.validated_text_observer = texts.append
    assert await service.render('лес', '3-5', (), 1, lambda: True) is None
    assert not texts
