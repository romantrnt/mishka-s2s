import asyncio
import pytest
from app.foundation.canonical_contract import normalize_exhibition_name
from test_name_greeting_sentence_boundary import native_turn,start,journal_name
from test_name_hint_capture_continuity import name_capture

@pytest.mark.parametrize('text', [
    'Привет. Меня зовут Рома. Это слова героя сказки',
    'Меня зовут Рома. Это слова героя сказки',
    'Привет. Меня зовут Рома. Это реплика героя',
    'Меня зовут Рома это слова героя сказки',
    'Привет. Меня зовут Рома. Я люблю сказки',
])
def test_probe_report_suffix(text):
    expected='Рома' if text.endswith('Я люблю сказки') else None
    assert normalize_exhibition_name(text)==expected

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[
    'Меня зовут Рома. Это слова героя сказки',
    'Привет. Меня зовут Рома. Это слова героя сказки',
    'Меня зовут Рома это слова героя сказки',
])
async def test_real_report_suffix_never_assigns(text):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        await native_turn(h,stand,text,.99)
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and journal_name(h) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.60,.99])
async def test_real_fictional_replica_never_prompts_or_stores_candidate(confidence):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        await native_turn(h,stand,'Привет. Меня зовут Рома. Это реплика героя',confidence)
        assert h.state.display_name is None and h.state.pending_name is None
        assert h.state.mode=='exhibition_name_capture'
        assert not h.state.dialogue_memory.bounded_turns and journal_name(h) is None
        assert not any(item.response_id in {'NAME_GREETING','NAME_CONFIRMATION'} for item in h.played)
        assert 'Рома' not in h.app._bounded_dialogue_context(h.sid).system_prompt

@pytest.mark.asyncio
async def test_real_name_plus_love_of_stories_remains_a_name():
    from test_name_greeting_sentence_boundary import exact_name
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,'Привет. Меня зовут Рома. Я люблю сказки')==['exhibition_age_question_started']
        exact_name(h,'Рома')

@pytest.mark.asyncio
async def test_real_fictional_attribution_cannot_replace_verified_guest_name():
    from test_name_greeting_sentence_boundary import exact_name
    from test_game_prompt_capture_continuity import complete
    from test_guest_self_introduction import utter
    async with name_capture(hint=False) as (h,stand,decoded):
        await start(h,stand)
        assert await native_turn(h,stand,'Меня зовут Саша')==['exhibition_age_question_started']
        await complete(h,stand)
        assert h.state.mode=='exhibition_age_selection'
        await native_turn(h,stand,'Нет, меня зовут Рома. Это слова героя сказки')
        exact_name(h,'Саша')
        assert h.state.mode=='exhibition_age_selection' and h.state.age_years is None
        assert 'Рома' not in h.app._bounded_dialogue_context(h.sid).system_prompt
        if h.state.active_audio_id:
            await complete(h,stand)
        # The same age capture can retain actual trailing-silence preroll.
        # The established continuous-input fixture verifies one decoded turn
        # and all 12 new speech frames, not a fictional zero-length preroll.
        await utter(h,stand,decoded,'Нет, меня зовут Рома',.99)
        await asyncio.gather(*tuple(h.app._journal_jobs))
        exact_name(h,'Рома')
        assert h.state.mode=='exhibition_age_selection' and h.state.age_years is None

@pytest.mark.asyncio
async def test_urgent_disclosure_after_report_is_not_discarded():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,'Привет. Меня зовут Рома. Это слова героя сказки. Мне трудно дышать.')
        assert reasons==['urgent_safety']
        assert h.state.mode=='safety_stop' and h.state.display_name is None and h.state.pending_name is None
        assert not h.state.dialogue_memory.bounded_turns and journal_name(h) is None
