"""Garage-only, one deliberate graceful process exit after terminal audio close uncertainty.

No USB/WSL/task action and no output/input fabrication. Existing exact Boot keeps one bounded local parent; no reliance on Windows Task Scheduler application-return retries. A completed native close error is not an
owner-release proof; process retirement is the only recovery attempted here.
"""
from __future__ import annotations
import asyncio,hashlib,json,logging,os,re,stat,time
from pathlib import Path

FRESH_US=1_000_000
SPACING_US=2_000_000
MAX_GAP_US=12_000_000
COOLDOWN_MS=600_000
HEALTHY_US=30_000_000
MAX_ENTRIES=128
HEX=re.compile(r'[0-9a-f]{64}\Z')
INCIDENT=re.compile(r'[0-9a-f]{32}\Z')
ENTRY=re.compile(r'entry-([0-9]{6})\.json\Z')
DIRECTIONS={'capture','playback','probe'}
GUARD_FIELDS={'schema','phase','incident_id','failed_directions','sampled_mono_us','capture_generation','hid_generation','lighting_fault_generation','session_generation','known','active_visit','urgent','alerts','manual','speech','canonical_handset','canonical_mode','known_unprotected','bench_admission_closed','audio_released','terminal_close_uncertain','audio_io_in_flight','audio_cleanup_pending','local_work_pending','pending_writes','in_flight','firmware_acknowledged'}
FAILURE_EXIT=75


def canonical(x):
    return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')


def digest(x):return hashlib.sha256(x).hexdigest()


def is_int(x):return type(x) is int


def owner_identity(pid=None):
    """Current process instance, not a random token or a user identity."""
    boot=Path('/proc/sys/kernel/random/boot_id').read_text('ascii').strip()
    if not re.fullmatch(r'[0-9a-f-]{36}',boot):raise ValueError('audio_restart_boot_identity')
    pid=os.getpid() if pid is None else pid
    if type(pid) is not int or pid<=1:raise ValueError('audio_restart_owner_identity')
    proc=Path('/proc')/str(pid)
    if proc.stat().st_uid!=os.geteuid():raise ValueError('audio_restart_owner_identity')
    stat_text=(proc/'stat').read_text('ascii')
    birth=int(stat_text.rsplit(')',1)[1].split()[19])
    if pid<=1 or birth<=0:raise ValueError('audio_restart_owner_identity')
    return digest(canonical({'os_boot':boot,'pid':pid,'birth':birth}))


class Clock:
    def mono_us(self):return time.monotonic_ns()//1000
    def wall_ms(self):return time.time_ns()//1_000_000


