"""Expo client configuration/ownership; synthetic credentials and profiles only."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
import time

import pytest
from app.foundation import max_client_runtime as runtime
from app.foundation.config import Settings, SettingsError
from app.foundation.max_json import _map_card
from app.foundation.age_policy import age_details
from app.foundation.canonical_services import TypedInfoRenderer


def settings(**changes):
    value = Settings(profile='local_gpu', hardware_mode='physical', identity_mode='max_json',
        max_client_source='expo_phone', max_client_bundle='/private/client.zip',
        max_server_url='https://expo.test:19443', max_ca_certificate='/private/expo-ca.crt',
        max_credential_file='/private/credential', stand_access_token='synthetic-only',
        hid_device='/dev/input/by-id/actual', lighting_device='/dev/serial/by-id/actual',
        allow_degraded_hardware=False)
    return replace(value, **changes)


def card(**changes):
    value = dict(name='Тест', age_years=8, sex='male', schedule=[
        {'position': 1, 'code': 'neuro', 'name': 'Невролог'},
        {'position': 2, 'code': 'therapist', 'name': 'Терапевт'}])
    value.update(changes)
    return {'contract_version': 'expo.phone.v1', 'patient_profile': value,
            'valid_until': (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()}


def mapped(**changes):
    return _map_card(card(**changes), 'synthetic-context', datetime.now(timezone.utc), 100.)


def test_configuration_is_explicit_and_private():
    value = settings().validate()
    snapshot = value.redacted_snapshot()
    for key in ('max_server_url', 'max_ca_certificate', 'max_credential_file'):
        assert key not in snapshot
        assert snapshot['private_configuration_present'][key]
    assert value.hid_device == '/dev/input/by-id/actual'


@pytest.mark.parametrize('changes', [
    {'max_server_url': 'http://expo.test'}, {'max_server_url': 'https://secret@expo.test'},
    {'max_server_url': 'https://expo.test/path'}, {'max_server_url': 'https://expo.test?token=x'},
    {'max_server_url': 'https://expo.test:bad'}, {'max_ca_certificate': 'relative'},
    {'max_credential_file': ''}, {'max_client_bundle': ''}, {'max_demo_state': '/old/demo'},
    {'identity_mode': 'guest_only'}, {'allow_degraded_hardware': True},
    {'stand_access_token': ''}, {'hid_device': ''}, {'allow_query_token': True},
    {'max_client_source': 'disabled'}, {'profile': 'production'},
])
def test_invalid_expo_settings_fail_closed(changes):
    with pytest.raises(SettingsError):
        settings(**changes).validate()


def test_configuration_environment(monkeypatch):
    monkeypatch.setattr('os.environ', {
        'MISHKA_MAX_CLIENT_SOURCE': 'expo_phone', 'MISHKA_IDENTITY_MODE': 'max_json',
        'MISHKA_MAX_CLIENT_BUNDLE': '/private/client.zip',
        'MISHKA_MAX_SERVER_URL': 'https://expo.test:19443',
        'MISHKA_MAX_CA_CERTIFICATE': '/private/expo-ca.crt',
        'MISHKA_MAX_CREDENTIAL_FILE': '/private/credential'})
    assert Settings.from_env().max_credential_file == '/private/credential'


def test_private_credential_permissions_and_symlinks(tmp_path):
    file = tmp_path / 'credential'
    file.write_text('synthetic-token\n'); file.chmod(0o600)
    assert runtime._private_credential(str(file)) == 'synthetic-token'
    file.chmod(0o644)
    with pytest.raises(runtime.MaxClientStartupError, match='permissions'):
        runtime._private_credential(str(file))
    file.chmod(0o600)
    link = tmp_path / 'link'; link.symlink_to(file)
    with pytest.raises(runtime.MaxClientStartupError): runtime._private_credential(str(link))
    file.write_text('synthetic secret with whitespace')
    with pytest.raises(runtime.MaxClientStartupError) as error: runtime._private_credential(str(file))
    assert 'synthetic secret' not in str(error.value)


def test_runtime_uses_original_client_scoped_ca_and_cleans_up(monkeypatch):
    module = Mock(); vendor = module.open_expo_phone_client.return_value
    monkeypatch.setattr(runtime, '_private_credential', lambda value: 'synthetic-token')
    monkeypatch.setattr(runtime, '_load_expo_bundle', lambda value: module)
    client = runtime.open_configured_client(settings())
    module.open_expo_phone_client.assert_called_once_with('https://expo.test:19443', '/private/expo-ca.crt', 'synthetic-token')
    client.start(); client.poll(); client.clear(); client.close()
    for method in ('start', 'poll', 'clear', 'close'): getattr(vendor, method).assert_called_once()


def test_remote_failure_is_sanitized_and_does_not_fall_back(monkeypatch):
    module = Mock(); module.open_expo_phone_client.side_effect = ValueError('PRIVATE_PROFILE_TOKEN')
    monkeypatch.setattr(runtime, '_private_credential', lambda value: 'synthetic-token')
    monkeypatch.setattr(runtime, '_load_expo_bundle', lambda value: module)
    monkeypatch.setattr(runtime, '_load_demo_bundle', lambda value: pytest.fail('must not fall back'))
    with pytest.raises(runtime.MaxClientStartupError) as error: runtime.open_configured_client(settings())
    assert 'PRIVATE' not in str(error.value)


def vendor(**changes):
    value = dict(_until=datetime.now(timezone.utc) + timedelta(seconds=20),
                 _deadline=time.monotonic() + 10, patient=lambda: card()['patient_profile'])
    value.update(changes)
    return SimpleNamespace(**value)


def test_adapter_keeps_shorter_original_deadline_without_renewal(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: clock[0])
    source = vendor(_deadline=110.); client = runtime._ExpoClient(source)
    first = datetime.fromisoformat(client.patient()['valid_until'])
    clock[0] += 5
    second = datetime.fromisoformat(client.patient()['valid_until'])
    assert first - datetime.now(timezone.utc) < timedelta(seconds=11)
    assert 4.9 < (first-second).total_seconds() <= 5
    source.patient = lambda: None
    assert client.patient() is None


@pytest.mark.parametrize('changes', [{'_until': None}, {'_deadline': None}, {'_deadline': float('nan')},
    {'_deadline': True}, {'_deadline': lambda: time.monotonic()-1},
    {'_deadline': lambda: time.monotonic()+121}, {'_until': datetime.now()},
    {'_until': datetime.now(timezone.utc)-timedelta(seconds=1)}])
def test_vendor_interface_change_or_expiry_fails_closed(changes):
    changes = {key: value() if callable(value) else value for key, value in changes.items()}
    with pytest.raises(runtime.MaxClientStartupError): runtime._ExpoClient(vendor(**changes)).patient()


def test_expo_mapping_preserves_order_sex_and_honest_age_provenance():
    profile, expiry, facts = mapped()
    assert profile['display_name'] == 'Тест' and profile['grammatical_gender'] == 'masculine'
    assert profile['age_source'] == 'expo_phone_age_years' and profile['age_years'] == 8
    assert profile['card_doctor_names'] == ['Невролог', 'Терапевт']
    assert profile['card_doctors_source'] == 'expo.phone.v1'
    assert not {'date_of_birth', 'birth_data_state', 'card_visit_date', 'schedule_ref'} & profile.keys()
    assert 159 < expiry <= 160 and facts == {}
    assert age_details(profile)['age_years'] == 8
    text = TypedInfoRenderer(None, profile, None)._card_doctors_text()
    assert text.index('Невролог') < text.index('Терапевт')
    assert 'сегодня' not in text and 'Даты, времени' in text


def test_null_age_unknown_sex_and_empty_schedule_are_supported():
    profile, _, _ = mapped(age_years=None, sex='unknown', schedule=[])
    assert 'age_years' not in profile and profile['grammatical_gender'] == 'neutral'
    assert 'пока не выбраны врачи' in TypedInfoRenderer(None, profile, None)._card_doctors_text()


@pytest.mark.parametrize('changes', [ {'age_years': True}, {'age_years': 131}, {'sex': 'other'},
    {'schedule': [{'position': 2, 'code': 'x', 'name': 'Врач'}]},
    {'schedule': [{'position': 1, 'code': 'x', 'name': 'Врач'}, {'position': 2, 'code': 'x', 'name': 'Врач'}]},
    {'schedule': [{'position': True, 'code': 'x', 'name': 'Врач'}]},
    {'name': '\n'}, {'schedule': [{'position': 1, 'code': 'x', 'name': '<script>'}]},
])
def test_invalid_expo_fields_reject_entire_profile(changes):
    with pytest.raises(ValueError): mapped(**changes)
