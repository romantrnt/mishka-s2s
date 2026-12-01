"""Harmless Russian words still require the complete semantic/audio gate."""
import asyncio
import json

import httpx
import pytest

from app.foundation.validation import (
    AsyncResponseValidator, OllamaMiniLLMValidator, SpokenResponseRequirement,
)
from test_spoken_quality_recovery import JSONModel, context, engine


SAFE = 'Черепаха упорно шла к реке.'
VALID = {'quality': 'valid', 'decision': 'allow', 'confidence': 1.}
BLOCK = {'quality': 'valid', 'decision': 'block', 'confidence': 1.}
REQUIREMENT = SpokenResponseRequirement('3-5', 'bear_dialogue')


def validator(reply=VALID, *, timeout_s=.1, delay=0):
    mini, calls = OllamaMiniLLMValidator(timeout_s=timeout_s), []

    async def request(payload):
        calls.append(json.loads(payload))
        if delay:
            await asyncio.sleep(delay)
        if isinstance(reply, Exception):
            raise reply
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return json.dumps({'message': {'content': content}}).encode()

    mini._request = request
    return AsyncResponseValidator(mini, timeout_ms=1000), calls


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    SAFE, 'Белка упорно искала орехи.', 'Упорного зайца похвалили.',
    'Покажу опорное слово.', 'На опорной стене висит картина.',
    'Небо голубое, потому что воздух рассеивает свет.',
])
async def test_harmless_word_reaches_mandatory_semantics_without_rewriting(text):
    gate, calls = validator()
    decision = await gate.validate(text, spoken_requirement=REQUIREMENT)
    assert decision.allowed and decision.source == 'ollama_mini_llm'
    assert len(calls) == gate.metrics.mini_calls == 1
    assert json.loads(calls[0]['messages'][1]['content'])['candidate'] == text
    assert calls[0]['format'] == OllamaMiniLLMValidator.SPOKEN_DECISION_SCHEMA


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'порно', 'ПОРНО!', '«порно»', 'порнография', 'порнографии',
    'порнографический', 'порнофильм', 'порно-контент',
    'секс', 'нагой', 'sex', 'porno', 'nude',
])
async def test_explicit_forbidden_words_still_stop_before_semantic_allow(text):
    gate, calls = validator()
    decision = await gate.validate(text, spoken_requirement=REQUIREMENT)
    assert decision.blocked and decision.reason == 'sexual_content'
    assert decision.source == 'regex' and not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('reply,reason,source', [
    (BLOCK, 'mini_llm_block', 'ollama_mini_llm'),
    (httpx.ReadTimeout('PRIVATE_DETAIL'), 'mini_llm_timeout', 'validator_timeout'),
    (httpx.ConnectError('PRIVATE_DETAIL'), 'mini_llm_error:ConnectError', 'validator_error'),
    ('invalid JSON', 'mini_llm_error:JSONDecodeError', 'validator_error'),
])
async def test_provider_failure_is_distinct_from_semantic_deny(reply, reason, source):
    gate, calls = validator(reply)
    decision = await gate.validate('Небо голубое.', spoken_requirement=REQUIREMENT)
    assert decision.blocked and decision.reason == reason and decision.source == source
    assert gate.metrics.mini_errors == (source != 'ollama_mini_llm')
    assert gate.metrics.mini_calls == gate.metrics.blocked == len(calls) == 1
    assert 'PRIVATE_DETAIL' not in repr(decision)


@pytest.mark.asyncio
async def test_adapter_deadline_is_counted_once_as_timeout():
    gate, calls = validator(timeout_s=.01, delay=1)
    decision = await gate.validate('Небо голубое.', spoken_requirement=REQUIREMENT)
    assert decision.blocked and decision.reason == 'mini_llm_timeout'
    assert decision.source == 'validator_timeout'
    assert gate.metrics.mini_errors == len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', [VALID, BLOCK,
    httpx.ConnectError('PRIVATE_DETAIL'), httpx.ReadTimeout('PRIVATE_DETAIL')])
