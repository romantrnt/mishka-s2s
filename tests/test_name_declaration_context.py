"""Synthetic name replies: slot suitability is separate from ASR accuracy."""
import pytest

from app.foundation.canonical_contract import normalize_exhibition_name
from test_child_button_access import ChildHarness
from test_onboarding_voice_slots import speech


@pytest.mark.parametrize('text', [
    'без', 'По', 'Ли', 'Эм', 'На столе лежит игрушка.', 'Под столом.', 'Это я без', 'Я на',
    '«Рома»', 'Он сказал: меня зовут Рома.', 'Мама сказала: меня зовут Рома.',
    'Меня зовут Рома или Саша', 'Рома или Саша', 'Рома, нет, Саша',
    'Меня зовут Рома не Саша', 'Рома. Нет, Саша', 'Моё имя Рома. Моё имя Саша',
    'Рома и Саша', 'Его имя Рома', 'Сестру зовут Рома',
    'Я Рома и Саша', 'Меня зовут Рома и Саша',
])
def test_non_declaration_never_supplies_a_candidate(text):
    assert normalize_exhibition_name(text) is None


@pytest.mark.parametrize('text,name', [
    ('Меня зовут Рома', 'Рома'), ('Рома', 'Рома'), ('Ару', 'Ару'), ('Меня зовут Ли', 'Ли'),
    ('Ия', 'Ия'), ('Ян', 'Ян'), ('Эн', 'Эн'), ('Меня зовут Эм', 'Эм'),
    ('Меня зовут На', 'На'), ('Зови меня На', 'На'), ('Моё имя Бо', 'Бо'),
    ('Рома Синтетический', 'Рома'),
    ('Нет, меня зовут Рома', 'Рома'), ('Меня зовут Рома, мне четыре', 'Рома'),
    ('Я Рома, я люблю играть', 'Рома'), ('Меня зовут Рома, и я люблю играть', 'Рома'),
])
def test_direct_names_keep_literal_first_name_without_name_whitelist(text, name):
    assert normalize_exhibition_name(text) == name


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['без', 'На столе лежит игрушка.',
    'Он сказал: меня зовут Рома.', '«Рома»', 'Меня зовут Рома или Саша',
    'Рома и Саша', 'Его имя Рома', 'Сестру зовут Рома'])
async def test_actual_name_slot_does_not_confirm_or_store_non_declaration(text):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        result = await speech(h, 'recognized_pcm', text)
        if text == 'Он сказал: меня зовут Рома.':
            assert result['reason'] == 'speech_addressed_elsewhere'
            assert h.state.mode == 'exhibition_name_capture' and h.state.active_audio_id is None
        else:
            assert result['reason'] == 'exhibition_name_unrecognized'
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and not h.state.dialogue_memory.bounded_turns
        assert not any(part.startswith('Я верно услышал:') for part in h.render.texts)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,name', [('Меня зовут Рома', 'Рома'), ('Ару', 'Ару')])
async def test_actual_slot_keeps_clear_self_name_and_unknown_literal_name(text, name):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        result = await speech(h, 'recognized_pcm', text)
        assert result['reason'] == 'exhibition_age_question_started'
        assert h.state.display_name == name and h.state.pending_name is None
        assert h.state.dialogue_memory.bounded_turns == [{'kind': 'name', 'value': name}]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['rendering', 'ready'])
@pytest.mark.parametrize('button', range(1, 8))
async def test_any_fresh_button_skips_pending_confirmation_without_answering_age(phase, button):
    h = ChildHarness()
    try:
        await h.name(); await h.complete()
        await speech(h, 'recognized_pcm', 'Кажется, Рома')
        old = dict(h.app._active_audio[h.sid])
        if phase == 'ready':
            await h.complete()
        result = await h.button(button)
        assert result['reason'] == 'exhibition_name_skipped_to_age'
        assert h.state.mode == 'exhibition_age_prompt' and h.state.age_years is None
        assert h.state.pending_name is None and h.state.display_name is None
        assert not h.state.dialogue_memory.bounded_turns
        await h.button(button)
        assert h.state.age_years is None
        for kind in ['ButtonHeld', 'ButtonLongHeld']:
            await h.send(kind, {'button_id': button, 'duration_ms': 1200})
            assert h.state.age_years is None
        await h.send('AudioCompleted', {**old, 'response_id': 'NAME_CONFIRMATION'})
        assert h.state.active_audio_id == 'PHRASE_108' and h.state.age_years is None
        await h.release(button)
        assert (await h.button(button))['reason'] == 'exhibition_age_selected'
        assert h.state.age_years == button
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['rendering', 'ready'])
async def test_actual_stand_advertises_all_skip_buttons_during_confirmation(phase):
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    h = ChildHarness()
    stand = HardwareIntegrationStand(Settings(profile='mock'), background_scheduler=False)
    original = stand.application
    try:
        await h.name(); await h.complete()
        await speech(h, 'recognized_pcm', 'Кажется, Рома')
        if phase == 'ready':
            await h.complete()
        stand.application, stand.active_session_id = h.app, h.sid
        assert stand._enabled_buttons(h.app.sessions.get(h.sid)) == list(range(1, 8))
    finally:
        stand.application = original
        await h.close(); await stand.aclose()
