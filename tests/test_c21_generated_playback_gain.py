"""Approved C21 gain at real CPU playback boundaries; synthetic PCM/devices only."""
import asyncio
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import wave

import numpy as np
import pytest

from app.foundation import api, s2s
from app.foundation.config import Settings
from app.foundation.stand import _HeadlessTurnTakingPlaybackController


GAIN = float(np.float32(10 ** (-4.5 / 20)))
C21 = {
    'configuration_ready': True, 'provider': 'shtorm_ru', 'requested_route': 'shtorm_ru',
    'model_sha256': '5c61cb1e9090a852c0f282a6bdd1be31f0c79ad94849f6376f8e6ea312f8d3b1',
    'adapter_sha256': '1dd0515481e8ce75c1c4587bf0dd28935090669878556d1e354f9f0c080021db',
    'reference_sha256': 'e643e4de97ee1f01160505b97760ae53b604098cda18f422cd04f9c16ffdff2c',
    'conditioning_mode': 'combined',
    'recipe_sha256': '547b2ca1f4ad57c7407448918a4270fa9fbd99bed7e2dfbd9a4223761366a5f9',
}


@pytest.fixture
def native(monkeypatch):
    streams = []
    class Stream:
        def __init__(self, **kwargs):
            self.writes = [];self.options=kwargs;streams.append(self)
        def start(self): pass
        def write(self, values): self.writes.append(np.array(values, copy=True).reshape(-1));return False
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *args, **kwargs: None)
    return streams


def output(streams):
    return np.concatenate(streams[-1].writes)


@pytest.mark.asyncio
async def test_fixed_c21_stream_has_exact_constant_gain_and_no_added_internal_seam(native):
    first = (.05,) * 800
    second = (.05,) * 100 + (.9,) * 700
    async def frames():
        yield s2s.AudioChunk(first, 8000, 1)
        yield s2s.AudioChunk(second, 8000, 1)
    legacy = s2s.SoundDevicePlaybackController();legacy.active_token = 1
    assert (await legacy.play_stream(frames())).completed
    previous = output(native)
    assert abs(float(previous[800] - previous[799])) > .05
    current = s2s.SoundDevicePlaybackController(generated_gain=GAIN);current.active_token = 1
    result = await current.play_stream(frames())
    actual = output(native)
    expected = np.asarray(first + second, dtype=np.float32) * np.float32(GAIN)
    assert np.array_equal(actual[24:1600], expected[24:])
    assert actual[800] == actual[799] and actual[0] == actual[-1] == 0
    assert np.max(np.abs(actual)) < .89
    assert result.completed and result.written_samples == 1624


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['play', 'play_owned_pcm', 'play_stream'])
async def test_generated_gain_is_stable_across_semantic_requests(native, method):
    controller = s2s.SoundDevicePlaybackController(generated_gain=GAIN)
    for token, value in enumerate((.05, .75), start=1):
        controller.active_token = token
        audio = s2s.AudioChunk((value,) * 800, 8000, token)
        if method == 'play_stream':
            async def frames(): yield audio
            result = await controller.play_stream(frames())
        elif method == 'play_owned_pcm':
            result = await controller.play_owned_pcm(audio, lambda: True)
        else:
            result = await controller.play(audio)
        assert result.completed
        assert np.array_equal(output(native)[24:776],
            np.asarray(audio.samples, dtype=np.float32)[24:776] * np.float32(GAIN))


@pytest.mark.asyncio
async def test_recorded_bypass_matches_previous_normalization_and_keeps_headless_lifecycle(native):
    audio = s2s.AudioChunk((.05,) * 300 + (.8,) * 500, 8000, 1)
    old = s2s.SoundDevicePlaybackController();old.active_token = 1
    assert (await old.play_owned_pcm(audio, lambda: True)).completed
    expected = output(native)
    calls = []
    controller = _HeadlessTurnTakingPlaybackController(None,
        lambda sid: calls.append('output_started'), lambda owner: calls.append('output_finished'))
    controller.configure_generated_gain(GAIN);controller.active_token = 1
    result = await controller.play_recorded_pcm(audio, lambda: True,
        on_started=lambda: calls.append('driver_started'))
    assert result.completed and np.array_equal(output(native), expected)
    assert calls == ['output_started', 'driver_started', 'output_finished']
    assert controller.generated_gain == GAIN


