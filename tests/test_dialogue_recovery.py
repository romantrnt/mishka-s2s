"""Event-driven failure recovery through real App dispatch; providers/PCM are fixtures."""
import pytest

from app.foundation.s2s import TurnResult
from test_game_conversation_memory import game_voice
from test_scene_menu_runtime import Harness


async def dialogue(mode='bear_dialogue'):
    h = Harness()
    game_voice(h)
    await h.button(6)
    await h.release(6)
    await h.complete()
    # The legacy information-dialogue state still shares recovery; root4 now has a chooser.
    if mode == 'support_intake': h.state.mode = mode
    assert h.state.mode == mode and h.state.safety_severity == 'none'
    return h


def failing_provider(h, reason='provider_or_validation_failure'):
    calls = []
    async def run(text, context, **kwargs):
        calls.append((text, context))
        return TurnResult((), (), True, reason)
    h.app.bounded_s2s.run_text_turn = run
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'support_intake'])
async def test_first_failure_owned_terminal_clears_canonical_lease_and_listens(mode):
    h = await dialogue(mode)
    try:
        calls = failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        assert h.state.active_audio_id == 'PHRASE_104' and len(calls) == 1
        await h.complete()
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert 'speech' in h.state.expected_inputs and h.state.mode == mode
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'support_intake'])
async def test_consecutive_failed_turns_speak_once_then_help_once_then_listen(mode):
    h = await dialogue(mode)
    try:
        calls = failing_provider(h)
        ids = []
        for _ in range(4):
            result = await h.send('SpeechReceived', text='Мне нравится рисовать')
            ids.append(h.state.active_audio_id)
            turn = next(item for item in result['outputs'] if item['type'] == 'bounded_dialogue_turn')
            assert turn['fallback']['phrase_id'] == h.state.active_audio_id
            if h.sid in h.app._active_audio:
                await h.complete()
        assert ids == ['PHRASE_104', 'DIALOGUE_RECOVERY', None, None]
        assert len(calls) == 4 and h.state.mode == mode
        assert h.state.dialogue_recovery_count == 3
        assert 'speech' in h.state.expected_inputs
        assert any('стрелочку' in text.lower() for text in h.render.texts)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'support_intake'])
async def test_uncertain_input_uses_the_same_bounded_budget_without_running_provider(mode):
    from app.foundation.input_safety import InputSafetyDecision
    h = await dialogue(mode)
    try:
        calls = failing_provider(h)
        async def uncertain(*args, **kwargs):
            return InputSafetyDecision('none', 'synthetic_classifier_uncertain', verified=False)
        h.app.safety_classifier.classify = uncertain
        ids = []
        for _ in range(4):
            await h.send('SpeechReceived', text='Мне нравится рисовать')
            ids.append(h.state.active_audio_id)
            if h.sid in h.app._active_audio:
                await h.complete()
        assert ids == ['PHRASE_074', 'DIALOGUE_RECOVERY', None, None]
        assert not calls and h.state.dialogue_recovery_count == 3
        assert 'speech' in h.state.expected_inputs
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['blocked_input', 'unknown_topic', 'provider_or_validation_failure'])
async def test_second_failure_gives_contextual_help_without_repeating_generic_failure(reason):
    h = await dialogue()
    try:
        failing_provider(h, reason)
        for _ in range(2):
            await h.send('SpeechReceived', text='Мне нравится рисовать')
            if h.sid in h.app._active_audio:
                await h.complete()
        text = h.render.texts[-1]
        assert 'Сейчас не получилось' not in text
        assert ('другую тему' in text) == (reason in {'blocked_input', 'unknown_topic'})
        assert 'стрелочку' in text and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'support_intake'])
