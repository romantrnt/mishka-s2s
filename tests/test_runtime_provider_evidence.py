"""A production warmup is an observation, not an assertion of hardware playback."""
import json
from types import SimpleNamespace
import pytest
from app.foundation.config import Settings
from app.foundation.runtime import S2SRuntimeManager
from app.foundation.s2s import AudioChunk
from app.foundation.e2e_probe import ProductionE2EWarmupProbe
from test_e2e_probe import Pipeline, manager

PRIVATE = "SYNTHETIC_CLINIC_PRIVATE_BODY"

@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["shtorm_ru", "vox555", "voxcpm765", "silero"])
async def test_dependency_evidence_names_the_selected_synthesizer_and_bypassed_conversion(provider):
    class Stage:
        def readiness(self): return {"ready": True}
        async def warmup(self): return {"ok": True}
        async def synthesize(self, *args): return AudioChunk((0.,) * 32, 24000, 1)
        async def convert(self, *args): pytest.fail("disabled converter was invoked")
    class LLM(Stage):
        async def readiness(self): return {"ready": True}
    class Metrics:
        def __init__(self): self.seen={}
        def observe(self,key,*args): self.seen[key]=True
        def snapshot(self): return dict(self.seen)
    stages=Stage(); ens=SimpleNamespace(metrics=Metrics())
    m=S2SRuntimeManager(Settings(profile="local_gpu",tts_provider=provider,voice_conversion="off"),LLM(),stages,stages,ens,vad=stages,stt=stages,playback=stages)
    async def resources(): return {"ready":True}
    async def fake_probe(): return {"ok":False,"reason":"synthetic_probe_not_production_evidence"}
    m.resource_readiness=resources;m.e2e_probe=fake_probe
    state=await m.readiness(); receipt=await m._warmup()
    assert provider in state["components"] and state["components"]["passthrough"]["bypassed"]
    assert provider in receipt["stages"] and receipt["stages"]["passthrough"]["bypassed"]
    assert "rvc_v2" not in state["components"] and "rvc_v2" not in receipt["stages"]
    assert ("silero" in receipt["stages"]) == (provider == "silero")
    assert "warmup_"+provider in ens.metrics.snapshot() and not receipt["ok"]

@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["source","decoder"])
async def test_failed_probe_preserves_stage_not_private_exception_body(monkeypatch,failed):
    p=Pipeline()
    def reader(*args):
        if failed=="source": raise ValueError(PRIVATE)
        return (.1,)*256
    async def decode(*args,**kwargs): raise ValueError(PRIVATE)
    p.feed_audio=decode;monkeypatch.setattr(ProductionE2EWarmupProbe,"_read_pcm",staticmethod(reader))
    r=await ProductionE2EWarmupProbe(manager(),p).run()
    assert r["reason"]==("pcm_input_failed" if failed=="source" else "e2e_pipeline_failure")
    assert PRIVATE not in json.dumps(r) and r["stages"][-1]["reason"]=="ValueError" and p.cancelled

@pytest.mark.asyncio
async def test_failed_provider_warmup_does_not_export_exception_text():
    class Broken:
        async def warmup(self): raise ValueError(PRIVATE)
    m=S2SRuntimeManager(Settings(profile="local_cpu"),None,None,None,None,vad=Broken())
    r=await m._warmup()
    assert not r["ok"] and r["reason"]=="ValueError" and PRIVATE not in json.dumps(r)


@pytest.mark.asyncio
async def test_actual_e2e_trace_uses_configured_shtorm_label(monkeypatch):
    m=manager();m.settings.tts_provider="shtorm_ru"
    p=Pipeline(result=SimpleNamespace(pending=None,stt=SimpleNamespace(unknown=False),turn=SimpleNamespace(fallback_reason=None)))
    monkeypatch.setattr(ProductionE2EWarmupProbe,"_read_pcm",staticmethod(lambda *a:(0.,)*1024))
    receipt=await ProductionE2EWarmupProbe(m,p).run()
    stages={item["stage"]:item for item in receipt["stages"]}
    assert receipt["ok"] and "silero_tts" not in stages and stages["shtorm_ru_tts"]["duration_ms"]==3.

@pytest.mark.asyncio
@pytest.mark.parametrize("bad",[None,{"ready":"false"},{"ready":1},"unavailable","raises"])
async def test_malformed_provider_cannot_admit_and_must_not_crash_health(bad):
    class Stage:
        def readiness(self): return {"ready":True}
    class AsyncStage:
        async def readiness(self): return {"ready":True}
    class Bad:
        def readiness(self):
            if bad=="raises": raise RuntimeError(PRIVATE)
            return bad
    s=Stage(); m=S2SRuntimeManager(Settings(profile="local_cpu",voice_conversion="off"),AsyncStage(),Bad(),s,SimpleNamespace(metrics=SimpleNamespace(snapshot=lambda:{})),vad=s,stt=s,playback=s)
    async def resources(): return {"ready":True}
    m.resource_readiness=resources
    receipt=await m.readiness()
    assert receipt["ready"] is False and receipt["components"]["silero"]["ready"] is False
    assert receipt["reason"]==("readiness_error" if bad=="raises" else "invalid_readiness") and PRIVATE not in json.dumps(receipt)