class Journal:
    """Existing stand.lock serializes the only owner. Immutable private entries.

    No auto repair, deletion, overwrite or silently re-created corrupt state.
    A failed or lost reply remains spent across guest and host restart.
    """
    def __init__(self,runtime):self.runtime=Path(runtime);self.root=self.runtime/'audio-terminal-restart'
    def _dir(self,p,private=True):
        s=p.lstat()
        if not stat.S_ISDIR(s.st_mode) or p.resolve(strict=True)!=p or s.st_uid!=os.geteuid() or s.st_mode&(0o077 if private else 0o022):raise ValueError('audio_restart_private_dir')
    def _read(self,p):
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            a=os.fstat(fd)
            if not stat.S_ISREG(a.st_mode) or a.st_uid!=os.geteuid() or a.st_nlink!=1 or stat.S_IMODE(a.st_mode)!=0o600 or not 1<=a.st_size<=4096:raise ValueError('audio_restart_private_entry')
            with os.fdopen(fd,'rb',closefd=False) as f:raw=f.read(4097)
            z=p.lstat()
            if len(raw)!=a.st_size or not os.path.samestat(a,z):raise ValueError('audio_restart_entry_changed')
            x=json.loads(raw)
            if type(x) is not dict or canonical(x)!=raw:raise ValueError('audio_restart_entry_wire')
            return x,digest(raw)
        finally:os.close(fd)
    def load(self):
        self._dir(self.runtime,False)
        try:self._dir(self.root)
        except FileNotFoundError:return [],'0'*64
        items=sorted(self.root.iterdir())
        if len(items)>MAX_ENTRIES:raise ValueError('audio_restart_budget_storage')
        out=[];prev='0'*64
        for i,p in enumerate(items,1):
            m=ENTRY.fullmatch(p.name)
            if m is None or int(m.group(1))!=i:raise ValueError('audio_restart_entry_chain')
            x,h=self._read(p)
            if (set(x)!={'v','seq','kind','previous','owner','incident','wall_ms','mono_us'} or type(x['v']) is not int or x['v']!=1 or type(x['seq']) is not int or x['seq']!=i or x['previous']!=prev or not isinstance(x['owner'],str) or not HEX.fullmatch(x['owner']) or not isinstance(x['incident'],str) or not INCIDENT.fullmatch(x['incident']) or not is_int(x['wall_ms']) or x['wall_ms']<=0 or not is_int(x['mono_us']) or x['mono_us']<=0):raise ValueError('audio_restart_entry_chain')
            old=out[-1] if out else None
            if old and (x['wall_ms']<old['wall_ms'] or (x['owner']==old['owner'] and x['mono_us']<old['mono_us'])):raise ValueError('audio_restart_entry_clock')
            if x['kind']=='intent':
                if old and (old['kind']!='healthy_closed' or x['incident']==old['incident'] or x['wall_ms']<out[-2]['wall_ms']+COOLDOWN_MS):raise ValueError('audio_restart_entry_transition')
            elif x['kind']=='healthy_closed':
                if old is None or old['kind']!='intent' or x['incident']!=old['incident'] or x['owner']==old['owner']:raise ValueError('audio_restart_entry_transition')
            else:raise ValueError('audio_restart_entry_transition')
            out.append(x);prev=h
        return out,prev
    def append(self,kind,owner,incident,wall,mono,expected):
        rows,head=self.load()
        if (len(rows),head)!=expected or len(rows)>=MAX_ENTRIES:raise ValueError('audio_restart_cas')
        old=rows[-1] if rows else None
        if old and (wall<old['wall_ms'] or (owner==old['owner'] and mono<old['mono_us'])):raise ValueError('audio_restart_clock')
        if kind=='intent':
            if old and (old['kind']!='healthy_closed' or incident==old['incident'] or wall<rows[-2]['wall_ms']+COOLDOWN_MS):raise ValueError('audio_restart_budget')
        elif kind=='healthy_closed':
            if old is None or old['kind']!='intent' or incident!=old['incident'] or owner==old['owner']:raise ValueError('audio_restart_owner')
        else:raise ValueError('audio_restart_kind')
        try:self._dir(self.root)
        except FileNotFoundError:
            os.mkdir(self.root,0o700);self._dir(self.root)
            d=os.open(self.runtime,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(d)
            finally:os.close(d)
        x={'v':1,'seq':len(rows)+1,'kind':kind,'previous':head,'owner':owner,'incident':incident,'wall_ms':wall,'mono_us':mono}
        p=self.root/f"entry-{x['seq']:06d}.json";raw=canonical(x)
        fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        d=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(d)
        finally:os.close(d)
        new,newhead=self.load()
        if new[-1]!=x or newhead!=digest(raw):raise ValueError('audio_restart_entry_readback')
        return x


def _base(g,now):
    if type(g) is not dict or set(g)!=GUARD_FIELDS or type(g.get('schema')) is not int or g['schema']!=1:return False
    if not is_int(g.get('sampled_mono_us')) or not 0<=now-g['sampled_mono_us']<=FRESH_US:return False
    if not all(is_int(g.get(k)) and g[k]>=0 for k in ('capture_generation','hid_generation','lighting_fault_generation','session_generation')):return False
    return (g.get('known') is True and g.get('known_unprotected') is True and g.get('canonical_mode') in ('idle','safety_stop') and g.get('canonical_handset')=='down'
            and all(g.get(k) is False for k in ('active_visit','urgent','alerts','manual','speech','in_flight','firmware_acknowledged'))
            and type(g.get('pending_writes')) is int and g['pending_writes']==0)


def terminal(g,now):
    if not _base(g,now) or g.get('phase')!='terminal_close_unverified' or g.get('terminal_close_uncertain') is not True or g.get('bench_admission_closed') is not True or g.get('audio_released') is not False:return False
    if not all(g.get(k) is False for k in ('audio_io_in_flight','audio_cleanup_pending','local_work_pending')):return False
    d=g.get('failed_directions');i=g.get('incident_id')
    return (type(i) is str and INCIDENT.fullmatch(i) is not None and type(d) is list and 1<=len(d)<=3 and all(type(k) is str and k in DIRECTIONS for k in d) and len(d)==len(set(d)))


def healthy_guard(g,now):
    # The caller separately attests actual current complete physical readiness,
    # warmup/user admission and live audio; this guard only binds safe owner.
    return (_base(g,now) and g.get('phase')=='idle' and g.get('incident_id') is None and g.get('failed_directions')==[]
            and g.get('terminal_close_uncertain') is False and g.get('bench_admission_closed') is False and g.get('canonical_mode')=='idle')


def observation_key(g):
    return tuple(g[k] for k in ('capture_generation','hid_generation','lighting_fault_generation','session_generation'))


class AudioTerminalRestart:
    def __init__(self,journal,request_exit,*,owner=None,clock=None):
        self.journal=journal;self.request_exit=request_exit;self.owner=owner or owner_identity();self.clock=clock or Clock()
        if not isinstance(self.owner,str) or not HEX.fullmatch(self.owner):raise ValueError('audio_restart_owner')
        self.requested=False;self.blocked=False;self._first=None;self._healthy=None;self._last_clock=None
    def _observe_clock(self,now,wall):
        old=self._last_clock;self._last_clock=(now,wall)
        if old is None:return True
        delta_m=now-old[0];delta_w=(wall-old[1])*1000
        return delta_m>=0 and delta_w>=0 and abs(delta_m-delta_w)<=FRESH_US
    def observe(self,g,*,healthy=False,terminal_scope=False):
        if self.requested:return 'requested'
        if self.blocked:return 'blocked'
        now=self.clock.mono_us();wall=self.clock.wall_ms()
        if not self._observe_clock(now,wall):self._first=self._healthy=None;return 'clock_discontinuity'
        try:
            rows,head=self.journal.load();old=rows[-1] if rows else None
            if old and wall<old['wall_ms']:self._first=self._healthy=None;return 'clock_behind_journal'
            if old and old['kind']=='intent':
                self._first=None
                if old['owner']==self.owner or healthy is not True or not healthy_guard(g,now):self._healthy=None;return 'spent_wait_new_healthy'
                key=observation_key(g);sample=g['sampled_mono_us'];first=self._healthy
                if first is None or first[0]!=key or sample<=first[2] or sample-first[2]>MAX_GAP_US:self._healthy=(key,sample,sample);return 'healthy_observing'
                self._healthy=(key,first[1],sample)
                if sample-first[1]<HEALTHY_US:return 'healthy_observing'
                self.journal.append('healthy_closed',self.owner,old['incident'],wall,now,(len(rows),head));self._healthy=None;return 'healthy_closed'
            self._healthy=None
            if terminal_scope is not True or not terminal(g,now):self._first=None;return 'not_terminal_safe'
            if old and (g['incident_id']==old['incident'] or wall<rows[-2]['wall_ms']+COOLDOWN_MS):self._first=None;return 'cooldown_or_spent'
            key=(g['incident_id'],observation_key(g),tuple(sorted(g['failed_directions'])));sample=g['sampled_mono_us'];first=self._first
            if first is None or first[0]!=key or not SPACING_US<=sample-first[1]<=MAX_GAP_US:
                self._first=(key,sample);return 'terminal_observing'
            # Positive current guard and durable reservation before callback.
            self.journal.append('intent',self.owner,g['incident_id'],wall,now,(len(rows),head));self._first=None
            if self.request_exit() is not True:self.blocked=True;return 'reserved_exit_unconfirmed'
            self.requested=True;return 'requested'
        except (OSError,ValueError,TypeError,KeyError,AssertionError,RuntimeError):
            self.blocked=True;self._first=self._healthy=None;return 'blocked'


def exit_code(requested,started):
    """No deliberate recovery exit on ordinary clean shutdown."""
    if requested is True:return FAILURE_EXIT
    return 0 if started is True else 3


def run_server(server,stand,controller):
    """Ordinary Uvicorn shutdown; explicit failure exit only after reserved intent.

    An intentional terminal native close error may make teardown raise. An
    actual owner-bound reserved exit is still a failure, never healthy. The
    same parent may replace only after this child is OS-terminal. Other
    failures propagate unchanged, and keyboard/system exceptions are not caught.
    """
    try:
        server.run()
    except Exception:
        if not controller.requested:raise
        logging.getLogger("mishka").error("Reserved audio recovery server teardown failed; exiting terminal child")
    finally:
        if not stand._closed:
            try:asyncio.run(stand.aclose())
            except Exception:
                if not controller.requested:raise
                logging.getLogger("mishka").error("Reserved audio recovery cleanup failed; exiting terminal child")
    return exit_code(controller.requested,server.started)
