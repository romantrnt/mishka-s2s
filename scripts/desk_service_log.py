"""Read-only, same-user tail of this installed checkout's combined service stdout/stderr.

Never distribute a raw line. Only fixed producer templates and individually
typed, allowlisted fields can leave this observer. No HTTP or audio-loop work.
"""
from __future__ import annotations

from collections import deque
import datetime as dt
import os
from pathlib import Path
import re
import stat
import time

MAX_READ = 24 * 1024
MAX_LINE = 2048
MAX_ROWS = 120
ANCHOR = 96
FILENAME = "clinical-boot.log"
LEVELS = frozenset(("DEBUG","INFO","WARNING","ERROR","CRITICAL","UNKNOWN"))
PREFIX = re.compile(r"(?:(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)) +)?(DEBUG|INFO|WARNING|ERROR|CRITICAL): +(.+)")
NUMBER = re.compile(r"(?:0|[1-9]\d{0,10})(?:\.\d{1,6})?")
WORD = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}")
MODES = frozenset("""idle standby root_menu game_menu game_active fixed_story_menu
fixed_story_playing personal_story_theme personal_story_generating personal_story_playing
story_paused story_pause_announcement story_resume_announcement story_speech_analysis
bear_dialogue dialogue_listening dialogue_intro dialogue_thinking dialogue_speaking
dialogue_memory_expired dialogue_suspended_ram support_menu support_intake wellbeing_check
safety_stop schedule_weather awaiting_handset anonymous_visual automatic_mood_check
complaint_intake profile_ready menu_ready exhibition_age_complete exhibition_menu interview
exhibition_intro exhibition_name exhibition_age None""".split())
EVENT_TYPES = frozenset(("HandsetLifted","HandsetPlaced","ButtonPressed","ButtonReleased",
                         "ButtonHeld","ButtonLongHeld","HardwareDisconnected"))
PUBLIC_REASONS = frozenset("""None interaction_idle dialogue_idle_menu hardware_disconnected
button_edge_ack silent_hold_release_consumed exhibition_menu_button_release_ignored
game_free_play button_not_enabled handset_down handset_up dialogue_started menu_entered
speech_started_interrupted provider_busy stale_sequence stale_session_generation
barge_in_or_reset""".split())
PIPELINE = frozenset("""turn_started speech_end input_completed token_received tts_started
audio_ready playback_started playback_finished audio_cancelled audio_dropped audio_generation_failed
validation_error validation_failure vad_failure barge_in provider_busy chunk_closed
first_audio_gate_entered first_audio_gate_released spoken_semantic_started spoken_semantic_finished
voice_conversion_bypassed rvc_v2_failed_closed""".split())
PIPE_NUM = frozenset("""chunk_index token_index chars stt_ms samples sample_rate
validation_ms timeout_s duration_ms elapsed_ms bytes pcm_bytes audio_bytes""".split())
PIPE_ENUM = {
    "source": {"audio","text","response_validation"},
    "provider": {"silero","rvc_v2","c21","voxcpm","voxcpm2","runpod","passthrough","native","local"},
    "native_streaming": {"True","False"},
    "allowed": {"True","False"},
}
CLASSES = frozenset("""TimeoutError CancelledError RuntimeError ValueError TypeError
OSError IOError ConnectionError ConnectionResetError BrokenPipeError FileNotFoundError
PermissionError MemoryError HTTPError URLError ReadTimeout QueueFull EOFError
AssertionError KeyError AttributeError IndexError OverflowError UnicodeError""".split())
EXACT = frozenset((
    "Waiting for application startup.", "Application startup complete.",
    "Shutting down", "Waiting for application shutdown.", "Application shutdown complete.",
    "Application startup failed. Exiting.", "Started reloader process", "Finished server process",
    "dialogue_listening_light_failed", "hardware disconnect audio stop failed",
    "audio owner cleanup timed out; continuing reset", "expo_local_demo_client_shutdown_incomplete",
    "local_demo_ca_renewal_required", "physical HID dispatch failed: hid_dispatch_failed",
    "physical HID dispatch failed: hid_cleanup_failed",
    "Stand already running or configured port unavailable; nothing started.",
    "Missing .venv/bin/python; install the documented runtime first.",
    "MISHKA: local demo identity source; synthetic data, not production.",
))
FAIL_PREFIX = frozenset((
    "game timer failed type", "silent hold timer failed type", "menu repeat timer failed type",
    "exhibition welcome timer failed type", "story_menu_preflight_failed type",
    "canonical phrase dispatch failed type", "personal story state update hook failed type",
    "canonical state update hook failed type", "weather_open_meteo_refresh_failed reason",
    "weather_scheduled_refresh_failed reason", "expo_demo_rfid_day_renew_failed reason",
    "expo_local_demo_tls_maintenance_failed reason",
))


