"""Focused inert source tests; no device, server, process signal or Windows action."""
from pathlib import Path
from types import SimpleNamespace
import os
import pytest
from app.foundation.audio_terminal_restart import AudioTerminalRestart,Journal,run_server,FAILURE_EXIT,COOLDOWN_MS

class Clock:
    def __init__(self):self.m=1000000;self.w=1798246000000
    def mono_us(self):return self.m
    def wall_ms(self):return self.w
    def add(self,s):self.m+=s*1000000;self.w+=s*1000

def guard(c,incident='1'*32,**kw):
    g=dict(schema=1,phase='terminal_close_unverified',incident_id=incident,failed_directions=['capture'],sampled_mono_us=c.mono_us(),capture_generation=0,hid_generation=1,lighting_fault_generation=0,session_generation=0,known=True,active_visit=False,urgent=False,alerts=False,manual=False,speech=False,canonical_handset='down',canonical_mode='safety_stop',known_unprotected=True,bench_admission_closed=True,audio_released=False,terminal_close_uncertain=True,audio_io_in_flight=False,audio_cleanup_pending=False,local_work_pending=False,pending_writes=0,in_flight=False,firmware_acknowledged=False)
    g.update(kw);return g

def make(tmp_path):
    p=tmp_path/'runtime';p.mkdir(mode=0o700);return Journal(p),Clock()

def test_exact_terminal_once_and_reboot_rearm_only_real_healthy(tmp_path):
    j,c=make(tmp_path);calls=[];r=AudioTerminalRestart(j,lambda:calls.append('exit') or True,owner='a'*64,clock=c)
    assert r.observe(guard(c),terminal_scope=True)=='terminal_observing' and calls==[]
    c.add(5);assert r.observe(guard(c),terminal_scope=True)=='requested' and calls==['exit'] and j.load()[0][-1]['kind']=='intent'
    c.add(5);assert r.observe(guard(c),terminal_scope=True)=='requested' and calls==['exit']
    # Replacement on another WSL boot/process retains the same private journal.
    x=AudioTerminalRestart(j,lambda:calls.append('new_exit') or True,owner='b'*64,clock=c)
    c.add(600);assert x.observe(guard(c,'2'*32),terminal_scope=True)=='spent_wait_new_healthy' and calls==['exit']
    # Actual current physical/capture+output proof caller required. Normal
    # capture worker active in healthy idle does not count as a fault.
    def hg():return guard(c,phase='idle',incident_id=None,failed_directions=[],terminal_close_uncertain=False,bench_admission_closed=False,canonical_mode='idle',audio_io_in_flight=True,local_work_pending=True)
    assert x.observe(hg(),healthy=False)=='spent_wait_new_healthy'
    for _ in range(6):
        assert x.observe(hg(),healthy=True)=='healthy_observing';c.add(5)
    assert x.observe(hg(),healthy=True)=='healthy_closed' and j.load()[0][-1]['kind']=='healthy_closed'
    c.add(1);assert x.observe(guard(c,'2'*32),terminal_scope=True)=='terminal_observing';c.add(5)
    assert x.observe(guard(c,'2'*32),terminal_scope=True)=='requested' and calls==['exit','new_exit']

def test_unknown_protected_pending_and_stale_fail_closed(tmp_path):
    j,c=make(tmp_path);calls=[];r=AudioTerminalRestart(j,lambda:calls.append(1) or True,owner='a'*64,clock=c)
    for patch in ({'active_visit':True},{'urgent':True},{'alerts':True},{'speech':True},{'audio_io_in_flight':True},{'audio_cleanup_pending':True},{'local_work_pending':True},{'pending_writes':1},{'audio_released':True},{'bench_admission_closed':False},{'sampled_mono_us':0},{'known_unprotected':False}):
        assert r.observe(guard(c,**patch),terminal_scope=True)=='not_terminal_safe';c.add(5)
    assert r.observe(guard(c),terminal_scope=False)=='not_terminal_safe';c.add(5)
    assert r.observe(guard(c),terminal_scope=True)=='terminal_observing';c.add(20)
    assert r.observe(guard(c),terminal_scope=True)=='terminal_observing' and not calls and not j.load()[0]

def test_lost_exit_callback_and_corrupt_state_never_replay(tmp_path):
    j,c=make(tmp_path);r=AudioTerminalRestart(j,lambda:False,owner='a'*64,clock=c)
    assert r.observe(guard(c),terminal_scope=True)=='terminal_observing';c.add(5)
    assert r.observe(guard(c),terminal_scope=True)=='reserved_exit_unconfirmed' and j.load()[0][-1]['kind']=='intent'
    c.add(1000);calls=[];x=AudioTerminalRestart(j,lambda:calls.append(1) or True,owner='b'*64,clock=c)
    assert x.observe(guard(c,'2'*32),terminal_scope=True)=='spent_wait_new_healthy' and calls==[]
    p=j.root/'entry-000001.json';p.write_bytes(b'{}');y=AudioTerminalRestart(j,lambda:calls.append(2) or True,owner='c'*64,clock=c)
    assert y.observe(guard(c),terminal_scope=True)=='blocked' and calls==[] and p.read_bytes()==b'{}'

def test_graceful_server_exit_code_only_after_return_cleanup():
    trace=[]
    class Stand:
        _closed=False
        async def aclose(self):trace.append('cleanup');self._closed=True
    class Server:
        started=True
        def run(self):trace.append('run')
    assert run_server(Server(),Stand(),SimpleNamespace(requested=True))==FAILURE_EXIT and trace==['run','cleanup']
    trace.clear();assert run_server(Server(),Stand(),SimpleNamespace(requested=False))==0 and trace==['run','cleanup']
    class Failed(Stand):
        async def aclose(self):trace.append('cleanup_failed');raise RuntimeError('native_close_error')
    assert run_server(Server(),Failed(),SimpleNamespace(requested=True))==FAILURE_EXIT
    with pytest.raises(RuntimeError,match='native_close_error'):run_server(Server(),Failed(),SimpleNamespace(requested=False))
