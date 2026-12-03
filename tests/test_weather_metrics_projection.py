import json

import pytest

from app.foundation.stand import HardwareIntegrationStand


@pytest.mark.parametrize('stage', [
    'data_start', 'data_ready', 'validation_start', 'validation_ready',
    'cache_hit', 'voice_idle_wait', 'voice_idle_ready', 'first_pcm', 'pcm_ready',
])
@pytest.mark.parametrize('origin', ['request', 'warmup'])
def test_weather_stage_survives_public_projection_without_private_payload(stage, origin):
    result = HardwareIntegrationStand._panel_metrics({'events': [{
        'event': 'public_weather_audio_stage', 'at': 12.5,
        'stage': stage, 'origin': origin, 'text': 'PRIVATE_TEXT',
        'facts': {'name': 'PRIVATE_NAME'}, 'key': 'PRIVATE_KEY',
        'session_id': 'PRIVATE_SESSION',
    }]})
    assert result['events'] == [{
        'event': 'public_weather_audio_stage', 'at': 12.5,
        'stage': stage, 'origin': origin,
    }]
    assert 'PRIVATE_' not in json.dumps(result)


@pytest.mark.parametrize('bad', ['PRIVATE_TEXT', {}, [], True, None, float('nan')])
def test_weather_projection_rejects_non_enum_stage_and_origin(bad):
    result = HardwareIntegrationStand._panel_metrics({'events': [{
        'event': 'public_weather_audio_stage', 'stage': bad, 'origin': bad,
    }]})
    assert result['events'] == [{'event': 'public_weather_audio_stage'}]
