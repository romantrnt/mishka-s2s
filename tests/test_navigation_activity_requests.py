"""Current menu help and requested activities through real APP ownership."""
import json
import pytest

from app.foundation.canonical_services import classify_intent
from app.foundation.clinic_content import DIRECT_ASK_INTRO
from test_activity_conversation_context import flow
from test_activity_request_gate import classified
from test_game_audio_reminder_race import SPEECH, SILENCE
from app.foundation.s2s import MockSpeechRecognizer


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Мишка открой меню сказок', 'Мишка сказки'])
async def test_current_root_story_requests_open_the_actual_recorded_chooser(text):
    h = flow()
    h.state.mode = 'root_menu'
    try:
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'fixed_story_menu' and h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert h.voice.texts[-1] == h.state.scene_menu_descriptor['spoken_text']
        await h.done()  # MENU_FIXED_STORY -> PHRASE_009
        await h.done()  # PHRASE_009 -> repeat_listen
        assert h.state.scene_menu_phase == 'repeat_listen' and h.state.active_audio_id is None
    finally:
        await h.close()


@pytest.mark.parametrize('text', ['Мишка. Сказки.', 'Мишка... Сказки.',
    'Мишка… Сказки.', 'Мишка?! Сказки.', 'Мишка.Сказки.', 'Мишка! Сказки.'])
def test_asr_sentence_punctuation_after_address_preserves_the_whole_short_command(text):
    assert classify_intent(text, mode='game_menu') == 'open_fixed_story_menu'


@pytest.mark.parametrize('text', ['Мишка. Не открывай меню сказок.',
    'Мишка. Мама сказала: сказки.', 'Мишка. «Сказки».'])
@pytest.mark.parametrize('mode', ['root_menu', 'game_menu', 'fixed_story_menu'])
def test_punctuated_address_never_removes_negation_report_or_quotation(text, mode):
    result = classify_intent(text, mode=mode)
    assert not result.startswith('open_') and result != 'menu_repeat'


@pytest.mark.asyncio
async def test_child_pcm_punctuated_short_story_command_opens_the_actual_chooser():
    h = flow()
    h.state.mode = 'root_menu'
    try:
        await h.key(1)
        await h.done()
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('Мишка. Сказки.', .793)
        h.seq += 1
        result = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert result['reason'] == 'voice_open_activity'
        assert h.state.mode == 'fixed_story_menu' and h.state.active_audio_id == 'MENU_FIXED_STORY'
        assert h.voice.texts[-1] == h.state.scene_menu_descriptor['spoken_text'] and not h.model.calls
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Что тут есть?', 'Во что тут можно поиграть?',
                                  'Какие тут сказки?', 'Подскажи что можно выбрать'])
async def test_explicit_help_reads_the_actual_current_descriptor_once(text):
    h = flow()
    h.state.mode = 'root_menu'
    try:
        await h.key(2)
        await h.done()
        before = len(h.voice.texts)
        result = await h.send('SpeechReceived', text=text)
        assert result['reason'] == 'scene_menu_repeat_yes'
        assert h.voice.texts[before:] == [h.state.scene_menu_descriptor['spoken_text']]
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('first,second,mode', [
    ('Хочу поиграть', 'Мишка открой меню сказок', 'fixed_story_menu'),
    ('Хочу послушать сказку', 'Мишка открой меню игр', 'game_menu'),
    ('Хочу новую сказку', 'Мишка открой меню игр', 'game_menu'),
    ('Хочу поиграть', 'Мишка новые истории', 'personal_story_theme')])
async def test_cross_menu_request_keeps_the_existing_conversation_caller(first, second, mode):
    h = flow('<say>У кота мягкая шерсть.</say>')
    h.app.bounded_s2s.activity_request_gate, _ = classified()
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        await h.send('SpeechReceived', text=first)
        caller = h.app._game_callers[h.state.session_id]['context']
        await h.send('SpeechReceived', text=second)
        assert h.state.mode == mode and h.state.activity_return_mode == 'bear_dialogue'
        await h.send('SpeechReceived', text='Назад')
        assert h.state.mode == 'bear_dialogue'
        assert h.app.conversation_contexts[h.state.session_id] is caller
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_generic_current_game_wish_opens_real_menu_without_a_second_yes():
    h = flow('<say>Хочешь поиграть?</say>')
    gate, requests = classified()
    h.app.bounded_s2s.activity_request_gate = gate
    try:
        await h.send('SpeechReceived', text='Мишка я хочу сыграть в игру')
        assert h.state.mode == 'game_menu' and h.state.active_audio_id == 'MENU_GAME'
        assert h.state.pending_game_offer is None and not h.model.calls
        assert len(requests) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('utterance', ['Мишка я хочу поиграть в викторину', 'Мишка, квиз, пожалуйста'])
