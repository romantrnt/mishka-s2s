"""Native menu controls with local synthetic PCM, no provider network or live alerts."""
import asyncio
import hashlib
import json
import struct
import wave
from contextlib import asynccontextmanager

import pytest

from app.foundation.canonical_contract import VoiceManifest
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.s2s import STTResult
from app.foundation.scene_menus import STORY_GUIDE_ASK, STORY_GUIDE_PICK, STORY_GUIDE_ROOT
from clinical_menu_guide_helpers import B, H, Q, S, W, say, scene, tutorial_capture
from test_asr_natural_completion_races import key, sync_sequence
from test_child_button_access import ChildHarness
from test_game_prompt_capture_continuity import complete, completions, started
from test_headless_capture_discontinuity import frames


@pytest.fixture(autouse=True)
def synthetic_recorded_clips(monkeypatch, tmp_path):
    original = ChildHarness.__init__
    selected = {'PHRASE_001', 'PHRASE_008', 'PHRASE_009', 'PHRASE_074', 'PHRASE_075',
                'PHRASE_078', 'PHRASE_091', 'PHRASE_099', 'PHRASE_107', 'PHRASE_108'}

    def with_clips(h):
        original(h)
        manifest = h.app.voice_manifest.manifest.document
        assets = []
        for item in manifest['assets']:
            if item['phrase_id'] not in selected:
                continue
            clip = tmp_path / (item['phrase_id'] + '.wav')
            with wave.open(str(clip), 'wb') as out:
                out.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                out.writeframes(struct.pack('<2h', 600, -600) * 1200)
            assets.append(dict(item, asset_path=clip.name,
                               asset_sha256=hashlib.sha256(clip.read_bytes()).hexdigest(),
                               status='approved', duration_ms=100, sample_rate=24000,
                               channels=1, sample_width_bits=16))
        path = tmp_path / 'test-manifest.json'
        path.write_text(json.dumps(dict(manifest, assets=assets)))
        h.app.voice_manifest.manifest = VoiceManifest(path)

    monkeypatch.setattr(ChildHarness, '__init__', with_clips)


@asynccontextmanager
async def repeat(phase):
    async with tutorial_capture() as (h, stand):
        try:
            await complete(h, stand)
            token = h.app.sessions.get(h.sid).cancellation_token
            await h.send('ExhibitionMenuWaveComplete', {'token': token})
            assert h.state.mode == 'exhibition_menu_repeat_prompt'
            await started(h)
            if phase == 'listen':
                await complete(h, stand)
                assert h.state.mode == 'exhibition_menu_repeat_listen'
            assert h.state.root_menu_heard
            assert stand._headless_audio_accepting()
            monitor = OperatorMonitor()
            h.app.technical_state_observer = monitor.observe
            yield h, stand, monitor
        finally:
            await h.app._cleanup_session_resources(h.sid)


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('phase', ['prompt', 'listen'])
@pytest.mark.parametrize('text', [Q, S])
async def test_closed_question_already_recognized_during_root_repeat_reaches_public_guide(phase, text):
    async with repeat(phase) as (h, stand, monitor):
        old = dict(h.app._active_audio.get(h.sid) or {})
        result = await say(h, stand, text)
        assert len(result['pcm']) == 1
        assert result['updates'] == ['story_menu_guide']
        assert h.state.mode == 'menu_ready' and h.state.active_audio_id == 'STORY_GUIDE'
        assert h.render.texts[-1] == STORY_GUIDE_ROOT and h.state.root_menu_heard
        assert h.state.active_story_id is None
        assert monitor.snapshot()['alert'] is None
        guide = h.played[-1]
        assert stand._pcm_owner_current(guide, None)
        if old:
            sync_sequence(h, stand)
            await h.send('AudioCompleted', {**old, 'response_id': 'PHRASE_009'})
            assert stand._pcm_owner_current(guide, None)
        await complete(h, stand)
        await key(h, stand, 3)
        assert h.state.mode == 'personal_story_theme'
        await started(h)
        # Closing one repeat question doesn't give permission on another page.
        assert (await say(h, stand, 'А что такое своя история?'))['updates'] == ['menu_guide_unaddressed']
        assert (await say(h, stand, S))['updates'] == ['story_menu_guide']
        assert h.render.texts[-1] == STORY_GUIDE_PICK and h.state.active_story_id is None
        assert monitor.snapshot()['alert'] is None


