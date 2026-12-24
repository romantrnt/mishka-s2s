"""Synthetic listener names only; structure checks do not replace story safety."""
import asyncio
import json

import pytest

from app.foundation.canonical_contract import validate_generated_story
from app.foundation.personal_story import PersonalStoryService, story_messages
from app.foundation.validation import ValidationDecision
from test_personal_story_service import engine


def candidate(text):
    return {'title': 'Тихая поляна', 'text': text, 'age_band': '6-7',
            'estimated_duration_sec': 100, 'safety_tags': ['safe'],
            'ending_state': 'safe_resolved'}


@pytest.mark.parametrize('band,age', [('1-3', 2), ('3-5', 4), ('4-5', 4), ('5-7', 6), ('6-7', 6)])
def test_self_story_prompt_has_four_part_subject_contract_without_listener_identity(band, age):
    messages = story_messages('dinosaurs', band,
        ('avoid_parent_assumptions', 'avoid_body_assumptions'),
        custom_topic='меня и динозавров и инопланетян',
        profile_hints={'display_name': 'Рома', 'age_years': age,
            'grammatical_gender': 'masculine', 'interests': ['forest', 'PRIVATE_INTEREST'],
            'address': 'PRIVATE_PROFILE_MARKER'})
    prompt = messages[0]['content']
    brief = json.loads(prompt.split('Brief: ', 1)[1])
    assert brief['topic_request'] == 'меня и динозавров и инопланетян'
    assert brief['required_subjects'] == ['динозавров', 'инопланетян']
    # Approved interest tags can enrich a requested story. The listener's
    # name, other card data and any raw tag text must stay out of it.
    assert brief['profile_hints'] == {'age_years': age, 'grammatical_gender': 'masculine',
                                      'interests': ['forest']}
    assert brief['content_constraints'] == ['avoid_parent_assumptions', 'avoid_body_assumptions']
    assert brief['age_band'] == band
    all_text = ' '.join(message['content'] for message in messages)
    assert all(value not in all_text for value in ('Рома', 'PRIVATE_PROFILE_MARKER', 'PRIVATE_INTEREST'))
    for section in ('setting', 'problem', 'attempt', 'resolution'):
        assert section in prompt
    assert [message['role'] for message in messages] == ['system', 'user']
    assert 'второе лицо и настоящее время во всех четырёх частях' in messages[1]['content']
    assert 'Разные действия всех участников вместе необходимы для решения' in messages[1]['content']
    assert 'problem — для общего спокойного дела' in messages[1]['content']
    assert 'без физической угрозы, погони и тайной миссии' in messages[1]['content']


def test_measured_self_story_rewrite_keeps_four_stages_without_fixed_sentence_count():
    messages = story_messages('dinosaurs', '6-7', (), custom_topic='меня и динозавров',
        volume_bounds=(1260, 1320), minimum_volume=1000)
    text = ' '.join(message['content'] for message in messages)
    assert '6–8' not in text and '6-8' not in text
    assert 'desired_volume' in text and '1260 to 1320' in text
    assert all(section in text for section in ('setting', 'problem', 'attempt', 'resolution'))


@pytest.mark.asyncio
async def test_self_story_prompt_with_bounded_context_fits_existing_model_contract():
    from test_contextual_story_generation import _verified_contract
    notes = [f'{descriptor} добрый волшебный лесной медвежонок'
             for descriptor in ('маленький', 'большой', 'белый', 'рыжий', 'зелёный', 'храбрый')]
    messages = story_messages('dinosaurs', '6-7',
        ('avoid_parent_assumptions', 'avoid_body_assumptions'),
        custom_topic='меня и волшебных динозавров и дружелюбных инопланетян',
        session_context=notes, profile_hints={'display_name': 'Рома', 'age_years': 6,
            'grammatical_gender': 'masculine'})
    brief = json.loads(messages[0]['content'].split('Brief: ', 1)[1])
    assert len(brief['session_context']) == 6 and len(brief['required_subjects']) == 2
    contract = await _verified_contract('http://127.0.0.1:11434', 'qwen3:14b')
    assert contract.budget(messages, 6000, 8192) <= 16384


