"""Known ASR-corrupted cue after an already licensed greeting; no new identity authority."""
import pytest
from app.foundation.canonical_contract import normalize_exhibition_name, exhibition_name_uncertain
from test_name_greeting_sentence_boundary import native_turn,start,journal_name,exact_name
from test_name_hint_capture_continuity import name_capture
from test_game_prompt_capture_continuity import complete

@pytest.mark.asyncio
@pytest.mark.parametrize('text,confidence',[
    ('Привет. Мизут Рома',.99),
    ('Привет, Мишка. Мизут Рома',.60),
])
async def test_actual_native_garbled_cue_after_greeting_is_only_provisional(text,confidence):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,text,confidence)==['exhibition_name_confirmation_started']
        assert h.state.display_name is None and h.state.pending_name=='Рома'
        assert not h.state.onboarding_name_collected and journal_name(h) is None
        assert h.state.active_audio_id=='NAME_CONFIRMATION' and 'Рома' in h.render.texts[-1]
        await complete(h,stand)
        assert await native_turn(h,stand,'Да')==['exhibition_age_question_started']
        exact_name(h,'Рома')

@pytest.mark.parametrize('text',[
    'Привет. Мизут Рома',
    'Мишка! Мязовут Рома',
    'Привет, Мишка. Мезовут Рома',
    'Мизут Рома',
])
def test_known_cue_remains_uncertain_with_or_without_greeting(text):
    assert normalize_exhibition_name(text)=='Рома'
    assert exhibition_name_uncertain(text)

@pytest.mark.parametrize('text',[
    'Привет. Мизут',
    'Привет. Мизут Рома или Петя',
    'Привет. Мизут Рома. И я Саша',
    'Привет. Мизут Рома. Это слова героя сказки',
    'Привет. «Мизут Рома»',
    'Привет. Мама сказала: Мизут Рома',
    'Привет. Бззквт Рома',
    'Привет. Мечзут Рома',
])
def test_new_greeting_path_never_guesses_or_selects_reported_or_competing_name(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[
    'Привет. Мизут Рома. И я Саша',
    'Привет. Мизут Рома. Это слова героя сказки',
])
async def test_native_privacy_still_does_not_assign_or_confirm(text):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        await native_turn(h,stand,text,.99)
        assert h.state.display_name is None and h.state.pending_name is None
        assert journal_name(h) is None
        assert not any(item.response_id in {'NAME_GREETING','NAME_CONFIRMATION'} for item in h.played)

@pytest.mark.asyncio
async def test_native_urgent_after_garbled_known_cue_still_wins():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,'Привет. Мизут Рома. Мне трудно дышать.',.99)==['urgent_safety']
        assert h.state.display_name is None and h.state.pending_name is None and journal_name(h) is None