@pytest.mark.asyncio
@pytest.mark.parametrize('recorded', [False, True])
async def test_gain_paths_preserve_current_owner_revocation(native, recorded):
    controller = s2s.SoundDevicePlaybackController(generated_gain=GAIN);controller.active_token = 1
    calls = 0
    def owner():
        nonlocal calls
        calls += 1
        return not native or not native[-1].writes
    method = controller.play_recorded_pcm if recorded else controller.play_owned_pcm
    result = await method(s2s.AudioChunk((.05,) * 12000, 8000, 1), owner)
    assert calls and not result.completed and result.written_samples == 1000


@pytest.mark.parametrize('value', [True, False, 0, -.1, 1.01, float('nan'), float('inf'), '0.5', 1e-100])
def test_generated_gain_rejects_invalid_or_unrepresentable_values(value):
    with pytest.raises(ValueError):
        s2s.SoundDevicePlaybackController(generated_gain=value)


@pytest.mark.asyncio
async def test_gain_recipe_cannot_change_mid_playback():
    controller = s2s.SoundDevicePlaybackController(generated_gain=GAIN)
    async with controller._play_lock:
        with pytest.raises(RuntimeError): controller.configure_generated_gain(None)
    assert controller.generated_gain == GAIN


@pytest.mark.parametrize('change', [None, 'model_sha256', 'adapter_sha256', 'reference_sha256',
                                  'configuration_ready', 'provider', 'requested_route', 'other_route', 'conversion'])
@pytest.mark.parametrize('override', [False, True])
def test_api_applies_gain_only_to_the_verified_c21_identity(monkeypatch, change, override):
    from app.foundation import experimental_voice
    monkeypatch.delenv('MISHKA_VOICE_CONVERSION', raising=False)
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace())
    identity = dict(C21)
    if change == 'configuration_ready': identity[change] = False
    elif change and change not in {'other_route', 'conversion'}: identity[change] = 'different'
    provider = SimpleNamespace(configuration_readiness=lambda: identity)
    monkeypatch.setattr(experimental_voice, 'create_experimental_tts_provider', lambda *args: provider)
    monkeypatch.setattr(api, 'RVCV2Provider', lambda **kwargs:
        SimpleNamespace(configuration_readiness=lambda: {'configuration_ready': True}))
    settings = Settings(profile='production_qwen_rvc', llm_provider='ollama', validation_provider='ollama',
        tts_provider='vox555' if change == 'other_route' else 'shtorm_ru',
        voice_conversion='rvc_v2' if change == 'conversion' else 'off')
    playback = (_HeadlessTurnTakingPlaybackController(None, lambda sid: None, lambda owner: None)
                if override else None)
    if playback is not None: playback.configure_generated_gain(GAIN)
    engine, _, _ = api._build_s2s(settings, Path('.'), playback_override=playback)
    assert engine.playback.generated_gain == (GAIN if change is None else None)
    if override:
        assert engine.playback is playback
        assert playback.leading_silence_ms == playback.trailing_silence_ms == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('response_id', ['PHRASE_001', 'RINGTONE', 'fixed_aibolit_v1'])
@pytest.mark.parametrize('legacy', [False, True])
async def test_recorded_asset_dispatch_uses_explicit_bypass_or_legacy_backend(tmp_path, response_id, legacy):
    from test_owned_private_pcm import HANDLE, install, setup
    stand = await setup();calls = []
    async def record(kind, audio, owner, **kwargs):
        assert owner();calls.append(kind)
        return s2s.PCMPlaybackResult(0, len(audio.samples), True, True)
    class Legacy:
        active_token = 0
        async def play_owned_pcm(self, audio, owner, **kwargs): return await record('legacy', audio, owner, **kwargs)
        async def stop(self): pass
    class Current(Legacy):
        async def play_recorded_pcm(self, audio, owner, **kwargs): return await record('recorded', audio, owner, **kwargs)
    stand.playback = Legacy() if legacy else Current()
    handle = replace(HANDLE, response_id=response_id);install(stand, handle)
    path = tmp_path/'public.wav'
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(8000);wav.writeframes(b'\x00\x10' * 64)
    try:
        await stand._play_asset_audio(handle.session_id, response_id, str(path), handle.token, handle=handle)
        assert calls == ['legacy' if legacy else 'recorded']
    finally: await stand.aclose()


