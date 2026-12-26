"""Russian 'все/всё' at actual Shtorm worker input (synthetic IPC, no GPU/audio claim)."""
import asyncio,json,re
import pytest
from app.foundation.config import Settings
from app.foundation.s2s import BoundedConversationEngine,ConversationContext,RVCProvider,S2SConfig
from app.foundation.validation import ValidationDecision
from app.foundation.voice_pipeline import prepare_shtorm_text
from app.foundation import russian_stress as rs
from test_russian_stress_streaming_ipc import endpoint,Sink
from test_json_first_chunk_streaming import _FakeProvider

@pytest.mark.asyncio
@pytest.mark.parametrize('source,first',[
    ('Все у тебя дома сидят?','Все'),
    ('Все у тебя друзья?','Все'),
    ('Все у тебя получилось!','Всё'),
])
async def test_plural_or_singular_phrase_at_actual_worker_text_boundary(endpoint,monkeypatch,source,first):
    provider,observed=endpoint
    monkeypatch.setenv("MISHKA_STREAM_FIRST_JSON_CHUNK","1")
    monkeypatch.setenv("MISHKA_PARALLEL_GPU_PRE_STREAM","0")
    payload=json.dumps({"type":"say","text":source},ensure_ascii=False)
    engine=BoundedConversationEngine(_FakeProvider([payload]),provider,RVCProvider(),Sink(),
        config=S2SConfig(first_chunk_chars=128,max_chunk_chars=160),profile='mock',
        settings=Settings(profile='mock',voice_conversion='off'))
    gated=[]
    async def validate(text,**kwargs):
        gated.append(text)
        return ValidationDecision("allow",True,"ok",1.0,"test")
    monkeypatch.setattr(engine.response_validator,"validate",validate)
    context=ConversationContext("qa","canonical_product","bear_dialogue",("__all__",),(),7,120,2)
    try:
        assert (await provider.synthesize(source,72,lambda:False)).sample_rate==48000
        result=await engine.run_text_turn("У меня дома есть друзья.",context)
        assert not result.fallback_reason
        rows=observed()
        assert len(rows)==2 and [row[0] for row in rows]==["synthesize","synthesize_stream"]
        assert rows[0][1]==rows[1][1]
        assert rows[0][1].split()[0]==first,rows
        assert gated==[source] and context.history[-1]==("У меня дома есть друзья.",source)
    finally:await provider.close()

@pytest.mark.parametrize('source,first',[
    ('Все у тебя игрушки целы?','Все'),
    ('Все у тебя сегодня пришли?','Все'),
    ('Все у тебя хорошо рисуют?','Все'),
    ('Все у тебя дома?','Все'), # no forced reading of ambiguous sentence
    ('Все у тебя есть.','Все'), # no forced reading of ambiguous sentence
    ('Все, у тебя получилось!','Все,'), # a comma is not evidence for the next predicate
    ('Все у тебя получилось!','Всё'),
    ('Все у тебя получается.','Всё'),
    ('Все у тебя будет хорошо.','Всё'),
    ('Все у тебя хорошо.','Всё'),
    ('Всё у тебя дома?','Всё'), # author's explicit yo preserved
    ('Все ребята пришли.','Все'),
    ('Все готово!','Всё'), # other existing alias unchanged
    ('Все, что ты сделал, прекрасно.','Всё,'),
])
def test_closed_contextual_scope_and_repeat_preparation(monkeypatch,source,first):
    monkeypatch.setattr(rs,'_get_ruaccent',lambda:None)
    out=prepare_shtorm_text(source)
    assert out.split()[0]==first
    assert prepare_shtorm_text(out)==out
