"""Local, synthetic-only checks for an independent operator status session."""
import asyncio
import json
import secrets
from types import SimpleNamespace

import httpx
import pytest

from app.foundation.config import Settings
from app.foundation.operator_view_auth import COOKIE, LOGIN, LOGOUT, OperatorView, load_verifier, make_verifier
from app.foundation.remote_access import PrivateStandGateway, build_browser_gateway
from app.foundation.stand import create_stand_app

LOCAL = "http://127.0.0.1:18025"
ADDR = ("127.0.0.1", 49951)
ADMIN = secrets.token_urlsafe(32)
VIEWER_PASSWORD = secrets.token_urlsafe(16)
VIEWER_NAME = "status-user"
FORM = {"username": VIEWER_NAME, "password": VIEWER_PASSWORD, "return_to": "/stand/reset"}
ACCEPT = {"Accept": "text/html"}


@pytest.fixture(scope="module")
def verifier():
    return make_verifier(VIEWER_NAME, VIEWER_PASSWORD)


def client(app, base_url=LOCAL, address=ADDR, *, headers=None, transform=None):
    if transform is not None:
        inner = app
        async def app(scope, receive, send):
            await inner(transform(scope), receive, send)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=address),
                             base_url=base_url, headers=headers)


async def login(http, *, origin=LOCAL, form=FORM):
    return await http.post(LOGIN, data=form, headers={"Origin": origin})


@pytest.fixture
def spy(verifier):
    seen = []
    async def app(scope, receive, send):
        seen.append((scope["path"], dict(scope["headers"]), scope["state"]))
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"set-cookie", b"no_admin_cookie_here=1")]})
        await send({"type": "http.response.body", "body": b'fixture'})
    gateway = PrivateStandGateway(app, token=ADMIN, allowed_origins=[LOCAL,"http://localhost:18025"],
        secure_cookie=False, allow_api_token=True, operator_view=OperatorView(verifier))
    return gateway, seen


@pytest.mark.asyncio
async def test_real_operator_document_keeps_actions_and_journal_out_of_viewer_role(verifier):
    stand = create_stand_app(Settings(profile="mock", stand_access_token=ADMIN))
    app = PrivateStandGateway(stand, token=ADMIN, allowed_origins=[LOCAL], secure_cookie=False,
                              allow_api_token=True, operator_view=OperatorView(verifier))
    try:
        async with client(app) as browser:
            document = await browser.get("/console/operator", headers=ACCEPT)
            assert document.status_code == 200 and LOGIN in document.text
            assert (await browser.get("/stand/operator")).status_code == 401
            accepted = await login(browser)
            assert accepted.status_code == 303 and accepted.headers["location"] == "/console/operator"
            cookie = accepted.headers["set-cookie"]
            assert cookie.startswith(COOKIE + "=") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
            assert "stand_session=" not in cookie and "stand_token=" not in cookie
            document = await browser.get("/console/operator")
            assert document.status_code == 200 and 'data-operator-view="status"' in document.text
            assert LOGOUT in document.text and '/stand/logout' not in document.text
            assert document.headers.get_list("referrer-policy") == ["same-origin"]
            for asset in ("/console/operator.js", "/console/operator.css", "/console/console.css",
                          "/console/mishka-brand-banner.png"):
                assert (await browser.get(asset)).status_code == 200, asset
            response = await browser.get("/stand/operator")
            assert response.headers.get_list("referrer-policy") == ["no-referrer"]
            state = response.json()
            assert state["items"] == [] and state["transcripts_enabled"] is False
            assert state["stream"] == "operator-view" and state["sampled_at"] > 0
            assert "health" in state and "journal" not in state and "token" not in str(state)
            assert "story_renewal" not in state["health"]
            for restricted in ("/stand/operator/session-journal", "/stand/operator/settings", "/stand/state",
                               "/stand/diagnostics", "/ready", "/internal/s2s/warmup", "/simulator"):
                assert (await browser.get(restricted)).status_code == 401, restricted
            assert (await browser.post("/stand/reset", json={}, headers={"Origin": LOCAL})).status_code == 401
            assert (await browser.post(LOGOUT, headers={"Origin": "null"})).status_code == 403
            assert (await browser.post(LOGOUT, headers={"Origin": "https://different.test"})).status_code == 403
            assert (await browser.get("/stand/operator")).status_code == 200
            assert (await browser.post(LOGOUT, headers={"Origin": LOCAL})).status_code == 303
            assert (await browser.get("/stand/operator")).status_code == 401
    finally:
        await stand.state.stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["remote_peer","remote_socket","forwarded","nonlocal_host","wrong_origin_port"])
async def test_browser_page_and_login_fail_closed_on_non_direct_loopback(spy, transport):
    gateway, seen = spy
    addr = ("192.0.2.10", 50151) if transport == "remote_peer" else ADDR
    def transform(scope):
        result = dict(scope)
        if transport == "remote_socket":
            result["server"] = ("192.0.2.12", 18025)
        return result
    headers = ({"X-Forwarded-For": "127.0.0.1"} if transport == "forwarded" else
               {"Host": "staging.example:18025"} if transport == "nonlocal_host" else
               {"Host": "localhost:18026"} if transport == "wrong_origin_port" else None)
    async with client(gateway, address=addr, transform=transform, headers=headers) as browser:
        assert (await browser.get(LOGIN)).status_code == 403
        assert (await login(browser)).status_code == 403
    assert seen == []


