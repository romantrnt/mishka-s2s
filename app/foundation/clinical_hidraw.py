"""Optional single raw HID owner for the exact enrolled Lenovo keyboard.
Discovery has no device open. Alternative owner, not parallel evdev reader.
No automatic activation, permission changes, HID output or semantic dispatch.
Caller owns durable current role generation/admission/old-reader retirement.
"""
from dataclasses import dataclass
import errno, fcntl, hashlib, os, re, stat, threading
from pathlib import Path
from .clinical_usb import ClinicalUSB, Endpoint, value

TARGET='17ef:602d'
DESCRIPTOR_SHA='5d2632c6a469ba4e8c722cfb8750332619605acd433cd38d88329dc5ddad7dae'
HIDIOCGINPUT9=(3<<30)|(9<<16)|(ord('H')<<8)|0x0A
OPEN_FLAGS=os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW|os.O_CLOEXEC

def _deny(reason):raise OSError(errno.ENODEV,reason)
def _id(s):return (s.st_dev,s.st_ino,s.st_rdev)
def _char(s):return stat.S_ISCHR(s.st_mode)
def _node(p,sysdev):
    s=p.lstat()
    if not _char(s) or value(sysdev)!=f'{os.major(s.st_rdev)}:{os.minor(s.st_rdev)}':_deny('char_sysfs_mismatch')
    return _id(s)
def _pathid(p):
    s=p.stat();return (s.st_dev,s.st_ino)

@dataclass(frozen=True)
class RawIdentity:
    # Private actual identity; never expose in diagnostics or telemetry.
    endpoint:Endpoint
    usb_inode:tuple
    interface:Path
    interface_inode:tuple
    hid_parent:Path
    hid_inode:tuple
    event_inode:tuple
    event_sysfs_inode:tuple
    raw_node:Path
    raw_inode:tuple
    raw_sysfs:Path
    raw_sysfs_inode:tuple


def discover_exact_raw(usb:ClinicalUSB, expected:Endpoint)->RawIdentity:
    """Use actual ClinicalUSB role and immutable candidate, no evdev fd needed.
    Deny unknown/duplicate/inaccessible same-interface raw nodes. Sysfs read only.
    """
    if not isinstance(usb,ClinicalUSB) or not isinstance(expected,Endpoint) or usb.roles.get('hid')!=TARGET or TARGET not in usb.approved or usb.require('hid')!=expected:_deny('unverified_enrolled_endpoint')
    parent=expected.parent.resolve(strict=True)
    if parent!=expected.parent or (value(parent/'idVendor').lower(),value(parent/'idProduct').lower())!=('17ef','602d'):_deny('wrong_usb_device')
    if tuple(expected.generation[:3])!=(value(parent/'busnum'),value(parent/'devnum'),parent.stat().st_ino):_deny('usb_generation_changed')
    event=expected.node
    if event.parent!=usb.dev/'input' or not re.fullmatch(r'event\d+',event.name):_deny('wrong_event_node')
    eventclass=usb.sys/'class/input'/event.name
    ev_id=_node(event,eventclass/'dev')
    eventreal=eventclass.resolve(strict=True)
    if tuple(expected.generation[3:])!=(eventreal.stat().st_ino,event.lstat().st_ino):_deny('event_generation_changed')
    q=(eventclass/'device').resolve(strict=True)
    if parent not in q.parents or parent not in eventreal.parents:_deny('wrong_event_parent')
    hs=[p for p in (q,*q.parents) if parent in p.parents and (p/'report_descriptor').is_file()]
    if len(hs)!=1:_deny('hid_parent_ambiguous')
    hid=hs[0]
    ins=[p for p in hid.parents if parent in p.parents and (p/'bInterfaceClass').is_file()]
    if len(ins)!=1:_deny('usb_interface_ambiguous')
    inter=ins[0]
    if inter.parent!=parent or tuple(value(inter/f).lower() for f in ('bInterfaceClass','bInterfaceSubClass','bInterfaceProtocol'))!=('03','01','01') or (inter/'driver').resolve(strict=True).name!='usbhid' or (hid/'driver').resolve(strict=True).name!='hid-generic':_deny('wrong_interface_or_driver')
    with (hid/'report_descriptor').open('rb') as f:desc=f.read(66)
    if len(desc)!=65 or hashlib.sha256(desc).hexdigest()!=DESCRIPTOR_SHA:_deny('descriptor_mismatch')
    rawclass=usb.sys/'class/hidraw'
    if not rawclass.is_dir():_deny('raw_class_missing')
    candidates=[]
    for p in rawclass.glob('hidraw*'):
        if not re.fullmatch(r'hidraw\d+',p.name):continue
        # Any unstable current class link makes this snapshot ambiguous; do not
        # silently skip an unknown same-interface candidate and select another.
        if (p/'device').resolve(strict=True)!=hid:continue
        real=p.resolve(strict=True)
        if hid not in real.parents:_deny('raw_syspath_mismatch')
        n=usb.dev/p.name; ni=_node(n,p/'dev')
        candidates.append((n,ni,real,_pathid(real)))
    if len(candidates)!=1:_deny('raw_missing_or_ambiguous')
    n,ni,real,ri=candidates[0]
    identity=RawIdentity(expected,_pathid(parent),inter,_pathid(inter),hid,_pathid(hid),ev_id,_pathid(eventreal),n,ni,real,ri)
    if usb.require('hid')!=expected:_deny('endpoint_changed_during_discovery')
    return identity

