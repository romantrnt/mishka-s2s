"""Expo ordered card doctors through the actual day menu and trusted PCM path."""
import json

import pytest
from app.foundation.validation import AsyncResponseValidator, OllamaMiniLLMValidator
from test_profile_onboarding import Harness


def expo_card(age=8, names=('Первый специалист', 'Второй специалист')):
    return {'contract_version': 'expo.phone.v1', 'valid_until': '2029-01-01T00:01:00+00:00',
        'patient_profile': {'name':'Синтетик', 'age_years':age, 'sex':'unknown', 'schedule':[
            {'position':position, 'code':f'synthetic-{position}', 'name':name}
            for position, name in enumerate(names, 1)]}}


@pytest.mark.asyncio
@pytest.mark.parametrize('age', [8, None])
@pytest.mark.parametrize('names', [('Первый специалист', 'Второй специалист'), ()])
async def test_actual_day_slot1_uses_undated_card_order_and_personalize_only(age, names):
    h = Harness(expo_card(age, names))
    spoken, semantic = [], []
    try:
        assert (await h.ready())['reason'] == 'profile_ready'
        h.state.mode, h.state.handset = 'root_menu', 'up'
        await h.send('ButtonPressed', {'button_id':7})
        assert [(item['slot'],item['id']) for item in h.state.scene_menu_descriptor['items']] == [
            (1,'schedule'),(2,'date'),(3,'weather')]
        await h.send('ButtonReleased', {'button_id':7})
        assert h.state.identity_capabilities == ['personalize']
        mini = OllamaMiniLLMValidator()
        async def reject(payload):
            semantic.append(payload)
            raise AssertionError('Private doctor names must not enter a model')
        mini._request_bytes = reject
        h.app.bounded_s2s.response_validator = AsyncResponseValidator(mini)
        synthesize = h.app.bounded_s2s.tts.delegate.synthesize
        async def record(value, *args):
            spoken.append(value)
            return await synthesize(value, *args)
        h.app.bounded_s2s.tts.delegate.synthesize = record
        result = await h.send('ButtonPressed', {'button_id':1})
        assert h.state.active_audio_id == 'TYPED_CARD_DOCTORS'
        assert spoken and not semantic
        text = spoken[-1]
        if names:
            assert text.index(names[0]) < text.index(names[1])
            assert 'по порядку' in text and 'Даты, времени и кабинета у меня нет' in text
        else:
            assert 'пока не выбраны врачи' in text
        assert 'сегодня' not in text and '2029' not in text
        public = json.dumps((result,h.state.snapshot(),h.app.audio.commands),ensure_ascii=False)
        assert all(name not in public for name in names)
        assert await h.app._render_typed_audio(h.boundary.session_id,'Произвольный чужой текст.',
            {'content_id':'TYPED_CARD_DOCTORS'},0,lambda:True) is None
        assert not semantic
        await h.complete()
        assert h.state.mode == 'schedule_weather'
        await h.send('ButtonReleased', {'button_id':1})
        await h.send('ButtonPressed', {'button_id':7})
        assert h.state.mode == 'root_menu'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cause', ['expire', 'no_personalize'])
async def test_day_slot1_cannot_use_expired_or_ungranted_expo_doctors(cause):
    h = Harness(expo_card())
    spoken = []
    try:
        await h.ready()
        h.state.mode, h.state.handset = 'root_menu', 'up'
        await h.send('ButtonPressed', {'button_id':7})
        await h.send('ButtonReleased', {'button_id':7})
        if cause == 'expire':
            h.clock[0] = h.state.identity_expires_monotonic
            await h.app.expire_identity_leases()
        else:
            h.state.identity_capabilities = []
        synthesize = h.app.bounded_s2s.tts.delegate.synthesize
        async def record(value, *args):
            spoken.append(value)
            return await synthesize(value, *args)
        h.app.bounded_s2s.tts.delegate.synthesize = record
        await h.send('ButtonPressed', {'button_id':1})
        if cause == 'expire':
            assert h.state.active_audio_id is None and h.state.mode == 'session_closed'
            assert not h.app._canonical_profiles
        else:
            assert h.state.active_audio_id == 'TYPED_SCHEDULE'
        assert not any('Первый специалист' in text or 'Второй специалист' in text for text in spoken)
        assert all(command.get('response_id') != 'TYPED_CARD_DOCTORS' for command in h.app.audio.commands)
    finally:
        await h.close()
