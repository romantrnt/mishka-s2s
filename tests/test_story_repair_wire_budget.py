"""Exercise repair messages at the actual Ollama wire boundary, without any network."""
import json

import httpx
import pytest

from app.foundation.personal_story import PersonalStoryService
from app.foundation.s2s import OllamaLLMProvider
from app.foundation.story_context import StoryContextError
from app.foundation.validation import ValidationDecision
from test_personal_story_service import PLOT_SENTENCES, engine
from test_personal_story_volume import wire
from test_story_backend_context import MODEL, URL, contract, wire_story_json
from test_story_self_volume_repair import MAX_CONTEXT_NOTES


SUBJECTS = 'дружелюбных динозавров и любопытных инопланетян и сказочных драконов'
CONSTRAINTS = ('avoid_parent_assumptions', 'avoid_body_assumptions')
TAGS = ['dinosaurs', 'princesses', 'animals', 'dancing']


@pytest.mark.asyncio
@pytest.mark.parametrize('listener', [True, False])
@pytest.mark.parametrize('ending', ['ok', 'unsafe', 'blocked', 'invalid', 'changed', 'length'])
async def test_complete_bounded_retry_after_long_conversation(monkeypatch, listener, ending):
    current = await contract()
    metadata = current._metadata

    async def wrong_model(path):
        result = await metadata(path)
        if 'models' in result:
            result['models'][0]['digest'] = 'different-model'
        return result

    e = engine('6-7')
    e.llm = OllamaLLMProvider(URL, MODEL, 1, num_ctx=8192, story_backend_contract=current)
    requests, checked, created = [], [], []
    topic = ('меня и ' if listener else '') + SUBJECTS
    full = [' '.join(part[:10]) for part in PLOT_SENTENCES]
    first = list(full)
    first[0] = ' '.join(['Зайчик'] + ['видит'] * 43 + ['лес.'])

    class Body(httpx.AsyncByteStream):
        def __init__(self, raw):
            self.raw = raw

        async def __aiter__(self):
            yield self.raw

    def reply(request):
        requests.append(json.loads(request.content))
        assert len(requests) <= 2
        assert not checked and not e.tts.calls
        last = len(requests) == 2
        plot = list(full) if last and ending != 'invalid' else first
        if last and ending == 'unsafe':
            plot[0] = 'Врач лечит зверей. ' + plot[0]
        if ending == 'changed':
            current._metadata = wrong_model
        raw = wire_story_json(json.loads(wire(plot, '6-7')))
        done = 'length' if last and ending == 'length' else 'stop'
        packet = [{'message': {'content': raw}}, {'done': True, 'done_reason': done}]
        return httpx.Response(200, stream=Body(('\n'.join(map(json.dumps, packet))).encode()))

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(reply), **kw))

    async def validate(text):
        checked.append(text)
        allow = ending != 'blocked'
        return ValidationDecision('allow' if allow else 'block', allow, 'synthetic', .99, 'test')

    e.response_validator.validate_story = validate
    service = PersonalStoryService(e)
    service.created_story_observer = lambda *args: created.append(args)

    async def render():
        return await service.render('дружелюбные машины', '6-7', CONSTRAINTS, 1, lambda: True,
            custom_topic=topic, session_context=MAX_CONTEXT_NOTES,
            profile_hints={'age_years': 7, 'grammatical_gender': 'masculine',
                           'interests': TAGS, 'diagnosis': 'PRIVATE_CARD_MARKER'})

    if ending in {'changed', 'length'}:
        if ending == 'changed':
            with pytest.raises(StoryContextError, match='story_backend_changed'):
                await render()
        else:
            with pytest.raises(RuntimeError, match='local Ollama provider unavailable') as exc:
                await render()
            assert str(exc.value.__cause__) == 'story_incomplete_terminal'
        assert not checked and not e.tts.calls and not created
        if ending == 'changed':
            assert len(requests) == 1
            return
    else:
        audio = await render()
        assert bool(audio) == bool(e.tts.calls) == bool(created) == (ending == 'ok')
        assert len(checked) == int(ending in {'ok', 'blocked'})
        if checked:
            assert ' '.join(full) in checked[0]
    assert len(requests) == 2
    for request in requests:
        assert request['truncate'] is request['shift'] is False
        assert request['options']['num_predict'] == 6000
        messages = request['messages']
        assert current.budget(messages, 6000, 8192) == request['options']['num_ctx'] <= 16384
        brief = json.loads(messages[0]['content'].split('Brief: ', 1)[1].split('\n', 1)[0])
        assert brief['content_constraints'] == list(CONSTRAINTS)
        assert brief['required_subjects'] == SUBJECTS.split(' и ')
        assert brief['topic_request'] == topic
        assert brief['session_context'] == MAX_CONTEXT_NOTES
        assert brief['profile_hints']['interests'] == TAGS
        assert 'PRIVATE_CARD_MARKER' not in str(messages)
    feedback = json.loads(requests[1]['messages'][-1]['content'])
    assert 'draft' not in feedback and 'sentence_splits' not in feedback
    assert feedback['max_sentence_words'] == 45 and feedback['allowed_sentence_words'] == 30
    assert feedback['required_minimum'] == 1260
    assert first[0] not in str(requests[1]['messages'])