class RawHIDOwner:
    """Retain this object through open, any inflight ioctl and proven close.
    `current_guard()` must be literal True only while actual single raw owner
    (old evdev semantic reader retired), approved enrolled role & generation,
    actual current owner/incarnation remain current **including during a visit**.
    Startup GET has a separately supplied quiet/unprotected predicate. No implied admission.
    """
    def __init__(self,usb:ClinicalUSB, expected:Endpoint, current_guard):
        self.usb=usb;self.expected=expected;self.guard=current_guard
        self.identity=None;self.fd=None;self._lock=threading.Lock()
        self._opened_once=False;self._get_consumed=False;self._close_verified=True
    @property
    def close_verified(self):return self._close_verified and self.fd is None and not self._lock.locked()
    def _guard(self):return callable(self.guard) and self.guard() is True
    def _fd_exact(self):
        if self.fd is None or self.identity is None:return False
        s=os.fstat(self.fd);n=self.identity.raw_node.lstat()
        flags=fcntl.fcntl(self.fd,fcntl.F_GETFL);fdflags=fcntl.fcntl(self.fd,fcntl.F_GETFD)
        return _char(s) and _char(n) and _id(s)==_id(n)==self.identity.raw_inode and (flags&os.O_ACCMODE)==os.O_RDONLY and bool(flags&os.O_NONBLOCK) and bool(fdflags&fcntl.FD_CLOEXEC)
    def current(self):
        try:return self._guard() and self.identity is not None and discover_exact_raw(self.usb,self.expected)==self.identity and self._fd_exact() and self._guard()
        except (OSError,ValueError,RuntimeError,UnicodeError):return False
    def _need_current(self):
        if not self.current():_deny('raw_owner_stale')
    def _close_locked(self):
        if self.fd is None:return self._close_verified
        fd=self.fd;self.fd=None
        # Do not retry close after error (fd may already have been released and reused).
        try:os.close(fd);self._close_verified=True
        except OSError:self._close_verified=False
        return self._close_verified
    def open_owned(self):
        if not self._lock.acquire(False):return False
        try:
            if self._opened_once or not self._guard():return False
            self._opened_once=True
            try:
                self.identity=discover_exact_raw(self.usb,self.expected)
                if not self._guard() or self.identity!=discover_exact_raw(self.usb,self.expected):_deny('raw_owner_changed_before_open')
                self.fd=os.open(self.identity.raw_node,OPEN_FLAGS);self._close_verified=False
                self._need_current();return True
            except (OSError,ValueError,RuntimeError,UnicodeError):
                self._close_locked();return False
        finally:self._lock.release()
    def get_input_once(self,quiet_guard):
        """One actual GET_INPUT_REPORT (potential kernel timeout); keep worker
        until terminal. Not periodic health polling, no synthetic event. Caller
        supplies the separate exact current quiet/no-protected-work startup guard
        both before and after the control transfer. Ordinary packet reads use only
        current owner identity and remain eligible during a real visit.
        """
        if not self._lock.acquire(False):raise OSError(errno.EBUSY,'raw_worker_busy')
        try:
            if self._get_consumed:_deny('control_already_consumed')
            self._need_current()
            if not callable(quiet_guard) or quiet_guard() is not True:_deny('control_startup_guard_denied')
            self._need_current();self._get_consumed=True
            b=bytearray(9)
            try:rc=fcntl.ioctl(self.fd,HIDIOCGINPUT9,b,True)
            finally:
                self._need_current()
                if quiet_guard() is not True:_deny('control_startup_guard_changed')
            if rc!=9 or b[0]!=0:raise OSError(errno.EIO,'control_report_shape')
            return bytes(b),rc
        finally:self._lock.release()
    def read_packet(self):
        """One nonblocking real raw report. None means EAGAIN only, NOT physical
        release. Read larger than the exact 8B data to reject odd/truncated shape.
        Do not log payload; hand only to the same owner tracker.
        """
        if not self._lock.acquire(False):raise OSError(errno.EBUSY,'raw_worker_busy')
        try:
            self._need_current()
            try:
                try:b=os.read(self.fd,64)
                except BlockingIOError as e:
                    if e.errno not in (errno.EAGAIN,errno.EWOULDBLOCK):raise
                    b=None
            finally:self._need_current()
            if b is None:return None
            if len(b)!=8:raise OSError(errno.EIO,'raw_report_shape')
            return b
        finally:self._lock.release()
    def close_owned(self):
        # Never close a descriptor while ioctl/read/open is inflight. A timeout
        # is NOT terminal. Caller must retain object and not create another owner.
        if not self._lock.acquire(False):return False
        try:return self._close_locked()
        finally:self._lock.release()
