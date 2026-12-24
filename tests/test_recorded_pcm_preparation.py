import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import numpy as np
import pytest
from app.foundation.recorded_pcm import normalized_mono16
from app.foundation.stand import HardwareIntegrationStand


def test_all_pcm16_codes_are_exact_and_offset_is_a_view():
    integers = np.arange(-32768, 32768, dtype='<i2')
    view = normalized_mono16(integers.tobytes())
    assert view.readonly and view.contiguous and view.format == 'f' and view.itemsize == 4
    np.testing.assert_array_equal(np.asarray(view), integers.astype(np.float64) / 32768)
    assert view[127:].obj is view.obj
    with pytest.raises(TypeError):
        view[0] = 0


def test_truncated_sample_is_not_padded():
    with pytest.raises(ValueError):
        normalized_mono16(b'x')


@pytest.mark.asyncio
async def test_slow_asset_decode_does_not_block_control_loop(monkeypatch):
    from app.foundation import recorded_pcm
    entered, finish = threading.Event(), threading.Event()
    real = recorded_pcm.normalized_mono16
    def hold(raw):
        entered.set()
        if not finish.wait(3):
            raise TimeoutError('decode never released')
        return real(raw)
    monkeypatch.setattr(recorded_pcm, 'normalized_mono16', hold)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stand = SimpleNamespace(_audio_executor=pool)
        job = asyncio.create_task(HardwareIntegrationStand._decode_recorded_pcm(stand, bytes(4)))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.sleep(0)
            assert not job.done()
        finally:
            finish.set()
        assert tuple(await job) == (0, 0)
