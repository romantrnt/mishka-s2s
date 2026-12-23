"""Both authenticated renderings use the same live API and viewer restrictions."""
from pathlib import Path
import httpx
import pytest
from app.foundation.config import Settings
from app.foundation.operator_view_auth import OperatorView, make_verifier
from app.foundation.remote_access import PrivateStandGateway
from app.foundation.stand import create_stand_app

ORIGIN = "http://127.0.0.1:18025"
TOKEN = "fixture_" + "x" * 40


@pytest.mark.asyncio
async def test_live_console_editions_are_private_and_have_exact_static_assets():
    from app.foundation import console_editions
    root = Path(console_editions.__file__).with_name("console")
    if not console_editions.v12_available(root):
        pytest.skip("private V12 overlay not installed; explicit fallback covered separately")
    api = create_stand_app(Settings(profile="mock", stand_access_token=TOKEN))
    gateway = PrivateStandGateway(api, token=TOKEN, allowed_origins=[ORIGIN],
        secure_cookie=False, allow_api_token=True,
        operator_view=OperatorView(make_verifier("view-fixture", "fixture-password")))
    transport = httpx.ASGITransport(app=gateway, client=("127.0.0.1", 50000))
    try:
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as admin:
            assert (await admin.get("/console/classic/console.js")).status_code == 401
            form = (await admin.get("/stand/login")).text
            assert "https://nzdorovie.ru/" in form and "https://archidigital.pro/" in form
            assert "brand-native-svg" not in form and "clinic-login-device.svg" not in form
            login = await admin.post("/stand/login", data={"username":"mishka", "password":TOKEN},
                headers={"Origin":ORIGIN})
            assert login.status_code == 303
            for page in ("/console", "/console/operator"):
                new = await admin.get(page)
                assert new.status_code == 200 and "/console/clinic.js" in new.text
                # The React preferences menu is the only edition selector in the
                # new UI. edition.js exposes the same-role navigation hook.
                assert 'id="console-edition-switch"' not in new.text
                assert f'href="{page}?edition=classic"' not in new.text
                assert 'src="/console/edition.js" data-switch="true" data-classic="false"' in new.text
                classic = await admin.get(page+"?edition=classic")
                assert classic.status_code == 200 and "/console/clinic.js" not in classic.text
                assert classic.text.count('id="console-edition-switch"') == 1
                assert f'href="{page}?edition=new"' in classic.text
                assert "/console/edition.js" in classic.text
                assert "/stand/logout" in classic.text
                assert "sample-io.js" not in classic.text and "manual-fixture.js" not in classic.text
                assert "/console/classic/" in classic.text
                assert 'href="https://nzdorovie.ru/"' in classic.text
                assert 'href="https://archidigital.pro/"' in classic.text
                assert classic.text.count('target="_blank" rel="noopener noreferrer"') >= 2
            assert (await admin.get("/console/classic/phone-model.js")).status_code==200
            assert (await admin.get("/console/classic/vendor/three.core.min.js")).status_code==200
            assert (await admin.get("/console/classic/index.html")).status_code==404
            assert (await admin.get("/console/classic/manual-fixture.js")).status_code==404
            # The exact owner-supplied key vectors are bundled in the
            # authenticated renderer; neither source JSON nor raw reference is served.
            for private_source in ("key-artwork.json", "owner-reference.png"):
                assert (await admin.get("/console/"+private_source)).status_code==404
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as viewer:
            login = await viewer.post("/stand/operator-login", data={"username":"view-fixture","password":"fixture-password"},
                headers={"Origin":ORIGIN})
            assert login.status_code==303
            for edition in ("new","classic"):
                doc = await viewer.get("/console/operator?edition="+edition)
                assert doc.status_code==200 and 'data-operator-view="status"' in doc.text
                assert "/stand/operator-logout" in doc.text and "/stand/logout" not in doc.text
                assert 'href="/console"' not in doc.text and 'href="/console?edition=classic"' not in doc.text
                assert doc.text.count('id="console-edition-switch"') == (1 if edition == "classic" else 0)
                assert f'data-switch="true" data-classic="{str(edition == "classic").lower()}"' in doc.text
                val=(await viewer.get("/stand/operator")).json()
                assert val["items"]==[] and val["transcripts_enabled"] is False
            for path in ("/console/edition.js","/console/classic/operator.js",
                         "/console/classic/console.css","/console/classic/operator.css"):
                assert (await viewer.get(path)).status_code==200
            for path in ("/console?edition=classic","/console/classic/phone.js",
                         "/stand/operator/manual","/stand/operator/session-journal","/stand/operator/settings"):
                assert (await viewer.get(path)).status_code==401
            assert (await viewer.post("/stand/operator-logout",headers={"Origin":ORIGIN})).status_code==303
            assert (await viewer.get("/stand/operator")).status_code==401
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
async def test_missing_v12_and_unauthenticated_get_fall_back_to_original(monkeypatch):
    from app.foundation import console_editions
    api = create_stand_app(Settings(profile="mock", stand_access_token=TOKEN))
    try:
        monkeypatch.setattr(console_editions, "v12_available", lambda root: False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url=ORIGIN,
                                    headers={"x-stand-token":TOKEN}) as browser:
            for page in ("/console", "/console/operator"):
                value = (await browser.get(page+"?edition=new")).text
                assert "console-edition-fallback" in value and "/console/classic/" in value
                assert "console-edition-switch" not in value and "/console/clinic.js" not in value
    finally:
        await api.state.stand.aclose()
    api = create_stand_app(Settings(profile="mock", stand_access_token=""))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url=ORIGIN) as browser:
            assert "console-edition-fallback" in (await browser.get("/console")).text
            for name in console_editions.V12_PRIVATE_ASSETS:
                assert (await browser.get("/console/"+name)).status_code==401
    finally:
        await api.state.stand.aclose()
