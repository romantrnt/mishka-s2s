"""Real physical playback controllers, synthetic PCM, and a blocking test DAC."""
import asyncio
import sys
import threading
from types import SimpleNamespace

import pytest

from app.foundation.domain import PlaybackHandle
from app.foundation.s2s import AudioChunk
from app.foundation.stand import _HeadlessTurnTakingPlaybackController
from test_pickup_owner_page_two import lease, phone


class TestSink:
    __test__ = False

    def __init__(self, fail):
        self.fail = fail
        self.entered = [threading.Event(), threading.Event()]
        self.release = [threading.Event(), threading.Event()]
        self.count = 0
        self.pad = 0

    def open(self, *, samplerate, channels, **options):
        assert samplerate == 16000 and channels == 1
        return self

    def write(self, samples):
        if not samples.any():
            self.pad += 1
            return False
        n = self.count
        self.count += 1
        if n < 2:
            self.entered[n].set()
            assert self.release[n].wait(6)
            if self.fail:
                raise OSError("synthetic write failure")
        return False

    def start(self):
        pass

    stop = abort = close = start


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("fail", [False, True])
async def test_panel_observes_only_current_successful_content_write(tmp_path, monkeypatch, stream, fail):
    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(7)
        await tap(2)
        await edge(0, False)
        await h.done()
        stand = h.stand
        entry = lease(h)
        assert entry["content_id"] == "TYPED_DATE" and entry["status"] == "queued"
        handle = PlaybackHandle("stand", entry["generation"], entry["playback_id"],
                                entry["playback_lease"], entry["content_id"], entry["token"])
        binding = (h.state.profile_ref, h.state.identity_request_id)
        assert stand._pcm_owner_current(handle, binding)
        sink = TestSink(fail)
        monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
            __spec__="synthetic", OutputStream=sink.open, query_devices=lambda *_: dict(max_output_channels=1)))
        stand.playback = _HeadlessTurnTakingPlaybackController(
            "synthetic", stand._headless_output_started, stand._headless_output_finished)
        stand.playback.leading_silence_ms = 30
        audio = AudioChunk((.05,) * 9600, 16000, handle.token, "stand")

        async def chunks():
            yield audio, ()

        run = (stand._play_pcm_stream_audio(handle, chunks(), identity_binding=binding) if stream
               else stand._play_pcm_audio(handle, audio, identity_binding=binding))
        task = asyncio.create_task(run)
        try:
            assert await asyncio.to_thread(sink.entered[0].wait, 2), (task, sink.count)
            assert sink.pad and stand.panel_snapshot()["audio_status"] == "queued"
            sink.release[0].set()
            if not fail:
                assert await asyncio.to_thread(sink.entered[1].wait, 2)
                await asyncio.sleep(0)
                assert stand.panel_snapshot()["audio_status"] == "playing"
                assert stand.snapshot()["audio_status"] == "playing"
                # Observation must not manufacture a graph event or a second
                # capture boundary just to paint the panel.
                assert lease(h) == entry and h.state.audio_status == "queued"
                with monkeypatch.context() as mp:
                    mp.setitem(h.app._active_audio["stand"], "playback_id", "different")
                    assert stand.panel_snapshot()["audio_status"] != "playing"
                assert stand.panel_snapshot()["audio_status"] == "playing"
        finally:
            for gate in sink.release:
                gate.set()
            await asyncio.wait_for(task, 5)
        assert not lease(h)
        assert stand.panel_snapshot()["audio_status"] not in {"preparing", "queued", "playing"}
        assert (sink.count == 1) == fail
        assert bool(h.state.audio_failure_code) == fail


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_free_chat_uses_actual_queue_and_releases_owner_on_completion(tmp_path, monkeypatch, stream):
    from test_headless_turn_taking import generated_queue
    from test_owned_menu_native_stream import Native
    from app.foundation.s2s import PassthroughVoiceProvider

    async with phone(tmp_path, stream=False) as (h, tap, edge, advance, events):
        await tap(6)
        await edge(0, False)
        await h.done()
        await h.done()
        stand = h.stand
        assert h.state.mode == "bear_dialogue" and not lease(h)
        sink = TestSink(False)
        monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
            __spec__="synthetic", OutputStream=sink.open, query_devices=lambda *_: dict(max_output_channels=1)))
        stand.playback = _HeadlessTurnTakingPlaybackController(
            "synthetic", stand._headless_output_started, stand._headless_output_finished)

        class Voice:
            async def synthesize(self, text, token, cancelled):
                return AudioChunk((.06,) * 8000, 16000, token)

        class Streaming(Native):
            async def synthesize_audio_stream(self, text, token, cancelled, *, first_chunk):
                yield AudioChunk((.06,) * 8000, 16000, token)

        engine = h.app.bounded_s2s
        engine.tts = Streaming() if stream else Voice()
        engine.voice = PassthroughVoiceProvider()
        engine.playback = stand.playback
        queue = await generated_queue(stand)
        try:
            await queue.submit("У кота мягкие лапки.")
            assert await asyncio.to_thread(sink.entered[0].wait, 2), queue.error
            assert stand.panel_snapshot()["audio_status"] != "playing"
            sink.release[0].set()
            assert await asyncio.to_thread(sink.entered[1].wait, 2)
            assert stand.panel_snapshot()["audio_status"] == "playing"
            with monkeypatch.context() as mp:
                mp.delitem(engine.active_queues, "stand")
                assert stand.panel_snapshot()["audio_status"] != "playing"
            sink.release[1].set()
            await asyncio.wait_for(queue.finish(), 3)
            assert queue.completed_chunks == 1
            assert stand.panel_snapshot()["audio_status"] != "playing"
            assert stand.playback._content_write is None
        finally:
            for gate in sink.release:
                gate.set()
            await queue.abort("stand", invalidate=False)
            engine.active_queues.pop("stand", None)
