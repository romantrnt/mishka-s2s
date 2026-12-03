"""Optional unchanged-vendor E2E: synthetic HTTPS and app cards, no devices/DB."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import pytest


@pytest.mark.parametrize('scenario', ['https', 'profiles'])
def test_unchanged_expo_vendor_contract(scenario):
    bundle = os.environ.get('MISHKA_TEST_EXPO_BUNDLE')
    if not bundle:
        pytest.skip('MISHKA_TEST_EXPO_BUNDLE requires the separately supplied unchanged Expo ZIP')
    path = Path(bundle)
    assert path.is_absolute() and path.is_file()
    script = textwrap.dedent(r'''
        import asyncio, base64, json, os, ssl, subprocess, sys, tempfile, threading, time
        from datetime import datetime, timedelta, timezone
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from pathlib import Path
        from types import SimpleNamespace
        sys.path.insert(0, sys.argv[1])
        from app.foundation.max_client_runtime import _ExpoClient, open_configured_client
        if sys.argv[2] == 'profiles':
            from expo_phone_demo import ExpoPhoneDemoClient, demo_profiles
            from app.foundation.api import build_application
            from app.foundation.config import Settings
            from app.foundation.max_json import MaxJsonBoundary
            async def check():
                raw = ExpoPhoneDemoClient()
                app, *_ = build_application(settings=Settings(identity_mode='max_json'), background_scheduler=False)
                boundary = MaxJsonBoundary(app, _ExpoClient(raw), session_id='expo-synthetic')
                boundary.start(background=False)
                async def drain():
                    for _ in range(20):
                        if await boundary.step() is None: break
                try:
                    await drain()
                    previous = None
                    for case, expected in demo_profiles().items():
                        raw.simulate(case)
                        await boundary.step()
                        assert not app._canonical_profiles
                        await drain()
                        profile = app._canonical_profiles['expo-synthetic']
                        assert profile['display_name'] == expected['name']
                        assert profile['age_years'] == expected['age_years']
                        assert profile['card_doctor_names'] == [row['name'] for row in expected['schedule']]
                        assert profile['profile_ref'] != previous
                        previous = profile['profile_ref']
                        state = app.canonical_runtime.sessions['expo-synthetic']
                        assert state.age_years == expected['age_years']
                        assert state.age_band_source == 'expo_phone_age_years'
                        assert expected['name'] not in json.dumps(state.snapshot(), ensure_ascii=False)
                    for case in ('unknown', 'connection-error'):
                        raw.simulate(case); await drain()
                        assert not app._canonical_profiles and raw.patient() is None
                        raw.simulate('card-1'); await drain()
                    raw._until = datetime.now(timezone.utc) - timedelta(seconds=1)
                    await drain()
                    assert not app._canonical_profiles
                    raw.simulate('card-2'); raw.clear(); await drain()
                    assert not app._canonical_profiles
                finally:
                    await boundary.close(); await app.shutdown_identity()
            asyncio.run(check())
        else:
            from expo_phone_client import open_expo_phone_client
            from mishka_core.installation_offline import wrap_rfid_provisioning
            from mishka_core.expo_phone_contract import VERSION
            token = 'mshd1.' + 'synthetic-credential-id-0001' + '.' + base64.urlsafe_b64encode(b't'*32).rstrip(b'=').decode()
            mode = ['ok']; calls = []
            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args): pass
                def do_POST(self): self.do_GET()
                def do_GET(self):
                    self.rfile.read(int(self.headers.get('Content-Length', 0)))
                    calls.append(self.path)
                    if mode[0] == 'redirect':
                        self.send_response(302); self.send_header('Location', '/secret-target'); self.end_headers(); return
                    if self.headers.get('Authorization') != 'Bearer ' + token:
                        self.send_response(401); self.end_headers(); return
                    if self.path.endswith('/status'):
                        data = {'state':'connected','workplace_code':'installation-2', 'contract_version':VERSION,
                            'server_time':datetime.now(timezone.utc).isoformat(), 'capabilities': {
                            'resolve_by_tag':True, 'internet_required':False, 'server_required':True,
                            'offline_patient_cards':False,'playback_control':False}}
                    elif self.path.endswith('/rfid/provision'):
                        data = wrap_rfid_provisioning(b'k'*32,key_id='synthetic-key',adapter_id='synthetic-z2',device_token=token,now=datetime.now(timezone.utc))
                    else: raise AssertionError('unexpected request')
                    body = json.dumps({'api_version':3,'data':data}).encode()
                    self.send_response(200); self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length',str(len(body))); self.end_headers()
                    self.wfile.write(body)
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory); cert = root/'ca.pem'; key = root/'key.pem'
                subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                    '-subj','/CN=synthetic-expo','-addext','subjectAltName=IP:127.0.0.1',
                    '-keyout',str(key),'-out',str(cert)], check=True, stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                server = HTTPServer(('127.0.0.1',0),Handler)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(cert,key)
                server.socket = context.wrap_socket(server.socket,server_side=True)
                thread = threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                url = 'https://127.0.0.1:' + str(server.server_port)
                try:
                    credential_file = root/'credential'; credential_file.write_text(token); credential_file.chmod(0o600)
                    client = open_configured_client(SimpleNamespace(identity_mode='max_json',max_client_source='expo_phone',
                        max_client_bundle=sys.argv[1],max_server_url=url,max_ca_certificate=str(cert),
                        max_credential_file=str(credential_file)))
                    assert calls == ['/api/v3/expo/phone/status','/api/v3/expo/phone/rfid/provision']
                    assert client.close()
                    def rejected(origin, ca, credential):
                        try: open_expo_phone_client(origin,ca,credential)
                        except Exception: return
                        raise AssertionError('unsafe connection accepted')
                    rejected(url,cert,'mshd1.synthetic-credential-id-0001.' + base64.urlsafe_b64encode(b'x'*32).rstrip(b'=').decode())
                    rejected(url,cert,'invalid-token')
                    rejected(url.replace('127.0.0.1','localhost'),cert,token)
                    rejected(url,Path(ssl.get_default_verify_paths().cafile),token)
                    mode[0] = 'redirect'; rejected(url,cert,token)
                    assert '/secret-target' not in calls
                finally:
                    server.shutdown();thread.join(5);server.server_close()
        print('EXPO_SYNTHETIC_' + sys.argv[2].upper() + '_PASS')
    ''')
    result = subprocess.run([sys.executable, '-c', script, str(path), scenario],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f'EXPO_SYNTHETIC_{scenario.upper()}_PASS'
