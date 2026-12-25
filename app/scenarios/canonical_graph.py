"""Canonical production LangGraph transition authorization.

The graph has no I/O nodes. It receives an already-classified event and proposed
state transition, authorizes it against the product contract, and returns a
decision. Hardware, audio, providers and persistence stay in application code.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, TypedDict

from langgraph.graph import END, StateGraph

from app.foundation.canonical_contract import STATE_NAMES, QUIET_EXPIRABLE_MENU_MODES, is_information_dialogue
from app.foundation.game_engine import IMMERSIVE_GAME_SPECS


class AuthorizationState(TypedDict, total=False):
    current_mode: str
    target_mode: str
    event_type: str
    intent: str
    safety_level: str
    tool: str
    model_action: str
    model_action_target: str
    allowed: bool
    reason: str
    trace: list[str]


ROOT_ENTRY_MODES = frozenset({
    "idle", "visual_welcome", "anonymous_visual", "root_menu",
    "dialogue_memory_expired", "dialogue_suspended_ram", "voice_welcome",
    "exhibition_introduction", "exhibition_name_question",
    "exhibition_name_capture", "exhibition_age_prompt",
    "exhibition_age_hint", "exhibition_age_selection",
    "exhibition_age_complete", "exhibition_onboarding_complete",
    "exhibition_menu_tutorial_intro", "exhibition_menu_tutorial_prompt",
    "exhibition_menu_tutorial_buttons", "menu_ready",
    "automatic_mood_check", "awaiting_handset",
})
CONCERN_DIALOGUE_SOURCES = frozenset({
    "voice_welcome", "personal_welcome_listen", "exhibition_introduction",
    "exhibition_name_question", "exhibition_name_capture", "exhibition_age_prompt",
    "exhibition_age_hint", "exhibition_age_selection", "exhibition_age_complete",
    "exhibition_onboarding_complete", "exhibition_menu_tutorial_intro",
    "exhibition_menu_tutorial_prompt", "exhibition_menu_tutorial_buttons",
    "exhibition_menu_wave", "exhibition_menu_repeat_prompt",
    "exhibition_menu_repeat_listen", "exhibition_menu_replay_buttons",
    "menu_ready", "root_menu", "automatic_mood_check", "wellbeing_check",
    "support_menu", "support_intake", "schedule_weather",
})
PIPELINE_NODES = ("ingress", "normalize_event", "session_guard", "safety_precheck", "route_mode", "policy_validate", "emit_effects", "persist_snapshot", "await_event")
GRAPH_POLICY_VERSION = "canonical-product-policy-v3"

# These are capabilities, not I/O implementations. The application layer
# remains the only owner allowed to call providers, audio, LEDs or storage.
TOOL_CAPABILITY_POLICY: dict[str, dict[str, Any]] = {
    "date": {"states": frozenset({"schedule_weather", "bear_dialogue", "support_intake"}), "profile_required": False},
    "weather": {"states": frozenset({"schedule_weather", "bear_dialogue", "support_intake"}), "profile_required": False},
    "schedule_status": {"states": frozenset({"schedule_weather", "bear_dialogue", "support_intake"}), "profile_required": False},
    "schedule": {"states": frozenset({"schedule_weather", "bear_dialogue", "support_intake"}), "profile_required": True},
    'card_doctors': {'states':frozenset({'schedule_weather','bear_dialogue','support_intake'}), 'profile_required':True},
}
MODEL_ACTION_POLICY: dict[str, Any] = {
    "led": {"patterns": frozenset({"calm", "attention", "off"}), "states": frozenset(STATE_NAMES - {"safety_stop"})},
    "return_to_scenario": {"targets": frozenset({"root_menu", "fixed_story_menu", "menu_ready"})},
    "offer_game": {"targets": frozenset(spec.game_id for spec in IMMERSIVE_GAME_SPECS),
                   "states": frozenset({"bear_dialogue"})},
    "open_catalog": {"targets": frozenset({"games","stories","new_stories"}), "states": frozenset({"bear_dialogue"})},
    "play_story": {"targets": frozenset({"fixed_aibolit_v1","fixed_squirrel_v1","fixed_lukomorye_v1","fixed_soft_paws_star_v1","fixed_neznayka_v1"}), "states": frozenset({"bear_dialogue"})},
    "request_information": {"targets": frozenset({"date","weather","schedule","what_next","where_now",'card_doctors'}), "states": frozenset({"bear_dialogue"})},
}
SAFETY_POLICY = {
    "levels": frozenset({"none", "concern", "urgent"}),
    "urgent_target": "safety_stop",
    "help_intent": "help_request",
}
_SCENARIO_PATH = Path(__file__).resolve().parents[2] / "content" / "scenarios" / "canonical_product_v1.json"

def load_canonical_scenario_document(path: str | Path | None = None) -> dict[str, Any]:
    source = Path(path) if path is not None else _SCENARIO_PATH
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"canonical scenario document unavailable: {source}") from exc
    if not isinstance(document, dict) or document.get("scenario_id") != "canonical_product":
        raise RuntimeError("canonical scenario document has invalid scenario_id")
    if document.get("version") != 1 or document.get("contract") != "canonical_product/v1" or document.get("langgraph_authorization") is not True:
        raise RuntimeError("canonical scenario document is not authorization-enabled")
    states = document.get("states")
    if not isinstance(states, dict) or set(states) != set(STATE_NAMES):
        raise RuntimeError("canonical scenario document must define every canonical state")
    required = {"allowed_events", "expected_input", "lighting_preset", "audio_policy", "timeout_policy", "persistence_policy", "success_transition", "retry_transition", "cancel_transition", "error_transition", "state_version"}
    for name, state in states.items():
        if not isinstance(state, dict) or not required.issubset(state) or state.get("state_version") != 1 or not isinstance(state.get("allowed_events"), list):
            raise RuntimeError(f"canonical state contract is incomplete: {name}")
    return document


BUTTON_TARGETS = frozenset({
    "game_menu", "fixed_story_menu", "support_intake",
    "personal_story_theme", "wellbeing_check", "bear_dialogue",
    "schedule_weather", "support_menu",
})


def _is_explicitly_allowed(current: str, target: str, event_type: str, *,
                           intent: str = "", safety_level: str = "none") -> bool:
    """The whole allowlist for state-changing canonical scenario events."""
    if current not in STATE_NAMES or target not in STATE_NAMES:
        return False
    if current == target:
        return True
    # The runtime's non-critical concern path records an operator notice in
    # bear_dialogue. Do not roll it back during onboarding or root guidance.
    # Urgent/help prechecks still require safety_stop; inactive owners and
    # safety_stop cannot use this permission to reopen a conversation.
    if (event_type == "VoiceIntentReady" and safety_level == "concern"
            and target == "bear_dialogue" and current in CONCERN_DIALOGUE_SOURCES):
        return True
    if safety_level == 'none' and current == 'support_menu':
        if event_type in {'ButtonPressed','VoiceIntentReady'} and target in {'bear_dialogue','root_menu'}:
            return True
    if event_type == 'SpeechStarted' and safety_level == 'none':
        return ((current == 'exhibition_name_question' and target == 'exhibition_name_capture')
                or (current == 'exhibition_age_prompt' and target == 'exhibition_age_selection')
                or (current == 'exhibition_menu_repeat_prompt' and target == 'exhibition_menu_repeat_listen')
                or (current in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'}
                    and target == 'root_menu'))
    if event_type == 'WelcomeTimerFired':
        return current == 'voice_welcome' and target == 'exhibition_name_question'
    if event_type == 'VoiceIntentReady' and safety_level == 'none':
        if (intent == 'story_menu_guide' and target == 'menu_ready'
                and current in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons',
                                'exhibition_menu_repeat_prompt'}):
            return True
        if current == 'game_active' and intent == 'game_to_stories' and target == 'fixed_story_menu':
            return True
        # A single verified self-introduction can complete both voice slots.
        if target == 'exhibition_age_complete' and (current, intent) in {
            ('exhibition_name_question', 'exhibition_name_verified'),
            ('exhibition_name_capture', 'free_speech'),
        }:
            return True
        if (intent == 'exhibition_name_skip' and current == 'exhibition_name_question'
                and target == 'exhibition_age_prompt'):
            return True
        if (intent == 'exhibition_name_verified' and current == 'exhibition_name_question'
                and target in {'exhibition_name_capture', 'exhibition_age_prompt'}):
            return True
        if (intent == '__switch_story__' and target == 'personal_story_generating'
                and current in {'personal_story_generating', 'personal_story_validating', 'personal_story_playing'}):
            return True
        if current == 'exhibition_age_prompt' and target == 'exhibition_age_complete':
            return True
        if (intent == 'verified_age_name_correction' and current == 'exhibition_age_prompt'
                and target == 'exhibition_name_capture'):
            return True
        if (current == 'exhibition_menu_repeat_prompt' and
                (intent, target) in {('yes', 'exhibition_menu_replay_buttons'), ('no', 'menu_ready')}):
            return True
        if (intent == '__invent_story__' and target == 'personal_story_generating'
                and current in {'bear_dialogue', 'root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu',
                    'schedule_weather', 'support_menu', 'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons',
                    'exhibition_menu_wave'}):
            return True
        if current == 'support_intake' and intent == 'return_to_menu' and target == 'root_menu':
            return True
        if (intent == 'open_root_menu' and target == 'root_menu' and current in {
                'game_menu', 'game_active', 'fixed_story_menu', 'fixed_story_playing', 'story_speech_analysis',
                'personal_story_theme', 'personal_story_generating', 'personal_story_validating', 'personal_story_playing',
                'story_paused', 'story_pause_announcement', 'story_resume_announcement',
                'schedule_weather', 'bear_dialogue', 'support_intake',
                'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons', 'exhibition_menu_wave'}):
            return True
        if (intent in {'menu_repeat', 'return_to_menu'} and target == 'root_menu'
                and current in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons', 'exhibition_menu_wave'}):
            return True
        root_targets = {
            'open_game_menu': 'game_menu', 'open_fixed_story_menu': 'fixed_story_menu',
            'open_personal_story_theme': 'personal_story_theme', 'open_bear_dialogue': 'bear_dialogue',
            'open_support_intake': 'support_intake',
            'open_support_menu': 'support_menu',
            'open_tell_mishka': 'bear_dialogue', 'open_ask_mishka': 'bear_dialogue', 'ask_mishka_now': 'bear_dialogue',
            'open_wellbeing_check': 'wellbeing_check',
            'open_schedule_weather': 'schedule_weather',
        }
        if current in {'root_menu', 'menu_ready'} and target == 'bear_dialogue' and safety_level == 'none':
            return True
        if current in {'root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu',
                       'personal_story_theme', 'schedule_weather', 'support_menu',
                       'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons', 'exhibition_menu_wave'}:
            if root_targets.get(intent) == target:
                return True
            if intent == 'play_named_game' and target == 'game_active':
                return True
            if intent == 'play_named_story' and target == 'fixed_story_playing':
                return True
        if current == 'personal_story_playing':
            if intent in {'pause', 'pause_story'} and target == 'story_pause_announcement':
                return True
            if intent in {'stop', 'stop_story', 'exit_story'} and target == 'root_menu':
                return True
        if (current in {'personal_story_generating', 'personal_story_validating'}
                and intent in {'stop', 'stop_story', 'exit_story'} and target == 'root_menu'):
            return True
    activity_modes = {"personal_story_theme", "personal_story_generating", "personal_story_validating", "personal_story_playing", "game_menu","game_active","fixed_story_menu","fixed_story_playing","story_speech_analysis",
                      "story_pause_announcement","story_paused","story_resume_announcement","fixed_story_choice_wave"}
    if (safety_level == 'none' and current in {'schedule_weather', 'support_intake'}
            and target == 'bear_dialogue' and event_type in {'ButtonPressed', 'VoiceIntentReady', 'DialogueFallback'}):
        return True
    if target == 'bear_dialogue' and current in activity_modes:
        return (event_type in {'ButtonPressed','ButtonReleased','ButtonLongHeld','VoiceIntentReady','DialogueFallback','AudioCompleted','AudioFailed'}
                or (current == 'game_active' and event_type == 'GameTimer'))
    if current == 'bear_dialogue' and event_type == 'DialogueFallback' and target in {'game_menu','game_active','fixed_story_menu','fixed_story_playing','personal_story_theme'}:
        return True
    if current in {'game_menu','fixed_story_menu'} and event_type == 'VoiceIntentReady':
        if safety_level == 'urgent' or intent == SAFETY_POLICY['help_intent']:
            return target == SAFETY_POLICY['urgent_target']
        if safety_level == 'concern':
            return target == 'support_intake'
        activity = 'game_active' if current == 'game_menu' else 'fixed_story_playing'
        return target in {activity, 'root_menu'}
    if current == "bear_dialogue" and target == "game_active":
        return event_type in {"ButtonPressed", "VoiceIntentReady"}
    if current == "game_active" and target == "bear_dialogue":
        return event_type in {"ButtonPressed", "ButtonReleased", "ButtonLongHeld", "VoiceIntentReady",
                              "DialogueFallback", "AudioCompleted", "AudioFailed"}
    if current == "safety_stop":
        return (event_type in {"HandsetPlaced", "SessionCancel", "SessionReset"}
                and target in {"idle", "session_closed"})
    if event_type == "PersonalStoryReady":
        return current == "personal_story_generating" and target == "personal_story_playing"
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "game_active" and target in {"root_menu", "game_menu"}:
        return True
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "personal_story_playing":
        return target == "root_menu"
    if event_type == "AudioCompleted" and current == "story_resume_announcement" and target == "personal_story_playing":
        return True
    if (event_type == 'AudioFailed' and current in {'fixed_story_playing', 'story_speech_analysis', 'fixed_story_choice_wave'}
            and target == 'fixed_story_menu' and safety_level == 'none'):
        return True
    if event_type == 'AudioFailed' and current == 'fixed_story_playing' and target == 'story_paused':
        return True
    if event_type == 'AudioFailed' and current in {'story_pause_announcement', 'story_resume_announcement'}:
        return target == 'story_paused'
    if (current == 'story_paused' and target in {'fixed_story_playing', 'personal_story_playing'}
            and event_type in {'ButtonPressed', 'VoiceIntentReady'}):
        return (event_type == 'ButtonPressed' or
                (event_type == 'VoiceIntentReady' and intent in {'continue', 'resume', 'resume_story'}))
    if event_type == "ButtonPressed" and current == "personal_story_playing" and target == "story_pause_announcement":
        return True
    if event_type == "InteractionIdleExpired":
        return (target == "root_menu" or (target == "idle" and safety_level == "none"
            and intent == "quiet_menu_expired" and current in QUIET_EXPIRABLE_MENU_MODES))
    if event_type == "ClientRfidScanStarted":
        return current in {"idle", "profile_ready"} and target == current
    if event_type == "ClientRfidScanRejected":
        return current == "idle" and target == "idle"
    if event_type == "ClientProfileReady":
        return (current == target
                or current in {"idle", "profile_ready"} and target == "profile_ready"
                or current == "idle" and target in {"voice_welcome", "menu_ready", "root_menu"}
                or (current in {"exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_hint",
                                "exhibition_age_selection", "exhibition_age_complete", "exhibition_onboarding_complete"}
                    and target == "root_menu")
                or (current in {"personal_story_generating", "personal_story_validating", "personal_story_playing",
                                "story_pause_announcement", "story_paused", "story_resume_announcement", "awaiting_handset"}
                    and target == "root_menu"))
    if event_type == "ClientProfileCleared":
        return (target in {"idle", "session_closed", "safety_stop"}
                or (current in {"fixed_story_playing", "story_paused", "story_pause_announcement", "story_resume_announcement"}
                    and target in {"story_paused", "fixed_story_playing"}))
    if event_type == "StoryPositionUpdated":
        return current == "story_paused" and target == "fixed_story_playing"
    if event_type == "ExhibitionOnboardingComplete":
        return current == "exhibition_onboarding_complete" and target == "exhibition_menu_tutorial_buttons"
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "awaiting_handset":
        if target == "fixed_story_menu":
            return safety_level == "none" and intent == "fixed_story_pickup_unavailable"
        return target in {
            "fixed_story_playing", "personal_story_generating", "personal_story_playing",
            "personal_story_theme", "bear_dialogue", "support_intake",
            "wellbeing_check", "schedule_weather", "game_active", "root_menu", "support_menu",
        }
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "bear_dialogue" and target == "root_menu":
        return safety_level == "none" and intent == "dialogue_goodbye_terminal"
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "bear_dialogue" and target == "game_menu":
        return True
    if event_type in {"AudioCompleted", "AudioFailed"} and current == "voice_welcome" and target == "root_menu":
        return True
    if event_type == "AudioCompleted":
        return (
            (current == "voice_welcome" and target in {"exhibition_introduction", "exhibition_name_question", "exhibition_menu_tutorial_prompt", "personal_welcome_listen"})
            or (current == "exhibition_introduction" and target == "exhibition_name_question")
            or (current == "exhibition_name_question" and target == "exhibition_name_capture")
            or (current == "exhibition_name_capture" and target == "exhibition_name_capture")
            or (current == "exhibition_menu_repeat_listen" and target in {"exhibition_menu_repeat_listen", "exhibition_menu_replay_buttons", "menu_ready"})
            or (current == "exhibition_age_prompt" and target in {"exhibition_age_hint", "exhibition_age_selection"})
            or (current == "exhibition_age_hint" and target == "exhibition_age_selection")
            or (current == "exhibition_age_complete" and target == "exhibition_onboarding_complete")
            or (current == "exhibition_menu_tutorial_intro" and target == "exhibition_menu_tutorial_prompt")
            or (current == "exhibition_menu_tutorial_prompt" and target == "exhibition_menu_tutorial_buttons")
            or (current in {"exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"} and target == "exhibition_menu_wave")
            or (current == "exhibition_menu_repeat_prompt" and target == "exhibition_menu_repeat_listen")
            or (current in {"fixed_story_playing", "story_speech_analysis"} and target == "fixed_story_choice_wave")
            or (current == "fixed_story_choice_wave" and target == "fixed_story_menu"
                and intent == "story_choice_question_terminal" and safety_level == "none")
            or (current == "story_pause_announcement" and target in {"story_paused", "fixed_story_choice_wave"})
            or (current == "story_resume_announcement" and target in {"fixed_story_playing", "fixed_story_choice_wave", "story_paused"})
        )
    if event_type == "AudioFailed" and current in {"exhibition_age_prompt", "exhibition_age_hint"}:
        return target == "exhibition_age_selection"
    if event_type == "AudioFailed" and current == "exhibition_name_question":
        return target == "exhibition_name_capture"
    if event_type == "AudioFailed" and current == "exhibition_name_capture":
        return target in {"exhibition_age_prompt", "exhibition_age_selection"}
    if event_type == "ExhibitionMenuWaveComplete":
        return current == "exhibition_menu_wave" and target in {"exhibition_menu_repeat_prompt", "menu_ready"}
    if event_type == "StoryChoiceWaveComplete":
        return current == "fixed_story_choice_wave" and target == "fixed_story_menu"
    if event_type == "MenuTutorialStep":
        return current in {"exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"} and target in {"exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons", "menu_ready"}
    if event_type == "TimeoutFired":
        return current in {"dialogue_suspended_ram", "story_suspended_ram"} and target == "dialogue_memory_expired"
    if event_type in {"IdentityReadyExpired", "IdentityAuthorizationExpired"}:
        return (target in {"idle", "session_closed", "safety_stop"}
                or (event_type == "IdentityAuthorizationExpired"
                    and current in {"fixed_story_playing", "story_paused", "story_pause_announcement", "story_resume_announcement"}
                    and target in {"story_paused", "fixed_story_playing"}))
    if event_type == "AnonymousStart":
        return target in {"anonymous_visual", "idle", "session_closed"}
    if event_type == "SessionStarted":
        return target in {"voice_welcome", "menu_ready", "root_menu"}
    if event_type == "HandsetLifted" and current == "awaiting_handset":
        if target == "personal_story_generating":
            return True
        if target == "support_menu":
            return safety_level == "none" and intent == "lift_selected_support_menu"
    if event_type == "SessionAudioEnabled":
        return current == "awaiting_handset" and target in {
            "game_active", "fixed_story_playing", "personal_story_generating", "bear_dialogue", "support_intake", "support_menu"}
    if event_type == "GameTimer":
        return current == "game_active" and target in {"root_menu", "game_menu"}
    if event_type == "SilentHoldTick":
        return target in {"idle", "profile_ready", "menu_ready", "root_menu"}
    if event_type == "InterviewSkipped":
        return current in {"exhibition_introduction", "exhibition_name_question", "exhibition_name_capture",
            "exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"} and target == "exhibition_menu_tutorial_prompt"
    if event_type == "SessionCancel":
        return target in {"soft_end", "idle", "session_closed"}
    if event_type == "SessionReset":
        return target in {"idle", "session_closed"}
    if event_type == "HandsetPlaced":
        return (
            target == "idle"
            or (current == "voice_welcome" and target == "idle")
            or (current == "awaiting_handset" and target == "root_menu")
            or (current == "game_active" and target == "root_menu")
            or (current == "fixed_story_playing" and target == "story_suspended_ram")
            or (current not in {"game_active", "safety_stop"} and target == "dialogue_suspended_ram")
        )
    if event_type == "HandsetLifted":
        return target in {"awaiting_handset", "voice_welcome", "automatic_mood_check", "root_menu", "story_paused", "game_menu", "game_active", "fixed_story_menu", "fixed_story_playing", "support_intake", "personal_story_theme", "wellbeing_check", "bear_dialogue", "schedule_weather"}
    if event_type == "HardwareDisconnected":
        return target == "safety_stop"
    if event_type == "ButtonReleased":
        # The hold game completes its last round on a measured release.
        return (
            (current in {"idle", "profile_ready", "session_closed"} and target in {"idle", "profile_ready", "session_closed", "menu_ready", "root_menu"})
            or (current == "game_active" and target in {"root_menu", "game_menu"})
        )
    if event_type == "ButtonLongHeld":
        return current == "game_active" and target in {"root_menu", "game_menu"}
    if event_type == "ButtonPressed":
        return (
            (current in {"idle", "profile_ready", "session_closed"} and target in {"idle", "profile_ready", "session_closed"}) or
            (current == "root_menu" and target == "profile_ready") or
            (current == "personal_welcome_listen" and target == "exhibition_menu_tutorial_prompt")
            or
            target == "wellbeing_check"
            or (current == "wellbeing_check" and target == "root_menu")
            or (current == "exhibition_age_selection" and target == "exhibition_age_complete")
            or (current in {"exhibition_age_prompt", "exhibition_age_hint"} and target == "exhibition_age_complete")
            or (current in {"exhibition_name_question", "exhibition_name_capture"} and target in {"exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_selection"})
            or (current in {
                "exhibition_menu_tutorial_intro", "exhibition_menu_tutorial_prompt",
                "exhibition_menu_tutorial_buttons", "exhibition_menu_wave",
                "exhibition_menu_repeat_prompt", "exhibition_menu_repeat_listen",
                "exhibition_menu_replay_buttons",
            } and target in BUTTON_TARGETS | {"menu_ready", "awaiting_handset"})
            or (current in ROOT_ENTRY_MODES and target in BUTTON_TARGETS | {"awaiting_handset"})
            or (current == "awaiting_handset" and target in {"root_menu", "menu_ready"})
            or (current == "personal_story_theme" and target in {"personal_story_generating", "awaiting_handset", "root_menu"})
            or (current == "automatic_mood_check" and target == "root_menu")
            or (current == "game_menu" and target in {"game_active", "awaiting_handset"})
            or (current == "game_active" and target in {"root_menu", "game_menu"})
            or (current in {"fixed_story_menu", "fixed_story_choice_wave"} and target in {"fixed_story_playing", "awaiting_handset", "root_menu"})
            or (current in {"fixed_story_playing", "story_speech_analysis"} and target in {"story_pause_announcement", "fixed_story_choice_wave", "root_menu"})
            or (current in {"story_pause_announcement", "story_resume_announcement", "story_paused"} and target in {"story_resume_announcement", "fixed_story_choice_wave", "root_menu"})
            or (current in {"support_intake", "bear_dialogue", "personal_story_generating",
                            "personal_story_validating", "personal_story_playing"} and target == "root_menu")
            or (current in {"game_menu", "fixed_story_menu"} and target == "root_menu")
            or (current == "story_paused" and target in {"story_resume_announcement", "fixed_story_choice_wave", "root_menu"})
            or (current == "schedule_weather" and target == "root_menu")
        )
    if event_type == "DialogueFallback":
        if (intent == 'optional_name_skipped' and safety_level == 'none'
                and current == 'exhibition_name_capture' and target == 'exhibition_age_prompt'):
            return True
        return ((current == "game_active" and target in {"root_menu", "game_menu"})
                or (current == "bear_dialogue" and target in {"bear_dialogue", "root_menu"})
                or (current == "support_intake" and target in {"support_intake", "root_menu"})
                or (current in {"personal_story_generating", "personal_story_validating", "personal_story_playing"}
                    and target == "fixed_story_menu"))
    if event_type == "VoiceIntentReady":
        return (
            (current == "game_active" and target in {"root_menu", "game_menu"})
            or (current in {"personal_welcome_listen", "exhibition_name_capture", "exhibition_age_selection"}
             and target == "exhibition_menu_tutorial_prompt")
            or (current == "wellbeing_check" and target == "root_menu")
            or
            target in {"safety_stop", "support_intake"}
            or (current in {"fixed_story_playing", "story_speech_analysis"}
                and target in {"story_pause_announcement", "fixed_story_choice_wave"})
            or (current == "story_paused" and target in {"story_resume_announcement", "root_menu"})
            or (current == "exhibition_name_capture" and target in {"exhibition_age_prompt", "exhibition_age_selection"})
            or (current == "exhibition_name_capture" and target == "exhibition_name_capture")
            or (current == "exhibition_age_selection" and target in {"exhibition_age_complete", "exhibition_name_capture"})
            or (current == "exhibition_menu_repeat_listen" and target in {"exhibition_menu_repeat_listen", "exhibition_menu_replay_buttons", "menu_ready"})
            or (current in {"fixed_story_playing", "story_speech_analysis"} and target in {"story_paused", "story_speech_analysis"})
            or (current == "story_speech_analysis" and target == "support_intake")
            or (current == "personal_story_theme" and target in {"personal_story_generating", "awaiting_handset"})
            or (current == "automatic_mood_check" and target == "mood_report")
            or (current == "personal_story_theme" and target in {"personal_story_generating", "awaiting_handset", "root_menu"})
            or (current == "personal_story_generating" and target in {"personal_story_validating", "personal_story_theme"})
            or (current == "personal_story_validating" and target == "personal_story_playing")
            or (current == "story_paused" and target in {"root_menu", "fixed_story_playing"})
        )
    return False


def _node_for(mode: str):
    def authorize(state: AuthorizationState) -> AuthorizationState:
        current = str(state.get("current_mode") or "")
        target = str(state.get("target_mode") or "")
        event_type = str(state.get("event_type") or "")
        allowed = bool(state.get("allowed", True)) and current == mode and _is_explicitly_allowed(
            current, target, event_type, intent=str(state.get("intent") or ""),
            safety_level=str(state.get("safety_level") or "none"))
        return {
            **state,
            "allowed": allowed,
            "reason": "transition_allowed" if allowed else "transition_not_allowlisted",
            "trace": [current, event_type, target],
        }

    return authorize


def _identity(state: AuthorizationState) -> AuthorizationState:
    return state


def _session_guard(state: AuthorizationState) -> AuthorizationState:
    current = str(state.get("current_mode") or "")
    target = str(state.get("target_mode") or "")
    event_type = str(state.get("event_type") or "")
    valid = current in STATE_NAMES and target in STATE_NAMES and event_type in {
        "ClientProfileReady", "ClientProfileCleared", "IdentityReadyExpired", "IdentityAuthorizationExpired", "ClientRfidScanStarted", "ClientRfidScanRejected",
        "AnonymousStart", "HandsetLifted", "HandsetPlaced",
        "ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld", "SilentHoldTick", "SpeechStarted",
        "SpeechEnded", "VoiceIntentReady", "AudioStarted", "AudioCompleted", "AudioFailed",
        "PersonalStoryReady", "PersonalStoryProgress", "StoryPositionUpdated", "DialogueFallback", "TimeoutFired", "WelcomeTimerFired", "GameTimer", "HardwareDisconnected",
        "HardwareReconnected", "SessionStarted", "SessionAudioEnabled", "InterviewSkipped", "SessionCancel", "SessionReset", "InteractionIdleExpired",
        "ExhibitionOnboardingComplete", "ExhibitionMenuWaveComplete",
        "StoryChoiceWaveComplete", "MenuTutorialStep",
    }
    return {**state, "allowed": valid, "reason": "session_guard_passed" if valid else "session_guard_rejected"}


def _safety_precheck(state: AuthorizationState) -> AuthorizationState:
    if not state.get("allowed", False):
        return state
    event_type = str(state.get("event_type") or "")
    safety = str(state.get("safety_level") or "none")
    target = str(state.get("target_mode") or "")
    intent = str(state.get("intent") or "")
    valid = safety in SAFETY_POLICY["levels"]
    if event_type == "VoiceIntentReady" and safety == "urgent":
        valid = target == SAFETY_POLICY["urgent_target"]
    if event_type == "VoiceIntentReady" and intent == SAFETY_POLICY["help_intent"]:
        valid = valid and target == SAFETY_POLICY["urgent_target"]
    return {**state, "allowed": valid, "reason": "safety_precheck_passed" if valid else "safety_precheck_rejected"}


def _policy_validate(state: AuthorizationState) -> AuthorizationState:
    if not state.get("allowed", False):
        return {**state, "reason": str(state.get("reason") or "transition_not_allowlisted")}
    tool = str(state.get("tool") or "")
    if tool:
        policy = TOOL_CAPABILITY_POLICY.get(tool)
        if policy is None or str(state.get("current_mode") or "") not in policy["states"]:
            return {**state, "allowed": False, "reason": "tool_capability_rejected"}
    action = str(state.get("model_action") or "")
    if action == "led":
        pattern = str(state.get("model_action_target") or "")
        if pattern not in MODEL_ACTION_POLICY["led"]["patterns"]:
            return {**state, "allowed": False, "reason": "model_action_rejected"}
    elif action == "return_to_scenario":
        if str(state.get("model_action_target") or "") not in MODEL_ACTION_POLICY["return_to_scenario"]["targets"]:
            return {**state, "allowed": False, "reason": "model_action_rejected"}
    elif action == "offer_game":
        if (str(state.get("current_mode") or "") not in MODEL_ACTION_POLICY[action]["states"]
                or str(state.get("model_action_target") or "") not in MODEL_ACTION_POLICY[action]["targets"]):
            return {**state, "allowed": False, "reason": "model_action_rejected"}
    elif action:
        return {**state, "allowed": False, "reason": "model_action_rejected"}
    return {**state, "reason": "transition_allowed"}


def build_canonical_graph(document: Mapping[str, Any] | None = None):
    """Compile the full canonical pipeline and state authorization nodes."""
    document = dict(document or load_canonical_scenario_document())
    graph = StateGraph(AuthorizationState)
    for node in PIPELINE_NODES:
        graph.add_node(node, {
            "session_guard": _session_guard,
            "safety_precheck": _safety_precheck,
            "policy_validate": _policy_validate,
        }.get(node, _identity))
    for mode in sorted(STATE_NAMES):
        graph.add_node(mode, _node_for(mode))
        graph.add_edge(mode, "policy_validate")
    graph.add_edge("ingress", "normalize_event")
    graph.add_edge("normalize_event", "session_guard")
    graph.add_edge("session_guard", "safety_precheck")
    graph.add_edge("safety_precheck", "route_mode")
    graph.add_conditional_edges("route_mode", lambda state: str(state.get("current_mode") or "idle"),
                                {mode: mode for mode in STATE_NAMES})
    graph.add_edge("policy_validate", "emit_effects")
    graph.add_edge("emit_effects", "persist_snapshot")
    graph.add_edge("persist_snapshot", "await_event")
    graph.add_edge("await_event", END)
    graph.set_entry_point("ingress")
    return graph.compile()


class CanonicalLangGraphAuthorizer:
    """Fail-closed LangGraph gate used before application effects are emitted."""

    def __init__(self, scenario_path: str | Path | None = None) -> None:
        self.document = load_canonical_scenario_document(scenario_path)
        self.graph = build_canonical_graph(self.document)

    def authorize(self, current_mode: str | None, target_mode: str, event_type: str, *, intent: str | None = None, safety_level: str = "none", tool: str | None = None) -> dict[str, Any]:
        current = str(current_mode or "idle")
        target = str(target_mode)
        if current not in STATE_NAMES or target not in STATE_NAMES:
            return {"ok": False, "reason": "transition_not_allowlisted",
                    "trace": [current, str(event_type), target], "provider": "langgraph",
                    "scenario_id": self.document["scenario_id"], "scenario_version": self.document["version"]}
        result = self.graph.invoke(
            {"current_mode": current, "target_mode": target, "event_type": str(event_type),
             "intent": str(intent or ""), "safety_level": str(safety_level or "none"), "tool": str(tool or "")}
        )
        return {
            "ok": bool(result.get("allowed")),
            "reason": str(result.get("reason") or "transition_rejected"),
            "trace": list(result.get("trace") or []),
            "provider": "langgraph",
            "scenario_id": self.document["scenario_id"],
            "scenario_version": self.document["version"],
            "policy_version": GRAPH_POLICY_VERSION,
        }

    def authorize_tool(self, current_mode: str | None, tool: str, *, profile_status: str = "anonymous",
                       safety_severity: str | None = None) -> dict[str, Any]:
        current = str(current_mode or "idle")
        name = str(tool or "")
        policy = TOOL_CAPABILITY_POLICY.get(name)
        allowed = bool(policy and current in policy["states"] and
                       (not policy["profile_required"] or profile_status == "identified")
                       and (current != "support_intake" or is_information_dialogue(current, safety_severity)))
        return {"ok": allowed, "reason": "tool_allowed" if allowed else "tool_capability_rejected",
                "tool": name, "provider_boundary": "application_owned", "policy_version": GRAPH_POLICY_VERSION}

    def authorize_model_action(self, current_mode: str | None, action: str, target: str) -> dict[str, Any]:
        current = str(current_mode or "idle")
        action = str(action or "")
        target = str(target or "")
        if action == "led":
            allowed = current in MODEL_ACTION_POLICY["led"]["states"] and target in MODEL_ACTION_POLICY["led"]["patterns"]
        elif action == "return_to_scenario":
            allowed = current != "safety_stop" and target in MODEL_ACTION_POLICY["return_to_scenario"]["targets"]
        elif action in {"offer_game", "open_catalog", "play_story", "request_information"}:
            allowed = current in MODEL_ACTION_POLICY[action]["states"] and target in MODEL_ACTION_POLICY[action]["targets"]
        else:
            allowed = False
        return {"ok": allowed, "reason": "model_action_allowed" if allowed else "model_action_rejected",
                "action": action, "target": target, "policy_version": GRAPH_POLICY_VERSION}

    def status(self) -> dict[str, Any]:
        return {"provider": "langgraph", "strict": True, "ready": True,
                "scenario_id": self.document["scenario_id"], "scenario_version": self.document["version"],
                "nodes": sorted(STATE_NAMES), "topology": list(PIPELINE_NODES),
                "policy_version": GRAPH_POLICY_VERSION,
                "authorization_boundary": "session_guard→safety_precheck→route_mode→policy_validate",
                "tool_capabilities": {name: {"states": sorted(policy["states"]), "profile_required": policy["profile_required"]}
                                      for name, policy in TOOL_CAPABILITY_POLICY.items()},
                "model_actions": {"led": sorted(MODEL_ACTION_POLICY["led"]["patterns"]),
                                  "offer_game": sorted(MODEL_ACTION_POLICY["offer_game"]["targets"]),
                                  "return_to_scenario": sorted(MODEL_ACTION_POLICY["return_to_scenario"]["targets"])},
                "safety_policy": {"urgent_target": SAFETY_POLICY["urgent_target"], "help_intent": SAFETY_POLICY["help_intent"]}}
