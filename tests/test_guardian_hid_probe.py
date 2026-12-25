"""Only a fresh verified EVIOCGKEY sample may be used, never a fake lift."""
import asyncio
import fcntl
import os
import threading
import time
import pytest

from app.foundation import input_adapters, stand
from app.foundation.input_adapters import KeyboardHIDInputAdapter, observe_verified_on_hook
from test_astra_native_lighting_incident import NativeTTY
from test_clinical_light_start import physical, eventually
from test_clinical_missing_hangup import SyncedReader
from test_clinical_usb import rig, ports
from test_guest_guardian import KEY,BRANCH,prepare,signed


def install_bitmap(monkeypatch,tty,path,*,mode="onhook",block=None):
    """Actual opened local PTY fd, synthetic EVIOCGKEY only."""
    real_open,real_close,real_ioctl=os.open,os.close,fcntl.ioctl
    calls={"opened":[],"closed":[],"ioctl":[]}
    def open_(name,flags,*args,**kw):
        if str(name)==str(path):
            assert flags==os.O_RDONLY|os.O_NONBLOCK
            fd=os.dup(tty.slave);calls["opened"].append(fd)
            return fd
        return real_open(name,flags,*args,**kw)
    def close_(fd):
        if fd in calls["opened"] and len(calls["closed"])<len(calls["opened"]):
            calls["closed"].append(fd)
        return real_close(fd)
    def ioctl_(fd,request,buf,*args):
        if fd in calls["opened"] and request==KeyboardHIDInputAdapter._ev_iocgkey()[0]:
            calls["ioctl"].append(fd)
            if block is not None and len(calls["ioctl"])==1:
                block[0].set();assert block[1].wait(4)
            if mode=="onhook":
                key=KeyboardHIDInputAdapter.KEY_SPACE
                buf[key//8]|=1<<(key%8)
            elif mode=="button":
                key=KeyboardHIDInputAdapter.KEY_SPACE
                buf[key//8]|=1<<(key%8);buf[0]|=1<<2
            return 0
        return real_ioctl(fd,request,buf,*args)
    monkeypatch.setattr(os,"open",open_)
    monkeypatch.setattr(os,"close",close_)
    monkeypatch.setattr(fcntl,"ioctl",ioctl_)
    return calls


@pytest.mark.parametrize("mode,expected,count",[("onhook","onhook",2),("up","not_onhook",1),
                                               ("button","not_onhook",1),("untrusted","unavailable",0)])
def test_verified_read_only_hook_fd_closed(mode,expected,count,monkeypatch):
    tty=NativeTTY();path="/synthetic/guardian-key"
    calls=install_bitmap(monkeypatch,tty,path,mode=mode)
    checks=[]
    def verify(fd):
        assert os.path.samestat(os.fstat(fd),os.fstat(tty.slave))
        checks.append(fd)
        if mode=="untrusted":raise OSError("synthetic wrong descriptor")
    try:
        result=observe_verified_on_hook(path,verify_fd=verify,current=lambda:True)
        assert result.status==expected and result.fd_closed
        assert len(calls["opened"])==len(calls["closed"])==1
        assert len(calls["ioctl"])==count
        assert (result.observed_monotonic is not None)==(expected in {"onhook","not_onhook"})
        if expected=="onhook": assert len(checks)==4
        with pytest.raises(OSError): os.fstat(calls["opened"][0])
    finally:tty.close()


def test_stale_after_one_bitmap_never_reports_onhook(monkeypatch):
    tty=NativeTTY();path="/synthetic/guardian-key"
    calls=install_bitmap(monkeypatch,tty,path)
    try:
        # Current is checked before open, before/after each sample. Revoke
        # only after the first actual bitmap was obtained.
        result=observe_verified_on_hook(path,verify_fd=lambda fd:None,
                                     current=lambda:len(calls["ioctl"])==0)
        assert result.status=="stale" and result.observed_monotonic is None
        assert result.fd_closed and calls["closed"]==calls["opened"]
        assert len(calls["ioctl"])==1
    finally:tty.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked",[False,True])
async def test_real_stand_hid_only_probe_never_opens_output_or_semantic_owner(blocked,rig,ports,monkeypatch,tmp_path):
    keyfile,permit=tmp_path/"key",tmp_path/"permit"
    keyfile.write_bytes(KEY);keyfile.chmod(0o600)
    monkeypatch.setenv("MISHKA_GUARDIAN_REQUIRED","1")
    monkeypatch.setenv("MISHKA_GUARDIAN_KEY_FILE",str(keyfile))
    monkeypatch.setenv("MISHKA_GUARDIAN_PERMIT_FILE",str(permit))
    monkeypatch.setenv("MISHKA_GUARDIAN_BRANCH_SHA256",BRANCH)
    monkeypatch.setattr(stand,"KeyboardHIDInputAdapter",SyncedReader)
    monkeypatch.setattr(SyncedReader,"down",True);monkeypatch.setattr(SyncedReader,"verified",True)
    async with physical(rig,monkeypatch,monitor=False) as (api,owner,tty):
        gate=owner._guardian
        for role in ("lighting","audio"):
            parent=rig.parents[role];(parent/"idProduct").rename(parent/"gone")
        assert not api.state.lifecycle.admits_users()
        key=prepare(gate)
        block=(threading.Event(),threading.Event()) if blocked else None
        calls=install_bitmap(monkeypatch,tty,rig.links["hid"],block=block)
        native_check=rig.usb.check_fd
        def check(role,candidate,fd):
            if role=="hid":
                assert candidate==rig.usb.require("hid")
                assert fd in calls["opened"] and os.path.samestat(os.fstat(fd),os.fstat(tty.slave))
            else:
                native_check(role,candidate,fd)
        monkeypatch.setattr(rig.usb,"check_fd",check)
        try:
            await owner._clinical_hardware_once()
            task=owner._guardian_probe_task
            assert task is not None
            if blocked:
                assert block[0].is_set() and not task.done()
                assert not owner._guardian_probe_released()
                assert not owner._clinical_host_role_released("hid")
                # Host topology changes while the probe still owns its fd.
                # Guest must not open even a dark/output owner behind it.
                parent=rig.parents["lighting"];(parent/"gone").rename(parent/"idProduct")
                await owner._clinical_hardware_once()
                assert owner._guardian_probe_task is task and not task.done()
                assert len(calls["opened"])==1
                assert owner.lighting_serial is None and not ports.opens and owner.input_adapter is None
                block[1].set()
                await asyncio.wait_for(asyncio.shield(task),2.)
                owner._guardian_store_probe_receipt()
                assert owner._guardian_status()["hid_probe_status"]=="unknown"
            else:
                assert task.done() and task.result().fd_closed
                status=owner._guardian_status()
                assert status["hid_probe_status"]=="onhook" and 0<=status["hid_probe_age_ms"]<=2000
                assert status["hid_probe_owner_released"]
                assert len(calls["ioctl"])==2 and calls["opened"]==calls["closed"]
                # Any guest role incarnation change invalidates this exact sample.
                (rig.parents["hid"]/"devnum").write_text("90")
                assert owner._guardian_status()["hid_probe_status"]=="unknown"
                parent=rig.parents["lighting"];(parent/"gone").rename(parent/"idProduct")
            assert owner.input_adapter is None and owner.lighting_serial is None and not ports.opens
            assert not owner.application.canonical_runtime.sessions
            assert not owner.application._active_audio and not api.state.lifecycle.admits_users()
            assert owner._guardian_probe_released()
        finally:
            if block is not None:block[1].set()
            task=owner._guardian_probe_task
            if task is not None and not task.done():
                await asyncio.wait_for(asyncio.shield(task),3.)
            for role in ("lighting","audio"):
                parent=rig.parents[role]
                if (parent/"gone").exists():(parent/"gone").rename(parent/"idProduct")
        # Ordinary fresh native owner is separate and verifies hook again.
        await owner._clinical_hardware_once()
        assert owner.lighting_serial is not None and owner.input_adapter is not None
        assert not api.state.lifecycle.admits_users()
        assert gate.ingest(signed(gate,"open",2,3))
        await owner._clinical_hardware_once()
        assert api.state.lifecycle.admits_users() and not owner.application._active_audio



def test_failed_close_is_never_positive_even_if_last_bitmap_was_down(monkeypatch):
    tty=NativeTTY();path="/synthetic/guardian-key"
    calls=install_bitmap(monkeypatch,tty,path)
    real_close=os.close
    def close_then_fail(fd):
        real_close(fd)
        if fd in calls["opened"]:
            raise OSError("synthetic unverified close")
    monkeypatch.setattr(os,"close",close_then_fail)
    try:
        result=observe_verified_on_hook(path,verify_fd=lambda fd:None,current=lambda:True)
        assert len(calls["ioctl"])==2 and calls["opened"]==calls["closed"]
        assert result.status=="close_unverified" and not result.fd_closed
        assert result.observed_monotonic is None
    finally:
        monkeypatch.setattr(os,"close",real_close)
        tty.close()