def _projection(message):
    """Return a literal safe projection, never an arbitrary message substring."""
    if message in EXACT:
        return message
    if re.fullmatch(r"(Started|Finished) server process \[\d{1,10}\]",message):
        return message.split(" [",1)[0]  # No process identifier in the shared monitor.
    if re.fullmatch(r"Uvicorn running on http://(?:0\.0\.0\.0|127\.0\.0\.1|\[::\]):\d{1,5} \(Press CTRL\+C to quit\)", message):
        return "Uvicorn HTTP listener ready"
    # Routine access polling would drown the service stream. Only exact
    # already-redacted targets and non-success status codes are projected.
    # Neither a client address nor any actual URI reaches the monitor.
    m=re.fullmatch(r'[0-9a-fA-F.:\[\]]{1,64} - "(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) <redacted> HTTP/(1\.0|1\.1|2)" ([45]\d\d)(?: [A-Za-z ]{1,48})?',message)
    if m:
        return f"HTTP {m[1]} {m[3]}"
    m=re.fullmatch(r"Silero synthesis (started|ready) - chunk (\d{1,7}|\?)",message)
    if m:
        return "Silero synthesis "+m[1]+" - chunk "+m[2]
    m=re.fullmatch(r"physical lighting recovered via hotplug framing_recovery=(True|False|None) dtr_rts=(True|False|None) sent=(\d{1,10}|None)",message)
    if m:
        return "physical lighting recovered via hotplug framing_recovery="+m[1]+" dtr_rts="+m[2]+" sent="+m[3]
    m=re.fullmatch(r"physical lighting fault latched stage=([a-zA-Z_]{1,48}) cause=([a-zA-Z_]{1,48}) errno=(\d{1,6}|None) session_active=(True|False)",message)
    if m:
        # Stage/cause strings may originate from a transport exception.
        return f"physical lighting fault latched errno={m[3]} session_active={m[4]}"
    m=re.fullmatch(r"physical_event type=([A-Za-z]{1,32}) button=([1-7]|None) reason=([A-Za-z_]{1,64}) mode=([a-zA-Z_]{1,64}) handset=(up|down|None) interaction_idle=(True|False|None)",message)
    if m and m[1] in EVENT_TYPES and m[4] in MODES:
        reason=m[3] if m[3] in PUBLIC_REASONS else "omitted"
        return f"physical_event type={m[1]} button={m[2]} reason={reason} mode={m[4]} handset={m[5]} interaction_idle={m[6]}"
    m=re.fullmatch(r"speech_received chars=(\d{1,7}) conf=(\d{1,2}\.\d{2}) mode=([a-zA-Z_]{1,64})",message)
    if m and m[3] in MODES and 0<=float(m[2])<=1:
        return f"speech_received chars={m[1]} conf={m[2]} mode={m[3]}"
    m=re.fullmatch(r"([a-z_ ]{1,64})(?:=|: )([A-Z][A-Za-z]{1,40})",message)
    if m and m[1] in FAIL_PREFIX and m[2] in CLASSES:
        return m[1]+"="+m[2]
    m=re.fullmatch(r"playback_stream_diagnostics"+''.join(f" {k}=({v})" for k,v in (
      ("stream_index",r"\d{1,10}"),("sample_rate_hz",r"\d{1,10}"),("stream_started",r"\d{1,10}"),
      ("chunks_written",r"\d{1,10}"),("pcm_written_samples",r"\d{1,10}"),("device_written_samples",r"\d{1,10}"),
      ("underflow_writes",r"\d{1,10}"),("completed",r"\d{1,10}"),("producer_wait_max_ms",r"\d{1,10}\.\d{3}"),
      ("stream_elapsed_ms",r"\d{1,10}\.\d{3}"),("requested_latency_ms",r"\d{1,10}\.\d{3}"),
      ("actual_latency_ms",r"\d{1,10}\.\d{3}"),("io_dispatch_max_ms",r"\d{1,10}\.\d{3}"),
      ("io_operation_max_ms",r"\d{1,10}\.\d{3}"),("io_resume_max_ms",r"\d{1,10}\.\d{3}"),("io_write_max_ms",r"\d{1,10}\.\d{3}"))),message)
    if m:
        return (f"playback_stream_diagnostics sample_rate_hz={m[2]} chunks_written={m[4]} pcm_written_samples={m[5]} "
                f"device_written_samples={m[6]} underflow_writes={m[7]} completed={m[8]} actual_latency_ms={m[12]}")
    parts=message.split(" ")
    if parts[0] in PIPELINE and len(parts)<=16:
        seen=set(); values=[]
        for part in parts[1:]:
            k,sep,v=part.partition("=")
            if not sep or k in seen:
                return None
            seen.add(k)
            if k in PIPE_NUM and NUMBER.fullmatch(v):
                values.append(k+"="+v)
            elif k in PIPE_ENUM and v in PIPE_ENUM[k]:
                values.append(k+"="+v)
            elif k=="reason" and (v in PUBLIC_REASONS or v in CLASSES):
                values.append(k+"="+v)
            elif k=="token" and re.fullmatch(r"\d{1,10}",v):
                # Native playback owner token: recognized but never disclosed.
                continue
            else:
                return None
        return " ".join((parts[0],*values))
    return None


