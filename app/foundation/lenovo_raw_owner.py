"""Pure Lenovo boot HID report -> semantic owner prototype, no device access.
Input to `interrupt_batch` must be actual per-report hidraw reads, NOT injected
control responses or a split byte stream. One role epoch, one semantic reader.
No Linux events are generated; candidates/events need current runtime guard.
"""
from dataclasses import dataclass
import math

VID_PID='17ef:602d'
DESCRIPTOR_SHA='5d2632c6a469ba4e8c722cfb8750332619605acd433cd38d88329dc5ddad7dae'
SPACE=128
DIGITS=127
USAGES={0x1e+i:1<<i for i in range(7)} | {0x2c:SPACE}
KERNEL_CODES={0x1e+i: 2+i for i in range(7)} | {0x2c:57}
MAX_DRAIN=32   # actual hidraw listener ring 64 slots; fence suspicious backlog well before full
MAX_POLL_GAP=.25  # nominal endpoint10ms, conservative proposed measured bound, not packet-liveness test
MAX_CANDIDATE_AGE=.20
DEBOUNCE_S=.035  # match existing digit press filtering; no synthetic releases/repeats

class InvalidReport(ValueError):
    pass

def boot_bitmap(report: bytes) -> int:
    """One *interrupt* report, exact 8B unnumbered boot HID (no ID prefix)."""
    if len(report)!=8 or report[0] or report[1]:raise InvalidReport('length_modifier_reserved')
    keys=[key for key in report[2:] if key]
    if any(key not in USAGES for key in keys) or len(keys)!=len(set(keys)):
        raise InvalidReport('rollover_duplicate_or_unknown')
    return sum(USAGES[k] for k in keys)

def control_bitmap(buf: bytes, rc: int) -> int:
    """One actual HIDIOCGINPUT(9) ID0 control snapshot, NOT interrupt evidence."""
    if rc!=9 or len(buf)!=9 or buf[0]!=0:raise InvalidReport('control_length_or_id')
    return boot_bitmap(buf[1:])

@dataclass(frozen=True)
class Edge:
    kind: str  # existing stand: SpacePressed/Released, ButtonPressed/Released
    button_id: int | None
    observed_mono: float
    raw_sequence: int

@dataclass(frozen=True)
class ControlBaseline:
    epoch: object
    observed_mono: float
    # Only created from the clean actual Space-only control report with both
    # raw-queue boundary checks. Not an interrupt or semantic edge receipt.

@dataclass(frozen=True)
class Candidate:
    kind: str  # raw_onhook_ready or actual_first_lift, private one-use token by object identity
    epoch: object
    sequence: int
    observed_mono: float
    issued_mono: float
    raw_level: int
    baseline: ControlBaseline | None

