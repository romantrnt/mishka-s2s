"""Small fixed-schema projection for the engineering terminal. No session content or probes."""
from __future__ import annotations

import math
import time
from collections import Counter
from .desk_routes import routes
from .desk_scope import checkout_scope
from .recovery_observer import host_attention

CHECKOUT_SCOPE = checkout_scope()

ROLES = ("hid", "audio", "lighting", "rfid")
USB = {"present", "missing_or_unapproved", "ambiguous", "interface_mismatch", "card_missing",
       "input_missing", "output_missing", "endpoint_unavailable"}
BOUNDARIES = ("ingress", "vad_decision", "stt_result", "llm_request", "llm_first_token",
              "tts_request", "first_audio_chunk", "playback_start", "turn_complete")
# Do not treat ingress→VAD as processing latency: this interval can span idle visits.
INTERVALS = {"asr": ("vad_decision", "stt_result"),
             "ttft": ("llm_request", "llm_first_token"), "ttfa": ("tts_request", "first_audio_chunk"),
             "host_play": ("first_audio_chunk", "playback_start"),
             }
OPTIONAL_INTERVALS = {"asr_queue": ("vad_decision", "stt_request"),
                      "asr_compute": ("stt_request", "stt_result"),
                      "input_safety": ("input_safety_start", "input_safety_end"),
                      "dispatch": ("llm_request","llm_dispatch"),
                      "token": ("llm_dispatch","llm_first_token"),
                      "terminal": ("llm_first_token","llm_clean_terminal"),
                      "validation": ("spoken_validation_start","spoken_validation_end")}
LANES = {"input_completed":"asr","token_received":"llm","tts_started":"tts","audio_ready":"pcm",
         "playback_started":"play","playback_finished":"play"}
EVENTS = frozenset("""speech_end input_completed turn_started token_received tts_started audio_ready
playback_started playback_finished audio_cancelled audio_dropped audio_generation_failed
validation_error validation_failure vad_failure barge_in provider_busy""".split())


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def enum(value, choices):
    return value if isinstance(value, str) and value in choices else None


def subset(obj, keys):
    return {k: number(obj.get(k)) for k in keys}


def age(stamp, now):
    stamp = number(stamp)
    return round(now - stamp, 3) if stamp is not None and stamp <= now else None


def stages(stamps, intervals=INTERVALS):
    out = {}
    for key, (a, b) in intervals.items():
        start, end = number(stamps.get(a)), number(stamps.get(b))
        out[key] = round((end-start)*1000, 2) if None not in (start, end) and end >= start else None
    return out


def completed_window(archive, now):
    """Same retained cohort as the route view (at most 23), completed traces only."""
    from itertools import islice
    from statistics import median
    pairs = {**INTERVALS, **OPTIONAL_INTERVALS}
    samples = {key: [] for key in pairs}
    seen = complete = 0
    if hasattr(archive, "__reversed__"):
        for item in islice(reversed(archive), 23):
            if not isinstance(item, dict):
                continue
            stamps = item.get("timestamps_monotonic")
            if not isinstance(stamps, dict):
                continue
            valid = {k: stamps[k] for edges in pairs.values() for k in edges if k in stamps
                     and number(stamps[k]) is not None and 0 <= now - stamps[k] <= 86400}
            if not valid:
                continue
            seen += 1
            if item.get("outcome") != "completed":
                continue
            complete += 1
            for key, value in stages(valid, pairs).items():
                if value is not None:
                    samples[key].append(value)
    result = {}
    for key, values in samples.items():
        values.sort()
        n = len(values)
        result[key] = {"n": n, "p50": round(median(values), 2) if n else None,
                       "p90": values[math.ceil(0.9*n) - 1] if n >= 10 else None,
                       "max": values[-1] if n else None}
    return {"retained": seen, "completed": complete, "intervals": result}


