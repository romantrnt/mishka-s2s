"""Clinical stories: retain the preparation glow until a real content write returns."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sys
import threading
from types import SimpleNamespace

import pytest
from app.foundation import s2s, stand
from app.foundation.domain import PlaybackHandle
from app.foundation.personal_story import STORY_ID
from app.foundation.stand import HeadlessAudioOutput, UARTLEDController
from test_contextual_story_generation import _make_verified_app


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['ok', 'io_error', 'owner', 'hid', 'token', 'cancel', 'pad_error',
                                     'replaced', 'failed', 'device', 'stale_after_write', 'delayed_error'])
async def test_story_first_pcm_receipt(monkeypatch, outcome):
    loop = asyncio.get_running_loop()
    started, held, release = asyncio.Event(), threading.Event(), threading.Event()
    events, cues, writes = [], [], []
    if outcome == 'delayed_error':
        # Dispatch the first-write notification before owner teardown, but
        # after the worker's second write has already failed.
        real_schedule = loop.call_soon_threadsafe
        held_receipts, driver_failed = [], threading.Event()
        def schedule(callback, *args, **kwargs):
            if getattr(callback, '__name__', '') == 'first_pcm_written':
                held_receipts.append((callback, args, kwargs))
                return
            if held_receipts and driver_failed.is_set():
                cb, a, kw = held_receipts.pop()
                real_schedule(cb, *a, **kw)
            return real_schedule(callback, *args, **kwargs)
        monkeypatch.setattr(loop, 'call_soon_threadsafe', schedule)
    on_thread = threading.get_ident()
    session = 'story-qa'
    handle = PlaybackHandle(session, 0, 'play', 'lease', STORY_ID, 11)
    audio = s2s.AudioChunk((.08,) * 3000, 8000, handle.token)
    owner = SimpleNamespace(offset_ms=0, audio=audio, failed=False, closed=False)
    live, hardware = [True], [True]
    class Device:
        def start(self): pass
        def write(self, values):
            is_content = values.any()
            writes.append('voice' if is_content else 'pad')
            if outcome == 'delayed_error' and writes.count('voice') == 2:
                driver_failed.set()
                raise OSError('device lost')
            if (is_content and not held.is_set()) or outcome == 'pad_error':
                held.set()
                loop.call_soon_threadsafe(started.set)
                assert release.wait(2)
                if outcome in ('io_error', 'pad_error'):
                    raise OSError('device unavailable')
                if outcome == 'stale_after_write':
                    loop.call_soon_threadsafe(live.__setitem__, 0, False)
            return False
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=lambda **k: Device()))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *a: None)
    player = stand._HeadlessTurnTakingPlaybackController(None, lambda sid: None, lambda owner: None)
    player.hardware_current = lambda: hardware[0]
    player.leading_silence_ms = 5
    async def receive(event):
        events.append(event.event_type)
    app = SimpleNamespace(_personal_stories={session: owner}, receive_async=receive,
                          record_audio_diagnostic=lambda *a, **k: None)
    async def source():
        yield audio, ()
        yield replace(audio, samples=(.04,)*500), ()
    with ThreadPoolExecutor(max_workers=1) as pool:
        dummy = SimpleNamespace(_audio_executor=pool, application=app, _hid_generation=1,
            _pcm_owner_current=lambda *a: live[0], _audio_event_sequence=0, playback=player,
            _journal_playback_capture=lambda *a: None, _journal_playback_state=lambda *a: None)
        def cue(btn):
            cues.append((btn, release.is_set(), threading.get_ident()))
        task = asyncio.create_task(stand.HardwareIntegrationStand._play_pcm_stream_audio(
            dummy, handle, source(), hid_generation=1, on_cue=cue))
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert writes == (['pad'] if outcome == 'pad_error' else ['pad', 'voice'])
            assert not cues, 'a prepared chunk, open DAC or leading silence is not a content write'
            if outcome == 'owner': live[0] = False
            if outcome == 'token': player.active_token += 1
            if outcome == 'device': hardware[0] = False
            if outcome == 'hid': dummy._hid_generation += 1
            if outcome == 'replaced': app._personal_stories[session] = object()
            if outcome == 'failed': owner.failed = True
            if outcome == 'cancel': task.cancel()
            release.set()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
            await asyncio.sleep(0)
            assert cues == ([((), True, on_thread)] if outcome == 'ok' else [])
            if outcome in ('cancel', 'device', 'token', 'hid', 'owner'):
                assert writes == ['pad', 'voice'], 'no new writes after revocation'
            if outcome == 'ok':
                assert events == ['AudioCompleted']
            elif outcome in ('io_error', 'pad_error', 'delayed_error'):
                if outcome == 'delayed_error': assert not held_receipts
                assert events == ['AudioFailed']
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("hangup", ["generating", "ready", "playing"])
async def test_story_preparation_keeps_its_phase_until_first_pcm(monkeypatch, hangup):
    # The physical Clinical stand uses exhibition lifecycle and clinical venue.
    import test_contextual_story_generation as fixtures
    from app.foundation.config import Settings
    def clinical_stand(settings):
        return stand.build_application(settings=Settings(profile="mock", runtime_mode="exhibition",
            venue_context="clinical"), background_scheduler=False)
    monkeypatch.setenv("MISHKA_VENUE_CONTEXT", "clinical")
    monkeypatch.setattr(fixtures, "build_application", clinical_stand)
    app, send, _, entered, set_block = await _make_verified_app()
    streams = []
    port = HeadlessAudioOutput()
    port.on_asset_play = lambda *_: None
    port.on_cancel = lambda *_: None
    port.on_pcm_play = lambda *_: None
    port.on_pcm_stream_play = lambda handle, stream, on_cue=None: streams.append((handle, stream, on_cue))
    app.audio = port
    clock = [100.]
    app.monotonic_now = lambda: clock[0]
    app.led = led = UARTLEDController(None, monotonic_now=app.monotonic_now, background_scheduler=False)
    gate = asyncio.Event()
    set_block(gate)
    request = None
    try:
        async def forbidden(*args, **kwargs):
            raise AssertionError('unexpected model request')
            yield
        app.bounded_s2s.llm._stream_bounded = forbidden
        await send('HandsetLifted')
        state = app.canonical_runtime.sessions['story-ctx']
        state.mode = 'menu_ready'
        state.welcome_status = 'completed'
        state.welcome_deadline_monotonic = None
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        request = asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        await asyncio.wait_for(entered.wait(), 3)
        generation = led.effect_snapshot()['generation']
        for idx, channel in enumerate((10,14,13,9,6,3,10,14)):
            if idx: clock[0] += .91
            led.advance_effects(clock[0])
            snap = led.effect_snapshot()
            assert snap['wave_stage_ms'] == 900 and snap['generation'] == generation
            assert snap['last_frame']['active_elements'] == [channel]
        if hangup == 'generating':
            await send('HandsetPlaced')
            gate.set()
            await asyncio.gather(request, return_exceptions=True)
            assert not streams and not led.effect_snapshot()['active']
            return
        gate.set()
        assert (await asyncio.wait_for(request, 3))['reason'] == 'personal_story_ready'
        assert led.effect_snapshot()['generation'] == generation
        assert led.effect_snapshot()['last_frame']['active_elements'] == [14]
        handle, stream, cue = streams[-1]
        if hangup == 'playing':
            cue(())
            assert led.effect_snapshot()['wave_stage_ms'] == 620
            assert led.effect_snapshot()['generation'] == generation + 1
        await send('HandsetPlaced')
        inactive = led.effect_snapshot()['generation']
        cue(())
        assert not led.effect_snapshot()['active'] and led.effect_snapshot()['generation'] == inactive
        await stream.aclose()
    finally:
        gate.set()
        if request: await asyncio.gather(request, return_exceptions=True)
        await app.shutdown_identity()
