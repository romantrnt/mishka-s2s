"""Actual application actions; ASR/model/semantic decisions are explicit fixtures."""
import pytest
from test_dialogue_initiative_app import model, proposal
from test_unavailable_activity_app import conversation
from test_activity_request_gate import engine
from test_dialogue_initiatives import wire


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Мишка, давай', 'Ага, давай', 'Да, хочу', 'Давай поиграем'])
async def test_current_heard_game_offer_accepts_natural_reply_once_and_keeps_caller(text):
    h = await conversation()
    try:
        model(h, proposal('game', 'free_lights', 'Хочешь поиграть в Живой свет?'))
        await h.send('SpeechReceived', text='Мне нравятся огоньки')
        assert h.state.active_audio_id == 'INITIATIVE_OFFER'
        await h.terminal()
        history = list(h.app.conversation_contexts[h.sid].history)
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'free_lights'
        assert h.state.game_return_mode == 'bear_dialogue'
        caller = h.app._game_callers[h.sid]['context']
        assert len(h.model.calls) == 1 and caller.history[:len(history)] == history
        assert h.state.pending_initiative is None and h.state.pending_game_offer is None
        await h.terminal(); await h.terminal()
        await h.key(7, duration=6.)
        assert h.state.mode == 'bear_dialogue' and h.app.conversation_contexts[h.sid] is caller
        model(h, '<say>Я рядом, можем поболтать.</say>')
        await h.terminal()
        await h.send('SpeechReceived', text='Давай')
        assert h.state.mode == 'bear_dialogue' and h.state.active_game_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('structured', [False, True])
async def test_unmarked_launch_invitation_is_repaired_before_pcm_and_bound_to_real_target(structured):
    import json
    plain = 'Давай поиграем в игру с огоньками.'
    reply = json.dumps({'type': 'say', 'text': plain}, ensure_ascii=False) if structured else '<say>' + plain + '</say>'
    typed = wire('Хочешь поиграть в Живой свет?', kind='game', target='free_lights')
    if not structured:
        typed = '<say>Хочешь поиграть в Живой свет?</say><action type="dialogue_initiative" kind="game" target="free_lights" phase="offer" answer=""/>'
    e, c, m, tts = engine(reply, typed, structured=structured)
    try:
        result = await e.run_text_turn('Мне нравятся огоньки', c)
        assert result.fallback_reason is None and result.initiative_offer.target == 'free_lights'
        assert len(m.calls) == 2 and not tts.texts and not e.playback.played
        assert all(call[-1]['content'] == 'Мне нравятся огоньки' for call in m.calls)
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.asyncio
async def test_repeated_unmarked_game_offer_fails_closed_after_one_repair():
    reply = '<say>Давай поиграем в игру с огоньками.</say>'
    e, c, m, tts = engine(reply, reply)
    try:
        result = await e.run_text_turn('Мне нравятся огоньки', c)
        assert result.fallback_reason == 'provider_or_validation_failure'
        assert len(m.calls) == 2 and c.initiative is None and not result.actions
        assert not tts.texts and not e.playback.played
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.parametrize('text', ['Мама сказала давай', '«Давай»', 'Да, но не хочу', 'Ага, давай потом'])
def test_report_quote_negative_and_deferral_are_not_consent(text):
    from app.foundation.activity_requests import DialogueInitiative, initiative_agreed
    offer = DialogueInitiative('game', 'free_lights', 'offer', 'nonce', 0, 'Хочешь игру?', ready=True)
    assert not initiative_agreed(text, offer)


@pytest.mark.parametrize('text', ['Мишка, не хочу', 'Мишка, нет, спасибо'])
def test_addressed_refusal_keeps_the_same_decline_scope(text):
    from app.foundation.activity_requests import initiative_declined
    assert initiative_declined(text)


@pytest.mark.parametrize('text', ['Уточни, во что ты хочешь поиграть?', 'Мама спросила: хочешь поиграть?',
    '«Давай поиграем в огоньки», сказал герой.', 'Давай поговорим об игре.'])
