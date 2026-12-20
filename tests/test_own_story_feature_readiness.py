"""No actual network: release evidence must not re-probe or expose a receipt."""
from dataclasses import asdict, replace
import json
import time
from types import SimpleNamespace
import os

import httpx
import pytest

from app.foundation.stand import create_stand_app
from app.foundation.config import Settings
from app.foundation.personal_story import own_story_readiness
from app.foundation.s2s import OllamaLLMProvider
from app.foundation.story_context import StoryBackendContract, StoryContextReceipt, load_story_contracts, refresh_story_contracts
from app.foundation.validation import AsyncResponseValidator, OllamaMiniLLMValidator

URL = 'http://127.0.0.1:11434'
VERSION = '0.40.11'
MODELS = {'generator': 'synthetic-gen-id', 'validator': 'synthetic-validator-id'}
DIGESTS = {'generator': 'a'*64, 'validator': 'b'*64}


@pytest.mark.parametrize('first', ['validator', 'generator'])
@pytest.mark.parametrize('remaining,expected', [
    (72 * 3600 + 1, 'dated'), (72 * 3600, 'renew'), (1, 'renew'),
    (0, 'expired'), (-60, 'expired'),
])
def test_operator_deadline_is_the_earlier_role_in_memory(first, remaining, expected, monkeypatch):
    from app.foundation.personal_story import story_renewal_window

    now = 1_800_000_000
    monkeypatch.setattr(time, 'time', lambda: now)
    contracts = {}
    for role in MODELS:
        receipt = StoryContextReceipt(**receipt_data(role))
        deadline = now + (remaining if role == first else 6 * 86400)
        contracts[role] = StoryBackendContract(replace(receipt, expires_at=deadline))
    app = SimpleNamespace(bounded_s2s=SimpleNamespace(
        story_backend_receipt_load='loaded', story_backend_contracts=contracts))
    assert story_renewal_window(app) == {'state': expected, 'expires_at': now + remaining}
    # A date cannot confer capability, refresh the runner or alter the gate.
    assert own_story_readiness(app)['ready'] is False
    assert all(c.verification_state == 'not_checked' for c in contracts.values())
    contracts[first].receipt = replace(contracts[first].receipt, expires_at=float('nan'))
    assert story_renewal_window(app) == {'state': 'unverified'}
    contracts.pop(first)
    assert story_renewal_window(app) == {'state': 'unverified'}


def receipt_data(role):
    return asdict(StoryContextReceipt(URL, MODELS[role], DIGESTS[role], VERSION, 32768, 2048,
        time.time() + 900, truncate_false_verified=True, shift_false_verified=True))


@pytest.mark.parametrize('setup,expected', [
    ('unset','not_configured'),('missing','missing'),('invalid','invalid'),
    ('unreadable','unreadable'),('symlink','invalid'),('directory','invalid'),
    ('receipt_ok','loaded')])
def test_loader_reports_only_fixed_receipt_status(tmp_path, monkeypatch, setup, expected):
    path = tmp_path/'synthetic-private-receipt.json'
    if setup=='unset': path=''
    elif setup=='invalid': path.write_text('malformed-fixture: no contents should leave loader')
    elif setup=='symlink':
        target=tmp_path/'unfollowed'
        target.write_text(json.dumps({role:receipt_data(role) for role in MODELS}))
        path.symlink_to(target)
    elif setup=='directory': path.mkdir()
    elif setup in {'unreadable','receipt_ok'}:
        path.write_text(json.dumps({role:receipt_data(role) for role in MODELS}))
        if setup=='unreadable':
            original=os.open
            def denied(name,*args,**kwargs):
                if name==str(path): raise PermissionError('synthetic no disclosure')
                return original(name,*args,**kwargs)
            monkeypatch.setattr(os,'open',denied)
    report={}
    dependencies=load_story_contracts(str(path),base_url=URL,generator_model=MODELS['generator'],
                 validator_model=MODELS['validator'],receipt_load=report)
    assert report == {'state':expected}
    assert set(dependencies)==(set(MODELS) if setup=='receipt_ok' else set())


