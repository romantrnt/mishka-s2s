"""Real application ingress for contextual voice navigation and private receipts."""
import copy
from types import SimpleNamespace

import pytest

from app.foundation.activity_requests import ActivityRequestGate, activity_request_matches
from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState
from app.foundation.s2s import ParsedOutput
from test_contextual_game_flow import Harness, ApprovedActivityRequests
from test_conversation_catalogue_gateway import quick_public_audio
from story_catalogue_fixtures import tiny_stories


@pytest.mark.asyncio
@pytest.mark.parametrize('text,mode', [('Игры', 'game_menu'), ('Сказки', 'fixed_story_menu'),
    ('Новые истории', 'personal_story_theme'), ('Давай поболтаем', 'bear_dialogue'), ('Мой день', 'schedule_weather')])
async def test_root_current_voice_opens_the_same_canonical_sections(tmp_path, text, mode):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        result = await h.send('SpeechReceived', text=text)
        assert h.state.mode == mode and result['reason'] == 'voice_open_activity'
        assert not h.model.calls and h.state.handset == 'up'
        assert h.state.active_audio_id == {
            'game_menu': 'MENU_GAME', 'fixed_story_menu': 'MENU_FIXED_STORY',
            'personal_story_theme': 'MENU_STORY_THEMES', 'bear_dialogue': 'DIALOGUE_INTRO',
            'schedule_weather': 'MENU_DAY'}[mode]
        if mode != 'bear_dialogue':
            assert h.state.scene_menu_phase == 'narrating' and mode not in h.state.scene_menu_seen
            await h.done()
            assert mode in h.state.scene_menu_seen
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal', ['AudioCompleted', 'AudioFailed'])
async def test_root_full_repeat_and_section_completion_keep_one_current_listener(terminal):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        assert (await h.send('SpeechReceived', text='Что здесь можно?'))['reason'] == 'root_menu_repeated'
        assert h.state.active_audio_id == 'SECTION_ROOT' and h.state.root_listing_pending
        title = dict(h.app._active_audio[h.state.session_id])
        await h.done()
        assert h.state.active_audio_id == 'PHRASE_008' and not h.state.root_listing_pending
        old = dict(h.app._active_audio[h.state.session_id])
        await h.done()
        assert h.state.mode == 'root_menu' and h.state.active_audio_id is None
        assert (await h.send('SpeechReceived', text='Меню'))['reason'] == 'root_menu_announced'
        current = dict(h.app._active_audio[h.state.session_id])
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert h.app._active_audio[h.state.session_id] == current
        assert current['content_id'] == 'SECTION_ROOT' and current['playback_lease'] != title['playback_lease']
        await h.send('AudioCompleted', {**title, 'response_id': title['content_id']})
        assert h.app._active_audio[h.state.session_id] == current
        await h.send(terminal, {**current, 'response_id': current['content_id']})
        assert h.state.mode == 'root_menu' and h.state.active_audio_id is None
        assert 'speech' in h.state.expected_inputs
        if terminal == 'AudioFailed':
            assert h.state.audio_status == 'failed'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_recorded_story_receipt_requires_current_started_playback_and_stays_private(tmp_path):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.send('SpeechReceived', text='Сказки')
        await h.send('SpeechReceived', text='Один')
        assert h.state.mode == 'fixed_story_playing'
        story = h.state.active_story_id
        first = dict(h.app._active_audio[h.state.session_id])
        await h.send('AudioStarted', {**first, 'response_id': story})
        await h.done()
        receipt = copy.deepcopy(h.state.dialogue_memory.last_story)
        assert receipt['story_id'] == story and receipt['kind'] == 'recorded'
        assert receipt['outcome'] == 'completed' and receipt['playback_started'] and receipt['playback_completed']
        assert 'last_story' not in repr(h.state.snapshot())
        # A terminal from the old story cannot rewrite the result or cancel a new one.
        h.app.canonical_runtime._start_fixed_story(h.state, story)
        owner = copy.deepcopy(h.state._story_memory_owner)
        await h.send('AudioFailed', {**first, 'response_id': story})
        assert h.state.dialogue_memory.last_story == receipt
        assert h.state._story_memory_owner == owner
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_cancelled_queued_story_is_not_recorded_as_heard(tmp_path):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.send('SpeechReceived', text='Сказки')
        await h.send('SpeechReceived', text='Один')
        await h.send('SpeechReceived', text='Останови сказку')
        receipt = h.state.dialogue_memory.last_story
        assert receipt['outcome'] == 'cancelled'
        assert receipt['playback_started'] is False and receipt['playback_completed'] is False
        await h.send('SpeechReceived', text='Позови взрослого')
        assert h.state.mode == 'safety_stop' and h.state.dialogue_memory.last_story is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_observed_playback_before_pause_survives_the_announcement_lease(tmp_path):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.send('SpeechReceived', text='Сказки')
        await h.send('SpeechReceived', text='Один')
        story = h.state.active_story_id
        lease = h.app._active_audio[h.state.session_id]
        # The real browser/native lifecycle updates this marker directly;
        # it need not send a separate canonical AudioStarted event.
        assert h.app._mark_audio_effect_lifecycle(story, 'playing',
            session_id=h.state.session_id, generation=lease['generation'],
            playback_id=lease['playback_id'], playback_lease=lease['playback_lease'])
        async def fake_pause():
            return {'story_id': story, 'offset_ms': 50}
        h.app.audio.pause = fake_pause
        await h.send('SpeechReceived', text='Пауза')
        assert h.state.mode == 'story_pause_announcement'
        await h.done()
        await h.send('SpeechReceived', text='Назад')
        receipt = h.state.dialogue_memory.last_story
        assert receipt['outcome'] == 'cancelled' and receipt['playback_started'] is True
        assert receipt['playback_completed'] is False
        assert 'current_lease_started' not in receipt
    finally:
        await h.close()


