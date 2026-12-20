"""Accepted speech at the menu, visitor change and operator event counts, offline."""
import json

import pytest

from test_home_mixed_help_request import events, op
from test_live_input_safety_regression import wire_gate
from test_opening_subject_boundaries import drain, prepare
from test_public_chat_continuity import pcm


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
@pytest.mark.parametrize("entry", [1, 2])
@pytest.mark.parametrize("in_list", [True, False])
@pytest.mark.parametrize("text, expected, notice, reply", [
    ("Мне больно", "ambiguous_pain_clarify", "ambiguous_distress", "PAIN_CLARIFY"),
    ("Мне страшно", "ambiguous_fear_clarify", "ambiguous_distress", "FEAR_CLARIFY"),
    ("Меня обижают", "concern_dialogue_empathy", "child_complaint", "PHRASE_091"),
])
async def test_clarification_notice_and_follow_up_across_menu_audio(
        tmp_path, monkeypatch, entry, in_list, text, expected, notice, reply, card):
    h, sent = await prepare(tmp_path, monkeypatch, card)
    try:
        h.app.canonical_runtime.stories.stories["fixed_neznayka_v1"]["display_title"] = "Лесная сказка"
        await h.key(entry)
        while h.state.active_audio_id in {"SECTION_GAME", "SECTION_FIXED_STORY"}:
            await h.done()
        old = dict(h.app._active_audio["stand"])
        assert old["content_id"] == ("MENU_GAME" if entry == 1 else "MENU_FIXED_STORY")
        if not in_list:
            await drain(h)
            if h.state.scene_menu_phase == "repeat_listen":
                await pcm(h, "Нет", .99)
            assert h.state.scene_menu_phase == "ready" and not h.state.active_audio_id
        h.app.safety_classifier = wire_gate({"severity": "none", "confidence": .99})
        result = await pcm(h, text, .99)
        assert result["reason"] == expected
        assert not sent
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == reply
        assert not h.state.active_game_id and not h.state.active_story_id
        assert not h.state.scene_menu_descriptor
        pending = op(h)["non_critical_alert"]
        assert pending["kind"] == notice and not op(h)["alert"]
        assert not pending["adult_acknowledged"] and not pending["delivery_confirmed"]
        assert text not in json.dumps(op(h), ensure_ascii=False)
        assert events(h) == [("support_notice", notice)]
        current = dict(h.app._active_audio["stand"])
        await h.done(old)
        assert h.app._active_audio["stand"] == current and op(h)["non_critical_alert"] == pending
        await h.done()
        await h.key(7)
        await drain(h)
        assert h.state.mode == "root_menu" and op(h)["non_critical_alert"] == pending
        result = await pcm(h, "Позови взрослого.", .99)
        assert result["reason"] == "help_requested"
        assert h.state.mode == "safety_stop" and op(h)["alert"]["kind"] == "help_requested"
        assert events(h) == [("support_notice", notice), ("alert_opened", "help_requested")]
        assert not op(h)["alert"]["adult_acknowledged"] and not op(h)["alert"]["delivery_confirmed"]
    finally:
        await h.close()
