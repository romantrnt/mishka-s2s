"""Read-only CLI; no real sockets, child data, model, or hardware."""
import io
import json
import sys
import urllib.error

import pytest

from deploy.clinical import boot


TOKEN = "synthetic_credential_only"


class Response(io.BytesIO):
    def __init__(self, payload, *, cache="no-store", code=200):
        self.status = code
        self.headers = {"Cache-Control": cache}
        super().__init__(payload if isinstance(payload, bytes) else json.dumps(payload).encode())


@pytest.fixture
def wiring(monkeypatch):
    def fail_live(*args, **kwargs):
        pytest.fail("opt-in checker tried to launch or mutate")
    monkeypatch.setattr(boot, "exclusive", fail_live)
    monkeypatch.setattr(boot.os, "execve", fail_live)
    owner = [(1234, 234567), (1234, 234567)]
    hits = []
    config = {
        "payload": {"health": {"venue_context": "clinical", "hardware_mode": "physical"},
                    "feature_readiness": {"own_story_6": {"state": "ready", "receipt": "loaded", "ready": True}},
                    "ignored": "fixture secret path credentials or clinical trace must not be printed"},
        "error": None, "cache": "no-store",
    }
    def owner_id():
        event = owner.pop(0)
        if isinstance(event, Exception):
            raise event
        return event
    class Client:
        def open(self, request, *, timeout):
            assert request.full_url == "http://127.0.0.1:18025/stand/diagnostics"
            assert request.get_header("X-stand-token") == TOKEN
            assert timeout == 8
            hits.append(request.selector)
            if config["error"]:
                raise urllib.error.HTTPError(request.full_url, config["error"], TOKEN, {},
                                              io.BytesIO(b"private response must not be printed"))
            return Response(config["payload"], cache=config["cache"])
    def builder(proxy, redirects):
        assert proxy.proxies == {}
        assert redirects.redirect_request(None,None,None,None,None,None) is None
        return Client()
    monkeypatch.setattr(boot, "_story_owner_id", owner_id)
    monkeypatch.setattr(boot.urllib.request, "build_opener", builder)
    monkeypatch.setattr(boot, "profile", lambda: {"STAND_ACCESS_TOKEN":TOKEN})
    return config, owner, hits


def call(monkeypatch, capsys, expected, code=3, extra=()):
    monkeypatch.setattr(sys,"argv",["boot.py","verify-story",*extra])
    assert boot.main()==code
    out, err = capsys.readouterr()
    assert not err
    assert json.loads(out)=={
        "story_postboot":expected,"ready":code==0,
        "source_revision_verified":False,"receipt_rotation_verified":False,
    }


def test_valid_live_status_is_not_exact_release_or_rotation(wiring, monkeypatch, capsys):
    _, remaining, hits = wiring
    call(monkeypatch,capsys,"runtime_ready_revision_unverified",0,("--previous-pid","999"))
    assert not remaining and hits==["/stand/diagnostics"]


@pytest.mark.parametrize("state,receipt", [
    ("receipt_missing","missing"),
    ("receipt_not_current","loaded"),  # Includes renewed on disk with expired in-memory owner.
    ("awaiting_verification","loaded"),
    ("private_pcm_unavailable","loaded"),
    ("dependency_not_capable","loaded"),
])
def test_only_live_status_counts_and_standard_health_cannot_replace_it(wiring,monkeypatch,capsys,state,receipt):
    config,_,hits=wiring
    config["payload"]["health"].update(status="ready",physical_hardware_ready=True)
    config["payload"]["feature_readiness"]["own_story_6"]={"state":state,"receipt":receipt,"ready":False}
    call(monkeypatch,capsys,state)
    assert hits==["/stand/diagnostics"]


def test_still_same_old_process_can_fail_even_before_expiry(wiring,monkeypatch,capsys):
    _,_,hits=wiring
    call(monkeypatch,capsys,"previous_owner_still_running",extra=("--previous-pid","1234"))
    assert not hits


@pytest.mark.parametrize("code,expected", [(401,"stand_auth_mismatch"),(403,"stand_auth_mismatch"),
                                            (302,"feature_status_unavailable"),(503,"feature_status_unavailable")])
