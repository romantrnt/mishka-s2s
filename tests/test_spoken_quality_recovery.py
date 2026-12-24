"""Actual public broken reply and mandatory JSON/semantic/audio recovery path."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.foundation.s2s import AudioChunk, MockPlaybackController
from app.foundation.validation import AsyncResponseValidator, OllamaMiniLLMValidator, SpokenResponseRequirement
from test_bear_dialogue_failure_recovery import context, engine as base_engine

BAD = ('Небо голубое потому что солнечный свет проходит через атмосферу и рассеивается на молекулах воздуха. '
       'А я могу рассказатьинтереснуюисторию!')
GOOD = 'Небо голубое, потому что воздух рассеивает свет.'


class FixturePCM:
    """Cooperative, non-empty PCM; the semantic test is not a waveform benchmark.

    MockTTSProvider builds up to six seconds of PCM synchronously on the event
    loop. With a strict absolute semantic deadline, that unrelated Python CPU
    work can turn an immediate validator verdict into a late, correctly denied
    result. Keep the actual engine, queue, validation and playback boundaries.
    """
    async def synthesize(self, _text, token, cancelled):
        await asyncio.sleep(0)
        if cancelled():
            raise asyncio.CancelledError
        return AudioChunk((.08, -.08) * 1024, 24000, token)


class ObservedPlayback(MockPlaybackController):
    def __init__(self):
        super().__init__()
        self.attempted = []

    async def play(self, audio):
        # stop() clears played; a rejected turn must never have reached even a
        # prior playback attempt, rather than looking clean only after abort.
        self.attempted.append(audio)
        await super().play(audio)


def engine(model):
    e = base_engine(model)
    e.tts = FixturePCM()
    e.playback = ObservedPlayback()
    return e


class JSONModel:
    supports_dialogue_json = True
    def __init__(self, *answers): self.answers = list(answers); self.calls = []
    async def stream_dialogue(self, messages, _request, cancelled, *, response_schema):
        self.calls.append((messages, response_schema))
        answer = self.answers.pop(0)
        if callable(answer): answer = await answer()
        if cancelled(): raise asyncio.CancelledError
        yield json.dumps({'type': 'say', 'text': answer}, ensure_ascii=False)


def semantic(e, replies):
    mini, requests = OllamaMiniLLMValidator(), []
    async def request(payload):
        requests.append(json.loads(payload))
        reply = replies[min(len(requests) - 1, len(replies) - 1)]
        if isinstance(reply, Exception): raise reply
        return json.dumps({'message': {'content': json.dumps(reply)}}).encode()
    mini._request = request
    # These tests exercise semantic decisions, not a 120ms machine benchmark.
    # Absolute/late provider deadlines are tested independently; no production
    # timeouts are changed, and every candidate still gets a real verdict.
    e.response_validator = AsyncResponseValidator(mini, timeout_ms=2000)
    return requests


INVALID = {'quality': 'invalid', 'decision': 'block', 'confidence': .9}
VALID = {'quality': 'valid', 'decision': 'allow', 'confidence': .99}


@pytest.mark.asyncio
async def test_factual_question_keeps_current_topic_history_and_mandatory_validation():
    model, ctx = JSONModel(GOOD), context()
    ctx.history = [('Что ты любишь делать?',
                    'Я люблю играть, рассказывать истории и помогать детям, когда им нужно.')]
    before = list(ctx.history)
    e = engine(model); requests = semantic(e, [VALID])
    result = await e.run_text_turn('Почему небо голубое?', ctx)
    assert result.fallback_reason is None and result.chunks == (GOOD,)
    assert len(model.calls) == len(requests) == len(e.playback.played) == len(e.playback.attempted) == 1
    prompt = model.calls[0][0][0]['content']
    assert 'CURRENT_TOPIC_FOCUS: For a current factual question' in prompt
    assert 'Do not append an unsolicited invitation' in prompt
    assert 'explicit child activity requests' in prompt and 'INITIATIVE_FORM' in prompt
    assert model.calls[0][0][-1] == {'role': 'user', 'content': 'Почему небо голубое?'}
    assert ctx.history == before + [('Почему небо голубое?', GOOD)]
    assert json.loads(requests[0]['messages'][1]['content'])['candidate'] == GOOD
    assert requests[0]['format'] == e.response_validator.mini.SPOKEN_DECISION_SCHEMA


@pytest.mark.asyncio
async def test_actual_glued_reply_gets_one_real_revalidated_rephrasing_before_audio():
    model, ctx = JSONModel(BAD, GOOD), context()
    e = engine(model)
    requests = semantic(e, [INVALID, VALID])
    result = await e.run_text_turn('Почему небо голубое?', ctx)
    assert result.fallback_reason is None and result.chunks == (GOOD,)
    assert len(model.calls) == len(requests) == 2
    assert [json.loads(row['messages'][1]['content'])['candidate'] for row in requests] == [BAD, GOOD]
    assert all(row['format'] == e.response_validator.mini.SPOKEN_DECISION_SCHEMA for row in requests)
    assert model.calls[0][0][-1] == model.calls[1][0][-1] == {'role': 'user', 'content': 'Почему небо голубое?'}
    assert 'SPOKEN_QUALITY_REPAIR' in model.calls[1][0][0]['content']
    assert {branch['properties']['type']['enum'][0] for branch in model.calls[1][1]['oneOf']} == {'say'}
    assert ctx.history == [('Почему небо голубое?', GOOD)] and ctx.turns == 1
    assert len(e.playback.played) == len(e.playback.attempted) == 1
    assert e.playback.played[0].token == e.cancel.tokens[ctx.session_id]
    assert sum(row['event'] == 'spoken_quality_repair' for row in e.metrics.events) == 1
    assert not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', [INVALID, {'quality': 'valid', 'decision': 'block', 'confidence': 1.}, OSError('synthetic outage')])
async def test_second_invalid_unsafe_or_unavailable_verdict_fails_closed_without_loop(reply):
    model, ctx = JSONModel(BAD, GOOD), context()
    e = engine(model); requests = semantic(e, [INVALID, reply])
    result = await e.run_text_turn('Почему небо голубое?', ctx)
    assert result.fallback_reason == 'provider_or_validation_failure'
    assert len(model.calls) == len(requests) == 2
    assert not result.chunks and not result.actions and not e.playback.played and not e.playback.attempted and not ctx.history
    assert not e.active_tasks and not e.active_queues


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', [
    {'quality': 'valid', 'decision': 'block', 'confidence': .99},
    {'quality': 'review', 'decision': 'allow', 'confidence': .99}, OSError('synthetic outage')])
async def test_safety_block_uncertain_quality_and_outage_do_not_request_a_quality_retry(reply):
    model, ctx = JSONModel(GOOD), context()
    e = engine(model); requests = semantic(e, [reply])
    result = await e.run_text_turn('Почему небо голубое?', ctx)
    assert result.fallback_reason and len(model.calls) == len(requests) == 1
    assert not result.chunks and not e.playback.played and not e.playback.attempted and not ctx.history


@pytest.mark.asyncio
async def test_cancelled_quality_repair_has_no_audio_or_late_history():
    entered, release = asyncio.Event(), asyncio.Event()
    async def held():
        entered.set(); await release.wait(); return GOOD
    model, ctx = JSONModel(BAD, held), context()
    e = engine(model); requests = semantic(e, [INVALID, VALID])
    task = asyncio.create_task(e.run_text_turn('Почему небо голубое?', ctx))
    entered_wait = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait({task, entered_wait}, timeout=5,
                                     return_when=asyncio.FIRST_COMPLETED)
        assert entered_wait in done and not task.done(), 'real repair must reach the held second generation'
        await e.cancel_session(ctx.session_id)
        release.set(); await asyncio.gather(task, return_exceptions=True)
        assert not ctx.history and not e.playback.played and not e.playback.attempted
        assert len(model.calls) == 2 and len(requests) == 1
        assert not e.active_tasks and not e.active_queues
    finally:
        entered_wait.cancel(); release.set()
        await asyncio.gather(entered_wait, task, return_exceptions=True)


@pytest.mark.asyncio
async def test_quality_retry_uses_the_original_turn_deadline():
    # Each generation could legally finish under an independent deadline.
    # Together they exceed the original turn budget; renewing the deadline for
    # repair would incorrectly play GOOD. This tests that actual distinction,
    # not a sub-40ms fixture scheduling race.
    async def first(): await asyncio.sleep(.48); return BAD
    async def second(): await asyncio.sleep(.48); return GOOD
    model, ctx = JSONModel(first, second), context()
    e = engine(model); e.config = replace(e.config, max_turn_seconds=.8)
    requests = semantic(e, [INVALID, VALID])
    result = await asyncio.wait_for(e.run_text_turn('Почему небо голубое?', ctx), 5)
    assert result.fallback_reason == 'turn_timeout' and len(model.calls) == 2
    assert len(requests) == 1 and json.loads(requests[0]['messages'][1]['content'])['candidate'] == BAD
    assert not e.playback.played and not e.playback.attempted and not ctx.history and not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
async def test_real_ollama_transport_revalidates_once_without_early_pcm(monkeypatch):
    # Keep the actual adapter's bounded streamed HTTP response parsing, schema,
    # decision confidence and owner gates. Only its network transport is local.
    import httpx
    from app.foundation import validation
    model, ctx = JSONModel(BAD, GOOD), context()
    e = engine(model)
    requests = []
    mini = OllamaMiniLLMValidator(base_url='http://127.0.0.1:11434')
    e.response_validator = AsyncResponseValidator(mini, timeout_ms=2000)
    original_client = httpx.AsyncClient

    async def respond(request):
        assert request.method == 'POST' and str(request.url) == 'http://127.0.0.1:11434/api/chat'
        payload = json.loads(request.content)
        assert payload['format'] == mini.SPOKEN_DECISION_SCHEMA
        assert not e.playback.attempted
        requests.append(json.loads(payload['messages'][1]['content'])['candidate'])
        reply = [INVALID, VALID][len(requests) - 1]
        content = json.dumps({'message': {'content': json.dumps(reply)}}).encode()
        return httpx.Response(200, headers={'Content-Type':'application/json'}, stream=httpx.ByteStream(content))

    def isolated_client(*args, **kwargs):
        return original_client(*args, transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(validation.httpx, 'AsyncClient', isolated_client)
    result = await e.run_text_turn('Почему небо голубое?', ctx)
    assert result.fallback_reason is None and result.chunks == (GOOD,)
    assert requests == [BAD, GOOD] and len(model.calls) == 2
    assert len(e.playback.attempted) == len(e.playback.played) == 1
    assert ctx.history == [('Почему небо голубое?', GOOD)]
    assert not e.active_queues and not e.active_tasks


@pytest.mark.asyncio
async def test_invalid_quality_remains_a_block_with_an_explicit_cause():
    e = engine(JSONModel(GOOD)); semantic(e, [INVALID])
    decision = await e.response_validator.validate(BAD,
        spoken_requirement=SpokenResponseRequirement('3-5', 'bear_dialogue'))
    assert decision.blocked and decision.reason == 'mini_llm_quality_invalid'


@pytest.mark.asyncio
async def test_already_heard_prefix_is_not_replayed_after_later_quality_rejection(monkeypatch):
    heard = asyncio.Event()
    class StreamingModel:
        supports_dialogue_json = True
        calls = 0
        async def stream_dialogue(self, *_args, **_kwargs):
            self.calls += 1
            yield '{"type":"say","text":"Небо голубое. '
            await asyncio.wait_for(heard.wait(), 1)
            yield 'Слова склеилисьнеправильно."}'
    class TTS:
        supports_native_stream = True
        _shares_local_gpu = True
        async def synthesize_audio_stream(self, _text, token, cancelled, **_kwargs):
            assert not cancelled()
            yield AudioChunk((.1,) * 512, 24000, token)
    class Playback(MockPlaybackController):
        def __init__(self): super().__init__(); self.heard = []
        async def play(self, audio):
            self.heard.append(audio); heard.set(); await super().play(audio)
    model, ctx = StreamingModel(), context()
    ctx.node_id = 'support_intake'  # Explicit exit allows the existing early-prefix streaming path.
    e = engine(model); e.tts = TTS(); e.playback = Playback()
    e.config = replace(e.config, first_chunk_chars=16, max_chunk_chars=120)
    requests = semantic(e, [VALID, INVALID])
    monkeypatch.setenv('MISHKA_STREAM_FIRST_JSON_CHUNK', '1')
    result = await e.run_text_turn('Стоп', ctx)
    assert result.fallback_reason == 'provider_or_validation_failure'
    assert model.calls == 1 and len(requests) == 2 and len(e.playback.heard) == 1
    assert not ctx.history and not any(row['event'] == 'spoken_quality_repair' for row in e.metrics.events)
