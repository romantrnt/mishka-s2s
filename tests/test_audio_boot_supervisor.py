"""Real isolated OS child/lock/terminal tests; no native USB, server or Windows."""
import json,os,signal,subprocess,sys,time
from pathlib import Path

LAUNCH=r"""
import fcntl,os,sys
from pathlib import Path
from app.foundation.audio_boot_supervisor import can_supervise,supervise
root=Path(sys.argv[1]);os.chdir(root);fd=os.open(root/'runtime/stand.lock',os.O_CREAT|os.O_RDWR,0o600);fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);assert can_supervise(root,fd,os.environ)
raise SystemExit(supervise(root,str(root/'.venv/bin/python'),fd,os.environ,'127.0.0.1',0))
"""
CHILD=r"""
import fcntl,json,os,signal,subprocess,sys,time
from pathlib import Path
from app.foundation.audio_boot_supervisor import parent_qualified
from app.foundation.audio_terminal_restart import Journal,owner_identity
root=Path.cwd();assert parent_qualified(root);p=root/'calls.jsonl';count=len(p.read_text().splitlines()) if p.exists() else 0
# A distinct fd cannot lock behind the original parent/child description.
fd=os.open(root/'runtime/stand.lock',os.O_RDONLY)
try:
 try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);raise AssertionError('lock escaped')
 except BlockingIOError:pass
finally:os.close(fd)
with p.open('a') as f:f.write(json.dumps({'pid':os.getpid(),'parent':os.getppid(),'owner':owner_identity()})+'\n');f.flush();os.fsync(f.fileno())
mode=os.environ['FIXTURE_MODE']
if mode=='term':time.sleep(20);raise SystemExit(0)
if mode=='signal':os.kill(os.getpid(),signal.SIGTERM)
if mode=='ordinary':raise SystemExit(0)
if mode=='arbitrary75':raise SystemExit(75)
if count:raise SystemExit(0)
if mode=='orphan':subprocess.Popen([sys.executable,'-c','import time;time.sleep(.8)'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
journal=Journal(root/'runtime');rows,head=journal.load();journal.append('intent',owner_identity(),'1'*32,time.time_ns()//1000000,time.monotonic_ns()//1000,(len(rows),head));raise SystemExit(75)
"""

def fixture(tmp_path,mode):
    root=tmp_path.resolve();(root/'runtime').mkdir(mode=0o700);(root/'scripts').mkdir();(root/'.venv/bin').mkdir(parents=True);(root/'.venv/bin/python').symlink_to(sys.executable)
    (root/'scripts/run_stand.py').write_text(CHILD)
    e=dict(os.environ);e.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]),MISHKA_BENCH_RESTART_ADMISSION_REQUIRED='1',MISHKA_HARDWARE_MODE='physical',MISHKA_ENV_FILE=str(root/'.env'),FIXTURE_MODE=mode,PYTHONDONTWRITEBYTECODE='1')
    process=subprocess.Popen([str(root/'.venv/bin/python'),'-',str(root)],cwd=root,env=e,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    process.stdin.write(LAUNCH);process.stdin.close();process.stdin=None
    return root,process

def calls(root):return [json.loads(x) for x in (root/'calls.jsonl').read_text().splitlines()]

def test_exact_child_terminal_one_same_parent_replacement(tmp_path):
    root,p=fixture(tmp_path,'authorized');stdout,stderr=p.communicate(timeout=8);assert p.returncode==0,stderr
    a,b=calls(root);assert a['parent']==b['parent']==p.pid and a['pid']!=b['pid'] and a['owner']!=b['owner'];assert not (Path('/proc')/str(a['pid'])).exists();assert int((root/'physical.pid').read_text())==b['pid']

def test_arbitrary_exit75_no_durable_authority(tmp_path):
    root,p=fixture(tmp_path,'arbitrary75');_,stderr=p.communicate(timeout=8);assert p.returncode==75,stderr;assert len(calls(root))==1

def test_ordinary_and_signalled_child_are_not_restarted(tmp_path):
    a=tmp_path/'ordinary';a.mkdir();root,p=fixture(a,'ordinary');_,stderr=p.communicate(timeout=8);assert p.returncode==0,stderr;assert len(calls(root))==1
    b=tmp_path/'signal';b.mkdir();root,p=fixture(b,'signal');_,stderr=p.communicate(timeout=8);assert p.returncode==15,stderr;assert len(calls(root))==1

def test_real_surviving_old_descendant_blocks_replacement(tmp_path):
    root,p=fixture(tmp_path,'orphan');_,stderr=p.communicate(timeout=8);assert p.returncode==75,stderr;assert len(calls(root))==1

def test_graceful_parent_term_forwards_exact_child_no_replacement(tmp_path):
    root,p=fixture(tmp_path,'term');deadline=time.monotonic()+3
    while not (root/'calls.jsonl').exists() and time.monotonic()<deadline:time.sleep(.02)
    assert (root/'calls.jsonl').exists();old=calls(root)[0]['pid'];p.send_signal(signal.SIGTERM);_,stderr=p.communicate(timeout=8);assert p.returncode==15,stderr;assert len(calls(root))==1 and not (Path('/proc')/str(old)).exists()
