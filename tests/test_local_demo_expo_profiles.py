"""Explicit fictional overlay retains the local reader's original authorization."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace
import json
import time
import zipfile

import pytest
from app.foundation import max_client_runtime as runtime
from app.foundation.config import SettingsError
from app.foundation.max_json import _map_card
from test_expo_phone_runtime import settings, card


def profiles_zip(tmp_path):
    path = tmp_path / 'profiles.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        for name, filename in runtime._LOCAL_DEMO_PROFILE_FILES.items():
            value = card(name='Миша' if 'Альфа' in name else 'Маша')['patient_profile']
            archive.writestr(filename, json.dumps(value,ensure_ascii=False))
    return path


def source(name='Демо Пациент Альфа', **changes):
    value = {'schema_version':1,'identity':{'display_name':name,'first_name':'Демо'},
        'record':{'state':'active'},'rfid':{'state':'active'},'visit':{'status':'open'}}
    value.update(changes)
    raw = SimpleNamespace(_until=datetime.now(timezone.utc)+timedelta(days=1),
        _deadline=time.monotonic()+80,patient=lambda:value)
    return raw, runtime._OwnedDemoClient(raw)


@pytest.mark.parametrize('name,expected', [('Демо Пациент Альфа','Миша'),('Демо Пациент Бета','Маша')])
def test_known_authorized_synthetic_card_uses_bundled_fields_and_original_lease(tmp_path,name,expected):
    profiles = runtime._load_local_demo_profiles(str(profiles_zip(tmp_path)))
    raw, owned = source(name)
    client = runtime._LocalDemoProfilesClient(owned,profiles)
    packet = client.patient()
    profile, expiry, _ = _map_card(packet,'synthetic',datetime.now(timezone.utc),100.)
    assert profile['display_name'] == expected
    assert 179 < expiry <= 180
    assert profile['card_doctor_names'] == ['Невролог','Терапевт']
    packet['patient_profile']['name'] = 'changed-copy'
    assert client.patient()['patient_profile']['name'] == expected
    raw.patient = lambda: None
    assert client.patient() is None


@pytest.mark.parametrize('name', ['Другой профиль','Миша','Демо Пациент Архив'])
def test_unrecognized_source_never_gets_a_synthetic_assignment(tmp_path,name):
    raw, owned = source(name)
    client = runtime._LocalDemoProfilesClient(owned,runtime._load_local_demo_profiles(str(profiles_zip(tmp_path))))
    assert client.patient() is raw.patient()


@pytest.mark.parametrize('change',[{'record':{'state':'archived'}},{'rfid':{'state':'inactive'}},{'visit':{'status':'closed'}}])
def test_known_name_does_not_upgrade_an_inactive_source(tmp_path,change):
    _, owned = source(**change)
    client = runtime._LocalDemoProfilesClient(owned,runtime._load_local_demo_profiles(str(profiles_zip(tmp_path))))
    with pytest.raises(runtime.MaxClientStartupError): client.patient()


def test_expired_vendor_lease_cannot_be_extended_by_overlay(tmp_path):
    raw, owned = source(); raw._deadline = time.monotonic()-1
    client = runtime._LocalDemoProfilesClient(owned,runtime._load_local_demo_profiles(str(profiles_zip(tmp_path))))
    with pytest.raises(runtime.MaxClientStartupError): client.patient()


def test_overlay_requires_explicit_synthetic_local_mode_and_redacts_path():
    local = replace(settings(),max_client_source='local_demo',max_synthetic_data=True,
        max_demo_state='/private/demo',max_server_url='',max_ca_certificate='',max_credential_file='',
        max_demo_profiles_bundle='/private/profiles.zip')
    assert local.validate().max_demo_profiles_bundle == '/private/profiles.zip'
    assert 'max_demo_profiles_bundle' not in local.redacted_snapshot()
    for change in ({'max_demo_profiles_bundle':'relative.zip'},{'max_synthetic_data':False},
                   {'max_client_source':'disabled'}):
        with pytest.raises(SettingsError): replace(local,**change).validate()
    with pytest.raises(SettingsError):replace(settings(),max_demo_profiles_bundle='/private/profiles.zip').validate()


def test_overlay_invalid_bundle_is_sanitized(tmp_path):
    path=tmp_path/'invalid.zip';path.write_text('PRIVATE_BUNDLE_CONTENT')
    with pytest.raises(runtime.MaxClientStartupError) as error:runtime._load_local_demo_profiles(str(path))
    assert 'PRIVATE' not in str(error.value)


def test_unchanged_local_https_sqlite_reader_path_with_new_profiles():
    import os, subprocess, sys, textwrap
    old, new = os.environ.get('MISHKA_TEST_MAX_BUNDLE'), os.environ.get('MISHKA_TEST_EXPO_BUNDLE')
    if not old or not new: pytest.skip('Both separately supplied unchanged client ZIPs required')
    script = textwrap.dedent(r'''
        import asyncio, json, pathlib, queue, sys, tempfile, threading, time
        from types import SimpleNamespace
        sys.path.insert(0,sys.argv[1])
        import phone_local_demo as demo
        from phone_demo_database import demo_frame
        from app.foundation.max_client_runtime import open_configured_client
        from app.foundation.max_json import MaxJsonBoundary
        from app.foundation.api import build_application
        from app.foundation.config import Settings
        class Capture:
            def __init__(self):self.queue=queue.Queue()
            def __call__(self,handler,devices,stop):
                devices('connected')
                while not stop.is_set():
                    try: code,done=self.queue.get(timeout=.01)
                    except queue.Empty:continue
                    handler(demo_frame(code));done.set()
                return 0
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                root=demo.initialize(pathlib.Path(directory)/'synthetic')
                server=demo.DemoServer(root,port=0)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                capture=Capture(); connect=demo.connect_demo
                demo.connect_demo=lambda directory,port:connect(directory,port=port,capture_runner=capture)
                client=open_configured_client(SimpleNamespace(identity_mode='max_json',max_client_source='local_demo',
                    max_synthetic_data=True,max_demo_state=str(root),max_client_bundle=sys.argv[1],
                    max_demo_port=server.server_port,max_demo_profiles_bundle=sys.argv[2]))
                app,*_=build_application(settings=Settings(identity_mode='max_json'),background_scheduler=False)
                boundary=MaxJsonBoundary(app,client,session_id='local-synthetic');boundary.start(background=False)
                async def drain():
                    for _ in range(30):
                        if await boundary.step() is None:break
                async def scan(code):
                    done=threading.Event();capture.queue.put((code,done))
                    assert await asyncio.to_thread(done.wait,10)
                    await drain()
                try:
                    await drain()
                    previous=None
                    for code,name in [('demo-1','Миша'),('demo-2','Маша')]:
                        await scan(code)
                        profile=app._canonical_profiles['local-synthetic']
                        assert profile['display_name']==name and profile['card_doctors_source']=='expo.phone.v1'
                        assert profile['profile_ref'] != previous; previous=profile['profile_ref']
                        assert profile['age_source']=='expo_phone_age_years'
                        assert not {'date_of_birth','card_visit_date','schedule_ref'} & profile.keys()
                    for code in ('unknown','demo-3'):
                        await scan(code)
                        assert not app._canonical_profiles and client.patient() is None
                        await scan('demo-1')
                    raw=client.client.client
                    raw._deadline=time.monotonic()-1
                    await drain();assert not app._canonical_profiles
                    client.clear();await drain();assert client.patient() is None
                finally:
                    await boundary.close();await app.shutdown_identity()
                    server.shutdown();thread.join(5);server.server_close()
        asyncio.run(run());print('LOCAL_SYNTHETIC_OLD_READER_NEW_FIELDS_PASS')
    ''')
    result=subprocess.run([sys.executable,'-c',script,old,new],capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stderr
    assert result.stdout.strip()=='LOCAL_SYNTHETIC_OLD_READER_NEW_FIELDS_PASS'
