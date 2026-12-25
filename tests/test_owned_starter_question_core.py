"""Actual delivered opening/return question and synthetic model repeat repair."""
import json
import pytest

from app.foundation.game_engine import current_challenge
from app.foundation.system_prompt import repeated_spoken_starter
from test_dialogue_json_contract import wire
from test_opening_subject import setup,hear
from test_night_starter_feeder_acceptance import (
    EXISTING,CHILD,ACK,approved_fixture_cue,capture_ports,
    assert_messages,assert_actual_pcm,
)
from test_game_conversation_memory import QUESTION,game_voice
from test_stage1_nested_game_integrity import NestedGame

REORDERED='А что сегодня удивило тебя?'
RETURN_REPEAT='Как тебе игра?'

@pytest.mark.parametrize('starter,user_text,response',[
    (EXISTING,CHILD,REORDERED),
    (EXISTING,CHILD,'Что сегодня тебя удивило?'),
    (QUESTION,'Мне понравилось играть',RETURN_REPEAT),
])
def test_same_delivered_question_core_is_not_a_new_followup(starter,user_text,response):
    assert repeated_spoken_starter(starter,user_text,response)

@pytest.mark.parametrize('starter,user_text,response',[
    (EXISTING,CHILD,'Что тебе понравилось в кормушке?'),
    (EXISTING,CHILD,'Вы сделали кормушку! Что сегодня тебя удивило?'),
    (EXISTING,'Мишка, повтори вопрос',REORDERED),
    (EXISTING,'«Привет», сказал папа',REORDERED),
    (QUESTION,'Мне понравилось играть','Какая игра тебе понравилась?'),
    (QUESTION,'Мишка, не расслышал вопрос',RETURN_REPEAT),
])
def test_new_relevant_followup_explicit_repeat_or_substantive_reply_is_not_deleted(starter,user_text,response):
    assert not repeated_spoken_starter(starter,user_text,response)

@pytest.mark.asyncio
async def test_real_shipping_opening_reordered_question_is_repaired_before_pcm(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,warmup=False)
    sid=h.state.session_id
    approved_fixture_cue(monkeypatch,EXISTING)
    items=iter([REORDERED,ACK])
    requests=wire(monkeypatch,lambda _:json.dumps({'type':'say','text':next(items)},ensure_ascii=False))
    typed,generated=capture_ports(h)
    render=h.app.bounded_s2s.tts
    try:
        await h.key(6)
        assert h.state.dialogue_memory.pending_spoken_prompt.text==EXISTING
        assert typed and typed[-1][0].response_id=='DIALOGUE_INTRO'
        await h.done()
        assert h.app.conversation_contexts[sid].history==[('',EXISTING)]
        start=len(render.texts)
        assert await hear(h,CHILD)=='dialogue_turn'
        assert_actual_pcm(h,sid,generated,render.texts[start:])
        assert_messages(requests,EXISTING,delivered=True,repeated=True)
        assert h.app.conversation_contexts[sid].history==[('',EXISTING),(CHILD,ACK)]
    finally:
        await h.close()

@pytest.mark.asyncio
async def test_real_round_and_owned_return_question_cannot_repeat_only_its_feedback_clause():
    h=NestedGame()
    game_voice(h)
    try:
        caller,history,turns,_=await h.launch('quiz')
        await h.terminal()
        await h.key(current_challenge(h.state.game_engine_state).answer)
        assert h.state.game_engine_state.round==1
        await h.key(7,duration=6.)
        assert h.state.active_audio_id=='DIALOGUE_RETURN'
        assert h.render.texts[-1]==QUESTION
        await h.terminal()
        assert caller.history[-1]==('',QUESTION)
        idx=len(h.render.texts)
        calls=len(h.model.calls)
        child='Мне понравилось играть'
        answer='Рад, что тебе понравилось. Ты верно ответил на первый вопрос.'
        h.model.answers.extend(['<say>'+RETURN_REPEAT+'</say>','<say>'+answer+'</say>'])
        result=await h.send('SpeechReceived',text=child)
        assert result['reason']=='dialogue_turn'
        spoken=' '.join(h.render.texts[idx:])
        assert spoken==answer and RETURN_REPEAT not in spoken
        assert len(h.model.calls)==calls+2
        for request in h.model.calls[-2:]:
            assert {'role':'assistant','content':QUESTION} in request
            assert request[-1]=={'role':'user','content':child}
        # A newly committed turn may install a fresh bounded context. Verify
        # the currently owned history, not the previously parked object.
        resumed=h.app.conversation_contexts[h.sid]
        assert resumed.history[:-1]==history+[('',QUESTION)]
        assert resumed.history[-1]==(child,answer)
        assert resumed.turns==turns+1
    finally:
        await h.close()
