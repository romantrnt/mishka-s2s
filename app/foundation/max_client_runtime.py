"""Explicit ownership of unchanged, externally supplied Max clients."""
from datetime import datetime, timedelta, timezone
import copy
import importlib
import json
import math
import os
from pathlib import Path
import socket
import stat
import sys
import threading
import time
import zipfile


class MaxClientStartupError(RuntimeError):
    """Bounded startup diagnostic; no credentials or remote exception text."""


def _private_state(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise MaxClientStartupError('max_demo_state_requires_absolute_private_directory')
    try:
        info = path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise MaxClientStartupError('max_demo_state_permissions')
        for name in ('demo-local-only.json', 'demo.sqlite3', 'tls/server.key'):
            child = path / name
            info = child.stat()
            if child.resolve() != child or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise MaxClientStartupError('max_demo_state_permissions')
    except OSError:
        raise MaxClientStartupError('max_demo_state_unavailable') from None
    return path


def _load_bundle(value, required, module_name):
    bundle = Path(value)
    if not bundle.is_absolute() or bundle.resolve() != bundle or not bundle.is_file():
        raise MaxClientStartupError('max_client_bundle_requires_absolute_zip')
    try:
        with zipfile.ZipFile(bundle) as archive:
            names = archive.namelist()
            if not required.issubset(names):
                raise MaxClientStartupError('max_client_bundle_missing_modules')
            roots = {n.split('/')[0].removesuffix('.py') for n in names if n.endswith('.py')} - {'__main__'}
        for name, module in tuple(sys.modules.items()):
            if name.split('.')[0] in roots:
                origin = str(getattr(module, '__file__', '') or '')
                if not origin.startswith(str(bundle) + '/'):
                    raise MaxClientStartupError('max_client_module_collision')
        if str(bundle) not in sys.path:
            sys.path.insert(0, str(bundle))
        demo = importlib.import_module(module_name)
        if not str(demo.__file__).startswith(str(bundle) + '/'):
            raise MaxClientStartupError('max_client_import_mismatch')
        return demo
    except MaxClientStartupError:
        raise
    except Exception:
        raise MaxClientStartupError('max_client_bundle_load_failed') from None


def _load_demo_bundle(value):
    return _load_bundle(value, {'phone_local_demo.py', 'phone_demo_database.py', 'phone_demo_tls.py',
                               'phone_ubuntu_client.py', 'ubuntu_z2.py'}, 'phone_local_demo')


def _load_expo_bundle(value):
    return _load_bundle(value, {'expo_phone_client.py', 'phone_ubuntu_client.py', 'ubuntu_z2.py',
                               'mishka_core/expo_phone_contract.py'}, 'expo_phone_client')


def _private_credential(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise MaxClientStartupError('max_expo_credential_requires_private_file')
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise MaxClientStartupError('max_expo_credential_permissions')
            raw = stream.read(4097)
        if not raw or len(raw) > 4096:
            raise ValueError()
        credential = raw.decode('utf-8').rstrip('\r\n')
        if not credential or any(char.isspace() for char in credential):
            raise ValueError()
        return credential
    except MaxClientStartupError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise MaxClientStartupError('max_expo_credential_unavailable') from None


class _ExpoClient:
    """Keep the vendor's exact lease when adapting its four-field public card."""
    def __init__(self, client):
        self.client = client

    def start(self): return self.client.start()
    def poll(self): return self.client.poll()
    def clear(self): return self.client.clear()
    def close(self): return self.client.close()

    def patient(self):
        profile = self.client.patient()
        if profile is None:
            return None
        return {'contract_version': 'expo.phone.v1', 'patient_profile': profile,
                'valid_until': _vendor_expiry(self.client)}


def _vendor_expiry(client):
    # Public patient() omits expiry; pin the unchanged clients' read-only fields.
    # Local DATA14 may expire at midnight, but its original 120s clock still wins.
    until, deadline = getattr(client, '_until', None), getattr(client, '_deadline', None)
    now, clock = datetime.now(timezone.utc), time.monotonic()
    if (not isinstance(until, datetime) or until.utcoffset() is None
            or isinstance(deadline, bool) or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline) or not 0 < deadline - clock <= 120
            or (until - now).total_seconds() <= 0):
        raise MaxClientStartupError('max_expo_client_lease_invalid')
    return min(until, now + timedelta(seconds=deadline - clock)).isoformat()


_LOCAL_DEMO_PROFILE_FILES = {
    'Демо Пациент Альфа': 'expo_phone_demo_cards/01_misha.json',
    'Демо Пациент Бета': 'expo_phone_demo_cards/02_masha.json',
}


def _load_local_demo_profiles(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise MaxClientStartupError('max_demo_profiles_require_absolute_zip')
    try:
        from .max_json import _map_expo_card
        with zipfile.ZipFile(path) as archive:
            profiles = {}
            for name, filename in _LOCAL_DEMO_PROFILE_FILES.items():
                if archive.getinfo(filename).file_size > 65536:
                    raise ValueError()
                profile = json.loads(archive.read(filename))
                now = datetime.now(timezone.utc)
                _map_expo_card({'contract_version': 'expo.phone.v1', 'patient_profile': profile,
                    'valid_until': (now + timedelta(seconds=60)).isoformat()},
                    'synthetic-profile-validation', now, 0.)
                profiles[name] = profile
        return profiles
    except Exception:
        raise MaxClientStartupError('max_demo_profiles_invalid') from None


class _LocalDemoProfilesClient(_ExpoClient):
    """Explicit fictional presentation overlay; never a UID resolver or grant."""
    def __init__(self, client, profiles):
        super().__init__(client)
        self.profiles = profiles

    def patient(self):
        card = self.client.patient()
        if card is None:
            return None
        identity = card.get('identity') if isinstance(card, dict) else None
        name = identity.get('display_name') if isinstance(identity, dict) else None
        if not isinstance(name, str) or name not in self.profiles:
            return card
        # Only the existing local-demo client can authorize these exact fixtures.
        if (card.get('schema_version') != 1 or card.get('record', {}).get('state') != 'active'
                or card.get('rfid', {}).get('state') != 'active' or card.get('visit', {}).get('status') != 'open'):
            raise MaxClientStartupError('max_demo_profiles_inactive_source')
        return {'contract_version': 'expo.phone.v1', 'patient_profile': copy.deepcopy(self.profiles[name]),
                'valid_until': _vendor_expiry(self.client.client)}


class _OwnedDemoClient:
    """Boundary owns this client, which also closes only its own demo server."""
    def __init__(self, client, server=None, thread=None):
        self.client, self.server, self.thread = client, server, thread

    def start(self): return self.client.start()
    def poll(self): return self.client.poll()
    def patient(self): return self.client.patient()
    def clear(self): return self.client.clear()

    def close(self):
        try:
            return self.client.close()
        finally:
            server, self.server = self.server, None
            if server is not None:
                server.shutdown()
                self.thread.join(5)
                server.server_close()
                if self.thread.is_alive():
                    raise MaxClientStartupError('max_demo_service_shutdown_incomplete')


def open_configured_client(settings):
    source = getattr(settings, 'max_client_source', 'disabled')
    if source == 'disabled':
        if settings.identity_mode == 'max_json':
            raise MaxClientStartupError('max_json_requires_configured_client')
        return None
    if source == 'expo_phone' and settings.identity_mode == 'max_json':
        try:
            credential = _private_credential(settings.max_credential_file)
            module = _load_expo_bundle(settings.max_client_bundle)
            client = module.open_expo_phone_client(settings.max_server_url,
                settings.max_ca_certificate, credential)
            return _ExpoClient(client)
        except MaxClientStartupError:
            raise
        except Exception:
            raise MaxClientStartupError('max_expo_connection_failed_check_api_ca_and_credential') from None
    if source != 'local_demo' or settings.identity_mode != 'max_json' or not settings.max_synthetic_data:
        raise MaxClientStartupError('max_client_source_not_supported')
    state = _private_state(settings.max_demo_state)
    profiles_path = getattr(settings, 'max_demo_profiles_bundle', '')
    profiles = _load_local_demo_profiles(profiles_path) if profiles_path else None
    demo = _load_demo_bundle(settings.max_client_bundle)
    server = thread = None
    try:
        demo.load_state(state)
        # Never replace an existing listener, even if TLS/authentication fails.
        # Only an explicitly refused loopback connection permits starting our
        # own unchanged DemoServer. No state, CA or credential is generated.
        try:
            with socket.create_connection(('127.0.0.1', settings.max_demo_port), timeout=2):
                pass
        except ConnectionRefusedError:
            server = demo.DemoServer(state, port=settings.max_demo_port)
            thread = threading.Thread(target=server.serve_forever, name='max-local-demo', daemon=True)
            thread.start()
        client = demo.connect_demo(state, port=settings.max_demo_port)
        owned = _OwnedDemoClient(client, server, thread)
        return _LocalDemoProfilesClient(owned, profiles) if profiles is not None else owned
    except BaseException as error:
        if server is not None:
            if thread is not None and thread.is_alive():
                server.shutdown()
                thread.join(5)
            server.server_close()
        if not isinstance(error, Exception):
            raise
        raise MaxClientStartupError('max_demo_connection_failed_check_api_ca_and_state') from None


def build_configured_app(settings, factory):
    settings.validate()
    client = open_configured_client(settings)
    try:
        return factory(settings, phone_client=client)
    except BaseException:
        if client is not None:
            client.close()
        raise