@pytest.mark.asyncio
@pytest.mark.parametrize('issue', ['name', 'volume', 'sentence', 'duration'])
async def test_every_self_structure_repair_fits_real_context_without_rejected_draft(issue):
    from app.foundation.s2s import OllamaLLMProvider
    from test_contextual_story_generation import _verified_contract
    e = engine('6-7')
    original = e.llm.stream_story
    calls = []

    async def generate(messages, *args):
        calls.append(messages)
        async for raw in original(messages, *args):
            value = json.loads(raw)
            if len(calls) == 1:
                if issue == 'name':
                    value['plot']['setting'] = 'Рома Роме Рому ' + value['plot']['setting']
                elif issue == 'volume':
                    value['plot'] = dict(zip(value['plot'], ('Лес растёт.', 'Ручей течёт.', 'Ёжик помогает.', 'Цветок расцвёл.')))
                elif issue == 'sentence':
                    value['plot']['setting'] = ' '.join(['Зайчик'] + ['видит'] * 43 + ['лес.'])
                else:
                    value['estimated_duration_sec'] = 1
            yield json.dumps(value, ensure_ascii=False)

    e.llm.stream_story = generate
    notes = [f'{descriptor} добрый волшебный лесной медвежонок'
             for descriptor in ('маленький', 'большой', 'белый', 'рыжий', 'зелёный', 'храбрый')]
    audio = await PersonalStoryService(e).render('dinosaurs', '6-7',
        ('avoid_parent_assumptions', 'avoid_body_assumptions'), 1, lambda: True,
        custom_topic='меня и волшебных динозавров и дружелюбных инопланетян',
        session_context=notes, profile_hints={'display_name': 'Рома', 'age_years': 6,
            'grammatical_gender': 'masculine'})
    assert audio and len(calls) == 2
    feedback = json.loads(calls[1][-1]['content'])
    assert 'draft' not in feedback and 'sentence_splits' not in feedback
    contract = await _verified_contract('http://127.0.0.1:11434', 'qwen3:14b')
    for messages in calls:
        assert contract.budget(OllamaLLMProvider._story_wire_messages(messages), 6000, 8192) <= 16384


@pytest.mark.asyncio
async def test_nonself_long_sentence_repair_retains_draft_and_fits_model_context():
    from app.foundation.s2s import OllamaLLMProvider
    from test_contextual_story_generation import _verified_contract
    e = engine('6-7')
    original = e.llm.stream_story
    calls = []

    async def generate(messages, *args):
        calls.append(messages)
        async for raw in original(messages, *args):
            value = json.loads(raw)
            if len(calls) == 1:
                value['plot']['setting'] = ' '.join(['Зайчик'] + ['видит'] * 43 + ['лес.'])
            yield json.dumps(value, ensure_ascii=False)

    e.llm.stream_story = generate
    audio = await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: True,
        custom_topic='динозавров и инопланетян', profile_hints={'display_name': 'Рома', 'age_years': 6})
    assert audio and len(calls) == 2
    feedback = json.loads(calls[1][-1]['content'])
    assert 'draft' in feedback and feedback['sentence_splits']['setting'][0]['observed_words'] == 45
    assert 'Every required_subjects item must contribute' in calls[1][0]['content']
    contract = await _verified_contract('http://127.0.0.1:11434', 'qwen3:14b')
    for messages in calls:
        assert contract.budget(OllamaLLMProvider._story_wire_messages(messages), 6000, 8192) <= 16384


