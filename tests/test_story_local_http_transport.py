"""Validate the actual HTTPX route without invoking a model, DNS, or sockets."""
import json
import socket
import time
from dataclasses import replace

import httpx
import pytest

from app.foundation.s2s import OllamaLLMProvider
from app.foundation.story_context import StoryBackendContract, StoryContextError, StoryContextReceipt
from app.foundation.validation import OllamaMiniLLMValidator
from test_story_backend_context import DIGEST, MODEL, URL, response, wire_story_json

REMOTE = "http://explicit-remote.invalid:11434"


class ReplyBytes(httpx.AsyncByteStream):
    def __init__(self, content):
        self.content = content

    async def __aiter__(self):
        yield self.content


@pytest.fixture
def local_transport(monkeypatch):
    # The substituted point is below the stock HTTPX mount selection. Passing
    # MockTransport to the client itself would accidentally switch off proxies.
    for key in ("http_proxy", "https_proxy", "all_proxy", "no_proxy",
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "REQUEST_METHOD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://untrusted-proxy.invalid:3128")
    monkeypatch.setenv("all_proxy", "http://backup-proxy.invalid:3128")
    calls = []
    policy = {"redirect": False}

    def reject_io(*args, **kwargs):
        pytest.fail("the synthetic transport must not open a socket or resolve a hostname")

    async def intercept(transport, request):
        payload = json.loads(await request.aread()) if request.method == "POST" else None
        origin = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        # HTTPX 0.28.1 is pinned; this records the real core client selected
        # by the request's origin, not a mock of the trust_env kwarg.
        calls.append((request.method, origin, request.url.path, type(transport._pool).__name__, payload))
        if request.url.path == "/api/version":
            value = {"version": "0.40.11"}
        elif request.url.path == "/api/ps":
            value = {"models": [{"name": MODEL, "digest": DIGEST, "runner": "llamacpp", "context_length": 16384}]}
        else:
            assert request.url.path == "/api/chat"
            if policy["redirect"]:
                return httpx.Response(307, headers={"Location": REMOTE + "/redirect"},
                                      stream=ReplyBytes(b""), request=request)
            if not payload["stream"]:
                return httpx.Response(200, stream=ReplyBytes(response()), request=request)
            content = wire_story_json() if payload.get("truncate") is False else "synthetic dialogue"
            frames = [{"message": {"content": content}}, {"done": True, "done_reason": "stop"}]
            return httpx.Response(200, stream=ReplyBytes(b"\n".join(json.dumps(frame).encode() for frame in frames)),
                                  request=request)
        return httpx.Response(200, stream=ReplyBytes(json.dumps(value).encode()), request=request)

    monkeypatch.setattr(socket, "getaddrinfo", reject_io)
    monkeypatch.setattr(socket.socket, "connect", reject_io)
    monkeypatch.setattr(socket.socket, "connect_ex", reject_io)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    return calls, policy


async def invoke(role, contract, *, origin=URL, story=True):
    if role == "generator":
        provider = OllamaLLMProvider(origin, MODEL, 1, story_backend_contract=contract)
        stream = provider.stream_story if story else provider.stream
        return [part async for part in stream([{"role": "system", "content": "Synthetic."}], "fixture", lambda: False)]
    provider = OllamaMiniLLMValidator(origin, MODEL, timeout_s=1, story_backend_contract=contract)
    validate = provider.validate_story if story else provider.validate
    return (await validate("Synthetic.")).allowed


def new_contract(**changes):
    receipt = StoryContextReceipt(URL, MODEL, DIGEST, "0.40.11", 16384, 2048, time.time() + 60,
                                  truncate_false_verified=True, shift_false_verified=True)
    return StoryBackendContract(replace(receipt, **changes))


@pytest.mark.asyncio
@pytest.mark.parametrize("role,predict", [("generator", 6000), ("validator", 96)])
async def test_qualified_story_metadata_and_post_share_direct_route(role, predict, local_transport):
    calls, _ = local_transport
    contract = new_contract()
    await contract.refresh()
    assert await invoke(role, contract)
    assert all(origin == URL and pool == "AsyncConnectionPool" for _, origin, _, pool, _ in calls)
    [(method, _, path, _, payload)] = [row for row in calls if row[0] == "POST"]
    assert (method, path) == ("POST", "/api/chat")
    assert payload["options"]["num_predict"] == predict
    assert payload["truncate"] is payload["shift"] is False
    assert {path for method, _, path, _, _ in calls if method == "GET"} == {"/api/version", "/api/ps"}


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["generator", "validator"])
@pytest.mark.parametrize("origin", [URL, REMOTE])
async def test_ordinary_requests_keep_configured_proxy_policy(role, origin, local_transport):
    calls, _ = local_transport
    contract = new_contract() if origin == URL else None
    assert await invoke(role, contract, origin=origin, story=False)
    [(method, actual, path, pool, payload)] = calls
    assert (method, actual, path, pool) == ("POST", origin, "/api/chat", "AsyncHTTPProxy")
    assert "truncate" not in payload and (payload.get("shift") is False) == (contract is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["generator", "validator"])
async def test_direct_qualified_story_refuses_redirect_without_proxy_fallback(role, local_transport):
    calls, policy = local_transport
    contract = new_contract()
    await contract.refresh()
    policy["redirect"] = True
    if role == "generator":
        with pytest.raises(RuntimeError, match="local Ollama provider unavailable"):
            await invoke(role, contract)
    else:
        assert not await invoke(role, contract)
    assert [row[:4] for row in calls if row[0] == "POST"] == [
        ("POST", URL, "/api/chat", "AsyncConnectionPool"),
    ]
    assert all(origin == URL for _, origin, _, _, _ in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["generator", "validator"])
@pytest.mark.parametrize("boundary", ["expired", "other-model", "nonlocal"])
async def test_stale_or_foreign_story_contract_never_opens_transport(role, boundary, local_transport):
    calls, _ = local_transport
    contract = new_contract()
    if boundary == "nonlocal":
        origin = REMOTE
        contract = new_contract(base_url=REMOTE)
        # Native metadata to a nonlocal endpoint must fail before transport.
        with pytest.raises(StoryContextError):
            await contract.refresh()
    else:
        origin = URL
        await contract.refresh()
        contract.receipt = (replace(contract.receipt, expires_at=time.time() - 1) if boundary == "expired"
                            else replace(contract.receipt, model="foreign-model"))
    calls.clear()
    if role == "generator":
        with pytest.raises(StoryContextError, match="^story_backend_unverified$"):
            await invoke(role, contract, origin=origin)
    else:
        assert not await invoke(role, contract, origin=origin)
    assert not calls
