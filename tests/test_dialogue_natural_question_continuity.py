"""Actual app-owned utterances, synthetic ASR/LLM/native PCM only."""
import json
import pytest
from test_opening_subject import setup,hear
from test_dialogue_json_contract import wire
from test_night_starter_feeder_acceptance import capture_ports
from test_conversation_focus import authorized, engine, visitor, semantic, statement


CHILD = 'Мы с папой сделали кормушку.'
Q = 'Из чего вы сделали кормушку?'
FIRST = 'Птицам будет где поесть. ' + Q
ANSWER = 'Мы сделали кормушку из фанеры.'
GOOD = 'Фанера лёгкая. Птицам будет удобно прилетать.'
DAY = 'Привет! Как сегодня прошёл твой день?'


@pytest.mark.asyncio
async def test_actual_owned_two_sentence_question_is_remembered(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    items=iter([FIRST,Q,GOOD])
    requests=wire(monkeypatch,lambda _:statement(next(items)))
    try:
        render=h.app.bounded_s2s.tts
        _,generated=capture_ports(h)
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,CHILD)=='dialogue_turn'
        assert h.app.conversation_contexts[sid].history[-1]==(CHILD,FIRST)
        assert any(Q in t for t in render.texts)
        start=len(render.texts); before=len(generated);h.clock+=1
        assert await hear(h,ANSWER)=='dialogue_turn'
        assert len(requests)==3
        assert {'role':'assistant','content':FIRST} in requests[-1]['messages']
        assert ' '.join(render.texts[start:]) == GOOD and len(generated)>before
        assert h.app.conversation_contexts[sid].history[-1]==(ANSWER,GOOD)
        assert h.app.conversation_contexts[sid].turns==2
        assert 'plausible current answer' in requests[-1]['messages'][0]['content']
    finally:await h.close()


@pytest.mark.asyncio
async def test_actual_owned_first_question_never_reasked_after_substantive_ack(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    good='Здорово! Теперь птицам будет где поесть.'
    bad=good+' А как прошёл твой день?'
    requests=wire(monkeypatch,statement(bad))
    monkeypatch.setattr('app.foundation.clinic_content.choice',lambda lines:DAY if DAY in lines else lines[0])
    try:
        render=h.app.bounded_s2s.tts
        _,generated=capture_ports(h)
        await h.key(6);await h.done();h.clock+=1
        assert h.app.conversation_contexts[sid].history==[('',DAY)]
        start=len(render.texts)
        assert await hear(h,CHILD)=='dialogue_turn'
        assert len(requests)==1
        assert ' '.join(render.texts[start:])==good and generated
        assert h.app.conversation_contexts[sid].history==[('',DAY),(CHILD,good)]
    finally:await h.close()


@pytest.mark.asyncio
async def test_actual_followup_preserves_statement_but_not_same_question(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    good='Фанера лёгкая.'
    replies=iter([FIRST,good+' '+Q])
    requests=wire(monkeypatch,lambda _:statement(next(replies)))
    try:
        render=h.app.bounded_s2s.tts
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,CHILD)=='dialogue_turn'
        assert h.app.conversation_contexts[sid].history[-1]==(CHILD,FIRST)
        start=len(render.texts);h.clock+=1
        assert await hear(h,ANSWER)=='dialogue_turn'
        assert len(requests)==2 and ' '.join(render.texts[start:])==good
        assert h.app.conversation_contexts[sid].history[-1]==(ANSWER,good)
    finally:await h.close()


@pytest.mark.asyncio
async def test_actual_young_one_word_colour_answer_is_not_reasked(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'1-3',warmup=False)
    sid=h.state.session_id
    q='Какого цвета кормушка?'; good='Синий цвет как у неба!'
    replies=iter([q,q,good]);requests=wire(monkeypatch,lambda _:statement(next(replies)))
    try:
        render=h.app.bounded_s2s.tts
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,'Мы сделали кормушку.')=='dialogue_turn'
        assert h.app.conversation_contexts[sid].history[-1][1]==q
        start=len(render.texts);h.clock+=1
        assert await hear(h,'Синяя.')=='dialogue_turn'
        assert len(requests)==3 and ' '.join(render.texts[start:])==good
        assert h.app.conversation_contexts[sid].history[-1]==('Синяя.',good)
    finally:await h.close()