async def test_named_current_game_request_launches_once_and_returns_the_same_conversation(utterance):
    h = flow('<say>У кота мягкая шерсть.</say>')
    gate, requests = classified()
    h.app.bounded_s2s.activity_request_gate = gate
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send('SpeechReceived', text=utterance)
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'quiz'
        assert h.state.pending_game_offer is None and len(requests) == 1
        assert len(h.model.calls) == 1
        caller = h.app._game_callers[h.state.session_id]['context']
        await h.send('SpeechReceived', text='Не хочу играть')
        assert h.state.mode == 'bear_dialogue'
        assert h.app.conversation_contexts[h.state.session_id] is caller
        assert caller.history[:len(history)] == history
    finally:
        await h.close()


@pytest.mark.parametrize('text', ['Мама сказала: Мишка открой меню сказок',
    'Не открывай меню сказок', '«Мишка сказки»', 'Мне нравятся игры',
    'Я прочитал, что тут есть игры', 'Герой спросил: какие тут сказки'])
@pytest.mark.parametrize('mode', ['root_menu', 'game_menu', 'fixed_story_menu'])
def test_narrative_quotes_and_negation_never_grant_menu_navigation(text, mode):
    result = classify_intent(text, mode=mode)
    assert not result.startswith('open_') and result != 'menu_repeat'


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Мне нравятся игры', 'Не хочу играть, давай поговорим',
    'Мама сказала «хочу поиграть в викторину»', 'Вчера я хотел сыграть в игру'])
async def test_actual_dialogue_does_not_launch_an_unrequested_activity_even_if_model_proposes_one(text):
    h = flow('<action type="offer_game" game_id="quiz"/>', '<say>Я тебя слушаю.</say>')
    gate, requests = classified('allow')
    h.app.bounded_s2s.activity_request_gate = gate
    try:
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'bear_dialogue' and h.state.active_game_id is None
        assert h.state.pending_game_offer is None and not h.app._game_callers
        assert h.voice.texts == ['Я тебя слушаю.']
        assert not requests
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Мишка я хочу сыграть в игру', 'Хочу поиграть в викторину'])
async def test_actual_requested_activity_still_requires_semantic_approval(text):
    h = flow('<say>Я тебя слушаю.</say>')
    gate, requests = classified('block')
    h.app.bounded_s2s.activity_request_gate = gate
    try:
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'bear_dialogue' and h.state.active_game_id is None
        assert h.state.pending_game_offer is None and not h.app._game_callers
        assert h.voice.texts == ['Я тебя слушаю.']
        assert len(requests) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,mode,game', [
    ('Мишка я хочу сыграть в игру', 'game_menu', None),
    ('Мишка я хочу поиграть в викторину', 'game_active', 'quiz')])
async def test_child_pcm_stt_request_opens_the_actual_requested_activity(text, mode, game):
    h = flow('<say>У кота мягкая шерсть.</say>')
    gate, requests = classified()
    h.app.bounded_s2s.activity_request_gate = gate
    h.app.s2s_audio.recognizer = MockSpeechRecognizer(text, .99)
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        h.seq += 1
        result = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert h.state.mode == mode and h.state.active_game_id == game
        assert h.state.pending_game_offer is None and len(requests) == 1
        assert json.loads(requests[0]['messages'][1]['content'])['utterance'] == text
        assert result['reason'] == ('game_started' if game else 'voice_open_activity')
        assert h.state.active_audio_id == ('PHRASE_020' if game else 'MENU_GAME')
        assert len(h.model.calls) == 1
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('request_text,mode', [('Мой день', 'schedule_weather'),
                                             ('Хочу спросить', 'bear_dialogue')])
