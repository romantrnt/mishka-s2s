"""An explicit synthetic source cannot be reported as real identity data."""
from types import SimpleNamespace

import pytest

from app.foundation.application import ScenarioApplication


@pytest.mark.parametrize('source', ['local_demo', 'expo_phone'])
@pytest.mark.parametrize('synthetic', [False, True])
def test_identity_readiness_preserves_synthetic_provenance(source, synthetic):
    app = SimpleNamespace(max_json=True,
        settings=SimpleNamespace(max_client_source=source, max_synthetic_data=synthetic),
        _max_client_boundary=SimpleNamespace(_healthy=True, _reader_ready=True))
    status = ScenarioApplication.identity_status(app)
    assert status['identity_ready'] and status['reader_ready']
    expected = source == 'local_demo' or synthetic
    assert status['synthetic'] is expected and status['synthetic_data'] is expected
    assert status['production_ready'] is False
