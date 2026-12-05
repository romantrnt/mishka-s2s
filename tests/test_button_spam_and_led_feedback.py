"""Stress tests for button spam debounce, post-transition fencing, and safety_stop LED protection."""
from __future__ import annotations

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime


def test_button_spam_debounces_same_button_and_prevents_double_launch_across_transition():
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.menu_voice_capable = True
    rt.stories = [
        {"id": "story_1", "title": "Про ёжика", "age_band": "3-5"},
        {"id": "story_2", "title": "Про кита", "age_band": "3-5"},
    ]
    sid = "s-spam"
    seq = 0

    cur_t = 1.0
    rt.monotonic_now = lambda: cur_t

    def ev(etype: str, payload: dict, t: float):
        nonlocal seq, cur_t
        cur_t = t
        seq += 1
        st = rt.sessions.get(sid)
        ver = st.state_version if st else 0
        return rt.handle(CanonicalEvent(etype, sid, seq, ver, "uart", payload, f"c{seq}", t, t))

    ev("HandsetLifted", {}, 1.0)
    st = rt.sessions[sid]
    st.mode = "root_menu"
    st.root_menu_heard = True
    st.expected_inputs = [f"button_{i}" for i in range(1, 8)] + ["speech", "handset_down"]

    # Rapid spam of button 2 every 30ms: press #1 enters fixed_story_menu, presses #2..#8 are debounced!
    d1 = ev("ButtonPressed", {"button_id": 1}, 2.00)
    ev("ButtonReleased", {"button_id": 1, "cancelled": False}, 2.01)
    assert d1["state"]["mode"] == "game_menu"

    for i in range(1, 6):
        t = 2.00 + i * 0.03
        d_spam = ev("ButtonPressed", {"button_id": 1}, t)
        ev("ButtonReleased", {"button_id": 1, "cancelled": False}, t + 0.01)
        assert d_spam["state"]["mode"] == "game_menu", f"Spam press {i} leaked into story playback!"
        assert d_spam["reason"] in {"button_spam_debounced", "button_transition_debounced"}

    # After settling (> 200ms), a single deliberate press of button 1 works immediately!
    d_ok = ev("ButtonPressed", {"button_id": 1}, 2.50)
    ev("ButtonReleased", {"button_id": 1, "cancelled": False}, 2.51)
    assert d_ok["state"]["mode"] == "game_active"


def test_button_spam_during_safety_stop_never_unblocks_or_emits_led_changes():
    rt = CanonicalRuntime(exhibition_mode=True)
    sid = "s-lock-spam"
    rt.handle(CanonicalEvent("HandsetLifted", sid, 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions[sid]
    rt._enter_local_safety(st, severity="urgent", reason="urgent_safety")

    seq = 1
    for i in range(10):
        btn = (i % 7) + 1
        seq += 1
        dec = rt.handle(CanonicalEvent("ButtonPressed", sid, seq, st.state_version, "uart", {"button_id": btn}, f"c{seq}", 2.0 + i * 0.05, 2.0 + i * 0.05))
        assert dec["state"]["mode"] == "safety_stop"
        assert dec["effects"] == []
        seq += 1
        rt.handle(CanonicalEvent("ButtonReleased", sid, seq, st.state_version, "uart", {"button_id": btn, "cancelled": False}, f"c{seq}", 2.01 + i * 0.05, 2.01 + i * 0.05))

    # Handset down mid-spam still cleanly resets safety_stop
    seq += 1
    down = rt.handle(CanonicalEvent("HandsetPlaced", sid, seq, st.state_version, "uart", {}, f"c{seq}", 3.0, 3.0))
    assert down["state"]["mode"] != "safety_stop"
