"""Synthetic component loss in the operator views, including a live safety episode."""
import pytest

from app.foundation.operator_monitor import OperatorMonitor
from app.foundation.operator_view_auth import public_view_snapshot


@pytest.mark.parametrize("mic,out", [(False, True), (True, False), (False, False), (True, True)])
def test_show_audio_paths_independently_without_secrets_or_alert_side_effects(mic, out):
    op = OperatorMonitor()
    op.state({"mode": "safety_stop", "support_alert_kind": "urgent_safety"})
    health = {
        "hardware_mode": "physical", "phone_connected": mic and out,
        "status": "ready" if mic and out else "degraded", "handset": "up",
        "audio_input_ready": mic, "audio_output_ready": out,
        "audio_fault": "PRIVATE_DIAGNOSTIC", "usb_roles": {"serial": "PRIVATE_SERIAL"},
        "audio": {"status": "available" if out else "unavailable"},
        "hid": {"status": "active"}, "lighting": {"status": "available"},
    }
    snapshot = op.snapshot(health=health, runtime="READY")
    for view in (snapshot, public_view_snapshot(snapshot)):
        assert view["health"]["audio_input_ready"] is mic
        assert view["health"]["audio_output_ready"] is out
        assert view["health"]["phone_connected"] is (mic and out)
        assert view["alert"]["kind"] == "urgent_safety"
        assert "PRIVATE" not in str(view)
    restored = op.snapshot(health={**health, "phone_connected": True,
                                  "audio_input_ready": True, "audio_output_ready": True})
    assert restored["alert"] == snapshot["alert"]
    assert [i["kind"] for i in restored["items"] if i["kind"].startswith("alert")] == ["alert_opened"]


@pytest.mark.parametrize("unsafe", [None, 1, "PRIVATE", {"value": "PRIVATE"}])
def test_non_boolean_component_states_are_never_claimed_or_exported(unsafe):
    health = dict.fromkeys(("phone_connected", "audio_input_ready", "audio_output_ready"), unsafe)
    for view in (OperatorMonitor().snapshot(health=health), public_view_snapshot({"health": health})):
        assert not any(view["health"].get(k) is not None for k in health)
        assert "PRIVATE" not in str(view)


@pytest.mark.parametrize("value", ["write_timeout", "checking", "transport", "PRIVATE", ["PRIVATE"], 4, None])
def test_only_known_light_checks_during_unavailability_in_both_views(value):
    op = OperatorMonitor()
    op.state({"mode": "safety_stop", "support_alert_kind": "help_requested"})
    expected = value if value in ("write_timeout", "checking", "transport") else None
    for status in ("unavailable", "available"):
        snapshot = op.snapshot(health={"lighting": {"status": status, "check": value, "path": "PRIVATE"}})
        for view in (snapshot, public_view_snapshot(snapshot)):
            assert view["health"].get("lighting_check") == (expected if status == "unavailable" else None)
            assert view["alert"]["kind"] == "help_requested"
            assert "PRIVATE" not in str(view)
    partial = public_view_snapshot({"health": {"lighting": "unavailable", "lighting_check": value}})
    assert partial["health"].get("lighting_check") == expected
    assert "PRIVATE" not in str(partial)
