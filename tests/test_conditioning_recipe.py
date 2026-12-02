"""Conditioning identity and CPU contracts; no model, device or network work."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.foundation import experimental_voice as voice
from test_experimental_voice import configured


def manifest_prompt(manifest, *, mode=None, text='Это публичная проверочная фраза'):
    data = json.loads(manifest.read_text())
    spec = data['routes']['shtorm_ru']
    spec.update(prompt_wav=spec['reference_audio'], prompt_text=text)
    if mode is not None:
        spec['conditioning_mode'] = mode
    manifest.write_text(json.dumps(data))


def load_worker():
    path = Path(__file__).resolve().parents[1] / 'scripts/experimental_tts_worker.py'
    spec = importlib.util.spec_from_file_location('conditioning_worker', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_recipe_identifies_prompt_and_is_not_just_model_reference(configured):
    _, manifest, _ = configured('shtorm_ru')
    manifest_prompt(manifest)
    before = voice._load_route('shtorm_ru', manifest)
    manifest_prompt(manifest, text='Другая публичная проверочная фраза')
    after = voice._load_route('shtorm_ru', manifest)
    assert before['conditioning_mode'] == after['conditioning_mode'] == 'combined'
    assert before['recipe_sha256'] != after['recipe_sha256']


def test_explicit_continuation_drops_reference_only_for_long_text():
    worker = load_worker()
    config = dict(route='shtorm_ru', conditioning_mode='continuation_only',
                  reference_audio='/private/reference.wav', prompt_wav='/private/prompt.wav',
                  prompt_text='Публичная фраза')
    assert worker._vox_prompt_kwargs(config, 'Полная связная фраза') == {
        'prompt_wav_path': '/private/prompt.wav', 'prompt_text': 'Публичная фраза. '}
    assert worker._vox_prompt_kwargs(config, 'четыре') == {'reference_wav_path': '/private/reference.wav'}


@pytest.mark.parametrize('mode', ['combined', 'reference_only', '', 'invalid', None, 1])
def test_manifest_only_accepts_explicit_continuation_enum(configured, mode):
    _, manifest, _ = configured('shtorm_ru')
    manifest_prompt(manifest)
    data = json.loads(manifest.read_text())
    data['routes']['shtorm_ru']['conditioning_mode'] = mode
    manifest.write_text(json.dumps(data))
    with pytest.raises(voice.ExperimentalVoiceUnavailable):
        voice._load_route('shtorm_ru', manifest)


@pytest.mark.parametrize('route', ['qwen765', 'vox555', 'voxcpm765'])
def test_other_routes_cannot_opt_in(configured, route):
    _, manifest, _ = configured(route)
    data = json.loads(manifest.read_text())
    data['routes'][route]['conditioning_mode'] = 'continuation_only'
    manifest.write_text(json.dumps(data))
    with pytest.raises(voice.ExperimentalVoiceUnavailable):
        voice._load_route(route, manifest)


@pytest.mark.parametrize('missing', ['prompt_wav', 'prompt_text', 'both'])
def test_continuation_requires_complete_verified_prompt(configured, missing):
    _, manifest, _ = configured('shtorm_ru')
    manifest_prompt(manifest, mode='continuation_only')
    data = json.loads(manifest.read_text())
    for key in ('prompt_wav', 'prompt_text') if missing == 'both' else (missing,):
        del data['routes']['shtorm_ru'][key]
    manifest.write_text(json.dumps(data))
    with pytest.raises(voice.ExperimentalVoiceUnavailable):
        voice._load_route('shtorm_ru', manifest)


def test_worker_rechecks_recipe_and_its_verified_prompt_inventory(configured):
    worker = load_worker()
    _, manifest, _ = configured('shtorm_ru')
    manifest_prompt(manifest, mode='continuation_only')
    original = voice._load_route('shtorm_ru', manifest)
    worker.validate_recipe(original)
    for key, value in [('conditioning_mode', 'combined'), ('prompt_text', 'Подмена'),
                       ('prompt_wav', '/other.wav'), ('recipe_sha256', '0' * 64),
                       ('prompt_wav_sha256', '0' * 64), ('prompt_text_sha256', '0' * 64)]:
        altered = dict(original, **{key: value})
        with pytest.raises(ValueError):
            worker.validate_recipe(altered)


@pytest.mark.parametrize('target,short', [('1234567', True), ('12345678', False),
                                         ('чет+ыре!', True), ('од+ин раз', True),
                                         ('нажм+и од+ин раз', False)])
def test_legacy_and_continuation_preserve_short_boundary(target, short):
    worker = load_worker()
    legacy = dict(route='shtorm_ru', reference_audio='/r.wav', prompt_wav='/p.wav',
                  prompt_text='Публичная фраза  ')
    expected = {'reference_wav_path': '/r.wav'}
    if not short:
        expected.update(prompt_wav_path='/p.wav', prompt_text='Публичная фраза. ')
    assert worker._vox_prompt_kwargs(legacy, target) == expected
    explicit = dict(legacy, conditioning_mode='continuation_only')
    if not short:
        expected.pop('reference_wav_path')
    assert worker._vox_prompt_kwargs(explicit, target) == expected


def test_ready_and_request_metadata_are_path_free_and_recipe_specific(configured):
    import asyncio
    async def scenario():
        _, manifest, _ = configured('shtorm_ru')
        manifest_prompt(manifest)
        legacy = voice.create_experimental_tts_provider('shtorm_ru', manifest)
        manifest_prompt(manifest, mode='continuation_only')
        candidate = voice.create_experimental_tts_provider('shtorm_ru', manifest)
        try:
            assert legacy.configuration_readiness()['recipe_sha256'] != candidate.configuration_readiness()['recipe_sha256']
            await candidate.synthesize('Связная проверочная фраза', 1, lambda: False)
            for metadata in [candidate.configuration_readiness(), candidate.readiness()['worker_info'],
                             candidate.request_metadata()]:
                assert metadata['conditioning_mode'] == 'continuation_only'
                assert metadata['recipe_sha256'] == candidate._config['recipe_sha256']
                assert candidate._config['prompt_text'] not in json.dumps(metadata, ensure_ascii=False)
                assert str(manifest.parent) not in json.dumps(metadata)
        finally:
            await legacy.close()
            await candidate.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('phase', ['ready', 'audio', 'stream', 'effective'])
def test_forged_recipe_ipc_fails_closed(configured, phase):
    import asyncio
    async def scenario():
        provider, _, worker_path = configured('shtorm_ru')
        source = worker_path.read_text()
        op = {'ready': 'ready', 'audio': 'audio', 'stream': 'audio_chunk', 'effective': 'audio_chunk'}[phase]
        key = 'effective_conditioning_mode' if phase == 'effective' else 'recipe_sha256'
        source = source.replace('    sys.stdout.buffer.write(json.dumps(value)',
            f'    if value.get("op") == "{op}": value["{key}"] = "bad"\n    sys.stdout.buffer.write(json.dumps(value)')
        assert source != worker_path.read_text()
        compile(source, str(worker_path), 'exec')
        worker_path.write_text(source)
        try:
            with pytest.raises(voice.ExperimentalVoiceUnavailable) as failure:
                if phase == 'ready':
                    await provider.start()
                elif phase in {'stream', 'effective'}:
                    async for _ in provider.synthesize_audio_stream('Связная фраза', 1, lambda: False, first_chunk=True):
                        pass
                else:
                    await provider.synthesize('Связная фраза', 1, lambda: False)
            expected = ('worker identity mismatch' if phase == 'ready' else
                        'stream identity mismatch' if phase in {'stream', 'effective'} else
                        'worker conditioning recipe mismatch')
            assert isinstance(failure.value.__cause__, ValueError)
            assert str(failure.value.__cause__) == expected
            assert provider.request_metadata().get('actual_route') is None
        finally:
            await provider.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('conversion', ['off', 'rvc_v2'])
def test_uncalibrated_candidate_cannot_fall_back_to_rms_normalization(monkeypatch, conversion):
    import sys
    from app.foundation import api
    from app.foundation.config import Settings
    monkeypatch.delenv('MISHKA_VOICE_CONVERSION', raising=False)
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace())
    candidate = SimpleNamespace(configuration_readiness=lambda: {
        'configuration_ready': True, 'conditioning_mode': 'continuation_only'})
    monkeypatch.setattr(voice, 'create_experimental_tts_provider', lambda *args: candidate)
    settings = Settings(profile='production_qwen_rvc', llm_provider='ollama', validation_provider='ollama',
                        tts_provider='shtorm_ru', voice_conversion=conversion)
    with pytest.raises(RuntimeError, match='conditioning_recipe_calibration_required'):
        api._build_s2s(settings, Path('.'))


@pytest.mark.asyncio
async def test_cached_public_pcm_invalidates_when_only_recipe_changes():
    from test_public_menu_audio import setup, render
    h, provider, cache, page = setup()
    state = {'model_sha256': provider.model_sha256, 'conditioning_mode': 'combined', 'recipe_sha256': 'a' * 64}
    provider.configuration_readiness = lambda: dict(state)
    try:
        await render(h, page)
        state.update(conditioning_mode='continuation_only', recipe_sha256='b' * 64)
        await render(h, page)
        assert provider.tts_calls == 2
        assert cache.hits == 0
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('text,effective', [('Привет', 'reference_only'), ('Проверочная фраза', 'continuation_only')])
async def test_request_receipt_shows_actual_short_or_continuation_conditioning(configured, native, text, effective):
    _, manifest, _ = configured('shtorm_ru')
    manifest_prompt(manifest, mode='continuation_only')
    provider = voice.create_experimental_tts_provider('shtorm_ru', manifest)
    try:
        if native:
            async for _ in provider.synthesize_audio_stream(text, 1, lambda: False, first_chunk=True):
                pass
        else:
            await provider.synthesize(text, 1, lambda: False)
        receipt = provider.request_metadata()
        assert receipt['conditioning_mode'] == 'continuation_only'
        assert receipt['effective_conditioning_mode'] == effective
        assert receipt['status'] == 'completed'
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_public_export_discloses_configured_recipe_without_private_prompt():
    import httpx
    from app.foundation.config import Settings
    from app.foundation.stand import create_stand_app
    from test_public_menu_audio_export import TOKEN, PATH, QUERY, seed
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN))
    app = api.state.stand.application
    from app.foundation.public_menu_audio import providers
    providers(app)[0].configuration_readiness = lambda: {
        'conditioning_mode': 'continuation_only', 'recipe_sha256': 'c' * 64,
        'prompt_text': 'PRIVATE_PROMPT_CANARY', 'prompt_wav': '/private/prompt.wav'}
    seed(app)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand',
                                     headers={'x-stand-token': TOKEN}) as client:
            response = await client.get(PATH + QUERY)
            assert response.status_code == 200
            source = response.json()['source']
            assert source['conditioning_mode'] == 'continuation_only'
            assert source['recipe_sha256'] == 'c' * 64
            assert 'PRIVATE_PROMPT_CANARY' not in response.text
            assert '/private/prompt.wav' not in response.text
    finally:
        await api.state.stand.aclose()