@pytest.mark.asyncio
async def test_structure_repair_after_measured_voice_rewrite_retains_measured_budget():
    from test_personal_story_measured_duration import measured_engine
    e, plots, _ = measured_engine()

    async def generate(messages, *args):
        e.llm.calls.append(messages)
        plot = dict(plots[0 if len(e.llm.calls) == 1 else 1])
        if len(e.llm.calls) == 2:
            plot['setting'] = 'Рома Роме Рому ' + plot['setting']
        yield json.dumps({'title': 'Цветок', 'plot': plot, 'age_band': '3-5',
            'estimated_duration_sec': 80, 'safety_tags': ['safe'], 'ending_state': 'safe_resolved'}, ensure_ascii=False)

    e.llm.stream_story = generate
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True,
        custom_topic='меня и белочку', profile_hints={'display_name': 'Рома', 'age_years': 4})
    assert audio and 60000 <= audio.duration_ms <= 100000 and len(e.llm.calls) == 3
    measured = json.loads(e.llm.calls[1][-1]['content'])
    structure = json.loads(e.llm.calls[2][-1]['content'])
    assert structure['desired_volume'] == measured['desired_volume']
    assert structure['required_minimum'] == measured['required_minimum']
    assert 'draft' not in structure and structure['listener_name_mentions'] == 3
    assert '6–8' not in ' '.join(message['content'] for message in e.llm.calls[2])


@pytest.mark.asyncio
async def test_ollama_alphabetical_schema_order_preserves_plot_chronology(monkeypatch):
    import httpx
    from app.foundation.s2s import OllamaLLMProvider
    from test_story_backend_context import URL, MODEL, STORY_CANDIDATE, contract
    stages = ('Встреча началась.', 'Возникла трудность.', 'Друзья попробовали помочь.', 'Трудность решена.')
    sent = []

    def respond(request):
        payload = json.loads(request.content)
        sent.append(payload)
        # Reproduce the serving backend's alphabetical property ordering.
        fields = sorted(payload['format']['properties']['plot']['properties'])
        value = {**STORY_CANDIDATE, 'plot': dict(zip(fields, stages))}
        lines = [{'message': {'content': json.dumps(value, ensure_ascii=False)}}, {'done': True, 'done_reason': 'stop'}]
        return httpx.Response(200, content='\n'.join(map(json.dumps, lines)))

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    provider = OllamaLLMProvider(URL, MODEL, 1, story_backend_contract=await contract())
    messages = [{'role': 'system', 'content': 'Synthetic request.'}]
    result = [part async for part in provider.stream_story(messages, 'synthetic', lambda: False)]
    plot = json.loads(result[0])['plot']
    assert list(plot) == ['setting', 'problem', 'attempt', 'resolution']
    assert tuple(plot.values()) == stages
    assert sorted(sent[0]['format']['properties']['plot']['properties']) == [
        '01_setting', '02_problem', '03_attempt', '04_resolution']
    assert messages == [{'role': 'system', 'content': 'Synthetic request.'}]


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['duplicate_root', 'duplicate_plot', 'extra', 'missing', 'old_keys', 'wrong_order', 'oversize'])
async def test_story_wire_adapter_rejects_ambiguous_or_unbounded_output(bad):
    from app.foundation.s2s import OllamaLLMProvider
    from app.foundation.story_context import StoryContextError
    from test_story_backend_context import URL, MODEL, contract, wire_story_json
    provider = OllamaLLMProvider(URL, MODEL, 1, story_backend_contract=await contract())
    raw = wire_story_json()
    value = json.loads(raw)
    if bad == 'duplicate_root':
        raw = raw.replace('"title":', '"title":"Повтор","title":', 1)
    elif bad == 'duplicate_plot':
        raw = raw.replace('"01_setting":', '"01_setting":"Повтор.","01_setting":', 1)
    elif bad == 'oversize':
        raw = ' ' * 8001 + raw
    else:
        if bad == 'extra':
            value['unexpected'] = True
        elif bad == 'missing':
            value['plot'].pop('02_problem')
        elif bad == 'old_keys':
            value['plot'] = {key[3:]: part for key, part in value['plot'].items()}
        else:
            value['plot'] = dict(reversed(list(value['plot'].items())))
        raw = json.dumps(value, ensure_ascii=False)

    async def generate(*args, **kwargs):
        yield raw

    provider._stream_bounded = generate
    published = []
    with pytest.raises(StoryContextError, match='story_wire_'):
        async for part in provider.stream_story([], 'synthetic', lambda: False):
            published.append(part)
    assert not published


