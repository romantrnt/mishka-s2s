import asyncio

import pytest

from app.foundation.s2s import MockTTSProvider


def test_mock_tts_returns_audible_duration_not_one_sample_per_character():
    async def run():
        chunk = await MockTTSProvider().synthesize("Тестовая реплика.", 1, lambda: False)
        return chunk

    chunk = asyncio.run(run())
    assert chunk.sample_rate == 24_000
    assert len(chunk.samples) >= 2_000
    assert len(chunk.samples) / chunk.sample_rate >= 0.12
    assert max(abs(sample) for sample in chunk.samples) > 0.05
    assert len(set(chunk.samples)) > 100


def test_mock_tts_cancellation_stops_before_audio_is_emitted():
    async def run():
        with pytest.raises(asyncio.CancelledError):
            await MockTTSProvider().synthesize("длинный ответ", 1, lambda: True)

    asyncio.run(run())


def test_mock_tts_mid_generation_is_cooperative_and_rechecks_revoked_owner():
    async def run():
        started = asyncio.Event()
        revoked = False
        checks = 0
        def cancelled():
            nonlocal checks
            checks += 1
            if checks == 1024:
                started.set()
            return revoked
        synthesis = asyncio.create_task(MockTTSProvider().synthesize('Тестовая реплика.' * 12, 1, cancelled))
        try:
            await asyncio.wait_for(started.wait(), 5)
            # The observer must be able to run *during* the existing waveform
            # loop. Previously this resumed only after complete PCM escaped.
            assert not synthesis.done()
            revoked = True
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(synthesis, 5)
        finally:
            if not synthesis.done():
                synthesis.cancel()
            await asyncio.gather(synthesis, return_exceptions=True)
    asyncio.run(run())
