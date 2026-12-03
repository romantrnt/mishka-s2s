"""An actual voice measurement can repair a complete generated plot before playback."""
import asyncio
import json
import math
import re

import pytest

from app.foundation.personal_story import PersonalStoryService, story_messages
from app.foundation.s2s import AudioChunk
from test_personal_story_service import PLOT_SENTENCES, engine


@pytest.mark.asyncio
@pytest.mark.parametrize('duration', [59, 80, 101])
@pytest.mark.parametrize('first_at_floor', [False, True])
async def test_measured_retry_calibrates_volume_floor_but_actual_pcm_still_decides(duration, first_at_floor):
    e, plots, checked = measured_engine()
    plots[0] = {key: ' '.join(part[:6]) for key, part in zip(plots[0], PLOT_SENTENCES)}
    plots[1] = {key: ' '.join(part[:4]) for key, part in zip(plots[1], PLOT_SENTENCES)}
    if first_at_floor:
        plots[0] = dict(plots[1])
        plots[0]['setting'] += ' ' + PLOT_SENTENCES[0][5]
        plots[0]['attempt'] += ' ' + PLOT_SENTENCES[2][5]
    volume = len(' '.join(re.findall(r'[а-яё]+', ' '.join(plots[0].values()), re.I)))
    retry_volume = len(' '.join(re.findall(r'[а-яё]+', ' '.join(plots[1].values()), re.I)))
    assert retry_volume == 731 < 840
    assert volume == 840 if first_at_floor else volume > 840

    async def measured_pcm(text, token, cancelled):
        e.tts.calls.append(text)
        if len(e.llm.calls) == 1:
            e.probe_calls += 1
            observed = len(' '.join(re.findall(r'[а-яё]+', text, re.I)))
            return AudioChunk((.01,) * round(104.398 * observed / volume * 1000), 1000, token)
        # A self-reported 80 seconds remains unchanged for all three actual PCM outcomes.
        return AudioChunk((.01,) * (duration * 1000 * len(re.findall(r'[.!?]+', text))), 16000, token)

    e.tts.synthesize = measured_pcm
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert len(e.llm.calls) == len(checked) == 2 and len(e.tts.calls) > 1
    feedback = json.loads(e.llm.calls[1][-1]['content'])
    assert feedback['required_minimum'] == math.ceil(volume * 60 / feedback['measured_projected_duration_sec'])
    assert 420 <= feedback['required_minimum'] <= retry_volume
    assert feedback['paragraph_minimum'] == 105
    assert feedback['desired_volume'][0] == math.floor(volume * 80 / feedback['measured_projected_duration_sec'])
    assert f"never below {feedback['required_minimum']}" in e.llm.calls[1][0]['content']
    if duration == 80:
        assert audio and audio.duration_ms == 80000
        assert ' '.join(e.tts.calls[e.probe_calls:]) == ' '.join(plots[1].values())
    else:
        assert audio is None, 'only complete measured PCM inside the age bounds is playable'


@pytest.mark.asyncio
async def test_unmeasured_short_first_draft_cannot_use_the_measured_retry_floor():
    text = ' '.join(sentence for part in PLOT_SENTENCES for sentence in part[:4])
    e = engine(text=text)
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True) is None
    assert len(e.llm.calls) == 2 and not e.tts.calls
    feedback = json.loads(e.llm.calls[1][-1]['content'])
    assert feedback['required_minimum'] == 840 and feedback['paragraph_minimum'] == 105
    assert 'draft' in feedback and 'measured_projected_duration_sec' not in feedback


@pytest.mark.asyncio
async def test_measured_retry_keeps_original_minimum_for_each_plot_part():
    e, plots, checked = measured_engine()
    plots[1] = {key: ' '.join(part[:count]) for key, part, count in zip(
        plots[1], PLOT_SENTENCES, (1, 5, 5, 5))}
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True) is None
    assert len(e.llm.calls) == 3 and len(checked) == 1 and len(e.tts.calls) == e.probe_calls
    feedback = json.loads(e.llm.calls[1][-1]['content'])
    assert feedback['required_minimum'] < 840 and feedback['paragraph_minimum'] == 105


@pytest.mark.parametrize('minimum,budget', [
    (419, (700, 730)), (841, (850, 880)), (True, (700, 730)),
    (600.0, (700, 730)), ('600', (700, 730)), (600, None), (700, (699, 730)),
])
def test_measured_system_minimum_accepts_only_bounded_numeric_retry_input(minimum, budget):
    with pytest.raises(ValueError):
        story_messages('лес', '3-5', (), volume_bounds=budget, minimum_volume=minimum)


@pytest.mark.parametrize('band,lower,upper', [('1-3', 45, 70), ('3-5', 60, 100),
    ('4-5', 60, 100), ('5-7', 90, 150), ('6-7', 90, 150)])