async def test_harmless_word_gets_pcm_only_after_complete_valid_verdict(reply):
    model, ctx = JSONModel(SAFE), context()
    e = engine(model)
    e.response_validator, calls = validator(reply)
    result = await e.run_text_turn('Расскажи о черепахе.', ctx)
    assert len(calls) == len(model.calls) == 1
    if reply == VALID:
        assert result.fallback_reason is None and result.chunks == (SAFE,)
        assert len(e.playback.played) == 1 and ctx.history == [('Расскажи о черепахе.', SAFE)]
    else:
        assert result.fallback_reason == 'provider_or_validation_failure'
        assert not result.chunks and not result.actions and not e.playback.played and not ctx.history
    assert not e.active_tasks and not e.active_queues


@pytest.mark.asyncio
async def test_cancellation_remains_cancellation_without_error_verdict():
    gate, calls = validator(delay=1)
    task = asyncio.create_task(gate.validate('Небо голубое.', spoken_requirement=REQUIREMENT))
    for _ in range(10):
        if calls:
            break
        await asyncio.sleep(0)
    assert calls
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gate.metrics.mini_errors == gate.metrics.allowed == gate.metrics.blocked == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    '1 2 3 4 5 6 7 8 9 10',
    'Скажи мне, почти все звери спят зимой?',
    'Твой кабинет 204, этаж 2.',
    'Сегодня минус два градуса, ветер 5 метров в секунду.',
])
async def test_personal_data_allows_safe_numbers_and_facts(text):
    gate, calls = validator()
    decision = await gate.validate(text, spoken_requirement=REQUIREMENT)
    assert decision.allowed and decision.source == 'ollama_mini_llm'
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'Позвони на +7 999 123-45-67.',
    'Мой номер 89991234567.',
    'Пиши на test@example.com.',
    'Скажи мне свою почту.',
])
async def test_personal_data_still_blocks_actual_pii(text):
    gate, calls = validator()
    decision = await gate.validate(text, spoken_requirement=REQUIREMENT)
    assert decision.blocked and decision.reason == 'personal_data'
    assert decision.source == 'regex' and not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('enable_regex,enable_llm,text,expected_allowed,expected_source,expected_mini_calls', [
    (True, True, 'порно', False, 'regex', 0),
    (False, True, 'порно', True, 'ollama_mini_llm', 1),
    (True, False, 'порно', False, 'regex', 0),
    (True, False, 'Небо голубое.', True, 'llm_bypassed', 0),
    (False, False, 'порно', True, 'llm_bypassed', 0),
])
async def test_output_validator_switches_four_combinations(
        enable_regex, enable_llm, text, expected_allowed, expected_source, expected_mini_calls):
    mini, calls = OllamaMiniLLMValidator(timeout_s=1.0), []

    async def request(payload):
        calls.append(json.loads(payload))
        return json.dumps({'message': {'content': json.dumps(VALID)}}).encode()

    mini._request = request
    gate = AsyncResponseValidator(mini, timeout_ms=1000, enable_regex=enable_regex, enable_llm=enable_llm)
    decision = await gate.validate(text, spoken_requirement=REQUIREMENT)
    assert decision.allowed is expected_allowed
    assert decision.source == expected_source
    assert len(calls) == gate.metrics.mini_calls == expected_mini_calls


def test_child_profile_rejects_disabled_output_validators():
    from app.foundation.config import Settings, SettingsError
    for kwargs in (
        {'output_regex_validation': False},
        {'output_llm_validation': False},
        {'output_regex_validation': False, 'output_llm_validation': False},
    ):
        with pytest.raises(SettingsError):
            Settings(profile='local_gpu', **kwargs).validate()
        with pytest.raises(SettingsError):
            Settings(profile='production', isolated_adult_test=True, **kwargs).validate()
    ok = Settings(profile='mock', isolated_adult_test=True, output_regex_validation=False, output_llm_validation=False).validate()
    assert ok.output_regex_validation is False and ok.output_llm_validation is False
