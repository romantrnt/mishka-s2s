"""Actual story transitions recover failed local pause/resume ports; no device."""
import asyncio

import pytest

from test_story_announcement_failure import playing, pause


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['recorded', 'authored'])
@pytest.mark.parametrize('failure', ['sync', 'async', 'absent', 'bad_position', 'stop'])
async def test_failed_pause_port_does_not_leave_phantom_audio_or_invent_a_checkpoint(kind, failure):
    h = await playing(kind)
    old = dict(h.app._active_audio[h.sid])
    def broken():
        raise OSError('synthetic_pause_failure')
    async def async_broken():
        await asyncio.sleep(0)
        raise OSError('synthetic_pause_failure')
    h.app.audio.pause = {'sync': broken, 'stop': broken, 'async': async_broken, 'absent': None,
                        'bad_position': lambda: {'story_id': h.state.active_story_id, 'offset_ms': -1}}[failure]
    cancel = h.app.audio.cancel
    if failure == 'stop':
        def stop_failed(_token):
            raise OSError('synthetic_stop_failure')
        h.app.audio.cancel = stop_failed
    try:
        result = await h.button(6)
        await h.release(6)
        assert result['reason'] == 'story_announcement_audio_failed'
        assert h.state.mode == 'story_paused' and not h.app._active_audio
        assert h.state.expected_inputs == ['button_7', 'handset_down', 'speech']
        assert not h.state.story_checkpoint_confirmed
        assert h.sid not in h.app._paused_story_playback
        before = h.state.snapshot()
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert h.state.snapshot() == before
        h.app.audio.cancel = cancel
        await h.button(7)
        assert h.state.mode in {'root_menu', 'fixed_story_choice_wave'}
    finally:
        h.app.audio.cancel = cancel
        await h.close()


@pytest.mark.asyncio
async def test_pause_timeout_is_bounded_and_late_port_result_cannot_change_next_scene():
    h = await playing('recorded')
    entered, release = asyncio.Event(), asyncio.Event()
    h.app.audio_cleanup_timeout_seconds = .02
    async def stalled():
        entered.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass
        return {'story_id': h.state.active_story_id, 'offset_ms': 1234}
    h.app.audio.pause = stalled
    try:
        result = await asyncio.wait_for(h.button(6), .5)
        assert entered.is_set() and result['reason'] == 'story_announcement_audio_failed'
        await h.release(6)
        await h.button(7)
        before = h.state.snapshot()
        release.set()
        await asyncio.sleep(.01)
        assert h.state.snapshot() == before and not h.state.story_checkpoint_confirmed
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_pause_error_after_hangup_cannot_cancel_the_new_visit():
    h = await playing('recorded')
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed():
        entered.set()
        await release.wait()
        raise OSError('synthetic_late_pause_failure')
    h.app.audio.pause = delayed
    pending = asyncio.create_task(h.button(6))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await h.send('HandsetPlaced')
        await h.send('HandsetLifted')
        before = h.state.snapshot()
        audio = dict(h.app._active_audio)
        release.set()
        assert (await pending)['reason'] == 'stale_session_generation'
        assert h.state.snapshot() == before and h.app._active_audio == audio
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['missing_asset', 'dispatch'])
async def test_resume_failure_keeps_confirmed_position_and_available_exit(failure):
    h = await playing('recorded')
    try:
        await pause(h, resume_announcement=True)
        checkpoint = dict(h.state.dialogue_memory.story_checkpoint)
        if failure == 'missing_asset':
            h.app.canonical_runtime.stories.get_verified = lambda _story: None
            h.app.allow_development_placeholders = False
        else:
            def fail(*args, **kwargs):
                raise OSError('synthetic_resume_failure')
            h.app.audio.play_owned = fail
        result = await h.complete()
        assert result['reason'] == 'story_resume_failed'
        assert h.state.mode == 'story_paused' and not h.app._active_audio
        assert h.state.story_checkpoint_confirmed and h.state.dialogue_memory.story_checkpoint == checkpoint
        assert h.state.expected_inputs == ['button_6', 'button_7', 'handset_down', 'speech']
    finally:
        await h.close()
