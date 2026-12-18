"""Offline wire and authorization replay for late public pause positions."""
from copy import deepcopy
import asyncio

import pytest

from app.foundation.lighting import LightingCommand
from test_onboarding_age_wire_frame import end_payload
from test_public_story_expiry_pause_wire import lit, on_wire, synthetic_assets, targets


def checkpoint(h, **kwargs):
    entry = h.app._public_story_transfer(h.sid)
    assert entry and h.state.public_story_checkpoint_pending
    payload = h.checkpoint(target_generation=entry['epoch'])
    payload.update(offset_ms=23000)
    payload.update(kwargs)
    return payload


async def accept(h, payload):
    return await h.endpoint('/stand/audio/checkpoint', payload)


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_matching_late_paused_position_has_same_cue_as_confirmed_entry(proto, synthetic_assets):
    async with on_wire(proto, True, synthetic_assets) as (ready, wire, out, _):
        assert (await ready.expire())['reason'] == 'public_story_identity_expired'
        out.flush()
        verified_first = lit(wire)
        assert verified_first == targets(proto, True)
        assert ready.state.dialogue_memory.story_checkpoint['offset_ms'] == 23000
        assert ready.state.mode == 'story_paused'
    async with on_wire(proto, False, synthetic_assets) as (h, wire, out, _):
        r = await h.expire()
        assert r['reason'] == 'public_story_identity_expired'
        out.flush()
        assert lit(wire) == targets(proto, False)
        assert 'button_6' not in h.state.expected_inputs and 'button_7' in h.state.expected_inputs
        payload = checkpoint(h)
        r = await accept(h, payload)
        assert r['reason'] == 'story_checkpoint_updated'
        out.flush()
        assert h.state.mode == 'story_paused' and not h.state.public_story_checkpoint_pending
        assert h.state.dialogue_memory.story_checkpoint['offset_ms'] == 23000
        assert 'button_6' in h.state.expected_inputs and 'button_7' in h.state.expected_inputs
        assert h.sid not in h.app._active_audio  # Capability changes, no unsolicited auto-resume.
        assert lit(wire) == verified_first
        prior = len(wire.rows)
        assert (await accept(h, payload))['reason'] == 'stale_story_checkpoint'
        out.flush()
        assert len(wire.rows) == prior


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_late_ready_transition_replaces_unrelated_old_channels_in_one_frame(proto, synthetic_assets):
    async with on_wire(proto, False, synthetic_assets) as (h, wire, out, led):
        await h.expire()
        out.flush()
        # Deliberately prime a stale unrelated symbol under the same Host adapter
        # after the pending cue, then verify a single coherent authorized update.
        led.set_elements((LightingCommand(15, 1), LightingCommand(17, 1)))
        out.flush()
        before = len(wire.rows)
        assert (await accept(h, checkpoint(h)))['reason'] == 'story_checkpoint_updated'
        out.flush()
        assert lit(wire) == targets(proto, True)
        assert len(wire.rows[before:]) == 18
        assert {channel for _, channel, _, _ in wire.rows[before:]} == set(range(18))


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_wrong_reference_generation_offset_and_unowned_position_cannot_enable_resume(proto, synthetic_assets):
    async with on_wire(proto, False, synthetic_assets) as (h, wire, out, _):
        await h.expire()
        out.flush()
        before, snap = len(wire.rows), deepcopy(h.state.snapshot())
        valid = checkpoint(h)
        for fields in ({'story_id':'different-story'}, {'generation':valid['generation']+1},
                       {'target_generation':valid['target_generation']+1},
                       {'playback_id':'old-replaced'}, {'playback_lease':'unowned'},
                       {'token':valid['token']+1}, {'offset_ms':-1}, {'offset_ms':999999999}):
            assert (await accept(h, {**valid, **fields}))['reason'] == 'stale_story_checkpoint'
        assert h.state.snapshot() == snap
        assert (await h.send('StoryPositionUpdated', {'story_id':h.story, 'offset_ms':23000},
                             source='audio_pause'))['reason'] == 'story_checkpoint_ignored'
        out.flush()
        assert h.state.mode == 'story_paused' and h.state.public_story_checkpoint_pending
        assert h.state.dialogue_memory.story_checkpoint is None and 'button_6' not in h.state.expected_inputs
        assert lit(wire) == targets(proto, False) and len(wire.rows) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
