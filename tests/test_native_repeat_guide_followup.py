"""Synthetic PCM/ASR only; no real speaker recognition, device, or operator transport."""
import pytest

from app.foundation.scene_menus import STORY_GUIDE_ROOT
from clinical_menu_guide_helpers import B, H, Q, W, complete, key, say, sync_sequence
from test_native_root_repeat_guide import repeat, synthetic_recorded_clips  # shared native fixture


CALL = 'Мишка, Мишка, ну Мишка'
CHECK = 'Мишка, ты меня слышишь?'
BARE = 'А что такое своя история?'
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('where', ['prompt', 'listen', 'seam'])
@pytest.mark.parametrize('wake', [CALL, CHECK, W])
async def test_repeat_two_turns_preserve_one_prompt_owner(where, wake):
    async with repeat('prompt' if where == 'seam' else where) as (h, stand, mon):
        old = (h.state.playback_lease, h.state.mode, len(h.played), len(h.render.texts))
        timer = h.app._menu_repeat_deadlines.get(h.sid)
        issued = await say(h, stand, wake)
        assert issued['pcm']
        assert (h.state.playback_lease, h.state.mode, len(h.played), len(h.render.texts)) == old
        assert h.app._menu_repeat_deadlines.get(h.sid) == timer
        if where == 'seam':
            await complete(h, stand)
            assert h.state.mode == 'exhibition_menu_repeat_listen'
        reply = await say(h, stand, BARE)
        assert reply['pcm']
        assert reply['updates'] == ['story_menu_guide']
        assert h.render.texts[-1] == STORY_GUIDE_ROOT and not h.state.active_story_id
        assert stand._pcm_owner_current(h.played[-1], None)
        assert mon.snapshot()['alert'] is None
        await complete(h, stand)
        assert 'story_menu_guide' not in (await say(h, stand, BARE))['updates']


@pytest.mark.parametrize('phase', ['prompt','listen'])
@pytest.mark.parametrize('first,confidence', [(None,.99),(B,.99),
    ('Она сказала: «Мишка, ты меня слышишь?»',.99),(CALL,.12)])
async def test_without_verified_direct_call_repeat_does_not_serve_bare_question(phase,first,confidence):
    async with repeat(phase) as (h,stand,mon):
        baseline = h.state.mode,h.state.playback_lease,len(h.render.texts)
        if first:
            recognized = await say(h,stand,first,confidence)
            assert recognized['pcm'] and 'story_menu_guide' not in recognized['updates']
        turn = await say(h,stand,BARE)
        assert turn['pcm'] and 'story_menu_guide' not in turn['updates']
        assert baseline == (h.state.mode,h.state.playback_lease,len(h.render.texts))
        assert not mon.snapshot()['alert']


@pytest.mark.parametrize('boundary', ['expiry','staff','profile','capture','hid','aec','back','hangup'])
async def test_repeat_followup_revokes_on_changed_scope(boundary):
    async with repeat('prompt') as (h,stand,mon):
        await say(h,stand,CALL)
        if boundary == 'expiry':
            h.clock[0] += 8.01
        elif boundary == 'staff':
            heard = await say(h,stand,B)
            assert heard['pcm'] and 'speech_addressed_elsewhere' in heard['updates']
            assert h.state.mode == 'exhibition_menu_repeat_prompt'
        elif boundary == 'profile':
            h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid,0)+1
        elif boundary == 'capture':
            stand._capture_generation = getattr(stand,'_capture_generation',0)+1
        elif boundary == 'hid':
            stand._hid_generation += 1
        elif boundary == 'aec':
            stand.native_echo.resets += 1
        elif boundary == 'back':
            await key(h,stand,3)
            assert h.state.mode == 'personal_story_theme'
            await key(h,stand,7)
            assert h.state.mode in {'menu_ready','root_menu'}
        else:
            sync_sequence(h,stand)
            old_state = h.state
            await h.send('HandsetPlaced')
            await h.send('HandsetLifted')
            assert h.state is not old_state and h.state.mode == 'voice_welcome'
        turn = await say(h,stand,BARE)
        assert 'story_menu_guide' not in turn['updates']
        assert h.state.active_audio_id != 'STORY_GUIDE'
        assert not mon.snapshot()['alert']


@pytest.mark.parametrize('phase', ['prompt','listen'])
@pytest.mark.parametrize('text,reason', [
    ('Да','exhibition_menu_replay_started'),
    ('Нет','exhibition_menu_repeat_declined'),
    (Q,'story_menu_guide'),
    (H,'help_requested'),
    ('Мне трудно дышать','urgent_safety'),
])
async def test_existing_yes_no_address_help_priority_unchanged_after_call(phase,text,reason):
    async with repeat(phase) as (h,stand,mon):
        await say(h,stand,CALL)
        turn = await say(h,stand,text)
        assert turn['updates'] == [reason]
        snap = mon.snapshot()
        if reason in {'help_requested','urgent_safety'}:
            assert snap['alert']['kind'] == reason and not snap['alert']['delivery_confirmed']
            assert len([i for i in snap['items'] if i['kind'] == 'alert_opened']) == 1
        else:
            assert snap['alert'] is None


@pytest.mark.parametrize('phase',['prompt','listen'])
@pytest.mark.parametrize('partial',[False,True],ids=['queued','speaking'])
@pytest.mark.parametrize('last,reason',[(BARE,'story_menu_guide'),
    ('Мне трудно дышать','urgent_safety')])
async def test_split_native_backlog_never_cut_or_demote_newer_speech(phase,partial,last,reason):
    from test_menu_call_overlap import queued_turn

    async with repeat(phase) as (h,stand,mon):
        logs = await queued_turn(h,stand,CALL,last,partial=partial)
        assert logs[-1] == reason
        if reason == 'story_menu_guide':
            assert not mon.snapshot()['alert']
            assert h.render.texts[-1] == STORY_GUIDE_ROOT
        else:
            assert mon.snapshot()['alert']['kind'] == reason
            assert len([item for item in mon.snapshot()['items'] if item['kind'] == 'alert_opened']) == 1


async def test_bare_followup_pcm_continues_during_natural_repeat_completion():
    import asyncio
    from clinical_menu_guide_helpers import STTResult, completions, frames

    async with repeat('prompt') as (h,stand,mon):
        await say(h,stand,CHECK)
        received, updates = [], []

        class ASR:
            async def transcribe(self, audio, cancelled):
                received.append(audio.samples)
                return STTResult(BARE,.99,0.)

        async def updated(sid,result):
            updates.append(result['reason'])

        h.app.s2s_audio.recognizer = ASR()
        h.app.audio_update_hook = updated
        sync_sequence(h, stand)
        await frames(stand,.125,6)
        await complete(h,stand)
        await frames(stand,.25,12)
        await frames(stand,0.,18)
        await asyncio.wait_for(completions(h),3)
        assert len(received) == 1 and received[0][:3072] == (.125,) * 3072
        assert received[0][3072:9216] == (.25,) * 6144
        assert updates == ['story_menu_guide'] and h.render.texts[-1] == STORY_GUIDE_ROOT
        assert mon.snapshot()['alert'] is None