async def test_successful_real_engine_turn_resets_failure_budget(mode):
    from test_contextual_game_flow import Model
    h = await dialogue(mode)
    try:
        original = h.app.bounded_s2s.run_text_turn
        failing_provider(h)
        for _ in range(2):
            await h.send('SpeechReceived', text='Мне нравится рисовать')
            await h.complete()
        assert h.state.dialogue_recovery_count == 2
        h.app.bounded_s2s.run_text_turn = original
        h.app.bounded_s2s.llm = Model('<say>Можно нарисовать пушистого кота.</say>')
        result = await h.send('SpeechReceived', text='Что можно нарисовать?')
        effect = next(item for item in result['outputs'] if item['type'] == 'bounded_dialogue_turn')
        assert effect['resolution'] == 'bounded_dialogue_completed'
        assert h.state.dialogue_recovery_count == 0
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        assert h.state.active_audio_id == 'PHRASE_104' and h.state.dialogue_recovery_count == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_owned_recovery_terminal_and_stale_callback_do_not_replay_or_consume_budget(failed):
    h = await dialogue()
    try:
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        old = dict(h.app._active_audio[h.sid])
        await h.complete()
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        assert h.state.active_audio_id == 'DIALOGUE_RECOVERY'
        lease = dict(h.app._active_audio[h.sid])
        before = h.state.snapshot()
        stale = await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert 'stale' in stale['reason'] and h.state.snapshot() == before
        assert h.app._active_audio[h.sid] == lease
        await h.complete(failed)
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert h.state.dialogue_recovery_count == 2 and h.sid not in h.app._active_audio
        assert 'speech' in h.state.expected_inputs
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_repeated_internal_failure_while_recovery_speaks_preserves_its_exact_lease():
    h = await dialogue()
    try:
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        lease = dict(h.app._active_audio[h.sid])
        await h.send('SpeechReceived', text='Ещё раз попробую')
        assert h.state.active_audio_id == 'PHRASE_104' and h.state.dialogue_recovery_count == 1
        assert h.app._active_audio[h.sid] == lease
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_reset_visit_and_urgent_safety_remain_separate_from_recovery_budget():
    h = await dialogue()
    try:
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        await h.complete()
        assert h.state.dialogue_recovery_count == 1
        await h.send('VoiceIntentReady', {'intent': 'input_retry', 'safety_severity': 'urgent'})
        assert h.state.mode == 'safety_stop' and h.state.active_audio_id == 'PHRASE_091'
        await h.app.reset_session(h.sid)
        await h.send('HandsetLifted')
        assert h.state.dialogue_recovery_count == 0
    finally:
        await h.close()


def real_stand_for(h):
    from types import SimpleNamespace
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    stand = HardwareIntegrationStand(Settings(profile='mock', hardware_mode='simulator'),
        background_scheduler=False)
    original = stand.application, stand.active_session_id
    stand.application, stand.active_session_id = h.app, h.sid
    stand.native_echo = SimpleNamespace(ready=True, close=lambda: None)
    return stand, original


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'support_intake'])
async def test_actual_stand_recovery_pcm_owner_and_microphone_follow_the_current_lease(mode):
    import asyncio
    from dataclasses import replace
    h = await dialogue(mode)
    stand, original = real_stand_for(h)
    try:
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        old = dict(h.app._active_audio[h.sid])
        await h.complete()
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        handle = h.played[-1]
        assert handle.response_id == 'DIALOGUE_RECOVERY'
        assert stand._pcm_owner_current(handle, None)
        assert stand._interaction_audio_accepting()
        stand._headless_audio_queue = asyncio.Queue()
        capture = stand._headless_frame_owner()
        assert capture[1]() and capture[1].lifecycle_current()
        stand._enqueue_headless_audio_frame((.1, .2), capture)
        assert stand._headless_audio_queue.get_nowait()[:2] == ((.1, .2), h.sid)
        assert not stand._pcm_owner_current(replace(handle, playback_lease='old-lease'), None)
        h.state.mode = 'root_menu'
        assert not stand._pcm_owner_current(handle, None)
        h.state.mode = mode
        h.state.safety_severity = 'concern'
        assert not stand._pcm_owner_current(handle, None)
        h.state.safety_severity = 'none'
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert stand._interaction_audio_accepting() and stand._pcm_owner_current(handle, None)
        assert h.state.dialogue_recovery_count == 2
        await h.complete()
        assert stand._interaction_audio_accepting() and not stand._pcm_owner_current(handle, None)
        await h.send('HandsetPlaced')
        assert not capture[1]() and not capture[1].lifecycle_current()
        stand._enqueue_headless_audio_frame((.1, .2), capture)
        stand._enqueue_headless_audio_frame((.1, .2), stand._headless_frame_owner())
        assert stand._headless_audio_queue.empty()
    finally:
        stand.application, stand.active_session_id = original
        await stand.aclose()
        await h.close()


