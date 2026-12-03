"""One stable authored set and an independently owned individual-story question."""
import asyncio

import pytest

from app.foundation.voice_controls import navigation_intent
from test_contextual_story_generation import _make_verified_app
from test_personal_story_generation_ux import enter


@pytest.mark.asyncio
@pytest.mark.parametrize('narrating', [False, True])
async def test_story_menu_has_one_set_and_six_is_individual_topic_not_page(narrating):
    app, send, captured, _, _ = await _make_verified_app()
    try:
        app._owned_menu_voice_capable = lambda: narrating
        state = await enter(app, send)
        page = state.scene_menu_descriptor
        assert page['page'] == 0 and page['page_count'] == 1
        assert page['buttons'] == list(range(1, 8))
        assert len({item['id'] for item in page['items']}) == 5
        assert 'Шесть — своя сказка.' in page['spoken_text']
        origin = app._catalogue_voice_scope('story-ctx')
        result = await send('ButtonPressed', {'button_id': 6})
        assert result['reason'] == 'personal_story_topic_requested'
        assert state.substate == 'individual_story_topic'
        assert state.scene_menu_descriptor == page
        assert state.active_audio_id == 'PERSONAL_STORY_TOPIC'
        assert app._catalogue_voice_scope('story-ctx') != origin
        assert any(item.get('text') == 'Про что хочешь сказку?' for item in app.last_canonical_effects)
        assert not captured
        for phrase in ('Шесть', 'Кнопка шесть', 'Своя сказка', 'Придумай новую'):
            assert navigation_intent(phrase, mode=state.mode, descriptor=page) == 'menu_select_6'
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('replacement', [1, 7, 'hangup'])
async def test_late_topic_question_cannot_play_after_ready_story_back_or_hangup(replacement):
    app, send, captured, _, _ = await _make_verified_app()
    entered, release = asyncio.Event(), asyncio.Event()
    original = app.bounded_s2s.tts.synthesize
    async def held(text, token, cancelled):
        if text == 'Про что хочешь сказку?':
            entered.set()
            await release.wait()
        return await original(text, token, cancelled)
    app.bounded_s2s.tts.synthesize = held
    async def prepare(sid, brief, token, **kwargs):
        assert brief['force_local_catalog']
        return None
    app._prepare_personal_story = prepare
    pending = None
    try:
        await enter(app, send)
        pending = asyncio.create_task(send('ButtonPressed', {'button_id': 6}))
        await asyncio.wait_for(entered.wait(), 2)
        if replacement == 'hangup':
            await send('HandsetPlaced')
        else:
            await send('ButtonPressed', {'button_id': replacement})
        release.set()
        await asyncio.wait_for(pending, 2)
        assert not any(command.get('response_id') == 'PERSONAL_STORY_TOPIC' for command in app.audio.commands)
        assert not captured
    finally:
        release.set()
        if pending: await asyncio.gather(pending, return_exceptions=True)
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_topic_prompt_failure_releases_lease_and_revokes_old_capture():
    app, send, _, _, _ = await _make_verified_app()
    try:
        state = await enter(app, send)
        await send('ButtonPressed', {'button_id': 6})
        scope = app._catalogue_voice_scope('story-ctx')
        lease = dict(app._active_audio['story-ctx'])
        await send('AudioFailed', {**lease, 'response_id': lease['content_id']})
        assert state.active_audio_id is None and not app._active_audio
        assert app._catalogue_voice_scope('story-ctx') != scope
        assert state.mode == 'personal_story_theme'
        assert state.expected_inputs == [*(f'button_{i}' for i in range(1, 8)), 'handset_down', 'speech']
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,cancel', [(1, False), (6, False), (6, True)])
async def test_down_story_choice_uses_exact_invitation_and_retains_or_cancels_selection(tmp_path, monkeypatch, button, cancel):
    from app.foundation.personal_story import PersonalStoryService
    from test_panel_session_actions import PanelStand
    monkeypatch.setattr(PersonalStoryService, 'capable', lambda self: True)
    h = PanelStand(tmp_path)
    h.app.audio._private_stream_play = None  # This stand fixture stubs buffered PCM only.
    try:
        await h.control('start'); await h.key(3)
        selected = h.state.scene_menu_descriptor['items'][0]['id']
        await h.key(button)
        assert h.state.mode == 'awaiting_handset'
        assert h.state.handset_invitation['button'] == button
        assert h.app._active_audio['stand']['content_id'] == 'RINGTONE'
        assert not h.app._personal_stories and not h.app._owned_text_jobs
        if cancel:
            await h.key(7)
            assert h.state.mode == 'personal_story_theme'
            assert h.state.pending_mode is None and h.state.handset_invitation is None
            assert not h.app._active_audio
        else:
            await h.simulator.action({'action': 'handset', 'state': 'up'})
            await h.done()  # Complete the exact pickup ring before the deferred action.
            if button == 6:
                assert h.state.mode == 'personal_story_theme'
                assert h.state.substate == 'individual_story_topic'
                assert h.app._active_audio['stand']['content_id'] == 'PERSONAL_STORY_TOPIC'
            else:
                assert h.state.mode == 'personal_story_playing'
                assert h.state.personal_story_selection[0]['id'] == selected
                assert h.app._active_audio['stand']['content_id'] == 'PERSONAL_STORY'
    finally:
        await h.close()