class RawOwner:
    """No CLI, fd, ioctl or transport. Actual lifecycle supplies verified epoch/guard.
    While unadmitted this owner emits no semantic event. A one-shot actual first
    raw lift candidate may be consumed only inside existing current admission
    and ingress locks when exact raw report is still current.
    """
    def __init__(self, epoch, now: float):
        self.epoch=epoch;self.last_poll=now;self.fault=None;self.control_consumed=False
        self.control_baseline=None;self.baseline_receipt=None;self.baseline_armed=False;self.raw_sequence=0;self.last_raw_report_at=None;self.semantic_event_count=0
        self.level=None;self.admitted=False;self.pending=None;self.report_candidates=0
        self._pressed_digits=0;self._last_digit_edge={}
    def fence(self, reason):
        if self.fault is None:self.fault=reason
        self.pending=None;self.baseline_armed=False;self.admitted=False;self._pressed_digits=0
        return ()
    @property
    def interrupt_proven(self):return self.raw_sequence>0 and self.fault is None
    @property
    def ready_candidate(self):return self.admitted and self.interrupt_proven
    @property
    def phase(self):
        if self.fault:return 'fenced'
        if self.admitted:return 'admitted_raw_owner'
        if self.pending:return self.pending.kind
        if self.baseline_armed:return 'control_onhook_waiting_raw_interrupt'
        return 'waiting_raw_onhook' if self.control_consumed else 'waiting_control'
    def poll(self, *, epoch, now, current=True, transport_error=False):
        """Quiet polls are normal legal idle=0. Only actual owner/read/lag failure revokes."""
        if self.fault:return False
        if epoch!=self.epoch or current is not True or transport_error:return bool(self.fence('owner_or_transport_lost'))
        if not math.isfinite(now) or not 0<=now-self.last_poll<=MAX_POLL_GAP:return bool(self.fence('unobserved_reader_gap'))
        self.last_poll=now
        if self.pending and now-self.pending.issued_mono>MAX_CANDIDATE_AGE:self.pending=None;self.baseline_armed=False
        return True
    def seed_control(self, buf, rc, *, epoch, now, prequeue_empty, postqueue_empty, current=True):
        """Exactly one GET_REPORT; record real initial level silently. No semantics/ready."""
        if self.control_consumed:return False
        self.control_consumed=True
        if not self.poll(epoch=epoch,now=now,current=current):return False
        try:self.control_baseline=control_bitmap(buf,rc)
        except (InvalidReport,TypeError):self.fence('control_unavailable_or_invalid');return False
        self.level=self.control_baseline
        self.baseline_armed=(self.control_baseline==SPACE and prequeue_empty is True and postqueue_empty is True)
        if self.baseline_armed:self.baseline_receipt=ControlBaseline(epoch,now)
        return True
    def arm_snapshot(self, *, epoch, now, current=True):
        """Typed control baseline only; main loop cannot refresh raw reader progress.
        Stand stores this object plus its actual guard/dark arm timestamp before
        a genuine first raw lift. A retroactive arm after a candidate is denied.
        """
        if (self.fault or epoch!=self.epoch or current is not True or not self.baseline_armed
                or self.pending is not None or self.raw_sequence!=0 or self.level!=SPACE
                or not math.isfinite(now) or not 0<=now-self.last_poll<=MAX_POLL_GAP):return None
        return self.baseline_receipt
    def _candidate(self, kind, now):
        c=Candidate(kind,self.epoch,self.raw_sequence,self.last_raw_report_at,now,self.level,
                    self.baseline_receipt if kind=='actual_first_lift' else None)
        self.pending=c;self.report_candidates+=1;return c
    def raw_onhook_snapshot(self, *, epoch, now, current=True):
        """Revalidate continuously observed last *raw* clean onhook level for
        readiness after warmup. No replay or fabricated report timestamp.
        Stand still independently verifies current owner, dark, protected gates.
        """
        if (self.fault or self.admitted or epoch!=self.epoch or current is not True
                or not self.interrupt_proven or self.level!=SPACE or self.last_raw_report_at is None
                or not math.isfinite(now) or not 0<=now-self.last_poll<=MAX_POLL_GAP):return None
        return self._candidate('raw_onhook_ready',now)
    def interrupt_batch(self, reports, *, epoch, now, current=True, transport_error=False):
        """Drain bounded actual reports, validate all before emitting anything.
        An ambiguous/busy startup batch can only establish a new onhook candidate
        at its clean current final level, never replay a stale lift/key.
        """
        if not self.poll(epoch=epoch,now=now,current=current,transport_error=transport_error):return (),None
        if not self.control_consumed:return self.fence('raw_before_control_boundary'),None
        if len(reports)>=MAX_DRAIN:return self.fence('raw_queue_backlog_unverified'),None
        if not reports:return (),None
        try:levels=[boot_bitmap(b) for b in reports]
        except (InvalidReport,TypeError):return self.fence('raw_report_invalid'),None
        self.last_raw_report_at=now
        if not self.admitted:
            self.raw_sequence+=len(levels);old=self.level;self.level=levels[-1]
            # Identical duplicate full reports don't create extra edges and don't
            # refresh an existing first-lift ticket's true observation time.
            if self.pending and all(v==old for v in levels) and now-self.pending.issued_mono<=MAX_CANDIDATE_AGE:
                return (),self.pending
            self.pending=None
            baseline=self.baseline_armed;self.baseline_armed=False
            uniform=all(x==levels[0] for x in levels)
            if self.level==SPACE:
                return (),self._candidate('raw_onhook_ready',now)
            if baseline and uniform and self.level==0:
                return (),self._candidate('actual_first_lift',now)
            return (),None  # offhook before known onhook, digits, or mixed startup; no old lift replay
        edges=[]
        for level in levels:
            self.raw_sequence+=1;old=self.level;self.level=level
            if old==level:continue
            if old is None:return self.fence('no_observed_raw_baseline'),None
            if old&SPACE and not level&SPACE:
                if old!=SPACE or level!=0:
                    # No trustworthy ordering of held onhook digits vs this lift.
                    # Fence whole batch rather than emit a stale or mixed lift.
                    return self.fence('ambiguous_lift_with_digits'),None
                edges.append(Edge('SpaceReleased',None,now,self.raw_sequence));continue
            if not old&SPACE and level&SPACE:
                # Hangup overrides input; no synthetic digit release for still held controls.
                edges.append(Edge('SpacePressed',None,now,self.raw_sequence));self._pressed_digits=0;self._last_digit_edge.clear();continue
            if level&SPACE:continue
            for i in range(7):
                bit=1<<i
                if self._pressed_digits&bit and not level&bit:
                    edges.append(Edge('ButtonReleased',i+1,now,self.raw_sequence));self._pressed_digits&=~bit;self._last_digit_edge[i]=now
            for i in range(7):
                bit=1<<i
                if level&bit and not old&bit and not self._pressed_digits&bit:
                    if now-self._last_digit_edge.get(i,-1e9)<DEBOUNCE_S:continue
                    edges.append(Edge('ButtonPressed',i+1,now,self.raw_sequence));self._pressed_digits|=bit;self._last_digit_edge[i]=now
        self.semantic_event_count+=len(edges)
        return tuple(edges),None
    def consume(self, candidate, *, epoch, now, runtime_guard, armed_baseline=None, armed_at=None):
        """Use exact private candidate once with actual current core/dark/guard.
        runtime_guard is an externally verified gate, not a basis for live trust
        in this pure prototype. Caller must hold ingress/admission locks.
        """
        if epoch!=self.epoch:return self.fence('owner_changed')
        if (self.fault or not isinstance(candidate,Candidate)
                or candidate is not self.pending or candidate.epoch!=epoch
                or not math.isfinite(now) or not 0<=now-self.last_poll<=MAX_POLL_GAP
                or not 0<=now-candidate.issued_mono<=MAX_CANDIDATE_AGE
                or runtime_guard is not True or not self.interrupt_proven
                or self.level!=(SPACE if candidate.kind=='raw_onhook_ready' else 0)):
            # Do not silently consume arbitrary forged ticket, and never replay
            # a real candidate rejected by the current runtime guard later.
            if candidate is self.pending:self.pending=None
            return ()
        if candidate.kind=='actual_first_lift' and (not isinstance(armed_baseline,ControlBaseline)
                or armed_baseline is not candidate.baseline or armed_baseline.epoch!=epoch
                or type(armed_at) not in (int,float) or not math.isfinite(armed_at)
                or not armed_baseline.observed_mono<=armed_at<=candidate.observed_mono):
            self.pending=None;return ()  # no retroactive or unarmed lift replay
        self.pending=None;self.admitted=True
        if candidate.kind=='actual_first_lift':
            self.semantic_event_count+=1
            return (Edge('SpaceReleased',None,candidate.observed_mono,candidate.sequence),)
        return ()  # raw onhook confirms level but is NOT generated SpacePressed
