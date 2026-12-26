"""Actual stand fault ingress, bounded technical readback; no physical I/O."""
import errno
from pathlib import Path
from types import SimpleNamespace
import weakref

from app.foundation.clinical_usb import Endpoint
from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.native_fault_history import NativeFaultHistory
from app.foundation.stand import HardwareIntegrationStand


class Owner:
    pass


def endpoint(inc):
    return Endpoint(Path('/private-test-parent'), ("1", str(inc), inc+100, inc+200, inc+300),
                    Path('/private-test-node'))


def stand_fixture():
    s = HardwareIntegrationStand.__new__(HardwareIntegrationStand)
    s._native_fault_history = NativeFaultHistory()
    s._hid_generation = 1
    s._capture_hid_fault = None
    s._native_fault_hid_binding = (1, endpoint(1))
    s._lighting_fault_generation = 0
    s._lighting_fault = None
    s._physical_loop = s._lighting_owner_loop = None
    s._closed = False
    s._guardian_revoke_native_owner = lambda: None
    s._cancel_pending_physical_inputs = lambda: None
    s.errors = []
    s.lighting_serial = Owner()
    s.lighting_output = Owner()
    s._native_fault_light_binding = (weakref.ref(s.lighting_serial), endpoint(1))
    s.application = SimpleNamespace(canonical_trace=[], canonical_diagnostics=[])
    s.hub = SimpleNamespace(lease_snapshot=lambda: {})
    s.health_snapshot = lambda: {}
    s._lighting_diagnostics = s._input_diagnostics = lambda: {}
    s.lighting_output.snapshot = lambda: {}
    return s


def test_actual_hid_and_light_callbacks_preserve_first_fault_after_rebind():
    s = stand_fixture()
    hid = KeyboardHIDInputAdapter('/synthetic-only', lambda _: None,
        on_error=lambda diag: s._on_hid_error(diag, 1))
    hid._report_error("reader_exception", OSError(errno.ENODEV, "PRIVATE_HID_ERROR"))
    old_light = s.lighting_output
    s._on_lighting_fault(old_light, {"stage": "serial_read", "errno": errno.EIO,
        "exception_type": "OSError", "cause_type": "OSError", "generation": 4,
        "detail": "PRIVATE_LIGHT_ERROR"})
    first = s.diagnostics_snapshot()['native_owner_faults']
    assert [(r["role"], r["owner_generation"], r["errno"], r["stage"]) for r in first] == [
        ("hid", 1, errno.ENODEV, "reader_exception"), ("lighting", 1, errno.EIO, "serial_read")]
    assert first[1]["output_generation"] == 4
    assert all(len(r["instance_sha256"]) == 64 for r in first)
    assert first[0]["instance_sha256"] != first[1]["instance_sha256"]
    assert "PRIVATE" not in repr(first) and "private-test" not in repr(first)

    # A duplicate callback cannot replace the original first failure.
    hid._report_error("reader_exception", OSError(errno.EBADF, "later"))
    s._on_lighting_fault(old_light, {"stage":"output_queue_overflow","errno":errno.EPIPE})
    assert s.diagnostics_snapshot()['native_owner_faults'] == first

    # Genuine replacement invalidates old callbacks without erasing history.
    s._hid_generation=2;s._capture_hid_fault=None
    s._native_fault_hid_binding=(2,endpoint(2))
    s._lighting_fault=None
    s.lighting_serial=Owner();s.lighting_output=Owner()
    s.lighting_output.snapshot=lambda:{}
    s._native_fault_light_binding=(weakref.ref(s.lighting_serial),endpoint(2))
    s._on_hid_error({"kind":"reader_exception","errno":errno.EBADF},1)
    s._on_lighting_fault(old_light, {"stage":"serial_read","errno":errno.EBADF})
    assert s.diagnostics_snapshot()['native_owner_faults'] == first
    s._on_hid_error({"kind":"device_disconnected","fault_stage":"clinical_role_or_reader_unready"},2)
    s._on_lighting_fault(s.lighting_output,{"stage":"clinical_role_changed_or_missing"})
    second=s.diagnostics_snapshot()['native_owner_faults']
    assert second[:2]==first and len(second)==4
    assert second[2]["instance_sha256"]!=first[0]["instance_sha256"]
    assert second[3]["instance_sha256"]!=first[1]["instance_sha256"]
    assert second[2]["errno"] is None and second[3]["errno"] is None


def test_bounded_history_unknown_instance_and_privacy_closed_fields():
    h=NativeFaultHistory()
    for gen in range(1,41):
        h.record("hid",gen,{"kind":"private arbitrary string", "errno": True,
                           "exception_type":"secret", "detail":"sensitive",
                           "generation":555},endpoint=None)
    rows=h.snapshot()
    assert len(rows)==h.MAX_ENTRIES and rows[-1]["owner_generation"]==40
    assert rows[-1]["stage"]=="unknown"
    assert all(r["instance_sha256"] is None and r["errno"] is None and
               r["exception_type"] is None and r["output_generation"] is None for r in rows)
    # Ring eviction doesn't allow a delayed retired generation to appear fresh.
    h.record("hid",1,{"kind":"reader_exception"})
    assert h.snapshot()==rows
    rows[-1]["role"]="changed"
    assert h.snapshot()[-1]["role"]=="hid"
