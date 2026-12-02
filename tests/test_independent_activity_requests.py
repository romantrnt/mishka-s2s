"""Current requests and old proposal consent have separate authority; providers are fixtures."""
import json
from dataclasses import replace

import pytest

from app.foundation.activity_requests import ActivityRequestReceipt, InitiativeConsentReceipt
from test_activity_request_gate import classified, engine
from test_dialogue_initiative_app import model, proposal
from test_dialogue_initiatives import wire
from test_unavailable_activity_app import conversation


@pytest.mark.asyncio
@pytest.mark.parametrize('surface,ready,scope,text,decision,button,outcome',[
    ('s2s',False,'current','Хочу поиграть','allow',False,'games'),
    ('s2s',True,'old','Хочу поиграть','allow',False,'games'),
    ('s2s',False,'current','Хочу послушать сказку','allow',False,'stories'),
    ('s2s',True,'old','Хочу послушать сказку','allow',False,'stories'),
    ('s2s',False,'current','Поиграем в слова?','allow',False,'word_game'),
    ('s2s',True,'old','Поиграем в слова?','allow',False,'word_game'),
    ('s2s',False,'current','Хочу поиграть','block',False,'blocked'),
    ('s2s',False,'current','Да','allow',False,'fenced'),
    ('s2s',True,'old','Да','allow',False,'fenced'),
    ('s2s',False,'current','Давай','allow',False,'fenced'),
    ('s2s',True,'old','Хочу поиграть в эту игру','allow',False,'fenced'),
    ('s2s',True,'current','Хочу поиграть','allow',False,'old_quiz'),
    ('s2s',True,'current','Да','allow',False,'old_quiz'),
    ('s2s',True,'current','Хочу поиграть','allow',True,'fenced'),
    ('s2s',True,'current','Поиграем в слова?','allow',True,'fenced'),
    ('s2s',False,'current','«Хочу поиграть»','allow',False,'ordinary'),
    ('s2s',False,'current','Мама сказала хочу поиграть','allow',False,'ordinary'),
    ('s2s',False,'current','Не хочу поиграть','allow',False,'ordinary'),
    ('s2s',False,'current','Мне нравится играть','allow',False,'ordinary'),
    ('app',False,'current','Хочу поиграть','allow',False,'games'),
    ('app',False,'current','Хочу поиграть','block',False,'blocked'),
    ('app',False,'current','Да','allow',False,'fenced'),
    ('app',False,'current','Давай','allow',False,'fenced'),
    ('app',False,'current','Мама сказала «Да»','allow',False,'ordinary'),
    ('app',False,'current','Не хочу','allow',False,'ordinary'),
    ('app',True,'current','Да','allow',False,'old_quiz'),
])
async def test_independent_current_request_uses_its_own_gate_without_old_consent(
        surface,ready,scope,text,decision,button,outcome):
    reply=json.dumps({'type':'say','text':'Продолжим разговор.'},ensure_ascii=False)
    h=None
    if surface=='app':
        h=await conversation()
        model(h,proposal('game','quiz','Хочешь игру Вопросы Мишки?'),reply)
        await h.send('SpeechReceived',text='Мне нравится лес')
        e=h.app.bounded_s2s;c=h.app.conversation_contexts[h.sid];m=h.model
        assert h.state.active_audio_id=='INITIATIVE_OFFER' and not c.initiative.ready
        if ready:await h.terminal()
    else:
        kind,target=('story','fixed_aibolit_v1') if outcome=='stories' else ('game','quiz')
        question='Хочешь послушать Айболита?' if kind=='story' else 'Хочешь игру Вопросы Мишки?'
        e,c,m,_=engine(wire(question,kind=kind,target=target),reply,structured=True)
        c.verified_story_ids=('fixed_aibolit_v1',)
        await e.run_text_turn('Мне нравится лес',c)
        if ready:c.initiative=replace(c.initiative,ready=True)
    nonce=c.initiative.nonce
    e.activity_request_gate,requests=classified(decision)
    try:
        if h is not None:
            result=await h.send('SpeechReceived',text=text)
        else:
            result=await e.run_text_turn(text,c,
                initiative_input_scope=nonce if scope=='current' else 'stale-input-scope',
                initiative_button_nonce='foreign-button-nonce' if button else None)
        gated=outcome in {'games','stories','word_game','blocked'}
        assert len(requests)==int(gated)
        if gated:
            request=json.loads(requests[0]['messages'][1]['content'])
            expected='games' if outcome=='blocked' else outcome
            assert request['target']==expected and request['utterance']==text
            assert request['proposed_action']==('offer_game' if expected=='word_game' else 'open_catalog')
        if h is not None:
            mode={'games':'game_menu','old_quiz':'game_active'}.get(outcome,'bear_dialogue')
            assert h.state.mode==mode and h.state.pending_game_offer is None
            assert h.state.active_game_id==('quiz' if outcome=='old_quiz' else None)
            if outcome=='fenced':
                assert result['reason']=='initiative_offer_waiting'
                assert h.state.pending_initiative.nonce==nonce and not h.state.pending_initiative.ready
            else:assert h.state.pending_initiative is None
            assert len(m.calls)==(2 if outcome in {'blocked','ordinary'} else 1)
        elif outcome=='fenced':
            assert result.fallback_reason=='initiative_not_current'
            assert not result.actions and not result.chunks and result.activity_request is None
            assert c.initiative.nonce==nonce and len(m.calls)==1
        elif outcome in {'blocked','ordinary'}:
            assert result.fallback_reason is None and not result.actions and result.activity_request is None
            assert result.chunks and c.initiative is None and len(m.calls)==2
        else:
            expected='quiz' if outcome=='old_quiz' else outcome
            key='game_id' if expected in {'quiz','word_game'} else 'catalog'
            assert [action.params.get(key) for action in result.actions]==[expected]
            assert isinstance(result.activity_request,
                InitiativeConsentReceipt if outcome=='old_quiz' else ActivityRequestReceipt)
            assert c.initiative is None and len(m.calls)==1
    finally:
        if h is not None:await h.close()
        else:await e.cancel_session(c.session_id)
