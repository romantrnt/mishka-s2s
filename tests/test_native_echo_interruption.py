"""Real application interruption and SpeexDSP; only PortAudio stream is mocked."""
import asyncio

import numpy as np
import pytest

from test_headless_turn_taking import active_stand, close
from app.foundation.native_echo import NativeEchoFrontend
from app.foundation.s2s import EnergyVADAdapter


@pytest.mark.asyncio
@pytest.mark.parametrize('transport',['application','headless'])
@pytest.mark.parametrize('boundary',['continue','revoked_successor','capture_fault'])
async def test_native_abort_keeps_only_the_admitted_utterance(monkeypatch,boundary,transport):
    stand, _ = await active_stand(monkeypatch)
    frontend = NativeEchoFrontend()
    assert frontend.available, "installed SpeexDSP is required"
    app, sid = stand.application, stand.active_session_id
    try:
        stand.native_echo = stand.playback.native_echo = frontend
        silence = np.zeros(512, dtype=np.float32)
        for index in range(10):
            when = 100 + index * .032
            assert frontend.render(silence, 16000, when)
            frontend.capture(silence, when, when + .04)
        state = app.canonical_runtime.sessions[sid]
        state.mode = app.sessions.get(sid).current_node = "bear_dialogue"
        state.active_audio_id = "DIALOGUE_INTRO"
        state.playback_lease = "probe-owned"
        state.audio_status = "playing"
        app._register_audio_lease(sid, "DIALOGUE_INTRO", 0, "probe-playback",
                                  "probe-owned", duration_ms=10000)
        app.s2s_audio.vad = EnergyVADAdapter()

        class Stream:
            time = 100.328
            latency = .05
            aborts = 0

            def abort(self):
                self.aborts += 1

            def close(self):
                pass

        stream = Stream()
        stand.playback._stream = stream
        output_owner = stand._headless_output_started(sid)
        _, utterance_guard = stand._headless_frame_owner()

        assert frontend.ready and utterance_guard()
        sequence = app.sessions.get(sid).last_sequence + 1
        if transport=='headless':
            result=await stand.inject_pcm((.23,)*6144,16000,sid,flush_silence=False,
                wait_for_turn=False,_ingress_guard=utterance_guard)
        else:
            result = await app.receive_audio_async(sid, (.23,) * 6144, sequence,
                wait_for_turn=False, _ingress_guard=utterance_guard)
        assert result["reason"] == "collecting"
        if transport=='application':
            assert result["barge_in"]
        assert stream.aborts == 1
        assert not frontend.ready and frontend.continuation_ready
        stand._headless_output_finished(output_owner)
        if boundary=='revoked_successor':
            stand._capture_successors.clear()
        elif boundary=='capture_fault':
            frontend.reset('output_status')
        for index in range(3):
            adc = 100.32 + index * .032
            processed = frontend.capture(np.full(512, .23, np.float32), adc, adc + .04)
            frame_owner = stand._headless_frame_owner()
            before = stand._headless_audio_queue.qsize()
            stand._enqueue_headless_audio_frame(processed, frame_owner)
            assert stand._headless_audio_queue.qsize()-before == (1 if boundary=='continue' else 0)
    finally:
        frontend.close()
        await close(stand)
