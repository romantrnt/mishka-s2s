"""Actual ASGI upload/continuous onset; no providers, devices or private audio."""
import asyncio
from contextlib import asynccontextmanager
import struct

import httpx
import pytest

from app.foundation.s2s import STTResult, _AUDIO_OWNER_CANCELLED
from test_browser_capture_lifecycle import BrowserCapture


@asynccontextmanager
async def capture(*, held=True):
    h = await BrowserCapture().start()
    entered, release = asyncio.Event(), asyncio.Event()
    received = []

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            received.append(audio.samples)
            if len(received) == 1:
                entered.set()
                if held:
                    await release.wait()
            return STTResult('', .99, 0., False)

    h.app.s2s_audio.recognizer = Recognizer()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=h.api,
                raise_app_exceptions=False), base_url='http://stand',
                headers={'x-stand-token': 'capture-lifecycle-test'}) as client:
            yield h, client, received, entered, release
    finally:
        release.set()
        await h.close()


async def upload(client, samples):
    return await client.post('/stand/audio/pcm?session_id=stand',
        content=struct.pack('<' + 'f' * len(samples), *samples))


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint_in_file', [False, True])
async def test_continuous_onset_cancels_file_as_json_and_never_feeds_its_tail(endpoint_in_file):
    async with capture() as (h, client, received, entered, release):
        samples = (.125,) * 6144
        if endpoint_in_file:
            samples += (0.,) * (512 * 18) + (.75,) * 4096
        request = asyncio.create_task(upload(client, samples))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert not h.stand._audio_collection_leases
            onset = await h.stand.inject_pcm((.25,) * 6144, 16000, h.sid,
                flush_silence=False, wait_for_turn=False, _finished_upload=False)
            assert onset['reason'] == 'collecting'
            response = await asyncio.wait_for(request, 3)
            assert response.status_code == 200
            result = response.json()
            assert result['reason'] == 'audio_turn_cancelled'
            assert result['audio_status'] == 'cancelled'
            assert result['outputs'] == [] and not result['pending']
            assert len(received) == 1
            ingress = h.app.s2s_audio.ingress[h.sid]
            assert .75 not in ingress.buffer._samples
            assert .75 not in ingress._vad_pending
            assert ingress.active and .25 in ingress.buffer._samples
            # The newer continuous utterance survives; a later file is clean.
            await h.stand.inject_pcm((0.,) * (512 * 18), 16000, h.sid,
                flush_silence=False, wait_for_turn=True, _finished_upload=False)
            fresh = await upload(client, (.375,) * 6144)
            assert fresh.status_code == 200 and fresh.json()['reason'] == 'audio_retry'
            assert len(received) == 3 and .375 in received[-1] and .75 not in received[-1]
            assert not h.stand.errors and not h.stand._audio_collection_leases
        finally:
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)


@pytest.mark.asyncio
async def test_same_finished_file_without_onset_completes_normally():
    async with capture(held=False) as (h, client, received, *_):
        response = await upload(client, (.125,) * 6144)
        assert response.status_code == 200 and response.json()['reason'] == 'audio_retry'
        assert len(received) == 1 and received[0][:6144] == (.125,) * 6144
        assert not h.stand.errors and not h.stand._audio_collection_leases


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel_at', [1, 13])
async def test_tagged_cancel_stops_both_body_and_silence_flush(cancel_at):
    async with capture() as (h, *_):
        calls = 0

        async def receive(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == cancel_at:
                raise asyncio.CancelledError(_AUDIO_OWNER_CANCELLED)
            return {'reason': 'collecting', 'outputs': []}

        h.app.receive_audio_async = receive
        result = await h.stand.inject_pcm((.125,) * 6144, 16000, h.sid)
        assert result['reason'] == 'audio_turn_cancelled'
        assert calls == cancel_at and not h.stand._audio_collection_leases


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['unmarked', 'shutdown', 'closed', 'request_cancel'])
async def test_real_transport_cancel_and_shutdown_are_not_consumed(boundary):
    async with capture() as (h, *_):
        entered, release = asyncio.Event(), asyncio.Event()

        async def receive(*args, **kwargs):
            entered.set()
            if boundary == 'request_cancel':
                await release.wait()
                return {'reason': 'collecting', 'outputs': []}
            if boundary == 'shutdown':
                h.app._identity_shutdown = True
            elif boundary == 'closed':
                h.stand._closed = True
            raise asyncio.CancelledError(*(() if boundary == 'unmarked' else (_AUDIO_OWNER_CANCELLED,)))

        h.app.receive_audio_async = receive
        request = asyncio.create_task(h.stand.inject_pcm((.125,) * 512, 16000, h.sid))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            if boundary == 'request_cancel':
                request.cancel('actual_transport_cancel')
            with pytest.raises(asyncio.CancelledError):
                await request
            assert not h.stand._audio_collection_leases
        finally:
            h.app._identity_shutdown = False
            h.stand._closed = False
            release.set()
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
