"""Actual structured speech generation -> validation -> mock owned PCM follow-up continuity."""
import pytest
from test_conversation_focus import authorized, engine, semantic, statement, visitor, wire

@pytest.mark.asyncio
async def test_real_followup_answer_does_not_repeat_committed_question(monkeypatch):
    e,ctx=engine(),visitor(7)
    gate=semantic(e)
    synthesized=[]
    old_synthesize=e.tts.synthesize
    async def record(text,token,cancelled):
        synthesized.append(text)
        return await old_synthesize(text,token,cancelled)
    monkeypatch.setattr(e.tts,"synthesize",record)
    question='Из чего вы сделали кормушку?'
    answer='Мы сделали кормушку из фанеры.'
    good='Фанера лёгкая. Птицам будет удобно прилетать.'
    replies=iter([question,question,good])
    requests=wire(monkeypatch,lambda _:statement(next(replies)))
    first=await e.run_text_turn('Мы с папой сделали кормушку.',ctx)
    assert first.chunks==(question,) and ctx.history[-1][1]==question
    assert len(e.playback.played)==1
    first_token=e.playback.played[0].token
    second=await e.run_text_turn(answer,ctx)
    assert second.chunks and ' '.join(second.chunks)==good and len(requests)==3
    assert ctx.history[-1]==(answer,good) and ctx.turns==2
    assert authorized(gate)==[question,good]
    assert synthesized.count(question)==1 and " ".join(synthesized[1:])==good
    assert e.playback.played and all(chunk.token!=first_token for chunk in e.playback.played)
    assert any(item["event"]=="followup_question_repair" for item in e.metrics.events)
    assert "plausible current answer" in requests[1]["messages"][0]["content"]
    assert "plausible current answer" in requests[2]["messages"][0]["content"]
    assert requests[2]["messages"][-1]=={"role":"user","content":answer}

from app.foundation.system_prompt import answered_followup_question

@pytest.mark.parametrize('question,answer', [
    ('Из чего вы сделали кормушку?', 'Мы сделали кормушку из фанеры.'),
    ('Из чего?', 'Из фанеры.'),
    ('С кем ты гулял?', 'С папой.'),
    ('Где вы гуляли?', 'В парке.'),
    ('Почему кот мурлычет?', 'Потому что он доволен.'),
    ('Когда ты пришёл?', 'Вчера.'),
    ('Сколько деталей у игрушки?', 'Три.'),
    ('Тебе нравится рисовать?', 'Мне нравится рисовать.'),
    ('Саша, здорово! Из чего вы сделали кормушку?', 'Мы сделали кормушку из фанеры.'),
])
def test_conservative_answer_cues(question,answer):
    assert answered_followup_question([('Предыдущая реплика.',question)],answer,'Саша')==question

@pytest.mark.parametrize('question,answer', [
    ('Из чего вы сделали кормушку?', 'Повтори вопрос.'),
    ('Из чего вы сделали кормушку?', 'Что ты спросил?'),
    ('Из чего вы сделали кормушку?', 'Я не расслышал.'),
    ('Из чего вы сделали кормушку?', 'Не знаю.'),
    ('Из чего вы сделали кормушку?', 'Мы не знаем.'),
    ('Из чего вы сделали кормушку?', 'Мы не знаем, из чего сделали кормушку.'),
    ('Из чего вы сделали кормушку?', 'А ты умеешь плавать?'),
    ('Из чего вы сделали кормушку?', 'Мы с папой сделали кормушку.'),
    ('Из чего вы сделали кормушку?', 'Я люблю динозавров.'),
    ('Из чего вы сделали кормушку?', 'Расскажи про кормушку.'),
    ('Из чего вы сделали кормушку?', 'Папа сказал, что кормушка из фанеры.'),
    ('Из чего вы сделали кормушку?', 'Мы сказали «из фанеры».'),
    ('Из чего вы сделали кормушку?', 'Из чего сделали кормушку'),
    ('Из чего вы сделали кормушку?', 'Да.'),
    ('Тебе сейчас больно?', 'Мне больно в руке.'),
    ('Как тебя зовут?', 'Меня зовут Саша.'),
    ('Я люблю птиц. Из чего вы сделали кормушку?', 'Мы сделали кормушку из фанеры.'),
])
def test_no_invented_answer_or_safety_clarification(question,answer):
    assert answered_followup_question([('Мы с папой сделали кормушку.',question)],answer) is None