def test_authored_pause_uses_the_same_confirmed_checkpoint_path():
    runtime = CanonicalRuntime()
    state = CanonicalState('authored', mode='personal_story_playing', handset='up',
        active_story_id='PERSONAL_STORY', active_audio_id='PERSONAL_STORY', playback_lease='story')
    runtime.sessions[state.session_id] = state
    def send(kind, payload):
        return runtime.handle(CanonicalEvent(kind, state.session_id,
            state.last_sequence_by_source.get('test', 0) + 1, state.state_version, 'test', payload))
    paused = send('VoiceIntentReady', {'intent': 'pause_story', 'safety_severity': 'none'})
    assert state.mode == 'story_pause_announcement'
    assert any(e['type'] == 'story_audio_pause' for e in paused['effects'])
    send('StoryPositionUpdated', {'story_id': 'PERSONAL_STORY', 'offset_ms': 550})
    send('AudioCompleted', {'response_id': 'PHRASE_062', 'playback_lease': state.playback_lease})
    assert state.mode == 'story_paused'
    send('VoiceIntentReady', {'intent': 'resume_story', 'safety_severity': 'none'})
    assert state.mode == 'story_resume_announcement'
    resumed = send('AudioCompleted', {'response_id': 'PHRASE_064', 'playback_lease': state.playback_lease})
    assert state.mode == 'personal_story_playing'
    assert any(e['type'] == 'play_personal_story' and e['checkpoint']['offset_ms'] == 550 for e in resumed['effects'])


def test_navigation_epoch_is_private_changes_only_on_actual_scene_changes():
    runtime = CanonicalRuntime()
    state = CanonicalState('epoch', mode='root_menu', handset='up')
    runtime._decision(state, [], 'ignored')
    assert getattr(state, '_navigation_epoch', 0) == 0 and state.active_audio_id is None
    state.mode = 'game_menu'
    runtime._decision(state, [], 'entered')
    epoch = state._navigation_epoch
    runtime._decision(state, [], 'ignored')
    assert state._navigation_epoch == epoch
    state.mode = 'root_menu'
    runtime._decision(state, [], 'back')
    assert state._navigation_epoch == epoch + 1 and state.active_audio_id == 'PHRASE_008'
    assert not state.root_menu_heard
    assert '_navigation_epoch' not in repr(state.snapshot())


