"""A detail cannot transfer the next utterance to a different question."""
import pytest

from test_guest_name_queued_safety import case


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["question", "hint", "idle"])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("first", ["Пять лет", "Я очень люблю кошек"])
@pytest.mark.parametrize("second,expected", [
    ("Меня зовут Полина", "Полина"), ("Мне нужна помощь", "help_requested"),
    ("Мне трудно дышать", "urgent_safety"), ("Семь лет", None),
])
async def test_queued_after_non_intro(phase, direct, first, second, expected):
    state, decoded, classes, drops = await case(phase, first, second, direct=direct)
    assert len(decoded) == 2 and classes == [first, second] and not drops
    assert state[4] is None  # No age was asked yet.
    if expected == "Полина":
        assert state == ["exhibition_age_prompt", "exhibition_age_question_started",
                         "PHRASE_108", "Полина", None, None, "none", None]
    elif expected:
        assert state == ["safety_stop", expected, "PHRASE_091", None, None, expected,
                         "urgent" if expected == "urgent_safety" else "concern", None]
    else:
        assert state[0] in {"exhibition_name_question", "exhibition_name_capture"}
        assert state[3:] == [None, None, None, "none", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["question", "hint", "idle"])
@pytest.mark.parametrize("when", ["queue", "asr"])
@pytest.mark.parametrize("action", ["button", "hangup", "epoch", "profile", "disconnect"])
async def test_handoff_does_not_inherit_detail_or_late_reply(phase, when, action):
    first = "Пять лет"
    state, _, classes, _ = await case(phase, first, "Меня зовут Полина", control=when + "-" + action)
    assert classes == [first]
    if action == "hangup":
        assert state is None
    else:
        assert state[3:] == [None, None, None, "none", None]
        if action == "button":
            assert state[:3] == ["exhibition_age_prompt", "exhibition_name_skipped_to_age", "PHRASE_108"]
        if action == "disconnect":
            assert state[:3] == ["safety_stop", "hardware_disconnected", None]
