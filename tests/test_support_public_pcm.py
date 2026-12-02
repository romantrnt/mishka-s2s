"""Root4 public PCM owns exact leases; all providers/physical output are synthetic."""
import asyncio
from dataclasses import replace

import pytest

from app.foundation.clinic_content import (
    ASK_INTRO, CLINIC_INTRO, DEFAULT_DIALOGUE_INTRO, STORY_PAUSE_GUIDE,
    SUPPORT_MENU_TEXT, TELL_INTRO,
)
from app.foundation.public_menu_audio import enable_public_menu_audio_cache
from test_scene_menu_runtime import Harness


@pytest.mark.asyncio
@pytest.mark.parametrize('button,content,text', [(1, 'CLINIC_INTRO', CLINIC_INTRO),
    (2, 'DIALOGUE_INTRO', TELL_INTRO), (3, 'DIALOGUE_INTRO', ASK_INTRO)])
async def test_actual_root4_menu_and_three_intros_have_pcm_and_same_owner_completion(button, content, text):
    h = Harness()
    cache = enable_public_menu_audio_cache(h.app)
    try:
        await h.button(4); await h.release(4)
        assert h.state.mode == 'support_menu' and h.played[-1].response_id == 'MENU_SUPPORT'
        assert h.render.texts[-1] == SUPPORT_MENU_TEXT and cache.snapshot()['entries'] == 0
        await h.button(button)
        assert h.state.mode == 'bear_dialogue' and h.played[-1].response_id == content
        assert h.render.texts[-1] == text and h.state.safety_severity == 'none'
        lease = dict(h.app._active_audio[h.sid])
        assert lease['content_id'] == content and cache.snapshot()['entries'] == 0
        await h.complete()
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id is None
        assert 'speech' in h.state.expected_inputs
        await h.send('AudioCompleted', {**lease, 'response_id': content})
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [DEFAULT_DIALOGUE_INTRO, TELL_INTRO, ASK_INTRO])
async def test_three_exact_public_intros_use_native_stream_without_menu_cache(text):
    from test_owned_menu_native_stream import close, setup
    h, native, cache, sink = setup()
    h.state.mode = 'bear_dialogue'
    h.state.active_audio_id, h.state.playback_lease = 'DIALOGUE_INTRO', 'intro-owned'
    native.release.set()
    try:
        assert await h.app._stream_menu_audio(h.sid, text,
            {'content_id': 'DIALOGUE_INTRO', 'playback_lease': 'intro-owned'}, 0, lambda: True)
        await asyncio.wait_for(sink.finished.wait(), 1)
        assert native.calls[-1] == ('native', text)
        assert not sink.errors and cache.snapshot()['entries'] == 0
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
async def test_native_support_menu_is_validated_but_never_cached_or_exported():
    from test_owned_menu_native_stream import close, request_menu, setup
    h, native, cache, sink = setup()
    native.release.set()
    try:
        await request_menu(h, 'support_menu')
        await asyncio.wait_for(sink.finished.wait(), 1)
        assert native.calls[-1] == ('native', SUPPORT_MENU_TEXT)
        assert not sink.errors and cache.snapshot()['entries'] == 0
        with pytest.raises(ValueError):
            await h.app._export_public_menu_audio('MENU_SUPPORT', '3-5', 0, 'metadata')
        with pytest.raises(ValueError):
            await h.app._export_public_menu_audio('CLINIC_INTRO', '3-5', 0, 'metadata')
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
async def test_fixed_support_section_uses_existing_public_literal_cache_and_export_policy():
    h = Harness()
    cache = enable_public_menu_audio_cache(h.app)
    h.state.mode = 'support_menu'
    h.state.active_audio_id, h.state.playback_lease = 'SECTION_SUPPORT', 'section-owned'
    effect = {'content_id': 'SECTION_SUPPORT', 'playback_lease': 'section-owned'}
    text = 'Ты в меню «Рассказать или спросить».'
    try:
        assert await h.app._render_typed_audio(h.sid, text, effect, 0, lambda: True) is not None
        assert await h.app._render_typed_audio(h.sid, text, effect, 1, lambda: True) is not None
        assert h.render.texts == [text] and cache.snapshot()['hits'] == 1
        value = await h.app._export_public_menu_audio('SECTION_SUPPORT', '3-5', 0, 'metadata')
        assert value['text'] == text and value['samples'] == 2
    finally:
        await h.close()


