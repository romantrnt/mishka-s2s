"""A failed native input owner must release its open fd before retry."""
import os
import threading

import pytest

from app.foundation import input_adapters


@pytest.mark.parametrize("failure", ["reader_start", "level_sync"])
def test_native_input_init_rolls_back_descriptor_and_retries(failure, monkeypatch):
    read, write = os.pipe()
    events = []
    adapter = input_adapters.KeyboardHIDInputAdapter(f"/proc/self/fd/{read}", events.append)
    observed = []
    thread_start = threading.Thread.start
    real_ioctl = input_adapters.fcntl.ioctl
    request, _ = adapter._ev_iocgkey()

    def ioctl(fd, op, bitmap, *args):
        if op != request:
            return real_ioctl(fd, op, bitmap, *args)
        observed.append(fd)
        if failure == "level_sync" and len(observed) == 1:
            raise RuntimeError("synthetic OS setup failure")
        return 0

    def start(thread):
        if (thread.name == "mishka-hid-reader" and failure == "reader_start"
                and len(observed) == 1):
            raise RuntimeError("synthetic OS setup failure")
        return thread_start(thread)

    monkeypatch.setattr(input_adapters.fcntl, "ioctl", ioctl)
    monkeypatch.setattr(threading.Thread, "start", start)
    try:
        with pytest.raises(RuntimeError, match="synthetic OS setup failure"):
            adapter.open()
        assert len(observed) == 1
        failed_fd = observed[0]
        assert not adapter.is_ready()
        assert not adapter.diagnostics()["physical_ready"]
        assert not adapter.diagnostics()["semantic_input_accepted"]
        assert adapter._fd is None and adapter._thread is None
        with pytest.raises(OSError):
            os.fstat(failed_fd)
        adapter.close()
        adapter.open()
        assert adapter.is_ready() and adapter.diagnostics()["physical_ready"]
        assert len(observed) == 2
        assert events == []
    finally:
        # Clean a deliberately leaked fd on the red baseline too.
        if adapter._thread is not None and adapter._thread.ident is None:
            adapter._thread = None
        adapter.close()
        os.close(read)
        os.close(write)
