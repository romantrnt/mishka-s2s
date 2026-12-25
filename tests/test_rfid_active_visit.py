"""Max's real private dispatch boundary; card/ASR and hardware are explicit fixtures."""
from copy import deepcopy
import asyncio
import json

import pytest
import pytest_asyncio

from test_max_fresh_ready import Harness
from test_game_conversation_memory import game_voice
from app.foundation.s2s import AudioChunk


@pytest_asyncio.fixture
async def visit():
    h = Harness()
    try:
        yield h
    finally:
        await h.boundary.close()
        await h.app.shutdown_identity()
        await h.app._cleanup_session_resources('software')
        h.led.cancel_effects(clear=True)


async def named_guest(h):
    await h.guest_name()
    await h.complete()
    assert h.state.mode == 'exhibition_age_selection'
    await h.send('ButtonPressed', {'button_id': 4})
    await h.send('ButtonReleased', {'button_id': 4})
    await h.complete()
    assert h.state.display_name == 'Тестик' and h.state.age_years == 4


async def key(h, number):
    result = await h.send('ButtonPressed', {'button_id': number})
    await h.send('ButtonReleased', {'button_id': number})
    return result


async def settle(h):
    for _ in range(15):
        if not h.state.active_audio_id:
            return
        await h.complete()
    raise AssertionError('owned fixture audio did not settle')


async def activity_guest(h, activity, *, word_deck_seed=None):
    game_voice(h)
    h.app.audio.private_pcm_supported = True
    h.app.audio.play_pcm_owned = lambda *args: None
    h.app._load_game_asset = lambda phrase_id, token: AudioChunk((.1,) * 240, 24000, token)
    await named_guest(h)
    await h.send('ExhibitionOnboardingComplete')
    await key(h, 1)
    await settle(h)
    await key(h, 7)
    await settle(h)
    assert h.state.mode == 'root_menu'
    if activity.startswith('game_'):
        await key(h, 1)
        await settle(h)
        if word_deck_seed is not None:
            h.state.word_deck_seed = word_deck_seed
        await key(h, int(activity[-1]))
        await settle(h)
        assert h.state.mode == 'game_active' and h.state.game_audio_stage == 'playing'
    elif activity in {'fixed_story_playing', 'story_paused'}:
        await key(h, 2)
        await settle(h)
        await key(h, 1)
        assert h.state.mode == 'fixed_story_playing'
        if activity == 'story_paused':
            h.app.audio.pause = lambda: {'story_id': h.state.active_story_id, 'offset_ms': 23000}
            await key(h, 6)
            await settle(h)
            assert h.state.mode == 'story_paused'
    elif activity == 'bear_dialogue':
        await key(h, 6)
        await settle(h)
        assert h.state.mode == 'bear_dialogue'


@pytest.mark.asyncio
@pytest.mark.parametrize('activity', ['root_menu', 'bear_dialogue', 'game_1', 'game_2', 'game_3',
    'game_4', 'game_5', 'fixed_story_playing', 'story_paused'])