@pytest.mark.asyncio
async def test_actual_stand_admits_guarded_duplex_during_recovery_synthesis_and_rejects_after_hangup():
    import asyncio
    h = await dialogue()
    stand, original = real_stand_for(h)
    pending = None
    try:
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        await h.complete()
        h.render.block, h.render.entered = asyncio.Event(), asyncio.Event()
        pending = asyncio.create_task(h.send('SpeechReceived', text='Мне нравится рисовать'))
        await asyncio.wait_for(h.render.entered.wait(), 2)
        assert h.state.active_audio_id == 'DIALOGUE_RECOVERY'
        assert stand._interaction_audio_accepting()
        capture = stand._headless_frame_owner()
        assert capture[1]() and capture[1].lifecycle_current()
        lease = h.state.playback_lease
        untrusted = await h.send('SpeechStarted', {'playback_lease': lease})
        assert untrusted['reason'] == 'unsupported_event'
        assert h.state.playback_lease == lease and h.state.dialogue_recovery_count == 2
        h.render.block.set()
        await pending
        handle = h.played[-1]
        assert stand._pcm_owner_current(handle, None)
        await h.send('HandsetPlaced')
        assert not stand._interaction_audio_accepting() and not stand._pcm_owner_current(handle, None)
        stand._headless_audio_queue = asyncio.Queue()
        stand._enqueue_headless_audio_frame((.1, .2), capture)
        stand._enqueue_headless_audio_frame((.1, .2), stand._headless_frame_owner())
        assert not capture[1]() and not capture[1].lifecycle_current()
        assert stand._headless_audio_queue.empty()
    finally:
        if pending is not None:
            h.render.block.set()
            await asyncio.gather(pending, return_exceptions=True)
        stand.application, stand.active_session_id = original
        await stand.aclose()
        await h.close()


@pytest.mark.asyncio
async def test_real_recovery_dispatch_failure_returns_to_listening_without_another_prompt():
    from app.foundation.lighting import FakeLightingOutput
    from app.foundation.stand import UARTLEDController
    h = await dialogue()
    h.app.led = UARTLEDController(None, output=FakeLightingOutput(), background_scheduler=False)
    try:
        calls = failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        await h.complete()
        def fail(*args):
            raise RuntimeError('synthetic_pcm_dispatch_failure')
        h.app.audio.play_pcm_owned = fail
        result = await h.send('SpeechReceived', text='Мне нравится рисовать')
        assert len(calls) == 2 and h.state.mode == 'bear_dialogue'
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert h.state.dialogue_recovery_count == 2 and h.sid not in h.app._active_audio
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'listening'
        assert result['canonical_state']['active_audio_id'] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['card', 'end', 'hangup'])
