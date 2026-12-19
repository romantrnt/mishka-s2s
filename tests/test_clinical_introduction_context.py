"""Synthetic recognized PCM, with real onboarding, ownership and safety routing."""
import json

import pytest

from test_child_button_access import ChildHarness
from test_guest_self_introduction import check_state, name_capture
from test_name_initial_quiet import bind
from test_onboarding_voice_slots import age_entry, speech
from test_spontaneous_guest_name import post_aec_reply

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize('text,name', [
    ('Из садика пришёл… играю в Майнкрафт… меня зовут Лёша…', 'Лёша'),
    ('Я из садика пришёл играю в Майнкрафт меня зовут Лёша', 'Лёша'),
    ('Пришла из школы, играю в шахматы, а меня зовут Саша.', 'Саша'),
    ('Из школы пришла, рисую роботов, а меня зовут Катя', 'Катя'),
    ('Андрюша', 'Андрюша'),
    ('Андрюша Андрюша', 'Андрюша'),
    ('Меня зовут Ли Синтетический', 'Ли'),
    ('Мою сестру зовут Аня, а меня зовут Андрюша', 'Андрюша'),
    ('Меня зовут Лена, ой, то есть Алина', 'Алина'),
    ('Меня зовут Саша нет то есть Лёша', 'Лёша'),
    ('Меня зовут Лена, ой, то есть Алина, мне пять', 'Алина'),
    ('Меня зовут Саша, ой, то есть', None),
    ('Меня зовут Саша, ой, то есть у меня пять кукол', None),
    ('Меня зовут Лена, ой, то есть Петя в игре', None),
    ('Из садика пришёл, играю в Майнкрафт, там меня зовут Лёша', None),
    ('Пришла из школы, играю в доктора, меня зовут Саша', None),
    ('Пришла из школы, рисую надпись меня зовут Катя', None),
    ('Мама пришла из школы, рисую роботов, меня зовут Катя', None),
    ('Я из школы пришла, играю в шахматы, меня зовут Катя или Даша', None),
    ('Из школы пришёл, играю в футбол, меня зовут Лёша, мне трудно дышать', '!urgent'),
])
async def test_recognized_name_after_a_complete_activity(text, name):
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        check_state(h, name)


@pytest.mark.parametrize('text,first,last', [
    ('Меня зовут Андрей Иванов', 'Андрей', 'Иванов'),
    ('Меня зовут Иванов Андрей', 'Андрей', 'Иванов'),
    ('Меня зовут Соколова Аня', 'Аня', 'Соколова'),
])
async def test_volunteered_surname_does_not_follow_the_first_name(text, first, last):
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        check_state(h, first)
        assert last not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        assert last not in h.app._canonical_audio_context(h.sid).system_prompt
        await h.send('HandsetPlaced')
        await h.name(hint=False)
        assert first not in json.dumps(h.state.snapshot(), ensure_ascii=False)
        assert not h.state.display_name and not h.state.dialogue_memory.bounded_turns


@pytest.mark.parametrize('text,expected', [
    ('Брату семь лет, а мне пять', 5),
    ('Сестре восемь, а мне шесть лет', 6),
    ('Мне пять лет. А брату 12.', 5),
    ('У меня три игрушки, а мне пять', None),
    ('Мне шесть лет, а сестре четыре', 6),
    ('У меня 6 машинок, а мне 5 лет', 5),
    ('У меня два брата мне пять лет', 5),
    ('Мне шесть лет, у меня два кота', 6),
    ('Мне пять ой нет шесть', 6),
    ('Мне пять, ой, точнее, четыре года', 4),
    ('Сестре три, а брату шесть', None),
    ('Мне пять лет, а мне шесть', None),
    ('Брату шесть, а мне пять или четыре', None),
    ('Мне пять лет, а сестре скоро шесть', None),
    ('У меня три игрушки, а мне пять машинок', None),
    ('Брату шесть, а мне, кажется, пять лет', None),
    ('Брату шесть, а мне будет пять лет', None),
    ('Мне шесть, нет, это брату', None),
    ('Мне пять или шесть, ой, точнее, шесть', None),
    ('Брат сказал мне пять лет', None),
    ('Брату шесть, а мне не пять лет', None),
])
async def test_only_the_current_visitors_age_is_an_answer(text, expected):
    h = ChildHarness()
    try:
        await age_entry(h)
        result = await speech(h, 'recognized_pcm', text)
        assert h.state.reported_age == h.state.age_years == expected
        if expected is None:
            assert h.state.mode == 'exhibition_age_selection'
            if text.startswith('Брат сказал'):
                assert result['reason'] == 'speech_addressed_elsewhere'
            else:
                assert result['reason'] in {'exhibition_age_clarification_started', 'exhibition_age_unrecognized'}
        else:
            assert result['reason'] == 'exhibition_age_selected'
    finally:
        await h.close()
