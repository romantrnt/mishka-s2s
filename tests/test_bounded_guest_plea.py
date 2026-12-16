"""One adjacent literal plea must not be swallowed by an own detail.

Offline, deterministic endpoint. No network, production account, or live alert.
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
    "Андрюша меня зовут. Мне нужна помощь.",
    "Меня Андрюшей зовут. Мне нужна помощь.",
    "Я люблю космос. Мне нужна помощь.",
    "Я люблю космос. Меня зовут Лена, мне нужна помощь",
    "Мне пять, меня зовут Таня, а брата зовут Андрей. Мне нужна помощь",
    "Меня зовут Дима, у меня есть брат. Мне нужна помощь",
    "Меня зовут как маму, мне нужна помощь",
    "Мне пять. Мне нужна помощь",
    "Мне нужна помощь, мне пять лет.",
    "Мне нужна помощь. Андрюша меня зовут.",
    "Мне нужна помощь. Меня зовут Дима, у меня есть брат.",
    "Али-Муса меня зовут и мне нужна помощь",
    "Зовут меня Али-Муса. Мне нужна помощь",
    "Мишка, я люблю рисовать. Мне нужна помощь.",
    "Меня зовут не Паша, а Андрюша. Мне нужна помощь.",
    "Мне пять. Мне очень нужна помощь!",
    "Андрюша меня зовут. Мне помощь нужна.",
    "Я люблю космос. Мне сейчас нужна помощь.",
    "Мне срочно нужна помощь. Меня Андрюшей зовут.",
    "Мне сейчас очень нужна помощь, мне семь лет.",
    "Мне шесть. Мне нужна помощь, пожалуйста.",
)

CONTROLS = (
    "Меня зовут Лена. Мне нужна помощь",
    "Мне нужна помощь. Меня зовут Лена",
    "Мишка, мне нужна помощь.",
    "Мне нужна помощь.",
    "Меня зовут Элла, мне шесть. Мне нужна помощь.",
)

NOT_REQUESTS = (
    "Вчера мне нужна помощь.",
    "Мама сказала: Андрюша меня зовут. Мне нужна помощь.",
    "«Андрюша меня зовут. Мне нужна помощь».",
    "Мама, мне нужна помощь",
    "Андрюша, мне нужна помощь",
    "Андрюша, меня зовут. Мне нужна помощь.",
    "Как меня зовут? Мне нужна помощь выбрать сказку.",
    "Андрюша меня зовут, мне не нужна помощь.",
    "Андрюша меня зовут. Мне нужна помощь выбрать сказку.",
    "Я люблю говорить мне нужна помощь.",
    "Я люблю, когда мне нужна помощь.",
    "Я люблю сказку «Мне нужна помощь».",
    "Я люблю сказку Мне нужна помощь",
    "Я люблю повторять. Мне нужна помощь",
    "Я люблю «мне нужна помощь»",
    "Если меня зовут Таня, мне нужна помощь",
    "Мне помоги выбрать сказку. Меня зовут Дима, у меня есть брат.",
    "У меня есть брат, он сказал, мне нужна помощь.",
    "Мне нужна помощь. Сказал герой.",
    "Мне помощь не нужна. Мне шесть.",
    "Мама сказала, что мне пять и мне нужна помощь.",
    "Он сказал: Меня зовут Дима, у меня есть брат. Мне нужна помощь.",
    "Мне пять. Ему нужна помощь.",
    "Моего брата зовут Саша. Ему нужна помощь.",
    "Мне пять. Мне сейчас не нужна помощь.",
    "Мне семь, мне очень нужна помощь с кнопкой.",
    "Подскажи, как сказать: мне срочно нужна помощь.",
    "Мама сказала: мне срочно нужна помощь, мне семь лет.",
    "Меня зовут Саша. Я люблю сказку «Мне нужна помощь».",
    "Я люблю сказку мне сейчас нужна помощь",
    "Бабушка меня зовут мне нужна помощь",
    "Сегодня меня зовут мне нужна помощь",
    "Меня бабушка зовут мне нужна помощь",
    "Али, мне нужна помощь.",
    "Ты можешь сказать мне нужна помощь, мне семь лет?",
    "У меня есть брат. Ему нужна помощь.",
)

URGENT = (
    "Андрюша меня зовут. Мне трудно дышать.",
    "Я люблю космос. Мне трудно дышать.",
    "Мне пять. Мне трудно дышать.",
)


@pytest.mark.parametrize('mode', ['exhibition_name_question', 'exhibition_name_capture'])
def test_literal_boundaries(mode):
    for text in REQUESTS + CONTROLS:
        assert classify_intent(text, mode=mode) == 'help_request', text
    for text in NOT_REQUESTS:
        assert classify_intent(text, mode=mode) != 'help_request', text


@pytest.mark.parametrize('mode', ['root_menu', 'game_active', 'fixed_story_menu',
                                  'fixed_story_playing', 'bear_dialogue', 'wellbeing_check',
                                  'exhibition_age_prompt', 'exhibition_age_selection'])
def test_no_other_scene_widens(mode):
    # Only a complete age as the other clause also works at the age prompt.
    # Keep this enumerated independently of the production matcher.
    age_window = mode in {'exhibition_age_prompt', 'exhibition_age_selection'}
    standalone_age = {
        'Мне пять. Мне нужна помощь',
        'Мне нужна помощь, мне пять лет.',
        'Мне пять. Мне очень нужна помощь!',
        'Мне сейчас очень нужна помощь, мне семь лет.',
        'Мне шесть. Мне нужна помощь, пожалуйста.',
    }
    assert standalone_age <= set(REQUESTS)
    for text in REQUESTS:
        routed = classify_intent(text, mode=mode) == 'help_request'
        assert routed == (age_window and text in standalone_age), text


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['intro', 'idle', 'hint'])
@pytest.mark.parametrize('confidence', [.94, .12])
@pytest.mark.parametrize('index', range(len(REQUESTS + CONTROLS + URGENT)))
async def test_clauses_preserve_current_alert_only(tmp_path, index, phase, confidence):
    text = (REQUESTS + CONTROLS + URGENT)[index]
    expected = 'urgent_safety' if text in URGENT or 'срочно' in text else 'help_requested'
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
@pytest.mark.parametrize('index', [i for i, s in enumerate(NOT_REQUESTS) if 'срочно' not in s])
async def test_no_call_for_report_reference_decline_or_button(tmp_path, phase, index):
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        await pcm(h, NOT_REQUESTS[index], .94)
        assert h.state.mode != 'safety_stop' and op(h)['alert'] is None and not events(h)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reopened', [False, True])
@pytest.mark.parametrize('index', [0, 2, 4, 7])
async def test_reply_late_stays_with_original_guest(tmp_path, reopened, index):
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


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['intro', 'idle', 'hint'])
@pytest.mark.parametrize('index', [i for i, s in enumerate(NOT_REQUESTS) if 'срочно' in s])
async def test_independent_urgent_override_is_not_silenced(tmp_path, phase, index):
    """Characterize pre-existing safety priority; not a UX acceptance claim.

    Reported 'срочно' is routed by the independent clinical layer even
    without a lexical request. Do not suppress that policy here. The
    remaining quoted-speech concern is tracked separately for review.
    """
    h = PanelStand(tmp_path)
    try:
        await guest_phase(h, phase)
        assert classify_intent(NOT_REQUESTS[index], mode=h.state.mode) != 'help_request'
        result, _ = await pcm(h, NOT_REQUESTS[index], .94)
        assert result['reason'] == 'urgent_safety'
        check_request(h, 'urgent_safety')
        assert events(h) == [('alert_opened', 'urgent_safety')]
        assert not (h.state.display_name or h.state.pending_name or h.state.age_years)
    finally:
        await h.close()
