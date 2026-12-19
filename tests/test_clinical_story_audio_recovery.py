"""Synthetic HID, owned device failures, menu PCM and spoken choices. No live operators."""
import asyncio
import pytest

from app.foundation.domain import Event
from test_pickup_owner_page_two import phone, lease, enabled
from test_public_chat_continuity import pcm
from test_activity_request_gate import classified
from test_dialogue_json_lifecycle import install

pytestmark = pytest.mark.asyncio


async def fail(h, owner, seq):
    return await h.app.receive_async(Event("AudioFailed", "stand", seq, 1., "synthetic_output",
        {**owner, "response_id": owner["content_id"], "error_code": "audio_output_failed"},
        f"output_failed:{seq}", h.harness.clock.now()))


async def start(h, tap, edge):
    await edge(0, False)
    await h.done()
    await tap(2)
    while lease(h):
        await h.done()
    await tap(1)
    assert h.state.active_story_id == "fixed_aibolit_v1"
    return lease(h)


@pytest.mark.parametrize("choice", ["same", "voice", "silent", "next_visit"])
async def test_recording_interrupted_after_start_keeps_real_choices(tmp_path, choice):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        first = await start(h, tap, edge)
        await h.app.receive_async(Event("AudioStarted", "stand", 1, 1., "synthetic_output",
            {**first, "response_id": first["content_id"]}, "started", h.harness.clock.now()))
        assert h.state.audio_status == "playing"
        result = await fail(h, first, 2)
        assert result["reason"] == "fixed_story_playback_failed"
        assert h.state.mode == "fixed_story_menu" and not h.state.active_story_id
        assert h.state.dialogue_memory.last_story["outcome"] == "failed"
        assert not h.state.dialogue_memory.last_story["playback_completed"]
        assert enabled(h) == [1, 2, 3, 4, 5, 7]
        notice = lease(h)
        assert notice["content_id"] == "PHRASE_067"
        if choice == "silent":
            assert (await fail(h, notice, 3))["reason"] == "story_notice_failed"
            assert not lease(h) and not h.state.active_audio_id
            assert enabled(h) == [1, 2, 3, 4, 5, 7]
            await tap(2)
            assert h.state.active_story_id == "fixed_squirrel_v1"
        elif choice == "same":
            await advance(1.)
            await tap(1)
            assert h.state.active_story_id == first["content_id"]
        elif choice == "voice":
            await h.done()
            await advance(1.)
            await pcm(h, "Включи сказку про бельчонка", .99)
            assert h.state.active_story_id == "fixed_squirrel_v1"
        else:
            await edge(0, True)
            await advance(.5)
            await edge(0, False)
            assert not h.state.active_story_id and not h.state.dialogue_memory.last_story
        current = lease(h)
        assert current and current["playback_lease"] != first["playback_lease"]
        for seq, old in enumerate((first, notice), 4):
            await fail(h, old, seq)
            await h.done(old)
            assert lease(h) == current
        assert not h.stand.operator.snapshot()["alert"]


@pytest.mark.parametrize("loss", ["playing", "other", "all"])
async def test_removed_recording_reannounces_actual_slots(tmp_path, loss):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        first = await start(h, tap, edge)
        for asset in tmp_path.glob("*.wav"):
            if loss == "all" or asset.stem == ("fixed_aibolit_v1" if loss == "playing" else "fixed_squirrel_v1"):
                asset.unlink()
        tts = h.app.bounded_s2s.tts
        tts.texts.clear()
        await fail(h, first, 2)
        assert h.state.mode == "fixed_story_menu" and h.state.active_audio_id == "MENU_FIXED_STORY"
        page = h.state.scene_menu_descriptor
        assert " ".join(tts.texts) == page["spoken_text"]
        assert enabled(h) == page["buttons"]
        if loss == "all":
            assert enabled(h) == [7] and "нет доступных вариантов" in page["spoken_text"]
            await tap(7)
            assert h.state.mode == "root_menu"
        else:
            assert page["items"][1]["id"] == "fixed_lukomorye_v1"
            await tap(2)
            assert not h.state.active_story_id and h.state.active_audio_id == "MENU_FIXED_STORY"
            await h.done()
            await advance(1.)
            await tap(2)
            assert h.state.active_story_id == page["items"][1]["id"]