def native_stream(controller, now):
    """Last native generated-stream attempt, not a sensor for sound in the handset."""
    stats = getattr(controller, "last_stream_stats", None)
    if not isinstance(stats, dict):
        return None
    age_s = age(getattr(controller, "_last_stream_attempt_monotonic", None), now)
    if age_s is None:
        return None
    out = subset(stats, ("stream_index", "stream_started", "completed", "chunks_written",
                         "pcm_written_samples", "device_written_samples", "underflow_writes",
                         "producer_wait_max_ms", "stream_elapsed_ms", "io_dispatch_max_ms",
                         "io_operation_max_ms", "io_resume_max_ms", "io_write_max_ms",
                         "sample_rate_hz", "requested_latency_ms", "actual_latency_ms"))
    for key in ("sample_rate_hz", "requested_latency_ms", "actual_latency_ms"):
        if not out[key]:  # Zero is the controller's sentinel for "not observed/requested".
            out[key] = None
    return {"age_s": age_s, **out}


USB_MAX_OBSERVATION_AGE_S = 12.0  # existing hardware watcher runs every five seconds


def usb_roles_snapshot(tracker, now):
    """Use only the last actual discovery result; never inspect a USB endpoint."""
    status = getattr(tracker, "status", {})
    bound = getattr(tracker, "bound", {})
    observed = getattr(tracker, "observations", None)
    if observed is None:
        # Backward-compatible fixtures/older sources: timestamp not available.
        return {r: {"observed": enum(status.get(r), USB),
                    "bound": (r in bound and status[r] == "present") if r in status else None,
                    "age_s": None, "fresh": None} for r in ROLES}
    out = {}
    for role in ROLES:
        record = observed.get(role)
        if not isinstance(record, tuple) or len(record) != 3:
            out[role] = {"observed": None, "bound": None, "age_s": None, "fresh": False}
            continue
        stamp, state, endpoint = record
        elapsed = age(stamp, now)
        current = elapsed is not None and elapsed <= USB_MAX_OBSERVATION_AGE_S
        out[role] = {"observed": enum(state, USB), "age_s": elapsed, "fresh": current,
                     "bound": (state == "present" and endpoint is not None
                               and bound.get(role) == endpoint) if current else None}
    return out



def ns_to_ms(v):
    n = number(v)
    return round(n / 1e6, 2) if n is not None else None


def tokens_per_s(tokens, duration):
    n, d = number(tokens), number(duration)
    return round(n * 1e9 / d, 2) if n is not None and d else None


# A healthy reader normally attempts a nonblocking read every 50 ms, even
# when no keys change. This is an observer-only freshness bound, not an input
# admission/recovery policy. USB discovery and a fresh SSE frame cannot prove
# the reader is advancing or that the cached level equals a physical key.
HID_READ_MAX_AGE_S = 1.0


def _hid_observation_age(stamp, now):
    stamp = number(stamp)
    # The reader thread can update while a sample is being constructed.
    return round(max(0., now-stamp), 3) if stamp is not None and stamp <= now + .1 else None


RAW_STATES=('waiting_control','control_onhook_waiting_raw_interrupt','waiting_raw_onhook','raw_onhook_ready','actual_first_lift','admitted_raw_owner','fenced')
def raw_transport_projection(value):
    # Optional closed producer contract. No private identity, report, key
    # bytes, or reader probe. Missing raw object preserves legacy bytes.
    if not isinstance(value,dict):return None
    state=enum(value.get('state'),RAW_STATES)
    out={'state':state,**{k:value[k] if type(value.get(k)) is bool else None for k in ('owner_current','control_onhook_verified','interrupt_verified','standby_armed')}}
    for k in ('report_count','semantic_event_count'):
        v=value.get(k);out[k]=v if type(v) is int and 0<=v<2**53 else None
    v=value.get('last_report_age_s');out['last_report_age_s']=v if type(v) in (int,float) and 0<=v<=10**15 and math.isfinite(v) else None
    if out['report_count']==0:out['last_report_age_s']=None
    if state is None:
        for k in ('owner_current','control_onhook_verified','interrupt_verified','standby_armed'):out[k]=None
    if out['owner_current'] is not True or state=='fenced':
        for k in ('control_onhook_verified','interrupt_verified','standby_armed'):
            if out[k] is True:out[k]=None
    if out['report_count']==0 or state in ('waiting_control','control_onhook_waiting_raw_interrupt'):
        if out['interrupt_verified'] is True:out['interrupt_verified']=None
    return out