@pytest.mark.asyncio
async def test_story_wire_buffer_cannot_publish_partial_or_cancelled_response(monkeypatch):
    import httpx
    from app.foundation.s2s import OllamaLLMProvider
    from test_story_backend_context import URL, MODEL, contract, wire_story_json
    entered, release = asyncio.Event(), asyncio.Event()
    cancelled = False

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (json.dumps({'message': {'content': wire_story_json()}}) + '\n').encode()
            entered.set()
            await release.wait()
            yield b'{"done":true,"done_reason":"stop"}\n'

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Body())), **kwargs))
    provider = OllamaLLMProvider(URL, MODEL, 1, story_backend_contract=await contract())
    published = []

    async def collect():
        async for part in provider.stream_story([], 'synthetic', lambda: cancelled):
            published.append(part)

    pending = asyncio.create_task(collect())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert not published and not pending.done()
        cancelled = True
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 1)
        assert not published
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize('name,text,allowed', [
    ('Рома', 'Рома нашёл цветок. Аромат был мягким. Ароматный цветок раскрылся. Аромат разносился по саду.', True),
    ('Рома', 'Рома помог другу. Друг поблагодарил Рому.', True),
    ('Рома', 'У Ромы был план. Друг подошёл к Роме. Вместе они позвали Рому.', False),
    ('Рома', 'Рома помог. РОМА улыбнулся. Рома вернулся.', False),
    ('Алёна', 'Алёна помогла. Алёне дали листок. Вместе с Аленой нашли ответ.', False),
    ('Анна-Мария', 'Анна-Мария помогла. Анне-Марии дали листок. Друг поблагодарил Анну-Марию.', False),
    ('Анна-Мария', 'Анна нашла листок. Мария улыбнулась. Анна-Мария помогла.', True),
    ('Лев', 'Лев помог другу. Лев улыбнулся.', True),
    ('Лев', 'Лев помог другу. Льву дали листок. Вместе со Львом нашли ответ.', False),
])
def test_name_limit_counts_words_and_singular_declensions(name, text, allowed):
    result = validate_generated_story(candidate(text),
        {'theme': 'dinosaurs', 'age_band': '6-7', 'display_name': name})
    assert result == ((True, None) if allowed else (False, 'name_overuse'))


def test_name_count_keeps_literal_boundary_fallback_without_morphology(monkeypatch):
    monkeypatch.setattr('app.foundation.word_game._morphology', lambda: None)
    brief = {'theme': 'dinosaurs', 'age_band': '6-7', 'display_name': 'Рома'}
    assert validate_generated_story(candidate('Рома. Аромат. Ароматный. Аромат.'), brief) == (True, None)
    assert validate_generated_story(candidate('Рома. РОМА. Рома.'), brief) == (False, 'name_overuse')
    # Missing optional morphology proves only literal words, never guessed stems.
    assert validate_generated_story(candidate('Ромы. Роме. Рому.'), brief) == (True, None)


@pytest.mark.asyncio
async def test_aroma_substrings_do_not_force_an_unnecessary_model_repair():
    text = engine('6-7').llm.text.replace('Зайчик нашёл семечко.',
        'Рома нашёл семечко. Аромат был мягким. Ароматный цветок раскрылся. Аромат разносился по саду.', 1)
    e = engine('6-7', text=text)
    audio = await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: True,
        custom_topic='меня и динозавров и инопланетян', profile_hints={'display_name': 'Рома', 'age_years': 6})
    assert audio and audio.duration_ms == 90000
    assert len(e.llm.calls) == 1
    assert ' '.join(e.tts.calls) == text


