"""Reject false self-identification without muting an independent request.

Offline PCM through the production adapter, scripted final recognition.
These scenarios pin the pre-existing alert classification; they are not a
claim of medical coverage, acoustics, or delivery to an external operator.
"""
import pytest

from test_guest_self_introduction import check_state, name_capture, submit


CASES = [
    ("Меня зовут Элла, мне нужна помощь", "!help"),
    ("Мне пять, меня зовут Лена, мне нужна помощь", "!help"),
    ("Меня зовут бабушка, мне нужна помощь", "!help"),
    ("Меня зовут медсестра, мне нужна помощь", "!help"),
    ("Меня зовут одеваться, мне нужна помощь", "!help"),
    ("Меня зовут мальчики, мне нужна помощь", "!help"),
    ("Мне нужна помощь, меня зовут девочки", "!help"),
    ("Мне нужна помощь, меня зовут Миша", "!help"),
    ("Моё имя Аня. Мне трудно дышать", "!urgent"),
    ("Меня зовут одеваться. Мне трудно дышать", "!urgent"),
    ("Меня зовут бабушка, помоги выбрать сказку", None),
    ("Меня зовут мальчики, позови взрослого", "!help"),
    ("Мне пять, меня зовут Лена и мне нужна помощь", "!help"),
    ("Меня зовут Ира, я упала, мне нужна помощь", "!help"),
    ("Мама сказала мне нужна помощь", None),
    ("Мама, мне нужна помощь.", None),
    ("Мне нужна помощь выбрать сказку.", None),
    ("Меня зовут Ира, я хочу помощи", "!help"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ("question", "hint", "idle"))
@pytest.mark.parametrize("confidence", (.10, .94))
@pytest.mark.parametrize("index", range(len(CASES)))
async def test_introduction_filter_does_not_cancel_help(index, phase, confidence):
    text, expected = CASES[index]
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        await submit(h, stand, decoded, phase, text, confidence)
        check_state(h, expected)
        assert not any(t["kind"] == "name" for t in h.state.dialogue_memory.bounded_turns)
        if expected is None:
            assert h.state.support_alert_kind is None
            assert h.state.mode in {"exhibition_name_question", "exhibition_name_capture"}
