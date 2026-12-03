import asyncio
from types import SimpleNamespace

import pytest

from app.foundation.api import create_app
from app.foundation.lifecycle import RuntimeState


def run(coro):
    return asyncio.run(coro)


class BlockingManager:
    def __init__(self):
        self.closed = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def warmup(self):
        self.started.set()
        await self.release.wait()
        return {"ok": True, "e2e": {"ok": True}}

    async def close(self):
        self.closed += 1


@pytest.mark.unit
def test_api_lifespan_cancels_pending_warmup_before_manager_close():
    async def scenario():
        manager = BlockingManager()
        app = create_app(application=SimpleNamespace(runtime_manager=manager))
        async with app.router.lifespan_context(app):
            await manager.started.wait()
            assert app.state.lifecycle.snapshot()["state"] == RuntimeState.WARMING_UP.value
        assert manager.closed == 1
        assert app.state.lifecycle.snapshot()["warmup_running"] is False

    run(scenario())


@pytest.mark.unit
def test_api_lifespan_closes_manager_when_startup_dependency_fails():
    async def scenario():
        manager = BlockingManager()

        async def start_idle_monitor():
            raise RuntimeError("idle monitor unavailable")

        application = SimpleNamespace(runtime_manager=manager, start_idle_monitor=start_idle_monitor)
        app = create_app(application=application)
        with pytest.raises(RuntimeError, match="idle monitor unavailable"):
            async with app.router.lifespan_context(app):
                pass
        assert manager.closed == 1
        assert app.state.lifecycle.snapshot()["warmup_running"] is False

    run(scenario())


@pytest.mark.unit
def test_api_without_runtime_manager_fails_closed():
    async def scenario():
        app = create_app(application=object())
        async with app.router.lifespan_context(app):
            snapshot = app.state.lifecycle.snapshot()
            assert snapshot["state"] == RuntimeState.DEGRADED.value
            assert snapshot["ready"] is False
            assert snapshot["reason"] == "runtime:manager_unavailable"

    run(scenario())


@pytest.mark.parametrize('case', ['reader_exception', 'failed_warmup', 'shutdown',
                                  'simulator', 'other_fault', 'restart_failed'])
def test_boot_hid_retry_is_once_after_successful_warmup_and_resets_only_active(case):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        fault = 'input_desynchronized' if case == 'failed_warmup' else (
            'device_disconnected' if case == 'other_fault' else 'reader_exception')
        owner = SimpleNamespace(hardware_mode='simulator' if case == 'simulator' else 'physical',
                                _hid_status={'state': 'starting'})

        async def start_hardware():
            calls.append('start')
            owner._hid_status = {'state': fault if case == 'restart_failed' and calls.count('start') == 2 else 'active'}

        async def reset():
            calls.append('reset')

        async def warmup():
            entered.set()
            await release.wait()
            owner._hid_status = {'state': fault}
            return {'ok': case != 'failed_warmup', 'e2e': {'ok': case != 'failed_warmup'}}

        async def close():
            calls.append('close')

        owner.start_hardware, owner.reset = start_hardware, reset
        owner.runtime_manager = SimpleNamespace(warmup=warmup, close=close)
        app = create_app(application=owner,
                         admission_guard=lambda: owner._hid_status['state'] == 'active')
        async with app.router.lifespan_context(app):
            boot = next(task for task in asyncio.all_tasks() if task.get_name() == 'mishka-boot-hid-recovery')
            await entered.wait()
            if case != 'shutdown':
                release.set()
                await asyncio.wait_for(boot, 1)
                assert calls == (['start', 'start', 'reset'] if case == 'reader_exception'
                                 else ['start', 'start'] if case == 'restart_failed' else ['start'])
                if case == 'reader_exception':
                    # A later runtime fault never reuses this boot-only attempt.
                    owner._hid_status = {'state': fault}
                    await asyncio.sleep(0)
                    assert calls == ['start', 'start', 'reset']
                if case == 'failed_warmup':
                    assert app.state.lifecycle.snapshot()['state'] == RuntimeState.DEGRADED.value
        if case == 'shutdown':
            assert calls == ['start', 'close']
        else:
            assert calls[-1] == 'close'

    run(scenario())
