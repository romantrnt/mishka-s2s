"""Runtime attenuation at actual device writes; synthetic PCM and sounddevice only."""
import asyncio
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.foundation import s2s


@pytest.fixture
def native(monkeypatch):
    state = SimpleNamespace(streams=[], references=[], on_write=None, resets=[])

    class Reference:
        def render(self, values, rate, when):
            state.references.append((values.copy(), rate, when))

        def reset(self, reason):
            state.resets.append(reason)

        def stop_render(self, when):
            pass

    class Stream:
        time = 10.
        latency = .1

        def __init__(self, **options):
            self.options = options
            self.writes = []
            self.events = []
            state.streams.append(self)

        def start(self):
            self.events.append('start')

        def write(self, values):
            reference, rate, when = state.references[-1]
            assert np.array_equal(reference, values)
            assert rate == self.options['samplerate']
            assert when == self.time + self.latency
            self.writes.append(values.copy())
            if state.on_write is not None:
                state.on_write(self)
            self.time += len(values) / rate
            return False

        def stop(self):
            self.events.append('stop')

        def abort(self):
            self.events.append('abort')

        def close(self):
            self.events.append('close')

    state.reference = Reference()
    monkeypatch.setitem(sys.modules, 'sounddevice', SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr(s2s, '_ensure_sounddevice_ready', lambda *args, **kwargs: None)
    return state


def player(native, gain):
    controller = s2s.SoundDevicePlaybackController(generated_gain=gain,
        leading_silence_ms=10, trailing_silence_ms=10)
    controller.active_token = 1
    controller.native_echo = native.reference
    return controller


async def play(controller, method, audio):
    if method == 'play_stream':
        async def chunks():
            yield audio
            yield audio
        return await controller.play_stream(chunks())
    if method == 'play':
        return await controller.play(audio)
    return await getattr(controller, method)(audio, lambda: True)


def pcm(native):
    return np.concatenate(native.streams[-1].writes)


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['play', 'play_owned_pcm', 'play_recorded_pcm', 'play_stream'])
@pytest.mark.parametrize('gain', [None, s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN])
@pytest.mark.parametrize('percent', [20, 50, 100])
async def test_volume_scales_only_final_pcm_and_echo_with_existing_calibration(native, method, gain, percent):
    # Different levels exercise recorded normalization and a second streaming chunk.
    audio = s2s.AudioChunk((.05,) * 300 + (.8,) * 500, 8000, 1)
    controller = player(native, gain)
    assert (await play(controller, method, audio)).completed
    baseline = pcm(native)
    original_options = native.streams[-1].options
    controller.configure_output_volume(percent)
    result = await play(controller, method, audio)
    assert result.completed
    expected = baseline if percent == 100 else baseline * np.float32(percent / 100)
    assert np.array_equal(pcm(native), expected)
    assert native.streams[-1].options == original_options
    assert controller.generated_gain == gain
    assert len(native.references) == sum(len(stream.writes) for stream in native.streams)
    assert not native.resets


@pytest.mark.parametrize('percent', [True, False, None, '50', 50., 19, 101, -1,
                                   float('nan'), float('inf'), 10**400])
def test_output_volume_rejects_non_integer_or_out_of_range_values(percent):
    controller = s2s.SoundDevicePlaybackController()
    with pytest.raises(ValueError):
        controller.configure_output_volume(percent)
    assert controller.output_volume_percent == 100


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['play_owned_pcm', 'play_recorded_pcm', 'play_stream'])
async def test_volume_change_during_first_write_applies_only_to_next_playback(native, method):
    controller = player(native, s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    audio = s2s.AudioChunk((.1,) * 16000, 8000, 1)
    assert (await play(controller, method, audio)).completed
    baseline = pcm(native)
    native.on_write = lambda stream: controller.configure_output_volume(20)
    assert (await play(controller, method, audio)).completed
    assert np.array_equal(pcm(native), baseline)
    native.on_write = None
    assert controller.output_volume_percent == 20
    assert controller.applied_output_volume_percent == 100
    assert (await play(controller, method, audio)).completed
    assert controller.applied_output_volume_percent == 20
    assert np.array_equal(pcm(native), baseline * np.float32(.2))


@pytest.mark.asyncio
async def test_stream_volume_snapshot_precedes_first_provider_chunk(native):
    controller = player(native, s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    requested = asyncio.Event()
    release = asyncio.Event()
    audio = s2s.AudioChunk((.1,) * 800, 8000, 1)
    assert (await play(controller, 'play_stream', audio)).completed
    baseline = pcm(native)

    async def chunks():
        requested.set()
        await release.wait()
        yield audio
        yield audio

    pending = asyncio.create_task(controller.play_stream(chunks()))
    try:
        await asyncio.wait_for(requested.wait(), 1)
        controller.configure_output_volume(20)
        assert controller.output_volume_percent == 20
        assert controller.applied_output_volume_percent == 100
        release.set()
        assert (await asyncio.wait_for(pending, 2)).completed
        assert controller.applied_output_volume_percent == 100
        assert np.array_equal(pcm(native), baseline)
        assert (await play(controller, 'play_stream', audio)).completed
        assert controller.applied_output_volume_percent == 20
        assert np.array_equal(pcm(native), baseline * np.float32(.2))
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('streamed', [False, True])
async def test_volume_keeps_owner_revocation_at_each_native_write(native, streamed):
    controller = player(native, s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    controller.leading_silence_ms = 0
    controller.configure_output_volume(20)
    current = [True]
    native.on_write = lambda stream: current.__setitem__(0, False)
    audio = s2s.AudioChunk((.1,) * 16000, 8000, 1)
    if streamed:
        async def chunks():
            yield audio
        result = await controller.play_stream(chunks(), owner_current=lambda: current[0])
    else:
        result = await controller.play_owned_pcm(audio, lambda: current[0])
    assert not result.completed and result.written_samples == 1000
    assert len(native.streams[-1].writes) == 1
    assert native.streams[-1].events == ['start', 'abort', 'close']


@pytest.mark.asyncio
@pytest.mark.parametrize('streamed', [False, True])
async def test_volume_change_does_not_close_inflight_native_write_on_cancel(native, streamed):
    controller = player(native, s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
    controller.leading_silence_ms = 0
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def blocked_write(stream):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)

    native.on_write = blocked_write
    audio = s2s.AudioChunk((.1,) * 16000, 8000, 1)
    method = 'play_stream' if streamed else 'play_owned_pcm'
    pending = asyncio.create_task(play(controller, method, audio))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        controller.configure_output_volume(20)
        assert controller.output_volume_percent == 20
        assert controller.applied_output_volume_percent == 100
        pending.cancel()
        await asyncio.sleep(0)
        assert not pending.done()
        assert native.streams[-1].events == ['start']
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 2)
        assert len(native.streams[-1].writes) == 1
        assert native.streams[-1].events == ['start', 'abort', 'close']
        assert controller._stream is None and controller._io_future is None
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
