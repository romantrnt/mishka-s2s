"""Rejected speech explains its stage without extra guard calls or private data."""
import pytest

from app.foundation.application import ScenarioApplication
from app.foundation.stand import HardwareIntegrationStand
from test_live_input_safety_regression import SID, event, ready_app
from test_headless_capture_discontinuity import test_real_interruption_cannot_restore_revoked_ordinary_dispatch as run_fault_scenario


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['lifecycle_before_safety', 'phase_after_safety', 'stt_untrusted'])
async def test_admission_rejection_is_diagnostic_and_does_not_reevaluate_guards(stage):
    app, _ = await ready_app('root_menu')
    calls = []
    def guard():
        calls.append(None)
        return False
    options = ({'_speech_lifecycle_guard': guard} if stage == 'lifecycle_before_safety'
               else {'_speech_ingress_guard': guard} if stage == 'phase_after_safety' else {})
    payload = {'_stt_untrusted': True} if stage == 'stt_untrusted' else {}
    try:
        result = await app._receive_canonical_event(event('SpeechReceived', 2, payload),
            'Я люблю поезда.', **options)
        assert result['reason'] in {'stale_session_generation', 'audio_retry'}
        diagnostic = [item for item in app.canonical_diagnostics if item['kind'] == 'audio_admission_rejected'][-1]
        assert diagnostic['stage'] == stage
        assert len(calls) == (0 if stage == 'stt_untrusted' else 1)
        assert 'поезда' not in str(diagnostic)
    finally:
        await app._cleanup_session_resources(SID)


def test_admission_projection_only_exposes_fixed_enums_and_booleans():
    unsafe = {'kind': 'audio_admission_rejected', 'code': 'PRIVATE', 'stage': 'PRIVATE',
              'content_id': 'PRIVATE', 'profile': 'PRIVATE', 'text': 'PRIVATE',
              'phase_current': 'PRIVATE', 'capture_current': False, 'at_monotonic': float('nan')}
    assert HardwareIntegrationStand._safe_diagnostic_item(unsafe) == {
        'kind': 'audio_admission_rejected', 'code': 'unknown', 'stage': 'unknown', 'capture_current': False}


@pytest.mark.asyncio
async def test_duplicate_reservation_is_distinct_from_a_stale_capture():
    app, _ = await ready_app('root_menu')
    try:
        speech = event('SpeechReceived', 2)
        await app._receive_canonical_event(speech, 'Я люблю поезда.', _speech_ingress_guard=lambda: False)
        result = await app._receive_canonical_event(speech, 'Я люблю поезда.')
        assert result['reason'] == 'idempotent_duplicate'
        diagnostic = [item for item in app.canonical_diagnostics if item['kind'] == 'audio_admission_rejected'][-1]
        safe = HardwareIntegrationStand._safe_diagnostic_item(diagnostic)
        assert safe['stage'] == 'reservation' and safe['code'] == 'idempotent_duplicate'
    finally:
        await app._cleanup_session_resources(SID)


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['ordinary_after_fault', 'urgent_after_fault'])
async def test_actual_capture_fault_is_distinguished_without_suppressing_urgent(monkeypatch, boundary):
    diagnostics = []
    original = ScenarioApplication.record_audio_diagnostic
    def record(self, kind, **fields):
        item = original(self, kind, **fields)
        if kind == 'audio_admission_rejected':
            diagnostics.append(item)
        return item
    monkeypatch.setattr(ScenarioApplication, 'record_audio_diagnostic', record)
    await run_fault_scenario(monkeypatch, boundary)
    if boundary == 'ordinary_after_fault':
        assert diagnostics[-1]['stage'] == 'phase_after_safety'
        assert diagnostics[-1]['capture_current'] is False
        assert diagnostics[-1]['phase_current'] is None  # Short-circuit: it was never evaluated.
    else:
        assert not diagnostics