def _hid_observation(stand, inp, hid_live, now):
    levels = inp.get("pressed_buttons")
    cached = (sorted(set(levels)) if isinstance(levels, (list, tuple)) and len(levels) <= 7
              and all(type(k) is int and 1 <= k <= 7 for k in levels) else None)
    alive = inp.get("reader_alive") if type(inp.get("reader_alive")) is bool else None
    read_age = _hid_observation_age(inp.get("last_read_attempt_monotonic"), now)
    owner = getattr(stand, "_hid_status", {}) or {}
    transport = raw_transport_projection(inp.get("raw_transport"))
    fault_states = {"device_unavailable", "device_disconnected", "reader_exception",
                    "dispatch_failure", "input_desynchronized"}
    fault = (getattr(stand, "_capture_hid_fault", None) is not None
             or enum(owner.get("state"), fault_states) is not None
             or enum(inp.get("status"), fault_states) is not None
             or inp.get("input_desynchronized") is True
             or (inp.get("physical_ready") is True and alive is False)
             or (transport is not None and transport["state"] == "fenced"))
    if fault:
        status = "fault_cached"
    elif (not hid_live or alive is not True or read_age is None or cached is None
          or owner.get("state") not in (None, "active")):
        status = "unavailable"
    elif read_age > HID_READ_MAX_AGE_S:
        status = "reader_stale"
    else:
        status = "observed"
    if transport is not None:
        # Legacy held levels are not actual raw interrupt/admission proof.
        if fault:
            transport={**transport,"control_onhook_verified":None,"interrupt_verified":None,"standby_armed":None}
        if status=="observed" and not (transport["state"]=="admitted_raw_owner" and transport["owner_current"] is True and transport["interrupt_verified"] is True):
            status="unavailable"
    edge = inp.get("last_raw_key")
    last_edge = None
    if isinstance(edge, dict):
        kind = enum(edge.get("kind"), {"press", "release", "repeat"})
        control = enum(edge.get("control"), {"button", "handset"})
        button = edge.get("button_id")
        if kind and control and (control == "handset" or (type(button) is int and 1 <= button <= 7)):
            last_edge = {"kind": kind, "control": control,
                         "age_s": _hid_observation_age(edge.get("at_monotonic"), now)}
            if control == "button":
                last_edge["button_id"] = button
    result = {"status": enum(inp.get("status"), fault_states | {"active", "stopped"}),
            "level_source": "last_observed_hid" if inp else None,
            "level_status": status, "pressed": cached if status == "observed" else None,
            "cached_pressed": cached, "reader_alive": alive, "read_attempt_age_s": read_age,
            "last_raw_edge": last_edge,
            **subset(inp, ("events", "raw_presses", "raw_releases", "errors", "suppressed_duplicates",
                           "read_batches", "read_attempts"))}
    if transport is not None:result["raw_transport"]=transport
    return result


def identity_projection(app):
    """Fixed cached identity-boundary facts; not whole clinical readiness.

    No reader probe, network call, profile/source/pending request, or PII.
    Legacy or malformed observations never imply a guest-only policy.
    """
    fields=('identity_ready','reader_ready','production_ready','synthetic')
    unknown={'provider':None,**{k:None for k in fields}}
    probe=getattr(app,'identity_status',None)
    if not callable(probe):return unknown
    try:value=probe()
    except Exception:return unknown
    if not isinstance(value,dict):return unknown
    provider=enum(value.get('provider'),{'max_json','guest_only'})
    if provider is None:return unknown
    return {'provider':provider,**{k:value[k] if type(value.get(k)) is bool else None for k in fields}}