def project_line(raw, observed):
    if not raw or len(raw)>MAX_LINE:
        return None
    try:
        # Runtime normally disables color in its scheduled file. Drop untrusted
        # escapes rather than attempting to strip every possible terminal code.
        line=raw.decode("utf-8").rstrip("\r").strip(" ")
    except UnicodeError:
        return None
    if any(not c.isascii() or not c.isprintable() for c in line):
        return None
    m=PREFIX.fullmatch(line)
    source_time=None
    if m:
        severity,body=m[2],m[3]
        if m[1]:
            try:
                source_time=dt.datetime.fromisoformat(m[1].replace("Z","+00:00")).timestamp()
            except (ValueError,OverflowError,OSError):
                return None
    else:
        severity,body="UNKNOWN",line
    projected=_projection(body)
    if projected is None:
        return None
    return {"source_unix":source_time,"observed_unix":observed,
            "severity":severity,"message":projected[:480]}


class ServiceLog:
    """Bounded observer of a single fixed child path. Never opens sibling logs."""
    def __init__(self, root=None):
        self._root=root
        self._identity=None
        self._offset=0
        self._anchor=b""
        self._prefix=b""
        self._carry=b""
        self._discard=False
        self._seq=0
        self._rows=deque(maxlen=MAX_ROWS)
        self._generation=0
        self._rotations=0
        self._filtered=0
        self._skipped_bytes=0

    @classmethod
    def installed(cls):
        # No caller-supplied path, HOME override or sibling log; follow this
        # exact installed source, regardless of which approved checkout owns it.
        try:
            import pwd
            root=Path(__file__).absolute().parents[1]
            home=Path(pwd.getpwuid(os.geteuid()).pw_dir)
            if not home.is_absolute() or home==home.parent or root not in {home/"mishka-clinical",home/"ag-mishka"}:
                return cls()
            return cls(root)
        except (AttributeError,ImportError,KeyError,OSError,ValueError):
            return cls()

    def _open(self):
        # Open each component relative to a trusted directory FD without
        # symlinks; never block on a FIFO/device. Test root injection is only
        # an internal constructor argument, not accepted from any UI or URL.
        root=self._root
        if not isinstance(root,Path) or not root.is_absolute() or ".." in root.parts:
            raise OSError("no observer path")
        uid=os.geteuid()
        flags=os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC|os.O_NOFOLLOW
        directory=os.open("/",flags)
        fd=None
        try:
            for part in root.parts[1:]:
                nxt=os.open(part,flags,dir_fd=directory)
                os.close(directory);directory=nxt
            if os.fstat(directory).st_uid!=uid:
                raise PermissionError("untrusted owner")
            nxt=os.open("runtime",flags,dir_fd=directory)
            os.close(directory);directory=nxt
            info=os.fstat(directory)
            if info.st_uid!=uid or info.st_mode&0o022:
                raise PermissionError("untrusted directory")
            fd=os.open(FILENAME,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
            info=os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_nlink!=1 or info.st_mode&0o077):
                raise PermissionError("untrusted file")
            result=fd;fd=None
            return result
        finally:
            os.close(directory)
            if fd is not None:
                os.close(fd)

    def _reset(self, identity):
        if self._identity is not None:
            self._rotations+=1
        self._generation+=1
        self._identity=identity
        self._offset=0;self._anchor=b"";self._prefix=b"";self._carry=b"";self._discard=False
        self._rows.clear()

    def _consume(self, chunk, observed):
        parts=chunk.split(b"\n")
        for piece in parts[:-1]:
            if self._discard:
                self._discard=False;self._skipped_bytes+=len(piece)+1
                continue
            data=self._carry+piece;self._carry=b""
            if not data.strip():
                continue
            row=project_line(data,observed)
            if row is None:
                self._filtered+=1
                continue
            self._seq+=1
            self._rows.append({"seq":self._seq,**row})
        tail=parts[-1]
        if self._discard:
            self._skipped_bytes+=len(tail)
        elif len(self._carry)+len(tail)>MAX_LINE:
            self._filtered+=1;self._carry=b"";self._discard=True
        else:
            self._carry+=tail

    def _result(self,state,now):
        return {"state":state,"observed_unix":now,"generation":self._generation,
                "filtered":self._filtered,"skipped_bytes":self._skipped_bytes,
                "rotations":self._rotations,"rows":list(self._rows) if state in ("live","catching_up") else []}

    def poll(self):
        now=time.time()
        if self._root is None:
            return self._result("not_installed",now)
        try:
            fd=self._open()
            try:
                info=os.fstat(fd);ident=(info.st_dev,info.st_ino)
                # Reopening observes replacement; offset anchor catches a fast
                # same-inode truncate+rewrite even if it grows beyond old size.
                changed=(self._identity!=ident or info.st_size<self._offset)
                if not changed and self._prefix:
                    changed=os.pread(fd,len(self._prefix),0)!=self._prefix
                if not changed and self._anchor:
                    changed=os.pread(fd,len(self._anchor),self._offset-len(self._anchor))!=self._anchor
                if changed:
                    self._reset(ident)
                previous_offset=self._offset
                previous_anchor,previous_prefix=self._anchor,self._prefix
                if info.st_size-self._offset>MAX_READ:
                    target=info.st_size-MAX_READ
                    self._skipped_bytes+=target-self._offset+len(self._carry)
                    self._offset=target;self._carry=b""
                    self._discard=target>0 and os.pread(fd,1,target-1)!=b"\n"
                chunk=os.pread(fd,MAX_READ,self._offset)
                end=self._offset+len(chunk)
                if (os.fstat(fd).st_size<end
                        or (chunk and os.pread(fd,min(len(chunk),ANCHOR),self._offset)!=chunk[:ANCHOR])
                        or (len(chunk)>ANCHOR and os.pread(fd,ANCHOR,end-ANCHOR)!=chunk[-ANCHOR:])
                        or (previous_prefix and os.pread(fd,len(previous_prefix),0)!=previous_prefix)
                        or (previous_anchor and os.pread(fd,len(previous_anchor),previous_offset-len(previous_anchor))!=previous_anchor)):
                    self._reset(ident)
                    return self._result("catching_up",now)
                self._offset=end
                self._consume(chunk,now)
                if self._offset:
                    self._prefix=os.pread(fd,min(self._offset,ANCHOR),0)
                    self._anchor=os.pread(fd,min(self._offset,ANCHOR),max(0,self._offset-ANCHOR))
                latest=os.fstat(fd)
                return self._result("catching_up" if latest.st_size>self._offset else "live",now)
            finally:
                os.close(fd)
        except (OSError,ValueError,AttributeError,OverflowError):
            # Neither exception bodies nor retained stale rows are returned.
            return self._result("unavailable",now)
