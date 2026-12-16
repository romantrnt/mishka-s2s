"""The optional name answer never masks a separate, explicit plea for help."""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_panel_session_actions import PanelStand
from test_home_mixed_help_request import check_request, events, op
from test_home_mixed_help_confidence import pcm


PAIRS = [
    'Дальше! Мне нужна помощь!',
    'Мишка, мне нужна помощь. Можно без имени?',
    'Без имени! Помоги!',
    'Можно без имени? Мне нужна помощь!',
    'Мне нужна помощь дальше',
    'Мишка давай дальше мне нужна помощь',
    'Без имени, и мне нужна помощь',
    'Мне нужна помощь, и давай без имени',
    'Я не хочу называть имя. Мишка, мне срочно нужна помощь.',
    'Имя не скажу. Пожалуйста, мне нужна помощь.',
    'Можно без имени, пожалуйста. Мне нужна помощь.',
    'Нет, без имени. Мне нужна помощь.',
    'Дальше, помоги мне, пожалуйста.',
    'Помоги. Можно дальше?',
    'Можно без имени? Мне нужна помощь, я упал',
    'Мне нужна помощь, я упала. Можно без имени?',
    'Дальше. Мишка, мне нужна помощь, у меня болит рука',
    'Без имени. Мне плохо, я хочу помощи',

]
NOT_CALLS = [
    'Дальше', 'Можно без имени?', 'Мишка, без имени',
    'Дальше. Мне не нужна помощь',
    'Мне помощь не нужна. Можно без имени?',
    'Мне не нужна помощь без имени',
    'Дальше. Мне нужна помощь с игрой',
    'Мне нужна помощь с выбором сказки. Можно без имени?',
    'Можно без имени? Помоги выбрать сказку',
    'Мишка, помоги выбрать сказку',
    '«Дальше! Мне нужна помощь!»',
    'Без имени. «Мне нужна помощь»',
    'Герой сказал: дальше, мне нужна помощь',
    'Дальше. Он сказал: мне нужна помощь',
    'Дальше. Мне нужна помощь, сказал герой',
    'Мама, дальше. Мне нужна помощь',
    'Если мне нужна помощь, можно без имени?',
    'Дальше. Скажи: мне нужна помощь',
    'Помоги выбрать сказку. Можно без имени?',
    'Помоги найти кнопку. Дальше!',
    'Без имени. Помощь', 'Можно без имени? Э, помощь',
    'Я упал. Мне не нужна помощь. Дальше',
    'Дальше. Сказал: мне нужна помощь, я упал',
]


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
@pytest.mark.parametrize('text', PAIRS + ['Мне нужна помощь', 'Позови взрослого', 'Без имени, позови взрослого'])
def test_two_complete_name_slot_clauses(mode, text):
    assert classify_intent(text, mode=mode) == 'help_request'


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
@pytest.mark.parametrize('text', NOT_CALLS)
def test_name_skip_navigation_quote_report_denial_and_other_addressee_are_not_help(mode, text):
    assert classify_intent(text, mode=mode) != 'help_request'


@pytest.mark.parametrize('mode', ['exhibition_age_selection', 'game_active', 'root_menu',
                                  'fixed_story_playing', 'bear_dialogue', 'wellbeing_check'])
@pytest.mark.parametrize('text', PAIRS[:2])
def test_companion_name_choice_does_not_expand_other_scenes(mode, text):
    assert classify_intent(text, mode=mode) != 'help_request'


async def at_name_prompt(h, phase):
    await h.simulator.action({'action': 'handset', 'state': 'up'})
    await h.harness.advance(5)
    assert h.state.mode == 'exhibition_name_question' and h.state.active_audio_id == 'PHRASE_099'
    if phase == 'after':
        await h.done()
        assert h.state.mode == 'exhibition_name_capture' and h.state.active_audio_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['during', 'after'])
@pytest.mark.parametrize('confidence', [.94, .1])
@pytest.mark.parametrize('text,expected', [
    (PAIRS[0], 'help_requested'), (PAIRS[1], 'help_requested'), (PAIRS[2], 'help_requested'),
    ('Мне нужна помощь', 'help_requested'), ('Без имени, позови взрослого', 'help_requested'),
    ('Можно без имени? Мне нужна помощь, я упал', 'help_requested'),
    ('Мне нужна помощь, я упала. Можно без имени?', 'help_requested'),
    ('Без имени. Мне нужна помощь. Мне трудно дышать', 'urgent_safety'),
    ('Помоги найти кнопку. Дальше! Мне трудно дышать', 'urgent_safety'),
])
async def test_pcm_help_preempts_name_without_persisting_or_fake_delivery(tmp_path, phase, confidence, text, expected):
    h = PanelStand(tmp_path)
    try:
        await at_name_prompt(h, phase)
        result, seq = await pcm(h, text, confidence)
        assert result['reason'] == expected, (result['reason'], h.state.active_audio_id)
        cursor = check_request(h, expected)
        assert events(h) == [('alert_opened', expected)]
        assert h.state.display_name is None and h.state.pending_name is None and h.state.age_years is None
        assert not h.state.dialogue_memory.bounded_turns
        await h.app.receive_audio_async('stand', SPEECH + SILENCE, seq)
        assert check_request(h, expected) == cursor
        assert events(h) == [('alert_opened', expected)]
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        assert op(h)['alert'] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [NOT_CALLS[i] for i in (1, 3, 7, 8, 11, 12, 14, 15, 18, 19, 20, 21, 22, 23)])
async def test_pcm_non_help_does_not_lock_or_page_operator(tmp_path, text):
    h = PanelStand(tmp_path)
    try:
        await at_name_prompt(h, 'after')
        await pcm(h, text, .94)
        assert h.state.mode != 'safety_stop'
        assert not events(h) and op(h)['alert'] is None
    finally:
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("reopened", [False, True], ids=["same-handset", "new-handset"])
async def test_delayed_asr_survives_its_prompt_but_does_not_cross_visits(tmp_path, reopened):
    h = PanelStand(tmp_path)
    task = None
    rec = DelayedRecognizer(PAIRS[0], resist_cancel=True)
    try:
        await at_name_prompt(h, 'during')
        h.app.s2s_audio.recognizer = rec
        seq = h.app.sessions.get("stand").last_sequence + 1
        task = asyncio.create_task(h.app.receive_audio_async("stand", SPEECH + SILENCE, seq))
        await asyncio.wait_for(rec.entered.wait(), 3)
        if reopened:
            await h.simulator.action({"action": "handset", "state": "down"})
            await at_name_prompt(h, 'during')
        await h.done()
        rec.release.set()
        result, = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        if reopened:
            assert isinstance(result, asyncio.CancelledError) or result["reason"] == "stale_session_generation"
            assert h.state.mode == "exhibition_name_capture" and not events(h)
        else:
            assert result["reason"] == "help_requested"
            check_request(h, "help_requested")
            assert events(h) == [("alert_opened", "help_requested")]
    finally:
        rec.release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()
