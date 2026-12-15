"""Verify 10x menu/submenu overview audio memory, early interruption, repeat, and session reset."""
from __future__ import annotations

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.scene_menus import SECTION_TEXTS


def _configured_runtime() -> CanonicalRuntime:
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.menu_voice_capable = True
    rt.personal_story_capable = True
    rt.stories = [
        {"id": "story_1", "title": "Про ёжика", "age_band": "3-5"},
        {"id": "story_2", "title": "Про кита", "age_band": "3-5"},
    ]
    return rt


def test_menu_10x_stories_and_games_audio_memory_and_early_interrupt():
    rt = _configured_runtime()
    sid = "s-menu-10x"
    seq = 0

    def ev(etype: str, payload=None, text=None):
        nonlocal seq
        seq += 1
        st = rt.sessions.get(sid)
        ver = st.state_version if st else 0
        return rt.handle(
            CanonicalEvent(etype, sid, seq, ver, "uart", payload or {}, f"c{seq}", float(seq), float(seq)),
            transient_text=text,
            personal_welcome_answer_verified=True,
        )

    def press(btn: int):
        dec = ev("ButtonPressed", {"button_id": btn})
        ev("ButtonReleased", {"button_id": btn, "cancelled": False})
        return dec

    ev("HandsetLifted")
    st = rt.sessions[sid]
    st.mode = "root_menu"
    st.root_menu_heard = True
    st.expected_inputs = [f"button_{i}" for i in range(1, 8)] + ["speech", "handset_down"]

    # 0. Interrupt 1st Stories overview before AudioCompleted -> NOT marked heard!
    d0 = press(2)
    assert any(e.get("type") == "narrate_scene_menu" for e in d0["effects"])
    assert "fixed_story_menu" not in st.scene_menu_seen
    press(7)
    assert "fixed_story_menu" not in st.scene_menu_seen

    # Interruption counts as a visit, but an explicit request replays the list.
    short = press(2)
    assert any(e.get("text") == SECTION_TEXTS["SECTION_FIXED_STORY"] for e in short["effects"])
    assert "fixed_story_menu" not in st.scene_menu_seen
    d1 = ev("VoiceIntentReady", {"intent": "menu_repeat", "safety_severity": "none",
                                 "safety_reason": "deterministic"}, text="повтори")
    assert any(e.get("type") == "narrate_scene_menu" for e in d1["effects"])
    st.active_audio_id = "MENU_FIXED_STORY"
    ev("AudioCompleted", {"response_id": "MENU_FIXED_STORY", "playback_lease": st.playback_lease})
    assert "fixed_story_menu" in st.scene_menu_seen

    # 2. Back to root_menu, then 1st Games -> full overview (independent memory)
    press(7)
    d2 = press(1)
    assert any(e.get("type") == "narrate_scene_menu" for e in d2["effects"])
    st.active_audio_id = "MENU_GAME"
    ev("AudioCompleted", {"response_id": "MENU_GAME", "playback_lease": st.playback_lease})
    assert "game_menu" in st.scene_menu_seen and "fixed_story_menu" in st.scene_menu_seen

    # 3. 2nd..10th Stories -> ONLY short "Ты в меню сказок."
    for visit in range(2, 11):
        press(7)
        d = press(2)
        prompts = [e for e in d["effects"] if e.get("type") == "dialogue_prompt"]
        assert not any(e.get("type") == "narrate_scene_menu" for e in d["effects"]), f"Visit {visit} re-narrated"
        assert prompts and prompts[0]["text"] == SECTION_TEXTS["SECTION_FIXED_STORY"]

    # 4. Next Games -> ONLY short "Ты в меню игр."
    press(7)
    d_games2 = press(1)
    assert not any(e.get("type") == "narrate_scene_menu" for e in d_games2["effects"])
    assert any(e.get("text") == SECTION_TEXTS["SECTION_GAME"] for e in d_games2["effects"])

    # 5. Explicit repeat ("повтори") -> full narrate_scene_menu
    d_rep = ev("VoiceIntentReady", {"intent": "menu_repeat", "safety_severity": "none", "safety_reason": "deterministic"}, text="повтори")
    assert any(e.get("type") == "narrate_scene_menu" for e in d_rep["effects"])

    # 6. Fresh session starts with clean memory
    sid2 = "s-menu-10x-new"
    rt.handle(CanonicalEvent("HandsetLifted", sid2, 1, 0, "uart", {}, "n1", 1.0, 1.0))
    st2 = rt.sessions[sid2]
    assert len(st2.scene_menu_seen) == 0 and st2.root_menu_heard is False