async def test_pending_recovery_pcm_preserves_guest_card_upgrade_and_fences_terminal_events(terminal):
    import asyncio
    from test_max_fresh_ready import Harness as MaxHarness
    from test_rfid_active_visit import activity_guest
    h = MaxHarness()
    pending = None
    try:
        await activity_guest(h, 'bear_dialogue')
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        await h.complete()
        h.render.block, h.render.entered = asyncio.Event(), asyncio.Event()
        pending = asyncio.create_task(h.send('SpeechReceived', text='Мне нравится рисовать'))
        await asyncio.wait_for(h.render.entered.wait(), 2)
        if terminal == 'card':
            h.client.ready(first_name='Карточноеимя')
            assert (await h.boundary.step())['reason'] == 'profile_adopted'
        elif terminal == 'end':
            await h.app.session_action('software', 'end', ownership_guard=lambda: True)
        else:
            await h.send('HandsetPlaced')
        h.render.block.set()
        await pending
        state = h.app.canonical_runtime.sessions.get('software')
        if terminal == 'card':
            assert state.display_name == 'Карточноеимя' and state.active_audio_id == 'DIALOGUE_RECOVERY'
            assert h.app._active_audio['software']['content_id'] == 'DIALOGUE_RECOVERY'
            await h.complete()
            assert h.state.active_audio_id is None and 'speech' in h.state.expected_inputs
        else:
            assert 'software' not in h.app._active_audio
            assert state is None or not state.interaction_open
    finally:
        if pending is not None:
            h.render.block.set()
            await asyncio.gather(pending, return_exceptions=True)
        await h.boundary.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources('software')
        h.led.cancel_effects(clear=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('uncertain', [False, True])
async def test_first_recorded_recovery_survives_guest_card_during_owned_cleanup(uncertain):
    import asyncio
    from app.foundation.input_safety import InputSafetyDecision
    from test_max_fresh_ready import Harness as MaxHarness
    from test_rfid_active_visit import activity_guest
    h = MaxHarness()
    pending = None
    original = h.app._cancel_audio_owner
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed(*args, **kwargs):
        if asyncio.current_task() is pending and not entered.is_set():
            entered.set()
            await release.wait()
        return await original(*args, **kwargs)
    try:
        await activity_guest(h, 'bear_dialogue')
        failing_provider(h)
        if uncertain:
            async def unverified(*args, **kwargs):
                return InputSafetyDecision('none', 'synthetic_classifier_uncertain', verified=False)
            h.app.safety_classifier.classify = unverified
        h.app._cancel_audio_owner = delayed
        pending = asyncio.create_task(h.send('SpeechReceived', text='Мне нравится рисовать'))
        await asyncio.wait_for(entered.wait(), 2)
        expected = 'PHRASE_074' if uncertain else 'PHRASE_104'
        assert h.state.active_audio_id == expected
        h.client.ready(first_name='Карточноеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        release.set()
        await pending
        assert h.state.display_name == 'Карточноеимя' and h.state.active_audio_id == expected
        assert h.app._active_audio['software']['content_id'] == expected
        await h.complete()
        assert h.state.active_audio_id is None and 'speech' in h.state.expected_inputs
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        h.app._cancel_audio_owner = original
        await h.boundary.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources('software')
        h.led.cancel_effects(clear=True)


@pytest.mark.asyncio
async def test_youngest_recovery_is_short_and_names_the_button_exit():
    h = await dialogue()
    try:
        h.state.age_band = '1-3'
        failing_provider(h)
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        await h.complete()
        await h.send('SpeechReceived', text='Мне нравится рисовать')
        assert h.state.active_audio_id == 'DIALOGUE_RECOVERY'
        assert len(h.render.texts[-1].split()) <= 8
        assert 'стрелочку' in h.render.texts[-1] and 'меню' in h.render.texts[-1]
        await h.complete()
        await h.button(7)
        assert h.state.mode == 'root_menu'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_success_then_two_grouped_failures_and_hangup_during_recovery(tmp_path):
    from test_contextual_game_flow import Model
    from test_panel_session_actions import PanelStand

    h = PanelStand(tmp_path)
    game_voice(h)
    try:
        await h.control('start')
        await h.key(6)
        first = dict(h.app._active_audio['stand'])
        assert first['content_id'] == 'RINGTONE'
        await h.key(6)
        assert h.state.playback_lease == first['playback_lease']
        await h.key(7)
        assert h.state.pending_mode is None and 'stand' not in h.app._active_audio
        await h.key(6)
        assert h.state.pending_mode == 'bear_dialogue' and h.state.active_audio_id == 'RINGTONE'
        assert h.state.playback_lease != first['playback_lease']
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert h.state.active_audio_id == 'WELCOME_RING'
        await h.done()
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_INTRO'
        await h.done()
        h.app.bounded_s2s.llm = Model('<say>Можно нарисовать пушистого кота.</say>')
        result = await h.stand.inject('text', {'text': 'Что можно нарисовать?'})
        assert result['reason'] == 'dialogue_turn' and h.state.dialogue_recovery_count == 0
        calls = failing_provider(h)
        await h.stand.inject('text', {'text': 'Я люблю рисовать'})
        assert h.state.active_audio_id == 'PHRASE_104'
        await h.done()
        await h.stand.inject('text', {'text': 'А ещё люблю лепить'})
        assert len(calls) == 2 and h.state.active_audio_id == 'DIALOGUE_RECOVERY'
        old = dict(h.app._active_audio['stand'])
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        await h.done(old)
        assert not h.app._active_audio and h.state is None
        assert h.stand.operator.snapshot()['alert'] is None
    finally:
        await h.close()
