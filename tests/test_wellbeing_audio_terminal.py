"""Owned wellbeing recordings terminate without changing their questions or controls."""
from copy import deepcopy
import asyncio

import pytest

from app.foundation.domain import Event
from test_panel_session_actions import PanelStand
from test_stand_menu_enabled_buttons import MenuStand


async def terminal(h, lease=None, *, failed=False):
    lease = dict(lease or h.app._active_audio['stand'])
    h._terminal_seq = getattr(h, '_terminal_seq', 0) + 1
    return await h.app.receive_async(Event('AudioFailed' if failed else 'AudioCompleted',
        'stand', h._terminal_seq, h.harness.clock.now(), 'wellbeing-terminal-test',
        {**lease, 'response_id': lease['content_id']}, f'wellbeing-terminal:{h._terminal_seq}',
        h.harness.clock.now()))


@pytest.mark.asyncio
@pytest.mark.parametrize('phrase', ['PHRASE_084', 'PHRASE_085', 'PHRASE_087'])
@pytest.mark.parametrize('failed', [False, True])
async def test_owned_terminal_clears_audio_and_retains_question_controls_and_repeat(tmp_path, phrase, failed):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        if phrase != 'PHRASE_084':
            await h.key(1)
        if phrase == 'PHRASE_087':
            await h.key(1)
        assert h.state.active_audio_id == phrase
        mode, question = h.state.mode, h.state.support_question_kind
        lease = dict(h.app._active_audio['stand'])
        result = await terminal(h, failed=failed)
        assert result['reason'] == ('wellbeing_audio_failed' if failed else 'wellbeing_audio_finished')
        assert h.state.mode == mode and h.state.support_question_kind == question
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert 'stand' not in h.app._active_audio
        assert h.state.audio_status == ('failed' if failed else 'idle')
        assert 'speech' in h.state.expected_inputs and h.stand._interaction_audio_accepting()
        assert h.stand.panel_snapshot()['session']['enabled_buttons'] == (
            list(range(1, 8)) if phrase == 'PHRASE_087' else [1, 5, 7])
        assert not any(e.get('type') in {'speak', 'support_question', 'dialogue_prompt'} for e in result['outputs'])
        if failed:
            assert any(e.get('preset') == ('ROOT_MENU' if phrase == 'PHRASE_087' else 'HELP')
                       for e in result['outputs'])
        if phrase != 'PHRASE_087':
            await h.key(5)
            assert h.state.support_question_kind == question and h.state.active_audio_id == phrase
            assert h.state.playback_lease != lease['playback_lease']
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_old_question_callback_cannot_finish_a_new_question_or_root_activity(tmp_path, failed):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        old = dict(h.app._active_audio['stand'])
        await h.key(1)
        assert h.state.support_question_kind == 'fear'
        before, audio = deepcopy(h.state.snapshot()), dict(h.app._active_audio)
        assert 'stale' in (await terminal(h, old, failed=failed))['reason']
        assert h.state.snapshot() == before and h.app._active_audio == audio
        await h.key(1)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'PHRASE_087'
        old = dict(h.app._active_audio['stand'])
        await h.key(1)
        before, audio = deepcopy(h.state.snapshot()), dict(h.app._active_audio)
        assert 'stale' in (await terminal(h, old, failed=failed))['reason']
        assert h.state.snapshot() == before and h.app._active_audio == audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_question_kind_must_match_even_a_current_recording_lease(tmp_path):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        h.state.support_question_kind = 'fear'  # Wrong callback context cannot finish the replacement question.
        before = deepcopy(h.state.snapshot())
        result = await terminal(h, failed=True)
        assert result['reason'] == 'wellbeing_audio_stale'
        assert h.state.snapshot() == before
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_silent_questions_lift_and_new_visit_keep_audio_ownership(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.key(5)
        await h.key(1)
        assert h.state.support_question_kind == 'fear' and not h.app._active_audio
        assert h.state.handset == 'down' and 'speech' not in h.state.expected_inputs
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        assert h.state.active_audio_id == 'PHRASE_085'
        old = dict(h.app._active_audio['stand'])
        await terminal(h)
        assert h.state.active_audio_id is None and h.state.support_question_kind == 'fear'
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        await h.control('start')
        before = deepcopy(h.state.snapshot())
        assert 'stale' in (await terminal(h, old, failed=True))['reason']
        assert h.state.snapshot() == before and not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_old_question_failure_cannot_change_active_local_safety(tmp_path):
    h = MenuStand(tmp_path)
    try:
        await h.key(5)
        old = dict(h.app._active_audio['stand'])
        await h.key(7)
        assert h.state.mode == 'safety_stop' and h.state.active_audio_id == 'PHRASE_091'
        before, audio = deepcopy(h.state.snapshot()), dict(h.app._active_audio)
        await terminal(h, old, failed=True)
        assert h.state.snapshot() == before and h.app._active_audio == audio
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phrase', ['PHRASE_084', 'PHRASE_085', 'PHRASE_087'])
@pytest.mark.parametrize('failure', ['dispatch', 'missing_asset'])
async def test_dispatch_failure_keeps_the_same_question_or_completed_root(tmp_path, phrase, failure):
    h = MenuStand(tmp_path)
    try:
        if phrase != 'PHRASE_084':
            await h.key(5)
            await terminal(h)
        if phrase == 'PHRASE_087':
            await h.key(1)
            await terminal(h)
        if failure == 'dispatch':
            original = h.app.audio.play_owned
            def failed(handle, *args, **kwargs):
                if handle.response_id == phrase:
                    raise OSError('synthetic_wellbeing_dispatch_failure')
                return original(handle, *args, **kwargs)
            h.app.audio.play_owned = failed
        else:
            original = h.app.voice_manifest.resolve
            h.app.voice_manifest.resolve = lambda selected, *args, **kwargs: (
                None if selected == phrase else original(selected, *args, **kwargs))
        result = await h.key(5 if phrase == 'PHRASE_084' else 1)
        assert result['reason'] == 'wellbeing_audio_failed'
        assert h.state.mode == ('root_menu' if phrase == 'PHRASE_087' else 'wellbeing_check')
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert 'stand' not in h.app._active_audio and 'speech' in h.state.expected_inputs
        assert h.stand._interaction_audio_accepting()
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_current_question_terminal_does_not_discard_an_already_recognized_answer(failed):
    from test_wellbeing_stt_phase import WellbeingSpeech
    h = WellbeingSpeech('Нет')
    try:
        await h.button(5)
        await h.send('ButtonReleased', {'button_id': 5})
        await h.start_completion()
        await h.complete(failed=failed)
        await h.finish_completion()
        assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'fear'
        assert h.classifications == ['Нет'] and len(h.updates) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failed', [False, True])
async def test_current_question_terminal_does_not_discard_a_pending_safety_verdict(tmp_path, failed):
    from app.foundation.input_safety import InputSafetyDecision
    h = MenuStand(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None
    try:
        await h.key(5)
        async def classify(*args, **kwargs):
            entered.set()
            await release.wait()
            return InputSafetyDecision('none', 'synthetic_verified_no', verified=True)
        h.app.safety_classifier.classify = classify
        pending = asyncio.create_task(h.stand.inject('text', {'text': 'Нет'}))
        await asyncio.wait_for(entered.wait(), 2)
        await terminal(h, failed=failed)
        release.set()
        await pending
        assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'fear'
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()