def hardware_projection(stand, now):
    """Existing in-memory hardware observations. No device I/O or new capture."""
    app = stand.application
    sid = stand.active_session_id
    state = getattr(app, "last_canonical_state", {}) or {}
    tracker = getattr(stand, "_usb", None)
    detected = getattr(tracker, "status", {})
    cached_roles = usb_roles_snapshot(tracker, now)
    exact_observations = getattr(tracker, "observations", None) is not None
    inp = stand._input_diagnostics() if stand.hardware_mode == "physical" else {}
    hid_live = (stand.hardware_mode != "physical" or (
        inp.get("physical_ready") is True and
        (cached_roles["hid"]["bound"] is True if exact_observations else
         (not detected or detected.get("hid") == "present"))))
    hid = _hid_observation(stand, inp, hid_live, now)
    hook_observable = stand.hardware_mode != "physical" or hid["level_status"] == "observed"
    writer = getattr(stand.lighting_output, "diagnostics", None)
    lamp = writer() if callable(writer) else {}  # writer counters only, no serial probing
    desired = stand.lighting_output.snapshot()
    mic = getattr(stand, "audio_input", None)
    # No PortAudio queries: scalar heartbeat is published by the existing callback.
    beat_age = age(getattr(mic, "_heartbeat", None), now)
    echo = getattr(stand, "native_echo", None)
    ec = echo.diagnostics() if echo is not None else {}
    mic_fresh = (beat_age is not None and beat_age < 2 and getattr(stand, "_audio_bound", False)
                 and (cached_roles["audio"]["bound"] is True if exact_observations else
                      (not detected or detected.get("audio") == "present")))
    fresh_ec = mic_fresh and ec.get("ready") is True
    ingress = getattr(getattr(app, "s2s_audio", None), "ingress", {}).get(sid)
    at, rms = getattr(ingress, "last_meter", (None, None))
    meter_age = age(at, now)
    use_vad = mic_fresh and meter_age is not None and meter_age < .75 and stand.hardware_mode == "physical"
    host_recovery = {}
    usb_helper = getattr(getattr(stand, "_usb_host", None), "snapshot", None)
    if getattr(stand, "_usb", None) is not None and callable(usb_helper):
        v = usb_helper()
        if isinstance(v, dict):
            role_states = v.get("roles") if isinstance(v.get("roles"),dict) else {}
            host_recovery = {"state": enum(v.get("state"), {"inactive","idle","checking","retry"}),
                    "attempt": number(v.get("attempt")), "retry_in_s": number(v.get("retry_in_s")),
                    "roles": {r: enum(role_states.get(r), {"waiting","attached","already_attached","missing",
                                               "ambiguous","not_shared","host_error"}) for r in ROLES},
                    "attention": host_attention(v.get("attention"))}
    return {
        "uptime_s": age(getattr(stand, "_stand_started_monotonic", None), now),
        "playback_stream": native_stream(getattr(stand, "playback", None), now), "runtime": enum(stand.hardware_mode, {"physical","simulator","fake","mock","webpanel"}),
        "boot": enum(getattr(stand, "_startup_state", None), {"ready","degraded","starting","stopped","running","active"}),
        "mode": enum(state.get("mode"), stand.graph.get("nodes", ())),
        "handset": enum(state.get("handset"), {"up","down"}) if hook_observable else None,
        "usb": cached_roles,
        "identity": identity_projection(app),
        "usb_host_recovery": host_recovery,
        "hid": hid,
        "led": [int(desired[str(i)]) if type(desired.get(str(i))) is int and desired[str(i)] in (0,1)
                else None for i in range(18)],
        "writer": {**subset(lamp, ("generation","pending_batches","written_batches","dropped_batches","failed_batches")),
                   "ready": lamp.get("output_ready") if type(lamp.get("output_ready")) is bool else None},
        "capture": {"heartbeat_s": beat_age, "frames": number(getattr(mic,"_frames",None)),
                    "rms": number(ec.get("input_rms")) if fresh_ec else (number(rms) if use_vad else None),
                    "source": "AEC input" if fresh_ec else ("VAD ingress" if use_vad else None),
                    "clean_rms": number(ec.get("output_rms")) if fresh_ec else None,
                    "ref_rms": number(ec.get("reference_rms")) if fresh_ec else None,
                    "drops": number(getattr(stand, "_headless_audio_dropped", None))},
    }


