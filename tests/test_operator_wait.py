"""Bounded full-role long poll of existing observations, never a device command."""
import asyncio
import time

import httpx
import pytest
from app.foundation.config import Settings
from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.stand import create_stand_app
from test_operator_view_login import (ADMIN, LOCAL, OperatorView, client, login,
                                      verifier)  # real local viewer login fixture
from app.foundation.remote_access import PrivateStandGateway


def args(value, wait_ms=800):
    return {"stream": value["stream"], "after": value["cursor"],
            "revision": value["observation_revision"], "wait_ms": wait_ms}


def params(value, wait_ms=800):
    return {"stream": value["stream"], "after": value["cursor"],
            "observation_revision": value["observation_revision"], "wait_ms": wait_ms}


async def registered(monitor, n=1):
    async with asyncio.timeout(2):
        while len(monitor._waiters) != n:
            await asyncio.sleep(.001)


def synthetic_urgent(monitor):
    monitor.state({"mode": "safety_stop", "support_alert_kind": "urgent_safety"},
                  session_id="synthetic-not-for-ui")


@pytest.mark.asyncio
async def test_exact_change_registration_coalesces_and_handles_thread_and_timeout():
    monitor = OperatorMonitor()
    snapshot = monitor.snapshot()
    tasks = [asyncio.create_task(monitor.wait_for_change(**args(snapshot)))
             for _ in range(monitor.MAX_WAITERS)]
    await registered(monitor, monitor.MAX_WAITERS)
    assert not await monitor.wait_for_change(**args(snapshot)), 'bounded registrations'
    # Actual monitor publication from an off-loop reader thread. State plus
    # alert are committed before a sleeping observer may take its next snapshot.
    start = time.monotonic()
    await asyncio.to_thread(synthetic_urgent, monitor)
    assert all(await asyncio.wait_for(asyncio.gather(*tasks), .5))
    assert time.monotonic() - start < .5
    assert not monitor._waiters
    alert = monitor.snapshot(after=snapshot['cursor'], stream=snapshot['stream'])
    assert alert['alert']['kind'] == 'urgent_safety'
    assert alert['observation_revision'] > snapshot['observation_revision']
    assert sum(i['kind'] == 'alert_opened' for i in alert['items']) == 1
    # Change before waiter registration and changed process must return now.
    assert await asyncio.wait_for(monitor.wait_for_change(**args(snapshot)), .15)
    assert await asyncio.wait_for(monitor.wait_for_change(**{**args(alert), 'stream':'old-stream'}), .15)
    stable = asyncio.create_task(monitor.wait_for_change(**args(alert, wait_ms=30)))
    await registered(monitor)
    assert await stable and not monitor._waiters
    cancel = asyncio.create_task(monitor.wait_for_change(**args(alert)))
    await registered(monitor)
    cancel.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancel
    assert not monitor._waiters


@pytest.mark.asyncio
async def test_uncursored_notice_clear_cannot_be_lost_before_registration():
    monitor = OperatorMonitor()
    monitor.state({'mode':'menu_ready','non_critical_alert_kind':'child_complaint',
                   'non_critical_alert_seq':1}, session_id='fixture')
    before = monitor.snapshot()
    monitor.state({'mode':'menu_ready'}, session_id='fixture')
    after = monitor.snapshot()
    assert before['non_critical_alert'] and after['non_critical_alert'] is None
    assert after['cursor'] == before['cursor'], 'uncursored projection change'
    assert after['observation_revision'] > before['observation_revision']
    assert await asyncio.wait_for(monitor.wait_for_change(**args(before)), .15)


@pytest.mark.asyncio
async def test_actual_authenticated_route_does_not_probe_health_while_waiting_and_keeps_old_contract():
    api = create_stand_app(Settings(profile='mock', stand_access_token=ADMIN))
    stand = api.state.stand
    readings = []
    actual = stand.health_snapshot
    def recorded():
        readings.append(time.monotonic())
        return actual()
    stand.health_snapshot = recorded
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test') as anon:
            assert (await anon.get('/stand/operator?wait_ms=800')).status_code == 401
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test',
                                     headers={'x-stand-token': ADMIN}) as c:
            lease = stand.hub.lease_snapshot()
            state = dict(stand.application.last_canonical_state)
            first = await c.get('/stand/operator')
            assert first.status_code == 200 and first.headers['X-Operator-Wait'] == '1'
            assert first.headers['Cache-Control'] == 'no-store'
            snapshot = first.json()
            assert snapshot['alert'] is None and len(readings) == 1
            waiting = asyncio.create_task(c.get('/stand/operator', params=params(snapshot)))
            await registered(stand.operator)
            assert len(readings) == 1, 'no PortAudio/sysfs health work while awaiting publication'
            assert not waiting.done()
            start = time.monotonic()
            synthetic_urgent(stand.operator)
            report = await asyncio.wait_for(waiting, .5)
            print('auth ASGI urgent publication→response ms', round(1000*(time.monotonic()-start), 3))
            assert report.json()['alert']['kind'] == 'urgent_safety' and len(readings) == 2
            assert 'synthetic-not-for-ui' not in report.text
            latest = report.json()
            assert (await c.get('/stand/operator', params={'wait_ms':801})).status_code == 422
            assert (await c.get('/stand/operator', params={'wait_ms':-1})).status_code == 422
            assert (await c.get('/stand/operator', params={'observation_revision':2**53})).status_code == 422
            # The handler gives a normal snapshot plus fallback advisory at capacity.
            holders = [asyncio.create_task(stand.operator.wait_for_change(**args(latest)))
                       for _ in range(stand.operator.MAX_WAITERS)]
            await registered(stand.operator, stand.operator.MAX_WAITERS)
            fallback = await asyncio.wait_for(c.get('/stand/operator', params=params(latest)), .5)
            assert fallback.status_code == 200 and fallback.headers['X-Operator-Wait'] == '0'
            assert fallback.json()['alert']['kind'] == 'urgent_safety'
            for task in holders: task.cancel()
            await asyncio.gather(*holders, return_exceptions=True)
            # Time-based health check still returns at bounded heartbeat absent events.
            t = time.monotonic()
            again = await c.get('/stand/operator', params=params(latest, wait_ms=100))
            assert again.status_code == 200 and time.monotonic()-t >= .095
            assert not stand.operator._waiters
            assert stand.hub.lease_snapshot() == lease
            assert stand.application.last_canonical_state == state
            assert not stand.application._active_audio
    finally:
        await stand.aclose()


@pytest.mark.asyncio
async def test_real_viewer_login_cannot_negotiate_or_observe_technical_wake(verifier):
    api = create_stand_app(Settings(profile='mock', stand_access_token=ADMIN))
    stand = api.state.stand
    gateway = PrivateStandGateway(api, token=ADMIN, allowed_origins=[LOCAL], secure_cookie=False,
                                 allow_api_token=True, operator_view=OperatorView(verifier))
    async def forbidden(**_):
        pytest.fail('status-only role cannot enter full operator wait')
    stand.operator.wait_for_change = forbidden
    try:
        async with client(gateway) as browser:
            assert (await login(browser)).status_code == 303
            a = await browser.get('/stand/operator?wait_ms=800&observation_revision=15')
            assert a.status_code == 200
            assert 'X-Operator-Wait' not in a.headers
            value = a.json()
            assert value['items'] == [] and value['cursor'] == 0
            assert 'observation_revision' not in value
            assert (await browser.get('/stand/operator/session-journal')).status_code == 401
    finally:
        await stand.aclose()
