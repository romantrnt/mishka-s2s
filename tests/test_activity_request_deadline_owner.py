"""Fail-closed navigation under expired or retired semantic provider owners."""
import asyncio
import time

import pytest

from app.foundation.activity_requests import ActivityRequestGate, activity_request_matches
from app.foundation.s2s import ResponseTagParser
from test_activity_request_gate import engine


def request():
    action = ResponseTagParser().parse('<action type="offer_game" game_id="quiz"/>')[0]
    return "Хочу квиз", action, object()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["cancel_swallowed", "blocked_loop"])
async def test_late_allow_is_never_an_activity_receipt(fault):
    class LateAllow:
        async def classify(self, *args):
            if fault == "blocked_loop":
                time.sleep(.045)
            else:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    await asyncio.sleep(.005)
            return True

    gate = ActivityRequestGate(LateAllow(), timeout_s=.02)
    assert await gate.authorize(*request()) is None


@pytest.mark.asyncio
async def test_late_semantic_allow_cannot_launch_game_inside_conversation():
    class LateAllow:
        async def classify(self, *args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return True

    e, context, model, _ = engine('<say>Давай поговорим.</say>')
    e.activity_request_gate = ActivityRequestGate(LateAllow(), timeout_s=.02)
    result = await e.run_text_turn("Хочу квиз", context)
    assert not result.actions and result.activity_request is None
    assert result.chunks == ("Давай поговорим.",)
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_retired_classification_owners_keep_capacity_until_provider_exit():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    class Resistant:
        async def classify(self, *args):
            nonlocal calls
            calls += 1
            if release.is_set():
                return True
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
            return True

    gate = ActivityRequestGate(Resistant(), timeout_s=.02)
    gate._deadline_calls.limit = 2
    tasks = set()
    try:
        # Owner 1 is explicitly revoked by cancelling its awaiter.
        first = asyncio.create_task(gate.authorize(*request()))
        tasks.add(first)
        await asyncio.wait_for(entered.wait(), .5)
        first.cancel()
        done, _ = await asyncio.wait({first}, timeout=.25)
        assert first in done and first.cancelled()

        # Owner 2 expires naturally; neither result may reach the caller.
        args = request()
        second = asyncio.create_task(gate.authorize(*args))
        tasks.add(second)
        done, _ = await asyncio.wait({second}, timeout=.25)
        assert second in done and second.result() is None
        assert gate.native_worker_snapshot() == {
            "active_jobs": 2, "retired_jobs": 2, "queued_jobs": 0, "job_limit": 2}

        # Busy gate must fail closed without unbounded queued/classifier work.
        assert await gate.authorize(*request()) is None and calls == 2

        release.set()
        for _ in range(50):
            if gate.native_worker_snapshot()["active_jobs"] == 0:
                break
            await asyncio.sleep(.001)
        assert gate.native_worker_snapshot()["active_jobs"] == 0
        assert gate.native_worker_snapshot()["retired_jobs"] == 0
        assert first.cancelled() and second.result() is None

        # A fresh positive result carries only the new exact request.
        fresh = request()
        receipt = await gate.authorize(*fresh)
        assert receipt is not None and activity_request_matches(receipt, *fresh)
        assert not activity_request_matches(receipt, *args)
        assert calls == 3
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_retired_activity_provider_prevents_idle_maintenance(monkeypatch):
    from test_manual_warmup_maintenance import application, post

    release = asyncio.Event()
    entered = asyncio.Event()

    class Resistant:
        async def classify(self, *args):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
            return True

    app, web = await application(monkeypatch)
    assert not app.maintenance_busy()
    gate = ActivityRequestGate(Resistant(), timeout_s=.02)
    app.bounded_s2s.activity_request_gate = gate
    try:
        assert await gate.authorize(*request()) is None
        assert entered.is_set() and app.maintenance_busy()
        assert app.resource_snapshot()["activity_request_async_owners"]["retired_jobs"] == 1
        response = await post(web)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "runtime_busy"
    finally:
        release.set()
        await asyncio.gather(*gate._deadline_calls.jobs, return_exceptions=True)
    assert gate.native_worker_snapshot()["active_jobs"] == 0
    assert not app.maintenance_busy()
