"""Normal guest entry reaches owned story generation; providers/PCM are synthetic."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from app.foundation.personal_story import STORY_ID
from app.foundation.stand import UARTLEDController
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech
from test_personal_story_service import engine


TOPIC = 'Хочу сказку про меня, про динозавров и инопланетян'


@pytest_asyncio.fixture
async def topic_entry(monkeypatch):
    h = ChildHarness()
    # This controller keeps the real effect lifecycle on an in-memory output.
    h.app.led = UARTLEDController(None, monotonic_now=h.app.monotonic_now,
                                 background_scheduler=False)
    fixture = engine('6-7')
    bounded = h.app.bounded_s2s
    # Preserve the assembled engine's lifecycle, normalizer and input-safety gates.
    bounded.llm, bounded.tts, bounded.voice = fixture.llm, fixture.tts, fixture.voice
    bounded.response_validator = fixture.response_validator
    captured, catalogue_calls = [], []
    entered, release = asyncio.Event(), asyncio.Event()
    cue_entered, cue_release, cue_queued = (asyncio.Event() for _ in range(3))
    original = fixture.llm.stream_story
    original_render = h.app._render_typed_audio
    original_play = h.app.audio.play_pcm_owned
    cue_texts = []

    async def gated_cue(sid, text, effect, *args):
        if effect.get('content_id') == 'PERSONAL_STORY_STARTING':
            cue_texts.append(text)
            if len(cue_texts) == 1:
                cue_entered.set()
                await cue_release.wait()
        return await original_render(sid, text, effect, *args)

    def observe_play(handle, audio):
        original_play(handle, audio)
        if handle.response_id == 'PERSONAL_STORY_STARTING':
            assert audio.samples and audio.sample_rate > 0
            cue_queued.set()

    monkeypatch.setattr(h.app, '_render_typed_audio', gated_cue)
    monkeypatch.setattr(h.app.audio, 'play_pcm_owned', observe_play)

    async def gated(messages, token, cancelled):
        captured.append(deepcopy(messages))
        if len(captured) == 1:
            entered.set()
            await release.wait()
        async for value in original(messages, token, cancelled):
            yield value

    async def forbidden_catalogue(*args, **kwargs):
        catalogue_calls.append(True)
        raise AssertionError('An individual topic must not render an authored catalogue story')

    fixture.llm.stream_story = gated
    monkeypatch.setattr('app.foundation.demo_story_audio.render', forbidden_catalogue)
    pending = []
    try:
        await h.name(); await h.complete()  # PHRASE_099, then owned optional-name hint.
        assert (await speech(h, 'recognized_pcm', 'Меня зовут Рома'))['reason'] == 'exhibition_age_question_started'
        await h.complete()
        assert (await speech(h, 'recognized_pcm', 'Мне шесть годиков'))['reason'] == 'exhibition_age_selected'
        assert h.state.display_name == 'Рома' and h.state.age_years == 6 and h.state.age_band == '6-7'
        await h.complete()
        # The real light engine reports this boundary; the local clock fixture supplies it.
        assert (await h.send('ExhibitionOnboardingComplete'))['reason'] == 'exhibition_menu_tutorial_started'
        assert (await h.button(3))['reason'] == 'button_mode'
        await h.release(3)
        assert h.state.mode == 'personal_story_theme' and h.state.active_audio_id == 'MENU_STORY_THEMES'
        assert (await h.button(6))['reason'] == 'personal_story_topic_requested'
        await h.release(6)
        assert h.state.active_audio_id == 'PERSONAL_STORY_TOPIC'
        assert (await h.complete())['reason'] == 'personal_story_topic_ready'
        yield SimpleNamespace(h=h, captured=captured, catalogue_calls=catalogue_calls,
                              entered=entered, release=release, pending=pending,
                              cue_entered=cue_entered, cue_release=cue_release,
                              cue_queued=cue_queued, cue_texts=cue_texts)
    finally:
        cue_release.set()
        release.set()
        if h.sid in h.app.canonical_runtime.sessions:
            await h.send('HandsetPlaced')
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), 3)
        h.app.led.cancel_effects(clear=True)
        await h.close()


async def wait_while_generation_pending(event, task, message):
    waiting = asyncio.create_task(event.wait())
    try:
        await asyncio.wait({task, waiting}, timeout=3, return_when=asyncio.FIRST_COMPLETED)
        assert event.is_set(), message
        assert not task.done(), 'Generation must still be held at the synthetic provider gate'
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def request_topic(entry):
    task = asyncio.create_task(speech(entry.h, 'recognized_pcm', TOPIC))
    entry.pending.append(task)
    await wait_while_generation_pending(entry.cue_entered, task, 'Topic confirmation was not attempted')
    await wait_while_generation_pending(entry.entered, task, 'Planning must begin even while confirmation is preparing')
    h = entry.h
    assert h.state.mode == 'personal_story_generating'
    assert h.state.profile_status == 'anonymous' and not h.state.profile_ref and not h.state.identity_request_id
    owner = h.app._personal_stories[h.sid]
    assert owner.identity == (h.state.profile_ref, h.state.identity_request_id)
    assert h.app._personal_story_scope(h.sid, owner) and owner.audio is None
    assert h.state.active_audio_id == 'PERSONAL_STORY_STARTING'
    cue_lease = h.state.playback_lease
    assert cue_lease and h.sid not in h.app._active_audio
    assert not entry.cue_queued.is_set()
    assert len(entry.cue_texts) == 1 and all(word in entry.cue_texts[0]
                                           for word in ('динозавров', 'инопланетян'))
    assert not any(handle.response_id in {'PERSONAL_STORY_STARTING', STORY_ID} for handle in h.played)
    wave = h.app.led.exhibition_effects.snapshot()
    assert wave['active'] and wave['effect'] == 'wave' and wave['wave_loop']
    assert wave['wave_stage_ms'] == 900
    frame = dict(h.app.led.output.snapshot())
    h.clock[0] += .91
    h.app.led.exhibition_effects.advance(h.clock[0])
    assert h.app.led.output.snapshot() != frame, 'The preparing wave must advance while generation waits'
    assert not entry.catalogue_calls
    assert len(entry.captured) == 1
    prompt = entry.captured[0][0]['content']
    brief = json.loads(prompt.split('Brief: ', 1)[1])
    assert brief['topic_request'] == 'меня и динозавров и инопланетян'
    assert brief['age_band'] == '6-7'
    # A guest's spoken name is not a card granting a gender hint.
    assert h.state.grammatical_gender == 'neutral'
    assert brief['profile_hints'] == {'age_years': 6, 'grammatical_gender': 'neutral'}
    assert 'listener explicitly requested a story about themselves' in prompt
    assert 'NEVER listener_name' not in prompt
    assert not any(handle.response_id == STORY_ID for handle in h.played)
    # Model admission and actual PCM queueing have different async boundaries.
    # Release the real renderer and wait on the synthetic output port, not the LLM.
    entry.cue_release.set()
    await wait_while_generation_pending(entry.cue_queued, task, 'Confirmation never reached the audio port')
    assert h.app._personal_stories[h.sid] is owner and owner.audio is None
    cue = dict(h.app._active_audio[h.sid])
    assert cue['content_id'] == h.state.active_audio_id == 'PERSONAL_STORY_STARTING'
    assert cue['playback_lease'] == h.state.playback_lease == cue_lease
    handles = [handle for handle in h.played if handle.response_id == 'PERSONAL_STORY_STARTING']
    assert len(handles) == 1
    assert (handles[0].session_id, handles[0].generation, handles[0].token,
            handles[0].playback_id, handles[0].playback_lease) == (
        h.sid, cue['generation'], cue['token'], cue['playback_id'], cue_lease)
    assert not any(handle.response_id == STORY_ID for handle in h.played)
    return task, cue


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['complete', 'back', 'different_topic', 'hangup'])
async def test_normal_guest_self_and_multiple_subjects_keep_one_current_story_owner(topic_entry, ending):
    entry, h = topic_entry, topic_entry.h
    task, cue = await request_topic(entry)
    owner = h.app._personal_stories[h.sid]
    if ending == 'complete':
        # Finishing the acknowledgement does not finish or replace generation.
        assert (await h.complete())['reason'] == 'personal_story_cue_finished'
        assert h.state.mode == 'personal_story_generating' and h.state.active_audio_id is None
        entry.release.set()
        assert (await asyncio.wait_for(task, 3))['reason'] == 'personal_story_ready'
        assert h.app._personal_stories[h.sid] is owner and not owner.closed
        story = dict(h.app._active_audio[h.sid])
        assert story['content_id'] == STORY_ID and h.state.mode == 'personal_story_playing'
        assert [handle.response_id for handle in h.played].count(STORY_ID) == 1
        await h.send('AudioCompleted', {**cue, 'response_id': 'PERSONAL_STORY_STARTING'})
        assert h.app._active_audio[h.sid] == story and h.state.mode == 'personal_story_playing'
        assert (await h.complete())['reason'] == 'personal_story_finished'
        assert h.state.mode == 'root_menu' and h.sid not in h.app._personal_stories
        assert owner.closed
        returned = dict(h.app._active_audio[h.sid])
        assert returned['content_id'] == h.state.active_audio_id == 'SECTION_ROOT'
        assert returned['playback_lease'] != story['playback_lease']
        for _ in range(2):
            await h.send('AudioCompleted', {**story, 'response_id': STORY_ID})
            assert h.state.mode == 'root_menu' and h.app._active_audio[h.sid] == returned
        assert (await h.complete())['reason'] == 'root_menu_audio_finished'
        assert not h.app._active_audio
    else:
        if ending == 'back':
            await h.button(7); await h.release(7)
            assert h.state.mode == 'root_menu'
        elif ending == 'different_topic':
            result = await speech(h, 'recognized_pcm', 'Лучше про белую сову')
            assert result['reason'] == 'personal_story_ready'
            assert len(entry.captured) == 2
            new_brief = json.loads(entry.captured[1][0]['content'].split('Brief: ', 1)[1])
            assert new_brief['topic_request'] == 'белую сову'
            assert new_brief['profile_hints'] == {'listener_name': 'Рома'}
            assert h.app._personal_stories[h.sid] is not owner
            assert h.state.mode == 'personal_story_playing'
        else:
            await h.send('HandsetPlaced')
            assert h.sid not in h.app.canonical_runtime.sessions
        current = deepcopy(h.app._active_audio.get(h.sid))
        state = h.app.canonical_runtime.sessions.get(h.sid)
        before = state.snapshot() if state else None
        frame = dict(h.app.led.output.snapshot())
        entry.release.set()
        assert (await asyncio.wait_for(task, 3))['reason'] == 'stale_session_generation'
        await h.send('AudioCompleted', {**cue, 'response_id': 'PERSONAL_STORY_STARTING'})
        assert owner.closed
        assert h.app._active_audio.get(h.sid) == current
        state = h.app.canonical_runtime.sessions.get(h.sid)
        assert (state.snapshot() if state else None) == before
        assert h.app.led.output.snapshot() == frame
        assert [handle.response_id for handle in h.played].count(STORY_ID) == (ending == 'different_topic')
    assert not entry.catalogue_calls


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['fresh_topic', 'back'])
async def test_unrecognized_individual_answer_repeats_its_question_without_late_audio(topic_entry, ending):
    entry, h = topic_entry, topic_entry.h
    page = deepcopy(h.state.scene_menu_descriptor)
    old_question = None
    for _ in range(2):
        result = await speech(h, 'recognized_pcm', 'Не знаю')
        assert result['reason'] == 'personal_story_topic_requested'
        assert h.state.mode == 'personal_story_theme' and h.state.substate == 'individual_story_topic'
        assert h.state.active_audio_id == 'PERSONAL_STORY_TOPIC'
        assert h.played[-1].response_id == 'PERSONAL_STORY_TOPIC'
        assert h.state.scene_menu_descriptor == page
        current = dict(h.app._active_audio[h.sid])
        if old_question:
            assert current['playback_lease'] != old_question['playback_lease']
            await h.send('AudioCompleted', {**old_question, 'response_id': 'PERSONAL_STORY_TOPIC'})
            assert h.app._active_audio[h.sid] == current
        old_question = current
        assert not entry.captured and not entry.catalogue_calls
    if ending == 'back':
        await h.button(7); await h.release(7)
        assert h.state.mode == 'root_menu'
        current, before = dict(h.app._active_audio[h.sid]), h.state.snapshot()
        await h.send('AudioCompleted', {**old_question, 'response_id': 'PERSONAL_STORY_TOPIC'})
        assert h.state.snapshot() == before and h.app._active_audio[h.sid] == current
        return
    assert (await h.complete())['reason'] == 'personal_story_topic_ready'
    assert h.state.active_audio_id is None and 'speech' in h.state.expected_inputs
    task, _ = await request_topic(entry)
    entry.release.set()
    assert (await asyncio.wait_for(task, 3))['reason'] == 'personal_story_ready'
