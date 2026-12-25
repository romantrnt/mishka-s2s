"""Independent reviewer examples with actual native synthetic identity receipts."""
import pytest

from app.foundation.canonical_contract import normalize_exhibition_name
from test_name_greeting_sentence_boundary import native_turn,start,journal_name,exact_name
from test_name_hint_capture_continuity import name_capture

REJECT = (
    "Привет. Я Рома, говорю это для примера",
    "Привет. Меня зовут Рома. И я Саша",
    "Меня зовут Рома. И я Саша",
    "Привет. Я Рома. И я Саша",
)
KEEP = (
    ("Привет. Меня зовут Рома. И я люблю рисовать","Рома"),
    ("Привет. Меня зовут Рома. И я художник","Рома"),
    ("Меня зовут Рома, нет, точнее Саша","Саша"),
    ("Привет. Меня зовут Рома. И я Рома","Рома"),
)

@pytest.mark.parametrize('text',REJECT)
def test_explicit_report_or_distinct_second_self_clause_is_not_a_name(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.parametrize('text,name',KEEP)
def test_actual_same_name_or_ordinary_personal_detail_is_not_a_second_speaker(text,name):
    assert normalize_exhibition_name(text)==name

@pytest.mark.asyncio
@pytest.mark.parametrize('text',REJECT)
async def test_real_native_different_speaker_or_report_never_assigns(text):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        await native_turn(h,stand,text,.99)
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and journal_name(h) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('text,name',KEEP[:2])
async def test_real_native_legitimate_personal_detail_keeps_name(text,name):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,text,.99)==['exhibition_age_question_started']
        exact_name(h,name)

@pytest.mark.asyncio
async def test_actual_help_always_precedes_conflicting_name():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,REJECT[1]+'. Мне трудно дышать.')
        assert reasons==['urgent_safety']
        assert h.state.mode=='safety_stop' and h.state.display_name is None and h.state.pending_name is None
