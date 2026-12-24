"""Finite timestamps grouped by their actual sampler trace. No session IDs, text, timestamps on disk or waveforms."""
import math

STAGES=('vad_decision','stt_result','llm_request','llm_first_token',
        'spoken_validation_end','tts_request','first_audio_chunk','playback_start')
OUTCOMES={'pending','completed','superseded','cancelled','failed','stt_busy','stt_failure','stt_low_confidence',
          'audio_too_long','vad_failure','tts_queue_overflow','unsupported_activity_offer','provider_or_validation_failure'}

def _ages(stamps,now):
    if not isinstance(stamps,dict):return [None]*len(STAGES)
    def age(key):
        x=stamps.get(key)
        # Trim old closed runs and invalid (NaN/future) timestamps. Values missing are not zeros.
        return round(now-x,3) if type(x) in (float,int) and math.isfinite(x) and 0<=now-x<=86400 else None
    return [age(k) for k in STAGES]

def routes(archive,active,now):
    from itertools import islice
    # deque/list are bounded upstream. Do not iterate all completed turns at each monitor read.
    items=list(reversed(list(islice(reversed(archive or ()),23)))) if hasattr(archive,'__reversed__') else []
    output=[]
    for item in items:
        if not isinstance(item,dict):continue
        p=_ages(item.get('timestamps_monotonic'),now)
        if any(v is not None for v in p):output.append(dict(points=p,active=False,outcome=item.get('outcome') if item.get('outcome') in OUTCOMES else None))
    if active is not None:
        p=_ages(getattr(active,'timestamps',{}),now)
        if any(v is not None for v in p):output.append(dict(points=p,active=True,outcome='pending'))
    return output