@pytest.mark.parametrize("exit_kind", ["finished", "back", "paused"])
async def test_failed_choice_question_cannot_hide_controls_or_keep_old_position(tmp_path, exit_kind):
    async with phone(tmp_path) as (h, tap, edge, _, _):
        first = await start(h, tap, edge)
        if exit_kind == "finished":
            await h.done()
        else:
            if exit_kind == "paused":
                async def pause():
                    return {"story_id": first["content_id"], "offset_ms": 50}
                h.app.audio.pause = pause
                await tap(6)
                await h.done()
                assert h.state.story_checkpoint_confirmed
            await tap(7)
        assert h.state.mode == "fixed_story_choice_wave"
        assert h.state.active_audio_id == "PHRASE_066" and not h.state.active_story_id
        assert not h.state.story_checkpoint_confirmed and not h.state.dialogue_memory.story_checkpoint
        assert (await fail(h, lease(h), 1))["reason"] == "story_choice_prompt_failed"
        assert h.state.mode == "fixed_story_menu" and not lease(h)
        assert enabled(h) == [1, 2, 3, 4, 5, 7]
        await tap(2)
        assert h.state.active_story_id == "fixed_squirrel_v1"


@pytest.mark.parametrize("broken_return", [False, True])
async def test_failed_spoken_recording_returns_to_its_conversation(tmp_path, broken_return):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        install(h)
        h.app.bounded_s2s.activity_request_gate, _ = classified("allow")
        await edge(0, False)
        await h.done()
        await tap(6)
        await h.done()
        await advance(1.)
        await pcm(h, "Включи Айболита", .99)
        assert h.state.active_story_id == "fixed_aibolit_v1"
        if broken_return:
            def broken(*args, **kwargs):
                raise OSError("synthetic PCM failure")
            h.app.audio.play_pcm_owned = broken
        await fail(h, lease(h), 1)
        assert h.state.mode == "bear_dialogue" and not h.state.active_story_id
        if not broken_return:
            assert h.state.active_audio_id == "DIALOGUE_RETURN"
            await h.done()
        assert not lease(h) and not h.state.active_audio_id
        assert h.app.led.effect_snapshot()["phase"] == "listening"


@pytest.mark.parametrize("when", ["during_recording", "during_question"])
@pytest.mark.parametrize("question_fails", [False, True])
async def test_shifted_numbers_wait_for_the_new_spoken_list(tmp_path, when, question_fails):
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        first = await start(h, tap, edge)
        removed = tmp_path / (first["content_id"] + ".wav")
        if when == "during_recording":
            removed.unlink()
        h.app.background_scheduler = True
        await h.done()
        assert h.state.mode == "fixed_story_choice_wave"
        if when == "during_question":
            removed.unlink()
        question = lease(h)
        await tap(2)
        assert h.state.mode == "fixed_story_choice_wave" and lease(h) == question
        tts = h.app.bounded_s2s.tts
        tts.texts.clear()
        if question_fails:
            await fail(h, question, 1)
        else:
            wave = h.app._lighting_wave_tasks["stand"]
            await h.done()
            await asyncio.wait_for(asyncio.shield(wave), 5)
        assert h.state.mode == "fixed_story_menu" and h.state.active_audio_id == "MENU_FIXED_STORY"
        page = h.state.scene_menu_descriptor
        assert " ".join(tts.texts) == page["spoken_text"]
        assert page["items"][1]["id"] == "fixed_lukomorye_v1"
        await h.done()
        await advance(1.)
        await tap(2)
        assert h.state.active_story_id == "fixed_lukomorye_v1"
        current = lease(h)
        await h.done(question)
        assert lease(h) == current
