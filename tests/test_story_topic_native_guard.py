"""Synthetic PCM through the real topic render, native guard and terminal caller."""
import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

from app.foundation.config import Settings
from app.foundation.personal_story import PersonalStoryService
from app.foundation.s2s import PCMPlaybackResult
from app.foundation.session_journal import SessionJournal
from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter


class Playback:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.active_token = 0
        self.complete = True
        self.validations = []

    async def play_owned_pcm(self, audio, owner_current, *, on_started=None):
        if not owner_current():
            return PCMPlaybackResult(0, 0, False, False)
        self.calls += 1
        if on_started:
            on_started()
        self.started.set()
        await self.release.wait()
        return PCMPlaybackResult(0, len(audio.samples), self.complete and owner_current(), True)

    async def stop(self):
        self.release.set()


@asynccontextmanager
async def topic(tmp_path, *, individual=True):
    app, send, _, _, _ = await _make_verified_app()
    stand = HardwareIntegrationStand(Settings(profile='mock'), background_scheduler=False)
    original_app, original_playback = stand.application, stand.playback
    native = Playback()
    try:
        state = await enter(app, send)
        app._dialogue_journal = SessionJournal(root=tmp_path / 'journal', mode='session')
        app._journal_visit('story-ctx')
        stand.application, stand.active_session_id, stand.playback = app, 'story-ctx', native
        captured = []
        port = HeadlessAudioOutput()
        port.on_asset_play = lambda *_: None
        port.on_pcm_play = lambda handle, audio: captured.append((handle, audio))
        port.on_cancel = lambda _: stand._cancel_response_audio()
        app.audio = port
        validator = app.bounded_s2s.response_validator
        normal, trusted = validator.validate, validator.validate_trusted
        async def validate(text):
            native.validations.append(('normal', text))
            return await normal(text)
        async def validate_trusted(text):
            native.validations.append(('trusted', text))
            return await trusted(text)
        validator.validate, validator.validate_trusted = validate, validate_trusted
        with patch.object(PersonalStoryService, 'capable', return_value=individual):
            result = await send('ButtonPressed', {'button_id': 6})
        assert result['reason'] == ('personal_story_topic_requested' if individual
                                   else 'personal_story_individual_unavailable')
        assert any(item.get('resolution') == 'dialogue_prompt_pcm_queued' for item in result['outputs'])
        assert len(captured) == 1
        handle, audio = captured[0]
        assert audio.samples and handle.response_id == ('PERSONAL_STORY_TOPIC' if individual else 'DIALOGUE_FINISH')
        yield stand, app, send, state, native, handle, audio
    finally:
        native.release.set()
        stand._cancel_response_audio()
        if stand._response_audio_tasks:
            await asyncio.gather(*tuple(stand._response_audio_tasks), return_exceptions=True)
        await app.shutdown_identity()
        stand.application, stand.playback = original_app, original_playback
        await stand.aclose()


@pytest.mark.asyncio
async def test_current_topic_passes_actual_native_owner_guard(tmp_path):
    async with topic(tmp_path) as (stand, _, _, state, _, handle, _):
        assert state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic'
        assert stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))


@pytest.mark.asyncio
async def test_topic_actual_native_dispatch_completes_canonical_question(tmp_path):
    async with topic(tmp_path) as (stand, app, _, state, native, handle, audio):
        playing = asyncio.create_task(stand._play_pcm_audio(handle, audio,
            identity_binding=(state.profile_ref, state.identity_request_id)))
        try:
            await asyncio.wait_for(native.started.wait(), .5)
            assert native.calls == 1
            native.release.set()
            await asyncio.wait_for(playing, 2)
            assert state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic'
            assert state.active_audio_id is None and not state.playback_lease
            assert 'story-ctx' not in app._active_audio
            assert state.scene_menu_descriptor['buttons'] == list(range(1, 8))
            await asyncio.gather(*tuple(app._journal_jobs))
            rows = app._journal_snapshot('story-ctx')['events']
            assert [row['state'] for row in rows if row['kind'] == 'playback'] == [
                'dispatch_started', 'started', 'completed']
            assert any(row.get('reason') == 'personal_story_topic_ready' for row in rows)
        finally:
            native.release.set()
            await asyncio.gather(playing, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['mode', 'substate', 'safety', 'lease', 'epoch',
    'token', 'playback', 'handset', 'hid_fault', 'session', 'content'])
async def test_topic_native_guard_keeps_all_owner_and_phase_fences(tmp_path, changed):
    async with topic(tmp_path) as (stand, app, _, state, native, handle, audio):
        if changed == 'mode': state.mode = 'root_menu'
        elif changed == 'substate': state.substate = 'scene_menu_ready'
        elif changed == 'safety': state.safety_severity = 'concern'
        elif changed == 'lease': state.playback_lease = 'replacement'
        elif changed == 'epoch': app._session_epochs['story-ctx'] = handle.generation + 1
        elif changed == 'token': app._active_audio['story-ctx']['token'] = handle.token + 1
        elif changed == 'playback': app._active_audio['story-ctx']['playback_id'] = 'replacement'
        elif changed == 'handset': state.handset = 'down'
        elif changed == 'hid_fault': stand._capture_hid_fault = 'synthetic_fault'
        elif changed == 'session': stand.active_session_id = 'another_visit'
        elif changed == 'content': state.active_audio_id = 'SECTION_ROOT'
        identity = (state.profile_ref, state.identity_request_id)
        assert not stand._pcm_owner_current(handle, identity)
        await stand._play_pcm_audio(handle, audio, identity_binding=identity)
        assert native.calls == 0


