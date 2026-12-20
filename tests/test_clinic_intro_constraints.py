"""Profile-aware public intro through actual entry/owned rendering, synthetic PCM."""
import asyncio

import pytest

from app.foundation.clinic_content import CLINIC_INTRO, CLINIC_INTRO_NEUTRAL as NEUTRAL_INTRO
from test_scene_menu_runtime import Harness


def test_constraint_variants_are_distinct_and_include_no_parent_or_body_assumptions():
    assert NEUTRAL_INTRO != CLINIC_INTRO
    assert NEUTRAL_INTRO == 'В клинике есть бассейн и сенсорная комната.'


@pytest.mark.asyncio
@pytest.mark.parametrize('identified,handling,status,expected', [
    (False, None, 'active', CLINIC_INTRO),
    (True, None, 'active', CLINIC_INTRO),
    (True, 'avoid_parent_assumptions', 'active', NEUTRAL_INTRO),
    (True, 'adult_neutral', 'active', NEUTRAL_INTRO),
    (True, 'avoid_body_assumptions', 'active', NEUTRAL_INTRO),
    (True, 'avoid_parent_assumptions', 'inactive', CLINIC_INTRO),
])
async def test_root4_clinic_entry_uses_actual_profile_constraints(identified, handling, status, expected):
    h = Harness()
    profile = {'profile_ref': 'synthetic-intro-profile'} if identified else None
    if handling:
        profile['trigger_topics'] = [{'topic_id': 'parent_absence', 'status': status, 'handling': handling}]
    state = h.app.canonical_runtime._new_state(h.sid, profile)
    state.mode, state.handset = 'root_menu', 'up'
    h.app.canonical_runtime.sessions[h.sid] = state
    try:
        await h.button(4); await h.release(4); await h.button(1)
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'CLINIC_INTRO'
        assert h.state.profile_status == ('identified' if identified else 'anonymous')
        assert h.render.texts[-1] == expected
        assert h.played[-1].response_id == 'CLINIC_INTRO'
        await h.complete()
        assert h.state.active_audio_id is None and h.state.mode == 'bear_dialogue'
    finally:
        await h.close()


def owned_intro(h, constraints):
    h.state.mode = 'bear_dialogue'
    h.state.active_audio_id, h.state.playback_lease = 'CLINIC_INTRO', 'intro-owned'
    h.state.accessibility_policy = {'content_constraints': constraints}
    return {'content_id': 'CLINIC_INTRO', 'playback_lease': 'intro-owned'}


@pytest.mark.asyncio
@pytest.mark.parametrize('constraints,expected,foreign', [
    ((), CLINIC_INTRO, NEUTRAL_INTRO),
    (('avoid_parent_assumptions',), NEUTRAL_INTRO, CLINIC_INTRO),
    (('adult_neutral',), NEUTRAL_INTRO, CLINIC_INTRO),
])
async def test_only_current_expected_literal_reaches_owned_pcm(constraints, expected, foreign):
    h = Harness()
    effect = owned_intro(h, constraints)
    render = lambda text, request=effect: h.app._render_typed_audio(h.sid, text, request, 0, lambda: True)
    try:
        assert await render(foreign) is None
        assert await render(expected + ' Ещё один текст.') is None
        assert await render(expected, {**effect, 'playback_lease': 'stale'}) is None
        assert not h.render.texts
        assert await render(expected) is not None
        assert h.render.texts == [expected]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['stricter_profile', 'different_profile', 'lease'])
async def test_profile_or_lease_change_during_synthesis_revokes_exact_intro(change):
    h = Harness()
    constraints = ('avoid_parent_assumptions',) if change == 'different_profile' else ()
    effect = owned_intro(h, constraints)
    text = NEUTRAL_INTRO if constraints else CLINIC_INTRO
    h.render.block = asyncio.Event()
    pending = asyncio.create_task(h.app._render_typed_audio(h.sid, text, effect, 0, lambda: True))
    try:
        await asyncio.wait_for(h.render.entered.wait(), 1)
        if change == 'lease':
            h.state.playback_lease = 'new-owner'
        else:
            h.state.accessibility_policy = {'content_constraints': () if constraints else ('adult_neutral',)}
        h.render.block.set()
        assert await asyncio.wait_for(pending, 1) is None
        assert not h.played
    finally:
        h.render.block.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['synthesizing', 'lighting', 'playing'])
