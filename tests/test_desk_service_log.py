"""Private service-file reader; all test content is synthetic."""
import os
import time

from scripts.desk_service_log import ServiceLog, FILENAME, MAX_READ, MAX_ROWS, project_line


def make(tmp_path,content=b""):
    runtime=tmp_path/"runtime";runtime.mkdir(mode=0o700)
    path=runtime/FILENAME;path.write_bytes(content);path.chmod(0o600)
    return ServiceLog(tmp_path),path


def test_templates_keep_actual_timing_and_severity_no_private_values():
    cases=[
        (b"INFO:     token_received token_index=17 chars=4", "token_received token_index=17 chars=4"),
        (b"WARNING:  physical_event type=ButtonPressed button=6 reason=privateName mode=dialogue_listening handset=up interaction_idle=False",
         "physical_event type=ButtonPressed button=6 reason=omitted mode=dialogue_listening handset=up interaction_idle=False"),
        (b"INFO:     audio_ready provider=c21 chunk_index=3 token=45176 sample_rate=24000 samples=5400 native_streaming=True",
         "audio_ready provider=c21 chunk_index=3 sample_rate=24000 samples=5400 native_streaming=True"),
        (b'INFO:     127.0.0.1:56000 - "GET <redacted> HTTP/1.1" 503 Service Unavailable',"HTTP GET 503"),
        (b"INFO:     Uvicorn running on http://0.0.0.0:18025 (Press CTRL+C to quit)","Uvicorn HTTP listener ready"),
        (b"INFO:     Started server process [12345]","Started server process"),
    ]
    for raw,expected in cases:
        row=project_line(raw,150.)
        assert row["message"]==expected
        assert row["observed_unix"]==150. and row["source_unix"] is None
        assert row["severity"]==raw.decode().split(":")[0]
    row=project_line(b"2026-12-24T11:40:00Z INFO: Application startup complete.",160.)
    assert row["source_unix"]==1798112400.0 and row["observed_unix"]==160.


def test_unknown_lines_and_hostile_fields_never_leave_observer():
    hostile=[
        b"INFO: Child said SECRET",
        b"INFO: tts_started provider=secret-child-name chunk_index=3",
        b"INFO: token_received token_index=7 chars=3 raw_text=SECRET",
        b"INFO: token_received token_index=123 auth_token=secret",
        b"INFO: audio_ready token=SECRET",
        b"INFO: playback_finished chunk_index=7 token=SECRET",
        b"INFO: physical_event type=ButtonPressed button=6 reason=secret mode=SECRET handset=up interaction_idle=False",
        b'INFO: 127.0.0.1:56000 - "GET /private/session/SECRET HTTP/1.1" 503 Service Unavailable',
        b"ERROR: exception SECRET /home/user/private token=x",
        b"INFO: \x1b[2JApplication startup complete.",
        b"INFO: token_received token_index=7 chars=7 token_index=8",
        b"INFO: token_received chars=1000000000000000000000000000000",
        b'INFO: {"event":"token_received","child":"PRIVATE"}',
        b'INFO: 127.0.0.1:56000 - "GET <redacted> HTTP/1.1" 200 OK',
        b"UNKNOWN",
    ]
    assert all(project_line(line,0) is None for line in hostile)


def test_partial_line_follow_stable_generation_and_exactly_once(tmp_path):
    r,p=make(tmp_path,b"INFO: token_received token_index=1 chars=2")
    first=r.poll();assert first["rows"]==[] and first["generation"]==1
    with p.open("ab") as f:f.write(b"\nINFO: Private visitor text SECRET\nWARNING: dialogue_listening_light_failed\n")
    second=r.poll();assert len(second["rows"])==2 and second["filtered"]==1
    assert [row["seq"] for row in second["rows"]]==[1,2]
    assert r.poll()["rows"]==second["rows"]
    assert str(second).find("SECRET")==-1


def test_same_inode_fast_truncate_and_rewrite_then_rotation(tmp_path):
    r,p=make(tmp_path,b"INFO: token_received token_index=1 chars=2\n")
    first=r.poll();assert len(first["rows"])==1
    with p.open("wb") as f:f.write(b"INFO: Application startup complete.\n"+b"INFO: Waiting for application startup.\n"*10)
    next_=r.poll();assert next_["rotations"]==1 and next_["generation"]==2
    assert next_["rows"][0]["message"]=="Application startup complete."
    assert first["rows"][0] not in next_["rows"]
    p.rename(p.with_suffix(".old"));p.write_bytes(b"INFO: Shutting down\n");p.chmod(0o600)
    final=r.poll();assert final["generation"]==3 and final["rotations"]==2
    assert [row["message"] for row in final["rows"]]==["Shutting down"]
    assert final["rows"][0]["seq"]>next_["rows"][-1]["seq"]


