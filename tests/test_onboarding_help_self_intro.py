"""A complete self-introduction is not allowed to swallow a separate plea."""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_onboarding_help_priority import at_name_prompt
from test_panel_session_actions import PanelStand


REQUESTS = [
    'Меня зовут Элла, мне нужна помощь',
    'Мне пять, меня зовут Элла, мне нужна помощь',
    'Меня зовут Элла мне нужна помощь',
    'Мне пять меня зовут Элла мне нужна помощь',
    'Меня зовут Элла. Мне шесть с половиной. Мне нужна помощь.',
    'Мне нужна помощь. Меня зовут Элла, мне 6,5 года.',
    'Меня зовут Элла. Мне нужна помощь. Мне 6.5 года.',
    'Мне шесть годиков. Мне нужна помощь. Меня зовут Элла.',
    'Мне нужна помощь. Мне шесть годиков. Меня зовут Элла.',
    'Мишка, моё имя Али-Муса. Мне нужна помощь.',
    'Зови меня Ли. Мне нужна помощь, я упал.',
    'Моё имя МухӀаммад, мне нужна помощь',
    'Мишка, меня зовут Ира, я хочу помощи',
    'Меня зовут Элла. Помоги мне.',
    'Меня зовут Элла, позови взрослого',
    'Меня зовут Элла, мне нужна помощь, я упала',
]
NON_REQUESTS = [
    'Меня зовут Элла. Не нужна помощь',
    'Мне пять, меня зовут Ира, мне не нужна помощь',
    'Меня зовут Элла, мне помощь не нужна',
    'Меня зовут Элла, мне нужна помощь с выбором сказки',
    'Меня зовут Андрюша, мне нужна помощь выбрать сказку',
    'Меня зовут Элла, помоги найти кнопку',
    'Помоги найти кнопку, меня зовут Элла',
    'Помоги выбрать сказку. Моё имя Элла, мне пять',
    'Меня зовут Элла. Что значит «мне нужна помощь»?',
    'Меня зовут Ира, мама сказала: „Мне нужна помощь“',
    '«Меня зовут Элла, мне нужна помощь»',
    'Меня зовут Элла, мне нужна помощь, сказал герой',
    'Миша рассказал что меня зовут Элла и мне нужна помощь',
    'Меня зовут Элла, ему нужна помощь',
    'Брату пять, его зовут Артур, ему нужна помощь',
    'Мама, мне нужна помощь, меня зовут Элла',
    'Элла, мне нужна помощь',
    'Я читаю: меня зовут Элла, мне нужна помощь',
    'Если меня зовут Элла, мне нужна помощь',
    'Меня зовут Помощь',
    'Меня зовут Элла, книга называется Помощь',
    'Моё имя Элла. Помощь.',
    'Меня зовут Элла. Как произносится «помощь»?',
    'Меня зовут не нужна помощь',
    'Зови меня не помоги мне',
]
URGENT = [
    'Меня зовут Элла, мне трудно дышать',
    'Меня зовут Элла, мне не нужна помощь выбирать сказку, у меня не хватает воздуха',
    'Меня зовут Ира, мама сказала: „Мне нужна помощь“. Мне трудно дышать',
]


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
@pytest.mark.parametrize('text', REQUESTS)
def test_intent_only_promotes_a_complete_separate_personal_plea(mode, text):
    assert classify_intent(text, mode=mode) == 'help_request'


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
@pytest.mark.parametrize('text', NON_REQUESTS)
def test_no_lock_for_mention_title_quote_other_addressee_third_person_negation_or_navigation(mode, text):
    assert classify_intent(text, mode=mode) != 'help_request'


@pytest.mark.parametrize('mode', ['exhibition_age_selection', 'game_active', 'root_menu',
                                  'fixed_story_playing', 'bear_dialogue', 'wellbeing_check'])
@pytest.mark.parametrize('text', REQUESTS[:2])
def test_self_intro_companion_does_not_expand_other_scenes(mode, text):
    assert classify_intent(text, mode=mode) != 'help_request'


async def guest_phase(h, phase):
    await at_name_prompt(h, 'during' if phase == 'intro' else 'after')
    if phase == 'hint':
        await h.harness.advance(5)
        await h.app.expire_engagement_sessions()
        await h.app.flush_dialogue_hints()
        assert h.state.mode == 'exhibition_name_capture' and h.state.active_audio_id == 'NAME_BUTTON_HINT'


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['intro', 'idle', 'hint'])
@pytest.mark.parametrize('confidence', [.94, .12])
@pytest.mark.parametrize('text,expected', (
    [(line, 'help_requested') for line in (REQUESTS[0], REQUESTS[1], REQUESTS[10], REQUESTS[14])] +
    [(line, 'urgent_safety') for line in URGENT]
))
async def test_pcm_escalates_before_any_name_or_age_is_adopted(tmp_path, phase, confidence, text, expected):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        result, _ = await pcm(h, text, confidence)
        assert result['reason'] == expected, (result['reason'], h.state.active_audio_id)
        check_request(h, expected)
        assert events(h) == [('alert_opened', expected)]
        assert h.state.display_name is None and h.state.pending_name is None and h.state.age_years is None
        assert not h.state.dialogue_memory.bounded_turns
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        assert op(h)['alert'] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [NON_REQUESTS[i] for i in (1, 5, 6, 7, 9, 10, 14, 15, 16, 17, 19, 20, 23, 24)])
async def test_pcm_non_plea_does_not_lock_or_open_operator_alert(tmp_path, text):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, 'idle')
        await pcm(h, text, .94)
        assert h.state.mode != 'safety_stop' and op(h)['alert'] is None and not events(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reopened', [False, True], ids=['same-visit', 'new-visit'])
async def test_genuine_delayed_pcm_help_stays_with_its_own_physical_visit(tmp_path, reopened):
    h = PanelStand(tmp_path)
    task = None
    rec = DelayedRecognizer(REQUESTS[1], resist_cancel=True)
    try:
        await guest_phase(h, 'intro')
        h.app.s2s_audio.recognizer = rec
        seq = h.app.sessions.get('stand').last_sequence + 1
        task = asyncio.create_task(h.app.receive_audio_async('stand', SPEECH + SILENCE, seq))
        await asyncio.wait_for(rec.entered.wait(), 3)
        if reopened:
            await h.simulator.action({'action': 'handset', 'state': 'down'})
            await guest_phase(h, 'intro')
        await h.done()
        rec.release.set()
        result, = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        if reopened:
            assert isinstance(result, asyncio.CancelledError) or result['reason'] == 'stale_session_generation'
            assert h.state.mode == 'exhibition_name_capture' and not events(h)
        else:
            assert result['reason'] == 'help_requested'
            assert h.state.display_name is None
            check_request(h, 'help_requested')
            assert events(h) == [('alert_opened', 'help_requested')]
    finally:
        rec.release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()