def test_visit_selection_uses_safe_age_gender_interests_without_duplicates_or_reentry_reshuffle():
    from app.foundation.canonical_contract import CanonicalRuntime, CanonicalState
    runtime = CanonicalRuntime()
    runtime.personal_story_capable = True
    orders = set()
    for band in ('1-3', '3-5', '5-7'):
        for gender in ('masculine', 'feminine', 'neutral'):
            state = CanonicalState('synthetic', mode='personal_story_theme', handset='up',
                age_band=band, grammatical_gender=gender, interests=['dinosaurs'],
                personal_story_seed='same-public-test-seed')
            page = runtime._menu_page(state)
            assert len(page.items) == len({item.id for item in page.items}) == 5
            assert all('dinosaurs' in item['tags'] for item in state.personal_story_selection[:3])
            assert runtime._menu_page(state) == page
            orders.add(tuple(item.id for item in page.items))
    assert len(orders) > 1


@pytest.mark.asyncio
@pytest.mark.parametrize('button', range(1, 6))
async def test_each_of_five_buttons_requests_exact_authored_story_without_llm(button):
    app, send, captured, _, _ = await _make_verified_app()
    briefs = []
    async def prepare(sid, brief, token, **kwargs):
        briefs.append(brief)
        return None
    app._prepare_personal_story = prepare
    try:
        state = await enter(app, send)
        expected = state.scene_menu_descriptor['items'][button - 1]['id']
        await send('ButtonPressed', {'button_id': button})
        assert len(briefs) == 1 and briefs[0]['force_local_catalog'] is True
        assert briefs[0]['catalogue_story_id'] == expected
        assert not briefs[0]['custom_topic'] and not captured
        assert 'PHRASE_079' not in app._ux_asset_plays
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_bare_topic_answer_after_six_is_individual_and_held_six_cannot_reask():
    app, send, captured, _, _ = await _make_verified_app()
    briefs = []
    async def prepare(sid, brief, token, **kwargs):
        briefs.append(brief)
        return None
    app._prepare_personal_story = prepare
    try:
        state = await enter(app, send)
        await send('ButtonPressed', {'button_id': 6})
        lease = dict(app._active_audio['story-ctx'])
        assert (await send('ButtonPressed', {'button_id': 6}))['reason'] == 'button_held'
        assert app._active_audio['story-ctx'] == lease
        await send('ButtonReleased', {'button_id': 6})
        await send('AudioCompleted', {**lease, 'response_id': lease['content_id']})
        assert state.active_audio_id is None and state.substate == 'individual_story_topic'
        await send('SpeechReceived', {}, 'Белую сову')
        assert len(briefs) == 1 and briefs[0]['custom_topic'] == 'белую сову'
        assert not briefs[0].get('force_local_catalog')
        assert briefs[0]['catalogue_story_id'] is None
        assert not captured
    finally:
        await app.shutdown_identity()