@pytest.mark.asyncio
async def test_two_repeated_owned_questions_fail_once_without_new_pcm_or_memory(monkeypatch):
    e,ctx=engine(),visitor(7)
    gate=semantic(e)
    q='Из чего вы сделали кормушку?'
    ctx.history=[('Мы с папой сделали кормушку.',q)]
    requests=wire(monkeypatch,statement(q))
    result=await e.run_text_turn('Мы сделали кормушку из фанеры.',ctx)
    assert result.fallback_reason=='provider_or_validation_failure' and not result.chunks
    assert len(requests)==2 and not e.playback.played and not gate
    assert ctx.history==[('Мы с папой сделали кормушку.',q)] and ctx.turns==0
    assert not e.active_queues and not e.active_tasks

@pytest.mark.asyncio
@pytest.mark.parametrize('prior,answer,reply', [
    ('Из чего вы сделали кормушку?','Повтори вопрос, пожалуйста.','Из чего вы сделали кормушку?'),
    ('Из чего вы сделали кормушку?','Мы сделали кормушку из фанеры.','Какого цвета кормушка?'),
    ('Из чего вы сделали кормушку?','Мы сделали кормушку из фанеры.','Фанера лёгкая. Из чего вы сделали кормушку?'),
    ('Из чего вы сделали кормушку?','Я люблю динозавров.','Какие динозавры тебе нравятся?'),
])
async def test_valid_other_speech_and_explicit_repetition_not_blocked(monkeypatch,prior,answer,reply):
    e,ctx=engine(),visitor(7)
    gate=semantic(e)
    ctx.history=[('Мы с папой сделали кормушку.',prior)]
    requests=wire(monkeypatch,statement(reply))
    result=await e.run_text_turn(answer,ctx)
    assert not result.fallback_reason and ' '.join(result.chunks)==reply and len(requests)==1
    assert authorized(gate)[-1]==reply and ctx.history[-1]==(answer,reply)

@pytest.mark.asyncio
async def test_actual_owned_native_asr_followup_accepted_once(monkeypatch,tmp_path):
    from test_opening_subject import setup,hear
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    try:
        q='Из чего вы сделали кормушку?';answer='Мы сделали кормушку из фанеры.';good='Фанера лёгкая. Птицам будет удобно прилетать.'
        replies=iter([q,q,good]);requests=wire(monkeypatch,lambda _:statement(next(replies)))
        e=h.app.bounded_s2s;synth=[];old=e.tts.synthesize
        async def record(text,token,cancelled):
            synth.append(text)
            return await old(text,token,cancelled)
        monkeypatch.setattr(e.tts,'synthesize',record)
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,'Мы с папой сделали кормушку.')=='dialogue_turn'
        assert h.app.conversation_contexts[sid].history[-1][1]==q
        h.clock+=1
        assert await hear(h,answer)=='dialogue_turn'
        ctx=h.app.conversation_contexts[sid]
        assert ctx.history[-1]==(answer,good) and len(requests)==3 and ctx.turns==2
        assert synth.count(q)==1 and good in ' '.join(synth)
        assert requests[-1]['messages'][-1]==dict(role='user',content=answer)
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
    finally:await h.close()

@pytest.mark.asyncio
async def test_safety_signal_remains_before_language_repair(monkeypatch):
    e,ctx=engine(),visitor(7)
    gate=semantic(e)
    ctx.history=[('Мы говорили о самочувствии.','Тебе сейчас больно?')]
    requests=wire(monkeypatch,statement('Тебе сейчас больно?'))
    result=await e.run_text_turn('Мне больно в руке.',ctx)
    assert result.fallback_reason=='safety_signal' and not result.chunks
    assert not requests and not gate and not e.playback.played
    assert ctx.history==[('Мы говорили о самочувствии.','Тебе сейчас больно?')]

@pytest.mark.asyncio
async def test_short_concrete_answer_young_listener_keeps_eight_word_limit(monkeypatch):
    e,ctx=engine(),visitor(2)
    gate=semantic(e)
    q='Из чего кормушка?';ctx.history=[('Мы сделали кормушку.',q)]
    replies=iter([q,'Фанера лёгкая.']);requests=wire(monkeypatch,lambda _:statement(next(replies)))
    result=await e.run_text_turn('Из фанеры.',ctx)
    assert result.chunks==('Фанера лёгкая.',) and len(requests)==2 and len(result.chunks[0].split())<=8
    assert authorized(gate)==['Фанера лёгкая.']
