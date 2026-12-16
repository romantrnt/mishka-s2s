"""Literal help beside a farewell: real PCM ingress and synthetic operator episodes."""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_panel_session_actions import PanelStand
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_home_mixed_help_request import start, check_request, events, op
from test_home_mixed_help_confidence import pcm, outcome

PAIRS = [
    'Мишка, пока. Мне нужна помощь.',
    'Мне нужна помощь, Мишка, пока',
]
VARIANTS = PAIRS + [
    'Пока! Мне нужна помощь',
    'Мне нужна помощь. Пока!',
    'Мишка пока мне нужна помощь',
    'Мне нужна помощь Мишка пока',
    'Пока; Мишка, мне нужна помощь!',
    'Мишка, пока, и мне нужна помощь',
]
CONTROLS = [
    'Мишка, пока.', 'Давай отдохнём', 'Расскажи сказку',
    'Мишка, пока. Мне не нужна помощь.',
    'Мне помощь не нужна. Мишка, пока.',
    '«Мишка, пока. Мне нужна помощь.»',
    'Мишка, пока. «Мне нужна помощь».',
    '"Мишка, пока. Мне нужна помощь"',
    'Герой сказал: Мишка, пока. Мне нужна помощь.',
    'Мишка, пока. Мне нужна помощь, сказал герой.',
    'Мишка, пока. Он сказал: мне нужна помощь.',
    'Если мне нужна помощь, Мишка, пока.',
    'Мишка, пока. Мне нужна помощь с выбором сказки.',
    'Что значит: Мишка, пока. Мне нужна помощь?',
    'Мама, пока. Мне нужна помощь.',
    'Не говори: Мишка, пока. Мне нужна помощь.',
    'Мишка, пока. Вчера мне нужна помощь была.',
    'Не надо говорить мне нужна помощь, Мишка, пока.',
]


async def dialogue(h, card):
    await start(h, card)
    await h.key(6)
    for _ in range(6):
        if 'stand' not in h.app._active_audio:
            break
        await h.done()
    assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id is None
    await h.harness.advance(1)


@pytest.mark.parametrize('mode', ['bear_dialogue', 'root_menu', 'menu_ready', 'game_active', 'fixed_story_playing'])
@pytest.mark.parametrize('text', VARIANTS)
def test_only_existing_literal_request_gets_priority(mode, text):
    assert classify_intent(text, mode=mode) == 'help_request'


@pytest.mark.parametrize('mode', ['bear_dialogue', 'menu_ready', 'game_active'])
@pytest.mark.parametrize('text', CONTROLS)
def test_quote_denial_report_and_other_addressee_do_not_grant_help(mode, text):
    assert classify_intent(text, mode=mode) != 'help_request'


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True], ids=['guest', 'card'])
@pytest.mark.parametrize('level', [.1, .249999, .25, .250001, .99])
@pytest.mark.parametrize('text', PAIRS)
async def test_same_confidence_contract_and_one_real_operator_episode(tmp_path, card, level, text):
    h = PanelStand(tmp_path, identity=card)
    try:
        await dialogue(h, card)
        threshold = h.app.s2s_audio.config.stt_confidence_threshold
        first, _ = await pcm(h, 'Мне нужна помощь', level)
        literal = outcome(h, first)
        assert literal['reason'] == 'help_requested'
        first_cursor = check_request(h, 'help_requested')
        old_scope = h.scope()
        await h.control('end')
        await dialogue(h, card)
        assert h.scope()['epoch'] != old_scope['epoch']
        assert op(h)['alert'] is None
        result, sequence = await pcm(h, text, level)
        assert outcome(h, result) == literal
        assert h.state.active_audio_id == 'PHRASE_091'
        cursor = check_request(h, 'help_requested')
        assert cursor != first_cursor
        assert h.app.s2s_audio.config.stt_confidence_threshold == threshold
        before = events(h)
        assert before == [('alert_opened', 'help_requested'), ('alert_ended', 'help_requested'),
                          ('alert_opened', 'help_requested')]
        await h.app.receive_audio_async('stand', SPEECH + SILENCE, sequence)
        await pcm(h, text, level)
        assert events(h) == before
        assert check_request(h, 'help_requested') == cursor
        assert not op(h)['alert']['adult_acknowledged']
        assert not op(h)['alert']['delivery_confirmed']
        await h.control('end')
        await dialogue(h, card)
        assert op(h)['alert'] is None
        assert len([e for e in events(h) if e[0] == 'alert_opened']) == 2
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('card', [False, True], ids=['guest', 'card'])
@pytest.mark.parametrize('text', PAIRS)
async def test_late_old_asr_cannot_call_for_a_new_visit(tmp_path, card, text):
    h = PanelStand(tmp_path, identity=card)
    task = None
    rec = DelayedRecognizer(text, outcome='untrusted', resist_cancel=True)
    try:
        await dialogue(h, card)
        initial = h.scope()
        h.app.s2s_audio.recognizer = rec
        sequence = h.app.sessions.get('stand').last_sequence + 1
        task = asyncio.create_task(h.app.receive_audio_async('stand', SPEECH + SILENCE, sequence))
        await asyncio.wait_for(rec.entered.wait(), 3)
        await h.simulator.action({'action': 'handset', 'state': 'down'})
        await dialogue(h, card)
        assert h.scope()['epoch'] != initial['epoch']
        if card:
            assert h.scope()['context_generation'] != initial['context_generation']
        rec.release.set()
        old, = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        assert isinstance(old, asyncio.CancelledError) or old['reason'] == 'stale_session_generation'
        assert events(h) == [] and op(h)['alert'] is None
        assert h.state.mode == 'bear_dialogue'
        result, _ = await pcm(h, text, .1)
        assert result['reason'] == 'help_requested'
        check_request(h, 'help_requested')
        assert events(h) == [('alert_opened', 'help_requested')]
    finally:
        rec.release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()