@pytest.mark.parametrize('prior,answer,expect',[
    (FIRST,ANSWER,Q),
    ('Фанера лёгкая. '+Q,ANSWER,Q),
    ('Мишка спросил: «'+Q+'»',ANSWER,None),
    ('Из чего кормушка? '+Q,ANSWER,None),
    ('Сейчас тебе больно. '+Q,ANSWER,None),
    (FIRST,'Повтори вопрос.',None),
    (FIRST,'Не знаю.',None),
    (FIRST,'Папа сказал, что из фанеры.',None),
    ('Какого цвета кормушка?','Синяя.','Какого цвета кормушка?'),
    ('Какой цвет тебе нравится?','Зелёный.','Какой цвет тебе нравится?'),
    ('Какого цвета кормушка?','Не знаю.',None),
    ('Какого цвета кормушка?','Синяя. Позови взрослого.',None),
    ('Какого цвета кровь?','Красная.',None),
    ('Какого цвета кормушка?','«Синяя»',None),
    ('Какого цвета кормушка?','Да.',None),
])
def test_closed_actual_terminal_question_and_colour_answer(prior,answer,expect):
    from app.foundation.system_prompt import answered_followup_question
    assert answered_followup_question([(CHILD,prior)],answer)==expect


@pytest.mark.parametrize('utterance,reply,expected',[
    (ANSWER,'Фанера лёгкая. '+Q,'Фанера лёгкая.'),
    (ANSWER,'Молодец! '+Q,''),
    (ANSWER,'Фанера лёгкая. Какого цвета кормушка?',None),
    (ANSWER,'Фанера лёгкая. «'+Q+'»',None),
    ('Повтори вопрос, пожалуйста.','Фанера лёгкая. '+Q,None),
    ('Папа сказал «Из фанеры».','Фанера лёгкая. '+Q,None),
])
def test_only_exact_repeated_terminal_question_is_trimmed(utterance,reply,expected):
    from app.foundation.system_prompt import trim_repeated_question_tail
    assert trim_repeated_question_tail(Q,utterance,reply)==expected


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked', ['original','trimmed'])
async def test_trimmed_question_cannot_bypass_original_or_final_semantic_gate(monkeypatch,blocked):
    from app.foundation.validation import ValidationDecision
    e,ctx=engine(),visitor(7)
    ctx.history=[(CHILD,FIRST)]
    prefix='Фанера лёгкая.'
    original=prefix+' '+Q
    requests=wire(monkeypatch,statement(original)); checks=[]; synthesized=[]
    old=e.tts.synthesize
    async def record(text,token,cancelled):
        synthesized.append(text)
        return await old(text,token,cancelled)
    monkeypatch.setattr(e.tts,'synthesize',record)
    async def validate(text,**_):
        checks.append(text)
        reject=text==(original if blocked=='original' else prefix)
        return ValidationDecision('block' if reject else 'allow',not reject,
                                  'synthetic_block' if reject else 'ok',1.,'test')
    e.response_validator.validate=validate
    result=await e.run_text_turn(ANSWER,ctx)
    assert result.fallback_reason and not result.chunks and len(requests)==1
    assert checks==([original] if blocked=='original' else [original,prefix])
    assert not synthesized and not e.playback.played
    assert ctx.history==[(CHILD,FIRST)] and not ctx.turns
    assert not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
async def test_final_actual_spoken_prefix_is_only_committed_after_two_validations(monkeypatch):
    e,ctx=engine(),visitor(7)
    ctx.history=[(CHILD,FIRST)]
    prefix='Фанера лёгкая.'
    original=prefix+' '+Q
    requests=wire(monkeypatch,statement(original))
    gate=semantic(e); synthesized=[]
    old=e.tts.synthesize
    async def record(text,token,cancelled):
        synthesized.append(text)
        return await old(text,token,cancelled)
    monkeypatch.setattr(e.tts,'synthesize',record)
    result=await e.run_text_turn(ANSWER,ctx)
    assert result.chunks==(prefix,) and len(requests)==1
    assert authorized(gate)==[original,prefix] and synthesized==[prefix]
    assert ctx.history[-1]==(ANSWER,prefix) and e.playback.played
