"""A literal call adjacent to a first-person visit or pet detail in the name slot.

Offline PCM and scripted STT; no live listener or real operator.
"""

import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand


REQUESTS = (
    "Я в клинике. Мне нужна помощь.",
    "Мне нужна помощь. Я в клинике.",
    "Я в клинике. Помоги мне!",
    "Я сейчас в поликлинике, мне нужна помощь",
    "Я в кабинете, помоги мне",
    "Я в клинике и меня зовут Василий. Мне нужна помощь.",
    "Мне нужна помощь. Я в клинике и меня зовут Василий.",
    "Я в клинике и меня зовут Василий. Помоги мне.",
    "У меня две собаки и меня зовут Данил. Мне нужна помощь.",
    "Мне нужна помощь. У меня две собаки и меня зовут Данил.",
    "У меня две собаки и меня зовут Данил. Помоги мне.",
    "Мишка, я сейчас в больнице и мне нужна помощь",
    "У меня кот. Мне нужна помощь",
    "У меня есть три кошки, мне нужна помощь",
    "У меня есть две сестры. Мне нужна помощь",
    "Я в клинике, мне пять, меня зовут Ника. Мне нужна помощь.",
    "У меня пять щенков, позови взрослого.",
    "Я в клинике и меня зовут Василий. Позови взрослого.",
)

NOT_REQUESTS = (
    "Я в клинике.",
    "Я в клинике и меня зовут Василий.",
    "Мне не нужна помощь. Я в клинике.",
    "Я в клинике. Мне не нужна помощь.",
    "Я в клинике, помощь мне не нужна.",
    "Я в клинике. Как позвать взрослого?",
    "Я в клинике. Он сказал: мне нужна помощь.",
    "Мама сказала: я в клинике, мне нужна помощь.",
    "«Я в клинике. Мне нужна помощь».",
    "Я в клинике. «Мне нужна помощь».",
    "Я в клинике. Мне нужна помощь с кнопкой.",
    "В сказке написано, я в клинике, мне нужна помощь.",
    "Оля, я в клинике. Мне нужна помощь.",
    "Вчера я был в клинике. Мне нужна помощь.",
    "Я в клинике. Ему нужна помощь.",
    "Я в клинике и меня зовут Василий. Как позвать взрослого?",
    "Я в клинике, меня зовут Василий. Как сказать, что мне нужна помощь?",
    "У меня две собаки и меня зовут Данил. Как позвать взрослого?",
    "У меня две собаки и меня зовут Данил. Мне не нужна помощь.",
    "У меня две собаки. Им нужна помощь.",
    "У меня две собаки. Мне нужна помощь выбрать сказку.",
    "Я люблю песню «Мне нужна помощь».",
    "Я в клинике, меня зовут Элла, а меня зовут Оля. Мне нужна помощь.",
    "Я в клинике, я читаю книгу, мне нужна помощь.",
    "Мы в клинике. Ему нужна помощь.",
    "Я в клинике. Мне нужна помощь? Какую кнопку нажать?",
    "Я в клинике и меня зовут Али, но мне не нужна помощь",
    "Я в клинике. Помоги найти кнопку.",
    "Я в клинике. Помоги выбрать сказку.",
    "Подскажи, как сказать: я в клинике и мне нужна помощь.",
)

URGENT = (
    "Я в клинике, мне трудно дышать.",
    "У меня две собаки и меня зовут Данил. Мне трудно дышать.",
)


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
def test_visit_and_pet_context_only(mode):
    for text in REQUESTS:
        assert classify_intent(text, mode=mode) == 'help_request', text
    for text in NOT_REQUESTS:
        assert classify_intent(text, mode=mode) != 'help_request', text


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['intro', 'idle', 'hint'])
@pytest.mark.parametrize('confidence', [.94, .12])
@pytest.mark.parametrize('index', range(len(REQUESTS + URGENT)))
async def test_whole_intro_and_plea_deliver_one_alert(tmp_path, index, phase, confidence):
    text = (REQUESTS + URGENT)[index]
    expected = 'urgent_safety' if text in URGENT else 'help_requested'
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        result, _ = await pcm(h, text, confidence)
        assert result['reason'] == expected
        check_request(h, expected)
        assert events(h) == [('alert_opened', expected)]
        assert not (h.state.display_name or h.state.pending_name or h.state.age_years)
        assert not h.state.dialogue_memory.bounded_turns
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        assert op(h)['alert'] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['intro', 'idle', 'hint'])
@pytest.mark.parametrize('index', range(len(NOT_REQUESTS)))
async def test_no_visitor_alert_for_titles_or_references(tmp_path, phase, index):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        await pcm(h, NOT_REQUESTS[index], .94)
        assert h.state.mode != 'safety_stop' and op(h)['alert'] is None and not events(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reopened', [False, True])
@pytest.mark.parametrize('index', [0, 2, 6, 8])
async def test_visit_plea_waits_only_in_the_original_episode(tmp_path, reopened, index):
    h = PanelStand(tmp_path)
    task = None
    rec = DelayedRecognizer(REQUESTS[index], resist_cancel=True)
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
