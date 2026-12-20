"""Synthetic handset and owned recording dispatch, without real audio devices."""
import asyncio
import json
import time

import pytest

from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install
from test_pickup_owner_page_two import enabled, lease, phone
from test_public_chat_continuity import pcm


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("failure", ["story", "device", "missing"])
@pytest.mark.parametrize("next_button", [2, 7])
async def test_failure_before_first_story_frame_keeps_controls(tmp_path, failure, next_button):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        await edge(0, False)
        await h.done()
        await tap(2)
        assert h.state.mode == "fixed_story_menu"
        # Exercise the child's choice after the assigned slots have actually
        # been announced, independent of when the streaming fixture finishes.
        async with asyncio.timeout(3):
            while h.state.active_audio_id == "MENU_FIXED_STORY":
                await asyncio.sleep(.005)
        assert h.state.active_audio_id == "PHRASE_009"
        first = h.state.scene_menu_descriptor["items"][0]["id"]
        assert first == "fixed_aibolit_v1"
        play = h.app.audio.play_owned
        attempts = []

        def interrupted(handle, *args, **kwargs):
            attempts.append(handle.response_id)
            if failure == "device" or handle.response_id == first:
                raise OSError("synthetic_output_unavailable")
            return play(handle, *args, **kwargs)

        if failure == "missing":
            # Temporary WAV supplied by phone(). Never mutate a production asset.
            (tmp_path / "fixed_aibolit_v1.wav").unlink()
        h.app.audio.play_owned = interrupted
        try:
            await tap(1)
        finally:
            h.app.audio.play_owned = play
        assert h.state.mode == "fixed_story_menu" and not h.state.active_story_id
        assert not h.state.story_checkpoint_confirmed and not h.state.dialogue_memory.story_checkpoint
        assert 7 in enabled(h) and 2 in enabled(h) and 6 not in enabled(h)
        if failure == "missing":
            assert first not in attempts
            assert first not in [item["id"] for item in h.state.scene_menu_descriptor["items"]]
        else:
            assert attempts == [first, "PHRASE_067"]
            if failure == "device":
                assert not lease(h) and h.state.active_audio_id is None
            else:
                assert lease(h)["content_id"] == h.state.active_audio_id == "PHRASE_067"

        events.clear()
        await tap(6)
        assert "story_pause_requested" not in events
        assert h.state.mode == "fixed_story_menu" and not h.state.active_story_id
        assert not h.state.story_checkpoint_confirmed and h.state.active_audio_id != "PHRASE_062"
        other = h.state.scene_menu_descriptor["items"][1]["id"]
        assert other != first
        await tap(next_button)
        if next_button == 2:
            assert events.count("fixed_story_started") == 1
            assert h.state.mode == "fixed_story_playing"
            assert h.state.active_story_id == lease(h)["content_id"] == other
        else:
            assert h.state.mode in {"root_menu", "menu_ready"} and not h.state.active_story_id
        assert not h.stand.operator.snapshot()["alert"]


async def test_handset_followup_crosses_turn_and_elapsed_limits_without_replay(tmp_path, monkeypatch):
    exchanges = (
        ("Где живут лисы?", "В лесу, в уютных норах."),
        ("А что они едят?", "Они любят ловить мышей."),
        ("Какого цвета у них хвост?", "У лис пушистый рыжий хвост."),
        ("Кто ещё живёт в лесу?", "Там живут и зайцы."),
        ("А они быстро бегают?", "Да, зайцы бегают быстро."),
        ("Зачем им длинные уши?", "Чтобы услышать лису издалека."),
        ("А кто умеет летать?", "Сова летает почти бесшумно."),
    )
    answers = dict(exchanges)

    def model(payload):
        question = payload["messages"][-1]["content"]
        return json.dumps({"type": "say", "text": answers[question]})

    requests = wire(monkeypatch, model)
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        install(h)
        await edge(0, False)
        await h.done()
        await tap(6)
        assert h.state.active_audio_id == "DIALOGUE_INTRO"
        await h.done()
        spoken = h.app.bounded_s2s.tts.texts
        for i, (question, answer) in enumerate(exchanges):
            await advance(1.)
            spoken.clear()
            if i == 6:
                # Expire only the model window, never the handset idle clock.
                h.app.conversation_contexts["stand"].started_at = time.monotonic() - 121
            result = await pcm(h, question, .99)
            assert result["reason"] == "dialogue_turn"
            assert h.state.mode == "bear_dialogue" and not lease(h)
            assert spoken == [answer] and len(requests) == i + 1
            context = h.app.conversation_contexts["stand"]
            assert context.max_turns == 5 and context.max_duration_seconds == 120
            assert context.turns == (i + 1 if i < 5 else 1)
            if i >= 5:
                assert context.history[-2:] == list(exchanges[i-1:i+1])
                messages = requests[-1]["messages"]
                assert messages[-1] == {"role": "user", "content": question}
                offset = -2
                if i == 5:
                    # The turn-local focus for "Зачем" is inserted between
                    # the intact previous exchange and the actual request.
                    assert messages[-2]["role"] == "system"
                    assert "продолжи предыдущую мысль" in messages[-2]["content"]
                    assert question not in messages[-2]["content"]
                    offset -= 1
                assert messages[offset] == {"role": "assistant", "content": exchanges[i-1][1]}
                assert messages[offset - 1] == {"role": "user", "content": exchanges[i-1][0]}