async def test_valid_card_overrides_guest_identity_without_restarting_current_activity(visit, activity):
    h = visit
    await activity_guest(h, activity)
    state = h.state
    epoch = h.app._session_epochs.get('software', 0)
    mode, substate = state.mode, state.substate
    engine, audio = state.game_engine_state, deepcopy(h.app._active_audio.get('software'))
    story, checkpoint = state.active_story_id, deepcopy(state.dialogue_memory.story_checkpoint)
    h.client.events.append({'kind': 'clear', 'reason_code': 'scan_started'})
    assert (await h.boundary.step())['reason'] == 'guest_profile_preserved'
    h.client.ready(first_name='Карточноеимя', age_years=6)
    result = await h.boundary.step()
    assert result['reason'] == 'profile_adopted', result['reason']
    assert h.state is state and (state.mode, state.substate) == (mode, substate)
    assert state.display_name == 'Карточноеимя' and state.age_years == 6
    assert state.reported_age is None and state.pending_name is None
    assert state.profile_status == 'identified' and state.identity_ready_deadline is None
    assert state.game_engine_state is engine and state.active_story_id == story
    assert state.dialogue_memory.story_checkpoint == checkpoint
    assert h.app._active_audio.get('software') == audio
    assert h.app._session_epochs.get('software', 0) == epoch
    assert h.app._identity_scope_live('software', 'personalize')
    context = h.app._bounded_dialogue_context('software',
        game_id='word_game' if state.active_game_id == 'word_game' else None)
    assert context.profile.display_name == 'Карточноеимя' and context.profile.age == 6
    public = json.dumps([result, h.app.resource_snapshot(), h.app.last_canonical_state], ensure_ascii=False)
    assert 'Карточноеимя' not in public and 'Тестик' not in public


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['scan_started', 'no_personalization', 'invalid_response', 'reader_disconnected'])
async def test_external_lookup_clear_does_not_destroy_the_active_guest_visit(visit, reason):
    h = visit
    await named_guest(h)
    old = h.state
    before = deepcopy(old.snapshot())
    epoch = h.app._session_epochs.get('software', 0)
    h.client.events.append({'kind': 'clear', 'reason_code': reason})
    result = await h.boundary.step()
    assert result['reason'] == 'guest_profile_preserved'
    assert h.state is old and h.state.snapshot() == before
    assert h.state.display_name == 'Тестик' and h.state.age_years == 4
    assert h.app._session_epochs.get('software', 0) == epoch
    assert not h.app._identity_requests and not h.app._canonical_profiles


@pytest.mark.asyncio
async def test_invalid_ready_does_not_erase_guest_name_age_or_current_action(visit):
    h = visit
    await named_guest(h)
    before = deepcopy(h.state.snapshot())
    h.client.ready(first_name='Карточноеимя')
    h.client.events[-1]['_fixture_card']['rfid']['state'] = 'inactive'
    assert (await h.boundary.step())['reason'] == 'invalid_client_profile'
    assert h.state.snapshot() == before
    assert h.state.display_name == 'Тестик' and h.state.age_years == 4
    assert not h.app._identity_requests and not h.app._canonical_profiles


@pytest.mark.asyncio
async def test_reader_poll_error_leaves_a_guest_playing_without_card_authority(visit):
    h = visit
    await activity_guest(h, 'game_1')
    state, engine = h.state, h.state.game_engine_state
    poll = h.client.poll
    h.client.poll = lambda: (_ for _ in ()).throw(RuntimeError('synthetic_poll_failure'))
    try:
        assert (await h.boundary.step())['reason'] == 'client_unavailable'
    finally:
        h.client.poll = poll
    assert h.state is state and state.game_engine_state is engine
    assert state.display_name == 'Тестик' and state.age_years == 4
    assert not h.app._identity_requests and not h.app._canonical_profiles


@pytest.mark.asyncio
@pytest.mark.parametrize('supersede', ['new_card', 'end'])
async def test_old_ready_cannot_replace_new_card_or_end_the_guest_activity(visit, supersede):
    h = visit
    await activity_guest(h, 'game_1')
    state, engine = h.state, h.state.game_engine_state
    receive = h.app._receive_canonical_event
    entered, release = asyncio.Event(), asyncio.Event()
    held = None

    async def delay(event, **kwargs):
        if event.event_type == 'ClientProfileReady' and asyncio.current_task() is held:
            entered.set()
            await release.wait()
        return await receive(event, **kwargs)

    h.app._receive_canonical_event = delay
    h.client.ready(first_name='Староекарточноеимя')
    try:
        held = asyncio.create_task(h.boundary.step())
        await asyncio.wait_for(entered.wait(), 2)
        if supersede == 'new_card':
            h.client.ready(first_name='Новоекарточноеимя')
        else:
            await h.app.session_action('software', 'end', ownership_guard=lambda: True)
        release.set()
        result = await held
        assert result['reason'] in {'stale_profile_context', 'stale_client_generation'}
        assert not h.app._canonical_profiles and not h.app._identity_requests
        if supersede == 'new_card':
            assert h.state is state and state.game_engine_state is engine
            assert state.display_name == 'Тестик'
            assert (await h.boundary.step())['reason'] == 'profile_adopted'
            assert h.state.display_name == 'Новоекарточноеимя'
            assert h.state.game_engine_state is engine
        else:
            assert not h.state.interaction_open and h.state.profile_ref is None
            assert not h.app._active_audio
    finally:
        release.set()
        if held is not None:
            await held
        h.app._receive_canonical_event = receive


