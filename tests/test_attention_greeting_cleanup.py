"""Bounded reply cleanup retains substantive acknowledgements and validation."""
import json
import pytest
from app.foundation.system_prompt import strip_unsolicited_greeting
from test_activity_request_gate import engine

@pytest.mark.parametrize('reply,expected', [
    ('Привет! Слушаю.', 'Слушаю.'),
    ('Привет… Я тут.', 'Я тут.'),
    ('Привет... Слушаю.', 'Слушаю.'),
])
@pytest.mark.parametrize('structured', [False, True])
@pytest.mark.asyncio
async def test_complete_attention_reply_keeps_substance_without_regreeting(reply, expected, structured):
    wire = json.dumps({'type':'say','text':reply}, ensure_ascii=False) if structured else f'<say>{reply}</say>'
    e, context, model, tts = engine(wire, wire, structured=structured)
    try:
        result = await e.run_text_turn('Мишка.', context)
        if structured and ('…' in reply or '...' in reply):
            # The typed JSON boundary rejects these speech shapes before cleanup.
            assert result.fallback_reason and not tts.texts
            return
        assert result.fallback_reason is None
        assert ''.join(result.chunks) == expected and ''.join(tts.texts) == expected
        assert len(model.calls) == 1 and not context.greeting_exchanged
        assert model.calls[0][-2]['role'] == 'system'
        assert 'Начни сразу с ответа о своём присутствии.' in model.calls[0][-2]['content']
        assert model.calls[0][-1] == {'role':'user','content':'Мишка.'}
        assert context.history == [('Мишка.', expected)]
    finally:
        await e.cancel_session(context.session_id)

@pytest.mark.parametrize('reply', ['Привет!', 'Привет! Привет!', 'Привет! Ещё раз.',
    'Привет! Я Мишка.', 'Привет! Давай знакомиться.', 'Привет! ...', 'Привет, Роман!'])
def test_greeting_cleanup_does_not_invent_missing_substance(reply):
    assert strip_unsolicited_greeting(reply) is None

@pytest.mark.asyncio
async def test_substantive_residual_keeps_mandatory_output_validation():
    from app.foundation.validation import ValidationDecision
    class Deny:
        async def validate(self, text, context=(), **kwargs):
            return ValidationDecision('block', False, 'synthetic_block', 1., 'fixture')
    reply='<say>Привет! Слушаю.</say>'
    e, context, model, tts = engine(reply, reply)
    e.response_validator.mini = Deny()
    try:
        result=await e.run_text_turn('Мишка.', context)
        assert result.fallback_reason and not tts.texts
    finally:
        await e.cancel_session(context.session_id)

@pytest.mark.asyncio
async def test_deferred_dialogue_vets_complete_json_before_cleaning_early_greeting(monkeypatch):
    monkeypatch.setenv('MISHKA_STREAM_FIRST_JSON_CHUNK', '1')
    e, context, model, tts = engine(structured=True)
    class SplitReply:
        supports_dialogue_json=True
        calls=0
        async def stream_dialogue(self, messages, request_id, cancelled, *, response_schema):
            self.calls+=1
            yield '{"type":"say","text":"Привет! '
            yield 'Я здесь, слушаю тебя."}'
    split=SplitReply();e.llm=split
    try:
        result=await e.run_text_turn('Мишка.',context)
        assert not result.fallback_reason
        assert ''.join(tts.texts)=='Я здесь, слушаю тебя.' and split.calls==1
        assert not any(x['event']=='validation_failure'for x in e.metrics.snapshot()['events'])
    finally:
        await e.cancel_session(context.session_id)