async def test_actual_late_card_replaces_incompatible_clinic_intro_owner(tmp_path, stage):
    from app.foundation.domain import Event
    from test_card_doctors_profile import doctor_card
    from test_panel_session_actions import PanelStand
    h = PanelStand(tmp_path, identity=True)
    render = h.app.bounded_s2s.tts
    played, pending, adoption = [], None, None
    lighting_entered, lighting_release = asyncio.Event(), asyncio.Event()
    original_lighting = h.app._set_dialogue_lighting_phase
    async def lighting(session_id, phase, **kwargs):
        if (stage == 'lighting' and phase == 'output' and h.state.active_audio_id == 'CLINIC_INTRO'
                and not lighting_entered.is_set()):
            assert CLINIC_INTRO in render.texts
            lighting_entered.set()
            await lighting_release.wait()
        return await original_lighting(session_id, phase, **kwargs)
    h.app._set_dialogue_lighting_phase = lighting
    h.app.audio.play_pcm_owned = lambda handle, audio: played.append(handle)
    try:
        await h.simulator.action({'action': 'handset', 'state': 'up'})
        await h.control('start'); await h.menu(); await h.key(4)
        if stage == 'synthesizing':
            render.entered.clear()
            render.block = asyncio.Event()
        pending = asyncio.create_task(h.key(1))
        if stage == 'synthesizing':
            await asyncio.wait_for(render.entered.wait(), 2)
        elif stage == 'lighting':
            await asyncio.wait_for(lighting_entered.wait(), 2)
        else:
            await asyncio.wait_for(pending, 2)
            lease = dict(h.app._active_audio['stand'])
            await h.app.receive_async(Event('AudioStarted', 'stand', 1, h.harness.clock.now(),
                'synthetic_native', {**lease, 'response_id': 'CLINIC_INTRO'}, 'clinic-started', h.harness.clock.now()))
            assert h.state.audio_status == 'playing'
        old_lease, state = h.state.playback_lease, h.state
        old_handle = next((handle for handle in played if handle.response_id == 'CLINIC_INTRO'), None)
        if old_handle:
            assert h.stand._pcm_owner_current(old_handle, None)
        h.client.value = doctor_card()
        h.client.value['trigger_topics'] = [{'topic_id': 'parent_absence', 'status': 'active',
                                           'handling': 'avoid_parent_assumptions'}]
        h.client.events.append({'kind': 'patient_ready'})
        adoption = asyncio.create_task(h.boundary.step())
        async def revoked():
            while h.state.playback_lease == old_lease:
                await asyncio.sleep(.001)
        await asyncio.wait_for(revoked(), 2)
        assert h.state is state and h.state.active_audio_id == 'CLINIC_INTRO'
        if old_handle:
            assert not h.stand._pcm_owner_current(old_handle, None)
        if render.block:
            render.block.set()
        lighting_release.set()
        result = await asyncio.wait_for(adoption, 2)
        await asyncio.wait_for(pending, 2)
        assert result['reason'] == 'profile_adopted'
        assert any(effect['type'] == 'audio_stop' for effect in result['outputs'])
        assert render.texts[-1] == NEUTRAL_INTRO
        current = played[-1]
        assert current.response_id == 'CLINIC_INTRO' and current.playback_lease != old_lease
        assert h.stand._pcm_owner_current(current, None)
        if stage != 'playing':
            assert [handle for handle in played if handle.response_id == 'CLINIC_INTRO'] == [current]
        else:
            await h.done(lease)
            assert h.state.active_audio_id == 'CLINIC_INTRO' and h.state.playback_lease == current.playback_lease
        await h.done()
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id is None
    finally:
        if render.block:
            render.block.set()
        lighting_release.set()
        await asyncio.gather(*(task for task in (pending, adoption) if task), return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_clinic_dispatch_rechecks_expected_text_after_lighting_await():
    h = Harness()
    original = h.app._set_dialogue_lighting_phase
    async def lighting(session_id, phase, **kwargs):
        await asyncio.sleep(0)
        if h.state.active_audio_id == 'CLINIC_INTRO' and phase == 'output':
            assert CLINIC_INTRO in h.render.texts
            h.state.accessibility_policy = {'content_constraints': ('adult_neutral',)}
        return await original(session_id, phase, **kwargs)
    h.app._set_dialogue_lighting_phase = lighting
    try:
        await h.button(4); await h.release(4); await h.button(1)
        assert CLINIC_INTRO in h.render.texts
        assert h.state.accessibility_policy['content_constraints'] == ('adult_neutral',)
        assert not any(handle.response_id == 'CLINIC_INTRO' for handle in h.played)
    finally:
        await h.close()
