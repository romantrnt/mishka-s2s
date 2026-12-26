"""Actual synthetic ASR -> structured speech owner; not a new identity inference."""
import pytest
from app.foundation.system_prompt import answered_followup_question
from test_conversation_focus import authorized, engine, semantic, statement, visitor, wire

@pytest.mark.asyncio
async def test_owned_short_answer_prevents_repeating_same_ordinary_question(monkeypatch,tmp_path):
    from test_opening_subject import setup,hear
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    question='Тебе нравится рисовать?'
    good='Рисование помогает придумывать новые миры.'
    replies=iter([question,question,good])
    requests=wire(monkeypatch,lambda _:statement(next(replies)))
    e=h.app.bounded_s2s;synth=[];old=e.tts.synthesize
    async def record(text,token,cancelled):
        synth.append(text)
        return await old(text,token,cancelled)
    monkeypatch.setattr(e.tts,'synthesize',record)
    try:
        await h.key(6);await h.done();h.clock+=1
        child='Я рисую дома.'
        assert await hear(h,child)=='dialogue_turn'
        assert h.app.conversation_contexts[sid].history[-1]==(child,question)
        h.clock+=1
        assert await hear(h,'Да')=='dialogue_turn'
        ctx=h.app.conversation_contexts[sid]
        assert ctx.history[-1]==('Да',good) and len(requests)==3
        assert synth.count(question)==1 and good in ' '.join(synth)
        assert requests[-1]['messages'][-1]==dict(role='user',content='Да')
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
    finally:await h.close()

@pytest.mark.asyncio
async def test_short_no_answer_keeps_actual_topic_after_repaired_repetition(monkeypatch):
    e,ctx=engine(),visitor(7)
    q='Ты любишь рисовать?';ctx.history=[('Я видел много карандашей.',q)]
    good='Можно придумать занятие, которое нравится тебе.'
    gate=semantic(e);items=iter([q,good]);requests=wire(monkeypatch,lambda _:statement(next(items)))
    result=await e.run_text_turn('Нет',ctx)
    assert result.chunks==(good,) and ctx.history[-1]==('Нет',good)
    assert authorized(gate)==[good] and len(requests)==2

@pytest.mark.parametrize('q,a',[
    ('Тебе нравится рисовать?','Да.'),
    ('Ты любишь котов?','Нет!'),
    ('Тебе очень нравятся поезда?','Ага'),
    ('У тебя есть игрушка?','Неа'),
    ('Саша, тебе нравится плавать?','Да'),
])
def test_bounded_ordinary_polar_answer(q,a):
    assert answered_followup_question([('Предыдущая реплика.',q)],a,'Саша')==q

@pytest.mark.parametrize('q,a',[
    ('Что тебе нравится рисовать?','Да'),
    ('Тебе нравится рисовать или лепить?','Да'),
    ('Тебе нравится рисовать?','Я не расслышал'),
    ('Тебе нравится рисовать?','Повтори вопрос'),
    ('Тебе нравится рисовать?','«Да»'),
    ('У тебя есть боль в руке?','Да'),
    ('Тебе нравится врач?','Да'),
    ('У тебя есть имя?','Да'),
    ('Хочешь поиграть?','Да'),
    ('Тебе нравится, как поёт кот?','Да'),
    ('Ты любишь котов?','Не знаю'),
    ('Ты любишь котов?','Да, но я не уверен'),
    ('Тебе нравится рисовать?','Да. Позови взрослого'),
])
def test_polar_cue_does_not_infer_safety_identity_consent_or_uncertainty(q,a):
    assert answered_followup_question([('Предыдущая реплика.',q)],a,'Саша') is None

@pytest.mark.asyncio
async def test_explicit_repetition_after_polar_question_is_still_allowed(monkeypatch):
    e,ctx=engine(),visitor(7)
    q='Тебе нравится рисовать?';ctx.history=[('Я рисую дома.',q)]
    gate=semantic(e);requests=wire(monkeypatch,statement(q))
    result=await e.run_text_turn('Повтори вопрос.',ctx)
    assert result.chunks==(q,) and authorized(gate)==[q] and len(requests)==1

@pytest.mark.asyncio
async def test_repair_does_not_force_fallback_when_model_gives_new_relevant_followup(monkeypatch):
    e,ctx=engine(),visitor(2)
    q='Тебе нравится рисовать?';ctx.history=[('Я рисую дома.',q)]
    good='Какого цвета твоя краска?'
    gate=semantic(e);requests=wire(monkeypatch,statement(good))
    result=await e.run_text_turn('Да',ctx)
    assert result.chunks==(good,) and authorized(gate)==[good] and len(requests)==1