@pytest.mark.parametrize('back', ['voice', 'button'])
async def test_cross_chooser_day_returns_to_caller_and_direct_question_resumes_it(request_text, mode, back):
    h = flow('<say>У кота мягкая шерсть.</say>', '<say>У облаков разные формы.</say>')
    h.app.bounded_s2s.activity_request_gate, _ = classified()
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send('SpeechReceived', text='Хочу поиграть')
        caller = h.app._game_callers[h.state.session_id]['context']
        assert caller.history[:len(history)] == history
        history = list(caller.history)
        await h.send('SpeechReceived', text=request_text)
        assert h.state.mode == mode
        if mode == 'bear_dialogue':
            # Direct questions resume conversation. They never open safety intake.
            assert h.state.support_conversation_choice == 'ask'
            assert h.voice.texts[-1] == DIRECT_ASK_INTRO
            assert not h.app._game_callers and h.state.activity_return_mode is None
            assert h.app.conversation_contexts[h.state.session_id] is caller
            await h.send('SpeechReceived', text='Расскажи про облака')
            support = h.app.conversation_contexts[h.state.session_id]
            assert support.history[:-1] == history
            assert support.history[-1][0] == 'Расскажи про облака'
            assert support.guided_conversation
        else:
            assert h.state.activity_return_mode == 'bear_dialogue'
            assert h.app._game_callers[h.state.session_id]['context'] is caller
        if back == 'voice':
            await h.send('SpeechReceived', text='Назад')
        else:
            await h.key(7)
        assert not h.app._game_callers
        if mode == 'bear_dialogue':
            assert h.state.mode == 'root_menu' and h.state.support_conversation_choice is None
            assert h.state.session_id not in h.app.conversation_contexts
        else:
            assert h.state.mode == 'bear_dialogue'
            assert h.app.conversation_contexts[h.state.session_id] is caller
        assert caller.history == history
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('request_text', ['Мой день', 'Хочу спросить'])
@pytest.mark.parametrize('boundary', ['safety', 'reset', 'explicit_root'])
async def test_cross_chooser_caller_is_never_restored_after_a_revoking_boundary(request_text, boundary):
    h = flow('<say>У кота мягкая шерсть.</say>')
    h.app.bounded_s2s.activity_request_gate, _ = classified()
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        await h.send('SpeechReceived', text='Хочу поиграть')
        caller = h.app._game_callers[h.state.session_id]['context']
        await h.send('SpeechReceived', text=request_text)
        if request_text == 'Хочу спросить':
            assert h.state.support_conversation_choice == 'ask'
            assert not h.app._game_callers and h.app.conversation_contexts[h.state.session_id] is caller
        else:
            assert h.app._game_callers[h.state.session_id]['context'] is caller
        if boundary == 'safety':
            await h.send('SpeechReceived', text='Пожар!')
            assert h.state.mode == 'safety_stop' and h.state.safety_severity == 'urgent'
        elif boundary == 'reset':
            await h.send('SessionReset')
        else:
            await h.send('SpeechReceived', text='Открой главное меню')
            assert h.state.mode == 'root_menu'
        assert not h.app._game_callers and h.state.activity_return_mode is None
        assert h.app.conversation_contexts.get(h.state.session_id) is not caller
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_direct_typed_question_uses_visit_memory_until_back():
    h = flow('<say>У кота мягкая шерсть.</say>')
    h.app.bounded_s2s.activity_request_gate, _ = classified()
    try:
        await h.send('SpeechReceived', text='Я люблю кота')
        await h.send('SpeechReceived', text='Хочу поиграть')
        caller = h.app._game_callers[h.state.session_id]['context']
        history = list(caller.history)
        await h.send('SpeechReceived', text='Хочу спросить')
        assert not h.app._game_callers and h.state.support_conversation_choice == 'ask'
        assert h.app.conversation_contexts[h.state.session_id] is caller
        assert h.voice.texts[-1] == DIRECT_ASK_INTRO
        await h.send('SpeechReceived', text='Какое сегодня число?')
        assert 'date' in caller._approved_information
        await h.done()
        assert caller.history[:-1] == history
        assert caller.history[-1][0] == 'Какое сегодня число?'
        await h.send('SpeechReceived', text='Назад')
        assert h.state.mode == 'root_menu' and h.state.support_conversation_choice is None
        assert not h.app._game_callers and h.state.session_id not in h.app.conversation_contexts
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('request_text', ['Мой день', 'Хочу спросить'])
async def test_actual_max_profile_clear_revokes_a_cross_chooser_caller(request_text):
    from app.foundation.domain import Event
    from test_profile_onboarding import Harness, card
    from test_contextual_game_flow import Model
    from test_stage1_nested_game_integrity import SyntheticVoice
    h = Harness(card())
    h.app.bounded_s2s.llm = Model('<say>У кота мягкая шерсть.</say>')
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = SyntheticVoice()
    h.app.bounded_s2s.activity_request_gate, _ = classified()
    async def say(text):
        h.sequence += 1
        return await h.app.receive_async(Event('SpeechReceived', h.boundary.session_id, h.sequence,
            1., 'test', {}, str(h.sequence), h.clock[0]), text)
    try:
        await h.ready()
        h.state.mode, h.state.handset = 'bear_dialogue', 'up'
        await say('Я люблю кота')
        await say('Хочу поиграть')
        caller = h.app._game_callers[h.boundary.session_id]['context']
        await say(request_text)
        if request_text == 'Хочу спросить':
            assert h.state.support_conversation_choice == 'ask'
            assert not h.app._game_callers and h.app.conversation_contexts[h.boundary.session_id] is caller
        else:
            assert h.app._game_callers[h.boundary.session_id]['context'] is caller
        h.client.events.append({'kind': 'clear', 'reason_code': 'session_expired'})
        result = await h.boundary.step()
        assert result['reason'] == 'profile_cleared' and h.state.profile_ref is None
        assert not h.app._game_callers and h.state.activity_return_mode is None
        assert h.app.conversation_contexts.get(h.boundary.session_id) is not caller
    finally:
        await h.close()