@pytest.mark.asyncio
@pytest.mark.parametrize('available,text,allowed', [(False, 'Хочу новую сказку', False),
    (True, 'Мне нравятся новые истории', False), (True, 'Мама сказала: «Хочу новую сказку»', False),
    (True, 'Хочу новую сказку', True)])
async def test_authored_catalogue_requires_live_capability_and_current_request(available, text, allowed):
    gate = ActivityRequestGate(ApprovedActivityRequests())
    context = SimpleNamespace(authored_story_available=available)
    action = ParsedOutput('action', 'open_catalog', {'catalog': 'new_stories'})
    receipt = await gate.authorize(text, action, context)
    assert (receipt is not None) is allowed
    if receipt:
        assert activity_request_matches(receipt, text, action, context)
        context.authored_story_available = False
        assert not activity_request_matches(receipt, text, action, context)


@pytest.mark.asyncio
async def test_real_validated_authored_catalogue_action_preserves_conversation_caller():
    h = Harness('<say>Я слушаю тебя.</say>', '<action type="open_catalog" catalog="new_stories"/>')
    quick_public_audio(h)
    try:
        await h.send('SpeechReceived', text='У меня есть кот')
        caller = h.app.conversation_contexts[h.state.session_id]
        history = list(caller.history)
        result = await h.send('SpeechReceived', text='Хочу новую сказку')
        assert len(h.model.calls) == 1 and result['reason'] == 'voice_open_activity'
        assert h.state.mode == 'personal_story_theme' and h.state.activity_return_mode == 'bear_dialogue'
        assert h.state.scene_menu_descriptor['items']
        # Each accepted dialogue turn commits a copy; the caller to retain is
        # the committed context that actually opened this nested activity.
        caller = h.app._game_callers[h.state.session_id]['context']
        assert caller.history[:len(history)] == history
        await h.send('SpeechReceived', text='Назад')
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
        assert h.app.conversation_contexts[h.state.session_id] is caller
        assert caller.history[:len(history)] == history
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_real_application_cannot_launch_authored_catalogue_without_audio_capability():
    h = Harness('<action type="open_catalog" catalog="new_stories"/>')
    quick_public_audio(h)
    h.app.audio.private_pcm_supported = False
    try:
        await h.send('SpeechReceived', text='Хочу новую сказку')
        assert h.state.mode == 'bear_dialogue' and not h.state.personal_story_selection
        assert not h.app._personal_stories
    finally:
        await h.close()


@pytest.mark.parametrize('intent,target,allowed', [
    ('open_game_menu', 'game_menu', True), ('free_speech', 'game_menu', False),
    ('open_bear_dialogue', 'bear_dialogue', True), ('open_fixed_story_menu', 'game_menu', False),
])
def test_graph_does_not_promote_an_ordinary_or_mismatched_root_intent(intent, target, allowed):
    from app.scenarios.canonical_graph import _is_explicitly_allowed
    assert _is_explicitly_allowed('root_menu', target, 'VoiceIntentReady', intent=intent) is allowed


def test_root_return_does_not_queue_a_second_private_or_dynamic_audio_owner():
    runtime = CanonicalRuntime()
    state = CanonicalState('one-owner', mode='bear_dialogue', handset='up')
    runtime._decision(state, [], 'first')
    state.mode = 'root_menu'
    effects = [{'type': 'speak_dynamic', 'text': 'Закончим.'}]
    decision = runtime._decision(state, effects, 'back')
    assert not any(e.get('content_id') == 'SECTION_ROOT' for e in decision['effects'])


