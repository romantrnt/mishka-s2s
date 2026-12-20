"""Offline acceptance of the listening harness, never a rating of a synthesized voice."""
import json

import numpy as np
import pytest

from app.foundation import experimental_voice, s2s
from app.foundation.name_audio import VisitNameTTSProvider
from scripts import clinical_voice_quality as quality
from test_recorded_name_slot import Delegate, pack, render


def test_corpus_context_and_double_preparation(monkeypatch):
    monkeypatch.setattr("app.foundation.russian_stress._get_ruaccent", lambda: None)
    cases = {row["id"]: row["prepared"] for row in quality.corpus()}
    assert len(cases) == len(quality.CASES)
    for key, fragment in {
        "animals": "б+елки, а в яйцах есть белк+и", "tears": "пл+ачу", "pay": "плач+у",
        "hat": "бер+ет", "takes": "берёт", "short": "Лёша!", "address": "Андрюша",
        "clinic": "с+енсорную комнату", "room": "втором этаже кабинет триста пять",
        "count": "два кубика и пять кубиков", "clock": "десять часов тридцать пять минут",
        "date": "девятнадцатое декабря две тысячи двадцать шестого года",
    }.items():
        assert fragment in cases[key]
    for prepared in cases.values():
        assert s2s.prepare_provider_tts_text("shtorm_ru", prepared) == prepared


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["full", "chunk", "native"])
async def test_name_selection_precedes_shtorm_preparation(lane, tmp_path, monkeypatch):
    calls = []
    registry = pack(tmp_path)
    resolve = registry.resolve
    prepare = s2s.prepare_provider_tts_text

    def select(name, *, case):
        calls.append(("slot", name))
        return resolve(name, case=case)

    def stress(route, text):
        assert route == "shtorm_ru"
        calls.append(("stress", text))
        return prepare(route, text)

    monkeypatch.setattr(registry, "resolve", select)
    monkeypatch.setattr(s2s, "prepare_provider_tts_text", stress)
    delegate = Delegate()
    delegate.provider_name = "shtorm_ru"
    observed = []
    adapter = VisitNameTTSProvider(delegate, "Саша", registry, observe=observed.append)
    assert await render(adapter, lane, "Саша, покажи сенсорную комнату!")
    assert calls[0] == ("slot", "Саша") and len(calls) > 1
    assert all(op == "stress" and "Саша" not in text for op, text in calls[1:])
    assert observed == ["recorded_name_spliced"]
    assert any("с+енсорную" in text for _, text in delegate.requests)
    for text in ("Пусть Саша построит мост.", "Саша или Саша?", "Саша-Мария, привет!"):
        calls.clear()
        assert await render(adapter, lane, text)
        assert calls == [("stress", text)] and observed == ["recorded_name_spliced"]


def test_activity_and_seam_measurements_are_not_audible_latency():
    signal = np.full(4800, .25, dtype=np.float32)
    pcm = np.concatenate([signal * 0, signal, -signal, np.zeros(9600), signal, signal * 0])
    stats = quality.metrics(pcm, [4800, 4800, 24000], [20, 145, 210])
    assert stats["first_pcm_ms"] == 20 and stats["first_active_block_ms"] == 145
    assert stats["longest_pause_ms"] == pytest.approx(200, abs=20)
    assert stats["max_join_step"] == .5 and stats["near_clip_fraction"] == 0
    assert stats["edge_step"] == 0
    limited = quality.metrics(signal * 4 * quality.GAIN, [len(signal)], [0])
    assert limited["source_near_clip_fraction"] == 1 and limited["near_clip_fraction"] == 0
    with pytest.raises(ValueError, match="timing"):
        quality.metrics(pcm, [1, len(pcm)-1], [20, 10])
    with pytest.raises(ValueError, match="silent"):
        quality.metrics(signal * 0, [len(signal)], [10])


class Peer:
    """Toy PCM shared by three paths. No worker, model, private configuration or device."""
    def __init__(self):
        self.closed = self.drained = False
        self.meta = {}

    def configuration_readiness(self):
        return quality.C21.copy()

    async def start(self):
        pass

    def readiness(self):
        return {**quality.C21, "ready": True, "actual_route": "shtorm_ru", "native_streaming": True,
                "worker_info": {"torch_version": "fake", "transformers_version": "fake"}}

    def request_metadata(self):
        return self.meta

    async def synthesize(self, text, token, cancelled):
        self.meta = dict(quality.C21, actual_route="shtorm_ru", status="completed",
                         effective_conditioning_mode="continuation_only", fallback_used=False,
                         passthrough_used=False, native_streaming=False)
        return s2s.AudioChunk((.25,) * 4800, 48000, token)

    async def synthesize_stream_chunk(self, *args, first_chunk):
        return await self.synthesize(*args)

    async def synthesize_audio_stream(self, *args, first_chunk):
        block = await self.synthesize(*args)
        self.meta["native_streaming"] = True
        try:
            yield block
            yield block
        except GeneratorExit:
            self.meta["status"] = "cancelled"
            raise

    async def wait_for_idle(self, cancelled):
        self.drained = True

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_synthetic_roundtrip_requires_matching_route_and_intact_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(quality, "CASES", quality.CASES[-1:])
    monkeypatch.setattr(quality.subprocess, "check_output",
                        lambda cmd, **kw: "a" * 40 if "rev-parse" in cmd else b"")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    peer = Peer()
    monkeypatch.setattr(experimental_voice, "create_experimental_tts_provider", lambda *args: peer)
    before, after = tmp_path / "before", tmp_path / "after"
    for folder in (before, after):
        await quality.render(None, folder)
        assert peer.drained and peer.closed
    assert set(quality.compare(before, after)["pairs"]) == {"long-" + lane for lane in quality.LANES}
    with pytest.raises(FileExistsError):
        await quality.render(None, before)
    with pytest.raises(ValueError, match="independent"):
        quality.compare(before, before)
    manifest = before / "run.json"
    invalid = json.loads(manifest.read_text())
    invalid["voice"]["recipe_sha256"] = "f" * 64
    manifest.write_text(json.dumps(invalid))
    with pytest.raises(ValueError, match="identity"):
        quality.compare(before, after)
    (after / "long-native.wav").write_bytes(b"broken")
    with pytest.raises(ValueError, match="integrity"):
        quality.load_run(after)


@pytest.mark.asyncio
async def test_wrong_recipe_never_loads_a_worker(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    peer = Peer()
    monkeypatch.setattr(quality.subprocess, "check_output",
                        lambda cmd, **kw: "a" * 40 if "rev-parse" in cmd else b"")
    monkeypatch.setattr(experimental_voice, "create_experimental_tts_provider", lambda *args: peer)
    peer.configuration_readiness = lambda: dict(quality.C21, conditioning_mode="combined")
    peer.start = lambda: pytest.fail("wrong voice started")
    with pytest.raises(ValueError, match="identity"):
        await quality.render(None, tmp_path / "wrong")
    assert peer.closed and not (tmp_path / "wrong").exists()
