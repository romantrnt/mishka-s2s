"""Existing no-dictionary identity fallback must distinguish activity from a name."""
import pytest
from app.foundation import word_game
from app.foundation.canonical_contract import normalize_exhibition_name
from test_name_greeting_sentence_boundary import native_turn,start,journal_name,exact_name
from test_name_hint_capture_continuity import name_capture

KEEP=(
    'Меня зовут Лена, а я танцую',
    'Меня зовут Лена. И я танцую',
    'Привет. Меня зовут Лена. И я танцую',
    'Привет. Меня зовут Лена. Я танцую',
    'Привет. Меня зовут Лена. И я художник',
)
REJECT=(
    'Меня зовут Лена. И я Саша',
    'Привет. Меня зовут Лена. И я Саша',
    'Привет. Меня зовут Лена. Я Петя',
    'Привет. Меня зовут Лена. Меня зовут Саша',
    'Привет. Меня зовут Лена. Это слова героя сказки',
)

@pytest.mark.parametrize('morph',[True,False])
@pytest.mark.parametrize('text', KEEP+REJECT)
def test_degraded_does_not_turn_actual_activity_into_second_speaker(monkeypatch,morph,text):
    if not morph:
        monkeypatch.setattr(word_game,'_morphology',lambda:None)
    assert normalize_exhibition_name(text)==('Лена' if text in KEEP else None)

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[KEEP[0],KEEP[2],KEEP[3],REJECT[0],REJECT[3],REJECT[4]])
async def test_actual_degraded_native_name_path(monkeypatch,text):
    monkeypatch.setattr(word_game,'_morphology',lambda:None)
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,text,.99)
        if text in KEEP:
            assert reasons==['exhibition_age_question_started']
            exact_name(h,'Лена')
            assert h.state.mode=='exhibition_age_prompt'
        else:
            assert h.state.display_name is None and h.state.pending_name is None
            assert not h.state.dialogue_memory.bounded_turns and journal_name(h) is None

@pytest.mark.asyncio
async def test_degraded_activity_does_not_override_real_urgent_disclosure(monkeypatch):
    monkeypatch.setattr(word_game,'_morphology',lambda:None)
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,KEEP[2]+'. Мне трудно дышать.',.99)==['urgent_safety']
        assert h.state.mode=='safety_stop' and h.state.display_name is None and h.state.pending_name is None

@pytest.mark.asyncio
async def test_degraded_punctuated_activity_respects_original_confirmation_threshold(monkeypatch):
    from test_game_prompt_capture_continuity import complete
    monkeypatch.setattr(word_game,'_morphology',lambda:None)
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,KEEP[3],.60)==['exhibition_name_confirmation_started']
        assert h.state.pending_name=='Лена' and h.state.display_name is None
        assert journal_name(h) is None and not h.state.name_confirmation_ready
        await complete(h,stand)
        assert await native_turn(h,stand,'Да',.99)==['exhibition_age_question_started']
        exact_name(h,'Лена')