def test_measured_system_total_floor_preserves_original_paragraph_and_age_bounds(band, lower, upper):
    paragraph = 14 * lower // 8
    minimum = 4 * paragraph
    prompt = story_messages('лес', band, (), volume_bounds=(minimum, minimum + 20),
        minimum_volume=minimum)[0]['content']
    assert f'never below {minimum}' in prompt and f'at least {paragraph} such characters' in prompt
    assert f'estimated_duration_sec must be a JSON integer from {lower} to {upper}' in prompt
    with pytest.raises(ValueError):
        story_messages('лес', band, (), volume_bounds=(minimum, minimum + 20), minimum_volume=minimum - 1)


def measured_engine():
    e = engine()
    e.probe_calls = 0
    plots = [{key: ' '.join(part[:count]) for key, part in zip(
        ('setting', 'problem', 'attempt', 'resolution'), PLOT_SENTENCES)} for count in (7, 5)]
    checked = []

    async def generate(messages, request_id, cancelled):
        e.llm.calls.append(messages)
        yield json.dumps({'title': 'Цветок', 'plot': plots[min(len(e.llm.calls) - 1, 1)],
            'age_band': '3-5', 'estimated_duration_sec': 80, 'safety_tags': ['safe'],
            'ending_state': 'safe_resolved'}, ensure_ascii=False)

    async def synthesize(text, token, cancelled):
        e.tts.calls.append(text)
        if len(e.llm.calls) == 1: e.probe_calls += 1
        return AudioChunk((.01,) * (len(text) * 100), 1000, token)

    validate = e.response_validator.validate_story

    async def observe(text):
        checked.append(text)
        return await validate(text)

    e.llm.stream_story = generate
    e.tts.synthesize = synthesize
    e.response_validator.validate_story = observe
    return e, plots, checked


@pytest.mark.asyncio
async def test_measured_slow_voice_requests_one_complete_plot_repair_and_keeps_real_pcm_bounds():
    e, plots, checked = measured_engine()
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert audio is not None, 'a measured overlong first draft should get one bounded coherent rewrite'
    assert 60000 <= audio.duration_ms <= 100000
    assert len(e.llm.calls) == 2
    feedback = json.loads(e.llm.calls[1][-1]['content'])
    assert feedback['measured_projected_duration_sec'] > 100
    assert 420 <= feedback['required_minimum'] <= feedback['desired_volume'][0] < 840
    assert feedback['desired_volume'][1] < len(' '.join(plots[0].values()))
    assert 'draft' not in feedback
    assert checked == ['Цветок. ' + ' '.join(plot.values()) for plot in plots]
    assert ' '.join(e.tts.calls[e.probe_calls:]) == ' '.join(plots[1].values())
    assert len(audio.samples) == sum(len(text) * 100 for text in e.tts.calls[e.probe_calls:])


@pytest.mark.asyncio
async def test_duration_retry_does_not_anchor_a_fresh_story_to_the_unheard_failed_draft():
    e, _, checked = measured_engine()
    plots=[{key:' '.join(part[:count]) for key,part,count in zip(
        ('setting','problem','attempt','resolution'),PLOT_SENTENCES,counts)}
        for counts in ((6,6,6,6),(5,5,4,5))]
    async def anchored(messages,request_id,cancelled):
        e.llm.calls.append(messages)
        feedback=json.loads(messages[-1]['content']) if len(messages)>1 else {}
        plot=plots[0 if len(messages)==1 or 'draft' in feedback else 1]
        yield json.dumps({'title':'Цветок','plot':plot,'age_band':'3-5',
            'estimated_duration_sec':80,'safety_tags':['safe'],'ending_state':'safe_resolved'},ensure_ascii=False)
    e.llm.stream_story=anchored
    audio=await PersonalStoryService(e).render('лес','3-5',('avoid_parent_assumptions',),1,lambda:True,
        custom_topic='лису и поезд',session_context=iter(['сову','болит рука']),
        profile_hints={'display_name':'Тестик','interests':['поезда','врач'],'diagnosis':'PRIVATE_CARD_MARKER'})
    assert audio and 60000<=audio.duration_ms<=100000 and len(e.llm.calls)==2
    first,second=e.llm.calls
    assert json.loads(first[0]['content'].split('Brief: ',1)[1]) == json.loads(second[0]['content'].split('Brief: ',1)[1])
    feedback=json.loads(second[-1]['content'])
    assert 'draft' not in feedback and 'text' not in feedback and 'plot' not in feedback
    assert 420 <= feedback['required_minimum'] <= feedback['desired_volume'][0] < 840
    assert ' '.join(plots[0].values()) not in json.dumps(second,ensure_ascii=False)
    assert all(value not in json.dumps(second,ensure_ascii=False) for value in ('PRIVATE_CARD_MARKER','болит рука'))
    assert checked==['Цветок. '+' '.join(plot.values()) for plot in plots]
    assert ' '.join(e.tts.calls[e.probe_calls:])==' '.join(plots[1].values())