@pytest.mark.parametrize('leave', ['Back', 'hook', 'old-failure'])
async def test_pending_position_does_not_revive_outdated_owner(proto, leave, synthetic_assets):
    async with on_wire(proto, False, synthetic_assets) as (h, wire, out, _):
        old = dict(h.old)
        await h.expire()
        out.flush()
        valid = checkpoint(h)
        if leave == 'Back':
            assert (await h.send('ButtonPressed', {'button_id':7}, source='hid'))['reason'] == 'story_stopped_by_button'
        elif leave == 'hook':
            await h.send('HandsetPlaced', source='hid')
        else:
            outcome = await h.send('AudioFailed', end_payload(old, error_code='old_output_failed'),
                                   source='public-expiry-test')
            assert outcome['reason'] == 'stale_exhibition_audio_completion'
            out.flush()
            assert lit(wire) == targets(proto, False) and h.state.public_story_checkpoint_pending
            # An obsolete failure is not a veto on a later matching owner's
            # position while the handset and old-transfer boundary are current.
            assert (await accept(h, valid))['reason'] == 'story_checkpoint_updated'
            return
        out.flush()
        before = len(wire.rows)
        assert (await accept(h, valid))['reason'] == 'stale_story_checkpoint'
        out.flush()
        assert len(wire.rows) == before
        if leave == 'hook':
            assert lit(wire) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
@pytest.mark.parametrize('hangup', [False, True])
async def test_queued_late_seek_waits_for_cleanup_and_hook_revokes_transfer(proto, hangup, synthetic_assets):
    async with on_wire(proto, False, synthetic_assets) as (h, wire, out, _):
        entered, release = asyncio.Event(), asyncio.Event()
        original=h.app._cleanup_session_resources
        async def block_first(*a,**kw):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(*a,**kw)
        h.app._cleanup_session_resources=block_first
        expiry=asyncio.create_task(h.expire())
        position=None
        try:
            await asyncio.wait_for(entered.wait(),1.)
            payload = checkpoint(h)
            position=asyncio.create_task(accept(h,payload))
            await asyncio.sleep(0)
            assert not position.done() and h.state.public_story_checkpoint_pending
            if hangup:
                await h.send('HandsetPlaced', source='hid')
            release.set()
            await asyncio.gather(expiry,position)
            out.flush()
            if hangup:
                assert position.result()['reason'] == 'stale_story_checkpoint' and lit(wire) == {}
            else:
                assert position.result()['reason'] == 'story_checkpoint_updated'
                assert h.state.mode == 'story_paused' and not h.state.public_story_checkpoint_pending
                assert h.state.dialogue_memory.story_checkpoint['offset_ms'] == 23000
                assert 'button_6' in h.state.expected_inputs and h.sid not in h.app._active_audio
        finally:
            release.set()
            await asyncio.gather(*(t for t in (expiry,position) if t),return_exceptions=True)
            h.app._cleanup_session_resources=original


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_delayed_checkpoint_for_playing_transfer_still_auto_resumes_without_pause_refresh(proto, synthetic_assets):
    async with on_wire(proto, False, synthetic_assets, phase='fixed_story_playing') as (h, wire, out, _):
        assert (await h.expire())['reason'] == 'public_story_identity_expired'
        out.flush()
        r = await accept(h, checkpoint(h))
        assert r['reason'] == 'public_story_checkpoint_resumed'
        assert h.state.mode == 'fixed_story_playing' and h.app._active_audio[h.sid]['content_id'] == h.story
        assert not any(e.get('type')=='lighting_story_pause_flash' for e in h.app.last_canonical_effects)
        assert any(e.get('offset_ms') == 23000 and e.get('resolution') == 'story_audio_resumed' for e in h.app.last_canonical_effects)