@pytest.mark.asyncio
async def test_status_tracks_observed_verification_without_reprobing_or_unblocking(tmp_path):
    path=tmp_path/'synthetic-private-receipt.json'
    path.write_text(json.dumps({role:receipt_data(role) for role in MODELS}))
    actual={}
    contracts=load_story_contracts(str(path),base_url=URL,generator_model=MODELS['generator'],
                  validator_model=MODELS['validator'],receipt_load=actual)
    calls=[]
    states={'generator': True, 'validator': False}
    for role,c in contracts.items():
        async def metadata(endpoint, role=role):
            calls.append((role, endpoint))
            if endpoint=='/api/version':return {'version':VERSION}
            assert endpoint=='/api/ps'
            return {'models':[{'name':MODELS[role],'digest':DIGESTS[role],
                       'runner':'llamacpp','context_length':8192}] if states[role] else []}
        c._metadata=metadata
    app=SimpleNamespace(audio=SimpleNamespace(private_pcm_supported=True, play_pcm_owned=lambda *a:None),
        bounded_s2s=SimpleNamespace(
            story_backend_receipt_load=actual['state'], story_backend_contracts=contracts,
            llm=OllamaLLMProvider(URL,MODELS['generator'],1, num_ctx=4096,
                                  story_backend_contract=contracts['generator']),
            tts=SimpleNamespace(synthesize=lambda *a:None),
            voice=SimpleNamespace(convert_private=lambda *a:None),
            response_validator=AsyncResponseValidator(mini=OllamaMiniLLMValidator(
                URL,MODELS['validator'],num_ctx=4096,story_backend_contract=contracts['validator']))))
    def expected(state,*,ready=False):
        before=list(calls)
        got=own_story_readiness(app)
        assert got=={'state':state,'receipt':'loaded','ready':ready}
        assert before==calls
    expected('awaiting_verification')
    assert not await refresh_story_contracts(app.bounded_s2s)
    expected('backend_unverified')
    states['validator']=True
    expected('backend_unverified')  # no new automatic probes or optimistic enable.
    assert await refresh_story_contracts(app.bounded_s2s)
    expected('ready',ready=True)
    app.audio.private_pcm_supported=False
    expected('private_pcm_unavailable')
    app.audio.private_pcm_supported=True
    app.bounded_s2s.response_validator.enable_llm=False
    expected('dependency_not_capable')
    app.bounded_s2s.response_validator.enable_llm=True
    contracts['validator'].receipt=replace(contracts['validator'].receipt,expires_at=time.time()-1)
    expected('receipt_not_current')


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
async def test_only_authorized_stand_diagnostics_exposes_feature(tmp_path, monkeypatch, configured):
    from app.foundation import personal_story

    path_sentinel=tmp_path/'synthetic-private-receipt-not-created.json'
    token='synthetic_feature_full_stand_' + 'b'*35
    monkeypatch.delenv('STAND_ACCESS_TOKEN', raising=False)
    api=create_stand_app(Settings(profile='mock',stand_access_token=token if configured else '',
        story_backend_receipt_path=str(path_sentinel)))
    stand=api.state.stand
    assert stand.application.bounded_s2s.story_backend_receipt_load == 'missing'
    seen=[]
    original_status=personal_story.own_story_readiness
    def status(app):
        seen.append(app)
        return original_status(app)

    # No additional receipt/network activity after startup, even when a new
    # file appears. Reading unrelated existing health assets is not barred.
    path_sentinel.write_text('synthetic secret after startup')
    original_os_open=os.open
    original_stream_open=type(path_sentinel).open
    def still_no_receipt(path,*args,**kw):
        if path==str(path_sentinel):
            pytest.fail('runtime status tried to reopen receipt')
        return original_os_open(path,*args,**kw)
    def still_no_receipt_path(path,*args,**kw):
        if path==path_sentinel:
            pytest.fail('runtime status tried to reread receipt')
        return original_stream_open(path,*args,**kw)
    async def no_metadata(_):
        pytest.fail('runtime status attempted metadata refresh')

    monkeypatch.setattr(os,'open',still_no_receipt)
    monkeypatch.setattr(type(path_sentinel),'open',still_no_receipt_path)
    monkeypatch.setattr(StoryBackendContract,'refresh',no_metadata)
    monkeypatch.setattr(personal_story,'own_story_readiness',status)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://stand') as browser:
            for route in ('/ready','/health/ready','/health'):
                for headers in ({},{'x-stand-token':token}):
                    result=await browser.get(route,headers=headers)
                    assert result.status_code in {200,503}
                    assert 'feature_readiness' not in result.json()
            boundary={'x-stand-token':token}
            operator = await browser.get('/stand/operator', headers=boundary)
            assert operator.status_code == (200 if configured else 503)
            if configured:
                assert operator.headers['cache-control'] == 'no-store'
                assert operator.json()['health']['story_renewal'] == {'state': 'unverified'}
                engine = stand.application.bounded_s2s
                original_contracts = engine.story_backend_contracts
                try:
                    generator, validator = [StoryBackendContract(StoryContextReceipt(**receipt_data(role)))
                                            for role in ('generator', 'validator')]
                    engine.story_backend_receipt_load = 'loaded'
                    engine.story_backend_contracts = {'generator': generator, 'validator': validator}
                    fresh = await browser.get('/stand/operator', headers=boundary)
                    assert fresh.json()['health']['story_renewal'] == {
                        'state': 'renew', 'expires_at': min(generator.receipt.expires_at, validator.receipt.expires_at)}
                    assert all(value not in fresh.text for value in (*MODELS.values(), *DIGESTS.values(), URL))
                    assert 'feature_readiness' not in fresh.text
                finally:
                    engine.story_backend_contracts = original_contracts
                    engine.story_backend_receipt_load = 'missing'
            else:
                assert 'story_renewal' not in operator.text
            assert token not in operator.text and str(path_sentinel) not in operator.text
            for route in ('/stand/health','/stand/trace','/stand/state'):
                result=await browser.get(route,headers=boundary)
                assert result.status_code==200
                assert 'feature_readiness' not in result.json()
            assert not seen

            for headers in ({},{'x-stand-token':'wrong'}):
                result=await browser.get('/stand/diagnostics',headers=headers)
                assert result.status_code==(401 if configured else 200)
                assert 'feature_readiness' not in result.json()
            result=await browser.get('/stand/diagnostics?token='+token)
            assert result.status_code==(401 if configured else 200)
            assert 'feature_readiness' not in result.json() and not seen

            result=await browser.get('/stand/diagnostics',headers=boundary)
            assert result.status_code==200
            body=result.json()
            assert {'health','trace','diagnostics','physical_lighting'}.issubset(body)
            assert str(path_sentinel) not in result.text and token not in result.text
            if configured:
                assert result.headers['cache-control']=='no-store'
                assert body['feature_readiness']['own_story_6']=={
                    'state':'receipt_missing','receipt':'missing','ready':False}
                assert seen==[stand.application]
                saved=stand.application.bounded_s2s.story_backend_receipt_load
                stand.application.bounded_s2s.story_backend_receipt_load='not_configured'
                try:
                    follow=await browser.get('/stand/diagnostics',headers=boundary)
                    assert follow.json()['feature_readiness']['own_story_6']=={
                        'state':'receipt_unconfigured','receipt':'not_configured','ready':False}
                    assert seen == [stand.application] * 2
                finally:
                    stand.application.bounded_s2s.story_backend_receipt_load=saved
            else:
                assert 'feature_readiness' not in body and not seen
    finally:
        await stand.aclose()