def literal(h, content):
    h.state.mode = 'bear_dialogue' if content == 'CLINIC_INTRO' else 'story_pause_announcement'
    h.state.active_audio_id, h.state.playback_lease = content, 'literal-owned'
    return CLINIC_INTRO if content == 'CLINIC_INTRO' else STORY_PAUSE_GUIDE


@pytest.mark.asyncio
async def test_dynamic_pause_guide_keeps_actual_app_phase_completion_and_never_plays_original_asset():
    from app.foundation.domain import SessionRecord
    h = Harness()
    text = literal(h, 'PHRASE_062')
    h.app.sessions.save(SessionRecord(h.sid, 'synthetic', 'synthetic', handset_up=True,
                                    current_node='story_pause_announcement'))
    effect = {'content_id': 'PHRASE_062', 'playback_lease': 'literal-owned'}
    def forbidden(*args, **kwargs): raise AssertionError('original narrator asset must not play')
    h.app.audio.play_owned = forbidden
    try:
        audio = await h.app._render_typed_audio(h.sid, text, effect, 0, lambda: True)
        assert audio is not None
        h.app._play_typed_audio(h.sid, audio, effect, 0, journal_text=text)
        assert h.played[-1].response_id == 'PHRASE_062'
        assert h.render.texts == [STORY_PAUSE_GUIDE]
        await h.complete()
        assert h.state.mode == 'story_paused' and h.state.active_audio_id is None
        assert 'button_7' in h.state.expected_inputs
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['CLINIC_INTRO', 'PHRASE_062'])
async def test_exact_public_literal_still_requires_mandatory_trusted_validation(content):
    from types import SimpleNamespace
    h = Harness()
    text = literal(h, content)
    seen = []
    async def deny(value, **kwargs):
        seen.append(value)
        return SimpleNamespace(allowed=False)
    h.app.bounded_s2s.response_validator.validate_trusted = deny
    try:
        assert await h.app._render_typed_audio(h.sid, text,
            {'content_id': content, 'playback_lease': 'literal-owned'}, 0, lambda: True) is None
        assert seen == [text] and not h.render.texts
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['CLINIC_INTRO', 'PHRASE_062'])
@pytest.mark.parametrize('change', ['text', 'mode', 'lease', 'safety'])
async def test_fixed_public_literal_cannot_render_arbitrary_text_or_wrong_owner(content, change):
    h = Harness()
    text = literal(h, content)
    effect = {'content_id': content, 'playback_lease': 'literal-owned'}
    if change == 'text': text += ' Частная медицинская карточка.'
    elif change == 'mode': h.state.mode = 'root_menu'
    elif change == 'lease': effect['playback_lease'] = 'foreign'
    else: h.state.safety_severity = 'concern'
    try:
        assert await h.app._render_typed_audio(h.sid, text, effect, 0, lambda: True) is None
        assert not h.render.texts
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['CLINIC_INTRO', 'PHRASE_062'])
@pytest.mark.parametrize('change', ['lease', 'state', 'safety', 'hangup'])
async def test_literal_owner_is_rechecked_after_tts_await_even_if_caller_guard_stays_true(content, change):
    h = Harness()
    text = literal(h, content)
    h.render.block = asyncio.Event()
    pending = asyncio.create_task(h.app._render_typed_audio(h.sid, text,
        {'content_id': content, 'playback_lease': 'literal-owned'}, 0, lambda: True))
    try:
        await asyncio.wait_for(h.render.entered.wait(), 1)
        if change == 'lease': h.state.playback_lease = 'new-owner'
        elif change == 'state': h.app.canonical_runtime.sessions[h.sid] = replace(h.state)
        elif change == 'safety': h.state.safety_severity = 'concern'
        else: h.state.handset = 'down'
        h.render.block.set()
        assert await asyncio.wait_for(pending, 1) is None
        assert not h.played
    finally:
        h.render.block.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('content,mode,substate', [('CLINIC_INTRO', 'bear_dialogue', 'listening'),
    ('PHRASE_062', 'story_pause_announcement', 'announcing'),
    ('PHRASE_062', 'game_active', 'game_exit_confirmation')])
