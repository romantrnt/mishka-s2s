"""Both mandatory gates reject late verdicts and cannot strand a visit."""
import asyncio
import time
from dataclasses import replace

import pytest

from app.foundation.config import Settings
from app.foundation.input_safety import InputSafetyGate
from app.foundation.validation import AsyncResponseValidator, ValidationDecision


class LateOutput:
    def __init__(self, mode):
        self.mode = mode

    async def validate(self, text, context=()):
        if self.mode == "blocking":
            time.sleep(.045)
        else:
            try:
                await asyncio.sleep(.2)
            except asyncio.CancelledError:
                pass
        return ValidationDecision("allow", True, "late verdict", 1., "fixture")


class LateInput:
    def __init__(self, mode):
        self.mode = mode

    async def classify(self, text, **kwargs):
        if self.mode == "blocking":
            time.sleep(.045)
        else:
            try:
                await asyncio.sleep(.2)
            except asyncio.CancelledError:
                pass
        return "none", 1.


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["swallowed", "blocking"])
async def test_late_allow_is_never_output_authority(kind):
    gate=AsyncResponseValidator(LateOutput(kind),timeout_ms=20)
    decision=await gate.validate("Белочка прыгает.")
    assert decision.blocked and decision.source=="validator_timeout"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["swallowed", "blocking"])
async def test_late_neutral_does_not_authorize_child_input(kind):
    settings=replace(Settings(profile="mock"),validation_timeout_ms=20)
    gate=InputSafetyGate(settings,LateInput(kind))
    result=await gate.classify("Поговорим про звёзды.")
    assert not result.verified and result.reason=="input_safety_timeout"
    # Local deterministic danger remains immediate even when the mini-model is absent.
    urgent=await gate.classify("Мне трудно дышать")
    assert urgent.verified and urgent.severity=="urgent"


@pytest.mark.asyncio
async def test_retired_semantic_calls_hold_capacity_until_actual_finish():
    from app.foundation.provider_deadline import DeadlineCalls
    release=asyncio.Event()
    started=[]
    class Sticky:
        async def validate(self,text,context=()):
            started.append(True)
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return ValidationDecision("allow",True,"retired",1.,"fixture")
    gate=AsyncResponseValidator(Sticky(),timeout_ms=20)
    # Smaller test limit; production permits its bounded existing concurrency.
    gate._deadline_calls=DeadlineCalls(limit=2)
    tasks=[asyncio.create_task(gate.validate("Лес.")) for _ in range(2)]
    try:
        done,_=await asyncio.wait(tasks,timeout=.25)
        assert len(done)==2 and all(t.result().blocked for t in done)
        assert gate.native_worker_snapshot()=={"active_jobs":2,"retired_jobs":2,
                                                "queued_jobs":0,"job_limit":2}
        decision=await gate.validate("Птица.")
        assert decision.blocked and decision.source=="validator_timeout"
        assert len(started)==2
    finally:
        release.set()
        await asyncio.gather(*tasks,*gate._deadline_calls.jobs,return_exceptions=True)
    assert gate.native_worker_snapshot()["active_jobs"]==0


@pytest.mark.asyncio
async def test_legacy_input_context_adapter_does_not_get_a_second_deadline():
    class Adapter:
        async def classify(self,text,**kwargs):
            if kwargs:
                await asyncio.sleep(.035)
                raise TypeError("legacy context signature")
            await asyncio.sleep(.035)
            return "none",1.
    gate=InputSafetyGate(replace(Settings(profile="mock"),validation_timeout_ms=50),Adapter())
    result=await gate.classify("Поговорим про звёзды.")
    assert not result.verified and result.reason=="input_safety_timeout"
