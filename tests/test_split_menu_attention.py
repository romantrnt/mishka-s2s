"""Split address handling through actual Stand VAD/APP; recognizer PCM is synthetic."""
from types import SimpleNamespace

import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState
from app.foundation.canonical_services import classify_intent
from app.foundation.s2s import STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_contextual_game_flow import Model
from test_game_audio_reminder_race import SPEECH, SILENCE
from test_stand_menu_enabled_buttons import MenuStand


class Recognizer:
    def __init__(self, *texts):
        self.texts = iter(texts)
        self.calls = []

    async def transcribe(self, audio, cancelled):
        text = next(self.texts)
        self.calls.append(text)
        return STTResult(text, .99, len(audio.samples) / 16000)


async def ready(tmp_path):
    h = MenuStand(tmp_path, '6-7')
    # MenuStand has a complete-PCM sink, with no WebSocket stream consumer.
    h.app.audio._private_stream_play = None
    await h.key(1)
    await h.key(7)
    while 'stand' in h.app._active_audio:
        await h.done()
    assert h.state.mode == 'root_menu'
    h.app.bounded_s2s.llm = Model()
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize('body,mode,audio', [('Сказки', 'fixed_story_menu', 'MENU_FIXED_STORY'),
                                           ('Как меня зовут?', 'root_menu', 'NAME_ANSWER')])
async def test_actual_split_address_then_body_executes_once_and_stops_the_upload_tail(tmp_path, body, mode, audio):
    h = await ready(tmp_path)
    recognizer = Recognizer('Мишка', body, 'Игры')
    h.app.s2s_audio.recognizer = recognizer
    try:
        result = await h.stand.inject_pcm(SPEECH + SILENCE + SPEECH + SILENCE + SPEECH, 16000)
        assert h.state.mode == mode and h.state.active_audio_id == audio
        assert recognizer.calls == ['Мишка', body] and not h.app.bounded_s2s.llm.calls
        assert result['audio_status'] == 'speech_end' and result['reason'] != 'voice_attention_ignored'
        assert h.app._active_audio['stand']['content_id'] == audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_address_only_upload_returns_benign_result_without_audio_or_capture_change(tmp_path):
    h = await ready(tmp_path)
    recognizer = Recognizer('Здоровяк!')
    h.app.s2s_audio.recognizer = recognizer
    before = (h.state.state_version, h.state.playback_lease, len(h.app.bounded_s2s.tts.texts))
    try:
        result = await h.stand.inject_pcm(SPEECH + SILENCE, 16000)
        assert result['reason'] == 'voice_attention_ignored' and result['outputs'] == []
        assert recognizer.calls == ['Здоровяк!'] and h.state.mode == 'root_menu'
        assert (h.state.state_version, h.state.playback_lease, len(h.app.bounded_s2s.tts.texts)) == before
        assert 'stand' not in h.app._active_audio
    finally:
        await h.close()


@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu',
                                  'personal_story_theme', 'schedule_weather'])
def test_only_safe_verified_bare_menu_attention_is_a_true_noop(mode):
    for text, verified, severity, ignored in [('Мишка…', True, 'none', True),
        ('«Мишка»', True, 'none', False), ('Не Мишка', True, 'none', False),
        ('Мама сказала Мишка', True, 'none', False), ('Мишка', False, 'none', False),
        ('Мишка', True, 'urgent', False)]:
        state = CanonicalState('attention', mode=mode, handset='up')
        runtime = CanonicalRuntime()
        runtime.sessions[state.session_id] = state
        result = runtime.handle(CanonicalEvent('VoiceIntentReady', state.session_id, 1, state.state_version, 'test',
            {'intent': 'free_speech', 'safety_severity': severity}, 'attention'), transient_text=text,
            personal_welcome_answer_verified=verified)
        assert (result['reason'] == 'voice_attention_ignored') is ignored
        if ignored:
            assert result['effects'] == [] and state.state_version == 0 and state.mode == mode


@pytest.mark.parametrize('mode', ['root_menu', 'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather'])
def test_standalone_hint_is_meaningful_current_menu_help_only(mode):
    assert classify_intent('Подскажи', mode=mode) == 'menu_repeat'
    assert classify_intent('Подскажи', mode='bear_dialogue') == 'free_speech'


