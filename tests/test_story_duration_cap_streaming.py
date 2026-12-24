"""Streaming stories must never emit partial audio from an over-cap or under-min draft."""
import asyncio
from dataclasses import replace
import json
import re

import pytest

from app.foundation import personal_story
from app.foundation.personal_story import DURATION_BOUNDS, PersonalStoryService, STORY_ID
from app.foundation.s2s import AudioChunk
from app.foundation.stand import HeadlessAudioOutput
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter
from test_personal_story_service import PLOT_SENTENCES, engine


def _plot_for_band(band: str, count: int) -> dict[str, str]:
    keys = ('setting', 'problem', 'attempt', 'resolution')
    if band == '5-7':
        # Pad 5-7 cleanly above its 1260-char floor using valid short sentences.
        return {key: ' '.join((part * 2)[:count]) for key, part in zip(keys, PLOT_SENTENCES)}
    return {key: ' '.join(part[:count]) for key, part in zip(keys, PLOT_SENTENCES)}


def _chars(text: str) -> int:
    return len(' '.join(re.findall(r'[а-яё]+', text, re.I)))


def _wire_story(plot: dict[str, str], band: str) -> str:
    lower, upper = DURATION_BOUNDS[band]
    return json.dumps({
        'title': 'Цветок',
        'plot': plot,
        'age_band': band,
        'estimated_duration_sec': (lower + upper) // 2,
        'safety_tags': ['safe'],
        'ending_state': 'safe_resolved',
    }, ensure_ascii=False)


def _streaming_story_engine(band: str, draft1_sec: float | str, draft2_sec: float):
    """Build a synthetic engine with realistic per-character C21 pacing."""
    first_count = 7 if band != '5-7' else 9
    second_count = 5 if band != '5-7' else 7
    plots = [_plot_for_band(band, first_count), _plot_for_band(band, second_count)]
    texts = [' '.join(plot.values()) for plot in plots]
    totals = [_chars(text) for text in texts]
    e = engine(band=band, text=texts[0])
    block_indices: dict[int, int] = {}

    async def generate(messages, request_id, cancelled):
        e.llm.calls.append(messages)
        idx = min(len(e.llm.calls) - 1, 1)
        yield _wire_story(plots[idx], band)

    async def synthesize(block, token, cancelled):
        e.tts.calls.append(block)
        draft = len(e.llm.calls)
        block_idx = block_indices.get(draft, 0)
        block_indices[draft] = block_idx + 1
        total_chars = totals[min(draft - 1, 1)]
        block_chars = _chars(block) + (1 if block_idx > 0 else 0)
        if draft == 1:
            if draft1_sec == 'slow_tail':
                # First 2 blocks pace at 93s; remaining blocks slow to 113s (~107.2s total).
                pace = 93.0 if block_idx < 2 else 113.0
                seconds = pace * block_chars / total_chars
            else:
                seconds = float(draft1_sec) * block_chars / total_chars
        else:
            seconds = float(draft2_sec) * block_chars / total_chars
        sample_count = max(1, round(seconds * 1000))
        marker = 0.01 * draft
        return AudioChunk((marker,) * sample_count, 1000, token)

    e.llm.stream_story = generate
    e.tts.synthesize = synthesize
    return e, plots, texts


@pytest.mark.asyncio
async def test_slow_c21_107s_stream_repairs_before_first_chunk_and_finishes_complete(caplog):
    e, _, texts = _streaming_story_engine('3-5', 107.2, 80.0)
    published: list[AudioChunk] = []
    spoken: list[str] = []
    audio = await PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True,
        on_chunk=published.append, on_text=spoken.append,
    )
    assert audio is not None, 'over-cap 107.2s streaming draft must repair instead of truncating'
    assert 60000 <= audio.duration_ms <= 100000
    assert len(e.llm.calls) == 2
    assert published and all(set(part.samples) == {0.02} for part in published)
    assert sum(len(part.samples) for part in published) == len(audio.samples)
    assert ' '.join(spoken) == texts[1]
    logs = [
        json.loads(r.getMessage().removeprefix('personal_story '))
        for r in caplog.records if r.name == 'mishka.personal_story'
    ]
    reasons = [row['reason'] for row in logs]
    assert 'duration_projection' in reasons
    assert 'stream_ready' in reasons
    assert reasons[-1] == 'ready'
    stream_row = next(row for row in logs if row['reason'] == 'stream_ready')
    assert 'projected_duration_sec' in stream_row and stream_row['projected_duration_sec'] <= 100.0
    assert texts[0] not in caplog.text and texts[1] not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('band,draft1,draft2', [
    ('1-3', 75.5, 56.0),
    ('3-5', 102.5, 80.0),
    ('3-5', 'slow_tail', 80.0),
    ('5-7', 161.0, 120.0),
])
async def test_borderline_overcap_and_slow_tail_streaming_never_truncates(band, draft1, draft2):
    lower, upper = DURATION_BOUNDS[band]
    e, _, texts = _streaming_story_engine(band, draft1, draft2)
    published: list[AudioChunk] = []
    audio = await PersonalStoryService(e).render(
        'лес', band, (), 1, lambda: True, on_chunk=published.append,
    )
    assert audio is not None
    assert lower * 1000 <= audio.duration_ms <= upper * 1000
    assert len(e.llm.calls) == 2
    assert published and all(set(part.samples) == {0.02} for part in published)
    assert sum(len(part.samples) for part in published) == len(audio.samples)
    assert texts[1] in ' '.join(e.tts.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario', ['both_overcap_107s', 'too_short_52s'])
async def test_unrepairable_overcap_and_short_streaming_drafts_emit_zero_chunks(scenario):
    if scenario == 'both_overcap_107s':
        e, _, _ = _streaming_story_engine('3-5', 107.2, 106.0)
        expected_llm_calls = 2
    else:
        e, _, _ = _streaming_story_engine('3-5', 52.0, 52.0)
        expected_llm_calls = 1
    published: list[AudioChunk] = []
    audio = await PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=published.append,
    )
    assert audio is None
    assert published == [], 'unplayable draft must emit zero chunks so the child gets honest fallback'
    assert len(e.llm.calls) == expected_llm_calls


