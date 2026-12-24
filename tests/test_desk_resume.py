"""Isolated observer source liveness; all processes/USB inputs are fixtures."""
import json
import sys
import time
from types import SimpleNamespace as N
import threading

from scripts import desk_host
from scripts.desk_web import broker as b


def eventually(fn,timeout=4):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        v=fn()
        if v:return v
        time.sleep(.025)
    raise AssertionError('condition not reached')


def test_owned_native_sampler_restarts_after_stalled_pipe(monkeypatch):
    # A real POSIX child speaks one valid sample, then stops emitting.
    monkeypatch.setattr(desk_host,'SHELL',sys.executable)
    monkeypatch.setattr(desk_host,'collector_command',lambda:[sys.executable,'-u','-'])
    monkeypatch.setattr(desk_host,'collector_source',lambda:b'import time,json\nprint(json.dumps({"v":1,"cpu":3}),flush=True)\ntime.sleep(30)\n')
    monkeypatch.setattr(desk_host.WindowsHost,'IDLE_TIMEOUT',.5)
    monkeypatch.setattr(desk_host.WindowsHost,'RETRY_DELAY',.1)
    host=desk_host.WindowsHost();host.start()
    try:
        eventually(lambda:host.sample()[0]>=1)
        first=host.proc
        eventually(lambda:host.sample()[0]>=2)
        assert host.proc is not first and first.poll() is not None
        assert host.sample()[1][1]['cpu']==3
    finally:
        host.close()
        host.thread.join(3)
    assert not host.thread.is_alive()


def test_parked_broker_wakes_on_auth_read_without_waiting_for_full_sleep():
    class Source:
        def read(self):return {'schema':1,'sampled_unix':time.time()},None
    class Win:
        def start(self): pass
        def close(self): pass
        def sample(self): return 1,None
    host=N(read=lambda _:None,gpu_line='—')
    feed=b.Feed(Source(),Win(),host)
    feed.last_read=time.monotonic()-60
    feed.start()
    try:
        eventually(lambda:feed.parked)
        start=time.monotonic()
        first=feed.read()
        assert first['data'] is None
        eventually(lambda:feed.read().get('data'),timeout=1.5)
        assert time.monotonic()-start<1.5
        snapshot=feed.read()
        assert snapshot['snapshot_age_s']<1.5 and snapshot['data_age_s']<1.5
    finally:
        feed.close();feed.thread.join(3)


def test_source_repeated_snapshot_expires_without_marking_it_live(monkeypatch):
    from scripts import stand_desk
    import io
    data={name:{} for name in ('pipeline','capture','hid','writer','usb')}
    data.update(schema=1,sampled_unix=30.)
    source=stand_desk.Source(18025,'fixture')
    source.client=N(open=lambda *a,**k:io.BytesIO(json.dumps(data).encode()))
    times=iter([10.,14.,17.,18.]);monkeypatch.setattr(stand_desk.time,'monotonic',lambda:next(times))
    assert source.read()[0] is not None
    assert source.read()[0] is not None
    assert source.read()==(None,'source sample stale')
    data['sampled_unix']=38.
    assert source.read()[0] is not None


def test_source_rejects_other_checkout_and_legacy_when_installed(monkeypatch):
    from scripts import stand_desk
    from app.foundation.desk_scope import checkout_scope
    import io
    a=checkout_scope('/home/server/ag-mishka');c=checkout_scope('/home/server/mishka-clinical')
    assert a!=c and len(c)==32 and '/home' not in c
    data={name:{} for name in ('pipeline','capture','hid','writer','usb')}
    data.update(schema=1,sampled_unix=30.,checkout_scope=a)
    source=stand_desk.Source(18025,'same-fixture-token',scope=c)
    remote=stand_desk.Source(18025,'same-fixture-token')
    source.client=remote.client=N(open=lambda *a,**k:io.BytesIO(json.dumps(data).encode()))
    assert source.read()==(None,'stand checkout mismatch')
    assert remote.read()[0] is not None
    data.pop('checkout_scope');assert source.read()==(None,'stand checkout mismatch')
    data['checkout_scope']=c;out,err=source.read()
    assert err is None and out is not None and 'checkout_scope' not in out
