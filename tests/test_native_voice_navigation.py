"""Child capture admission/queue/VAD/STT/app path; synthetic speech, no devices."""
import asyncio
from dataclasses import replace

import pytest

from app.foundation.adapters import RecordingAudio
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_safety import InputSafetyDecision
from app.foundation.s2s import EnergyVADAdapter, STTResult
from app.foundation.stand import HardwareIntegrationStand


class Speech:
    def __init__(self, text):
        self.text = text
        self.calls = 0
        self.entered = asyncio.Event()
        self.release = None

    async def transcribe(self, audio, cancelled):
        self.calls += 1
        self.entered.set()
        if self.release is not None:
            await self.release.wait()
        return STTResult(self.text, .99, .1)


async def setup(text):
    stand = HardwareIntegrationStand(Settings(profile='mock', runtime_mode='clinical'),
                                     background_scheduler=False)
    app, sid = stand.application, stand.active_session_id
    await app.receive_async(Event('HandsetLifted', sid, 1, 1., 'native-test', {}, 'lift'))
    app._cancel_welcome_timer(sid)
    state = app.canonical_runtime.sessions[sid]
    state.mode = app.sessions.get(sid).current_node = 'root_menu'
    state.active_audio_id = state.playback_lease = None
    app._active_audio.clear()
    app.audio = RecordingAudio()
    recognizer = Speech(text)
    app.s2s_audio.vad, app.s2s_audio.recognizer = EnergyVADAdapter(), recognizer

    class Safety:
        async def classify(self, text, **kwargs):
            return InputSafetyDecision('none', 'synthetic-safety', True)
    app.safety_classifier = Safety()
    stand.hardware_mode = 'physical'
    return stand, recognizer


async def feed(stand, *, owner=None):
    stand._headless_audio_queue = asyncio.Queue(64)
    for _ in range(10):
        stand._enqueue_headless_audio_frame((.25,) * 512, owner)
    for _ in range(20):
        stand._enqueue_headless_audio_frame((0.,) * 512, owner)
    stand._headless_audio_queue.put_nowait(None)
    await asyncio.wait_for(stand._headless_audio_worker(), 4)
    return tuple(stand.application._audio_completions.get(stand.active_session_id, ()))


async def close(stand):
    stand.hardware_mode = 'simulator'
    await stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,mode', [
    ('Открой меню игр', 'game_menu'),
    ('Хочу послушать сказку', 'fixed_story_menu'),
    ('Придумай новую историю', 'personal_story_theme'),
    ('Хочу поговорить', 'bear_dialogue'),
    ('Хочу спросить', 'bear_dialogue'),
    ('Открой мой день', 'schedule_weather'),
])
async def test_native_microphone_can_open_root_sections(text, mode):
    stand, speech = await setup(text)
    try:
        assert stand._headless_audio_accepting()
        pending = await feed(stand)
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), 5)
        state = stand.application.canonical_runtime.sessions[stand.active_session_id]
        assert speech.calls == 1 and state.mode == mode
        if text == 'Хочу спросить':
            assert state.safety_severity == 'none' and not state.support_alert_kind
            assert state.active_audio_id == 'DIALOGUE_INTRO'
        assert not stand.errors
    finally:
        await close(stand)


@pytest.mark.asyncio
async def test_old_native_utterance_cannot_open_section_after_button_navigation():
    stand, speech = await setup('Открой меню игр')
    speech.release = asyncio.Event()
    app, sid = stand.application, stand.active_session_id
    try:
        pending = await feed(stand)
        await asyncio.wait_for(speech.entered.wait(), 2)
        await app.receive_async(Event('ButtonPressed', sid, 1000, 2., 'native-test',
                                     {'button_id': 2}, 'stories'))
        state = app.canonical_runtime.sessions[sid]
        assert state.mode == 'fixed_story_menu'
        lease = state.playback_lease
        speech.release.set()
        await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 5)
        assert state.mode == 'fixed_story_menu' and state.playback_lease == lease
    finally:
        speech.release.set()
        await close(stand)


@pytest.mark.asyncio
async def test_section_cue_and_handset_down_do_not_admit_native_echo():
    stand, speech = await setup('Открой меню игр')
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    try:
        state.active_audio_id, state.playback_lease = 'SECTION_ROOT', 'cue'
        assert not stand._headless_audio_accepting()
        assert not await feed(stand) and speech.calls == 0
        state.active_audio_id = state.playback_lease = None
        state.handset = 'down'
        app.sessions.get(sid).handset_up = False
        assert not stand._headless_audio_accepting()
        assert not await feed(stand) and speech.calls == 0
    finally:
        await close(stand)


@pytest.mark.asyncio
async def test_authored_story_capture_is_admitted_and_bound_to_its_playback():
    stand, _ = await setup('Поставь на паузу')
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    try:
        state.mode = app.sessions.get(sid).current_node = 'personal_story_playing'
        state.active_story_id = state.active_audio_id = 'PERSONAL_STORY'
        state.playback_lease = 'authored-lease'
        assert stand._headless_audio_accepting()
        owner = stand._headless_frame_owner()[1]
        assert owner() and owner.lifecycle_current()
        state.playback_lease = 'replacement-story'
        assert not owner() and owner.lifecycle_current()
    finally:
        await close(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready'])
async def test_root_output_and_tail_reject_echo_without_revoking_the_live_visit(mode):
    stand, speech = await setup('Игры')
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    try:
        stand.settings = replace(stand.settings, headless_turn_taking=True)
        state.mode = app.sessions.get(sid).current_node = mode
        old_owner = stand._headless_frame_owner()[1]
        assert old_owner()
        output = stand._headless_output_started(sid)
        assert not stand._headless_audio_accepting()
        assert not old_owner() and old_owner.lifecycle_current()
        assert not await feed(stand) and speech.calls == 0
        stand._headless_output_finished(output)
        assert not stand._headless_audio_accepting()
        # No sleeping or hardware timing claim: expire the existing quiet tail.
        stand._headless_output_resume_at = 0
        assert stand._headless_audio_accepting() and not old_owner()
    finally:
        await close(stand)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['personal_story_generating', 'personal_story_validating'])
async def test_native_voice_can_cancel_a_quiet_story_preparation(mode):
    stand, speech = await setup('Останови сказку')
    app, sid = stand.application, stand.active_session_id
    state = app.canonical_runtime.sessions[sid]
    try:
        state.mode = app.sessions.get(sid).current_node = mode
        assert stand._headless_audio_accepting()
        pending = await feed(stand)
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), 5)
        assert speech.calls == 1 and state.mode == 'root_menu'
        assert not stand.errors
    finally:
        await close(stand)