@pytest.mark.asyncio
@pytest.mark.parametrize('duration_sec', [60.5, 98.5])
async def test_valid_borderline_streaming_stories_complete_without_rewrite(duration_sec):
    e, _, _ = _streaming_story_engine('3-5', duration_sec, 80.0)
    published: list[AudioChunk] = []
    audio = await PersonalStoryService(e).render(
        'лес', '3-5', (), 1, lambda: True, on_chunk=published.append,
    )
    assert audio is not None
    assert len(e.llm.calls) == 1, 'valid borderline story inside bounds must not waste a rewrite'
    assert 60000 <= audio.duration_ms <= 100000
    assert published and all(set(part.samples) == {0.01} for part in published)
    assert sum(len(part.samples) for part in published) == len(audio.samples)


@pytest.mark.asyncio
@pytest.mark.parametrize('second_draft_sec,expect_success', [(80.0, True), (107.2, False)])
async def test_actual_app_separates_ack_start_and_ending_across_duration_repair(
    monkeypatch, caplog, second_draft_sec, expect_success,
):
    clock = [100.0]
    monkeypatch.setattr(personal_story, 'monotonic', lambda: clock[0], raising=False)
    app, send, _, _, _ = await _make_verified_app()
    port, streams = HeadlessAudioOutput(), []
    port.on_asset_play = lambda *_: None
    port.on_cancel = lambda *_: None
    port.on_pcm_play = lambda *_: None
    port.on_pcm_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream, on_cue))
    app.audio = port

    e, _, _ = _streaming_story_engine('3-5', 107.2, second_draft_sec)
    raw_generate = e.llm.stream_story
    raw_synthesize = e.tts.synthesize

    async def timed_generate(messages, request_id, cancelled, *, age_band=None):
        clock[0] += 0.5
        async for part in raw_generate(messages, request_id, cancelled):
            yield part

    async def timed_synthesize(block, token, cancelled):
        clock[0] += 0.2
        return await raw_synthesize(block, token, cancelled)

    app.bounded_s2s.llm.stream_story_for_age = timed_generate
    app.bounded_s2s.tts.synthesize = timed_synthesize
    try:
        state = await enter(app, send)
        result = await send('SpeechReceived', {}, 'Придумай сказку про белую сову')
        logs = [
            json.loads(r.getMessage().removeprefix('personal_story '))
            for r in caplog.records if r.name == 'mishka.personal_story'
        ]
        if expect_success:
            assert result['reason'] == 'personal_story_ready'
            assert state.mode == 'personal_story_playing'
            owner = app._personal_stories['story-ctx']
            assert owner.streaming
            assert owner.task is not None
            await asyncio.wait_for(owner.task, 3)
            assert owner.complete and not owner.failed
            assert owner.audio is not None and 60000 <= owner.audio.duration_ms <= 100000
            assert all(set(part.samples) == {0.02} for part in owner.parts)
            # Re-read logs after background render finishes.
            logs = [
                json.loads(r.getMessage().removeprefix('personal_story '))
                for r in caplog.records if r.name == 'mishka.personal_story'
            ]
            ack_row = next(row for row in logs if row['stage'] == 'prepare' and row['reason'] == 'ack_done')
            start_row = next(row for row in logs if row['stage'] == 'pcm' and row['reason'] == 'stream_ready')
            end_row = next(row for row in logs if row['stage'] == 'pcm' and row['reason'] == 'ready')
            assert ack_row['elapsed_ms'] <= start_row['elapsed_ms'] <= end_row['elapsed_ms']
            assert 60.0 <= end_row['samples'] / end_row['rate'] <= 100.0
            handle, stream, on_cue = streams[-1]
            consumed = [part async for part, _ in stream]
            on_cue(())
            assert sum(len(part.samples) for part in consumed) == len(owner.audio.samples)
            current = dict(app._active_audio['story-ctx'])
            await send('AudioCompleted', {**current, 'response_id': STORY_ID})
            assert state.mode == 'root_menu' and not app._personal_stories
        else:
            assert result['reason'] == 'personal_story_unavailable'
            assert state.mode != 'personal_story_playing'
            assert not streams, 'unrepairable over-cap story must never start streaming playback'
            assert not app._personal_stories
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('pause_at_prefix', [False, True])
async def test_real_stream_late_failure_cannot_be_a_successful_story_terminal(pause_at_prefix):
    """The actual application and stream owner use only synthetic model/PCM/sink."""
    app, send, _, _, _ = await _make_verified_app()
    port, streams, assets = HeadlessAudioOutput(), [], []
    port.on_asset_play = lambda response_id, *_: assets.append(response_id)
    port.on_cancel = lambda *_: None
    port.on_pcm_play = lambda *_: None
    port.on_pcm_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream, on_cue))
    app.audio = port
    e, _, texts = _streaming_story_engine('3-5', 75.0, 80.0)
    story_chars = _chars(texts[0])
    original_synth = app.bounded_s2s.tts.synthesize
    tail_gate, release = asyncio.Event(), asyncio.Event()
    blocks = 0

    async def stream_story(messages, request_id, cancelled, *, age_band=None):
        async for part in e.llm.stream_story(messages, request_id, cancelled):
            yield part

    async def variable_pcm(block, token, cancelled):
        nonlocal blocks
        if block not in texts[0]:
            return await original_synth(block, token, cancelled)
        index = blocks
        blocks += 1
        chars = _chars(block) + bool(index)
        if index == 3:
            # At this point the actual renderer has admitted its first prefix.
            tail_gate.set()
            await release.wait()
        if index >= 3 and pause_at_prefix:
            # A large, finite block crosses the aggregate cap immediately.
            # No later PCM will be available beyond the paused checkpoint.
            size = 80000
        else:
            pace = 75 if index < 3 else 145
            size = max(1, round(pace * chars / story_chars * 1000))
        return AudioChunk((.01,) * size, 1000, token)

    app.bounded_s2s.llm.stream_story_for_age = stream_story
    app.bounded_s2s.tts.synthesize = variable_pcm
    consumed = []

    async def complete(response_id):
        current = dict(app._active_audio['story-ctx'])
        return await send('AudioCompleted', {**current, 'response_id': response_id})

    try:
        state = await enter(app, send)
        result = await send('SpeechReceived', {}, 'Придумай сказку про белую сову')
        assert result['reason'] == 'personal_story_ready'
        await asyncio.wait_for(tail_gate.wait(), 3)
        owner = app._personal_stories['story-ctx']
        assert owner.streaming and not owner.complete and not owner.failed
        handle, stream, on_cue = streams[-1]
        on_cue(())
        current = dict(app._active_audio['story-ctx'])
        await send('AudioStarted', {**current, 'response_id': STORY_ID})
        # The isolated sink has actually received every currently playable
        # prefix block, not merely a fabricated duration/checkpoint.
        for _ in range(len(owner.parts)):
            part, _ = await anext(stream)
            consumed.append(part)
        checkpoint_ms = sum(len(part.samples) for part in consumed)
        assert 0 < checkpoint_ms < 60000
        if pause_at_prefix:
            port.on_pause = lambda: {'story_id': STORY_ID, 'offset_ms': checkpoint_ms}
            await send('ButtonPressed', {'button_id': 6})
            await complete('PHRASE_062')
            await send('ButtonReleased', {'button_id': 6})
            assert state.mode == 'story_paused' and owner.checkpoint_ms == checkpoint_ms
            await stream.aclose()
            release.set()
            assert await asyncio.wait_for(owner.task, 3) is None
            assert owner.complete and owner.failed and owner.available_samples == checkpoint_ms
            await send('ButtonPressed', {'button_id': 6})
            result = await complete('PHRASE_064')
            # No completed shortcut at the end of a failed draft's prefix.
            assert result['reason'] == 'personal_story_unavailable'
            assert state.mode == 'fixed_story_menu' and len(streams) == 1
        else:
            release.set()
            with pytest.raises(RuntimeError, match='personal_story_stream_failed'):
                async for part, _ in stream:
                    consumed.append(part)
            await asyncio.wait_for(owner.task, 3)
            assert owner.complete and owner.failed
            result = await send('AudioFailed', {**current, 'response_id': STORY_ID})
            assert result['reason'] == 'personal_story_playback_failed'
            assert state.mode == 'root_menu'
        assert assets.count('PHRASE_080') == 1
        assert state.dialogue_memory.last_story['outcome'] == 'failed'
        assert state.dialogue_memory.last_story['playback_completed'] is False
        assert not app._personal_stories
    finally:
        release.set()
        await app.shutdown_identity()