@pytest.mark.asyncio
@pytest.mark.parametrize('repair', [True, False])
async def test_real_name_overuse_has_one_measured_repair_before_any_audio(repair):
    e = engine('6-7')
    original = e.llm.stream_story
    calls = []

    async def generate(messages, request_id, cancelled):
        calls.append(messages)
        async for raw in original(messages, request_id, cancelled):
            value = json.loads(raw)
            if len(calls) == 1 or not repair:
                for key, name in zip(('setting', 'problem', 'attempt'), ('Рома', 'Роме', 'Рому')):
                    value['plot'][key] = name + ' ' + value['plot'][key]
            yield json.dumps(value, ensure_ascii=False)

    e.llm.stream_story = generate
    audio = await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: True,
        custom_topic='меня и динозавров и инопланетян', profile_hints={'display_name': 'Рома', 'age_years': 6})
    assert len(calls) == 2
    feedback = json.loads(calls[1][-1]['content'])
    assert feedback['listener_name_mentions'] == 3
    assert 'draft' not in feedback
    assert 'Роме' not in json.dumps(calls[1], ensure_ascii=False)
    retry_brief = json.loads(calls[1][0]['content'].split('Brief: ', 1)[1])
    assert retry_brief['required_subjects'] == ['динозавров', 'инопланетян']
    assert 'Replace repeated listener names with pronouns' in feedback['name_limit_instruction']
    assert 'Do not replace the hero with an animal' in feedback['revision_request']
    if repair:
        assert audio and audio.duration_ms == 90000
        assert 'Роме' not in ' '.join(e.tts.calls)
    else:
        assert audio is None and not e.tts.calls


@pytest.mark.asyncio
async def test_name_repair_still_requires_whole_story_semantic_safety():
    e = engine('6-7')
    original = e.llm.stream_story
    calls = 0
    semantic = []

    async def generate(*args):
        nonlocal calls
        calls += 1
        async for raw in original(*args):
            value = json.loads(raw)
            if calls == 1:
                value['plot']['setting'] = 'Рома Роме Рому ' + value['plot']['setting']
            yield json.dumps(value, ensure_ascii=False)

    async def block(text):
        semantic.append(text)
        return ValidationDecision('block', False, 'synthetic_block', .99, 'test')

    e.llm.stream_story = generate
    e.response_validator.validate_story = block
    assert await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: True,
        profile_hints={'display_name': 'Рома'}) is None
    assert calls == 2 and len(semantic) == 1 and not e.tts.calls


@pytest.mark.parametrize('bad,reason', [
    ('Рома Роме Рому. Врач пришёл.', 'forbidden_content'),
    ('Рома Роме Рому. Мама пришла.', 'trigger_parent_assumption'),
])
def test_name_repair_does_not_override_other_contract_rejections(bad, reason):
    assert validate_generated_story(candidate(bad), {'theme': 'dinosaurs',
        'age_band': '6-7', 'display_name': 'Рома',
        'content_constraints': ['avoid_parent_assumptions']}) == (False, reason)


@pytest.mark.asyncio
async def test_regex_safety_blocks_unsafe_draft_before_name_repair():
    e = engine('6-7', text='Рома Роме Рому. Принимай таблетки. ' + engine('6-7').llm.text)
    assert await PersonalStoryService(e).render('dinosaurs', '6-7', (), 1, lambda: True,
        profile_hints={'display_name': 'Рома'}) is None
    assert len(e.llm.calls) == 1 and not e.tts.calls


@pytest.mark.asyncio
async def test_stale_owner_during_name_repair_cannot_reach_semantic_or_tts():
    e = engine('6-7')
    original = e.llm.stream_story
    entered, release = asyncio.Event(), asyncio.Event()
    current = True
    calls = []
    semantic = []

    async def generate(messages, request_id, cancelled):
        calls.append(messages)
        if len(calls) == 2:
            entered.set()
            await release.wait()  # Even a provider ignoring cancellation cannot publish.
        async for raw in original(messages, request_id, cancelled):
            value = json.loads(raw)
            if len(calls) == 1:
                value['plot']['setting'] = 'Рома Роме Рому ' + value['plot']['setting']
            yield json.dumps(value, ensure_ascii=False)

    async def observe(text):
        semantic.append(text)
        return ValidationDecision('allow', True, 'synthetic', .99, 'test')

    e.llm.stream_story = generate
    e.response_validator.validate_story = observe
    pending = asyncio.create_task(PersonalStoryService(e).render(
        'dinosaurs', '6-7', (), 1, lambda: current, profile_hints={'display_name': 'Рома'}))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        current = False
        release.set()
        assert await asyncio.wait_for(pending, 1) is None
        assert len(calls) == 2 and not semantic and not e.tts.calls
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
