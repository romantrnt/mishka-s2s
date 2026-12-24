"""Overlap input occupancy and genuine speaker completion have separate clocks."""
import asyncio

import pytest

from test_product_clinical_memory import Harness
from test_engagement_waiting import terminal
from app.foundation.s2s import STTResult
from test_idle_pcm_independent import (
    SID, CHAT_DEADLINE, dialogue, owner, drain, complete_owned_audio,
    expire_to_home, expire_home,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,expected", [("", 220.), ("Привет", 260.)])
async def test_stt_overlapping_owned_audio_uses_correct_clock(text, expected):
    h = Harness()
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult(text, .99, 0., False)

    try:
        await h.send("HandsetLifted")
        await h.send("ButtonPressed", {"button_id": 6})
        await h.send("ButtonReleased", {"button_id": 6})
        assert h.app._active_audio.get(SID)
        h.app.s2s_audio.recognizer = Recognizer()
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 8192, 101, wait_for_turn=False)
        await h.app.expire_engagement_sessions()
        await h.app.receive_audio_async(SID, (0.,) * 4096, 102, wait_for_turn=False)
        await asyncio.wait_for(entered.wait(), 2)
        h.clock[0] = 160
        await terminal(h)
        assert not h.app._active_audio.get(SID)
        assert not h.app._engagement_work_busy(SID)
        assert h.app._engagement_busy(SID)
        # Genuine speaker terminal, not eventual recognition, grants the
        # first full 60-second ordinary wait after its actual sound.
        nonce = owner(h, "chat", 220.)["nonce"]
        h.clock[0] = 200
        release.set()
        await drain(h)
        await complete_owned_audio(h)
        assert await h.app.expire_engagement_sessions() == []
        next_nonce = owner(h, "chat", expected)["nonce"]
        if text:
            assert len(h.seen) == 1
            assert next_nonce != nonce
        else:
            assert h.seen == []
            assert next_nonce == nonce
        home_nonce, epoch = await expire_to_home(h, next_nonce, expected)
        await expire_home(h, home_nonce, expected + 60, epoch)
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_new_pcm_after_rejected_due_turn_does_not_reclaim_occupancy():
    h = Harness()
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            calls.append(True)
            entered.set()
            await release.wait()
            return STTResult("", .99, 0., False)

    try:
        nonce = await dialogue(h)
        epoch = h.app._session_epochs.get(SID, 0)
        h.app.s2s_audio.recognizer = Recognizer()
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 8192, 101, wait_for_turn=False)
        await h.app.expire_engagement_sessions()
        await h.app.receive_audio_async(SID, (0.,) * 4096, 102, wait_for_turn=False)
        await asyncio.wait_for(entered.wait(), 2)
        h.clock[0] = 170
        assert await h.app.expire_engagement_sessions() == []
        assert owner(h, "chat", CHAT_DEADLINE, nonce=nonce)["busy"]
        release.set()
        await drain(h)
        await complete_owned_audio(h)
        assert not h.app._engagement_busy(SID)
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)

        h.clock[0] = 171
        # No monitor tick: real new PCM ingress must apply the due chat
        # transition before it could acquire another old-chat VAD owner.
        result = await h.app.receive_audio_async(SID, (.2,) * 8192, 103, wait_for_turn=False)
        assert not result.get("pending") and calls == [True]
        assert h.state.mode == "root_menu" and not h.state.interaction_idle
        assert h.app._session_epochs.get(SID, 0) == epoch
        home_nonce = owner(h, "home", 231.)["nonce"]
        assert home_nonce != nonce and not getattr(h.app.s2s_audio.ingress.get(SID), "active", False)
        assert h.state.active_audio_id == "SECTION_ROOT"
        h.clock[0] = 172.25
        await complete_owned_audio(h)
        owner(h, "home", 231., nonce=home_nonce)

        h.clock[0] = 231
        # The second real PCM ingress must enforce actual visit expiry
        # without requiring the periodic idle monitor.
        result = await h.app.receive_audio_async(SID, (.2,) * 8192, 104, wait_for_turn=False)
        assert result["reason"] == "interaction_idle_button_required"
        assert not result.get("pending") and calls == [True]
        assert h.state.interaction_idle and SID not in h.app._engagement_owners
        assert h.app._session_epochs.get(SID, 0) == epoch + 1
        assert not any(h.app.led.output.snapshot().values())
    finally:
        release.set()
        await h.close()
