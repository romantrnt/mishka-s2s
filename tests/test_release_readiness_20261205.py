import asyncio
import json
import struct
from types import SimpleNamespace
import pytest

from app.foundation.activity_requests import _StoryCatalogueView
from app.foundation.events import Event
from app.foundation.experimental_voice import ExperimentalTTSProvider
from app.foundation.menu_content import catalogue_choice
from app.foundation.s2s import AudioChunk, AudioSynthesisQueue, CancellationController, PipelineMetrics, S2SConfig
from app.foundation.voice_controls import navigation_intent
from test_child_button_access import ChildHarness
from test_game_prompt_capture_continuity import complete
from test_onboarding_voice_slots import age_entry, speech


class _DummyTTS:
    provider_name = "dummy"
    def __init__(self):
        self.spoken = []
    async def synthesize(self, text, token, cancelled):
        self.spoken.append(text)
        return AudioChunk((0.1, 0.1), 16000, token)


class _DummyVoice:
    async def convert(self, audio, cancelled):
        return audio


class _DummyPlayback:
    def __init__(self):
        self.active_token = None
        self.played = []
    async def play(self, audio):
        self.played.append(audio)
    async def stop(self):
        pass


@pytest.mark.asyncio
async def test_cross_chunk_subtitle_hallucination_blocked_before_tts():
    tts = _DummyTTS()
    playback = _DummyPlayback()
    cancel = CancellationController()
    metrics = PipelineMetrics()
    cfg = S2SConfig(tts_timeout_s=2.0, playback_timeout_s=2.0, rvc_timeout_s=2.0)

    q = AudioSynthesisQueue(tts, _DummyVoice(), playback, cancel, cfg, metrics, voice_mode="off")
    token = cancel.start("s1")
    await q.start("s1", token)
    await q.submit("Субтитры создавал")
    await q.submit("DimaTorzok")
    await q.submit("Привет, я Мишка!")
    await q.finish()
    assert tts.spoken == ["Привет, я Мишка!"]

    tts2 = _DummyTTS()
    q2 = AudioSynthesisQueue(tts2, _DummyVoice(), playback, cancel, cfg, metrics, voice_mode="off")
    token2 = cancel.start("s2")
    await q2.start("s2", token2)
    await q2.submit("Субтитры — это текст внизу экрана.")
    await q2.submit("Они помогают читать речь.")
    await q2.finish()
    assert tts2.spoken == ["Субтитры — это текст внизу экрана.", "Они помогают читать речь."]


def test_custom_story_topic_voice_routing_vs_fixed_story():
    assert navigation_intent("Хочу историю про меня и Годзиллу", mode="menu_ready") == "open_personal_story_theme"
    assert navigation_intent("Хочу историю про меня и Годзиллу", mode="game_menu") == "open_personal_story_theme"
    assert navigation_intent("Расскажи сказку про динозавра", mode="menu_ready") == "open_personal_story_theme"
    assert navigation_intent("Хочу сказку про белочку", mode="menu_ready") == "play_named_story"
    stories = _StoryCatalogueView()
    assert catalogue_choice("Про белочку", "fixed_story_menu", "3-5", stories=stories) is not None


@pytest.mark.asyncio
async def test_non_streaming_tts_applies_declick_edge_fades(tmp_path):
    provider = ExperimentalTTSProvider.__new__(ExperimentalTTSProvider)
    provider._closed = False
    provider._job_lock = asyncio.Lock()
    provider._recovery_task = None
    provider._active_stream_exchange = None
    provider._draining_exchange = None
    provider._config = {
        "sample_rate": 16000,
        "limits": {"max_text_chars": 400, "inference_timeout_s": 5.0, "max_audio_seconds": 30.0},
        "route": "vox555",
        "model_root": str(tmp_path),
        "reference_audio": str(tmp_path / "ref.wav"),
    }
    provider.provider_name = "vox555"
    provider.jobs_submitted = 0
    provider.jobs_completed = 0
    provider.jobs_cancelled = 0
    provider.jobs_failed = 0
    provider._last_reason = None
    provider._last_request = {}
    provider._identity = lambda: {}
    provider._spoken_request_text = lambda t: t

    raw_samples = (0.5,) * 500
    raw_bytes = struct.pack(f"<{len(raw_samples)}f", *raw_samples)

    class _FakeProc:
        def __init__(self):
            self._lines = []
            self._buf = bytearray(raw_bytes)
            async def _drain(): return None
            self.stdin = SimpleNamespace(write=self._capture_write, drain=_drain)
        def _capture_write(self, b):
            req = json.loads(b.decode())
            from app.foundation.conditioning_recipe import request_recipe_identity
            hdr = json.dumps({"op": "audio", "request_id": req["request_id"], "route": "vox555", "inference_ms": 12.0, "samples": len(raw_samples), "sample_rate": 16000, "format": "f32le", **request_recipe_identity(provider._config, "Привет!")}).encode() + b"\n"
            self._lines = [hdr]
        @property
        def stdout(self):
            proc = self
            class _S:
                async def readline(self):
                    return proc._lines.pop(0)
                async def readexactly(self, n):
                    out = bytes(proc._buf[:n])
                    del proc._buf[:n]
                    return out
            return _S()

    fake_proc = _FakeProc()
    fake_proc.returncode = None
    provider._process = fake_proc
    provider._worker_info = {'route': 'vox555'}
    provider._schedule_recovery = lambda *a, **kw: None
    async def _stop(): pass
    provider._stop_worker = _stop

    chunk = await provider._synthesize("Привет!", 1, lambda: False, first_chunk=True)
    assert chunk.samples[0] == 0.0
    assert chunk.samples[-1] == 0.0
    assert chunk.samples[250] == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_stale_session_generation_post_asr_boundary_and_hangup():
    h = ChildHarness()
    await age_entry(h)
    orig_classify = h.app.safety_classifier.classify

    # Hangup during delayed safety decision -> must reject as stale_session_generation
    gate = asyncio.Event()
    async def delayed_classify(text, **kwargs):
        await gate.wait()
        return await orig_classify(text, **kwargs)
    h.app.safety_classifier.classify = delayed_classify
    task = asyncio.create_task(h.app.receive_async(
        Event("SpeechReceived", h.sid, h.seq, h.app.now(), "uart_audio", {"text": "мне три года", "confidence": 0.92})
    ))
    await asyncio.sleep(0.02)
    await h.send("HandsetPlaced")
    gate.set()
    res = await task
    assert res["reason"] == "stale_session_generation"