@pytest.mark.asyncio
@pytest.mark.parametrize('extra_bytes', [0, 1])
async def test_full_plot_is_preserved_up_to_the_last_wire_byte(extra_bytes):
    from app.foundation.personal_story import _story_repair_messages

    current = await contract()
    provider = OllamaLLMProvider(URL, MODEL, 1, num_ctx=8192, story_backend_contract=current)
    messages = [{'role': 'system', 'content': 'Brief: {}'}]
    feedback = {'draft': {'title': 'Тропинка', 'plot': {'setting': ''}}, 'allowed_sentence_words': 8}

    def size():
        wire_messages = provider._story_wire_messages(
            messages + [{'role': 'user', 'content': json.dumps(feedback, ensure_ascii=False)}])
        return sum(len(m['content'].encode()) for m in wire_messages)

    remaining = 16384 - 6000 - 2048 - size() + extra_bytes
    feedback['draft']['plot']['setting'] = 'я' * (remaining // 2) + '.' * (remaining % 2)
    assert size() == 8336 + extra_bytes
    result = _story_repair_messages(provider, messages, feedback)
    assert provider.supports_story_request(result)
    assert result[:-1] == messages
    value = json.loads(result[-1]['content'])
    assert value['allowed_sentence_words'] == 8
    if extra_bytes:
        assert 'draft' not in value
    else:
        assert value == feedback


@pytest.mark.asyncio
async def test_large_rejected_plot_after_pcm_probe_retains_measured_budget_and_age():
    from test_personal_story_measured_duration import measured_engine

    e, plots, checked = measured_engine()
    current = await contract()
    provider = OllamaLLMProvider(URL, MODEL, 1, num_ctx=8192, story_backend_contract=current)
    e.llm.supports_story_request = provider.supports_story_request

    async def generate(messages, *args):
        assert provider.supports_story_request(messages)
        e.llm.calls.append(messages)
        body = dict(plots[0 if len(e.llm.calls) == 1 else 1])
        if len(e.llm.calls) == 2:
            body['setting'] = ' '.join(['Птичка'] + ['видит'] * 180 + ['лес.'])
        yield wire(list(body.values()), '3-5')

    e.llm.stream_story = generate
    audio = await PersonalStoryService(e).render('лес', '3-5', CONSTRAINTS, 1, lambda: True,
        custom_topic=SUBJECTS, session_context=MAX_CONTEXT_NOTES, profile_hints={'interests': TAGS})
    assert audio and 60000 <= audio.duration_ms <= 100000
    assert len(e.llm.calls) == 3 and len(checked) == 2
    assert ' '.join(e.tts.calls[e.probe_calls:]) == ' '.join(plots[1].values())
    measured, final = e.llm.calls[1:]
    assert final[:-1] == measured
    before, after = [json.loads(request[-1]['content']) for request in (measured, final)]
    assert 'draft' not in after and 'sentence_splits' not in after
    assert after['max_sentence_words'] == 182
    for key in ('required_minimum', 'paragraph_minimum', 'allowed_sentence_words', 'desired_volume'):
        assert after[key] == before[key]
