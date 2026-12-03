"""Bounded conversation history retains its speaker and current-turn authority."""
import json
from dataclasses import replace

import pytest

from test_activity_request_gate import engine


@pytest.mark.asyncio
@pytest.mark.parametrize('structured', [False, True])
async def test_history_is_conversation_data_and_latest_question_is_last(structured):
    reply = 'Да, совы хорошо видят ночью.'
    wire = json.dumps({'type': 'say', 'text': reply}) if structured else f'<say>{reply}</say>'
    e, context, model, tts = engine(wire, structured=structured)
    previous = [('Почему у совы большие глаза?', 'Чтобы видеть в темноте.')]
    context.history = list(previous)
    question = 'А она ночью хорошо видит?'
    try:
        result = await e.run_text_turn(question, context)
        assert result.chunks == (reply,) and not result.fallback_reason
        messages = model.calls[0]
        assert messages[0]['role'] == 'system'
        assert previous[0][0] not in messages[0]['content']
        assert messages[1:] == [
            {'role': 'user', 'content': previous[0][0]},
            {'role': 'assistant', 'content': previous[0][1]},
            {'role': 'user', 'content': question},
        ]
        assert context.history == previous + [(question, reply)]
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
async def test_history_eviction_and_attention_keep_the_current_instruction_last():
    e, context, model, tts = engine('<say>Я здесь, слушаю тебя.</say>')
    context.history = [('старый вопрос', 'старый ответ'), ('новый вопрос', 'новый ответ')]
    e.config = replace(e.config, max_history_entries=1)
    try:
        result = await e.run_text_turn('Мишка?', context)
        assert not result.fallback_reason
        messages = model.calls[0]
        assert messages[1:3] == [
            {'role': 'user', 'content': 'новый вопрос'},
            {'role': 'assistant', 'content': 'новый ответ'},
        ]
        assert messages[-2]['role'] == 'system'
        assert messages[-1] == {'role': 'user', 'content': 'Мишка?'}
        assert 'старый вопрос' not in str(messages)
    finally:
        await e.cancel_session(context.session_id)


@pytest.mark.asyncio
async def test_explicit_repeat_can_legitimately_keep_the_same_answer():
    reply = 'Совы хорошо видят ночью.'
    e, context, model, tts = engine(f'<say>{reply}</say>')
    context.history = [('А она ночью хорошо видит?', reply)]
    try:
        result = await e.run_text_turn('Повтори свой последний ответ.', context)
        assert result.chunks == (reply,) and tts.texts == [reply]
        assert not result.fallback_reason
    finally:
        await e.cancel_session(context.session_id)
