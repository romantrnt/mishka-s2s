"""One physical observation per snapshot; malformed or mock reports are not live recovery."""
import asyncio
import pytest
from app.foundation.lifecycle import StartupLifecycle


async def good():
    return {"ok": True, "e2e": {"ok": True}}


def test_one_live_observation_per_response_is_not_a_cross_request_cache():
    observed = []
    def sensor():
        observed.append(None)
        return len(observed) == 1
    async def run():
        lifecycle = StartupLifecycle(admission_guard=sensor)
        await lifecycle.run_now(good)
        for expected in (True, False):
            result = lifecycle.snapshot()
            assert [result[k] for k in ("ready", "readiness", "user_available")] == [expected] * 3
        assert len(observed) == 2
    asyncio.run(run())


@pytest.mark.parametrize("malformed", [None, [], {"ok": "yes", "e2e":{"ok":True}},
                                        {"ok":True, "e2e":None}])
def test_bad_provider_report_fails_closed_and_can_recover(malformed):
    async def run():
        lifecycle = StartupLifecycle()
        async def broken(): return malformed
        result = await lifecycle.run_now(broken)
        assert result == {"ok": False, "reason": "invalid_warmup_result"}
        assert lifecycle.snapshot()["state"] == "DEGRADED"
        assert not lifecycle.snapshot()["warmup_running"] and not lifecycle.admits_users()
        await lifecycle.run_now(good)
        assert lifecycle.admits_users()
    asyncio.run(run())


@pytest.mark.parametrize("report", [None, {"ok": True}, {"ok": True, "e2e": None},
                                {"ok":True,"mock":True,"e2e":{"ok":True}},
                                {"ok":True,"e2e":{"ok":False}}])
def test_recovery_indicator_requires_the_same_healthy_end_to_end_gate(report):
    async def run():
        lifecycle = StartupLifecycle()
        n = await lifecycle.begin_recovery("test", "synthetic")
        assert lifecycle.finish_recovery(n, report)
        state = lifecycle.snapshot()
        assert (state["state"], state["recovery"]["state"], state["ready"]) == ("DEGRADED","degraded",False)
        n = await lifecycle.begin_recovery("retry", "synthetic")
        assert lifecycle.finish_recovery(n, await good())
        state = lifecycle.snapshot()
        assert (state["state"], state["recovery"]["state"], state["ready"]) == ("READY","ready",True)
    asyncio.run(run())