@pytest.mark.parametrize('change', [None, 'model_sha256', 'adapter_sha256', 'reference_sha256',
    'recipe_sha256', 'conditioning_mode', 'configuration_ready', 'provider', 'requested_route',
    'missing_recipe', 'missing_mode', 'malformed_recipe', 'malformed_mode', 'truthy_ready', 'conversion'])
@pytest.mark.parametrize('override', [False, True])
def test_approved_continuation_uses_exact_gain_and_bad_identity_never_normalizes(monkeypatch, change, override):
    from app.foundation import experimental_voice
    monkeypatch.delenv('MISHKA_VOICE_CONVERSION', raising=False)
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace())
    identity = dict(C21, conditioning_mode='continuation_only',
        recipe_sha256='9f7efcb119fd2258c9dcaf64316d8a8eeabd0aa96e76204b4012f03f31c3636f')
    if change == 'configuration_ready':
        identity[change] = False
    elif change == 'malformed_recipe':
        identity['recipe_sha256'] = ['untrusted']
    elif change == 'malformed_mode':
        identity['conditioning_mode'] = ['untrusted']
    elif change == 'truthy_ready':
        identity['configuration_ready'] = 1
    elif change == 'missing_recipe':
        identity.pop('recipe_sha256')
    elif change == 'missing_mode':
        identity.pop('conditioning_mode')
    elif change and change != 'conversion':
        identity[change] = 'different'
    monkeypatch.setattr(experimental_voice, 'create_experimental_tts_provider',
                        lambda *args: SimpleNamespace(configuration_readiness=lambda: identity))
    settings = Settings(profile='production_qwen_rvc', llm_provider='ollama', validation_provider='ollama',
        tts_provider='shtorm_ru', voice_conversion='rvc_v2' if change == 'conversion' else 'off')
    playback = (_HeadlessTurnTakingPlaybackController(None, lambda sid: None, lambda owner: None)
                if override else None)
    if change is not None:
        with pytest.raises(RuntimeError, match='conditioning_recipe_calibration_required'):
            api._build_s2s(settings, Path('.'), playback_override=playback)
    else:
        engine, _, _ = api._build_s2s(settings, Path('.'), playback_override=playback)
        assert engine.playback.generated_gain == GAIN
        if override:
            assert engine.playback is playback

@pytest.mark.asyncio
@pytest.mark.parametrize('method',['play_owned_pcm','play_recorded_pcm','play_stream'])
@pytest.mark.parametrize('gain',[None,GAIN])
async def test_c21_full_and_stream_use_the_same_device_latency(native,method,gain):
    controller=s2s.SoundDevicePlaybackController(generated_gain=gain);controller.active_token=1
    audio=s2s.AudioChunk((.05,)*800,8000,1)
    if method=='play_stream':
        async def frames():yield audio
        result=await controller.play_stream(frames())
    else:result=await getattr(controller,method)(audio,lambda:True)
    assert result.completed
    assert native[-1].options.get('latency') == (.1 if gain==GAIN else None)

@pytest.mark.asyncio
@pytest.mark.parametrize('revoke',[False,True])
async def test_full_pcm_is_ready_before_device_start_and_rechecks_owner(monkeypatch,revoke):
    events=[];current=[True]
    class Stream:
        def __init__(self,**kw):events.append('open')
        def start(self):events.append('start')
        def write(self,values):return False
        def stop(self):pass
        def abort(self):pass
        def close(self):pass
    monkeypatch.setitem(sys.modules,'sounddevice',SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr(s2s,'_ensure_sounddevice_ready',lambda *a,**k:None)
    player=s2s.SoundDevicePlaybackController(generated_gain=GAIN);player.active_token=1
    normalize=player._normalize_pcm
    def prepare(*a,**kw):
        events.append('prepared');current[0]=not revoke
        return normalize(*a,**kw)
    monkeypatch.setattr(player,'_normalize_pcm',prepare)
    result=await player.play_owned_pcm(s2s.AudioChunk((.05,)*800,8000,1),lambda:current[0])
    assert result.completed is (not revoke)
    assert events==(['prepared'] if revoke else ['prepared','open','start'])
