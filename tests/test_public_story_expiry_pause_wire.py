"""Synthetic serial painter and actual verified public-story expiry routing."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path

import pytest

from app.foundation.canonical_contract import FixedStoryManifest, VoiceManifest
from app.foundation.lighting import LightingCommand
from test_onboarding_age_wire_frame import detach, end_payload, install, tone
from test_public_story_identity_expiry import Harness


@pytest.fixture
def synthetic_assets(tmp_path, monkeypatch):
    story_wav = tmp_path / 'synthetic-story.wav'
    story_sha = tone(story_wav, 8000, 600, 960000)
    manifest = json.loads(Path('content/stories/fixed_manifest.json').read_text(encoding='utf-8'))
    manifest['stories']['fixed_aibolit_v1'].update(audio_file=story_wav.name, audio_sha256=story_sha)
    story_path = tmp_path / 'fixed_manifest.json'
    story_path.write_text(json.dumps(manifest))
    original = FixedStoryManifest.__init__

    def local_story(instance, path, root):
        if Path(path).name == 'fixed_manifest.json':
            return original(instance, story_path, tmp_path)
        return original(instance, path, root)

    monkeypatch.setattr(FixedStoryManifest, '__init__', local_story)
    source = json.loads(Path('content/audio/voice_manifest.json').read_text(encoding='utf-8'))
    allowed = {'PHRASE_064', 'PHRASE_066'}
    clips = []
    for item in source['assets']:
        if item['phrase_id'] not in allowed:
            continue
        clip = tmp_path / (item['phrase_id'] + '.wav')
        clips.append(dict(item, asset_path=clip.name, asset_sha256=tone(clip, 24000, 600, 2400),
                          status='approved', sample_rate=24000, channels=1, sample_width_bits=16, duration_ms=100))
    path = tmp_path / 'voice-manifest.json'
    path.write_text(json.dumps(dict(source, assets=clips)))
    return path


@asynccontextmanager
async def on_wire(proto, confirmed, synthetic_assets, *, phase='story_paused', lit_before=True):
    h = await Harness().start(phase, confirmed=confirmed)
    h.app.voice_manifest.manifest = VoiceManifest(synthetic_assets)
    try:
        wire, adapter, output, led, old = install(h, proto)
        try:
            if lit_before:
                # Deliberately include old group 7's digit and emblem: a pause
                # cue must not depend on the prior animation stage.
                led.set_elements(tuple(LightingCommand(i, int(i in {0, 1, 7, 14, 17}), 0) for i in range(18)))
                output.flush()
            yield h, wire, output, led
        finally:
            wire.unblock.set()
            detach(h, adapter, output, led, old)
    finally:
        await h.close()


def lit(wire):
    return {channel: value for channel, value in wire.snapshot().items() if value}


def targets(proto, confirmed):
    target = {1: 1}  # Back's fill, never the physical symbol's indicator.
    if confirmed:
        target[3] = 1
        if proto == 'fill_color':
            target.update({2: 2, 4: 2})  # Keep the resume group's existing fill compensation.
    return target


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
@pytest.mark.parametrize('confirmed', [False, True])
@pytest.mark.parametrize('lit_before', [False, True])
async def test_public_pause_emits_one_complete_frame_without_old_back_symbol(proto, confirmed, lit_before, synthetic_assets):
    async with on_wire(proto, confirmed, synthetic_assets, lit_before=lit_before) as (h, wire, out, led):
        before = len(wire.rows)
        assert (await h.expire())['reason'] == 'public_story_identity_expired'
        out.flush()
        assert h.state.mode == 'story_paused'
        assert (h.state.dialogue_memory.story_checkpoint is not None) == confirmed
        assert ('button_6' in h.state.expected_inputs) == confirmed
        assert 'button_7' in h.state.expected_inputs
        assert lit(wire) == targets(proto, confirmed)
        assert len(wire.rows[before:]) == 18
        assert {channel for _, channel, _, _ in wire.rows[before:]} == set(range(18))
        assert not any(fade for _, _, _, fade in wire.rows[before:])
        assert {int(channel) for channel, state in out.snapshot().items() if state} == ({1, 3} if confirmed else {1})


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
@pytest.mark.parametrize('confirmed', [False, True])
async def test_public_paused_button_meanings_unmodified(proto, confirmed, synthetic_assets):
    async with on_wire(proto, confirmed, synthetic_assets) as (h, wire, out, led):
        assert (await h.expire())['reason'] == 'public_story_identity_expired'
        out.flush()
        previous = lit(wire)
        resume = await h.send('ButtonPressed', {'button_id': 6}, source='hid')
        await h.send('ButtonReleased', {'button_id': 6}, source='hid')
        out.flush()
        if not confirmed:
            assert resume['reason'] == 'public_story_checkpoint_pending'
            assert h.state.mode == 'story_paused' and lit(wire) == previous
        else:
            assert resume['reason'] == 'story_resume_requested'
            assert h.state.mode == 'story_resume_announcement'
            lease = dict(h.app._active_audio[h.sid])
            assert lease['content_id'] == 'PHRASE_064'
            assert (await h.send('AudioCompleted', end_payload(lease), source='public-expiry-test'))[
                'reason'] == 'story_resumed_after_prompt'
            assert h.state.mode == 'fixed_story_playing'
            assert h.app._active_audio[h.sid]['content_id'] == h.story
            effects = h.app.last_canonical_effects
            assert any(e.get('offset_ms') == 23000 and e.get('resolution') == 'story_audio_resumed' for e in effects)
        back = await h.send('ButtonPressed', {'button_id': 7}, source='hid')
        assert back['reason'] == 'story_stopped_by_button'
        assert h.state.mode == 'fixed_story_choice_wave'
        assert await h.send('HandsetPlaced', source='hid')
        out.flush()
        assert lit(wire) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_hangup_revokes_public_pause_frame_with_one_host_line_in_flight(proto, synthetic_assets):
    async with on_wire(proto, True, synthetic_assets) as (h, wire, out, led):
        wire.pause_next = True
        try:
            assert (await h.expire())['reason'] == 'public_story_identity_expired'
            assert await asyncio.to_thread(wire.entered.wait, .7)
            generation = out.diagnostics()['generation']
            before = len(wire.rows)
            await asyncio.wait_for(h.send('HandsetPlaced', source='hid'), 1)
            assert out.diagnostics()['generation'] > generation
        finally:
            wire.unblock.set()
        out.flush()
        assert 18 <= len(wire.rows[before:]) <= 19
        assert lit(wire) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
@pytest.mark.parametrize('problem', ['rights', 'digest'])
async def test_expiry_never_grants_paused_public_resume_to_unverified_asset(proto, problem, synthetic_assets):
    async with on_wire(proto, True, synthetic_assets) as (h, wire, out, led):
        item = h.app.canonical_runtime.stories.stories[h.story]
        if problem == 'rights':
            item['rights_status'] = 'unverified'
        else:
            item['audio_sha256'] = '0' * 64
        assert (await h.expire())['reason'] == 'profile_cleared'
        assert not any(e.get('public_expiry_frame') is True for e in h.app.last_canonical_effects)
        assert h.state.mode != 'story_paused' and 'button_6' not in h.state.expected_inputs
        out.flush()
        assert lit(wire) == {}



@pytest.mark.asyncio
@pytest.mark.parametrize('proto', ['legacy', 'fill_color'])
async def test_expiry_that_resumes_immediately_does_not_emit_the_new_pause_frame(proto, synthetic_assets):
    async with on_wire(proto, True, synthetic_assets, phase='story_resume_announcement') as (h, wire, out, led):
        assert (await h.expire())['reason'] == 'public_story_identity_expired'
        out.flush()
        assert h.state.mode == 'fixed_story_playing'
        assert h.app._active_audio[h.sid]['content_id'] == h.story
        assert any(e.get('offset_ms') == 23000 and e.get('resolution') == 'story_audio_resumed'
                   for e in h.app.last_canonical_effects)
        assert not any(e.get('public_expiry_frame') is True for e in h.app.last_canonical_effects)
