"""Real App/lighting/CSV path with synthetic transport and clock, no devices/models."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from test_lighting_scenario_wire import DIALOGUE_ANCHORS, FILLS, Harness


@pytest.mark.asyncio
@pytest.mark.parametrize('elapsed', [.1, 1.1])
async def test_dialogue_retargets_existing_all_channel_breathing_on_the_wire_immediately(elapsed):
    h = Harness()
    h.state.mode = 'bear_dialogue'
    try:
        h.led.start_breathing(now=h.clock)
        h.assert_lit(set(range(18)))
        previous_generation = h.led.exhibition_effects.generation
        h.clock += elapsed
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening', current=lambda: True)
        # Even on a falling pulse the new speaker gets a short entry rise.
        h.assert_lit(FILLS | DIALOGUE_ANCHORS)
        h.clock += .2
        h.led.advance_effects(h.clock)
        h.assert_lit(FILLS | DIALOGUE_ANCHORS if elapsed < 1 else DIALOGUE_ANCHORS)
        assert h.led.exhibition_effects.generation > previous_generation
        assert h.led.exhibition_effects.started_at_monotonic == 10.
        count = len(h.wire.lines)
        await h.led.exhibition_effects._run(previous_generation)
        assert len(h.wire.lines) == count  # Revoked background owner has no frame authority.
        for line in h.wire.lines[-18:]:
            element, state, transition = map(int, line.strip().split(b','))
            assert element in range(18) and state in (0, 1) and transition >= 0
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['bear_dialogue', 'game_active', 'support_intake'])
async def test_rejected_dialogue_phase_cannot_replace_current_processing_wire(mode):
    h = Harness()
    h.state.mode = mode
    if mode == 'game_active':
        h.state.active_game_id, h.state.game_audio_stage = 'word_game', 'playing'
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'processing', current=lambda: True)
        h.output.flush()
        before, generation = h.wire.snapshot(), h.led.exhibition_effects.generation
        result = await h.app._set_dialogue_lighting_phase(h.sid, 'listening', current=lambda: False)
        h.output.flush()
        assert result is None
        assert h.wire.snapshot() == before and h.led.exhibition_effects.generation == generation
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'processing'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_same_dialogue_channels_do_not_restart_the_breathing_cycle():
    h = Harness()
    h.state.mode = 'bear_dialogue'
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening')
        assert h.led.exhibition_effects.effect == 'breathing'
        generation = h.led.exhibition_effects.generation
        # Repeated listening calls keep the same breathing clock without restarting.
        h.clock += .1
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening')
        assert h.led.exhibition_effects.started_at_monotonic == 10.
        # Speaking/preparing phases switch to steady bear focus (no breathing),
        # advancing generation to revoke pending serial writes.
        for phase in ('output', 'preparing'):
            h.clock += .1
            await h.app._set_dialogue_lighting_phase(h.sid, phase)
            assert h.led.exhibition_effects.effect == 'steady'
            assert h.led.exhibition_effects.generation > generation
            generation = h.led.exhibition_effects.generation
        # Returning to listening starts breathing cleanly and settles on anchors on off-phase.
        h.clock += .1
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening')
        assert h.led.exhibition_effects.effect == 'breathing'
        assert h.led.exhibition_effects.generation > generation
        h.clock += 1.1
        h.led.advance_effects(h.clock)
        h.assert_lit(DIALOGUE_ANCHORS)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_dialogue_retarget_revokes_old_inflight_serial_frame_before_its_remaining_lines():
    h = Harness()
    h.state.mode = 'bear_dialogue'
    entered, release = threading.Event(), threading.Event()
    original = h.wire.write
    def stalled(payload):
        if payload == b'0,0,1000\n' and not entered.is_set():
            entered.set()
            assert release.wait(2.)
        return original(payload)
    try:
        h.led.start_breathing(now=h.clock)
        h.assert_lit(set(range(18)))
        h.wire.write = stalled
        h.clock += 1.
        h.led.advance_effects(h.clock)
        assert await asyncio.to_thread(entered.wait, 1.)
        h.clock += .1
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening', current=lambda: True)
        release.set()
        h.assert_lit(FILLS | DIALOGUE_ANCHORS)
        h.clock += .2
        h.led.advance_effects(h.clock)
        h.assert_lit(DIALOGUE_ANCHORS)
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['output', 'listening'])
async def test_old_backend_phase_cannot_flatten_a_new_processing_owner(phase):
    h = Harness()
    h.state.mode = 'bear_dialogue'
    engine = h.app.bounded_s2s
    fresh = asyncio.create_task(asyncio.Event().wait())
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'processing')
        h.output.flush()
        before = h.wire.snapshot()
        engine.active_tasks[h.sid] = fresh
        engine.active_queues[h.sid] = SimpleNamespace(token=17)
        await h.app.dialogue_lifecycle(h.sid, phase, token=16, source='turn_finished')
        h.output.flush()
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'processing'
        assert h.wire.snapshot() == before and h.led.exhibition_effects.effect == 'wave'
    finally:
        engine.active_tasks.pop(h.sid, None)
        engine.active_queues.pop(h.sid, None)
        fresh.cancel()
        await asyncio.gather(fresh, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('activity', ['game', 'story'])
async def test_actual_nested_activity_return_and_hangup_keep_current_wire_channels(activity):
    from app.foundation.activity_requests import ActivityRequestGate
    from app.foundation.domain import Event
    from test_contextual_game_flow import ApprovedActivityRequests, Model
    h = Harness()
    h.state.mode = 'bear_dialogue'
    h.app.bounded_s2s.activity_request_gate = ActivityRequestGate(ApprovedActivityRequests())
    h.app.bounded_s2s.llm = Model('<action type="offer_game" game_id="free_lights"/>' if activity == 'game'
                                else '<action type="play_story" story_id="fixed_aibolit_v1"/>')
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'listening')
        h.sequence += 1
        await h.app.receive_async(Event('SpeechReceived', h.sid, h.sequence, h.clock, 'audit', {},
            str(h.sequence), h.clock), 'Хочу поиграть, что предложишь?' if activity == 'game' else 'Хочу Айболита')
        if activity == 'game':
            await h.complete()
            await h.press(1)
            await h.release(1)
            await h.complete()
            await h.complete()
            assert h.state.mode == 'game_active'
            await h.press(7)
            h.clock += 5.1
            await h.release(7)
        else:
            assert h.state.mode == 'fixed_story_playing'
            await h.press(7)
            await h.release(7)
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
        await h.complete()
        h.assert_lit(FILLS | DIALOGUE_ANCHORS)
        old_generation = h.led.exhibition_effects.generation
        await h.send('HandsetPlaced')
        h.led.advance_effects(h.clock + 20.)
        await h.led.exhibition_effects._run(old_generation)
        h.assert_lit(set())
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_dialogue_exit_stops_processing_wave_and_sets_root_menu_lighting():
    from app.foundation.domain import Event
    h = Harness()
    h.state.mode = 'bear_dialogue'
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'processing')
        assert h.led.exhibition_effects.effect == 'wave'
        h.sequence += 1
        result = await h.app.receive_async(
            Event('SpeechReceived', h.sid, h.sequence, h.clock, 'audit', {}, str(h.sequence), h.clock),
            'Пока.',
        )
        assert result['reason'] == 'dialogue_goodbye'
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_GOODBYE'
        assert h.led.exhibition_effects.effect != 'wave'
        result = await h.complete()
        assert result['reason'] == 'dialogue_goodbye_finished'
        assert h.state.mode == 'root_menu'
        assert h.led.exhibition_effects.effect != 'wave'
        assert any(x.get('type') == 'lighting_preset' and x.get('preset') == 'ROOT_MENU'
                   for x in result['outputs'])
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_uncertain_stt_in_bear_dialogue_restores_listening_lighting():
    from app.foundation.domain import Event
    h = Harness()
    h.state.mode = 'bear_dialogue'
    try:
        await h.app._set_dialogue_lighting_phase(h.sid, 'processing')
        assert h.led.exhibition_effects.effect == 'wave'
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'processing'
        h.sequence += 1
        result = await h.app.receive_async(
            Event('SpeechReceived', h.sid, h.sequence, h.clock, 'uart_audio',
                  {'_stt_untrusted': True}, str(h.sequence), h.clock),
            'хм',
        )
        assert result['reason'] == 'audio_retry'
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'listening'
        assert h.led.exhibition_effects.effect != 'wave'
    finally:
        await h.close()