@pytest.mark.parametrize('revoked', [False, True])
async def test_actual_stand_public_literal_pcm_keeps_content_id_lease_and_physical_fences(content, mode, substate, revoked):
    from test_owned_private_pcm import AUDIO, HANDLE, install, setup, start
    stand = await setup()
    handle = replace(HANDLE, response_id=content)
    state = stand.application.canonical_runtime.sessions[handle.session_id]
    state.mode, state.substate = mode, substate
    state.profile_ref = state.identity_request_id = None
    state.identity_capabilities = []
    install(stand, handle)
    if revoked: state.playback_lease = 'another-owner'
    try:
        await asyncio.gather(*start(stand, handle, AUDIO))
        assert bool(stand.playback.played) is not revoked
        assert bool(stand.events) is not revoked
        if not revoked:
            assert stand.events[0].event_type == 'AudioCompleted'
            assert stand.events[0].payload['response_id'] == content
            assert stand.events[0].payload['playback_lease'] == handle.playback_lease
    finally:
        await stand.aclose()


@pytest.mark.asyncio
async def test_support_menu_keeps_physical_capture_half_duplex_and_current_descriptor_buttons():
    from types import SimpleNamespace
    from test_owned_private_pcm import HANDLE, setup
    stand = await setup()
    stand.hardware_mode = 'physical'
    stand.settings = replace(stand.settings, headless_turn_taking=True)
    state = stand.application.canonical_runtime.sessions[HANDLE.session_id]
    state.mode = state.scene_menu_active = 'support_menu'
    state.profile_ref = state.identity_request_id = None
    state.scene_menu_phase = 'ready'
    state.expected_inputs = ['button_1', 'button_2', 'button_3', 'button_7', 'speech']
    state.active_audio_id = state.playback_lease = None
    state.scene_menu_descriptor = stand.application.canonical_runtime._menu_page(state).as_dict()
    stand.application._active_audio.clear()
    stand.application.sessions.get = lambda sid: SimpleNamespace(session_id=HANDLE.session_id,
        current_node='support_menu', handset_up=True)
    try:
        assert stand._interaction_audio_accepting() and stand._headless_turn_taking_enabled()
        assert stand._enabled_buttons(stand.application.sessions.get(HANDLE.session_id)) == [1, 2, 3, 7]
        stand._headless_output_owners.add(object())
        assert not stand._interaction_audio_accepting()
        stand._headless_output_owners.clear()
        state.handset = 'down'
        assert not stand._interaction_audio_accepting()
    finally:
        await stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['none', 'title', 'id', 'unknown_mode'])
async def test_support_panel_projects_only_exact_public_labels_without_context(change):
    from app.foundation.clinic_content import SUPPORT_MENU_ITEMS
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    stand = HardwareIntegrationStand(settings=Settings(profile='mock'), background_scheduler=False)
    page = {'scene': 'support_menu', 'items': [dict(slot=i, id=item_id, title=title,
        private_context='PRIVATE_CARD_CANARY') for i, (item_id, title) in enumerate(SUPPORT_MENU_ITEMS, 1)],
        'buttons': [1, 2, 3, 7], 'spoken_text': 'PRIVATE_CARD_CANARY'}
    canonical = {'mode': 'support_menu', 'scene_menu_descriptor': page,
                 'private_context': 'PRIVATE_CARD_CANARY'}
    if change == 'title': page['items'][0]['title'] = 'PRIVATE_CARD_CANARY'
    elif change == 'id': page['items'][0]['id'] = 'private_card_doctor'
    elif change == 'unknown_mode': canonical['mode'] = page['scene'] = 'unknown_private_menu'
    try:
        result = stand._panel_scene_menu(canonical)
        if change != 'none':
            assert result is None
        else:
            assert result == {'scene': 'support_menu', 'items': [
                {'slot': i, 'title': title} for i, (_, title) in enumerate(SUPPORT_MENU_ITEMS, 1)],
                'buttons': [1, 2, 3, 7]}
            assert 'PRIVATE_CARD_CANARY' not in repr(result)
    finally:
        await stand.aclose()