def pipeline_head(stand, now, wall):
    """Scalar snapshots only; the engine's full event/trace window is slow-lane."""
    app = stand.application
    sid = stand.active_session_id
    engine = getattr(app, "bounded_s2s", None)
    metrics = getattr(engine, "metrics", None)
    active = getattr(metrics, "active_voice_turns", {})
    archive = getattr(metrics, "completed_voice_turns", ())
    trace = active.get(sid)
    last = archive[-1] if archive else {}
    stamps = dict(getattr(trace, "timestamps", {})) if trace is not None else last.get("timestamps_monotonic", {})
    created = getattr(trace, "created_unix", None) if trace is not None else last.get("created_unix")
    head_boundaries = tuple(dict.fromkeys((*BOUNDARIES, *(x for pair in OPTIONAL_INTERVALS.values() for x in pair))))
    edge = max(((number(stamps.get(k)), k) for k in head_boundaries if number(stamps.get(k)) is not None),
               default=(None, None), key=lambda x: x[0])
    provider = getattr(engine, "llm", None)
    if type(provider).__name__ == "RetryingLLMProvider":
        provider = provider.delegate
    stats = getattr(provider, "last_stats", {}) or {}
    n, ns = number(stats.get("eval_count")), number(stats.get("eval_duration"))
    rate = round(n * 1e9 / ns, 2) if n is not None and ns else None
    resources = engine.resource_snapshot() if callable(getattr(engine, "resource_snapshot", None)) else {}
    outcome = getattr(trace, "outcome", None) if trace is not None else last.get("outcome")
    outcome = enum(outcome, {"pending","superseded","completed","cancelled","failed","stt_busy","stt_failure",
                    "stt_low_confidence","audio_too_long","vad_failure","tts_queue_overflow",
                    "unsupported_activity_offer","provider_or_validation_failure"})
    timings = stages(stamps)
    llm = {"prompt_tokens": number(stats.get("prompt_eval_count")),
           "prompt_ms": ns_to_ms(stats.get("prompt_eval_duration")),
           "prompt_tok_s": tokens_per_s(stats.get("prompt_eval_count"), stats.get("prompt_eval_duration")),
           "generated_tokens": n, "decode_ms": ns_to_ms(stats.get("eval_duration")),
           "decode_tok_s": rate, "load_ms": ns_to_ms(stats.get("load_duration")),
           "total_ms": ns_to_ms(stats.get("total_duration"))}
    head = {"trace": "active" if trace is not None else ("last" if last else None),
            "trace_age_s": age(created, wall), "edge": edge[1], "edge_age_s": age(edge[0], now),
            "boundary_ages_s": {k: age(stamps.get(k), now) for k in head_boundaries},
            "times_ms": timings, "optional_ms": stages(stamps, OPTIONAL_INTERVALS), "outcome": outcome,
            "observed_pairs": sum(v is not None for v in timings.values()), "expected_pairs": len(INTERVALS),
            "gen_tok_s": rate, "gen_tokens": n, "llm": llm,
            "tasks": subset(resources, ("active_tasks","retiring_tasks","queued_chunks","queued_bytes","active_audio_bytes","pcm_bytes","completed_chunks","cancelled_chunks","failed_chunks"))}
    return head, trace, archive, metrics


def realtime_projection(stand, *, now=None, wall=None):
    now = time.monotonic() if now is None else now
    wall = time.time() if wall is None else wall
    head, _, _, _ = pipeline_head(stand, now, wall)
    return {"schema": 1, "sampled_unix": wall, "checkout_scope": CHECKOUT_SCOPE,
            **hardware_projection(stand, now), "pipeline": head}


def projection(stand, *, now=None, wall=None):
    """Bounded full engineering archive. No model initialization or hardware I/O."""
    now = time.monotonic() if now is None else now
    wall = time.time() if wall is None else wall
    head, trace, archive, metrics = pipeline_head(stand, now, wall)
    events = tuple(getattr(metrics, "events", ()))[-512:]
    events = [(item["event"], age(item.get("at"), wall)) for item in events if
              isinstance(item, dict) and enum(item.get("event"), EVENTS)]
    # Bounded heatmap, 40 half-second buckets. These are actual events, not fake particles.
    lanes = {g:[0]*40 for g in ("asr","llm","tts","pcm","play")} if metrics is not None else {}
    for ev,delay in events:
        if ev in LANES and delay is not None and 0 <= delay < 20:
            lanes[LANES[ev]][39-int(delay*2)] += 1
    return {"schema": 1, "sampled_unix": wall, "checkout_scope": CHECKOUT_SCOPE,
            **hardware_projection(stand, now),
            "pipeline": {**head, "activity": lanes, "events_window": len(events),
                         "events_evicted": number(getattr(metrics, "event_evicted", None)),
                         "routes": routes(archive, trace, now), "completed_window_ms": completed_window(archive, now),
                         "recent": [[ev, delay] for ev, delay in events[-160:]
                                    if delay is not None and 0 <= delay <= 120],
                         "counts": dict(Counter(k for k, _ in events)), "tail": events[-10:]}}
