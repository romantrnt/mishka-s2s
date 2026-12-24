"""Loopback HTTP and same-user abstract socket only, no stand or browser."""
import errno
from pathlib import Path
import http.client
import json
import os
import secrets
import socket
import struct
import threading
import time
import urllib.parse
from types import SimpleNamespace as N

import pytest

from scripts.desk_web import broker as b


def eventually(fn):
    for _ in range(40):
        result=fn()
        if result:return result
        time.sleep(.025)
    raise AssertionError("receipt not observed")


def test_completed_authenticated_deliveries_only_and_no_content(monkeypatch):
    snapshot={"data":{"schema":1,"private":"VISITOR_SENTINEL"},
              "service_log":{"state":"live","observed_unix":time.time(),
                             "rows":[{"message":"PROJECTION_SENTINEL"}]}}
    monkeypatch.setattr(b,"load_geometry",lambda:None)
    with b.Desk(N(read=lambda:snapshot),0) as s:
        threading.Thread(target=s.serve_forever,daemon=True).start()
        def req(method,path,headers=None,body=None):
            h=http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=2)
            h.request(method,path,body,headers or {})
            r=h.getresponse();r.read();out=(r.status,dict(r.getheaders()));h.close();return out
        try:
            for path in ("/","/device-geometry","/snapshot"):
                assert req("GET",path)[0]==401
            assert req("GET","/",{"Host":"not-loopback"})[0]==403
            tick=s.grant();body=urllib.parse.urlencode({"ticket":tick})
            hdr={"Content-Type":"application/x-www-form-urlencoded","Origin":"null"}
            status,headers=req("POST","/unlock",hdr,body)
            assert status==200
            assert req("POST","/unlock",hdr,body)[0]==403
            auth={"Cookie":headers["Set-Cookie"].split(";")[0]}
            assert req("GET","/device-geometry",auth)[0]==503
            assert req("GET","/snapshot",{**auth,"Sec-Fetch-Site":"cross-site"})[0]==403
            assert req("GET","/device.js",auth)[0]==200
            assert req("GET","/snapshot?bad=1",auth)[0]==404
            assert s.receipt.status()["snapshot_gets"]==s.receipt.status()["geometry_gets"]==s.receipt.status()["page_gets"]==0
            s.geometry={"schema":1,"fixture":True}
            for path in ("/","/device-geometry","/snapshot","/snapshot"):
                assert req("GET",path,auth)[0]==200
            report=eventually(lambda:s.receipt.status() if s.receipt.status()["snapshot_gets"]==2 else None)
            assert b._validate_receipt(report)
            assert report["page_gets"]==report["geometry_gets"]==1
            assert report["snapshot_data_seen"] and report["snapshot_service_log_seen"] and report["snapshot_service_log_rows"]==1
            assert all(report[k]>=0 for k in ("page_age_s","geometry_age_s","snapshot_age_s","broker_age_s"))
            out=json.dumps(report)
            for forbidden in (tick,s.key,"VISITOR_SENTINEL","PROJECTION_SENTINEL","Cookie"):
                assert forbidden not in out
            snapshot["service_log"]["observed_unix"]-=60;snapshot["data"]=None
            assert req("GET","/snapshot",auth)[0]==200
            report=eventually(lambda:s.receipt.status() if s.receipt.status()["snapshot_gets"]==3 else None)
            assert not report["snapshot_data_seen"] and not report["snapshot_service_log_seen"] and report["snapshot_service_log_rows"]==0
        finally:s.shutdown()


@pytest.mark.skipif(not hasattr(socket,"SO_PASSCRED"),reason="Linux/WSL kernel credentials")
def test_actual_unix_roundtrip_same_os_user_status_is_not_open():
    name="\0mishka-status-test-"+secrets.token_hex(16)
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as control:
        control.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        control.bind(name);control.settimeout(3)
        receipt=b.Receipt();opened=[]
        t=threading.Thread(target=b.control_once,args=(control,receipt,lambda:opened.append(True)));t.start()
        report=b.request_status(name)
        t.join(3)
        assert not t.is_alive() and not opened
        assert report["available"] and report["page_gets"]==report["geometry_gets"]==report["snapshot_gets"]==0
        assert report["snapshot_age_s"]==-1
    assert b.request_status(name)=={"available":False}