@pytest.mark.asyncio
async def test_bare_mishka_in_actual_onboarding_still_requires_name_confirmation():
    from test_child_button_access import ChildHarness
    from test_onboarding_voice_slots import speech
    h = ChildHarness()
    try:
        await h.name()
        await h.complete()
        result = await speech(h, 'recognized_pcm', 'Мишка')
        assert result['reason'] != 'voice_attention_ignored'
        assert h.state.mode == 'exhibition_name_capture' and h.state.pending_name == 'Мишка'
        assert h.state.active_audio_id == 'NAME_CONFIRMATION' and h.state.display_name is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('second', [{'reason': 'audio_processing', 'pending': True},
    {'reason': 'vad_failure'}, {'reason': 'audio_unavailable'},
    {'reason': 'audio_too_long', 'audio_status': 'max_duration'}, {'reason': 'event_ignored'}])
@pytest.mark.parametrize('owner', ['guard', 'another_upload'])
async def test_attention_never_masks_a_later_substantive_result(second, owner):
    stand = object.__new__(HardwareIntegrationStand)
    stand.active_session_id = owner
    stand._audio_collection_leases = {}
    state = CanonicalState('guard', mode='root_menu', handset='up')
    stand.application = SimpleNamespace(canonical_runtime=SimpleNamespace(sessions={'guard': state}))
    calls = []
    async def inject(*args, **kwargs):
        calls.append(args)
        return ({'reason': 'voice_attention_ignored', 'audio_status': 'speech_end', 'pending': False}
                if len(calls) == 1 else second)
    stand.inject = inject
    result = await stand.inject_pcm(SPEECH, 16000, 'guard', _ingress_guard=lambda: True)
    assert result is second and len(calls) == 2


@pytest.mark.asyncio
async def test_attention_scope_is_captured_before_resampling_await():
    stand = object.__new__(HardwareIntegrationStand)
    stand.active_session_id = "guard"
    stand._audio_collection_leases = {}
    state = CanonicalState('guard', mode='root_menu', handset='up')
    stand.application = SimpleNamespace(canonical_runtime=SimpleNamespace(sessions={'guard': state}))
    calls = []
    async def offload(*args):
        state.mode = 'game_menu'
        return SPEECH
    async def inject(*args, **kwargs):
        calls.append(args)
        return {'reason': 'voice_attention_ignored', 'audio_status': 'speech_end', 'pending': False}
    stand._offload_audio, stand.inject = offload, inject
    result = await stand.inject_pcm(SPEECH, 22050, 'guard', _ingress_guard=lambda: True)
    assert result == {'reason': 'stale_session_generation', 'outputs': []} and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['mode', 'navigation', 'page', 'identity', 'profile', 'lease', 'state', 'hangup'])
async def test_benign_address_does_not_authorize_a_tail_in_a_new_owner(change):
    stand = object.__new__(HardwareIntegrationStand)
    stand.active_session_id = "guard"
    stand._audio_collection_leases = {}
    state = CanonicalState('guard', mode='root_menu', handset='up')
    stand.application = SimpleNamespace(canonical_runtime=SimpleNamespace(sessions={'guard': state}))
    calls = []
    live = True
    async def inject(*args, **kwargs):
        nonlocal live
        calls.append(args)
        if change == 'mode': state.mode = 'fixed_story_menu'
        elif change == 'navigation': state._navigation_epoch = 1
        elif change == 'page': state.scene_menu_generation += 1
        elif change == 'identity': state.identity_request_id = 'replacement'
        elif change == 'profile': state.profile_ref = 'replacement'
        elif change == 'lease': state.playback_lease = 'replacement'
        elif change == 'state': stand.application.canonical_runtime.sessions['guard'] = CanonicalState('guard', mode='root_menu', handset='up')
        else: live = False
        return {'reason': 'voice_attention_ignored', 'audio_status': 'speech_end', 'pending': False, 'outputs': []}
    stand.inject = inject
    result = await stand.inject_pcm(SPEECH + SILENCE + SPEECH, 16000, 'guard', _ingress_guard=lambda: live)
    assert result == {'reason': 'stale_session_generation', 'outputs': []} and len(calls) == 1
