"""One read-only, scoped WSL subscription shared by local browser consumers."""
from __future__ import annotations

import http.client
import json
import math
import threading
import time
import urllib.request

LIMIT = 16384
FIELDS = frozenset(('schema', 'sampled_unix', 'checkout_scope', 'live_seq', 'uptime_s',
                    'playback_stream', 'runtime', 'boot', 'mode', 'handset', 'usb',
                    'usb_host_recovery', 'hid', 'led', 'writer', 'capture', 'pipeline', 'identity'))
LEGACY_FIELDS=FIELDS-{'identity'}
_IDENTITY_FIELDS=frozenset(('identity_ready','reader_ready','production_ready','synthetic'))

def identity_sample(value=None):
    unknown={'provider':None,**{k:None for k in _IDENTITY_FIELDS}}
    if not isinstance(value,dict) or set(value)!=_IDENTITY_FIELDS|{'provider'} or value.get('provider') not in ('max_json','guest_only'):
        return unknown
    return {'provider':value['provider'],**{k:value[k] if type(value[k]) is bool else None for k in _IDENTITY_FIELDS}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class LiveSource:
    def __init__(self, port, token, scope):
        self.url = f'http://127.0.0.1:{port}/stand/telemetry/events'
        self.token, self.scope = token, scope
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def frames(self):
        request = urllib.request.Request(self.url, headers={'x-stand-token': self.token,
                                                              'Accept': 'text/event-stream'})
        with self.client.open(request, timeout=1.5) as response:
            if response.headers.get_content_type() != 'text/event-stream':
                return
            last = 0
            while True:
                line = response.readline(LIMIT + 1)
                if not line or len(line) > LIMIT:
                    return
                if not line.startswith(b'data: '):
                    if not line.strip() or line.startswith(b':'):
                        continue
                    return
                d = json.loads(line[6:])
                if not isinstance(d, dict) or set(d) not in (FIELDS,LEGACY_FIELDS) or d.get('schema') != 1:
                    return
                if d.get('checkout_scope') != self.scope:
                    return
                seq, stamp = d.get('live_seq'), d.get('sampled_unix')
                if type(seq) is not int or seq <= last or type(stamp) not in (int, float) or not math.isfinite(stamp):
                    return
                last = seq
                d.pop('checkout_scope')
                # Exact legacy schema carries no identity evidence. Never inherit
                # this field from a differently stamped archive sample.
                d['identity']=identity_sample(d.get('identity'))
                yield d


class LiveFeed:
    """Independent of the slow archive/Windows/log collector; no queued frames.

    Subscribers receive the newest observation; a slow or suspended renderer
    drops intermediate observations rather than accumulating stale updates.
    """
    MAX_CLIENTS = 2
    MAX_AGE = .65

    def __init__(self, source):
        self.source = source
        self.cv = threading.Condition()
        self.stop = threading.Event()
        self.clients = 0
        self.serial = 0
        self.sample = None
        self.sample_at = 0.
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.run, name='desk-realtime', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        with self.cv:
            self.cv.notify_all()

    def subscribe(self):
        with self.cv:
            if self.stop.is_set() or self.clients >= self.MAX_CLIENTS:
                return False
            self.clients += 1
            self.cv.notify_all()
            return True

    def unsubscribe(self):
        with self.cv:
            self.clients = max(0, self.clients - 1)
            self.cv.notify_all()

    def _publish(self, sample):
        with self.cv:
            self.serial += 1
            self.sample = sample
            self.sample_at = time.monotonic()
            self.cv.notify_all()

    def run(self):
        backoff=.3
        while not self.stop.is_set():
            with self.cv:
                self.cv.wait_for(lambda: self.stop.is_set() or self.clients > 0)
            if self.stop.is_set():
                return
            got_frame=False
            try:
                frames = self.source.frames()
                try:
                    for d in frames:
                        with self.cv:
                            if self.stop.is_set() or not self.clients:
                                break
                        # Negative wall age is untrusted; monotonic local age below
                        # still guards delayed/repeated delivery after suspension.
                        age = time.time() - d['sampled_unix']
                        if 0 <= age < self.MAX_AGE:
                            got_frame=True;self._publish(d)
                finally:
                    frames.close()
            except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException, urllib.error.URLError):
                pass
            with self.cv:had_sample=self.sample is not None or not self.serial
            if had_sample:self._publish(None)
            backoff=.3 if got_frame else min(3.,backoff*1.6)
            self.stop.wait(backoff)

    def wait(self, previous, timeout=.5):
        with self.cv:
            self.cv.wait_for(lambda: self.stop.is_set() or self.serial != previous, timeout)
            if self.stop.is_set():
                return self.serial, None, False
            at = time.monotonic()
            sample = self.sample if self.sample and at-self.sample_at < self.MAX_AGE else None
            return self.serial, sample, True
