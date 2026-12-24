"""Pending input, unlike verified child speech, does not own a renewed wait."""
import asyncio

import pytest

from app.foundation.s2s import STTResult
from test_product_clinical_memory import Harness
from test_idle_pcm_independent import (
    SID, CHAT_DEADLINE, dialogue, owner, drain, complete_owned_audio,
    expire_to_home, expire_home,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "непонятный обычный текст"])
async def test_actual_pending_unknown_stt_never_extends_wait(text):
    h = Harness()
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult(text, .1, 0., True)

    try:
        nonce = await dialogue(h)
        h.app.s2s_audio.recognizer = Recognizer()
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 8192, 100, wait_for_turn=False)
        await h.app.expire_engagement_sessions()
        await h.app.receive_audio_async(SID, (0.,) * 4096, 101, wait_for_turn=False)
        await asyncio.wait_for(entered.wait(), 2)
        h.clock[0] = 180
        assert await h.app.expire_engagement_sessions() == []
        assert owner(h, "chat", CHAT_DEADLINE, nonce=nonce)["busy"]
        release.set()
        await drain(h)
        assert not h.seen
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        await complete_owned_audio(h)
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        home_nonce, epoch = await expire_to_home(h, nonce, 180.)
        await expire_home(h, home_nonce, 240., epoch)
    finally:
        release.set()
        await h.close()


@pytest.mark.asyncio
async def test_quiet_pcm_never_extends_wait():
    h = Harness()
    try:
        nonce = await dialogue(h)
        for n, now in enumerate([110., 130., 150., 159.999]):
            h.clock[0] = now
            await h.app.receive_audio_async(SID, (0.,) * 4096, 100 + n, wait_for_turn=False)
            assert await h.app.expire_engagement_sessions() == []
            owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        home_nonce, epoch = await expire_to_home(h, nonce, CHAT_DEADLINE)
        for n, now in enumerate([170., 190., 210., 219.999]):
            h.clock[0] = now
            await h.app.receive_audio_async(SID, (0.,) * 4096, 104 + n, wait_for_turn=False)
            assert await h.app.expire_engagement_sessions() == []
            owner(h, "home", 220., nonce=home_nonce)
        await expire_home(h, home_nonce, 220., epoch)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [False, True])
async def test_actual_verified_stt_after_busy_is_fresh_user_activity(wait):
    h = Harness()
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            entered.set()
            await release.wait()
            return STTResult("Привет", .99, 0., False)

    try:
        nonce = await dialogue(h)
        h.app.s2s_audio.recognizer = Recognizer()
        h.clock[0] = 150
        await h.app.receive_audio_async(SID, (.2,) * 8192, 100, wait_for_turn=wait)
        pending = asyncio.create_task(h.app.receive_audio_async(
            SID, (0.,) * 4096, 101, wait_for_turn=wait))
        await asyncio.wait_for(entered.wait(), 2)
        h.clock[0] = 180
        assert await h.app.expire_engagement_sessions() == []
        owner(h, "chat", CHAT_DEADLINE, nonce=nonce)
        release.set()
        await pending
        await drain(h)
        await complete_owned_audio(h)
        assert await h.app.expire_engagement_sessions() == []
        assert len(h.seen) == 1 and h.state.mode == "bear_dialogue"
        renewed_nonce = owner(h, "chat", 240.)["nonce"]
        assert renewed_nonce != nonce and not h.app._engagement_due(SID, nonce)
        h.clock[0] = 239.999
        assert await h.app.expire_engagement_sessions() == []
        home_nonce, epoch = await expire_to_home(h, renewed_nonce, 240.)
        await expire_home(h, home_nonce, 300., epoch)
    finally:
        release.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()