def test_clarification_report_and_discussion_are_not_an_unbound_invitation(text):
    from app.foundation.activity_requests import unbound_game_offer
    assert not unbound_game_offer(text)


@pytest.mark.parametrize('text', ['Давай поиграем в игру с огоньками.', 'Поиграем в Живой свет?', 'Тогда сыграем в игру?'])
def test_clear_launch_invitation_requires_typed_proposal(text):
    from app.foundation.activity_requests import unbound_game_offer
    assert unbound_game_offer(text)


@pytest.mark.asyncio
async def test_current_natural_consent_through_audio_ingress_launches_actual_offered_game():
    from test_dialogue_initiative_app import pcm
    h = await conversation()
    try:
        model(h, proposal('game', 'free_lights', 'Хочешь поиграть в Живой свет?'))
        await h.send('SpeechReceived', text='Мне нравятся огоньки'); await h.terminal()
        result = await pcm(h, 'Мишка, давай')  # Recognizer text is a named fixture, not real microphone proof.
        assert result['audio_status'] == 'speech_end'
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'free_lights'
        assert h.state.game_return_mode == 'bear_dialogue' and len(h.model.calls) == 1
        assert h.state.pending_game_offer is None and h.state.pending_initiative is None
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_explicit_named_request_skips_a_model_offer_and_never_needs_second_consent():
    from test_activity_request_gate import classified
    e, c, m, tts = engine('<say>Давай поиграем в Вопросы Мишки.</say><action type="offer_game" game_id="quiz"/>')
    e.activity_request_gate, requests = classified()
    try:
        result = await e.run_text_turn('Хочу поиграть в Вопросы Мишки', c)
        assert [(action.value, action.params) for action in result.actions] == [('offer_game', {'game_id':'quiz'})]
        assert result.fallback_reason is None and result.initiative_offer is None
        assert len(requests) == 1 and not m.calls and not tts.texts
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.asyncio
async def test_actual_unmarked_noun_offer_is_repaired_then_agreement_starts_its_typed_game():
    import json
    h = await conversation()
    try:
        model(h, json.dumps({'type':'say', 'text':'Предлагаю игру с огоньками: повтори мои огоньки, как в зеркале.'}, ensure_ascii=False),
            proposal('game', 'repeat_pattern', 'Хочешь сыграть в Повтори огоньки?'))
        await h.send('SpeechReceived', text='Какую игру с огоньками ты можешь предложить?')
        assert h.state.active_audio_id == 'INITIATIVE_OFFER'
        assert h.state.pending_initiative.target == 'repeat_pattern' and not h.state.pending_initiative.ready
        assert not any('как в зеркале' in text for text in h.render.texts)
        await h.terminal()
        await h.send('SpeechReceived', text='Давай')
        assert h.state.active_game_id == 'repeat_pattern' and h.state.game_return_mode == 'bear_dialogue'
        assert len(h.model.calls) == 2 and h.state.pending_initiative is None
    finally:
        await h.close()


@pytest.mark.parametrize('text', ['Предлагаю тебе игру Живой свет.', 'Предлагаю викторину Вопросы Мишки.',
    'Я могу предложить тебе игру Живой свет.', 'Мы можем сыграть в Живой свет.',
    'Будем играть в слова.', 'Запускаю игру Повтори огоньки.', 'Открываю Живой свет.'])
def test_noun_offers_and_clear_launch_promises_are_not_plain_conversation(text):
    from app.foundation.activity_requests import unbound_game_offer
    assert unbound_game_offer(text)


@pytest.mark.parametrize('text', ['Не предлагаю тебе игру.', 'Я предлагаю не играть.',
    'Мама сказала: предлагаю игру с огоньками.', '"Предлагаю игру с огоньками" — так сказал герой.',
    'Какую игру ты предлагаешь?', 'Что значит "будем играть в слова"?',
    'Открываю рот, чтобы сказать слово.', 'Я включаю в историю эти слова.'])
def test_noun_offer_negation_report_and_ascii_quotes_do_not_create_a_proposal(text):
    from app.foundation.activity_requests import unbound_game_offer
    assert not unbound_game_offer(text)
