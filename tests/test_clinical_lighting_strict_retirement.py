"""Actual local POSIX PTY owner proof; no physical USB/device actions."""
import asyncio
import errno
import os
import pty
import threading
import time
import weakref
from pathlib import Path

import pytest

from app.foundation.hardware import PosixSerialTransport
from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput
from app.foundation.lighting_role_recovery import incarnation, terminal_settled
from test_native_owner_fault_history import stand_fixture, endpoint


def wait(predicate, timeout=1.5):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate(): return
        time.sleep(.005)
    raise AssertionError('condition timeout')


@pytest.fixture
def port():
    master,slave=pty.openpty()
    path=os.ttyname(slave)
    transport=PosixSerialTransport(path)
    serial=SerialLightingAdapter(path,transport=transport)
    # Exact test PTY (not a device); same explicit enrolled verifier seam.
    def verify(fd): assert os.path.samestat(os.fstat(fd),os.stat(path))
    serial.verify_fd=transport.verify_fd=verify
    try:
        yield serial,transport
    finally:
        try:serial.close()
        except (OSError,ConnectionError,TimeoutError):pass
        os.close(master);os.close(slave)


def test_native_close_joins_same_rx_before_reopen(port):
    serial,t=port
    serial.open();old=serial._drain_thread
    assert old.is_alive() and not serial.native_release_verified()
    serial.reconnect()
    assert not old.is_alive() and serial._drain_thread is not old and serial.is_ready()
    assert t.fd is not None and not t.native_close_verified
    serial.close()
    assert serial.native_release_verified() and t.fd is None and not serial._drain_thread
    assert serial.diagnostics()['native_retirement']==dict(rx_terminal=True,fd_close_verified=True,close_uncertain=False)


def test_blocked_rx_retains_fd_and_no_reopen_until_terminal(port,monkeypatch):
    serial,t=port
    entered=threading.Event();release=threading.Event()
    real=t.read_available
    def blocked(*,max_bytes=None):
        entered.set();assert release.wait(2)
        return b''
    monkeypatch.setattr(t,'read_available',blocked)
    serial.open();fd=t.fd;old=serial._drain_thread
    try:
        assert entered.wait(1)
        with pytest.raises(TimeoutError):serial.close()
        assert t.fd==fd and serial._drain_thread is old and old.is_alive()
        assert not serial.native_release_verified()
        with pytest.raises(ConnectionError):serial.open()
        assert t.fd==fd and serial._drain_thread is old
        release.set();wait(lambda:not old.is_alive())
        serial.close()
        assert t.fd is None and serial.native_release_verified()
    finally:release.set();monkeypatch.setattr(t,'read_available',real)


def test_os_close_error_is_sticky_and_never_reuses_fd(port,monkeypatch):
    serial,t=port;serial.open();fd=t.fd;real=os.close;calls=[]
    def failed(n):
        if n==fd:
            calls.append(n);raise OSError(errno.EIO,'PRIVATE_CLOSE')
        return real(n)
    try:
        with monkeypatch.context() as m:
            m.setattr(os,'close',failed)
            with pytest.raises(OSError):serial.close()
            assert t.fd is None and not serial.native_release_verified()
            assert serial.diagnostics()['native_retirement']==dict(rx_terminal=True,fd_close_verified=False,close_uncertain=True)
            with pytest.raises(ConnectionError):serial.close()
            with pytest.raises(ConnectionError):serial.open()
            assert calls==[fd]
            # Existing host role barrier must not trust the nulled Python fd.
            s=stand_fixture();s.lighting_serial=serial
            s.lighting_output.diagnostics=lambda:dict(backend='serial',closed=True,pending_batches=0,
                                                      in_flight=False,writer_draining=False)
            assert not s._clinical_host_role_released('lighting')
    finally:
        # Inert injected close error deliberately did not close this *test* fd.
        real(fd)


def test_native_rx_bounded_even_when_legacy_debug_floods(port,monkeypatch):
    serial,t=port
    # Open only the synthetic PTY and exercise actual bounded POSIX drain.
    t.open();fd=t.fd;real=os.read;calls=[]
    try:
        def flood(n,size):
            if n==fd:
                calls.append(size);return b'x'*size
            return real(n,size)
        monkeypatch.setattr(os,'read',flood)
        assert len(t.read_available(max_bytes=16384))==16384
        assert calls==[4096]*4
    finally:t.close()


@pytest.mark.asyncio
async def test_real_terminal_dark_and_close_receipt_survive_rebind(port):
    serial,t=port;serial.open()
    s=stand_fixture();s._usb=object()
    s.lighting_serial=serial
    ep=endpoint(7);s._native_fault_light_binding=(weakref.ref(serial),ep)
    out=PhysicalLightingOutput(serial,auto_dark_recovery=True,on_fault=s._on_lighting_fault)
    s.lighting_output=out
    try:
        out._external_fault({'stage':'serial_read','exception_type':'OSError',
                            'cause_type':'OSError','errno':errno.EIO})
        wait(lambda:terminal_settled(out.diagnostics()))
        assert await s._retire_lighting_ports(out,serial)
        assert s._clinical_host_role_released('lighting')
        row=s._native_fault_history.snapshot()[0]
        assert row['instance_sha256']==incarnation(ep) and row['owner_generation']==1
        terminal=row['retirement']
        assert terminal['native_rx_terminal'] is True and terminal['native_fd_close_verified'] is True
        assert terminal['native_close_uncertain'] is False
        assert terminal['output_closed'] is True and terminal['writer_draining'] is False
        assert terminal['pending_batches']==0 and terminal['in_flight'] is False
        assert terminal['terminal_dark_status']=='host_dark_written' and terminal['host_dark_written'] is True
        assert terminal['firmware_acknowledged'] is False and row['errno']==errno.EIO
        # Current old object can be dropped only after its exact local proof.
        s.lighting_serial=None
        assert s._clinical_host_role_released('lighting')
        assert s._native_fault_history.snapshot()[0]==row
    finally:
        out.close();serial.close()
