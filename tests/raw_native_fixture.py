"""Synthetic Lenovo-shaped USB/sysfs with actual local packet FD, never hardware.

Only the synthetic regular event/raw node reports modeled char stat identity;
all exact discovery, role-incarnation checks, FD open/get/read/close paths can
run production clinical_hidraw. A real UNIX datagram FD preserves the native
one-report read boundary. The one modeled GET_INPUT_REPORT is explicit.
No /dev device is opened or permission changed. Existing real PTY lighting
and fake PortAudio/model fixtures are supplied by test_clinical_light_start.
"""
import errno
import fcntl
import hashlib
import os
import socket
import stat
import threading
from pathlib import Path
from types import SimpleNamespace


SPACE_REPORT = bytes((0, 0, 0x2c, 0, 0, 0, 0, 0))
ZERO_REPORT = bytes(8)


def report(*keys):
    assert len(keys) <= 6
    return bytes((0, 0, *keys, *([0] * (6 - len(keys)))))


class RawNativeRig:
    def __init__(self, rig, module, *, baseline=SPACE_REPORT, block_control=False):
        self.rig, self.mod = rig, module
        self.baseline, self.block_control = baseline, block_control
        self.entered, self.release = threading.Event(), threading.Event()
        self.receiver, self.sender = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.receiver.setblocking(False)
        self.sender.setblocking(False)
        self.open_fds = set()
        self.open_count = self.get_count = self.close_count = self.packet_reads = self.poll_eagain = 0
        self.evdev_open_attempts = 0
        self.close_failure = False
        self.read_entered, self.read_release = threading.Event(), threading.Event()
        self.block_next_read = False
        self.real_open, self.real_close, self.real_read, self.real_fstat = os.open, os.close, os.read, os.fstat
        self.real_fcntl, self.real_ioctl, self.real_lstat = fcntl.fcntl, fcntl.ioctl, Path.lstat
        self.raw_rdev, self.ev_rdev = os.makedev(240, 5), os.makedev(13, 67)
        self.parent = rig.parents['hid']
        self.parent.joinpath('idVendor').write_text('17ef')
        self.parent.joinpath('idProduct').write_text('602d')
        rig.usb.roles['hid']='17ef:602d'; rig.usb.approved.add('17ef:602d')
        self.interface=self.parent/'1-1:1.0'
        self.interface.joinpath('bInterfaceSubClass').write_text('01')
        self.interface.joinpath('bInterfaceProtocol').write_text('01')
        self.hid=self.interface/'0003:17EF:602D.0001'
        self.hid.mkdir()
        self.descriptor=b'only-synthetic-descriptor; not-the-native-lenovo-report-payload'.ljust(65,b'!')
        assert len(self.descriptor)==65
        self.hid.joinpath('report_descriptor').write_bytes(self.descriptor)
        for name,path in [('usbhid',self.interface),('hid-generic',self.hid)]:
            target=rig.sys/'drivers'/name; target.mkdir(parents=True,exist_ok=True)
            (path/'driver').symlink_to(target)
        original=self.interface/'input/event3'
        self.eventsys=self.hid/'input/input4/event3'; self.eventsys.parent.mkdir(parents=True)
        original.rename(self.eventsys)
        eventclass=rig.sys/'class/input/event3'; eventclass.unlink(); eventclass.symlink_to(self.eventsys)
        self.eventsys.joinpath('device').symlink_to(self.eventsys.parent)
        self.eventsys.joinpath('dev').write_text('13:67')
        self.eventnode=rig.links['hid'].resolve(strict=True)
        self.rawnode=rig.dev/'hidraw5'; self.rawnode.touch()
        self.rawsys=self.hid/'hidraw/hidraw5'; self.rawsys.mkdir(parents=True)
        self.rawsys.joinpath('device').symlink_to(self.hid)
        self.rawsys.joinpath('dev').write_text('240:5')
        rawclass=rig.sys/'class/hidraw';rawclass.mkdir(parents=True)
        rawclass.joinpath('hidraw5').symlink_to(self.rawsys)
        assert rig.usb.require('hid').node==self.eventnode

    def _modeled_stat(self, p, source):
        # Only the two synthetic nodes are modeled as native char devices.
        values={name:getattr(source,name) for name in ('st_dev','st_ino','st_uid','st_gid','st_size','st_nlink','st_atime','st_mtime','st_ctime')}
        return SimpleNamespace(**values,st_mode=stat.S_IFCHR|0o400,st_rdev=self.raw_rdev if p==self.rawnode else self.ev_rdev)

    def lstat(self, p, *a, **kw):
        s=self.real_lstat(p,*a,**kw)
        return self._modeled_stat(p,s) if p in (self.rawnode,self.eventnode) else s

    def fstat(self, fd):
        if fd in self.open_fds:
            # Positive actual local backing identity, then model enrolled char
            # node as synthetic transport, not a physical OS-device assertion.
            assert os.path.samestat(self.real_fstat(fd),self.real_fstat(self.receiver.fileno()))
            return self._modeled_stat(self.rawnode,self.real_lstat(self.rawnode))
        return self.real_fstat(fd)

    def open(self, path, flags, *a, **kw):
        if str(path) in (str(self.rig.links['hid']),str(self.eventnode)):
            self.evdev_open_attempts+=1
            raise AssertionError('raw owner must not open parallel evdev')
        if str(path)==str(self.rawnode):
            assert flags==self.mod.OPEN_FLAGS
            fd=os.dup(self.receiver.fileno())
            self.open_fds.add(fd);self.open_count+=1
            return fd
        return self.real_open(path,flags,*a,**kw)

    def fcntl(self, fd, op, *a):
        if fd in self.open_fds and op==fcntl.F_GETFL:
            # UNIX datagram fd differs from read-only matched native char fd;
            # model only this file mode, enforce real nonblocking flag below.
            assert self.real_fcntl(fd,op)&os.O_NONBLOCK
            return os.O_RDONLY|os.O_NONBLOCK
        return self.real_fcntl(fd,op,*a)

    def ioctl(self, fd, op, buf, *a):
        if fd in self.open_fds:
            assert op==self.mod.HIDIOCGINPUT9 and len(buf)==9 and a==(True,)
            self.get_count+=1
            if self.block_control:
                self.entered.set();assert self.release.wait(3)
            buf[:]=b'\0'+self.baseline
            return 9
        return self.real_ioctl(fd,op,buf,*a)

    def read(self, fd, size):
        if fd in self.open_fds:
            assert size==64
            if self.block_next_read:
                self.block_next_read=False;self.read_entered.set();assert self.read_release.wait(3)
            try:
                r=self.real_read(fd,size)
            except BlockingIOError:
                self.poll_eagain+=1;raise
            self.packet_reads+=1;return r
        return self.real_read(fd,size)

    def close(self, fd):
        if fd in self.open_fds:
            self.close_count+=1
            if self.close_failure:
                # Deliberately retain real synthetic fd for explicit harness
                # cleanup; runtime must record native retirement unverified.
                raise OSError(errno.EIO,'synthetic_close_unverified')
            self.real_close(fd);self.open_fds.remove(fd);return
        self.real_close(fd)

    def install(self, monkeypatch):
        # Hash exact synthetic descriptor bytes only here; production property
        # validation remains exercised against unmodified discover_exact_raw.
        monkeypatch.setattr(self.mod,'DESCRIPTOR_SHA',hashlib.sha256(self.descriptor).hexdigest())
        monkeypatch.setattr(Path,'lstat',lambda p,*a,**kw:self.lstat(p,*a,**kw))
        monkeypatch.setattr(os,'open',self.open)
        monkeypatch.setattr(os,'fstat',self.fstat)
        monkeypatch.setattr(os,'read',self.read)
        monkeypatch.setattr(os,'close',self.close)
        monkeypatch.setattr(fcntl,'fcntl',self.fcntl)
        monkeypatch.setattr(fcntl,'ioctl',self.ioctl)
        monkeypatch.setenv('MISHKA_CLINICAL_HID_ID','17ef:602d')
        monkeypatch.setenv('MISHKA_USB_IDS',','.join(sorted(self.rig.usb.approved)))

    def interrupt(self, *packets):
        for p in packets:
            assert type(p) is bytes
            self.sender.send(p)

    def dispose(self):
        self.release.set();self.read_release.set()
        for fd in tuple(self.open_fds):
            try:self.real_close(fd)
            except OSError:pass
            self.open_fds.discard(fd)
        self.receiver.close();self.sender.close()