def test_auth_mismatch_redirect_and_errors_do_not_leak(wiring,monkeypatch,capsys,code,expected):
    config,_,hits=wiring
    config["error"]=code
    call(monkeypatch,capsys,expected)
    assert hits==["/stand/diagnostics"]


@pytest.mark.parametrize("owner,expected,hits", [
    ([RuntimeError("private path")],"clinical_listener_not_proven",False),
    ([(1234,234567),(1234,234568)],"owner_changed",True),  # Reused PID, different start ticks.
    ([(1234,234567),(1244,234567)],"owner_changed",True),
    ([(1234,234567),FileNotFoundError("private path")],"owner_changed",True),
])
def test_wrong_replaced_or_unbound_owner_does_not_get_credit(wiring,monkeypatch,capsys,owner,expected,hits):
    _,remaining,requests=wiring
    remaining[:]=owner
    call(monkeypatch,capsys,expected)
    assert bool(requests)==hits


@pytest.mark.parametrize("scenario,expected", [
    ("missing","feature_status_unavailable"),
    ("no_store_missing","feature_status_unavailable"),
    ("malformed","feature_status_unavailable"),
    ("oversized","feature_status_unavailable"),
    ("wrong_venue","clinical_identity_unproven"),
    ("wrong_hardware","clinical_identity_unproven"),
    ("bogus_state","feature_status_invalid"),
    ("live_claim_wrong_receipt","feature_status_invalid"),
    ("state_conflicts_with_ready","feature_status_invalid"),
    ("numeric_ready","feature_status_invalid"),
])
def test_only_exact_sanitized_status_can_pass(wiring,monkeypatch,capsys,scenario,expected):
    config,_,_=wiring
    body=config["payload"]
    status=body["feature_readiness"]["own_story_6"]
    if scenario=="missing": del body["feature_readiness"]
    elif scenario=="no_store_missing": config["cache"]=""
    elif scenario=="malformed": config["payload"]=b"<not-json>"
    elif scenario=="oversized": config["payload"]=b" "*2_000_001
    elif scenario=="wrong_venue": body["health"]["venue_context"]="expo"
    elif scenario=="wrong_hardware": body["health"]["hardware_mode"]="simulator"
    elif scenario=="bogus_state": status["state"]="secret-sentinel payload"
    elif scenario=="live_claim_wrong_receipt": status["receipt"]="missing"
    elif scenario=="state_conflicts_with_ready": status["state"]="awaiting_verification"
    elif scenario=="numeric_ready": status["ready"]=1
    call(monkeypatch,capsys,expected)


def test_owner_identity_reads_linux_start_field_with_weird_comm(tmp_path,monkeypatch):
    root=tmp_path/"synthetic-site"
    proc_root=tmp_path/"proc"
    proc=proc_root/"1234"
    proc.mkdir(parents=True); root.mkdir()
    (root/"physical.pid").write_text("1234")
    (proc/"cwd").symlink_to(root)
    (proc/"cmdline").write_bytes(b"python\0"+str(root/"scripts/run_stand.py").encode()+b"\0")
    (proc/"fd").mkdir()
    (proc/"fd/1").symlink_to("socket:[1234]")
    (proc/"net").mkdir()
    header="sl local_address rem_address st tx rx tr tm retr inode\n"
    (proc/"net/tcp").write_text(header+"0: 00000000:4669 remote 0A x x x x x 1234\n")
    (proc/"net/tcp6").write_text(header)
    (proc/"ns").mkdir()
    (proc/"ns/net").touch()
    (proc_root/"self/ns").mkdir(parents=True)
    (proc_root/"self/ns/net").symlink_to(proc/"ns/net")
    monkeypatch.setattr(boot,"ROOT",root)
    ns = (proc/"ns/net").stat()
    for ticks in (234567,234568):
        (proc/"stat").write_text("1234 (test ) name) S "+ "0 "*18+str(ticks)+" 0\n")
        assert boot._story_owner_id(proc_root)==(1234,ticks,(ns.st_dev,ns.st_ino),(0,1234))
    (proc/"cmdline").write_text("different.py")
    with pytest.raises(RuntimeError):
        boot._story_owner_id(proc_root)