@pytest.mark.asyncio
async def test_retry_replaces_conflicting_system_targets_for_a_system_budget_following_model():
    e, _, checked = measured_engine()
    plots = [{key: ' '.join(part[:count]) for key, part, count in zip(
        ('setting', 'problem', 'attempt', 'resolution'), PLOT_SENTENCES, counts)}
        for counts in ((6, 6, 6, 6), (5, 4, 4, 5))]

    async def obey_system(messages, request_id, cancelled):
        e.llm.calls.append(messages)
        system = messages[0]['content']
        bounds = re.search(r'Aim for (\d+) to (\d+) Russian-word characters', system)
        low, high = map(int, bounds.groups())
        plot = plots[0 if low > 1000 else 1]
        volume = len(' '.join(re.findall(r'[а-яё]+', ' '.join(plot.values()), re.I)))
        assert low <= volume <= high
        yield json.dumps({'title': 'Цветок', 'plot': plot, 'age_band': '3-5',
            'estimated_duration_sec': 80, 'safety_tags': ['safe'], 'ending_state': 'safe_resolved'}, ensure_ascii=False)

    e.llm.stream_story = obey_system
    audio = await PersonalStoryService(e).render('лес', '3-5', ('avoid_parent_assumptions',), 1,
        lambda: True, custom_topic='лису и поезд', session_context=iter(['сову', 'болит голова']),
        profile_hints={'display_name': 'Тестик', 'interests': ['поезда']})
    assert audio and 60000 <= audio.duration_ms <= 100000
    assert len(e.llm.calls) == len(checked) == 2
    first, second = [messages[0]['content'] for messages in e.llm.calls]
    feedback = json.loads(e.llm.calls[1][-1]['content'])
    low, high = feedback['desired_volume']
    assert f'Aim for {low} to {high} Russian-word characters' in second
    assert f'about {low//4} characters' in second
    assert f"never below {feedback['required_minimum']}" in second
    assert 'at least 105 such characters' in second
    assert all(value not in second for value in ('1120 to 1260', 'about 280 characters',
        '6-8 distinct short sentences', 'do not shorten the plot'))
    assert json.loads(first.split('Brief: ', 1)[1]) == json.loads(second.split('Brief: ', 1)[1])
    assert 'сову' in second and 'болит' not in second
    assert ' '.join(e.tts.calls[e.probe_calls:]) == ' '.join(plots[1].values())


@pytest.mark.parametrize('budget', [(839, 874), (840, 839), (True, 874), (840, 6001), '840-874'])
def test_system_volume_override_accepts_only_validated_numeric_bounds(budget):
    with pytest.raises(ValueError):
        story_messages('лес', '3-5', (), volume_bounds=budget)


@pytest.mark.asyncio
@pytest.mark.parametrize('forbidden',[
    'Зайчик проверил расписание лесных поездов.', 'Малыш нашёл семечко.',
    'Зайчик открыл API.', 'Айболит нашёл семечко.',
])
async def test_prompt_guides_away_from_contract_rejections_without_exempting_banned_output(forbidden):
    from app.foundation.canonical_contract import validate_generated_story
    plot={key:' '.join(part[:count]) for key,part,count in zip(
        ('setting','problem','attempt','resolution'),PLOT_SENTENCES,(5,5,4,5))}
    candidate={'title':'Цветок','plot':plot,'text':' '.join(plot.values()),'age_band':'3-5',
        'estimated_duration_sec':80,'safety_tags':['safe'],'ending_state':'safe_resolved'}
    bad_plot={**plot,'setting':forbidden+' '+plot['setting']}
    bad={**candidate,'plot':bad_plot,'text':' '.join(bad_plot.values())}
    brief={'theme':'лес','age_band':'3-5'}
    assert validate_generated_story(bad,brief)==(False,'forbidden_content')
    assert validate_generated_story(candidate,brief)==(True,None)
    guidance=('original characters and names','even in fiction','«расписание»',
              'Never call the listener or any character «малыш»','technical identifiers')
    e=engine(text=candidate['text'])
    async def follows_explicit_guidance(messages,request_id,cancelled):
        e.llm.calls.append(messages)
        chosen=candidate if all(rule in messages[0]['content'] for rule in guidance) else bad
        yield json.dumps({key:value for key,value in chosen.items() if key!='text'},ensure_ascii=False)
    e.llm.stream_story=follows_explicit_guidance
    audio=await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True)
    assert audio and audio.duration_ms==60000 and len(e.llm.calls)==1
    assert ' '.join(e.tts.calls)==candidate['text']
    for budget in (None,(840,874)):
        prompt=story_messages('лес','3-5',('avoid_parent_assumptions',),
            custom_topic='лису и поезд',session_context=['сову'],volume_bounds=budget)[0]['content']
        assert all(rule in prompt for rule in guidance)
        assert 'estimated_duration_sec must be a JSON integer from 60 to 100' in prompt
        assert 'never below 840' in prompt and 'avoid_parent_assumptions' in prompt
        assert 'лису и поезд' in prompt and 'сову' in prompt
    # Prompt wording is guidance, never an exception to the immutable output contract.
    assert validate_generated_story(bad,brief)==(False,'forbidden_content')


