"""Synthetic native PCM answers retain only their exact naturally finished prompt."""
import asyncio
from contextlib import asynccontextmanager

import numpy as np
import pytest

from app.foundation.domain import Event
from app.foundation.s2s import STTResult
from test_game_prompt_capture_continuity import complete, completions
from test_headless_capture_discontinuity import frames
from test_name_hint_capture_continuity import name_capture, playback_started


def sync_sequence(h, stand):
    h.seq = max(h.seq, h.app.sessions.get(h.sid).last_sequence,
                stand.device_sequence, stand.adapter._last_received_sequence,
                *h.state.last_sequence_by_source.values())
    stand.device_sequence = stand.adapter._last_received_sequence = h.seq


async def key(h, stand, button):
    sync_sequence(h, stand)
    await h.button(button)
    await h.release(button)
    sync_sequence(h, stand)


@asynccontextmanager
async def prompt_capture(kind):
    async with name_capture(hint=False) as (h, stand, _):
        await complete(h, stand)  # The question ends before the optional hint can be due.
        if kind == 'name':
            # Exercise the actual hint after a quiet interval, not the preceding open input.
            assert h.state.active_audio_id is None and stand._headless_audio_accepting()
            h.clock[0] += 5.2
            await h.app.expire_engagement_sessions()
            await h.app.flush_dialogue_hints()
        if kind != 'name':
            await key(h, stand, 7)
            await complete(h, stand)
            await key(h, stand, 4)
            await complete(h, stand)
            await h.send('ExhibitionOnboardingComplete')
            await key(h, stand, 2)
            await key(h, stand, 7)
            assert h.state.mode == 'root_menu'
            if h.state.active_audio_id != 'PHRASE_008':
                # Explicit replay also uses the full root prompt on older builds.
                await h.narrate()
            if kind == 'root_short':
                await playback_started(h)
                await complete(h, stand)
                await key(h, stand, 2)
                await key(h, stand, 7)
        expected = {'name': 'NAME_BUTTON_HINT', 'root_full': 'PHRASE_008',
                    'root_short': 'SECTION_ROOT'}[kind]
        assert h.state.active_audio_id == expected and h.state.audio_status == 'queued'
        sync_sequence(h, stand)
        yield h, stand


@asynccontextmanager
async def held_answer(h, kind, wait_at):
    entered, release = asyncio.Event(), asyncio.Event()
    recognized, safety_checks, updates = [], [], []
    text = 'Меня зовут Рома' if kind == 'name' else 'Открой меню игр'
    original = h.app.safety_classifier.classify

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            recognized.append(audio.samples)
            if wait_at == 'stt':
                entered.set()
                await release.wait()
            return STTResult(text, .99, 0.)

    async def classify(value, **kwargs):
        safety_checks.append(value)
        if wait_at == 'safety' and len(safety_checks) == 1:
            entered.set()
            await release.wait()
        return await original(value, **kwargs)

    async def update(_sid, result):
        updates.append(result['reason'])

    h.app.s2s_audio.recognizer = Recognizer()
    h.app.safety_classifier.classify = classify
    h.app.audio_update_hook = update
    try:
        yield entered, release, recognized, safety_checks, updates
    finally:
        release.set()
        await asyncio.wait_for(completions(h), 3)


async def utterance(stand):
    await frames(stand, .25, 12)
    await frames(stand, 0., 18)


def assert_answer(h, kind, updates):
    if kind == 'name':
        assert updates == ['exhibition_age_question_started']
        assert h.state.display_name == 'Рома' and h.state.mode == 'exhibition_age_prompt'
    else:
        assert updates == ['voice_open_activity']
        assert h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['name', 'root_full', 'root_short'])
@pytest.mark.parametrize('wait_at', ['stt', 'safety'])
async def test_exact_native_answer_survives_its_natural_prompt_completion(kind, wait_at):
    async with prompt_capture(kind) as (h, stand):
        async with held_answer(h, kind, wait_at) as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(recognized) == 1 and not updates
            await playback_started(h)
            await complete(h, stand)
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert len(checks) == 1  # Natural completion never bypasses input safety.
            assert_answer(h, kind, updates)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['name', 'root_full', 'root_short'])
@pytest.mark.parametrize('boundary', ['unchanged', 'failed', 'button'])
async def test_pending_native_answer_accepts_unchanged_but_rejects_replaced_owner(kind, boundary):
    async with prompt_capture(kind) as (h, stand):
        async with held_answer(h, kind, 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(recognized) == len(checks) == 1
            if boundary == 'failed':
                await complete(h, stand, failed=True)
            elif boundary == 'button':
                await key(h, stand, 5 if kind == 'name' else 2)
            release.set()
            await asyncio.wait_for(completions(h), 3)
            if boundary == 'unchanged':
                assert_answer(h, kind, updates)
            else:
                assert not updates
                assert h.state.display_name is None
                assert h.state.mode != 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['root_full', 'root_short'])
