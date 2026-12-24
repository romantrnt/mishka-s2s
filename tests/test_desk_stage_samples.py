from app.foundation.desk_telemetry import completed_window, projection
from test_server_desk import stand

def sample(d, outcome="completed", *, epoch=1000):
    return {"outcome":outcome,"timestamps_monotonic":{
        "vad_decision":epoch, "stt_request":epoch+0.125, "stt_result":epoch+0.125+d,
        "input_safety_start":epoch+4, "input_safety_end":epoch+4.25},
        "correlation_id":"private-diagnostic-id","spoken":"never project this"}

def test_intervals_distinguish_queued_asr_model_and_input_safety():
    s=stand(); s.application.bounded_s2s.metrics.completed_voice_turns=[sample(0.375)]
    feed=projection(s,now=2000,wall=0)["pipeline"]
    assert {k:feed["optional_ms"][k] for k in ("asr_queue","asr_compute","input_safety")} == {
        "asr_queue":125, "asr_compute":375, "input_safety":250}
    assert feed["optional_ms"]["validation"] is None
    assert feed["completed_window_ms"]["intervals"]["asr_compute"] == {"n":1,"p50":375,"p90":None,"max":375}

def test_window_counts_only_completed_valid_stage_pairs_without_identifiers():
    archive = [sample(float(n)/10) for n in range(1,11)] + [
        sample(9,"superseded"), sample(9,"cancelled"), sample(1,epoch=10001),
        {"outcome":"completed","timestamps_monotonic":{"stt_request":float("nan"),"stt_result":1002}}]
    out=completed_window(archive,10000)
    assert out["retained"]==13 and out["completed"]==11
    assert out["intervals"]["asr_compute"]=={"n":10,"p50":550,"p90":900,"max":1000}
    assert out["intervals"]["host_play"]=={"n":0,"p50":None,"p90":None,"max":None}
    assert "private" not in repr(out) and "spoken" not in repr(out)
    assert completed_window([sample(.5)]*30,2000)["completed"]==23
