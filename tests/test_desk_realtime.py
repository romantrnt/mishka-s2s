"""Synthetic, actual local stream and projection; never touch a physical stand."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time

import pytest
from app.foundation.desk_realtime import DeskSignal
from app.foundation.desk_telemetry import realtime_projection, CHECKOUT_SCOPE
from scripts.desk_web.live_feed import LiveFeed, LiveSource
from test_server_desk import stand


def decode(packet):
    return json.loads(packet.removeprefix(b'data: '))


@pytest.mark.asyncio
async def test_live_projection_event_wake_and_exact_private_fields():
    s=stand();signal=DeskSignal();signal.METER_INTERVAL=.35
    first=signal.frames(s);second=signal.frames(s);third=signal.frames(s)
    a=decode(await anext(first));await anext(second)
    assert signal.active==2 and a['handset']=='up' and 'private-synthetic' not in json.dumps(a)
    assert 'routes' not in a['pipeline'] and 'recent' not in a['pipeline']
    with pytest.raises(StopAsyncIteration):await anext(third)
    s.application.last_canonical_state['handset']='down'
    # The real state-publish signal interrupts the fallback meter interval.
    start=time.monotonic();signal.notify();b=decode(await asyncio.wait_for(anext(first),timeout=.20))
    assert b['handset']=='down' and b['live_seq']==2 and time.monotonic()-start<.20
    assert b['pipeline']['llm']['generated_tokens']==90 and b['pipeline']['llm']['decode_tok_s']==30
    await first.aclose();await second.aclose();assert signal.active==0 and signal.event is None


@pytest.mark.asyncio
async def test_real_route_requires_exact_auth_and_loopback(monkeypatch):
    import httpx
    from app.foundation.config import Settings
    from app.foundation.stand import create_stand_app
    monkeypatch.setenv('STAND_ACCESS_TOKEN','synthetic-only')
    api=create_stand_app(Settings(profile='mock',stand_access_token='synthetic-only',hardware_mode='simulator'))
    async def once(_):
        data=realtime_projection(stand());data['live_seq']=1
        yield b'data: '+json.dumps(data).encode()+b'\n\n'
    api.state.stand._desk_signal.frames=once
    local=httpx.ASGITransport(app=api,client=('127.0.0.1',5555))
    other=httpx.ASGITransport(app=api,client=('192.0.2.17',5555))
    async with httpx.AsyncClient(transport=local,base_url='http://127.0.0.1') as c:
        assert (await c.get('/stand/telemetry/events')).status_code==401
        r=await c.get('/stand/telemetry/events',headers={'x-stand-token':'synthetic-only'})
        assert r.status_code==200 and r.headers['content-type'].startswith('text/event-stream')
        assert 'private-synthetic' not in r.text and decode(r.content)['checkout_scope']==CHECKOUT_SCOPE
    async with httpx.AsyncClient(transport=other,base_url='http://127.0.0.1') as c:
        assert (await c.get('/stand/telemetry/events',headers={'x-stand-token':'synthetic-only'})).status_code==403


def test_scoped_livefeed_uses_one_upstream_and_latest_frame(monkeypatch):
    connections=[];stopped=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            connections.append((self.path,self.headers.get('x-stand-token')))
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            try:
                for i in range(1,151):
                    if stopped.is_set():break
                    d=realtime_projection(stand());d.update(live_seq=i,handset='up' if i%2 else 'down')
                    self.wfile.write(b'data: '+json.dumps(d).encode()+b'\n\n');self.wfile.flush();time.sleep(.02)
            except OSError:pass
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        live=LiveFeed(LiveSource(server.server_port,'fixture',CHECKOUT_SCOPE));live.start()
        try:
            assert live.subscribe() and live.subscribe() and not live.subscribe()
            deadline=time.monotonic()+2;seq=-1;sample=None
            while sample is None and time.monotonic()<deadline:seq,sample,_=live.wait(seq,.1)
            assert sample is not None and 'checkout_scope' not in sample and sample['live_seq']==1
            time.sleep(.16);new,d,_=live.wait(seq,.1);assert new>seq+3 and d['live_seq']>sample['live_seq']+3
            assert connections==[('/stand/telemetry/events','fixture')]
            # Wrong scope refuses every frame; no stale sample retained.
            wrong=LiveSource(server.server_port,'fixture','0'*32)
            assert list(wrong.frames())==[]
        finally:
            live.unsubscribe();live.unsubscribe();live.close();stopped.set();server.shutdown();t.join();live.thread.join(2)
        assert not live.thread.is_alive()


def test_slow_auxiliary_collection_does_not_block_archive_feed():
    from scripts.desk_web.broker import Feed
    from types import SimpleNamespace as N
    started=threading.Event();release=threading.Event()
    class Win:
        def start(self):pass
        def close(self):pass
        def sample(self):return 0,None
    def slow_host(_):started.set();release.wait(3)
    source=N(read=lambda:(projection(stand()),None))
    host=N(read=slow_host,gpu_line='—')
    feed=Feed(source,Win(),host)
    from app.foundation.desk_telemetry import projection
    feed.start()
    try:
        assert started.wait(1)
        until=time.monotonic()+1
        while time.monotonic()<until and not feed.read().get('data'):time.sleep(.02)
        assert feed.read().get('data') is not None and not release.is_set()
    finally:release.set();feed.close();feed.thread.join(2);feed.aux_thread.join(2)