async def test_native_root_answer_preserves_prefix_across_natural_completion(kind):
    async with prompt_capture(kind) as (h, stand):
        async with held_answer(h, kind, 'stt') as (entered, release, recognized, checks, updates):
            await playback_started(h)
            sync_sequence(h, stand)
            await frames(stand, .125, 4)  # Below confirmed-speech threshold: no interruption.
            assert h.state.audio_status == 'playing'
            assert h.app.s2s_audio.ingress[h.sid].buffer.chunk(0).samples == (.125,) * 2048
            await complete(h, stand)
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert len(recognized) == len(checks) == 1
            expected = np.asarray([.125] * 2048 + [.25] * 6144, dtype='<f4')
            actual = np.asarray(recognized[0][:len(expected)], dtype='<f4')
            assert actual.tobytes() == expected.tobytes()
            assert_answer(h, kind, updates)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['root_full', 'root_short'])
@pytest.mark.parametrize('fault', ['profile', 'reset', 'replacement', 'handset', 'latest_sequence'])
async def test_finished_root_receipt_never_revives_a_superseded_capture(kind, fault):
    async with prompt_capture(kind) as (h, stand):
        async with held_answer(h, kind, 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(recognized) == len(checks) == 1
            await playback_started(h)
            await complete(h, stand)
            if fault == 'profile':
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            elif fault == 'reset':
                stand.native_echo.resets += 1
            elif fault == 'replacement':
                # A newer full announcement in this same root mode owns a new lease.
                await h.narrate()
                await playback_started(h)
                await complete(h, stand)
            elif fault == 'handset':
                await h.send('HandsetPlaced')
            elif fault == 'latest_sequence':
                sync_sequence(h, stand)
                h.seq += 1
                newer = await h.app.receive_async(Event('SpeechReceived', h.sid, h.seq, 100.,
                    'uart_audio', {}, 'newer-root-answer', h.clock[0]), 'Просто проверка')
                assert newer['reason'] != 'stale_sequence'
                assert h.state.last_sequence_by_source['uart_audio'] == h.seq
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert not updates
            state = h.app.canonical_runtime.sessions.get(h.sid)
            assert state is None or state.mode != 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['root_full', 'root_short'])
async def test_exact_root_terminal_is_visible_before_observation_and_cannot_be_replayed(kind):
    async with prompt_capture(kind) as (h, stand):
        owner = stand._headless_frame_owner()[1]
        lease = h.app._active_audio[h.sid]
        payload = {'response_id': lease['content_id'], **{key: lease[key]
            for key in ('token', 'generation', 'playback_id', 'playback_lease')}}
        before = getattr(h.state, '_root_menu_audio_completed', None)
        version = h.state.state_version
        await h.send('AudioCompleted', {**payload, 'playback_lease': 'stale-root-lease'})
        assert h.state.state_version == version and h.app._active_audio[h.sid] is lease
        assert getattr(h.state, '_root_menu_audio_completed', None) == before
        assert owner() and not owner.root_capture_current()

        timeout = h.app._audio_timeout_tasks[h.sid]
        observations = []

        def observe(snapshot, event):
            if event.event_type == 'AudioCompleted':
                observations.append((owner(), owner.root_capture_current(),
                    h.sid in h.app._active_audio, h.sid in h.app._audio_timeout_tasks, lease['status']))

        h.app.technical_state_observer = observe
        await complete(h, stand)
        await asyncio.sleep(0)
        assert observations == [(True, True, False, False, 'finished')]
        assert timeout.done() and timeout.cancelled()
        receipt = h.state._root_menu_audio_completed
        version = h.state.state_version
        await h.send('AudioCompleted', payload)
        assert h.state.state_version == version and h.state._root_menu_audio_completed == receipt
        assert observations == [(True, True, False, False, 'finished')]

        await h.narrate()
        replacement = h.app._active_audio[h.sid]
        version = h.state.state_version
        await h.send('AudioCompleted', payload)
        assert h.state.state_version == version and h.app._active_audio[h.sid] is replacement
        assert h.state._root_menu_audio_completed == receipt and not owner.root_capture_current()


@pytest.mark.asyncio
async def test_tutorial_phrase_008_does_not_issue_a_root_answer_receipt():
    async with name_capture(hint=False) as (h, stand, _):
        await key(h, stand, 7)
        await complete(h, stand)
        await key(h, stand, 4)
        await complete(h, stand)
        await h.send('ExhibitionOnboardingComplete')
        assert h.state.mode == 'exhibition_menu_tutorial_buttons'
        assert h.state.active_audio_id == 'SECTION_ROOT'
        await complete(h, stand)
        assert h.state.active_audio_id == 'PHRASE_008'
        owner = stand._headless_frame_owner()[1]
        await complete(h, stand)
        assert h.state.mode == 'exhibition_menu_wave'
        assert getattr(h.state, '_root_menu_audio_completed', None) is None
        assert not owner.root_capture_current()