@pytest.mark.parametrize('phase', ['prompt','listen'])
@pytest.mark.parametrize('text,confidence', [
    (B,.99), ('Семён Геннадьевич, что такое новая сказка?',.99),
    ('Что такое новая сказка?',.99),
    ('Она сказала: «Мишка, что такое новая сказка?»',.99),
    ('Один — игры. Два — сказки. Три — новая сказка.',.99),
    ('Три — новая сказка',.99), (W,.99), (Q,.12),
])
async def test_repeat_does_not_give_ordinary_speech_or_prompt_echo_action_authority(phase,text,confidence):
    async with repeat(phase) as (h, stand, monitor):
        before = (h.state.mode,h.state.playback_lease,len(h.render.texts))
        turn = await say(h,stand,text,confidence)
        assert len(turn['pcm']) == 1
        assert (h.state.mode,h.state.playback_lease,len(h.render.texts)) == before
        assert set(turn['updates']).isdisjoint({'story_menu_guide','urgent_safety','help_requested'})
        assert monitor.snapshot()['alert'] is None


@pytest.mark.parametrize('phase', ['prompt','listen'])
@pytest.mark.parametrize('voice,reason', [
    ('Да', 'exhibition_menu_replay_started'), ('Нет','exhibition_menu_repeat_declined'),
    (H,'help_requested'), (Q+' Мне трудно дышать.','urgent_safety'),
])
async def test_exact_repeat_answer_or_real_help_keep_their_actual_priority(phase, voice, reason):
    async with repeat(phase) as (h, stand, monitor):
        result = await say(h,stand,voice)
        assert result['updates'] == [reason]
        status = monitor.snapshot()
        if reason in {'help_requested','urgent_safety'}:
            assert status['alert']['kind'] == reason and h.state.mode == 'safety_stop'
            assert not status['alert']['delivery_confirmed']
            assert len([item for item in status['items'] if item['kind'] == 'alert_opened']) == 1
        else:
            assert status['alert'] is None


@pytest.mark.parametrize('boundary', ['natural', 'button', 'hook', 'capture_reset', 'profile'])
async def test_delayed_pcm_never_guides_replaced_or_untrusted_owner(boundary):
    async with repeat('prompt') as (h, stand, monitor):
        entered, release = asyncio.Event(), asyncio.Event()
        updates = []

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
                return STTResult(Q, .99, 0.)

        async def updated(sid, result):
            updates.append(result['reason'])

        h.app.s2s_audio.recognizer = Recognizer()
        h.app.audio_update_hook = updated
        sync_sequence(h, stand)
        try:
            await frames(stand,.125,6)
            if boundary == 'natural':
                await complete(h,stand)
            await frames(stand,.25,12)
            await frames(stand,0.,18)
            await asyncio.wait_for(entered.wait(),2)
            if boundary == 'button':
                await key(h, stand, 3)  # actual selection wins over old root explanation
                assert h.state.mode == 'personal_story_theme'
            elif boundary == 'hook':
                sync_sequence(h, stand)
                await h.send('HandsetPlaced')
                await h.send('HandsetLifted')
                assert h.state.mode == 'voice_welcome'
            elif boundary == 'capture_reset':
                stand.native_echo.resets += 1
            elif boundary == 'profile':
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
        finally:
            release.set()
        await asyncio.wait_for(completions(h),3)
        if boundary == 'natural':
            assert updates == ['story_menu_guide']
        else:
            assert 'story_menu_guide' not in updates
        assert (h.state.active_audio_id == 'STORY_GUIDE') == (boundary == 'natural')
        assert monitor.snapshot()['alert'] is None


async def test_story_page_wake_is_local_and_bystander_or_own_listing_does_not_take_over():
    async with scene('story') as (h, stand):
        old = h.state.playback_lease
        for text in (B, h.render.texts[-1], W):
            turn = await say(h,stand,text)
            assert turn['pcm'] and h.state.playback_lease == old and 'story_menu_guide' not in turn['updates']
        assert (await say(h,stand,'А что такое своя история?'))['updates'] == ['story_menu_guide']
        assert h.render.texts[-1] == STORY_GUIDE_PICK
        await key(h,stand,7)
        assert h.state.mode in {'root_menu','menu_ready'}
        if h.state.active_audio_id:
            await complete(h,stand)
        assert 'story_menu_guide' not in (await say(h,stand,'А что такое своя история?'))['updates']
        assert (await say(h,stand,W))['updates'] == ['story_menu_guide']
        assert h.render.texts[-1] == STORY_GUIDE_ASK


@pytest.mark.parametrize('boundary', ['aec_unavailable', 'onhook'])
async def test_ordinary_repeat_question_cannot_open_a_missing_native_gate(boundary):
    async with repeat('prompt') as (h, stand, monitor):
        if boundary == 'aec_unavailable':
            stand.native_echo.ready = False
        else:
            await h.send('HandsetPlaced')
        assert not stand._headless_audio_accepting()
        seen = []

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                seen.append(audio)
                return STTResult(Q, .99, 0.)

        h.app.s2s_audio.recognizer = Recognizer()
        await frames(stand, .25, 12)
        await frames(stand, 0., 18)
        await asyncio.wait_for(completions(h), 3)
        assert not seen and h.sid not in h.app._audio_completions
        assert monitor.snapshot()['alert'] is None
