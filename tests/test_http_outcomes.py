from app.foundation.http_outcomes import CountHTTPFailures, HTTPFailures
from fastapi.testclient import TestClient
from app.foundation.config import Settings
from app.foundation.stand import create_stand_app
import pytest


def test_bounded_labels_and_no_request_content():
    counts = HTTPFailures()
    for i in range(1000):
        counts.record(f"/stand/operator/child-{i}", 422)
        counts.record(f"/custom-{i}", 418)
    counts.record("/stand/diagnostics/audio", 503)
    counts.record("/stand/operatorx", 404)
    counts.record("/health", 200)
    assert counts.snapshot() == {"operator": {"422": 1000}, "other": {"4xx": 1000},
        "diagnostics": {"503": 1}, "stand_other": {"404": 1}}


@pytest.mark.asyncio
@pytest.mark.parametrize("send_first", [False, True])
async def test_midstream_does_not_invent_new_http_status(send_first):
    counts = HTTPFailures()
    async def sink(message): pass
    async def sample(scope, receive, send):
        if send_first:
            await send({"type": "http.response.start", "status": 200})
        raise RuntimeError("synthetic")
    with pytest.raises(RuntimeError):
        await CountHTTPFailures(sample, counts=counts)({"type":"http","path":"/ready"}, None, sink)
    assert counts.snapshot() == ({} if send_first else {"readiness": {"500": 1}})


def test_authenticated_projection_counts_only_the_fixed_endpoint_families():
    token = "unit-test-token"
    api = create_stand_app(Settings(profile="mock", hardware_mode="simulator", stand_access_token=token))
    with TestClient(api) as client:
        assert client.get("/stand/telemetry").status_code == 401
        assert client.get("/stand/diagnostics/input_hardware").status_code == 401
        assert client.get("/not-an-endpoint-with-diagnostic-content").status_code == 404
        res = client.get("/stand/telemetry", headers={"x-stand-token":token})
        assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
        assert res.json()["http_failures_since_boot"] == {
            "diagnostics":{"401":1}, "telemetry":{"401":1}, "other":{"404":1}}
