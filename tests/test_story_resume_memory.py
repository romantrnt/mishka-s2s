"""A retryable same-story resume failure is not a terminal story memory event."""
import pytest
from test_story_announcement_failure import playing, pause


async def started(h):
    owner = dict(h.app._active_audio[h.sid])
    await h.send('AudioStarted', {**owner, 'response_id': owner['content_id']})
    assert h.state.audio_status == 'playing'
    return owner


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['completed', 'cancelled', 'failed'])
async def test_failed_resume_keeps_exact_story_memory_until_actual_terminal(outcome):
    h = await playing('recorded')
    try:
        story = h.state.active_story_id
        first = await started(h)
        episode = h.state._story_memory_owner
        assert episode['story_id'] == story and episode['playback_started']
        previous_memory = h.state.dialogue_memory.last_story
        await pause(h, resume_announcement=True)
        position = dict(h.state.dialogue_memory.story_checkpoint)
        original_play = h.app.audio.play_owned
        def fail(*args, **kwargs):
            raise OSError('synthetic_resume_failure')
        # Exercise the actual resume dispatch and application failure port,
        # rather than injecting story_paused or a synthetic memory owner.
        h.app.audio.play_owned = fail
        try:
            failed = await h.complete()
        finally:
            h.app.audio.play_owned = original_play
        assert failed['reason'] == 'story_resume_failed'
        assert h.state.mode == 'story_paused' and h.state.story_checkpoint_confirmed
        assert h.state.dialogue_memory.story_checkpoint == position
        assert not h.app._active_audio
        assert h.state._story_memory_owner is episode
        assert h.state.dialogue_memory.last_story == previous_memory
        # Late callbacks from the original playback cannot own this retry.
        await h.send('AudioCompleted', {**first, 'response_id': story})
        assert h.state._story_memory_owner is episode
        assert h.state.mode == 'story_paused'
        await h.button(6); await h.release(6)
        assert h.state.mode == 'story_resume_announcement'
        await h.complete()
        assert h.state.mode == 'fixed_story_playing'
        resumed = await started(h)
        assert resumed['playback_lease'] != first['playback_lease']
        assert h.state._story_memory_owner is episode
        assert h.state.dialogue_memory.story_checkpoint == position
        await h.send('AudioFailed', {**first, 'response_id': story})
        assert h.app._active_audio[h.sid] == resumed
        if outcome == 'cancelled':
            await h.button(7); await h.release(7)
        else:
            await h.complete(failed=outcome == 'failed')
        memory = h.state.dialogue_memory.last_story
        assert memory['story_id'] == story and memory['kind'] == 'recorded'
        assert memory['outcome'] == outcome and memory['playback_started'] is True
        assert memory['playback_completed'] is (outcome == 'completed')
        assert h.state._story_memory_owner is None
        assert 'last_story' not in repr(h.state.snapshot())
    finally:
        await h.close()
