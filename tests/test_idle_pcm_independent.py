"""Unverified actual-PCM activity cannot renew either 60-second stage."""
import asyncio

import pytest

from test_product_clinical_memory import Harness
from test_engagement_waiting import terminal
from app.foundation.s2s import STTResult, LocalS2SPipeline

SID = "memory"
CHAT_DEADLINE = 160.0


def owner(h, stage, deadline, *, nonce=None):
    value = h.app._engagement_owners[SID]
    assert value["stage"] == stage and value["wait"] == 60.0
    assert value["deadline"] == deadline
    if nonce is not None:
        assert value["nonce"] == nonce
    return value


async def dialogue(h):
    await h.send("HandsetLifted")
    await h.send("ButtonPressed", {"button_id": 6})
    await h.send("ButtonReleased", {"button_id": 6})
    await terminal(h)
    assert isinstance(h.app.s2s_audio, LocalS2SPipeline)
    assert h.state.mode == "bear_dialogue"
    return owner(h, "chat", CHAT_DEADLINE)["nonce"]


async def drain(h):
    completions = tuple(h.app._audio_completions.get(SID, ()))
    if completions:
        await asyncio.gather(*completions)
    await asyncio.sleep(0)


async def complete_owned_audio(h):
    for _ in range(8):
        if SID not in h.app._active_audio:
            return
        await terminal(h)
    assert SID not in h.app._active_audio, "Unexpected loop of terminal-owned cues"


async def expire_to_home(h, chat_nonce, transition_at):
    # A rejected decoder may occupy the ingress past the first due time,
    # but does not earn another chat lease when it retires.
    epoch = h.app._session_epochs.get(SID, 0)
    h.clock[0] = transition_at
    results = await h.app.expire_engagement_sessions()
    assert [r["reason"] for r in results] == ["dialogue_idle_menu"]
    assert h.state.mode == "root_menu" and not h.state.interaction_idle
    assert h.app._session_epochs.get(SID, 0) == epoch
    home_nonce = owner(h, "home", transition_at + 60)["nonce"]
    assert home_nonce != chat_nonce and not h.app._engagement_due(SID, chat_nonce)
    # The Home cue is system-owned, not fresh interaction. Give the
    # terminal a distinct simulated time so an accidental clock renewal
    # would measurably move the deadline rather than pass by coincidence.
    assert h.state.active_audio_id == "SECTION_ROOT"
    h.clock[0] = transition_at + 1.25
    assert await h.app.expire_engagement_sessions() == []
    await complete_owned_audio(h)
    owner(h, "home", transition_at + 60, nonce=home_nonce)
    return home_nonce, epoch


async def expire_home(h, home_nonce, deadline, epoch):
    h.clock[0] = deadline - .001
    assert await h.app.expire_engagement_sessions() == []
    assert not h.state.interaction_idle
    owner(h, "home", deadline, nonce=home_nonce)
    h.clock[0] = deadline
    results = await h.app.expire_engagement_sessions()
    assert [r["reason"] for r in results] == ["interaction_idle"]
    assert h.state.interaction_idle and SID not in h.app._engagement_owners
    assert h.app._session_epochs.get(SID, 0) == epoch + 1
    assert not any(h.app.led.output.snapshot().values())


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_for_turn", [False, True])
@pytest.mark.parametrize("text,confidence,unknown", [("", .99, False), ("неразборчиво", .2, True)])
@pytest.mark.parametrize("finish_at", [159.0, 160.0, 170.0])
async def test_actual_pending_stt_rejected_result_must_not_renew_wait(
        wait_for_turn, text, confidence, unknown, finish_at):
    h = Harness()
    entered, release = asyncio.Event(), asyncio.Event()
    request = None

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult(text, confidence, 0., unknown)

    try:
        nonce = await dialogue(h)
        h.app.s2s_audio.recognizer = Recognizer()
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 8192, 101, wait_for_turn=wait_for_turn)
        assert h.app.s2s_audio.ingress[SID].active
        await h.app.expire_engagement_sessions()
        assert owner(h, "chat", CHAT_DEADLINE, nonce=nonce)["busy"]
        request = asyncio.create_task(h.app.receive_audio_async(
            SID, (0.,) * 4096, 102, wait_for_turn=wait_for_turn))
        await asyncio.wait_for(entered.wait(), 2)
        h.clock[0] = finish_at
        assert await h.app.expire_engagement_sessions() == []
        assert h.state.mode == "bear_dialogue" and not h.state.interaction_idle
        assert owner(h, "chat", CHAT_DEADLINE, nonce=nonce)["busy"]

        release.set()
        await request
        await drain(h)
        assert not h.seen, "Rejected STT may not launch an ordinary dialogue turn"
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        # A controlled retry, if scheduled, is not acknowledged input; let
        # only its actual terminal release audio occupancy, without renewing.
        await complete_owned_audio(h)
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        assert not h.app._engagement_busy(SID)
        if finish_at < CHAT_DEADLINE:
            assert await h.app.expire_engagement_sessions() == []
        transition = max(CHAT_DEADLINE, finish_at)
        home_nonce, epoch = await expire_to_home(h, nonce, transition)
        await expire_home(h, home_nonce, transition + 60, epoch)
    finally:
        release.set()
        if request:
            await asyncio.gather(request, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_quiet_pcm_keeps_original_wait_and_expires():
    h = Harness()
    try:
        nonce = await dialogue(h)
        for seq, now in enumerate([110, 150, 159.999], 101):
            h.clock[0] = now
            await h.app.receive_audio_async(SID, (0.,) * 8192, seq, wait_for_turn=False)
            assert await h.app.expire_engagement_sessions() == []
            assert not h.app.s2s_audio.ingress[SID].active
            owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        home_nonce, epoch = await expire_to_home(h, nonce, CHAT_DEADLINE)
        for seq, now in enumerate([170, 200, 219.999], 104):
            h.clock[0] = now
            await h.app.receive_audio_async(SID, (0.,) * 8192, seq, wait_for_turn=False)
            assert await h.app.expire_engagement_sessions() == []
            assert not getattr(h.app.s2s_audio.ingress.get(SID), "active", False)
            owner(h, "home", 220., nonce=home_nonce)
        await expire_home(h, home_nonce, 220., epoch)
        result = await h.app.receive_audio_async(SID, (.2,) * 8192, 107, wait_for_turn=False)
        assert result["reason"] == "interaction_idle_button_required"
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_at", [159., 160., 170.])
async def test_rejected_short_vad_must_not_renew_wait(finish_at):
    h = Harness()
    try:
        nonce = await dialogue(h)
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 512, 101, wait_for_turn=False)
        assert h.app.s2s_audio.ingress[SID].active
        await h.app.expire_engagement_sessions()
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        h.clock[0] = finish_at
        result = await h.app.receive_audio_async(SID, (0.,) * 4096, 102, wait_for_turn=False)
        assert result["audio_status"] == "too_short"
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        assert not h.app._engagement_busy(SID)
        transition = max(CHAT_DEADLINE, finish_at)
        home_nonce, epoch = await expire_to_home(h, nonce, transition)
        await expire_home(h, home_nonce, transition + 60, epoch)
    finally:
        await h.close()
