"""A finished file owns its PCM while physical playback starts concurrently."""
import asyncio
import base64
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.foundation.s2s import AudioIngressPipeline, EnergyVADAdapter, S2SConfig, STTResult
from app.foundation.stand import HardwareIntegrationStand
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize('output_after_frames', [1, 4, 12])
@pytest.mark.parametrize('prefix_level', [.125, .0078125])
async def test_finished_upload_keeps_its_prefix_when_menu_playback_starts(tmp_path, output_after_frames, prefix_level):
    h = PanelStand(tmp_path)
    output_owner = None
    received = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            received.append(audio.samples)
            return STTResult('Да не хочу играть!', .99, 1.)

    try:
        await h.control('start')
        await h.menu()
        await h.stand.inject('handset', {'state': 'up'}, 'stand')
        while h.state.active_audio_id:
            await h.done()
        await h.key(1)
        assert h.state.mode == 'game_menu'
        pipeline = h.app.s2s_audio
        pipeline.config = replace(pipeline.config, vad_silence_ms=550, min_speech_ms=300)
        pipeline.vad = EnergyVADAdapter()
        pipeline.recognizer = Recognizer()
        h.stand._headless_turn_taking_enabled = lambda: True
        h.stand._native_duplex_ready = lambda: False
        original = h.stand.inject
        frames = 0

        async def interleave_output(kind, payload, *args, **kwargs):
            nonlocal frames, output_owner
            result = await original(kind, payload, *args, **kwargs)
            if kind == 'audio_pcm':
                assert len(base64.b64decode(payload['data_b64'])) <= 2048
                frames += 1
                if frames == output_after_frames:
                    collection = h.stand._audio_collection_leases['stand']
                    assert collection['ingress'] is pipeline.ingress['stand']
                    assert collection['ingress'].active or collection['ingress']._pre_roll
                    output_owner = h.stand._headless_output_started('stand')
                    assert h.stand._audio_collection_leases['stand'] is collection
            return result

        h.stand.inject = interleave_output
        # Distinct PCM marks the prefix which must reach the recognizer intact.
        speech = (prefix_level,) * 2048 + (.25,) * (512 * 20)
        result = await h.stand.inject_pcm(speech, 16_000, 'stand')
        assert result['audio_status'] == 'speech_end'
        assert len(received) == 1
        assert received[0][:len(speech)] == speech
        assert not any(received[0][len(speech):])
        assert h.state.mode in {'root_menu', 'menu_ready'}
        assert not h.stand._audio_collection_leases
    finally:
        if output_owner is not None:
            h.stand._headless_output_finished(output_owner)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('lease', ['none', 'different_ingress', 'done_task', 'missing_task', 'invalid_task'])
async def test_fallback_output_still_resets_unprotected_continuous_microphone(lease):
    ingress = AudioIngressPipeline(EnergyVADAdapter(), S2SConfig())
    ingress.feed((.2,) * 512, 0)
    stand = object.__new__(HardwareIntegrationStand)
    stand.active_session_id = 'stand'
    stand.application = SimpleNamespace(
        s2s_audio=SimpleNamespace(ingress={'stand': ingress}),
        bounded_s2s=SimpleNamespace(active_queues={}))
    stand._headless_output_epoch = 0
    stand._headless_output_owners = set()
    collection = {'ingress': ingress, 'task': asyncio.current_task()}
    if lease == 'different_ingress':
        collection['ingress'] = object()
    elif lease == 'done_task':
        collection['task'] = asyncio.create_task(asyncio.sleep(0))
        await collection['task']
    elif lease == 'missing_task':
        collection.pop('task')
    elif lease == 'invalid_task':
        collection['task'] = object()
    stand._audio_collection_leases = {} if lease == 'none' else {'stand': collection}
    stand._headless_turn_taking_enabled = lambda: True
    stand._native_duplex_ready = lambda: False
    stand._headless_output_started('stand')
    assert not ingress.active and not ingress.buffer._samples
    assert not ingress._vad_pending and not ingress._pre_roll