@pytest.mark.asyncio
@pytest.mark.parametrize('question', ['listen', 'clarify'])
async def test_wellbeing_repeat_is_not_yes_or_a_request_for_emergency_help(question):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(5)
        assert h.state.mode == 'wellbeing_check'
        if question == 'clarify':
            await h.send('SpeechReceived', text='Да')
        assert h.state.support_question_kind == question
        result = await h.send('SpeechReceived', text='Повтори вопрос')
        assert result['reason'] == 'wellbeing_repeat' and h.state.mode == 'wellbeing_check'
        assert h.state.safety_severity == 'none'
        prompt = 'HELP_INTRO' if question == 'listen' else 'HELP_CLARIFY'
        assert any(e.get('type') == 'dialogue_prompt' and e.get('content_id') == prompt for e in result['outputs'])
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Хочу спросить', 'Хочу рассказать'])
async def test_root_voice_can_open_the_existing_fourth_button_mode(text):
    from app.foundation.clinic_content import DIRECT_ASK_INTRO, DIRECT_TELL_INTRO
    h = Harness(mode='root_menu')
    render = quick_public_audio(h)
    try:
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'bear_dialogue' and h.state.safety_severity == 'none'
        assert h.state.active_audio_id == 'DIALOGUE_INTRO'
        assert render.texts[-1] == (DIRECT_ASK_INTRO if text == 'Хочу спросить' else DIRECT_TELL_INTRO)
        assert h.app.conversation_contexts[h.state.session_id].node_id == 'bear_dialogue'
        assert not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['personal_story_generating', 'personal_story_validating'])
@pytest.mark.parametrize('caller', [None, 'bear_dialogue'])
async def test_preparing_story_voice_cancels_without_needing_audio_or_a_button(mode, caller):
    h = Harness(mode=mode)
    quick_public_audio(h)
    h.state.activity_return_mode = caller
    try:
        result = await h.send('SpeechReceived', text='Отмена')
        assert h.state.mode == ('bear_dialogue' if caller else 'root_menu')
        assert result['reason'] == 'personal_story_cancelled'
        assert not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_named_wellbeing_check_uses_the_existing_question_without_signalling_an_emergency():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.send('SpeechReceived', text='Проверь моё самочувствие')
        assert h.state.mode == 'wellbeing_check' and h.state.safety_severity == 'none'
        assert h.state.support_question_kind == 'listen' and h.state.support_alert_kind == 'help_voice'
        assert 'button_1' not in h.state.expected_inputs and 'button_7' in h.state.expected_inputs and not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_current_authored_story_stop_crosses_the_real_application_graph():
    h = Harness(mode='personal_story_playing')
    quick_public_audio(h)
    h.state.active_story_id = h.state.active_audio_id = 'PERSONAL_STORY'
    h.state.playback_lease = 'authored-current'
    try:
        await h.send('SpeechReceived', text='Останови сказку')
        assert h.state.mode == 'root_menu' and h.state.active_story_id is None
        assert not h.model.calls
    finally:
        await h.close()


def test_a_lone_story_experience_is_private_context_and_is_scrubbed():
    runtime = CanonicalRuntime(optional_identity=True)
    state = CanonicalState('story-only', mode='root_menu', handset='up')
    state.dialogue_memory.last_story = {'story_id': 'fixed_aibolit_v1', 'outcome': 'completed'}
    runtime.sessions[state.session_id] = state
    result = runtime.handle(CanonicalEvent('ClientProfileCleared', state.session_id,
        1, 0, 'max', {'reason_code': 'reset'}, 'clear-story-only'), identity_event_authorized=True)
    assert result['reason'] != 'profile_already_clear'
    assert state.dialogue_memory.last_story is None


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Не выбирай один', 'Мама сказала: «один»', 'Один или другой ответ'])
async def test_nonanswer_speech_cannot_score_or_consume_a_quiz_attempt(text):
    from app.foundation.game_engine import start, finish_prompt
    h = Harness(mode='game_active')
    h.state.active_game_id = 'quiz'
    h.state.game_engine_state = finish_prompt(start('quiz', age_band=h.state.age_band,
        seed=1, now=h.clock, sequence=0, selection_button=2, immersive=True), h.clock).state
    h.state.game_audio_stage = 'playing'
    h.state.expected_inputs = ['speech', 'handset_down']
    try:
        assert h.state.mode == 'game_active' and h.state.game_audio_stage == 'playing'
        before = h.state.game_engine_state
        result = await h.send('SpeechReceived', text=text)
        assert result['reason'] == 'game_voice_ignored'
        assert h.state.game_engine_state == before
    finally:
        await h.close()