@pytest.mark.asyncio
async def test_viewer_cannot_override_full_auth_or_open_browser_mutations_and_ws(spy):
    gateway, seen = spy
    async with client(gateway) as browser:
        assert (await login(browser, origin="http://localhost:18025")).status_code == 403
        assert (await login(browser)).status_code == 303
        assert (await browser.get("/stand/operator", headers={"X-Stand-Token": "invalid"})).status_code == 401
        assert (await browser.get("/stand/operator", headers={"Authorization": "Basic eDpl"})).status_code == 401
        assert (await browser.get("/stand/operator?stand_operator_view=ignored")).status_code == 401
        assert (await browser.post("/stand/operator", json={}, headers={"Origin": LOCAL})).status_code == 401
        response = await browser.get("/stand/operator")
        assert response.status_code == 200 and "set-cookie" not in response.headers
        headers, state = seen[-1][1:]
        assert not ({b"cookie", b"authorization", b"x-stand-token"} & headers.keys())
        assert state["operator_auth_mode"] == "operator_view" and not state["operator_origin_verified"]
        cookie = browser.cookies.get(COOKIE)
    events = []
    async def store(event): events.append(event)
    await gateway({"type":"websocket","path":"/stand/ws","headers":[(b"cookie",f"{COOKIE}={cookie}".encode())]},
                  lambda: None, store)
    assert events == [{"type":"websocket.close","code":1008,"reason":"auth_failure"}]


@pytest.mark.asyncio
async def test_rate_limit_expiry_and_admin_auth_are_separate(spy):
    gateway, seen = spy
    clock = [105.]
    gateway.operator_view._clock = lambda: clock[0]
    async with client(gateway) as browser:
        wrong = dict(FORM, password="not a real password")
        for _ in range(5):
            assert (await login(browser, form=wrong)).status_code == 401
        assert (await login(browser)).status_code == 429
        still_admin = await browser.get("/ready", headers={"X-Stand-Token": ADMIN})
        assert still_admin.status_code == 200 and seen[-1][2]["operator_auth_mode"] == "api"
        clock[0] += 61
        assert (await login(browser)).status_code == 303
        assert (await browser.get("/stand/operator")).status_code == 200
        clock[0] += 1801
        assert (await browser.get("/stand/operator")).status_code == 401


@pytest.mark.asyncio
async def test_missing_invalid_and_unrelated_viewer_config_do_not_alter_admin_access(verifier, tmp_path):
    seen = []
    async def app(scope, receive, send):
        seen.append(dict(scope["headers"]))
        await send({"type":"http.response.start","status":200,"headers":[]})
        await send({"type":"http.response.body","body":b"ok"})
    settings = SimpleNamespace(allow_query_token=False, mutation_auth_policy="token_required",
                               stand_access_token=ADMIN)
    filename = tmp_path / "verifier.json"
    filename.write_text(json.dumps(verifier))
    filename.chmod(0o600)
    assert load_verifier(str(filename)) == verifier
    symlink = tmp_path / "symlink.json"
    symlink.symlink_to(filename)
    for path in ("", str(filename), str(symlink), str(tmp_path/"missing")):
        if path == str(filename):
            filename.chmod(0o640)
        gateway = build_browser_gateway(app, settings, port=18025,
                   environ={"MISHKA_OPERATOR_VIEW_VERIFIER_FILE":path} if path else {})
        assert gateway.operator_view is None
        async with client(gateway) as browser:
            assert (await browser.get(LOGIN)).status_code == 401
            assert (await browser.get("/ready", headers={"X-Stand-Token": ADMIN})).status_code == 200
    filename.chmod(0o600)
    gateway = build_browser_gateway(app, settings, port=18025,
                   environ={"MISHKA_OPERATOR_VIEW_VERIFIER_FILE":str(filename)})
    assert gateway.operator_view is not None


@pytest.mark.asyncio
async def test_actual_uvicorn_loopback_can_sign_in_without_forwarded_headers(verifier):
    import socket
    import uvicorn

    async def app(scope, receive, send):
        assert scope["state"]["operator_auth_mode"] == "operator_view"
        await send({"type":"http.response.start","status":200,"headers":[]})
        await send({"type":"http.response.body","body":b"view-only"})

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        origin = f"http://localhost:{port}"
        gateway = PrivateStandGateway(app, token=ADMIN, allowed_origins=[origin],
            secure_cookie=False, allow_api_token=True, operator_view=OperatorView(verifier))
        server = uvicorn.Server(uvicorn.Config(gateway, log_level="error", access_log=False,
                                              lifespan="off", proxy_headers=True))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(4):
                while not server.started:
                    await asyncio.sleep(.01)
            # Keep the URL Host/Origin exactly as a Windows browser uses it.
            async with httpx.AsyncClient(base_url=origin, trust_env=False) as browser:
                assert (await browser.get(LOGIN)).status_code == 200
                assert (await login(browser, origin=origin)).status_code == 303
                assert (await browser.get("/stand/operator")).text == "view-only"
                forwarded = await browser.get(LOGIN, headers={"X-Forwarded-Proto": "https"})
                assert forwarded.status_code == 403
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 4)
