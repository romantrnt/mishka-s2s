"""Explicit ownership of unchanged, externally supplied Max clients."""
from datetime import datetime, timedelta, timezone
import copy
import importlib
import json
import logging
import math
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
import time
import zipfile
from zoneinfo import ZoneInfo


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


_MOSCOW = ZoneInfo("Europe/Moscow")
logger = logging.getLogger(__name__)


def _synthetic_demo_recovery_enabled(settings):
    return (
        getattr(settings, "max_client_source", None) == "local_demo"
        and getattr(settings, "max_synthetic_data", False) is True
        and getattr(settings, "runtime_mode", None) == "exhibition"
        and getattr(settings, "venue_context", None) in {"clinical", "exhibition"}
    )


def _synthetic_expo_renew_enabled(settings):
    # Clinical never rewrites binding dates, even with a synthetic client.
    return _synthetic_demo_recovery_enabled(settings) and settings.venue_context == "exhibition"


class _SyntheticExpoDayRenewal:
    """Own only the fictional local dealer's documented day renewal, not a scan."""
    def __init__(self, path, renew_day, *, now=None, enabled=None, interval_s=30.0):
        self.path, self.renew_day = path, renew_day
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.enabled = enabled or (lambda: True)
        self.interval_s = interval_s
        self.stop = threading.Event()
        self.thread = None

    def run_if_due(self):
        if not self.enabled():
            return False
        import fcntl  # The vendor's local demo configuration is Linux-only.
        lock_path = self.path / ".mishka-expo-day.lock"
        stamp = self.path / ".mishka-expo-renewed"
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(descriptor, "rb+") as lock:
            info = os.fstat(lock.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("invalid_expo_day_lock")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            now = self.now()
            day = now.astimezone(_MOSCOW).date().isoformat()
            try:
                previous = stamp.read_text(encoding="ascii").strip()
            except FileNotFoundError:
                previous = ""
            # Also skip backwards clock corrections, rather than rolling back
            # already renewed bindings to a previous calendar day.
            if previous >= day:
                return False
            self.renew_day(now)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=self.path,
                        prefix=".mishka-expo-renewed-", delete=False) as out:
                    temp = Path(out.name)
                    out.write(day + "\n")
                    out.flush()
                    os.fsync(out.fileno())
                temp.replace(stamp)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
            return True

    def _try_due(self):
        try:
            self.run_if_due()
        except Exception as exc:
            logger.warning("expo_demo_rfid_day_renew_failed reason=%s", type(exc).__name__)

    def start(self):
        if self.thread is not None:
            return
        self._try_due()
        def run():
            while not self.stop.wait(self.interval_s):
                self._try_due()
        self.thread = threading.Thread(target=run, name="mishka-expo-demo-day-renew", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(6.0)


class _OwnedDemoClient:
    """Boundary owns this client, which also closes only its own demo server."""
    def __init__(self, client, server=None, thread=None, renewal=None):
        self.client, self.server, self.thread = client, server, thread
        self.renewal = renewal

    def start(self):
        if self.renewal is not None:
            self.renewal.start()
        return self.client.start()
    def poll(self): return self.client.poll()
    def patient(self): return self.client.patient()
    def clear(self): return self.client.clear()

    def close(self):
        try:
            if self.renewal is not None:
                self.renewal.close()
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
        validated_state = demo.load_state(state)
        renewal = None
        if _synthetic_expo_renew_enabled(settings):
            root, _state, key = validated_state
            renewal = _SyntheticExpoDayRenewal(
                state, lambda now: demo.DemoDatabase(root / "demo.sqlite3", key, now=lambda: now).renew_day(),
                enabled=lambda: _synthetic_expo_renew_enabled(settings),
            )
        # Never replace an existing listener, even if TLS/authentication fails.
        # Only an explicitly refused loopback connection permits starting our
        # own unchanged DemoServer. No state, CA or credential is generated.
        try:
            with socket.create_connection(('127.0.0.1', settings.max_demo_port), timeout=2):
                pass
        except ConnectionRefusedError:
            if _synthetic_demo_recovery_enabled(settings):
                # A busy listener is never replaced. Maintenance is restricted to
                # the loopback-only demo after a verified connection refusal.
                try:
                    from .local_demo_tls import maintain_localhost_leaf
                    maintain_localhost_leaf(state, demo.tls)
                except Exception as exc:
                    # Verification is still mandatory in demo.connect_demo.
                    logger.warning("expo_local_demo_tls_maintenance_failed reason=%s", type(exc).__name__)
            server = demo.DemoServer(state, port=settings.max_demo_port)
            thread = threading.Thread(target=server.serve_forever, name='max-local-demo', daemon=True)
            thread.start()
        client = demo.connect_demo(state, port=settings.max_demo_port)
        owned = _OwnedDemoClient(client, server, thread, renewal)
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


class _LocalDemoRetryClient:
    """Guest-only until a real, authenticated synthetic client starts.

    The worker never fabricates an event, takes a patient's lease, or accesses
    the device after handoff. Poll/patient/clear remain one-owner operations.
    """
    local_demo_recovery_adapter = True

    def __init__(self, opener, *, delays=(3, 6, 12, 24, 45, 60)):
        self._open = opener
        self._delays = tuple(delays)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._changed = 0
        self._client = self._thread = None
        self._started = False
        self._close_ok = True

    def start(self):
        with self._lock:
            if self._started or self._stop.is_set():
                return False
            self._started = True
            self._thread = threading.Thread(target=self._retry, name="max-local-demo-retry", daemon=True)
            self._thread.start()
        return True

    def _retry(self):
        attempt = 0
        while not self._stop.wait(self._delays[min(attempt, len(self._delays) - 1)]):
            attempt += 1
            candidate = None
            try:
                with self._lock:
                    generation = self._changed
                candidate = self._open()
                if not self._stop.is_set() and candidate.start():
                    with self._lock:
                        if not self._stop.is_set():
                            # A visitor may have left while the reader was starting.
                            if self._changed != generation:
                                candidate.clear()
                            self._client, candidate = candidate, None
                            logger.info("expo_local_demo_connection_restored attempts=%d", attempt)
                            return
                if not self._stop.is_set():
                    logger.warning("expo_local_demo_not_started attempt=%d", attempt)
            except Exception as exc:
                if attempt < 4 or attempt % 10 == 0:
                    logger.warning("expo_local_demo_guest_only attempt=%d reason=%s", attempt, type(exc).__name__)
            finally:
                if candidate is not None:
                    try:
                        if candidate.close() is not True:
                            self._close_ok = False
                    except Exception:
                        self._close_ok = False
                    if not self._close_ok:
                        # Do not create a second owner while cleanup is uncertain.
                        logger.error("expo_local_demo_client_shutdown_incomplete")
                        return

    def poll(self):
        with self._lock:
            client = self._client
        return client.poll() if client is not None else None

    def patient(self):
        with self._lock:
            client = self._client
        return client.patient() if client is not None else None

    def clear(self):
        with self._lock:
            self._changed += 1
            client = self._client
        if client is not None:
            return client.clear()

    def close(self):
        self._stop.set()
        with self._lock:
            thread = self._thread
            client, self._client = self._client, None
        if thread is not None:
            thread.join(10)
            if thread.is_alive():
                return False
        if client is not None:
            self._close_ok = client.close() is True
        return self._close_ok


def _client_for_startup(settings):
    try:
        return open_configured_client(settings)
    except MaxClientStartupError as exc:
        # Never convert production, auth policy, invalid bundles or unsafe state
        # permissions into a lower privilege mode. Only the explicitly synthetic,
        # loopback exhibition integration may come up after guest voice starts.
        if (not _synthetic_demo_recovery_enabled(settings)
                or getattr(settings, "identity_mode", None) != "max_json"
                or str(exc) not in {"max_demo_connection_failed_check_api_ca_and_state",
                                    "max_demo_state_unavailable"}):
            raise
        logger.warning("expo_local_demo_guest_only startup=%s", str(exc))
        return _LocalDemoRetryClient(lambda: open_configured_client(settings))


def build_configured_app(settings, factory):
    settings.validate()
    client = _client_for_startup(settings)
    try:
        return factory(settings, phone_client=client)
    except BaseException:
        if client is not None:
            client.close()
        raise