@pytest.mark.skipif(not hasattr(socket,"SO_PASSCRED"),reason="Linux/WSL kernel credentials")
def test_wrong_kernel_uid_and_untrusted_reply_address_are_rejected_without_reply():
    uid=os.getuid()
    good=(socket.SOL_SOCKET,socket.SCM_CREDENTIALS,struct.pack("3i",123,uid,uid))
    other=(socket.SOL_SOCKET,socket.SCM_CREDENTIALS,struct.pack("3i",123,uid+1,uid))
    peer=("\0mishka-web-desk-status-"+str(uid)+"-"+'a'*32).encode()
    calls=[]
    class Fake:
        def __init__(self,msg,anc,flags=0,p=peer):self.args=(msg,anc,flags,p)
        def recvmsg(self,*args):return self.args
        def sendto(self,*args):calls.append(args)
    receipt=b.Receipt()
    status=b._control_packet('status',b.ROOT_SCOPE);open_=b._control_packet('open',b.ROOT_SCOPE);retire=b._control_packet('retire',b.ROOT_SCOPE)
    cases=[Fake(status,[other]),Fake(open_,[other]),Fake(retire,[other]),Fake(status,[good],socket.MSG_CTRUNC),
           Fake(status,[good],p=b"/tmp/untrusted"),Fake(status,[]),Fake(status,[good,other]),Fake(b"open",[good]),Fake(b"status",[good])]
    for case in cases:b.control_once(case,receipt,lambda:calls.append("opened"),begin_retire=lambda:calls.append('retire'),shutdown=lambda:calls.append('shutdown'))
    assert not calls
    b.control_once(Fake(status,[good]),receipt,lambda:calls.append("opened"))
    assert len(calls)==1 and b._validate_receipt(json.loads(calls[0][0]))


def test_status_cli_cannot_start_a_broker(monkeypatch,capsys):
    def forbidden(*args,**kwargs):raise AssertionError("not a read-only status call")
    monkeypatch.setattr(b,"primary_or_signal",forbidden)
    monkeypatch.setattr(b,"load_geometry",forbidden)
    monkeypatch.setattr(b,"launch_windows",forbidden)
    monkeypatch.setattr(b,"request_status",lambda:{"available":False})
    assert b.main(["--status"])==2 and json.loads(capsys.readouterr().out)=={"available":False}


def test_status_projection_rejects_nonfixed_fields_and_wrong_types():
    report=b.Receipt().status()
    assert b._validate_receipt(report)
    for extra in ({"token":"private"},{"page_gets":True},{"snapshot_age_s":"private"},{"snapshot_service_log_rows":121}):
        assert not b._validate_receipt({**report,**extra})


@pytest.mark.skipif(not hasattr(socket,"SO_PASSCRED") or os.getuid()==0,reason="unprivileged Linux/WSL sender")
def test_kernel_does_not_allow_unprivileged_sender_to_forge_uid():
    address="\0mishka-status-cred-test-"+secrets.token_hex(16)
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as receiver, socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sender:
        receiver.bind(address);receiver.settimeout(.2);receiver.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
        with pytest.raises(OSError) as exc:
            sender.sendmsg([b"status"],[(socket.SOL_SOCKET,socket.SCM_CREDENTIALS,struct.pack("3i",os.getpid(),os.getuid()+1,os.getgid()))],0,address)
        # In a one-UID user namespace Linux rejects an unmapped UID as EINVAL.
        # In a host namespace a mapped but unauthorized UID is EPERM.
        if exc.value.errno == errno.EINVAL:
            mapping = [tuple(map(int, row.split())) for row in Path("/proc/self/uid_map").read_text().splitlines()]
            assert not any(start <= os.getuid()+1 < start+count for start, _, count in mapping)
        else:
            assert exc.value.errno == errno.EPERM
        with pytest.raises(TimeoutError):receiver.recvmsg(16,socket.CMSG_SPACE(12))