@pytest.mark.parametrize('text', ['2', 'Два', 'Ответ: два', 'Я выбираю второй вариант'])
def test_explicit_quiz_number_keeps_button_meaning_when_option_labels_are_numbers(text):
    from dataclasses import replace
    from app.foundation.game_engine import start
    engine = start('quiz', age_band='5-7', seed=1, now=1., sequence=0,
                   selection_button=2, immersive=True)
    challenge = replace(engine.deck[0], options=((1, '2'), (2, '4')), answer=1)
    engine = replace(engine, deck=(challenge,))
    assert CanonicalRuntime._match_game_voice_button(engine, text) == 2


@pytest.mark.parametrize('text', ['Слон', 'Это слон', 'Мой ответ: слон'])
def test_complete_quiz_option_label_remains_a_valid_spoken_answer(text):
    from dataclasses import replace
    from app.foundation.game_engine import start
    engine = start('quiz', age_band='5-7', seed=1, now=1., sequence=0,
                   selection_button=2, immersive=True)
    challenge = replace(engine.deck[0], options=((1, 'Слон'), (2, 'Кот')), answer=1)
    engine = replace(engine, deck=(challenge,))
    assert CanonicalRuntime._match_game_voice_button(engine, text) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('nested', ['menu', 'recorded', 'authored'])
@pytest.mark.parametrize('command,target', [
    pytest.param('В главное меню', 'root_menu', id='explicit-main'),
    pytest.param('Открой главное меню', 'root_menu', id='open-main'),
    pytest.param('Назад', 'bear_dialogue', id='generic-back'),
    pytest.param('Вернёмся назад', 'bear_dialogue', id='natural-back'),
])
async def test_explicit_main_menu_does_not_mean_the_nested_conversation_caller(nested, command, target):
    from test_activity_conversation_context import flow
    action = ('<action type="play_story" story_id="fixed_aibolit_v1"/>' if nested == 'recorded' else
              '<action type="open_catalog" catalog="new_stories"/>' if nested == 'authored' else
              '<action type="open_catalog" catalog="games"/>' if nested == 'game' else
              '<action type="open_catalog" catalog="stories"/>')
    h = flow('<say>У кота мягкая шерсть.</say>', action)
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        request = {'recorded': 'Хочу послушать Айболита', 'authored': 'Хочу новую сказку',
                   'game': 'Хочу поиграть', 'menu': 'Хочу послушать сказки'}[nested]
        await h.send('SpeechReceived', text=request)
        if nested == 'authored':
            await h.send('SpeechReceived', text='Один')
            assert h.state.mode == 'personal_story_playing'
        caller = h.app._game_callers[h.state.session_id]['context']
        await h.send('SpeechReceived', text=command)
        assert h.state.mode == target
        assert h.state.active_story_id is None and h.state.active_game_id is None
        assert h.state.active_audio_id == ('SECTION_ROOT' if target == 'root_menu' else 'DIALOGUE_RETURN')
        if target == 'bear_dialogue':
            assert h.app.conversation_contexts[h.state.session_id] is caller
            assert caller.history[:len(history)] == history
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('command,target', [
    ('В главное меню', 'root_menu'), ('Открой главное меню', 'root_menu'),
    ('Назад', 'bear_dialogue'), ('Вернёмся назад', 'bear_dialogue'),
])
async def test_explicit_main_menu_and_contextual_back_keep_distinct_game_returns(command, target):
    from test_stage1_nested_game_integrity import NestedGame
    h = NestedGame()
    try:
        caller, history, _, _ = await h.launch('free_lights')
        await h.terminal()
        assert h.state.game_audio_stage == 'playing'
        await h.send('SpeechReceived', text=command)
        assert h.state.mode == target and h.state.game_engine_state is None
        assert h.state.active_audio_id == ('SECTION_ROOT' if target == 'root_menu' else 'DIALOGUE_RETURN')
        assert h.sid not in h.app._game_timer_scopes
        if target == 'bear_dialogue':
            assert h.app.conversation_contexts[h.sid] is caller and caller.history == history
    finally:
        await h.close()