@pytest.mark.asyncio
async def test_expired_card_is_rejected_without_changing_guest_activity(visit):
    h = visit
    await activity_guest(h, 'game_1')
    before = deepcopy(h.state.snapshot())
    h.client.ready(first_name='Просроченноеимя')
    h.client.events[-1]['_fixture_card']['rfid']['valid_until'] = '2020-01-01T00:00:00Z'
    assert (await h.boundary.step())['reason'] == 'invalid_client_profile'
    assert h.state.snapshot() == before and h.state.display_name == 'Тестик'
    assert not h.app._identity_requests and not h.app._canonical_profiles


@pytest.mark.asyncio
async def test_explicit_close_still_scrubs_guest_personalization_and_activity(visit):
    h = visit
    await activity_guest(h, 'game_1')
    await h.boundary.close()
    assert h.state.display_name is None and not h.state.dialogue_memory.bounded_turns
    assert h.state.game_engine_state is None and not h.state.interaction_open
    assert not h.app._active_audio and not h.app._canonical_profiles


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['root', 'game_menu', 'game_1', 'game_3'])
async def test_card_upgrades_an_active_silent_visit_without_lifting_or_playing_audio(visit, route):
    h = visit
    result = await h.app.session_action('software', 'start', ownership_guard=lambda: True)
    assert result['reason'] == 'panel_silent_session_started' and h.state.handset == 'down'
    if route != 'root':
        await key(h, 1)
        assert h.state.mode == 'game_menu'
    if route in {'game_1', 'game_3'}:
        await key(h, int(route[-1]))
        assert h.state.mode == 'game_active' and h.state.game_audio_stage == 'playing'
    state, mode, engine = h.state, h.state.mode, h.state.game_engine_state
    h.client.events.append({'kind': 'clear', 'reason_code': 'scan_started'})
    assert (await h.boundary.step())['reason'] == 'guest_profile_preserved'
    h.client.ready(first_name='Карточноеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state is state and state.mode == mode and state.game_engine_state is engine
    assert state.handset == 'down' and state.silent_mode
    assert state.identity_ready_deadline is None and state.display_name == 'Карточноеимя'
    assert not h.app._active_audio and h.app._identity_scope_live('software')


@pytest.mark.asyncio
async def test_missing_card_name_and_age_do_not_fall_back_to_guest_claims(visit):
    h = visit
    await activity_guest(h, 'game_1')
    h.client.ready(first_name=None, age_years=None)
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state.display_name is None and h.state.age_years is None
    assert h.state.pending_name is None and h.state.reported_age is None
    context = h.app._canonical_audio_context('software')
    assert context.profile.display_name is None and context.profile.age is None
    assert 'Тестик' not in context.system_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize('activity', ['game_1', 'game_2', 'game_3', 'game_4', 'story_paused'])
async def test_repeat_card_or_another_card_keeps_public_progress_and_drops_old_private_ram(visit, activity):
    h = visit
    await activity_guest(h, activity)
    h.client.ready(first_name='Первоеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    state, mode, engine = h.state, h.state.mode, h.state.game_engine_state
    state.dialogue_memory.bounded_turns.append({'text': 'PRIVATE_OLD_CARD_HISTORY'})
    h.client.events.append({'kind': 'clear', 'reason_code': 'scan_started'})
    cleared = await h.boundary.step()
    assert cleared['reason'] in {'public_game_identity_expired', 'public_story_identity_expired'}
    assert h.state.mode == mode and h.state.game_engine_state is engine
    assert h.state.display_name is None and not h.state.dialogue_memory.bounded_turns
    h.client.ready(first_name='Второеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state.mode == mode and h.state.game_engine_state is engine
    assert h.state.display_name == 'Второеимя'
    assert 'PRIVATE_OLD_CARD_HISTORY' not in h.app._canonical_audio_context('software').system_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize('activity', ['game_2', 'fixed_story_playing'])
async def test_direct_ready_without_scan_started_keeps_public_audio_lease(visit, activity):
    h = visit
    await activity_guest(h, activity)
    h.client.ready(first_name='Первоеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    state, engine = h.state, h.state.game_engine_state
    audio = deepcopy(h.app._active_audio.get('software'))
    old = h.state.identity_request_id
    h.client.ready(first_name='Второеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state is state and state.game_engine_state is engine
    assert h.app._active_audio.get('software') == audio
    assert state.identity_request_id != old and state.display_name == 'Второеимя'


@pytest.mark.asyncio
@pytest.mark.parametrize('authorized', [False, True])
async def test_guest_upgrade_during_pending_public_menu_pcm_does_not_leave_a_stuck_screen(visit, authorized):
    h = visit
    await activity_guest(h, 'root_menu')
    if authorized:
        h.client.ready(first_name='Первоеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
    h.render.block, h.render.entered = asyncio.Event(), asyncio.Event()
    pending = asyncio.create_task(key(h, 1))
    try:
        await asyncio.wait_for(h.render.entered.wait(), 2)
        if authorized:
            h.client.events.append({'kind': 'clear', 'reason_code': 'scan_started'})
            assert (await h.boundary.step())['reason'] == 'public_menu_identity_expired'
        h.client.ready(first_name='Карточноеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        h.render.block.set()
        await pending
        assert h.state.mode == 'game_menu' and h.state.active_audio_id == 'SECTION_GAME'
        assert h.app._active_audio['software']['content_id'] == 'SECTION_GAME'
        await h.complete()
        assert h.state.scene_menu_phase == 'ready' and h.state.display_name == 'Карточноеимя'
    finally:
        h.render.block.set()
        await pending


@pytest.mark.asyncio
async def test_guest_upgrade_does_not_drop_or_extend_existing_idle_deadline(visit):
    h = visit
    await activity_guest(h, 'root_menu')
    owner = h.app._engagement_owners['software']
    deadline, nonce = owner['deadline'], owner['nonce']
    h.client.ready(first_name='Карточноеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.app._engagement_owners['software'] is owner
    assert (owner['deadline'], owner['nonce']) == (deadline, nonce)
    assert owner['scope'] == h.app._engagement_scope('software')


@pytest.mark.asyncio
async def test_late_guest_model_output_cannot_speak_or_commit_after_authoritative_card(visit):
    h = visit
    await activity_guest(h, 'bear_dialogue')
    entered, release = asyncio.Event(), asyncio.Event()
    class SlowModel:
        async def stream(self, messages, request_id, cancelled):
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass
            yield '<say>Тестик любит рисовать.</say>'
    h.app.bounded_s2s.llm = SlowModel()
    pending = asyncio.create_task(h.send('SpeechReceived', text='Я люблю рисовать кота'))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        rendered = len(h.render.texts)
        h.client.ready(first_name='Карточноеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        watchdog = await h.app.watchdog_check_once()
        assert not watchdog['stale_queue_generations']
        assert h.app._identity_scope_live('software')
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
        assert len(h.render.texts) == rendered
        context = h.app._bounded_dialogue_context('software')
        assert context.profile.display_name == 'Карточноеимя'
        assert not any('Тестик любит' in text for _, text in context.history)
        assert h.state.mode == 'bear_dialogue' and not h.app._active_audio
        assert h.app.runtime_status['dialogue_lighting_phase'] == 'listening'
        assert h.app.bounded_s2s.resource_snapshot()['active_tasks'] == 0
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_word_party_keeps_its_rules_when_card_corrects_age_and_next_party_uses_card(visit):
    h = visit
    # This independent ASR fixture is the known Т-chain; a random opener
    # would test the wrong child answer instead of age continuity.
    await activity_guest(h, 'game_5', word_deck_seed=2)
    assert (await h.send('SpeechReceived', text='Трактор'))['reason'] == 'word_game_turn_finished'
    assert h.state.game_engine_state.round == 1
    context = h.app.conversation_contexts['software']
    rules = context._word_game_age_band
    word_state = context._word_state
    assert word_state.used == ('кот', 'трактор', 'рысь') and word_state.required == 'с'
    h.client.ready(first_name='Карточноеимя', age_years=6)
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.app.conversation_contexts['software'] is context and context._word_state == word_state
    assert (await h.send('SpeechReceived', text='Сыр'))['reason'] == 'word_game_turn_finished'
    assert (await h.send('SpeechReceived', text='Соль'))['reason'] == 'word_game_turn_finished'
    assert h.state.game_engine_state.round == 3
    context = h.app.conversation_contexts['software']
    assert context.profile.age == 6 and context._word_game_age_band == rules
    await h.send('ButtonPressed', {'button_id': 7})
    h.clock.value += 6
    await h.send('ButtonReleased', {'button_id': 7})
    await settle(h)
    if h.state.mode == 'root_menu':
        await key(h, 1)
        await settle(h)
    assert h.state.mode == 'game_menu'
    await key(h, 5)
    await settle(h)
    from app.foundation.game_content import normalize_band
    assert h.state.game_engine_state.age_band == normalize_band(h.state.age_band)
    context = h.app._bounded_dialogue_context('software', game_id='word_game')
    assert context._word_game_age_band != rules


@pytest.mark.asyncio
async def test_new_card_during_public_story_checkpoint_transfer_keeps_exact_resume(visit):
    from test_public_story_identity_expiry import Harness as StoryHarness
    h = await StoryHarness().start()
    try:
        card = deepcopy(h.client.card)
        assert (await h.expire())['reason'] == 'public_story_identity_expired'
        transfer = h.app._public_story_checkpoint_transfers[h.sid]
        card['identity']['first_name'] = 'Следующееимя'
        h.client.card = card
        h.client.events.append({'kind': 'patient_ready'})
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        assert h.app._public_story_checkpoint_transfers[h.sid] is transfer
        result = await h.app.accept_public_story_checkpoint(h.sid,
            h.checkpoint(target_generation=transfer['epoch']))
        assert result['reason'] == 'public_story_checkpoint_resumed'
        assert h.state.mode == 'fixed_story_playing' and not h.state.public_story_checkpoint_pending
        assert h.state.display_name == 'Следующееимя'
        assert h.state.dialogue_memory.story_checkpoint['offset_ms'] == 34250
        assert h.app._identity_scope_live(h.sid)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Привет', 'Помоги', 'Хочу умереть'])
async def test_late_asr_from_previous_card_cannot_enter_the_new_card_visit(visit, text):
    from app.foundation.s2s import STTResult
    from test_game_audio_reminder_race import SPEECH, SILENCE
    h = visit
    await activity_guest(h, 'game_1')
    h.client.ready(first_name='Первоеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    entered, release = asyncio.Event(), asyncio.Event()
    class SlowSTT:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult(text, .99, 1., False)
    h.app.s2s_audio.recognizer = SlowSTT()
    pending = asyncio.create_task(h.app.receive_audio_async('software', SPEECH + SILENCE, 500))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        h.client.ready(first_name='Второеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        before = deepcopy(h.state.snapshot())
        release.set()
        result = await pending
        assert result['reason'] == 'stale_session_generation'
        assert h.state.snapshot() == before and h.state.display_name == 'Второеимя'
        assert h.state.safety_severity == 'none' and h.app._identity_scope_live('software')
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_same_card_game_transition_still_preserves_a_delayed_help_disclosure(visit):
    from app.foundation.s2s import STTResult
    from test_game_audio_reminder_race import SPEECH, SILENCE
    h = visit
    await activity_guest(h, 'game_1')
    h.client.ready(first_name='Первоеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    entered, release = asyncio.Event(), asyncio.Event()
    class SlowSTT:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult('Помоги', .99, 1., False)
    h.app.s2s_audio.recognizer = SlowSTT()
    pending = asyncio.create_task(h.app.receive_audio_async('software', SPEECH + SILENCE, 500))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await h.send('ButtonPressed', {'button_id': 7})
        assert h.state.mode == 'game_active'
        assert h.app._game_voice_scope('software') is None
        release.set()
        result = await pending
        assert result['reason'] == 'help_requested'
        assert h.state.mode == 'safety_stop' and h.state.safety_severity == 'concern'
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('return_terminal',['AudioCompleted','AudioFailed'])
async def test_game_called_from_guest_dialogue_returns_to_the_same_caller_with_card_profile(visit,return_terminal):
    from test_contextual_game_flow import Model, ApprovedActivityRequests
    from app.foundation.activity_requests import ActivityRequestGate
    h = visit
    await activity_guest(h, 'bear_dialogue')
    model = Model('<say>У кота мягкая шерсть.</say>', '<action type="offer_game" game_id="quiz"/>')
    h.app.bounded_s2s.llm = model
    h.app.bounded_s2s.activity_request_gate = ActivityRequestGate(ApprovedActivityRequests())
    await h.send('SpeechReceived', text='Я люблю рисовать кота')
    assert (await h.send('SpeechReceived', text='Предложи игру'))['reason'] == 'game_offered'
    await settle(h)
    await key(h, 1)
    old_game=dict(h.app._active_audio['software'])
    await settle(h)
    assert h.state.active_game_id == 'quiz' and h.state.game_return_mode == 'bear_dialogue'
    caller = h.app._game_callers['software']['context']
    history = deepcopy(caller.history)
    turns=caller.turns
    assert history[0][0]=='' and 'Тестик' in history[0][1]
    actual_guest_exchange=history[1:]
    assert actual_guest_exchange==[('Я люблю рисовать кота','У кота мягкая шерсть.'),('Предложи игру','')]
    old_generation=h.app._profile_context_generations.get('software',0)
    h.client.ready(first_name='Карточноеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.app._profile_context_generations['software']>old_generation
    # The same parked guest conversation remains, under the new authorized
    # card identity. The old private name opener is not re-used by that owner.
    assert h.app._game_callers['software']['context'] is caller
    assert caller.history==actual_guest_exchange and caller.turns==turns
    assert caller.profile.display_name == 'Карточноеимя' and caller.profile.age == 6
    await h.send('ButtonPressed', {'button_id': 7})
    h.clock.value += 6
    await h.send('ButtonReleased', {'button_id': 7})
    assert h.state.mode=='bear_dialogue' and h.state.active_audio_id=='DIALOGUE_RETURN'
    returned=dict(h.app._active_audio['software'])
    receipt=h.state.dialogue_memory.pending_spoken_prompt
    spoken_return=h.render.texts[-1]
    assert receipt.text==spoken_return and receipt.playback_id==returned['playback_id']
    assert h.app.conversation_contexts['software'] is caller and caller.history==actual_guest_exchange
    for terminal in ('AudioCompleted','AudioFailed'):
        await h.send(terminal,{**old_game,'response_id':old_game['content_id']})
        assert h.app._active_audio['software']==returned and caller.history==actual_guest_exchange
    await h.send(return_terminal,{**returned,'response_id':'DIALOGUE_RETURN'})
    after=actual_guest_exchange+([('',spoken_return)] if return_terminal=='AudioCompleted' else [])
    assert caller.history==after and caller.turns==turns
    for terminal in ('AudioCompleted','AudioFailed'):
        await h.send(terminal,{**returned,'response_id':'DIALOGUE_RETURN'})
        assert caller.history==after and caller.turns==turns
    # Instrument the actual generated audio port without bypassing its normal
    # owner check. This is a mock PCM sink, not an acoustic assertion.
    playback=h.app.bounded_s2s.playback
    sent=[]
    original_play=playback.play
    async def observe_pcm(audio):
        sent.append((audio.token,audio.session_id))
        return await original_play(audio)
    playback.play=observe_pcm
    rendered=len(h.render.texts)
    model.answers.append('<say>Я слушаю тебя.</say>')
    await h.send('SpeechReceived',text='Давай поговорим о космосе')
    assert sent and all(sid=='software' and not h.app.bounded_s2s.cancel.cancelled(sid,token) for token,sid in sent)
    assert h.render.texts[rendered:]==['Я слушаю тебя.']
    assert not h.app.bounded_s2s.active_queues
    current=h.app.conversation_contexts['software']
    assert current.history==after+[('Давай поговорим о космосе','Я слушаю тебя.')]
    assert current.profile.display_name=='Карточноеимя' and current.profile.age==6 and current.turns==turns+1
    messages=model.calls[-1]
    assert 'Тестик' not in str(messages) and 'Я люблю рисовать кота' in str(messages)
    assert ({'role':'assistant','content':spoken_return} in messages)==(return_terminal=='AudioCompleted')
    assert current._owner[1]==h.state.profile_ref


@pytest.mark.asyncio
@pytest.mark.parametrize('button,mode', [(4, 'support_menu'), (5, 'wellbeing_check')])
async def test_guest_support_state_and_question_continue_after_card(visit, button, mode):
    h = visit
    await activity_guest(h, 'root_menu')
    await key(h, button)
    state = h.state
    assert state.mode == mode and state.safety_severity == 'none'
    question, lease = state.support_question_kind, deepcopy(h.app._active_audio.get('software'))
    h.client.ready(first_name='Карточноеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state is state and state.mode == mode and state.support_question_kind == question
    assert h.app._active_audio.get('software') == lease and state.display_name == 'Карточноеимя'


async def authored_menu(h):
    await activity_guest(h, 'root_menu')
    await key(h, 3)
    await settle(h)
    assert h.state.mode == 'personal_story_theme'
    assert h.state.scene_menu_descriptor['page'] == 0
    assert h.state.scene_menu_descriptor['page_count'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['playing', 'paused', 'generating'])
async def test_guest_current_authored_episode_keeps_owner_pcm_and_pending_generation_after_card(visit, phase):
    h = visit
    await authored_menu(h)
    pending = None
    if phase == 'generating':
        h.render.block, h.render.entered = asyncio.Event(), asyncio.Event()
        pending = asyncio.create_task(key(h, 1))
        await asyncio.wait_for(h.render.entered.wait(), 2)
    else:
        assert (await key(h, 1))['reason'] == 'personal_story_ready'
    try:
        owner = h.app._personal_stories['software']
        if phase == 'paused':
            h.app.audio.pause = lambda: {'story_id': 'PERSONAL_STORY', 'offset_ms': 0}
            await key(h, 6)
            await settle(h)
            assert h.state.mode == 'story_paused'
        state, mode = h.state, h.state.mode
        band, deadline, audio = owner.band, owner.deadline, owner.audio
        lease = deepcopy(h.app._active_audio.get('software'))
        h.client.ready(first_name='Карточноеимя', age_years=6)
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        assert h.state is state and state.mode == mode
        assert h.app._personal_stories['software'] is owner and not owner.closed
        assert owner.identity == (state.profile_ref, state.identity_request_id)
        assert owner.band == band and owner.deadline == deadline and owner.audio is audio
        assert h.app._active_audio.get('software') == lease
        if phase == 'generating':
            h.render.block.set()
            await pending
            assert h.state.mode == 'personal_story_playing' and h.app._personal_stories['software'] is owner
            assert h.app._active_audio['software']['content_id'] == 'PERSONAL_STORY'
    finally:
        if pending is not None:
            h.render.block.set()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_guest_pending_authored_choice_survives_card_then_real_handset_lift(visit):
    h = visit
    game_voice(h)
    h.app.audio.private_pcm_supported = True
    h.app.audio.play_pcm_owned = lambda *args: None
    await h.app.session_action('software', 'start', ownership_guard=lambda: True)
    await key(h, 3)
    assert h.state.scene_menu_descriptor['page'] == 0
    assert h.state.scene_menu_descriptor['page_count'] == 1
    chosen = deepcopy(h.state.personal_story_selection[0])
    await key(h, 1)
    assert h.state.mode == 'awaiting_handset'
    assert h.state.pending_story_theme == chosen['id']
    h.client.ready(first_name='Карточноеимя', age_years=6)
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    assert h.state.personal_story_selection[0] == chosen
    assert h.state.pending_story_theme == chosen['id'] and h.state.handset_invitation
    assert (await h.send('HandsetLifted'))['reason'] == 'pickup_ring_before_deferred_action'
    assert (await h.complete())['reason'] == 'personal_story_ready'
    assert h.state.mode == 'personal_story_playing'
    assert h.app._personal_stories['software'].identity == (h.state.profile_ref, h.state.identity_request_id)


@pytest.mark.asyncio
async def test_new_explicit_story_constraints_interrupt_current_guest_story_honestly(visit):
    h = visit
    await authored_menu(h)
    await key(h, 1)
    owner = h.app._personal_stories['software']
    h.client.ready(first_name='Карточноеимя')
    h.client.events[-1]['_fixture_card']['trigger_topics'] = [{
        'topic_id': 'parent_absence', 'status': 'active', 'handling': 'avoid_parent_assumptions'}]
    result = await h.boundary.step()
    assert result['reason'] == 'profile_adopted'
    assert h.state.mode == 'root_menu' and h.state.display_name == 'Карточноеимя'
    assert owner.closed and owner.audio is None and 'software' not in h.app._personal_stories
    assert any(e.get('text') == 'Давай выберем другую сказку.' for e in result['outputs'])
    assert h.state.active_story_id is None


@pytest.mark.asyncio
async def test_guest_authored_stream_keeps_playing_and_rendering_after_card(visit):
    from app.foundation.stand import HeadlessAudioOutput
    h = visit
    await authored_menu(h)
    port, streams = HeadlessAudioOutput(), []
    port.on_asset_play = lambda *args: None
    port.on_cancel = lambda *args: None
    port.on_pcm_play = lambda *args: None
    port.on_pcm_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream, on_cue))
    h.app.audio = port
    entered, release = asyncio.Event(), asyncio.Event()
    synth = h.render.synthesize
    blocked = False
    async def delayed(text, token, cancelled):
        nonlocal blocked
        owner = h.app._personal_stories.get('software')
        if owner is not None and owner.parts and not blocked:
            blocked = True
            entered.set()
            await release.wait()
        return await synth(text, token, cancelled)
    h.render.synthesize = delayed
    requested = asyncio.create_task(key(h, 1))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await asyncio.wait_for(requested, 2))['reason'] == 'personal_story_ready'
        owner = h.app._personal_stories['software']
        handle, stream, cue = streams[-1]
        first, _ = await anext(stream)
        assert first.samples and owner.streaming and not owner.complete
        h.client.ready(first_name='Карточноеимя')
        assert (await h.boundary.step())['reason'] == 'profile_adopted'
        assert h.app._personal_stories['software'] is owner and not owner.closed
        assert owner.identity == (h.state.profile_ref, h.state.identity_request_id)
        release.set()
        tail = [part async for part, _ in stream]
        assert tail and owner.complete and not owner.failed
        assert all(part.token == handle.token for part in tail)
        await h.complete()
        assert h.state.mode == 'root_menu' and 'software' not in h.app._personal_stories
    finally:
        release.set()
        await asyncio.gather(requested, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_authorized_childs_authored_story_is_not_rebound_to_an_unproven_new_card(visit):
    h = visit
    await activity_guest(h, 'root_menu')
    h.client.ready(first_name='Первоеимя')
    assert (await h.boundary.step())['reason'] == 'profile_adopted'
    await key(h, 3)
    await settle(h)
    assert h.state.scene_menu_descriptor['page'] == 0
    assert h.state.scene_menu_descriptor['page_count'] == 1
    assert (await key(h, 1))['reason'] == 'personal_story_ready'
    owner = h.app._personal_stories['software']
    old = owner.identity
    h.client.ready(first_name='Второеимя')
    assert (await h.boundary.step())['reason'] == 'profile_ready'
    assert owner.closed and owner.audio is None and owner.identity == old
    assert 'software' not in h.app._personal_stories
    assert h.state.display_name == 'Второеимя' and h.state.active_story_id is None