def test_visibility_receipt_only_updates_on_completed_authenticated_snapshot():
    # A successful bootstrap with unavailable feed is proof of JS startup, not proof of data.
    snapshot={"data":None,"service_log":{"state":"unavailable","rows":[]}}
    with b.Desk(N(read=lambda:snapshot),0) as s:
        threading.Thread(target=s.serve_forever,daemon=True).start()
        def req(headers=(),auth=True,path='/snapshot'):
            h=http.client.HTTPConnection('127.0.0.1',s.server_port,timeout=2)
            h.putrequest('GET',path)
            if auth:h.putheader('Cookie','desk_session='+s.key)
            for k,v in headers:h.putheader(k,v)
            h.endheaders();response=h.getresponse();response.read();status=response.status;h.close();return status
        def marker(phase,visibility):
            return [('X-Desk-Client-Phase',phase),('X-Desk-Client-Visibility',visibility)]
        def received(count):
            return eventually(lambda:s.receipt.status() if s.receipt.status()['snapshot_gets']==count else None)
        try:
            assert req(marker('bootstrap','hidden'),auth=False)==401
            assert req(marker('bootstrap','hidden')+[('Sec-Fetch-Site','cross-site')])==403
            assert req(marker('bootstrap','hidden'),path='/snapshot?x=1')==404
            assert received(0)['snapshot_bootstrap_gets']==0
            assert req(marker('bootstrap','hidden'))==200
            report=received(1)
            assert b._validate_receipt(report) and report['snapshot_client_state_seen']
            assert report['snapshot_client_hidden'] and report['snapshot_client_bootstrap']
            assert report['snapshot_bootstrap_gets']==1 and report['snapshot_follow_gets']==0
            assert not report['snapshot_data_seen'] and not report['snapshot_service_log_seen']
            snapshot['data']={'schema':1};snapshot['service_log']={'state':'live','observed_unix':time.time(),'rows':[]}
            assert req(marker('follow','visible'))==200
            report=received(2)
            assert report['snapshot_follow_gets']==1 and report['snapshot_bootstrap_gets']==1
            assert report['snapshot_client_state_seen'] and not report['snapshot_client_hidden'] and not report['snapshot_client_bootstrap']
            assert report['snapshot_data_seen'] and report['snapshot_service_log_seen']
            for count,headers in enumerate([marker('not-a-marker-SENTINEL','hidden'),marker('bootstrap','unmapped'),[],marker('follow','visible')+[('X-Desk-Client-Phase','bootstrap')]],3):
                assert req(headers)==200
                report=received(count)
                assert b._validate_receipt(report) and not report['snapshot_client_state_seen']
                assert not report['snapshot_client_hidden'] and not report['snapshot_client_bootstrap']
                assert (report['snapshot_bootstrap_gets'],report['snapshot_follow_gets'])==(1,1)
                assert 'SENTINEL' not in json.dumps(report)
            assert not b._validate_receipt({**report,'snapshot_follow_gets':100})
            assert not b._validate_receipt({**report,'snapshot_client_hidden':True})
        finally:s.shutdown()


@pytest.mark.skipif(not hasattr(socket,"SO_PASSCRED"),reason="Linux/WSL kernel credentials")
def test_scoped_observer_never_opens_or_retires_other_checkout():
    name="\0mishka-scope-test-"+secrets.token_hex(16)
    ag=b.checkout_scope('/home/server/ag-mishka');cl=b.checkout_scope('/home/server/mishka-clinical')
    calls=[];receipt=b.Receipt();stopped=threading.Event()
    def launch():calls.append('opened');return True
    def begin():calls.append('retiring');return True
    def halt():calls.append('shutdown');stopped.set()
    control=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
    control.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1);control.bind(name);control.settimeout(.2)
    def serve():
        with control:
            while not stopped.is_set():
                try:b.control_once(control,receipt,launch,scope=ag,begin_retire=begin,shutdown=halt)
                except TimeoutError:pass
    t=threading.Thread(target=serve);t.start()
    try:
        assert b.request_status(name,scope=cl)=={'available':False}
        assert not b.request_action('open',cl,name)
        assert not b.request_action('retire',cl,name)
        assert calls==[] and not stopped.is_set()
        assert b.request_status(name,scope=ag)['available']
        assert b.request_action('open',ag,name) and calls==['opened']
        assert b.request_retirement(ag,name,timeout=3)
        t.join(3)
        assert calls==['opened','retiring','shutdown'] and not t.is_alive()
    finally:stopped.set();t.join(3)


def test_legacy_observer_is_never_signalled_by_scoped_launcher(monkeypatch):
    # No real fixed address: all operations use a private synthetic socket.
    name="\0mishka-legacy-scope-test-"+secrets.token_hex(16)
    monkeypatch.setattr(b,'control_address',lambda uid=None:name)
    calls=[]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as receiver:
        receiver.bind(name);receiver.settimeout(4)
        def loop():
            msg,_=receiver.recvfrom(128);calls.append(msg)
            # Old control implementation recognizes only the exact bare open.
        t=threading.Thread(target=loop);t.start()
        with pytest.raises(RuntimeError,match='scope mismatch or legacy'):
            b.primary_or_signal()
        t.join(4)
        assert calls==[b._control_packet('open',b.ROOT_SCOPE)] and calls[0]!=b'open'