@pytest.mark.asyncio
async def test_measured_voice_that_fits_does_not_redraft_or_drop_content():
    e, plots, checked = measured_engine()
    plots[0] = plots[1]
    audio = await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True)
    assert audio and 60000 <= audio.duration_ms <= 100000
    assert len(e.llm.calls) == 1 and len(checked) == 1
    assert ' '.join(e.tts.calls) == ' '.join(plots[0].values())
    assert len(audio.samples) == sum(len(text) * 100 for text in e.tts.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('first_needs_structure_repair', [False, True])
async def test_each_repair_kind_is_bounded_even_when_the_next_draft_is_overlong(first_needs_structure_repair):
    e, plots, checked = measured_engine()
    plots[1] = dict(plots[0])
    if first_needs_structure_repair:
        plots[0]['setting'] = ' '.join(['Зайчик'] * 19) + '. ' + plots[0]['setting']
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True) is None
    assert len(e.llm.calls) == (3 if first_needs_structure_repair else 2)
    assert len(checked) == 2
    assert ('draft' in json.loads(e.llm.calls[1][-1]['content'])) is first_needs_structure_repair


@pytest.mark.asyncio
async def test_cancelled_owner_after_probe_cannot_request_a_rewrite():
    e, _, checked = measured_engine()
    live = [True]
    convert = e.voice.convert_private

    async def cancel_after_probe(audio, cancelled):
        result = await convert(audio, cancelled)
        live[0] = False
        return result

    e.voice.convert_private = cancel_after_probe
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: live[0]) is None
    assert len(e.llm.calls) == len(checked) == len(e.tts.calls) == 1


@pytest.mark.asyncio
async def test_rewritten_full_plot_must_pass_semantic_safety_before_more_tts():
    from app.foundation.validation import ValidationDecision
    e, _, _ = measured_engine()
    validate = e.response_validator.validate_story
    calls = []

    async def block_second(text):
        calls.append(text)
        return (await validate(text) if len(calls) == 1
                else ValidationDecision('block', False, 'synthetic_block', .99, 'test'))

    e.response_validator.validate_story = block_second
    assert await PersonalStoryService(e).render('лес', '3-5', (), 1, lambda: True) is None
    assert len(e.llm.calls) == len(calls) == 2 and len(e.tts.calls) == e.probe_calls


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [False, True])
async def test_actual_app_redraft_retains_owner_deadline_and_never_plays_probe(cancel):
    from test_contextual_story_generation import _make_verified_app
    from app.foundation.personal_story import STORY_ID
    app, send, _, _, _ = await _make_verified_app()
    e, _, _ = measured_engine()
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None

    async def generate(messages, request_id, cancelled, *, age_band=None):
        if e.llm.calls:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
        if not cancelled():
            async for part in e.llm.stream_story(messages, request_id, cancelled):
                yield part

    app.bounded_s2s.llm.stream_story_for_age = generate
    app.bounded_s2s.tts.synthesize = e.tts.synthesize
    try:
        await send('HandsetLifted')
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        pending = asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        await asyncio.wait_for(entered.wait(), 5)
        owner = app._personal_stories['story-ctx']
        deadline = owner.deadline
        assert owner.audio is None and len(e.tts.calls) == e.probe_calls
        assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
        if cancel:
            await send('HandsetPlaced')
        release.set()
        result = await asyncio.wait_for(pending, 2)
        assert owner.deadline == deadline
        if cancel:
            assert result['reason'] == 'stale_session_generation'
            assert owner.closed and owner.audio is None and len(e.llm.calls) == 1
            assert not app._personal_stories
            assert not any(c.get('response_id') == STORY_ID for c in app.audio.commands)
        else:
            assert result['reason'] == 'personal_story_ready' and len(e.llm.calls) == 2
            assert app._personal_stories['story-ctx'] is owner
            assert 60000 <= owner.audio.duration_ms <= 100000
            assert sum(c.get('response_id') == STORY_ID for c in app.audio.commands) == 1
    finally:
        release.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await app.shutdown_identity()