def test_bounded_initial_backlog_large_lines_and_ring(tmp_path):
    body=b"PRIVATE="+b"x"*(MAX_READ*2)+b"\n"+b"INFO: Application startup complete.\n"*300
    r,p=make(tmp_path,body)
    out=r.poll()
    assert out["skipped_bytes"]>MAX_READ and len(out["rows"])==MAX_ROWS
    assert all(row["message"]=="Application startup complete." for row in out["rows"])
    assert "PRIVATE" not in repr(out)
    with p.open("ab") as f:f.write(b"INFO: "+b"z"*3000+b"\nINFO: Shutting down\n")
    n=r.poll()
    assert n["rows"][-1]["message"]=="Shutting down" and n["filtered"]>=1


def test_unavailable_symlink_fifo_hardlink_and_world_readable(tmp_path):
    r,p=make(tmp_path,b"INFO: Application startup complete.\n")
    assert r.poll()["state"]=="live"
    p.chmod(0o644);assert r.poll()["state"]=="unavailable" and not r.poll()["rows"]
    p.chmod(0o600);p.rename(tmp_path/"private")
    p.symlink_to(tmp_path/"private")
    assert r.poll()["state"]=="unavailable"
    p.unlink();os.mkfifo(p,0o600)
    assert r.poll()["state"]=="unavailable"
    p.unlink();os.link(tmp_path/"private",p)
    assert r.poll()["state"]=="unavailable"
    assert ServiceLog.installed().poll()["state"]=="not_installed"


def test_reject_runtime_directory_symlink(tmp_path):
    orig=tmp_path/"other";orig.mkdir();p=orig/FILENAME;p.write_bytes(b"INFO: Shutting down\n");p.chmod(0o600)
    (tmp_path/"runtime").symlink_to(orig)
    out=ServiceLog(tmp_path).poll()
    assert out["state"]=="unavailable" and out["rows"]==[]


def test_truncate_during_read_discards_mixed_snapshot(tmp_path,monkeypatch):
    r,p=make(tmp_path,b"INFO: Application startup complete.\n")
    first=r.poll();assert len(first["rows"])==1
    with p.open("ab") as f:f.write(b"INFO: token_received token_index=3 chars=2\n")
    original=os.pread;race=[True]
    def replacing(fd,n,offset):
        got=original(fd,n,offset)
        if n==MAX_READ and race[0]:
            race[0]=False
            p.write_bytes(b"INFO: Shutting down\n")
        return got
    monkeypatch.setattr(os,"pread",replacing)
    result=r.poll()
    assert result["state"]=="catching_up" and result["rows"]==[]
    assert result["rotations"]==1
    next_=r.poll()
    assert next_["state"]=="live"
    assert [row["message"] for row in next_["rows"]]==["Shutting down"]


def test_installed_service_reader_uses_its_own_exact_checkout(monkeypatch,tmp_path):
    import pwd
    from types import SimpleNamespace
    from scripts import desk_service_log as mod
    home=tmp_path/'home';home.mkdir(mode=0o700)
    for root_name,line in [('ag-mishka',b'INFO: Shutting down\n'),('mishka-clinical',b'INFO: Application startup complete.\n')]:
        root=home/root_name;root.mkdir(mode=0o700);(root/'runtime').mkdir(mode=0o700)
        log=root/'runtime'/FILENAME;log.write_bytes(line);log.chmod(0o600)
        (root/'scripts').mkdir(mode=0o700)
    monkeypatch.setattr(pwd,'getpwuid',lambda uid:SimpleNamespace(pw_dir=str(home)))
    for root_name,expected in [('ag-mishka','Shutting down'),('mishka-clinical','Application startup complete.')]:
        monkeypatch.setattr(mod,'__file__',str(home/root_name/'scripts'/'desk_service_log.py'))
        rows=mod.ServiceLog.installed().poll()['rows']
        assert len(rows)==1 and rows[0]['message']==expected
    monkeypatch.setattr(mod,'__file__',str(tmp_path/'other'/'scripts'/'desk_service_log.py'))
    assert mod.ServiceLog.installed().poll()['state']=='not_installed'