@pytest.mark.asyncio
async def test_topic_native_completion_after_back_cannot_reopen_question(tmp_path):
    async with topic(tmp_path) as (stand, app, send, state, native, handle, audio):
        playing = asyncio.create_task(stand._play_pcm_audio(handle, audio,
            identity_binding=(state.profile_ref, state.identity_request_id)))
        try:
            await asyncio.wait_for(native.started.wait(), .5)
            await send('ButtonReleased', {'button_id': 6})
            await send('ButtonPressed', {'button_id': 7})
            assert state.mode == 'root_menu'
            native.release.set()
            await asyncio.wait_for(playing, 2)
            assert state.mode == 'root_menu' and state.active_audio_id != 'PERSONAL_STORY_TOPIC'
            assert not stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
            await asyncio.gather(*tuple(app._journal_jobs))
            assert not any(row.get('reason') == 'personal_story_topic_ready'
                for row in app._journal_snapshot('story-ctx')['events'])
        finally:
            native.release.set()
            await asyncio.gather(playing, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('complete', [True, False])
async def test_unavailable_topic_native_terminal_releases_lease_after_timer_and_button_release(tmp_path, complete):
    async with topic(tmp_path, individual=False) as (stand, app, send, state, native, handle, audio):
        assert native.validations == [('normal',
            'Сейчас свою сказку придумать не получается. Выбери готовую историю.')]
        assert state.mode == 'personal_story_theme' and state.scene_menu_phase == 'ready'
        native.complete = complete
        playing = asyncio.create_task(stand._play_pcm_audio(handle, audio,
            identity_binding=(state.profile_ref, state.identity_request_id)))
        try:
            await asyncio.wait_for(native.started.wait(), .5)
            await send('ButtonReleased', {'button_id': 6})
            await send('WelcomeTimerFired')
            assert stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
            native.release.set()
            await asyncio.wait_for(playing, 2)
            assert state.mode == 'personal_story_theme' and state.scene_menu_phase == 'ready'
            assert state.active_audio_id is None and not state.playback_lease
            assert 'story-ctx' not in app._active_audio
            assert state.scene_menu_descriptor['buttons'] == list(range(1, 8))
            assert 'speech' in state.expected_inputs
            await asyncio.gather(*tuple(app._journal_jobs))
            rows = app._journal_snapshot('story-ctx')['events']
            assert [row['state'] for row in rows if row['kind'] == 'playback'] == [
                'dispatch_started', 'started', 'completed' if complete else 'failed']
        finally:
            native.release.set()
            await asyncio.gather(playing, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('changed', ['phase', 'topic', 'mode', 'safety', 'replacement'])
async def test_unavailable_topic_native_guard_rejects_other_phases_and_replaced_lease(tmp_path, changed):
    async with topic(tmp_path, individual=False) as (stand, app, send, state, native, handle, audio):
        if changed == 'phase': state.scene_menu_phase = 'narrating'
        elif changed == 'topic': state.substate = 'individual_story_topic'
        elif changed == 'mode': state.mode = 'schedule_weather'
        elif changed == 'safety': state.safety_severity = 'concern'
        elif changed == 'replacement':
            await send('ButtonReleased', {'button_id': 6})
            await send('ButtonPressed', {'button_id': 6})
            # Even if admission just recovered, finish the owned explanation first.
            assert state.active_audio_id == 'DIALOGUE_FINISH'
            assert stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
            await send('ButtonReleased', {'button_id': 6})
            await send('AudioCompleted', {**app._active_audio['story-ctx'], 'response_id': 'DIALOGUE_FINISH'})
            assert not state.playback_lease
            await send('ButtonPressed', {'button_id': 6})
            assert state.active_audio_id == 'PERSONAL_STORY_TOPIC'
        assert not stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
        await stand._play_pcm_audio(handle, audio,
            identity_binding=(state.profile_ref, state.identity_request_id))
        assert native.calls == 0


@pytest.mark.asyncio
async def test_unavailable_topic_native_completion_after_back_preserves_root(tmp_path):
    async with topic(tmp_path, individual=False) as (stand, app, send, state, native, handle, audio):
        playing = asyncio.create_task(stand._play_pcm_audio(handle, audio,
            identity_binding=(state.profile_ref, state.identity_request_id)))
        try:
            await asyncio.wait_for(native.started.wait(), .5)
            await send('ButtonReleased', {'button_id': 6})
            await send('ButtonPressed', {'button_id': 7})
            native.release.set()
            await asyncio.wait_for(playing, 2)
            assert state.mode == 'root_menu' and state.active_audio_id != 'DIALOGUE_FINISH'
            assert not stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
        finally:
            native.release.set()
            await asyncio.gather(playing, return_exceptions=True)


@pytest.mark.asyncio
async def test_dialogue_finish_existing_root_owner_remains_allowed(tmp_path):
    async with topic(tmp_path, individual=False) as (stand, _, _, state, _, handle, _):
        state.mode = 'root_menu'
        assert stand._pcm_owner_current(handle, (state.profile_ref, state.identity_request_id))
