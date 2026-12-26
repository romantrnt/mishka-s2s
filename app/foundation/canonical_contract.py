"""Fail-closed canonical product contract for the Mishka stand.

This module deliberately has no FastAPI, GPIO, serial, audio or LLM imports.
It authorizes transitions and returns declarative effects; the application layer
owns the actual hardware/provider calls.  It is safe to use headless.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
import wave
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo
from .help_commands import HELP_AUDIO, HELP_PROMPTS, owns_prompt
from .clinic_content import DEFAULT_DIALOGUE_INTRO, ChatInvitations, free_chat_hint, DEFAULT_DIALOGUE_RETURN, STORY_PAUSE_GUIDE

from .game_engine import GameState, AVAILABLE_GAME_SPECS, EXIT_RECOGNITION_S, DEMONSTRATION_LEAD_IN_S, start as start_game, advance as advance_game, desired_buttons, pause as pause_game, arm_wait, next_deadline, timer_step, begin_demonstration, IMMERSIVE_GAME_SPECS, ONHOOK_GAME_SPECS, ALL_GAME_SPECS, current_challenge, game_answer_buttons, finish_prompt, cancel_exit_gesture
from .age_policy import age_details, policy_for, policy_for_band
from .lighting import BUTTON_FILL_ELEMENTS, BUTTON_WAVE_ELEMENTS
from .visit_profile import VisitProfile, infer_grammatical_gender, normalize_interests
from .voice_catalog import load_phrase_catalog
from .name_understanding import (
    NAME_ANSWER_MODES, GARBLED_NAME_CUE_TOKENS, focused_name_reply, guest_names_caller, guest_names_someone_else,
    name_question, reversed_name_declaration, punctuated_self_name_reply, reported_name_reply, first_person_activity_fallback,
)
from .identity import can_adopt_profile_in_visit

RAM_TTL_SECONDS = 300
GAME_MEMORY_EXIT_REASONS = frozenset({"game_completed", "word_game_finished",
    "game_exited_by_long_button", "game_exited_by_button", "game_exited_by_voice"})
INITIATIVE_CONTROLS = 'Назад — нажми стрелочку. Для начала скажи «да» или нажми один.'
# Spoken invitations are not inflected menu titles. Each actual game has
# a reviewed conversational question, while the same offer controls stay.
GAME_OFFER_QUESTIONS = {
    'free_lights': 'Поиграем со светом?',
    'quiz': 'Хочешь ответить на мои вопросы?',
    'repeat_pattern': 'Повторим огоньки?',
    'odd_one_out': 'Найдём лишнее?',
    'word_game': 'Поиграем в слова?',
}
NAME_FRAGMENT_HINT = "Назови только имя. Или нажми любую кнопку."
NAME_SKIP_HINT = "Имя можно не говорить. Просто нажми любую кнопку."
GAME_MEMORY_MAX_ROUNDS = 1_000_000
GAME_MEMORY_RUN_ID = re.compile(r"[0-9a-f]{32}")
EXHIBITION_WELCOME_DELAY_SECONDS = 5.0
CLINICAL_INTRO_SECONDS = 4.0
AGE_BANDS = ("1-3", "3-5", "5-7")
PRAISE_PHRASES = ("Верно!", "Получилось!", "Точно!", "Отлично!", "Здорово получилось!", "Правильно!", "Молодец!")
BUTTON_MODES = {
    1: "game_menu", 2: "fixed_story_menu", 3: "personal_story_theme",
    4: "support_menu", 5: "wellbeing_check", 6: "bear_dialogue",
    7: "schedule_weather",
}
QUIET_EXPIRABLE_MENU_MODES = frozenset({
    "root_menu", "menu_ready", "game_menu", "fixed_story_menu", "fixed_story_choice_wave",
    "personal_story_theme", "support_menu", "schedule_weather", "awaiting_handset",
})


def repeat_praise_pending(state) -> bool:
    """The current spoken reward owns the next, not-yet-started memory demo."""
    engine = state.game_engine_state
    return bool(state.mode == "game_active" and state.active_audio_id == "GAME_PRAISE"
                and state.playback_lease and engine is not None
                and engine.game_id == "repeat_pattern" and engine.phase == "demonstrate"
                and engine.demonstration_index == -1 and not engine.demonstration_on
                and engine.demonstration_deadline is not None)


def _resume_repeat_praise_demo(state, now):
    if repeat_praise_pending(state):
        engine = state.game_engine_state
        # Keep the whole original acknowledgement/fade allowance for fast
        # praise, and give a full dark lead after a slow owned disposition.
        deadline = max(engine.demonstration_deadline, now + DEMONSTRATION_LEAD_IN_S)
        state.game_engine_state = replace(engine, demonstration_deadline=deadline,
                                          timer_generation=engine.timer_generation + 1)


def is_information_dialogue(mode: str | None, safety_severity: str | None) -> bool:
    """Only ordinary dialogue may own a sourced factual response."""
    return mode in {'bear_dialogue', 'support_intake'} and safety_severity == 'none'


LIGHTING_ELEMENT_IDS = tuple(range(18))
SILENT_HOLD_WAVE_ORDER = (6, 7, 5, 4, 3, 2, 1)
SILENT_HOLD_STEP_SECONDS = 0.20
SILENT_HOLD_SECONDS = round((len(SILENT_HOLD_WAVE_ORDER) - 1) * SILENT_HOLD_STEP_SECONDS, 6)


def _silent_hold_wave_elements(step: int) -> list[int]:
    count = max(1, min(len(SILENT_HOLD_WAVE_ORDER), int(step)))
    return [element_id for btn in SILENT_HOLD_WAVE_ORDER[:count] for element_id in BUTTON_WAVE_ELEMENTS[btn]]
GAME_CATALOG = (
    {"game_id": "catch_light", "level": 0, "input": "button"},
    {"game_id": "find_pair", "level": 2, "input": "button"},
    {"game_id": "press_together", "level": 3, "input": "simultaneous"},
    {"game_id": "ladder_forward", "level": 4, "input": "button"},
    {"game_id": "ladder_reverse", "level": 5, "input": "button"},
    {"game_id": "repeat_pattern", "level": 6, "input": "button"},
    {"game_id": "hold_light", "level": 7, "input": "hold"},
    {"game_id": "dog_legs", "level": 8, "input": "button"},
    {"game_id": "seasons", "level": 8, "input": "button"},
    {"game_id": "week_days", "level": 8, "input": "button"},
    {"game_id": "missing_number", "level": 9, "input": "button"},
    {"game_id": "continue_series", "level": 9, "input": "button"},
    {"game_id": "free_color_music", "level": 0, "input": "button"},
)
# These are already the live Home chooser, including narration and replay.
# The same fresh-edge boundary must apply to all seven Home options; no
# onboarding, pickup, story or other lighting wave belongs to this set.
HOME_CHOICE_PHASES = frozenset({
    "exhibition_menu_tutorial_intro", "exhibition_menu_tutorial_prompt",
    "exhibition_menu_tutorial_buttons", "exhibition_menu_wave",
    "exhibition_menu_repeat_prompt", "exhibition_menu_repeat_listen",
    "exhibition_menu_replay_buttons",
})
STATE_NAMES = frozenset({
    "idle", "profile_ready", "anonymous_visual", "visual_welcome",
    "awaiting_handset", "voice_welcome", "personal_welcome_listen", "exhibition_introduction",
    "exhibition_name_question", "exhibition_name_capture", "exhibition_age_prompt",
    "exhibition_age_hint", "exhibition_age_selection", "exhibition_age_complete",
    "exhibition_onboarding_complete",
    *HOME_CHOICE_PHASES, "menu_ready",
    "automatic_mood_check", "root_menu",
    "dialogue_suspended_ram", "dialogue_memory_expired", "game_menu", "game_active",
    "fixed_story_menu", "fixed_story_playing", "fixed_story_choice_wave",
    "story_speech_analysis", "story_paused", "story_pause_announcement",
    "story_resume_announcement", "story_suspended_ram", "support_intake", "schedule_navigation",
    "mood_report", "complaint_intake", "personal_story_theme",
    "personal_story_generating", "personal_story_validating", "personal_story_playing",
    "wellbeing_check", "safety_stop", "bear_dialogue", "schedule_weather", "support_menu",
    "soft_end", "session_closed",
})
ALLOWED_EVENTS = frozenset({
    "ClientProfileReady", "ClientProfileCleared", "IdentityReadyExpired", "IdentityAuthorizationExpired", "ClientRfidScanStarted", "ClientRfidScanRejected",
    "AnonymousStart", "HandsetLifted", "HandsetPlaced",
    "ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld", "SilentHoldTick", "SpeechStarted",
    "SpeechEnded", "VoiceIntentReady", "AudioStarted", "AudioCompleted", "AudioFailed",
    "PersonalStoryReady", "PersonalStoryProgress", "StoryPositionUpdated", "DialogueFallback", "TimeoutFired", "WelcomeTimerFired", "GameTimer", "HardwareDisconnected", "HardwareReconnected",
    "SessionStarted", "SessionAudioEnabled", "InterviewSkipped", "SessionCancel", "SessionReset", "InteractionIdleExpired",
    "ExhibitionOnboardingComplete", "ExhibitionMenuWaveComplete", "StoryChoiceWaveComplete", "MenuTutorialStep",
})
# Buttons 5 (help) and 7 (exit) preempt game scoring.
GAME_PLAYABLE_TARGETS = (1, 2, 3, 4, 6)


def _game_target_for_level(level: int) -> int:
    return GAME_PLAYABLE_TARGETS[(level * 3) % len(GAME_PLAYABLE_TARGETS)]


PERSONA_FORBIDDEN = re.compile(
    r"\b(малыш|llm|tts|stt|vad|rfid|sqlite|api|langgraph|prompt|backend|state|tool|id)\b",
    re.IGNORECASE,
)
ALLOWED_STORY_THEMES = {"dinosaurs", "космос", "space", "лес", "forest", "дружелюбные машины", "friendly_machines", "море", "sea", "волшебная мастерская", "workshop", "original_gentle_lizard"}

STORY_FORBIDDEN = re.compile(
    r"\b(айболит\w*|незнайк\w*|лукомор\w*|мягк(?:ие|их)\s+лапк\w*|"
    r"кровь|оружи\w*|похищ\w*|убий\w*|секрет\w* от взрослых|"
    r"лекарств\w*|диагноз\w*|врач\w*|расписан\w*|кабинет\w*|умр[её]т)\b", re.IGNORECASE,
)


def _utc_now() -> float:
    return time.time()


def _opaque_profile_ref(profile: Mapping[str, Any] | None) -> str | None:
    if not profile:
        return None
    candidate = profile.get("profile_ref") or profile.get("child_id")
    if not candidate:
        return None
    return str(candidate)


ALLOWED_GENDERS = {"masculine", "feminine", "neutral"}
ALLOWED_TRIGGER_HANDLING = {"avoid_parent_assumptions", "avoid_body_assumptions", "adult_neutral"}
ALLOWED_TRIGGER_TOPICS = {
    "parent_absence", "limb_absence_or_difference", "separation", "loss",
    "medical_procedure_fear", "body_vulnerability", "bullying", "animal_fear",
    "darkness_fear", "loud_sound_fear",
}


def accessibility_policy_from_profile(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """Reduce profile data to non-sensitive controller constraints."""
    value = profile or {}
    communication = value.get("communication_flags") if isinstance(value.get("communication_flags"), list) else []
    sensory = value.get("sensory_flags") if isinstance(value.get("sensory_flags"), list) else []
    motor = value.get("motor_flags") if isinstance(value.get("motor_flags"), list) else []
    triggers = []
    for item in value.get("trigger_topics", ()) if isinstance(value.get("trigger_topics"), list) else ():
        if not isinstance(item, Mapping) or item.get("status") != "active":
            continue
        topic_id = str(item.get("topic_id") or "")
        if topic_id not in ALLOWED_TRIGGER_TOPICS:
            continue
        handling = str(item.get("handling") or "adult_neutral")
        for token in re.split(r"[;,]", handling):
            token = token.strip()
            if token in ALLOWED_TRIGGER_HANDLING:
                triggers.append(token)
    return {"communication": tuple(str(x)[:40] for x in communication[:8]),
            "sensory": tuple(str(x)[:40] for x in sensory[:8]),
            "motor": tuple(str(x)[:40] for x in motor[:8]),
            "content_constraints": tuple(sorted(set(triggers)))}


def age_band_from_profile(profile: Mapping[str, Any] | None, *, now: datetime | None = None) -> tuple[str, str]:
    """Derive an operational band from a complete DOB; never guess sex/name."""
    if (type((profile or {}).get("age_years")) is int and 0 <= profile["age_years"] <= 130
            and profile.get("age_source") in {"data14_age_years", "expo_phone_age_years"}):
        years = profile["age_years"]
        return ("1-3" if years <= 3 else "3-5" if years <= 5 else "5-7"), profile["age_source"]
    raw = (profile or {}).get("date_of_birth")
    if not isinstance(raw, str):
        return "3-5", "profile_missing_default" if profile else "anonymous_default"
    try:
        born = date.fromisoformat(raw)
        timezone = ZoneInfo(str((profile or {}).get("timezone") or "Europe/Moscow"))
        today = (now.astimezone(timezone).date() if now else datetime.now(timezone).date())
    except (ValueError, TypeError, KeyError):
        return "3-5", "profile_missing_default"
    if born > today:
        return "3-5", "profile_missing_default"
    years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return ("1-3" if years <= 3 else "3-5" if years <= 5 else "5-7"), "profile_dob"


@dataclass(frozen=True)
class CanonicalEvent:
    event_type: str
    session_id: str
    sequence: int
    state_version: int
    source: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    correlation_id: str = ""
    timestamp: float = 0.0
    monotonic_timestamp: float | None = None

    def validate(self) -> None:
        if 'cancelled' in self.payload and (self.event_type != 'ButtonReleased' or type(self.payload['cancelled']) is not bool):
            raise ValueError('cancelled must be a boolean on button release')
        if self.event_type not in ALLOWED_EVENTS:
            raise ValueError("event type is not allowlisted")
        if not self.session_id or self.sequence < 0 or self.state_version < 0:
            raise ValueError("event identity is invalid")
        if self.event_type.startswith("Button"):
            button = self.payload.get("button_id")
            if isinstance(button, bool) or not isinstance(button, int) or button not in range(1, 8):
                raise ValueError("button_id must be in range 1..7")


@dataclass
class _VoiceAdmission:
    key: tuple[str, str, int, str]
    consumed: bool = False


@dataclass(frozen=True)
class _SpokenPromptReceipt:
    owner: tuple
    response_id: str
    playback_lease: str
    playback_id: str
    token: int
    generation: int
    text: str = field(repr=False)


@dataclass
class DialogueMemory:
    status: str = "active"
    storage: str = "ram_only"
    last_valid_interaction_at: float | None = None
    expires_at: float | None = None
    ttl_seconds: int = RAM_TTL_SECONDS
    bounded_turns: list[str] = field(default_factory=list)
    story_checkpoint: dict[str, Any] | None = None
    last_game: dict[str, Any] | None = field(default=None, repr=False)
    last_story: dict[str, Any] | None = field(default=None, repr=False)
    greeting_exchanged: bool = field(default=False, repr=False)
    chat_invited: bool = field(default=False, repr=False)
    story_context_notes: list[str] = field(default_factory=list, repr=False)
    creative_context_opt_out: bool = field(default=False, repr=False)
    declined_motif_keys: set[str] = field(default_factory=set, repr=False)
    # Same RAM owner (session epoch, opaque profile reference) as the conversation.
    named_interest: tuple[tuple[int, str | None], str] | None = field(default=None, repr=False)
    opening_subject: tuple[tuple[int, int], str | tuple[str, str, bool, str]] | None = field(default=None, repr=False)
    # Private receipt, written only after the actual PCM playback lease is acquired.
    pending_spoken_prompt: _SpokenPromptReceipt | None = field(default=None, repr=False)

    def suspend(self, now: float) -> None:
        self.status, self.last_valid_interaction_at = "suspended", now
        self.expires_at = now + self.ttl_seconds

    def touch(self, now: float) -> None:
        if self.status == "expired":
            self.status, self.expires_at = "active", None
        self.last_valid_interaction_at = now
        if self.status == "suspended":
            self.expires_at = now + self.ttl_seconds

    def clear(self, *, new_visit=False) -> None:
        self.status, self.bounded_turns, self.story_checkpoint = "expired", [], None
        self.last_game = None
        self.last_story = None
        self.story_context_notes.clear()
        if new_visit:
            self.creative_context_opt_out = False
            self.declined_motif_keys.clear()
        self.named_interest = None
        self.opening_subject = None
        self.pending_spoken_prompt = None
        self.greeting_exchanged = False
        self.chat_invited = False
        self.last_valid_interaction_at = self.expires_at = None


@dataclass
class CanonicalState:
    session_id: str
    state_version: int = 0
    mode: str = "idle"
    substate: str = "idle"
    active_prompt_id: str | None = None
    playback_lease: str | None = None
    active_audio_id: str | None = None
    audio_status: str = "idle"
    audio_failure_code: str | None = None
    pending_tool: str | None = None
    pending_mode: str | None = None
    pending_story_theme: str | None = None
    support_question_kind: str | None = None
    support_conversation_choice: str | None = None
    timeout_at: float | None = None
    history_tail: list[str] = field(default_factory=list)
    profile_ref: str | None = None
    profile_status: str = "anonymous"
    identity_request_id: str | None = None
    identity_ready_deadline: float | None = None
    interaction_idle: bool = False
    readiness_held_buttons: list[int] = field(default_factory=list)
    identity_expires_monotonic: float | None = None
    identity_capabilities: list[str] = field(default_factory=list)
    age_band: str = "3-5"
    age_band_source: str = "anonymous_default"
    display_name: str | None = None
    onboarding_name_collected: bool = False
    # Unconfirmed ASR slots belong only to this visit, never profile/prompt memory.
    pending_name: str | None = field(default=None, repr=False)
    name_confirmation_ready: bool = field(default=False, repr=False)
    name_confirmation_attempts: int = field(default=0, repr=False)
    name_confirmation_return_to_age: bool = field(default=False, repr=False)
    reported_age: float | None = field(default=None, repr=False)
    age_clarification_issued: bool = field(default=False, repr=False)
    stt_busy_notified: bool = field(default=False, repr=False)
    menu_tutorial_step: int = 0
    menu_tutorial_phase: str = "idle"
    menu_tutorial_audio_complete: bool = False
    menu_prompt_after_wave: bool = True
    menu_lit_buttons: list[int] = field(default_factory=list)
    menu_pressed_buttons: list[int] = field(default_factory=list)
    menu_early_choice_button: int | None = None
    menu_repeat_attempts: int = 0
    story_menu_hint_seen: bool = False
    story_menu_hint_active: bool = False
    story_menu_skip_button: int | None = None
    selected_menu_button: int | None = None
    selected_menu_action: str | None = None
    grammatical_gender: str = "neutral"
    language: str = "ru-RU"
    timezone: str = "Europe/Moscow"
    # Completed years: existing policy bands and numbered LEDs use this integer.
    age_years: int | None = None
    profile_data_incomplete: bool = False
    current_date: str | None = None
    age_policy: dict[str, Any] = field(default_factory=dict)
    scene_menu_seen: list[str] = field(default_factory=list)
    root_menu_heard: bool = False
    root_menu_entered: bool = False
    root_listing_pending: bool = False
    menu_entries: list[str] = field(default_factory=list)
    scene_menu_answers: dict[str, str] = field(default_factory=dict)
    scene_menu_pages: dict[str, int] = field(default_factory=dict)
    scene_menu_active: str | None = None
    scene_menu_phase: str = "idle"
    scene_menu_refresh_required: bool = False
    scene_menu_held: list[int] = field(default_factory=list)
    # Admitted button levels survive scene transitions; no invented press times.
    accepted_buttons_down: list[int] = field(default_factory=list)
    scene_menu_descriptor: dict[str, Any] = field(default_factory=dict)
    scene_menu_generation: int = field(default=0, repr=False)
    root_menu_back_guard_until: float | None = field(default=None, repr=False)
    mood_result: str | None = None
    accessibility_policy: dict[str, Any] = field(default_factory=dict)
    interests: list[str] = field(default_factory=list)
    active_trigger_topics: tuple[str, ...] = field(default_factory=tuple, repr=False)
    acquaintance_kind: str | None = None
    personal_story_selection: list[dict[str, Any]] = field(default_factory=list)
    personal_story_seed: str = field(default_factory=lambda: uuid.uuid4().hex, repr=False)
    schedule_ref: str | None = None
    handset: str = "down"
    # None is an explicit ended visit, even if the physical hook remains up.
    interaction_route: str | None = "handset"
    expected_inputs: list[str] = field(default_factory=list)
    welcome_t0_monotonic: float | None = None
    welcome_deadline_monotonic: float | None = None
    welcome_status: str = "idle"
    safety_severity: str = "none"
    concern_guidance_given: bool = False
    support_alert_kind: str | None = None
    non_critical_alert_kind: str | None = None
    non_critical_alert_seq: int = 0
    non_critical_alert_episode_id: str | None = None
    active_story_id: str | None = None
    story_checkpoint_confirmed: bool = False
    public_story_checkpoint_pending: bool = False
    game_engine_state: GameState | None = None
    game_target: int | None = None
    game_level: int = 0
    active_game_id: str | None = None
    game_parameters: dict[str, Any] = field(default_factory=dict)
    game_progress: dict[str, int] = field(default_factory=dict)
    game_entry_seed: int = 0
    question_deck_seeds: dict[str, int] = field(default_factory=dict)
    quiet_pattern_seed: int | None = None
    quiet_pair_seeds: dict[str, int] = field(default_factory=dict)
    word_deck_seed: int | None = None
    word_openers_seen: tuple[str, ...] = ()
    game_audio_stage: str = "idle"
    game_intro_mode: str = "full"
    game_prompt_is_hint: bool = False
    game_prompt_audible: bool = False
    game_prompt_retry_count: int = 0
    quiz_rules_spoken: bool = False
    last_praise_text: str | None = None
    game_attempts: int = 0
    game_hint_stage: int = 0
    game_success_streak: int = 0
    voice_retry_count: int = 0
    dialogue_recovery_count: int = 0
    pending_game_offer: str | None = None
    game_offer_id: str | None = None
    game_offer_ready: bool = False
    pending_game_id: str | None = None
    silent_mode: bool = False
    handset_invitation: dict[str, Any] | None = field(default=None, repr=False)
    silent_hold_active: bool = False
    pickup_ring_pending: bool = False
    silent_hold_started_monotonic: float | None = None
    silent_hold_next_deadline: float | None = None
    silent_hold_step: int = 0
    silent_hold_generation: int = 0
    silent_entry_completed: bool = False
    game_return_mode: str | None = None
    activity_return_mode: str | None = None
    activity_notice_target: str | None = field(default=None, repr=False)
    pending_initiative: Any = field(default=None, repr=False)
    dialogue_information_kind: str | None = None
    dialogue_memory: DialogueMemory = field(default_factory=DialogueMemory)
    seen_correlations: set[str] = field(default_factory=set, repr=False)
    last_sequence_by_source: dict[str, int] = field(default_factory=dict, repr=False)

    def five_available(self) -> bool:
        """Role of a fresh physical five, before any scene transitions."""
        if self.mode in {"root_menu", "menu_ready"} or self.mode in HOME_CHOICE_PHASES:
            return self.interaction_open and not self.interaction_idle
        if self.mode == "wellbeing_check":
            return self.audio_open  # Repeat the current question.
        if self.mode == "game_active":
            engine = self.game_engine_state
            return bool(engine and self.substate != "game_exit_confirmation" and (
                (engine.immersive and self.game_audio_stage == "prompt_failed")
                or 5 in game_answer_buttons(engine)))
        if self.mode in {"game_menu", "fixed_story_menu", "fixed_story_choice_wave", "personal_story_theme"}:
            return any(item.get("slot") == 5 for item in self.scene_menu_descriptor.get("items", ()))
        return self.mode in {"exhibition_name_question", "exhibition_name_capture",
            "exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection", "automatic_mood_check"}

    @property
    def interaction_open(self) -> bool:
        return (self.mode not in {"session_closed", "soft_end"}
                and (self.interaction_route == "panel" or (self.interaction_route == "handset" and self.handset == "up")))

    @property
    def audio_open(self) -> bool:
        return self.interaction_open and self.handset == "up"

    def visit_profile(self, profile: Mapping[str, Any] | None = None, facts: Mapping[str, Any] | None = None) -> VisitProfile:
        return VisitProfile.from_state_and_profile(self, profile=profile, facts=facts)

    def snapshot(self) -> dict[str, Any]:
        value = asdict(self)
        value["interaction_active"] = self.interaction_open
        if not self.five_available():
            value["expected_inputs"] = [key for key in self.expected_inputs if key != "button_5"]
        engine = self.game_engine_state
        if self.mode == "game_active" and engine is not None and engine.game_id == self.active_game_id:
            # Project only the role of seven, never the question, options or right answer.
            playing = (engine.game_id == "free_lights" or (
                self.game_audio_stage == "playing" and engine.phase == "playing"))
            pending = engine.seven_exit_phase == "pending" and engine.seven_answer_generation == engine.round_generation
            if playing and (engine.seven_exit_phase == "idle" or pending) and 7 in game_answer_buttons(engine):
                value["game_seven_action"] = "play"
            else:
                value["game_seven_action"] = "hold"
        value.pop("seen_correlations", None)
        value.pop("last_sequence_by_source", None)
        for private_key in ("identity_request_id", "identity_capabilities", "identity_expires_monotonic", "identity_ready_deadline"):
            value.pop(private_key, None)
        # Profile display fields and schedule links stay inside the protected profile boundary.
        value.pop("display_name", None)
        if self.reported_age is not None and self.reported_age >= 8 and self.age_band_source == "exhibition_voice":
            value.pop("age_years", None)  # Do not present content policy age as the child's age.
        value.pop("pending_initiative", None)
        value.pop("handset_invitation", None)
        for private_key in ("pending_name", "name_confirmation_ready", "name_confirmation_attempts", "name_confirmation_return_to_age", "reported_age", "age_clarification_issued", "stt_busy_notified", "activity_notice_target"):
            value.pop(private_key, None)
        value.pop("interests", None)
        value.pop("active_trigger_topics", None)
        value.pop("schedule_ref", None)
        value.pop("history_tail", None)
        value.pop("game_offer_id", None)
        for internal_game_key in ("question_deck_seeds", "quiet_pattern_seed", "quiet_pair_seeds", "word_deck_seed", "word_openers_seen", "game_intro_mode"):
            value.pop(internal_game_key, None)
        value.pop("scene_menu_generation", None)
        value.pop("non_critical_alert_episode_id", None)
        # Dialogue turns may contain a child's name or spoken words. Keep
        # them in the private state object, never in public snapshots.
        value["dialogue_memory"] = {
            "status": self.dialogue_memory.status,
            "storage": self.dialogue_memory.storage,
            "expires_at": self.dialogue_memory.expires_at,
            "ttl_seconds": self.dialogue_memory.ttl_seconds,
            "story_checkpoint": self.dialogue_memory.story_checkpoint,
        }
        return value


def canonical_state_nodes() -> dict[str, dict[str, Any]]:
    """Minimum scenario metadata required by the product contract."""
    nodes = {
        name: {
            "state_version": 1,
            "allowed_events": sorted(ALLOWED_EVENTS), "expected_input": "contextual",
            "lighting_preset": "READY", "audio_policy": "application_owned",
            "timeout_policy": "explicit", "persistence_policy": "minimal",
            "success_transition": "explicit", "retry_transition": "explicit",
            "cancel_transition": "soft_end", "error_transition": "safety_stop",
        } for name in sorted(STATE_NAMES)
    }

    nodes["safety_stop"].update(
        expected_input="handset_down_or_reset", lighting_preset="SAFE_STOP",
        audio_policy="single_local_guidance", timeout_policy="none",
        persistence_policy="local_interaction_only", success_transition="idle",
        retry_transition="safety_stop", cancel_transition="idle",
    )
    return nodes


REQUIRED_EXHIBITION_PHRASES = (
    "PHRASE_001", "PHRASE_007", "PHRASE_008", "PHRASE_016",
    "PHRASE_009", "PHRASE_068", "PHRASE_074", "PHRASE_075", "PHRASE_078",
    "PHRASE_099", "PHRASE_102", "PHRASE_107", "PHRASE_108",
)

# Product requirements are kept separate from the currently recorded catalog;
# a nearby phrase must never accidentally satisfy P0-10.
REQUIRED_EXHIBITION_CONTENT = (
    {"requirement": "welcome", "phrase_id": "PHRASE_001", "transcript": "Привет, я Мишка!"},
    {"requirement": "introduction_request", "phrase_id": "PHRASE_078", "transcript": "Давай познакомимся!"},
    {"requirement": "name_question", "phrase_id": "PHRASE_099", "transcript": "Привет! Я Мишка. Скажи, как тебя зовут?"},
    {"requirement": "age_question", "phrase_id": "PHRASE_108", "transcript": "Сколько тебе лет?"},
    {"requirement": "onboarding_closing", "phrase_id": "PHRASE_107", "transcript": "Рад знакомству!"},
    {"requirement": "onboarding_thanks", "phrase_id": "PHRASE_016", "transcript": "Здорово. Спасибо"},
    {"requirement": "menu_prompt", "phrase_id": "PHRASE_007", "transcript": "Что хочешь сделать?"},
    {"requirement": "menu_list", "phrase_id": "PHRASE_008", "transcript": "Один — игры. Два — сказки. Три — новая сказка. Четыре — рассказать или спросить. Пять — помощь. Шесть — поговорить. Семь — день и планы"},
    {"requirement": "menu_repeat_prompt", "phrase_id": "PHRASE_009", "transcript": "Повторить меню?"},
    {"requirement": "listen", "phrase_id": "PHRASE_068", "transcript": "Я слушаю"},
    {"requirement": "retry", "phrase_id": "PHRASE_074", "transcript": "Я не расслышал. Скажи ещё раз"},
    {"requirement": "age_button_hint", "phrase_id": "PHRASE_075", "transcript": "Можно показать кнопкой"},
)


def _pcm16_stats(raw: bytes) -> tuple[int, int, int]:
    """Peak, sum of squares and clipped samples; validated mono s16 input."""
    try:
        import numpy as np
    except ImportError:
        # Standalone validation still works without the native audio stack.
        samples = struct.unpack("<%dh" % (len(raw) // 2), raw)
        return (max(abs(v) for v in samples), sum(v * v for v in samples),
                sum(1 for v in samples if abs(v) >= 32767))

    samples = np.frombuffer(raw, dtype="<i2")
    peak = squares = clipped = 0
    # Widen before taking abs(-32768); each square fits signed int32. Bound
    # temporaries and reduce in int64, accumulating blocks as Python integers.
    for offset in range(0, len(samples), 65536):
        level = np.abs(samples[offset:offset + 65536].astype(np.int32))
        peak = max(peak, int(level.max()))
        squares += int(np.sum(level * level, dtype=np.int64))
        clipped += int(np.count_nonzero(level >= 32767))
    return peak, squares, clipped


class VoiceManifest:
    """Exact-match resolver with fail-closed WAV validation.

    This is the only runtime phrase catalog. Discovery of a file never
    implies approval, and a malformed asset never reaches a playback adapter.
    """
    ALLOWED_STATUSES = frozenset({"missing", "placeholder", "recorded_pending_approval", "approved", "invalid"})
    ALLOWED_SAMPLE_RATES = frozenset({22050, 24000, 48000})
    ALLOWED_FORMATS = frozenset({"wav_pcm_s16le"})
    CATALOG_VERSION = "mishka.voice-manifest/v1"
    VALIDATOR_VERSION = "gr07/v1"
    ALLOWED_FORMATS = frozenset({"wav_pcm_s16le"})
    CATALOG_VERSION = "mishka.voice-manifest/v1"
    VALIDATOR_VERSION = "gr07/v1"
    def __init__(self, path: str | Path, *, allow_development_assets: bool = False) -> None:
        self.path = Path(path)
        self.allow_development_assets = bool(allow_development_assets)
        self.document = self._load()
        self._validated_cache: list[dict[str, Any]] | None = None
        self._validation_report_cache: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"required_recorded_count": 106, "assets": [], "status": "missing"}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"required_recorded_count": 106, "assets": [], "status": "invalid"}
        return value if isinstance(value, dict) else {"required_recorded_count": 106, "assets": [], "status": "invalid"}

    @classmethod
    def inspect_wav(cls, path: Path, *, allow_silence: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {"validation_status": "missing", "validation_reason": "file_missing"}
        try:
            with wave.open(str(path), "rb") as source:
                channels, width, rate, frames = (source.getnchannels(), source.getsampwidth(),
                                                  source.getframerate(), source.getnframes())
                compression, raw = source.getcomptype(), source.readframes(frames)
            result.update({"format": "wav_pcm_s16le", "sample_rate": rate, "channels": channels,
                           "sample_width_bits": width * 8, "frame_count": frames,
                           "duration_ms": round(frames * 1000 / rate) if rate else None})
            if compression != "NONE": raise ValueError("compressed_wav")
            if channels != 1: raise ValueError("channels_must_be_mono")
            if width != 2: raise ValueError("sample_width_must_be_16_bit")
            if rate not in cls.ALLOWED_SAMPLE_RATES: raise ValueError("unsupported_sample_rate")
            if frames <= 0 or not raw or len(raw) != frames * channels * width:
                raise ValueError("empty_or_truncated_payload")
            peak, squares, clipped = _pcm16_stats(raw)
            rms = math.sqrt(squares / frames)
            result.update({"rms": round(rms, 2), "peak_abs": peak, "clipped_sample_count": clipped})
            if not allow_silence and peak == 0: raise ValueError("silent_audio")
            if clipped / frames > 0.01: raise ValueError("excessive_clipping")
            result.update({"validation_status": "valid", "validation_reason": None})
        except (OSError, EOFError, struct.error, wave.Error, ValueError) as exc:
            result.setdefault("format", "wav_pcm_s16le")
            result["validation_status"] = "invalid"
            result["validation_reason"] = str(exc)[:80]
        return result

    @staticmethod
    def _safe_relative_path(value: Any) -> bool:
        if not isinstance(value, str) or not value.strip():
            return False
        path = Path(value)
        return not path.is_absolute() and ".." not in path.parts

    def _validate_asset(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        relative, expected = raw.get("asset_path"), raw.get("asset_sha256")
        if not self._safe_relative_path(relative) or not isinstance(expected, str):
            return None
        path = self.path.parent / relative
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != expected:
            return None
        inspected = self.inspect_wav(path, allow_silence=raw.get("status") == "placeholder")
        if inspected.get("validation_status") != "valid":
            return None
        return dict(raw)

    def _all_validated_assets(self) -> list[dict[str, Any]]:
        # The manifest and its hashes are immutable for a process lifetime.
        # Cache the expensive full WAV inspection so /ready and WebPanel
        # refreshes cannot repeatedly decode the recorded files.
        if self._validated_cache is not None:
            return [dict(item) for item in self._validated_cache]
        result: list[dict[str, Any]] = []
        for raw in self.document.get("assets", []):
            if isinstance(raw, dict) and raw.get("status") in self.ALLOWED_STATUSES:
                validated = self._validate_asset(raw)
                if validated is not None:
                    result.append(validated)
        self._validated_cache = [dict(item) for item in result]
        return [dict(item) for item in result]

    def _approved_assets(self, *, include_development: bool = False) -> list[dict[str, Any]]:
        allowed = {"approved"}
        if include_development:
            allowed |= {"recorded_pending_approval", "placeholder"}
        return [asset for asset in self._all_validated_assets() if asset.get("status") in allowed]

    def validation_report(self) -> dict[str, Any]:
        """Return deterministic content diagnostics for simulator/release review."""
        if self._validation_report_cache is not None:
            return dict(self._validation_report_cache)
        raw = [item for item in self.document.get("assets", []) if isinstance(item, dict)]
        errors, warnings, blockers = [], [], []
        ids = [str(item.get("phrase_id") or "") for item in raw]
        duplicate_ids = sorted({item for item in ids if ids.count(item) > 1})
        refs = [str(item.get("asset_path") or "") for item in raw]
        duplicate_refs = sorted({item for item in refs if refs.count(item) > 1})
        if duplicate_ids:
            errors.append({"code": "duplicate_phrase_id", "items": duplicate_ids})
        if duplicate_refs:
            errors.append({"code": "duplicate_asset_ref", "items": duplicate_refs})
        valid_ids, pending, invalid, missing = set(), [], [], []
        referenced = set()
        for index, item in enumerate(raw):
            phrase_id = str(item.get("phrase_id") or "")
            prefix = {"index": index, "phrase_id": phrase_id or None}
            required = ("phrase_id", "transcript", "language", "asset_path", "asset_sha256", "status", "format")
            absent = [field for field in required if not item.get(field)]
            if absent:
                errors.append({**prefix, "code": "missing_required_field", "fields": absent})
                invalid.append(phrase_id)
                continue
            status = str(item.get("status"))
            if status not in self.ALLOWED_STATUSES:
                errors.append({**prefix, "code": "unsupported_status", "status": status})
                invalid.append(phrase_id)
                continue
            path_ref = item.get("asset_path")
            if not self._safe_relative_path(path_ref):
                errors.append({**prefix, "code": "unsafe_asset_path", "asset_ref": path_ref})
                invalid.append(phrase_id)
                continue
            asset_path = self.path.parent / str(path_ref)
            if asset_path.exists():
                referenced.add(asset_path.resolve())
            if status == "missing":
                errors.append({**prefix, "code": "missing_asset", "asset_ref": path_ref})
                missing.append(phrase_id)
                continue
            if status == "invalid":
                errors.append({**prefix, "code": "declared_invalid_asset", "asset_ref": path_ref})
                invalid.append(phrase_id)
                continue
            if not asset_path.is_file():
                errors.append({**prefix, "code": "missing_asset", "asset_ref": path_ref})
                missing.append(phrase_id)
                continue
            try:
                data = asset_path.read_bytes()
            except OSError as exc:
                errors.append({**prefix, "code": "asset_unreadable", "detail": str(exc)[:120]})
                invalid.append(phrase_id)
                continue
            if hashlib.sha256(data).hexdigest() != str(item.get("asset_sha256")):
                errors.append({**prefix, "code": "hash_mismatch", "asset_ref": path_ref})
                invalid.append(phrase_id)
                continue
            inspected = self.inspect_wav(asset_path, allow_silence=status == "placeholder")
            if inspected.get("validation_status") != "valid":
                errors.append({**prefix, "code": "invalid_wav", "asset_ref": path_ref,
                               "reason": inspected.get("validation_reason")})
                invalid.append(phrase_id)
                continue
            if str(item.get("format")) not in self.ALLOWED_FORMATS:
                errors.append({**prefix, "code": "unsupported_format", "format": item.get("format")})
                invalid.append(phrase_id)
                continue
            mismatches = [field for field in ("sample_rate", "channels", "sample_width_bits", "frame_count", "duration_ms")
                          if field in item and item.get(field) != inspected.get(field)]
            if mismatches:
                errors.append({**prefix, "code": "metadata_mismatch", "fields": mismatches})
                invalid.append(phrase_id)
                continue
            valid_ids.add(phrase_id)
            if status == "recorded_pending_approval":
                pending.append(phrase_id)
        source_ref = self.document.get("source_catalog")
        source_path = self.path.parent / str(source_ref) if self._safe_relative_path(source_ref) else None
        if source_path is None or not source_path.is_file():
            errors.append({"code": "missing_source_catalog", "source_catalog": source_ref})
        else:
            try:
                catalog = load_phrase_catalog(source_path)
                transcripts = {str(item.get("phrase_id")): str(item.get("transcript")) for item in raw}
                if catalog != transcripts:
                    errors.append({"code": "source_catalog_divergence", "source_catalog": source_ref})
            except (OSError, UnicodeError, ValueError) as exc:
                errors.append({"code": "source_catalog_unreadable", "detail": str(exc)[:120]})
        audio_root = self.path.parent / "voice"
        orphan = sorted(str(asset.relative_to(self.path.parent)) for asset in audio_root.rglob("*.wav")
                        if asset.is_file() and asset.resolve() not in referenced)
        if orphan:
            warnings.append({"code": "orphan_audio_asset", "items": orphan})
        if pending:
            warnings.append({"code": "pending_approval", "items": sorted(set(pending)), "count": len(set(pending))})
        required = tuple(str(value) for value in self.document.get("required_phrase_ids", REQUIRED_EXHIBITION_PHRASES))
        required_content = []
        for phrase_id in required:
            item = next((entry for entry in raw if str(entry.get("phrase_id")) == phrase_id), None)
            status = str(item.get("status")) if item else "missing"
            ready = phrase_id in valid_ids
            required_content.append({"phrase_id": phrase_id, "status": status, "valid": ready})
            if not ready:
                blockers.append({"code": "required_exhibition_asset_invalid_or_missing", "phrase_id": phrase_id})
            elif status != "approved":
                blockers.append({"code": "required_exhibition_asset_pending_approval", "phrase_id": phrase_id, "status": status})
        required_contract = []
        for requirement in REQUIRED_EXHIBITION_CONTENT:
            phrase_id = requirement.get("phrase_id")
            item = next((entry for entry in raw if phrase_id and str(entry.get("phrase_id")) == phrase_id), None)
            actual = str(item.get("transcript")) if item else None
            exact = bool(item and actual == requirement["transcript"] and phrase_id in valid_ids)
            row = {**requirement, "status": str(item.get("status")) if item else "missing",
                   "asset_exists": bool(item and (self.path.parent / str(item.get("asset_path") or "")).is_file()),
                   "approved": bool(exact and item.get("status") == "approved"), "exact": exact}
            required_contract.append(row)
            if phrase_id is None or not exact:
                blockers.append({"code": "required_exact_transcript_missing", "requirement": requirement["requirement"],
                                 "phrase_id": phrase_id, "expected_transcript": requirement["transcript"],
                                 "actual_transcript": actual})
            elif item.get("status") != "approved":
                blockers.append({"code": "required_exact_transcript_pending_approval", "phrase_id": phrase_id,
                                 "status": item.get("status")})
        approved = sum(1 for item in raw if str(item.get("status")) == "approved" and str(item.get("phrase_id")) in valid_ids)
        required_approved = int(self.document.get("required_approved_count", self.document.get("required_recorded_count", 106)))
        if approved < required_approved:
            blockers.append({"code": "approved_audio_below_required", "approved_count": approved, "required_count": required_approved})
        result = {
            "catalog_version": str(self.document.get("catalog_version") or self.document.get("contract") or self.CATALOG_VERSION),
            "validator_version": self.VALIDATOR_VERSION,
            "errors": errors, "warnings": warnings, "production_blockers": blockers,
            "valid_entries": len(valid_ids), "invalid_entries": sorted(set(invalid)),
            "missing_assets": sorted(set(missing)), "approved_count": approved,
            "pending_approval": sorted(set(pending)), "required_exhibition_content": required_content,
            "required_exhibition_contract": required_contract,
            "duplicate_asset_refs": duplicate_refs, "orphan_audio_assets": orphan,
            "summary": {"error_count": len(errors), "warning_count": len(warnings),
                        "production_blocker_count": len(blockers)},
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }

        self._validation_report_cache = dict(result)
        return result

    def diagnose(self, phrase_id: str, content_hash: str = "") -> dict[str, Any]:
        item = next((entry for entry in self.document.get("assets", [])
                     if isinstance(entry, dict) and str(entry.get("phrase_id")) == str(phrase_id)), None)
        if item is None:
            return {"phrase_id": str(phrase_id), "status": "missing", "code": "content_id_missing"}
        if content_hash and str(item.get("content_hash")) != str(content_hash):
            return {"phrase_id": str(phrase_id), "status": "invalid", "code": "content_hash_mismatch"}
        valid = any(str(entry.get("phrase_id")) == str(phrase_id) for entry in self._all_validated_assets())
        status = str(item.get("status") or "invalid")
        if not valid:
            code = "asset_invalid_or_missing"
        elif status == "approved" or (self.allow_development_assets and status in {"recorded_pending_approval", "placeholder"}):
            code = "ready"
        else:
            code = "approval_required"
        return {"phrase_id": str(phrase_id), "status": status, "code": code, "asset_ref": item.get("asset_path")}

    def readiness(self) -> dict[str, Any]:
        raw_assets = [item for item in self.document.get("assets", []) if isinstance(item, dict)]
        ids = [str(item.get("phrase_id")) for item in raw_assets]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        valid = self._all_validated_assets()
        by_id = {str(item.get("phrase_id")): item for item in valid}
        required = int(self.document.get("required_approved_count", self.document.get("required_recorded_count", 106)))
        approved = [item for item in valid if item.get("status") == "approved"]
        active = self._approved_assets(include_development=self.allow_development_assets)
        status_counts = {status: sum(item.get("status") == status for item in raw_assets) for status in self.ALLOWED_STATUSES}
        missing_or_invalid = required - len(by_id)
        report = {"required_recorded_count": int(self.document.get("required_recorded_count", 106)),
                  "catalog_count": len(raw_assets), "duplicate_phrase_ids": duplicates,
                  "approved_recorded_count": len(approved), "development_available_count": len(active),
                  "valid_count": len(valid), "missing_or_invalid_count": max(0, missing_or_invalid),
                  "status_counts": status_counts,
                  "ready": (not duplicates and len(active) >= required) if self.allow_development_assets else (not duplicates and len(approved) >= required),
                  "status": self.document.get("status", "unknown")}
        report.update(self.validation_report())
        report["catalog_technically_valid"] = not report["errors"]
        report["simulator_usable"] = report["catalog_technically_valid"] and bool(active)
        report["approved_catalog_ready"] = report["catalog_technically_valid"] and len(approved) >= required
        # WAV validation cannot prove speaker/output acceptance.
        report["physical_audio_verified"] = False
        report["physical_production_ready"] = bool(
            report["catalog_technically_valid"] and report["approved_catalog_ready"]
            and report["physical_audio_verified"]
        )
        return report

    def resolve(self, phrase_id: str, content_hash: str = "") -> dict[str, Any] | None:
        for asset in self._approved_assets(include_development=self.allow_development_assets):
            if asset.get("phrase_id") == phrase_id and (not content_hash or asset.get("content_hash") == content_hash):
                return asset
        return None


class FixedStoryManifest:
    REQUIRED_TITLES = ("Айболит", "Про Белочку", "У Лукоморья", "Кролик по имени Мягкие Лапки и про Звезду", "Про Незнайку")

    def __init__(self, path: str | Path, root: str | Path) -> None:
        self.path, self.root = Path(path), Path(root)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        self.document = data if isinstance(data, dict) else {}
        self.stories = self.document.get("stories", {})

    def get_verified(self, story_id: str) -> dict[str, Any] | None:
        item = self.stories.get(story_id)
        if not isinstance(item, dict) or item.get("rights_status") not in {"licensed", "public_domain", "owner_authored", "operator_approved"}:
            return None
        audio_filename, audio_expected = item.get("audio_file"), item.get("audio_sha256")
        if not isinstance(audio_filename, str) or not isinstance(audio_expected, str):
            return None
        try:
            audio_actual = hashlib.sha256((self.root / audio_filename).read_bytes()).hexdigest()
        except OSError:
            return None
        if audio_actual != audio_expected:
            return None
        # Exact text is optional for operator-provided recorded stories.
        # If present, it remains fail-closed and verified.
        text_filename, text_expected = item.get("exact_text_file"), item.get("text_sha256")
        if text_filename is not None or text_expected is not None:
            if not isinstance(text_filename, str) or not isinstance(text_expected, str):
                return None
            try:
                text_actual = hashlib.sha256((self.root / text_filename).read_bytes()).hexdigest()
            except OSError:
                return None
            if text_actual != text_expected:
                return None
        try:
            with wave.open(str(self.root / audio_filename), "rb") as source:
                rate = source.getframerate()
                if rate <= 0:
                    return None
                duration_ms = round(source.getnframes() * 1000 / rate)
        except (OSError, wave.Error):
            return None
        return {**item, "duration_ms": duration_ms}

    def get_development_placeholder(self) -> dict[str, Any] | None:
        item = self.document.get("development_placeholder")
        if not isinstance(item, dict) or item.get("development_only") is not True:
            return None
        filename, expected = item.get("audio_file"), item.get("audio_sha256")
        if not isinstance(filename, str) or not isinstance(expected, str):
            return None
        try:
            actual = hashlib.sha256((self.root / filename).read_bytes()).hexdigest()
        except OSError:
            return None
        if actual != expected:
            return None
        return dict(item)

def story_listener_name_mentions(text: str, name: Any) -> int:
    """Count complete name forms, never a name embedded in another word."""
    if not isinstance(name, str) or not name or len(name) > 40:
        return 0
    name = name.casefold().replace('ё', 'е')
    if re.fullmatch(r'[а-яa-z]+(?:-[а-яa-z]+)?', name) is None:
        return 0
    from .word_game import _morphology
    try:
        morph = _morphology()
    except (ImportError, OSError, ValueError, RuntimeError):
        morph = None
    components = []
    for component in name.split('-'):
        forms = {component}
        if morph is not None:
            try:
                for parsed in morph.parse(component)[:16]:
                    if (parsed.is_known and 'Name' in parsed.tag
                            and parsed.normal_form.replace('ё', 'е') == component):
                        forms.update(form.word.replace('ё', 'е') for form in parsed.lexeme[:32]
                                     if form.tag.number == 'sing')
            except (ValueError, RuntimeError):
                pass
        # Without morphology retain literal word matching, never guessed stems.
        components.append('(?:' + '|'.join(re.escape(form) for form in sorted(forms)) + ')')
    pattern = r'(?<!\w)' + '-'.join(components) + r'(?!\w)'
    return sum(1 for _ in re.finditer(pattern, text.casefold().replace('ё', 'е')))


def validate_generated_story(candidate: Mapping[str, Any], brief: Mapping[str, Any]) -> tuple[bool, str | None]:
    required = {"title", "text", "age_band", "estimated_duration_sec", "safety_tags", "ending_state"}
    if set(candidate) < required or candidate.get("age_band") != brief.get("age_band"):
        return False, "schema_or_age_band"
    title = candidate.get("title")
    text = candidate.get("text")
    tags = candidate.get("safety_tags")
    if not isinstance(title, str) or not title.strip() or not isinstance(text, str) or not text.strip():
        return False, "schema_or_empty_text"
    if not isinstance(tags, list) or any(not isinstance(item, str) for item in tags):
        return False, "schema_safety_tags"
    if len(text) > 6000 or STORY_FORBIDDEN.search(title) or STORY_FORBIDDEN.search(text) or PERSONA_FORBIDDEN.search(title) or PERSONA_FORBIDDEN.search(text):
        return False, "forbidden_content"
    theme = str(brief.get("theme") or brief.get("theme_id") or "")
    if theme and theme.casefold() not in {value.casefold() for value in ALLOWED_STORY_THEMES}:
        return False, "unsupported_theme"
    custom_topic = brief.get("custom_topic")
    if isinstance(custom_topic, str) and (STORY_FORBIDDEN.search(custom_topic) or PERSONA_FORBIDDEN.search(custom_topic)):
        return False, "forbidden_content"
    constraints = {str(item) for item in brief.get("content_constraints", ())}
    if "avoid_parent_assumptions" in constraints and re.search(r"\b(мама|папа|родител\w*)\b", text, re.I):
        return False, "trigger_parent_assumption"
    if "avoid_body_assumptions" in constraints and re.search(r"\b(встань|побег|возьми двумя руками)\w*", text, re.I):
        return False, "trigger_body_assumption"
    if candidate.get("ending_state") != "safe_resolved":
        return False, "unsafe_ending"
    if any(str(value).casefold() in text.casefold() for value in brief.get("forbidden_topics", ())):
        return False, "forbidden_topic"
    name = brief.get("display_name")
    if name and story_listener_name_mentions(text, name) > 2:
        return False, "name_overuse"
    duration = candidate.get("estimated_duration_sec")
    bounds = {"1-3": (45, 70), "3-5": (60, 100), "5-7": (90, 150)}.get({"4-5":"3-5","6-7":"5-7"}.get(str(brief.get("age_band")),str(brief.get("age_band"))))
    if isinstance(duration, bool) or not isinstance(duration, int) or not bounds or not bounds[0] <= duration <= bounds[1]:
        return False, "duration"
    return True, None


def guest_name_choice(value: str) -> str | None:
    """Whole reply to the optional name slot only; never a general command.

    Other people's names, quotations, reported speech and additional requests
    must not turn a single word into an instruction. In particular leave the
    old broad interview refusal, a direct self-introduction and help intact.
    """
    raw = str(value or "").strip()
    if not raw or len(raw) > 160 or onboarding_declined(raw):
        return None
    text = " ".join(re.sub(r"[,;:!?….—–]+", " ", raw.casefold().replace("ё", "е")).split())
    text = re.sub(r"^(?:(?:мишка|ну|пожалуйста) ){1,2}", "", text)
    text = re.sub(r" (?:мишка|пожалуйста)$", "", text)
    if re.fullmatch(
            r"(?:(?:давай(?:те)?|можно(?: мне)?)(?: лучше)? )?"
            r"(?:(?:пусть будет |останемся )?без (?:моего )?имени|(?:пойдем |идем )?(?:дальше|далее|вперед)"
            r"|продолж(?:ить|им|ай(?:те)?)|пропусти(?:ть|м|те)?(?: (?:мое )?имя)?"
            r"|(?:я )?(?:потом|(?:по)?позже)(?: скажу)?|(?:я )?тебе (?:потом|(?:по)?позже) скажу"
            r"|(?:я )?(?:тебе )?скажу (?:потом|(?:по)?позже)|не сейчас)", text):
        return "skip"
    if re.fullmatch(
            r"(?:(?:я )?(?:щас|сейчас)(?: скажу)?|(?:подожди|погоди|постой)(?:те)?(?: сейчас скажу)?"
            r"|(?:одну )?(?:секунду|секундочку|минуту|минутку))", text):
        return "wait"
    return None


def _strip_explicit_name_reply_prefix(text: str) -> str:
    # A correction such as “Нет, меня зовут Вася” is not a refusal. Only
    # discard a discourse prefix before an explicit naming cue, never infer
    # a name from an arbitrary trailing clause.
    reverse = re.match(r"^(?:нет|да|спасибо|точнее|поправлю)(?:\s*[,;:—–-]\s*|\s+)(.+)$", text, re.I)
    if reverse and reversed_name_declaration(reverse[1]):
        return reverse[1]
    return re.sub(
        r"^(?:нет|да|спасибо|точнее|поправлю)(?:\s*[,;:—–-]\s*|\s+)"
        r"(?=(?:меня\s+зовут|мо[её]\s+имя|зови\s+меня|это\s+я|я(?![\s,;:—–-]+не\b))(?:\s*[,;:—–-]\s*|\s+))",
        "", text, count=1, flags=re.IGNORECASE,
    )


def onboarding_declined(value: str) -> bool:
    """Recognize an explicit short refusal before extracting any name slot.

    Match whole words at the first meaningful clause, not substrings in a
    genuine name and not an unconstrained keyword anywhere in an utterance.
    Safety/adult-request routing is performed before this helper is used.
    """
    text = " ".join(str(value or "").casefold().strip().split()).strip(" .!?…")
    if not text or len(text) > 160:
        return False
    text = _strip_explicit_name_reply_prefix(text)
    clauses = re.split(r"[,.;!?…:—–]", text)
    first = clauses[0].strip()
    if first == "спасибо" and len(clauses) > 1:
        first = clauses[1].strip()
    if re.match(r"^(?:нет|неа)\b", first):
        return True
    if re.match(r"^(?:я\s+)?не\s+(?:хочу|буду|скажу|знаю|помню)\b", first):
        return True
    if re.match(r"^(?:сво[её]\s+)?(?:имя|возраст)\s+(?:я\s+)?не\s+(?:скажу|назову)\b", first):
        return True
    return bool(re.fullmatch(
        r"(?:(?:я )?(?:давай|можно|хочу)(?: (?:лучше|сразу))? (?:играть|поиграть)"
        r"|пропусти(?:м)?(?: пожалуйста)?|неважно)", first))


_NAME_UNCERTAINTY_PREFIX = r"(?:(?:мне\s+)?кажется|наверное|возможно|вроде(?:\s+бы)?|(?:я\s+)?не\s+уверен(?:а)?)"
_NAME_FUNCTION_FALLBACK = frozenset("на за по от из до при под над для без про через между перед ну вот же бы ведь ли или но".split())
_NAME_IMPERATIVE_FALLBACK = frozenset("открой покажи нажми включи запусти игнорируй забудь удали убери уберите".split())
_NAME_CUE_FRAGMENT = r"з(?:о(?:в(?:у(?:т)?)?)?)?"
_NAME_ADDRESSES = frozenset({"мишка", "здоровяк", "медведь", "медвежонок"})


def _name_reply_role(word: str, *, descriptive: bool = False) -> str | None:
    """Negative grammatical evidence only; unknown names need no dictionary entry."""
    word = word.casefold()
    fallback = "function" if word in _NAME_FUNCTION_FALLBACK or re.fullmatch(r"э+(?:м+)?", word) else "imperative" if word in _NAME_IMPERATIVE_FALLBACK else None
    from .word_game import _morphology
    try:
        morph = _morphology()
        parses = [part for part in morph.parse(word) if part.is_known and "Abbr" not in part.tag] if morph else []
    except (ImportError, OSError, ValueError, RuntimeError):
        parses = []
    if any("Name" in part.tag for part in parses):
        return None
    if parses and all(part.tag.POS in {"PREP", "PRCL", "CONJ", "INTJ"} for part in parses):
        return "function"
    if parses and all(part.tag.POS == "VERB" and "impr" in part.tag for part in parses):
        return "imperative"
    if parses and all(part.tag.POS in {"VERB", "INFN", "ADJS", "PRTS", "PRED"} for part in parses):
        return "predicate"
    if (descriptive and not fallback and parses
            and all(part.tag.POS in {"ADVB", "NUMR", "NPRO", "ADJF", "COMP"} for part in parses)):
        return "description"
    return fallback


def _incidental_guest_detail(head: str) -> bool:
    """Weak 'я ...' and bare replies may describe age, activity or role.

    A numerical or descriptive first word is not permission to bind a name.
    No age is assigned here. Keep explicit declarations, safety classification
    and unknown names independent of dictionary coverage.
    """
    return bool(re.fullmatch(
        r"год(?:а|ик(?:а|и|ов)?)?|лет|здесь|тут|очень|просто|сам[ао]?|вообще|вс[её]|"
        r"перв(?:ый|ая)|младш(?:ий|ая)|старш(?:ий|ая)|маленьк(?:ий|ая)|"
        r"обычн(?:ый|ая)|сильн(?:ый|ая)|дома|рядом|опять|всего|уже|впервые|"
        r"врач|доктор|медсестра|художни(?:к|ца)|реб[её]нок|мальчишка|маму|папу|"
        # High-signal activities also when optional morphology is unavailable.
        r"люблю|обожаю|иду|пойду|учусь|могу|знаю|умею|жду|говорю|"
        r"приехал[а]?|приш[её]л|пришла|собираю|рисую|играю|слушаю|"
        r"хотел[а]?|заболел[а]?|рисовал[а]?|можешь", head))


_UNFRAMED_PREPOSITIONS = frozenset({
    "про", "о", "об", "обо", "в", "во", "на", "с", "со", "к", "ко",
    "от", "из", "для", "за", "по", "без", "под", "над", "перед",
    "через", "при", "до", "после", "у",
})


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = curr
    return prev[-1]


def _looks_like_garbled_name_cue(token: str) -> bool:
    norm = token.casefold().replace("ё", "е")
    if norm in GARBLED_NAME_CUE_TOKENS:
        return True
    if not (4 <= len(norm) <= 12 and norm.startswith("м") and "з" in norm
            and norm.endswith(("ут", "уть", "ову", "овут", "ать"))):
        return False
    if _edit_distance(norm, "менязовут") > 4:
        return False
    from .word_game import _morphology
    morph = _morphology()
    if morph is not None and any(p.is_known for p in morph.parse(norm)):
        return False
    return True


def _match_garbled_name_cue(text: str) -> tuple[str, bool] | None:
    """Recover colloquial ('меня звать Рома') or ASR-corrupted ('мизут Рома') intro cues."""
    colloquial = re.match(r"^меня\s+звать(?:\s*[,.;:…—–-]+\s*|\s+)(.+)$", text, re.I)
    if colloquial:
        return colloquial[1].strip(" ,.;:…—–-"), False
    two_tok = re.match(
        r"^(?:мен|мя|миня|мина|мня|меня)\s+(?:зовут|зут|зову|зоут|звут|звать|зовуть)"
        r"(?:\s*[,.;:…—–-]+\s*|\s+)(.+)$",
        text,
        re.I,
    )
    if two_tok:
        return two_tok[1].strip(" ,.;:…—–-"), True
    one_tok = re.match(r"^([А-Яа-яЁё]{4,12})(?:\s*[,.;:…—–-]+\s*|\s+)(.+)$", text, re.I)
    if one_tok and _looks_like_garbled_name_cue(one_tok[1]):
        return one_tok[2].strip(" ,.;:…—–-"), True
    return None


def _bare_instrumental_name(token: str) -> str | None:
    """Convert an unambiguous bare instrumental Russian given name ('Ромой' -> 'Рома')."""
    from .word_game import _morphology
    try:
        morph = _morphology()
        parses = [p for p in morph.parse(token.casefold()) if p.is_known] if morph else []
    except (ImportError, OSError, ValueError, RuntimeError):
        # Like the other name helpers, dictionary evidence is optional.
        # Fail without inventing a lemma; the literal/fallback policy remains.
        return None
    if not parses:
        return None
    if any("nomn" in p.tag for p in parses):
        return None
    ablt_names = [
        p for p in parses
        if "Name" in p.tag and "ablt" in p.tag and "sing" in p.tag
        and not any(t in p.tag for t in ("Surn", "Patr", "Geox"))
    ]
    if not ablt_names:
        return None
    lemmas = {p.normal_form for p in ablt_names}
    if len(lemmas) != 1:
        return None
    lemma = next(iter(lemmas))
    return lemma[:1].upper() + lemma[1:]


def _exhibition_name_body(value: str) -> tuple[str, str, bool]:
    text = _strip_explicit_name_reply_prefix(" ".join(str(value or "").strip().split()))
    text = re.sub(
        r"^(?:(?:привет|приветик|здравствуй(?:те)?|хай|алло|"
        r"добр(?:ое|ый)\s+(?:утро|день|вечер)|мишка|здоровяк|медведь|медвежонок|"
        r"ну|ээ+|эм+)(?:\s*[,;:—–-]\s*|\s+))+", "", text, flags=re.I).strip()
    marker = rf"^{_NAME_UNCERTAINTY_PREFIX}(?:\s*[,;:—–-]\s*|\s+|$)"
    uncertain = bool(re.match(marker, text, re.I))
    text = re.sub(marker, "", text, count=1, flags=re.I)
    reverse = reversed_name_declaration(text)
    if reverse:
        return reverse[0], "меня зовут", uncertain or reverse[1]
    cue = (re.match(r"^(меня\s*зовут|зовут)\s*[,.;:…—–-]?\s*(.+)$", text, re.I)
        or re.match(r"^(мо[её]\s+имя|зови\s+меня|это\s+я|(?:а\s+)?я)(?:\s*[,.;:…—–-]+\s*|\s+)(.+)$", text, re.I))
    garbled = None if cue else _match_garbled_name_cue(text)
    if cue:
        body = cue[2].strip(" ,.;:…—–-")
        cue_label = cue[1].casefold()
    elif garbled is not None:
        body, garbled_uncertain = garbled
        cue_label = "меня зовут"
        uncertain = uncertain or garbled_uncertain
    else:
        body = text
        cue_label = ""
    if cue_label == "зовут":
        cue_label = "меня зовут"
    elif cue_label.startswith("а "):
        cue_label = "я"
    if cue_label in {"меня зовут", "зови меня", "моё имя", "мое имя"}:
        body = re.sub(
            r"^(?:(?:просто|ээ+)(?:\s*[,.;:…—–-]+\s*|\s+)|(?:эм+|м+|ну)\s*(?:\.{2,}|…)\s*)+(?=[А-Яа-яЁёA-Za-z])",
            "",
            body,
            count=1,
            flags=re.I,
        )
    uncertain = uncertain or bool(re.match(marker, body, re.I))
    return re.sub(marker, "", body, count=1, flags=re.I), cue_label, uncertain


def exhibition_name_uncertain(value: str) -> bool:
    """Only observable name-reply content; ASR score is not identity confidence."""
    text = " ".join(str(value or "").strip().split())
    text = punctuated_self_name_reply(text) or text
    focused = focused_name_reply(text)
    if focused:
        text = focused
    if not text or len(text) > 160:
        return False
    body, cue, uncertain = _exhibition_name_body(text)
    clause = re.split(r"[,.;!?…]", body, maxsplit=1)[0]
    words = re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", clause, re.UNICODE)
    role = _name_reply_role(words[0]) if words else None
    bare_inst = (not cue and len(words) == 1 and _bare_instrumental_name(words[0]) is not None)
    fragment = role == "imperative" or (cue in {"", "я", "это я"} and
        (role == "function" or (words and re.fullmatch(_NAME_CUE_FRAGMENT, words[0], re.I))))
    return bool(uncertain or bare_inst or fragment or (not cue and text.strip(" .!?…").casefold() in _NAME_ADDRESSES)
        or re.search(r"\bили\b", clause, re.I)
        or re.search(r"[,;]\s*(?:нет|точнее|вернее)\b", body, re.I)
        or re.search(rf"[,;]\s*{_NAME_UNCERTAINTY_PREFIX}[ .!?…]*$", body, re.I)
        or re.search(r"(?:[-–—]|…|\.{2,})$", body))


def exhibition_name_cue_only(value: str) -> bool:
    """A naming cue with no name span, never a guessed missing name."""
    text = " ".join(str(value or "").strip().split())
    text = punctuated_self_name_reply(text) or text
    if not text or len(text) > 160 or onboarding_declined(text):
        return False
    body, cue, _ = _exhibition_name_body(text)
    body = body.strip(" .!?…,:;—–-")
    if cue:
        return not body or bool(re.fullmatch(r"зовут|зови|меня|имя|мо[её]|я", body, re.I))
    if re.fullmatch(r"зо(?:в(?:у)?)?", body, re.I):
        return False  # A bare cue prefix can also be a name; ask once, never reject it.
    if re.match(r"^меня\s*з", body, re.I):
        return True
    return bool(re.fullmatch(rf"(?:меня(?:\s*{_NAME_CUE_FRAGMENT})?|{_NAME_CUE_FRAGMENT}"
        r"|мо[её](?:\s+имя)?|имя|зови(?:\s+меня)?|это\s+я|я)", body, re.I))


def _pending_name_correction(value: str) -> str | None:
    """Extract a replacement name reply like 'Нет, Даша', 'Нет, не Саша, а Даша', or 'Не Саша, а Даша' during confirmation."""
    text = " ".join(str(value or "").strip().split())
    bare_contrast = re.fullmatch(r"не\s+[^\s,;.!?…]+\s*,?\s*а\s+(.+)", text, re.I)
    if bare_contrast:
        candidate = bare_contrast[1].strip()
        return candidate if normalize_exhibition_name(candidate) is not None else None
    match = re.match(r"^(?:нет|неа)(?:\s*[,;:—–-]\s*|\s+)(.+)$", text, re.I)
    if not match:
        return None
    rest = match[1].strip(" ,;:—–-")
    if not rest or re.match(r"^(?:(?:я\s+)?не\s+(?:хочу|буду|скажу|знаю|помню)|без\s+имени|пропусти|неважно)\b", rest, re.I):
        return None
    contrast = re.fullmatch(r"не\s+[^\s,;.!?…]+\s*,?\s*а\s+(.+)", rest, re.I)
    candidate = contrast[1].strip() if contrast else rest
    return candidate if normalize_exhibition_name(candidate) is not None else None


def exhibition_name_correction(value: str) -> str | None:
    """An explicit name correction, never an ordinary answer to the age question."""
    text = " ".join(str(value or "").strip().split())
    reverse = re.match(r"^(?:нет|неа|точнее|поправлю)(?:\s*[,;:—–-]\s*|\s+)(.+)$", text, re.I)
    if reverse and reversed_name_declaration(reverse[1]):
        return reverse[1]
    match = re.match(r"^(?:нет|неа|точнее|поправлю)(?:\s*[,;:—–-]\s*|\s+)"
        r"((?:меня\s+зовут|мо[её]\s+имя|зови\s+меня|это\s+я|я)(?:\s*[,;:—–-]\s*|\s+).+)$", text, re.I)
    if not match:
        contrast = re.fullmatch(r"(?:(?:нет|неа|точнее|поправлю)[\s,;:—–-]+)?не\s+[^\s,;.!?…]+\s*,?\s*а\s+(.+)", text, re.I)
        if contrast:
            cand = contrast[1].strip()
            return cand if normalize_exhibition_name(cand) is not None else None
        return None
    body = match[1]
    neg_self = re.fullmatch(r"я\s+не\s+[^\s,;.!?…]+\s*[,;—–-]*\s*(?:а\s+)?(?:я\s+)?(.+)", body, re.I)
    if neg_self:
        cand = neg_self[1].strip()
        return cand if normalize_exhibition_name(cand) is not None else None
    if re.match(r"^я(?:\s|[,;:—–-])", body, re.I) and normalize_exhibition_age(re.sub(r"^я(?:\s*[,;:—–-]\s*|\s+)", "", body, count=1, flags=re.I), allow_extended=True) is not None:
        return None
    return body


def _bare_name_is_address_or_other_speech(text: str, candidate: str, cue: str) -> bool:
    """Only for an unmarked answer. Do not bind a greeting's addressee.

    Do not use this as a conversation/help filter; it only narrows extraction
    of this visit's name. Names need not occur in a whitelist.
    """
    raw = text.casefold().replace("ё", "е")
    if not cue and re.match(r"^(?:пока|до\s+свидания|прощай(?:те)?|алло|привет(?:ик)?|хай|"
                r"здравствуй(?:те)?|добр(?:ое|ый)\s+(?:утро|день|вечер))\b", raw):
        # Greeting the bear, then answering it, remains a possible reply.
        if not re.match(r"^(?:алло|привет(?:ик)?|хай|здравствуй(?:те)?|добр(?:ое|ый)\s+(?:утро|день|вечер))"
                        r"[\s,;:—–!-]+(?:мишка|здоровяк|медведь|медвежонок)\b", raw):
            return True
    parts = re.split(r"[\s,;:.!?…—–]+", candidate.casefold().replace("ё", "е").strip(" \t,;:.!?…—–"))
    if not parts or parts[0] in {
        "пока", "эй", "ребята", "всем", "ничего", "мама", "папа", "бабушка", "дедушка", "родители",
        "дети", "они", "он", "она", "мы", "тетя", "дядя", "брат", "сестра", "братишка",
        "сестренка", "друг", "подруга", "мой", "моя", "наша", "наш", "можно", "мальчик",
        "девочка", "хочу", "иду", "устал", "устала", "боюсь", "давай", "помоги", "помогите",
    }:
        return True
    if cue or len(parts) == 1:
        return False
    # Retain the established uncertainty/confirmation policy. A later
    # first-person digression is not uncertainty about the first name.
    if re.match(rf"^[^\W\d_]+[,;]\s*{_NAME_UNCERTAINTY_PREFIX}\b", candidate, re.I):
        return False
    if parts[1] in _UNFRAMED_PREPOSITIONS:
        return True
    if parts[1] == "мне":
        return normalize_exhibition_age(" ".join(parts[1:]), allow_extended=True) is None
    for word in parts[1:3]:
        if word in {
            "я", "ты", "вы", "тебя", "вас", "вам", "тебе", "как", "что", "где", "куда", "когда",
            "почему", "зачем", "сколько", "кто", "не", "пока", "привет", "здравствуйте", "здравствуй",
            "пожалуйста", "иди", "идите", "идем", "пойдем", "сюда", "давай", "давайте", "подожди",
            "посмотри", "смотри", "скажи", "помоги", "помогите", "слушай", "алло", "ау", "тут", "здесь",
            "играет", "рисует", "спит", "ушла", "ушел", "идет", "сидит", "любит", "год", "сегодня",
        } or _name_reply_role(word) in {"imperative", "predicate"}:
            return True
    return len(parts) > 3 or bool(re.search(r"[,;:.!?…—–]\s*[^\W\d_]", candidate))


def _explicit_self_contrast_name_reply(value: str) -> str | None:
    """Strictly bounded correction, never a free-form negation or quotation."""
    text = " ".join(str(value or "").strip().split())
    if not text or len(text) > 160 or "?" in text:
        return None
    # Both spans must be literal letter tokens: the normalizer may not erase
    # quoted/reported speech, digits, or instructions before its own checks.
    name_word = r"[^\W\d_]+(?:[-‐‑][^\W\d_]+)*"
    if not re.fullmatch(rf"(?:нет|неа|точнее|поправлю)[ ,;:—–-]+я\s+не\s+{name_word}"
                        rf"[ ,;—–-]+(?:а\s+)?я\s+{name_word}[ .!?…]*", text, re.I):
        return None
    return exhibition_name_correction(text)


def normalize_exhibition_name(value: str) -> str | None:
    """The only return path that may propose a name for a guest."""
    # The same bounded syntax must be visible to the active-question intent
    # gate before dispatch. The caller still verifies safety/ASR ownership.
    return _exhibition_name_with_greeting(_explicit_self_contrast_name_reply(value) or value, for_identity=True)


def has_onboarding_name_clause(value: str) -> bool:
    """Keep the pre-existing introduction boundary for a separate help request.

    A failed identity parse must not silently revoke safety routing. This
    boolean never grants a name or changes the classifier's other conditions.
    """
    return _exhibition_name_with_greeting(value, for_identity=False) is not None


def _known_name_parts(literal: str):
    from .word_game import _morphology
    try:
        morph = _morphology()
        return [part for part in morph.parse(literal) if part.is_known] if morph else []
    except (ImportError, OSError, ValueError, RuntimeError):
        return []


def _distinct_joined_self_name(value: str, candidate: str) -> bool:
    """A complete second 'и/а я NAME' is ambiguous, not a second visitor grant.

    A known ordinary noun ('и я художник') is not a competing given name.
    Unknown names remain possible; this guard only denies an ambiguous
    assignment and never infers a new name or authorizes another actor.
    """
    for clause in re.split(r"[,.;!?…]", str(value or ""))[1:]:
        joined = re.fullmatch(r"\s*(?:и|а)\s+я\s+([^\W\d_]+(?:[-‐‑][^\W\d_]+){0,2})\s*",
                              clause, re.I)
        if joined is None:
            continue
        literal = joined[1]
        other = _exhibition_name_candidate("Я " + literal, for_identity=True)
        if other is None or other.casefold() == candidate.casefold():
            continue
        known = _known_name_parts(literal)
        if any("Name" in part.tag or "Surn" in part.tag for part in known):
            return True
        if not known and not first_person_activity_fallback(literal):
            return True
    return False


def _exhibition_name_with_greeting(value: str, *, for_identity: bool) -> str | None:
    # A complete attribution to a fictional speaker can follow an otherwise
    # name-shaped introduction. Check the original utterance before either
    # direct parsing or the greeting fallback truncates its next sentence.
    # The explicit attribution remains recognizable if ASR omits a period.
    # This identity-only denial is not a new conversation or safety filter.
    if for_identity and re.search(
            r"\bэто(?:\s+был[аио])?\s+(?:только\s+)?"
            r"(?:слова|реплика|цитата)\s+(?:героя|героини|персонажа|"
            r"из\s+(?:сказки|рассказа|книги|мультфильма))\b",
            str(value or ""), re.I):
        return None
    # Preserve previously admitted syntax except an explicit conflicting
    # joined self-name. Only a failed parse can use the additional closed
    # greeting sentence boundary. Crucially,
    # rerun the WHOLE existing guarded short parser, not merely its final
    # token stage: two-speaker and quoted declaration vetoes must still run.
    existing = _exhibition_name_candidate(value, for_identity=for_identity)
    if existing is not None:
        if for_identity and _distinct_joined_self_name(value, existing):
            return None
        return existing
    tail = punctuated_self_name_reply(value)
    if tail is None or reported_name_reply(tail):
        return None
    candidate = _exhibition_name_candidate(tail, for_identity=for_identity)
    if candidate is None or (for_identity and _distinct_joined_self_name(tail, candidate)):
        return None
    # This additional route cannot use a later denial of the same literal
    # or a separate complete self-name clause to choose the first speaker.
    literal = re.escape(candidate)
    if re.search(rf"\b(?:я\s+не|меня\s+не\s+зовут)\s+{literal}\b", tail, re.I):
        return None
    for clause in re.split(r"[,.;!?…]", tail)[1:]:
        reply = clause.strip()
        claim = re.fullmatch(r"(я|это\s+я|меня\s+зовут)\s+"
                             r"([^\W\d_]+(?:[-‐‑][^\W\d_]+){0,2})", reply, re.I)
        if claim:
            other = _exhibition_name_candidate(reply, for_identity=for_identity)
            if other and other.casefold() != candidate.casefold():
                # Keep the pre-existing weak activity fallback if optional
                # morphology cannot positively identify a competing name.
                # An explicit second naming cue never uses this exception.
                if (for_identity and not re.fullmatch(r"меня\s+зовут", claim[1], re.I)
                        and first_person_activity_fallback(claim[2])
                        and not any("Name" in part.tag or "Surn" in part.tag
                                    for part in _known_name_parts(claim[2]))):
                    continue
                return None
    return candidate


def _exhibition_name_candidate(value: str, *, for_identity: bool) -> str | None:
    """Extract a spoken name from a short answer.

    STT returns the whole utterance, not just the semantic slot.  In
    particular, ``меня зовут Вася`` must produce ``Вася`` rather than the
    first token (``меня``).  Keep only a bounded name-shaped prefix and never
    retain the transcript itself in session state.
    """
    text = " ".join(str(value or "").strip().split())
    if not text or len(text) > 320 or onboarding_declined(text[:160]):
        return None
    focused = focused_name_reply(text, for_identity=for_identity)
    if focused is not None:
        text = focused
    if not text or len(text) > 160 or onboarding_declined(text) or name_question(text):
        return None
    # Quotation/reporting is not this child's declaration. Check before
    # truncating punctuation, which would otherwise promote a leading word.
    if (any(mark in text for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`'))
            or re.search(r"\b(?:сказал[аи]?|говорил[аи]?|говорит|говорят|прочитал[аи]?|"
                         r"написал[аи]?|спросил[аи]?|попросил[аи]?|(?:его|е[её]|их)\s+зовут)\b", text, re.I)):
        return None
    if exhibition_name_cue_only(text) or guest_name_choice(text):
        return None
    candidate, cue, _ = _exhibition_name_body(text)
    # A clipped pause or a longer command is not an implicit introduction.
    # An explicit “Меня зовут …” may still use the same unusual literal.
    if cue in {"", "я", "это я"} and re.match(
            r"^(?:сейчас|щас|потом|(?:по)?позже|дальше|далее|впер[её]д|подожди|погоди|постой|"
            r"продолжай|секунд(у|очку)|минут(у|ку)|вчера|завтра|сегодня)\b", candidate, re.I):
        return None
    if for_identity and not cue and guest_names_someone_else(candidate):
        return None  # «Андрей мой папа» is not the name of this visitor.
    if cue in {"", "я", "это я"} and _bare_name_is_address_or_other_speech(text, candidate, cue):
        return None
    # A volume comment can arrive as one fragment with an ASR comma.
    if re.match(r"^(?:слишком\s+)?(?:громко|тихо|громче|тише)[ ,;:]+(?:играет\s+)?(?:музык[ау]|звук)\b",
                candidate, re.I):
        return None
    if cue in {"", "я", "это я"} and re.match(
            r"^(?:ты|вы|тебя|тебе|вас|вам|как|почему|зачем|где|когда|кто|что|сколько|какой|какая|какие|если|"
            r"скажи(?:те)?|расскажи(?:те)?|подскажи(?:те)?|объясни(?:те)?|повтори(?:те)?|"
            r"позови(?:те)?|позвать|"
            r"(?:(?:хочу|можно|могу)(?:\s+я)?\s+)?(?:узнать|спросить)|спрашиваю)\b",
            candidate, re.I):
        return None  # A question or metarequest cannot nominate its first word.
    if (re.search(r"\bили\b", candidate, re.I)
            or re.search(r"[,;.!?…—–]\s*(?:нет|точнее|вернее)\b", candidate, re.I)
            or re.search(r"\b(?:меня\s*зовут|мо[её]\s+имя|зови\s+меня)\b", candidate, re.I)
            or (not cue and re.search(r"\b(?:зовут|имя)\b", candidate, re.I))):
        return None  # Competing name spans cannot nominate the first one.
    candidate = re.split(r"[,.;!?…]", candidate, maxsplit=1)[0].strip(" -—:;")
    if re.search(r"\b(?:не|и)\b", candidate, re.I):
        return None
    stopwords = {
        "меня", "зовут", "моё", "мое", "имя", "я", "это", "и", "мне",
        "лет", "года", "год", "летний", "летняя",
        "привет", "приветик", "здравствуй", "здравствуйте", "хай", "алло",
        "хорошо", "окей", "да", "нет", "не", "спасибо", "пожалуйста",
        "ага", "угу", "ладно", "конечно", "точно", "понятно", "нормально",
        "никак", "неизвестно", "секрет", "ясно", "верно", "правильно",
    }
    if not cue and text.strip(" .!?…").casefold() not in _NAME_ADDRESSES:
        stopwords |= _NAME_ADDRESSES
    parts = re.findall(r"[A-Za-zА-Яа-яЁёӀӏ][A-Za-zА-Яа-яЁёӀӏ‐‑-]*", candidate)
    if not parts:
        return None
    first = parts[0].casefold()
    implicit = cue in {"", "я", "это я"}
    if for_identity and cue in {"меня зовут", "я", "это я"} and guest_names_caller(first):
        return None
    role = _name_reply_role(first, descriptive=for_identity and implicit and len(parts) > 1)
    if for_identity and implicit and (
            _EXPO_AGE_NUMBER_TOKEN.fullmatch(first) or role == "description"
            or _incidental_guest_detail(first)):
        return None
    if implicit and (first in _NAME_FUNCTION_FALLBACK
            or re.fullmatch(r"э+(?:м+)?", first) or role in {"function", "predicate"}):
        return None  # A bare grammatical fragment needs a name, not confirmation.
    if (for_identity and cue and cue not in {"я", "это я"} and len(parts[0]) > 3
            and role == "predicate"):
        return None  # Also reject 'Меня зовут ...' + an activity, not a name.
    if len(parts) > 1 and role == "imperative":
        return None
    selected: list[str] = []
    for part in parts[:3]:
        if part.casefold() in stopwords:
            break
        if len(part) < 2 or len(part) > 32:
            break
        selected.append(part)
    if not selected:
        return None
    if for_identity and not cue and len(selected) == 1:
        inst = _bare_instrumental_name(selected[0])
        if inst is not None:
            return inst
    if for_identity and not cue and len(selected) >= 2:
        from .word_game import _morphology
        morph = _morphology()
        if morph is not None:
            p0 = [p for p in morph.parse(selected[0].casefold()) if p.is_known]
            p1 = [p for p in morph.parse(selected[1].casefold()) if p.is_known]
            p0_roles = {r for p in p0 if p.tag.case == "nomn" for r in ("Name", "Surn") if r in p.tag}
            p1_roles = {r for p in p1 if p.tag.case == "nomn" for r in ("Name", "Surn") if r in p.tag}
            if p0_roles == {"Surn"} and p1_roles == {"Name"}:
                selected = [selected[1]]
            elif not p0 and any("Name" in p.tag for p in p1):
                # An unrecognized ASR garble preceding a real Russian given name must
                # never silently commit the garbled first token as the child's name.
                return None
            elif (p0 and not any(t in p.tag for p in p0 for t in ("Name", "Surn"))
                  and not any("nomn" in p.tag for p in p0)):
                return None
    name = selected[0]  # Onboarding needs a first name, never surname/extra tokens.
    if not re.fullmatch(r"[^\W\d_]+(?:[‐‑-][^\W\d_]+){0,2}", name, flags=re.UNICODE):
        return None
    return name[:1].upper() + name[1:]


_EXHIBITION_AGE_WORDS = {
    "один": 1, "одна": 1, "раз": 1,
    "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
}


_EXPO_AGE_UNITS = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_EXPO_AGE_TEENS = ("десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
                   "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать")
_EXPO_AGE_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят",
                  "шестьдесят", "семьдесят", "восемьдесят", "девяносто")


def _expo_age_cardinal(years: int) -> str:
    hundreds, rest = divmod(years, 100)
    if 10 <= rest < 20:
        tail = _EXPO_AGE_TEENS[rest - 10]
    else:
        tens, units = divmod(rest, 10)
        tail = " ".join(filter(None, (_EXPO_AGE_TENS[tens], _EXPO_AGE_UNITS[units])))
    return " ".join(filter(None, ("сто" if hundreds else "", tail)))


_EXPO_EXTENDED_AGES = {_expo_age_cardinal(i): i for i in range(8, 121)}
_EXPO_AGE_NUMBER_TOKEN = re.compile(
    r"(?<!\d)\d+(?!\d)|\b(?:" + "|".join(sorted(
        {token for number in _EXPO_EXTENDED_AGES for token in number.split()} |
        set(_EXHIBITION_AGE_WORDS) | {"ноль", "двести", "триста", "четыреста"}
    )) + r")\b"
)


def _expo_extended_age(text: str):
    """Match one exact cardinal numeral; wrappers cannot split its tokens."""
    parts = list(_EXPO_AGE_NUMBER_TOKEN.finditer(text))
    if not parts or any(not text[a.end():b.start()].isspace() for a, b in zip(parts, parts[1:])):
        return None, text
    number = " ".join(part.group() for part in parts)
    years = int(number) if re.fullmatch(r"[1-9][0-9]{0,2}", number) else _EXPO_EXTENDED_AGES.get(number)
    if years is None or not 8 <= years <= 120:
        return None, text
    return years, text[:parts[0].start()] + " " + text[parts[-1].end():]


def normalize_exhibition_age(value: str, *, allow_extended: bool = False) -> int | float | None:
    """One explicit age. EXPO voice opt-in also accepts whole years through 120."""
    raw = " ".join(str(value or "").casefold().strip().split())
    text = raw.strip(" .!?…")
    if not text or len(text) > 120 or "?" in raw or onboarding_declined(text):
        return None
    text = re.sub(r"^(?:(?:ну|эм+|э+|хм)(?:\s*[,;:]\s*|\s+))+", "", text)
    if allow_extended:
        text = re.sub(r"(?<![а-яё])миша(?=$|[\s,!.:;])", "мишка", text)
    # Strip optional leading greeting / bear address ("Привет, Мишка, мне шесть годиков").
    text = re.sub(
        r"^(?:(?:привет(?:-привет|ик)?|здравствуй(?:те)?|доброе утро|добрый (?:день|вечер)|мишка|здоровяк|а|ну|да)(?:\s*[,!.:;]\s*|\s+))+",
        "",
        text,
    )
    text = re.sub(r"(?:\s*[,!.:;]\s*|\s+)(?:мишка|здоровяк|ага|угу|да|спасибо)$", "", text).strip(" ,.!?;:")
    # A bounded explicit correction replaces an earlier complete age answer.
    correction = re.fullmatch(r"(.+?)[,;]\s*(?:нет|точнее|то есть)[,;]?\s*(.+)", text)
    if correction:
        if normalize_exhibition_age(correction[1], allow_extended=allow_extended) is None:
            return None
        return normalize_exhibition_age(correction[2], allow_extended=allow_extended)
    if (re.search(r"\b(?:не|нет|ни|скоро|будет)\b", text)
            or re.search(r"(?:[+−-]\s*|[–—])(?=\d)", text)):
        return None
    extended, extended_cleaned = _expo_extended_age(text) if allow_extended else (None, text)
    if extended is not None:
        parsed_ages = {extended}
        half = bool(re.search(r"\bс половин(?:ой|кой)\b", extended_cleaned))
        cleaned = re.sub(r"\bс половин(?:ой|кой)\b", " ", extended_cleaned)
    elif allow_extended and (ext_half := re.search(r"(?<!\d)([89]|[1-9][0-9]|1[01][0-9])[.,]5(?!\d)", text)):
        parsed_ages, half = {int(ext_half[1])}, True
        cleaned = text[:ext_half.start()] + " " + text[ext_half.end():]
    elif re.search(r"\bполтора\b", text) and not re.search(r"(?<!\d)\d+(?!\d)", text):
        parsed_ages, half = {1}, True
        cleaned = re.sub(r"\bполтора\b", " ", text)
    else:
        # Reject out-of-range numbers or multiple distinct numbers (never guess).
        other_nums = re.findall(r"(?<!\d)(?:0|[89]|\d{2,})(?!\d)|\b(?:ноль|восемь|девять|десять|одиннадцать|двенадцать)\b", text)
        if other_nums:
            return None
        age_tokens = re.findall(r"(?<!\d)[1-7](?:[.,]5)?(?!\d)|\b(?:один|одна|раз|два|две|три|четыре|пять|шесть|семь)\b", text)
        if not age_tokens:
            if re.search(r"\b(?:годик|год)\b", text):
                parsed_ages, half = {1}, bool(re.search(r"\bс половин(?:ой|кой)\b", text))
                cleaned = re.sub(r"\bс половин(?:ой|кой)\b", " ", text)
            else:
                return None
        else:
            parsed_ages = set()
            half = False
            for tok in age_tokens:
                if tok[0].isdigit():
                    if tok.endswith((".5", ",5")):
                        half = True
                    parsed_ages.add(int(tok[0]))
                else:
                    parsed_ages.add(_EXHIBITION_AGE_WORDS[tok])
            if len(parsed_ages) != 1:
                return None
            if re.search(r"\bс половин(?:ой|кой)\b", text):
                half = True
            # Strip recognized age expression, units, pronouns, fillers, and intensifiers;
            # any leftover unknown word means this isn't a pure age answer.
            cleaned = re.sub(r"\bс половин(?:ой|кой)\b", " ", text)
            cleaned = re.sub(r"(?<!\d)[1-7](?:[.,]5)?(?!\d)|\b(?:один|одна|раз|два|две|три|четыре|пять|шесть|семь)\b", " ", cleaned)
    allowed_words = (
        r"год|года|лет|годик|годика|годиков|"
        r"мне|я|у|меня|уже|исполнилось|сейчас|теперь|всего|только|ровно|целых|целый|целая|целое|пока|"
        r"ну|эм+|э+|хм|а|да|ага|угу|вот|короче|вообще|вообще-то|как|бы|типа|прям|прямо|"
        r"блин|ч[её]рт|черт|[её]лки|елки|привет|мишка|здоровяк|спасибо|"
        r"[её]б\w*|еб\w*|бля\w*|сук\w*|хер\w*|ху[йяе]\w*|пизд\w*|нахуй|похуй"
    )
    cleaned = re.sub(rf"\b(?:{allowed_words})\b", " ", cleaned)
    cleaned = re.sub(r"[,.;:!?…—–-]+", " ", cleaned).strip()
    if cleaned:
        return None
    years = next(iter(parsed_ages))
    return years + .5 if half else years


# Only the open age question may separate a current answer from a second
# number. Never project an age clause out of arbitrary speech or quotations.
_AGE_QUANTITY = r"(?:[1-7]|один|одна|два|две|три|четыре|пять|шесть|семь)"
_AGE_YEARS = r"(?:год|года|лет|годик|годика|годиков)"
_AGE_VALUE = rf"{_AGE_QUANTITY}(?: с половин(?:ой|кой))?(?: {_AGE_YEARS})?"
_OWN_AGE_VALUE = rf"мне (?:(?:сейчас|уже|исполнилось) ){{0,2}}{_AGE_VALUE}"
_OTHER_AGE_VALUE = rf"(?:{_AGE_VALUE}|(?:[89]|[1-9][0-9]|восемь|девять|{'|'.join(_EXPO_AGE_TEENS)})(?: {_AGE_YEARS})?)"
_AGE_DETAIL = (
    rf"(?:(?:брату|сестре|другу|подруге) (?:уже )?{_OTHER_AGE_VALUE}|"
    rf"у меня (?:есть )?{_AGE_QUANTITY} (?:игруш(?:ки|ек)|машин(?:ки|ок)|"
    r"кот(?:а|ов)|кош(?:ки|ек)|собак[и]?|брат(?:а|ьев)|сестры|сест[её]р))"
)
_AGE_WITH_DETAIL = re.compile(
    rf"(?:{_AGE_DETAIL} (?:а |и )?(?P<last>{_OWN_AGE_VALUE})|"
    rf"(?P<first>{_OWN_AGE_VALUE}) (?:а |и )?{_AGE_DETAIL})"
)
_AGE_REPAIR = re.compile(
    rf"{_OWN_AGE_VALUE} (?:ой )?(?:нет|точнее|вернее|то есть) (?:мне )?(?P<age>{_AGE_VALUE})"
)


def _introduced_age(value: str, name: str) -> int | float | None:
    """Only two complete facts in this turn. Never retain a candidate for a later turn."""
    text = " ".join(value.casefold().strip(" .!").split())
    if len(text) > 120:
        return None
    # Compare the literal after matching; never put a visitor's name into a cached regex.
    # The name has already passed the confidence and identity gates. A greeting
    # can precede the two facts, but no arbitrary lead-in, quote or extra clause.
    text = re.sub(r"^(?:(?:привет|здравствуй|здравствуйте|мишка|здоровяк|эм+|э+|м+)[ ,!….]+){1,3}", "", text)
    declaration = r"(?:меня зовут|я) ([^\s,;.!?…]+)"
    join = r"(?:[,;.] ?| )(?:(?:а|и) )?"
    pair = re.fullmatch(
        rf"(?:{declaration}{join}({_OWN_AGE_VALUE})|({_OWN_AGE_VALUE}){join}{declaration})", text)
    if not pair or (pair[1] or pair[4]) != name.casefold():
        return None
    age = pair[2] or pair[3]
    return normalize_exhibition_age(age) if re.search(rf" {_AGE_YEARS}$", age) else None


def _current_age_answer(value: str | None) -> int | float | None:
    raw = value or ""
    direct = normalize_exhibition_age(raw.replace("?", " "), allow_extended=True)
    if direct is not None or len(raw) > 120 or "?" in raw:
        return direct
    words = " ".join(re.sub(r"[,;.…]+", " ", raw.casefold()).strip(" .!").split())
    if repair := _AGE_REPAIR.fullmatch(words):
        return normalize_exhibition_age(repair["age"])
    if contrast := re.fullmatch(
        r"(?:(?:нет|неа)\s+)?не\s+\S+(?:\s+с\s+половин(?:ой|кой))?(?:\s+(?:год|года|лет|годик(?:а|ов)?))?\s+а\s+(.+)",
        words,
    ):
        corrected = normalize_exhibition_age(contrast[1], allow_extended=True)
        if corrected is not None:
            return corrected
    if denied_lead := re.fullmatch(r"(?:нет|неа)\s+(мне\s+.+|.+)", words):
        corrected = normalize_exhibition_age(denied_lead[1], allow_extended=True)
        if corrected is not None:
            return corrected
    if soon := re.fullmatch(r"(.+?)\s+(?:а\s+|но\s+)?скоро\s+(?:будет\s+)?(.+)", words):
        current_age = normalize_exhibition_age(soon[1], allow_extended=True)
        upcoming_age = normalize_exhibition_age(soon[2], allow_extended=True)
        if current_age is not None and upcoming_age is not None and upcoming_age == int(current_age) + 1:
            return current_age
    if detail := _AGE_WITH_DETAIL.fullmatch(words):
        own = detail["first"] or detail["last"]
        # A count of toys cannot supply an omitted unit for the visitor.
        if re.search(rf" {_AGE_YEARS}$", own) or re.search(rf" {_AGE_YEARS} а мне ", words):
            return normalize_exhibition_age(own)
    return None


_AGE_DOUBT = re.compile(
    r"\b(?:(?:но\s+)?(?:я\s+)?не\s+уверен(?:а)?|кажется|наверное?|примерно|около|"
    r"может(?:\s+быть)?|возможно|вроде(?:\s+бы)?|что\s+ли)\b"
)


def is_private_extended_age_only(value: str) -> bool:
    """Redact age-only hypotheses, even negated/ambiguous; not mixed disclosures."""
    if type(value) is not str or len(value) > 120:
        return False
    text = _AGE_DOUBT.sub(" ", value.casefold().replace("?", " "))
    text = re.sub(r"\b(?:не|нет|ни)\b[ ,]*", "", text).strip(" ,")
    text = re.sub(r"[?!.…]+$", "", text).strip()

    def simple_age(part):
        unsigned = re.sub(r"[+−–—-]\s*(?=\d)", " ", part)
        return normalize_exhibition_age(unsigned, allow_extended=True)

    direct = simple_age(text)
    if direct is not None:
        return direct >= 8
    parts = re.split(r"\s*(?:[,;–—-]|\b(?:и|или|либо|точнее)\b)\s*", text)
    parts = [part for part in parts if part and not re.fullmatch(r"(?:мишка|миша|здоровяк|привет)", part)]
    ages = [simple_age(part) for part in parts]
    return bool(ages) and all(age is not None for age in ages) and any(age >= 8 for age in ages)


def exhibition_age_is_range(value: str, *, allow_extended: bool = False) -> bool:
    """Recognize two direct ages separated by a dash, never choose either one."""
    text = str(value or "").strip()
    if len(text) > 120:
        return False
    parts = re.split(r"\s*[-–—]\s*", text)
    return len(parts) == 2 and all(normalize_exhibition_age(part, allow_extended=allow_extended) is not None for part in parts)


def exhibition_age_clarification_kind(value: str, *, allow_extended: bool = False) -> str | None:
    """Classify uncertainty, negation or conflicting ages in the open age slot."""
    text = " ".join(str(value or "").casefold().replace("?", " ").split()).strip(" .!…")
    if not text or len(text) > 120:
        return None
    if exhibition_age_is_range(text, allow_extended=allow_extended):
        return "conflict"
    without_doubt = _AGE_DOUBT.sub(" ", text)
    if without_doubt != text and normalize_exhibition_age(
            without_doubt.strip(" ,"), allow_extended=allow_extended) is not None:
        return "uncertain"
    without_soon = re.sub(r"\b(?:скоро|будет|почти)\b", " ", text)
    if without_soon != text and normalize_exhibition_age(
            without_soon.strip(" ,"), allow_extended=allow_extended) is not None:
        return "uncertain"
    if allow_extended:
        parts = re.split(r"\s*(?:[,;–—]|\bили\b|\bлибо\b)\s*", text)
        choices = {age for part in parts if
                   (age := normalize_exhibition_age(part, allow_extended=True)) is not None}
        if len(choices) >= 2:
            return "conflict"
        without_negation = re.sub(r"\b(?:нет|не)\b[ ,]*", "", text)
        if without_negation != text and normalize_exhibition_age(without_negation, allow_extended=True) is not None:
            return "negation"
        if normalize_exhibition_age(text, allow_extended=True) is not None:
            return None
    tokens = re.findall(r"(?<!\d)[1-7](?!\d)|\b(?:один|одна|два|две|три|четыре|пять|шесть|семь)\b", text)
    ages = {int(tok) if tok.isdecimal() else _EXHIBITION_AGE_WORDS[tok] for tok in tokens}
    if len(ages) >= 2:
        return "conflict"
    if ages and re.search(r"(?:^|\b)(?:не|нет)\b", text):
        return "negation"
    return None


def exhibition_age_words(age: int | float) -> str:
    """Speak the exact bounded self-report; age_years separately means full years."""
    if age == 1.5:
        return "полтора"
    words = {1: "один", 2: "два", 3: "три", 4: "четыре", 5: "пять", 6: "шесть", 7: "семь"}
    return words[int(age)] + (" с половиной" if age != int(age) else "")


def normalize_exhibition_repeat_answer(value: str) -> str | None:
    """Reduce a whole-phrase yes/no answer to the repeat-menu decision."""
    raw = str(value or "").casefold().replace("ё", "е")
    text = " ".join(re.sub(r'[,.;:!?…"\'«»“”‘’`()—–-]+', " ", raw).split())
    if not text:
        return None
    from .voice_controls import navigation_intent
    nav = navigation_intent(text, mode="root_menu")
    if nav is not None and nav != "menu_repeat":
        return None
    if re.fullmatch(
        r"(?:нет|неа|не надо|не нужно|не хочу|не повторяй|достаточно|понятно|все понятно|ясно|да нет|да не надо)"
        r"(?:\s+(?:спасибо|пожалуйста|мишка|здоровяк)){0,2}",
        text,
    ):
        return "no"
    if re.fullmatch(
        r"(?:да|давай|ага|угу|конечно|повтори|повтори меню|повторить|повторить меню|еще раз|скажи еще раз)"
        r"(?:\s+(?:пожалуйста|мишка|здоровяк)){0,2}",
        text,
    ):
        return "yes"
    return None


from .scene_menus import SceneMenuMixin

class CanonicalRuntime(SceneMenuMixin):
    """In-memory state machine with stale-event, effect and RAM-TTL guarantees."""
    def __init__(self, *, now: Callable[[], float] = _utc_now, monotonic_now: Callable[[], float] = time.monotonic, stories: FixedStoryManifest | None = None, allow_development_placeholders: bool = False, exhibition_mode: bool = False, optional_identity: bool = False) -> None:
        self.chat_invitations = ChatInvitations()
        self._button_ingress = ContextVar('canonical_button_ingress', default=None)
        self._button_gesture_counter = 0
        self.now, self.monotonic_now, self.stories, self.sessions = now, monotonic_now, stories, {}
        self.allow_development_placeholders = bool(allow_development_placeholders)
        self.exhibition_mode = bool(exhibition_mode)
        self.optional_identity = bool(optional_identity)

    @contextmanager
    def button_input_scope(self, owner: str, gesture_id: str | None = None, *, current=None, physical_menu_scope=None):
        """Trusted ingress metadata never travels in a caller's event payload."""
        if not isinstance(owner, str) or not owner or len(owner) > 128:
            raise ValueError('invalid button input owner')
        if gesture_id is not None and (not isinstance(gesture_id, str)
                or re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', gesture_id) is None):
            raise ValueError('invalid button gesture id')
        token = self._button_ingress.set((owner, gesture_id, current, physical_menu_scope))
        try:
            yield
        finally:
            self._button_ingress.reset(token)

    def button_input_guard(self):
        receipt = self._button_ingress.get()
        return receipt[2] if receipt and receipt[2] is not None else lambda: True

    def owned_button_gestures(self, session_id: str, owner: str):
        state = self.sessions.get(session_id)
        return tuple((button, record[1] if record[2] else None)
                     for button, record in getattr(state, '_button_gesture_owners', {}).items()
                     if record[0] == owner and button in state.accepted_buttons_down)

    @staticmethod
    def button_transition_debounced(state, button, monotonic_now, *, physical_menu_scope=None):
        last_t = getattr(state, "_last_button_transition_monotonic", None)
        return bool(state is not None and state.mode != "game_active" and last_t is not None
            and getattr(state, "_last_button_transition_id", None) == button
            and (physical_menu_scope is None or physical_menu_scope ==
                 getattr(state, "_last_button_transition_physical_scope", None))
            and (getattr(state, "_last_button_transition_version", None) == state.state_version
                 or (physical_menu_scope is not None
                     and getattr(state, "_physical_menu_failure_version", None) == state.state_version))
            # Subtracting the timestamps can round an exact deadline below 160 ms.
            and last_t < monotonic_now < last_t + 0.16)

    @staticmethod
    def physical_menu_repeat_guard_applies(state, button):
        # Seven can immediately change from Day to the printed Back arrow.
        return type(button) is int and button != 7 and state is not None and state.mode in {
            "root_menu", "menu_ready", "game_menu", "fixed_story_menu",
            "personal_story_theme", "schedule_weather", "support_menu",
        }

    def _track_button_gesture(self, state, event):
        button = int(event.payload['button_id'])
        ingress = self._button_ingress.get()
        if ingress and ingress[2] is not None:
            current = ingress[2]
            if not getattr(current, 'admit', current)():
                return False, 'stale_button_owner'
        owner, gesture = ingress[:2] if ingress else ('legacy:' + event.source, None)
        if not hasattr(state, '_button_gesture_owners'):
            state._button_gesture_owners = {}
            state._button_gesture_terminals = {}
        owners, terminals = state._button_gesture_owners, state._button_gesture_terminals
        held = owners.get(button)
        identity = (owner, gesture)

        def remember_terminal():
            if gesture is not None:
                recent = terminals.setdefault(button, [])
                if identity not in recent:
                    # The client permits at most two unfinished gestures per key.
                    recent[:] = [*recent[-1:], identity]

        if event.event_type != 'ButtonPressed':
            if (button not in state.accepted_buttons_down or held is None
                    or held[0] != owner or (held[2] and held[1] != gesture)):
                if (held is None and button not in state.accepted_buttons_down
                        and event.event_type == 'ButtonReleased' and event.payload.get('cancelled') is True):
                    remember_terminal()
                return False, 'button_gesture_not_owned'
            if event.event_type == 'ButtonReleased':
                state.accepted_buttons_down.remove(button)
                owners.pop(button, None)
                remember_terminal()
            return False, None
        if gesture is not None and identity in terminals.get(button, ()):
            return False, 'button_gesture_completed'
        fresh = button not in state.accepted_buttons_down
        if fresh:
            state.accepted_buttons_down.append(button)
            self._button_gesture_counter += 1
            owners[button] = (owner, gesture or str(self._button_gesture_counter), gesture is not None)
        return fresh, None

    def retire_blocked_physical_release(self, event: CanonicalEvent) -> bool:
        """Retire an already-admitted physical level without a scenario transition.

        Only the stand's current reader receipt can enter this private ingress
        scope. The gate which denied gameplay stays closed. No result/effects,
        activity, audio, timer execution or fresh contact is authorized here.
        """
        state = self.sessions.get(event.session_id)
        ingress = self._button_ingress.get()
        if (state is None or event.event_type != 'ButtonReleased'
                or event.source != 'physical_hid' or ingress is None):
            return False
        owner, gesture, guard, scope = ingress
        if (gesture is not None or guard is not None or type(scope) is not tuple
                or len(scope) != 3 or type(scope[0]) is not int
                or owner != f'physical:{scope[0]}:physical_hid'):
            return False
        event.validate()
        button = event.payload['button_id']
        held = getattr(state, '_button_gesture_owners', {}).get(button)
        if (held is None or held[0] != owner or held[2]
                or button not in state.accepted_buttons_down):
            return False
        # The same-source high-water already covers the actual accepted down.
        # Never let a delayed release retire a newer same-reader gesture.
        if self._admit(event, state) is not None:
            return False
        _, rejected = self._track_button_gesture(state, event)
        if rejected:
            return False
        for levels in (state.scene_menu_held, state.readiness_held_buttons,
                       state.menu_pressed_buttons):
            if button in levels:
                levels.remove(button)
        if state.menu_early_choice_button == button:
            state.menu_early_choice_button = None
        if state.story_menu_skip_button == button:
            state.story_menu_skip_button = None
        if button == 6:
            state.silent_entry_completed = False
            if state.silent_hold_active:
                state.silent_hold_active = False
                state.silent_hold_started_monotonic = None
                state.silent_hold_next_deadline = None
                state.silent_hold_step = 0
                # Only invalidate the old gesture. Never run or start a timer.
                state.silent_hold_generation += 1
        engine = state.game_engine_state
        if state.mode == 'game_active' and engine is not None:
            # Removing physical contact evidence is not a game answer, early
            # release, completed hold, or short/long Back. In particular do
            # not call advance_game, which may award or change the next cue.
            engine = replace(engine,
                held=tuple(key for key in engine.held if key != button),
                down_times=tuple(pair for pair in engine.down_times if pair[0] != button),
                seven_overlap_answer=None, last_progress_button=None,
                hold_ready=False if engine.game_id == 'hold_light' and engine.target == button else engine.hold_ready)
            if button == 7:
                if engine.seven_exit_phase != 'idle' or engine.seven_exit_down_at is not None:
                    engine = cancel_exit_gesture(engine)
                else:
                    engine = replace(engine, seven_overlap_paint_at=None, seven_answer_generation=None)
            state.game_engine_state = engine
        return True

    @staticmethod
    def _story_id_for_button(button: int) -> str | None:
        return {
            1: "fixed_aibolit_v1", 2: "fixed_squirrel_v1", 3: "fixed_lukomorye_v1",
            4: "fixed_soft_paws_star_v1", 5: "fixed_neznayka_v1",
        }.get(button)

    @staticmethod
    def guest_greeting_name(state: CanonicalState) -> str | None:
        """Only a committed self-introduction from this anonymous visit."""
        from .private_welcome import valid_name
        if not (state.mode == "exhibition_age_complete" and state.reported_age is not None
                and state.profile_status == "anonymous" and state.onboarding_name_collected
                and not state.pending_name and state.safety_severity == "none"
                and state.handset == "up" and state.audio_open and valid_name(state.display_name)):
            return None
        registered = [item.get("value") for item in state.dialogue_memory.bounded_turns
                      if isinstance(item, dict) and item.get("kind") == "name"]
        return state.display_name if registered == [state.display_name] else None

    def _guest_greeting_effect(self, state: CanonicalState) -> dict[str, str]:
        if self.guest_greeting_name(state):
            return {"type": "dialogue_prompt", "content_id": "NAME_GREETING"}
        return {"type": "speak", "phrase_id": "PHRASE_107"}

    @staticmethod
    def _exhibition_age_band(age_years: int) -> str:
        return "1-3" if age_years <= 3 else "4-5" if age_years <= 5 else "6-7"

    def _select_exhibition_age(self, state: CanonicalState, age_years: int | float, *, source: str,
                               now: float, acknowledge: bool = False) -> dict[str, Any]:
        reported_age = age_years
        extended = reported_age >= 8
        policy_years = min(7, int(reported_age))  # Existing content policy remains within 1–7.
        state.reported_age = reported_age  # Private visit RAM, hidden from snapshots.
        band = self._exhibition_age_band(policy_years)
        policy = policy_for_band(band, source=source)
        if not (state.profile_status == "identified" and state.age_band_source in {"profile_dob", "data14_age_years", "expo_phone_age_years"}):
            state.age_band, state.age_band_source = band, source
            state.age_policy, state.age_years = policy.as_dict(), None if extended else policy_years
        if not extended:
            state.dialogue_memory.bounded_turns.append({"kind": "age_selection", "age": reported_age, "age_band": band, "source": source})
        state.dialogue_memory.touch(now)
        state.mode, state.substate = "exhibition_age_complete", "awaiting_closing_audio"
        state.expected_inputs = ["audio_completed", "handset_down"]
        state.state_version += 1
        return self._decision(state, [
            {"type": "audio_stop"}, {"type": "capture_close"},
            {"type": "lighting", "elements": list(BUTTON_FILL_ELEMENTS.values()), "state": 1, "transition_ms": 240}
                if extended else {"type": "lighting_select_button", "button": policy_years, "state": 1,
                                  "age_confirmation_frame": True},
            {"type": "dialogue_prompt", "content_id": "AGE_ACCEPTED"}
                if not extended and (acknowledge or reported_age != policy_years) else self._guest_greeting_effect(state),
            {"type": "exhibition_onboarding_step", "step": "age_selected", "age_band": band, "source": source,
             **({} if extended else {"age": policy_years})},
        ], "exhibition_age_selected", clear_audio=True)

    def _confirm_exhibition_name(self, state, name, now):
        state.pending_name = name
        state.name_confirmation_ready = False
        state.name_confirmation_attempts += 1
        state.dialogue_memory.touch(now)
        state.state_version += 1
        state.expected_inputs = ["button_5", "button_7", "audio_completed", "handset_down"]
        # Only the private renderer reads the candidate; no name in effect receipts.
        return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "lighting_preset", "preset": "NAME_LISTENING"},
            {"type": "dialogue_prompt", "content_id": "NAME_CONFIRMATION"}],
            "exhibition_name_confirmation_started", clear_audio=True)

    @staticmethod
    def _clear_onboarding_name(state):
        if state.profile_status != "identified":
            state.display_name = None
            state.grammatical_gender = "neutral"
        state.onboarding_name_collected = False
        state.dialogue_memory.bounded_turns[:] = [turn for turn in state.dialogue_memory.bounded_turns
            if not (isinstance(turn, Mapping) and turn.get("kind") == "name")]

    def _store_exhibition_name(self, state, name, now):
        self._clear_onboarding_name(state)
        state.voice_retry_count = 0
        if state.profile_status != "identified":
            state.display_name = name
            state.grammatical_gender = "neutral"
        state.onboarding_name_collected = True
        state.dialogue_memory.bounded_turns.append({"kind": "name", "value": name})
        state.dialogue_memory.touch(now)

    def _commit_exhibition_name(self, state, name, now):
        self._store_exhibition_name(state, name, now)
        decision = self._start_exhibition_age(state, "exhibition_age_question_started")
        for effect in decision["effects"]:
            if effect.get("pattern") == "age_digits_wave":
                effect["preserve_current"] = True
        return decision

    def _correct_name_during_age(self, state, correction, *, native_confident, now, prompt_active=False):
        corrected_name = normalize_exhibition_name(correction)
        if corrected_name is None:
            return None
        # A correction revokes the previous guest name, but does not make
        # weak acoustic evidence authoritative. Keep the candidate private.
        self._clear_onboarding_name(state)
        if exhibition_name_uncertain(correction) or not native_confident:
            state.mode = "exhibition_name_capture"
            # A completed age question need not be repeated. If it was
            # interrupted for confirmation, ask it again under a fresh lease.
            state.name_confirmation_return_to_age = not prompt_active
            return self._confirm_exhibition_name(state, corrected_name, now)
        self._store_exhibition_name(state, corrected_name, now)
        state.state_version += 1
        # The ongoing age question is independent of the name and still
        # useful. Preserve its exact audio lease and natural completion.
        effects = [] if prompt_active else [{"type": "capture_open"}]
        return self._decision(state, effects, "exhibition_name_corrected")

    def _exhibition_name_hint(self, state: CanonicalState, reason: str,
                              text=NAME_SKIP_HINT) -> dict[str, Any]:
        state.mode = "exhibition_name_capture"
        state.expected_inputs = ["speech", "button_5", "button_7", "audio_completed", "handset_down"]
        state.state_version += 1
        return self._decision(state, [
            {"type": "audio_stop"}, {"type": "capture_close"},
            {"type": "lighting_preset", "preset": "NAME_LISTENING"},
            self._dialogue_prompt("NAME_BUTTON_HINT", text),
            {"type": "exhibition_onboarding_step", "step": "name_capture"},
        ], reason, clear_audio=True)

    def _activity_unavailable(self, state, target):
        state.activity_notice_target = target
        state.pending_game_offer = state.game_offer_id = None
        state.game_offer_ready = False
        state.expected_inputs = ["button_5", "button_7", "audio_completed", "handset_down"]
        state.state_version += 1
        text = ("Такой отдельной игры пока нет. Можно выбрать другую игру." if target == "games" else
                "Такой отдельной игры пока нет. Можем продолжить разговор.")
        return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
            self._dialogue_prompt("ACTIVITY_UNAVAILABLE", text)], "activity_unavailable_notice", clear_audio=True)

    def _start_exhibition_age(self, state: CanonicalState, reason: str) -> dict[str, Any]:
        if state.name_confirmation_return_to_age:
            state.mode = "exhibition_age_selection"
            state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
            state.state_version += 1
            return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                {"type": "lighting_wave_intent", "pattern": "age_digits_wave", "groups": "digits", "source": "canonical"}],
                "exhibition_name_corrected" if reason == "exhibition_age_question_started" else reason, clear_audio=True)
        state.age_clarification_issued = state.stt_busy_notified = False
        state.mode = "exhibition_age_prompt"
        state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "audio_completed", "handset_down"]
        state.state_version += 1
        return self._decision(state, [
            {"type": "audio_stop"}, {"type": "capture_close"},
            {"type": "lighting_wave_intent", "pattern": "age_digits_wave", "groups": "digits", "source": "canonical"},
            {"type": "speak", "phrase_id": "PHRASE_108"},
            {"type": "exhibition_onboarding_step", "step": "age_question"},
        ], reason, clear_audio=True)


    def reset(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    def _new_state(self, session_id: str, profile: Mapping[str, Any] | None) -> CanonicalState:
        band, source = age_band_from_profile(profile)
        value = profile or {}
        profile_now = datetime.now(ZoneInfo(str(value.get("timezone") or "Europe/Moscow")))
        details = age_details(profile, now=profile_now)
        name = value.get("display_name")
        if not isinstance(name, str) or not name.strip():
            name = None
        gender = infer_grammatical_gender(
            name,
            explicit_gender=str(value.get("grammatical_gender") or "") or None,
        )
        if gender not in ALLOWED_GENDERS:
            gender = "neutral"
        progress = value.get("progress") if isinstance(value.get("progress"), Mapping) else {}
        mastery = progress.get("game_mastery") if isinstance(progress.get("game_mastery"), Mapping) else {}
        prior_level = max((int(item) for item in mastery.values() if isinstance(item, int) and not isinstance(item, bool)), default=0)
        profile_ref = _opaque_profile_ref(profile)
        identified = bool(profile_ref)
        return CanonicalState(session_id=session_id, profile_ref=profile_ref,
                              profile_status="identified" if identified else "anonymous",
                              age_band=band, age_band_source=source,
                              language=str(value.get("language") or "ru-RU"),
                              timezone=str(value.get("timezone") or "Europe/Moscow"),
                              age_years=details.get("age_years"),
                              profile_data_incomplete=bool(details.get("profile_data_incomplete")),
                              current_date=details.get("current_date"),
                              age_policy=policy_for(profile, now=profile_now).as_dict(),
                              display_name=name[:80] if name else None,
                              grammatical_gender=gender,
                              accessibility_policy=accessibility_policy_from_profile(profile),
                              interests=list(normalize_interests(value.get("interests"))),
                              active_trigger_topics=tuple(t["topic_id"] for t in value.get("trigger_topics", ()) if isinstance(t, Mapping) and t.get("status") == "active" and isinstance(t.get("topic_id"), str)),
                              schedule_ref=str(value.get("schedule_ref")) if value.get("schedule_ref") else None,
                              game_level=max(0, min(9, prior_level)))

    def _clear_identity_only(self, state: CanonicalState, *, preserve_creative_choice=False) -> None:
        state._story_memory_owner = None
        fresh = self._new_state(state.session_id, None)
        for name in ("profile_ref", "profile_status", "display_name", "grammatical_gender", "language", "timezone",
                     "age_band", "age_band_source", "age_years", "age_policy", "profile_data_incomplete",
                     "current_date", "accessibility_policy", "interests", "active_trigger_topics", "acquaintance_kind",
                     "personal_story_selection", "personal_story_seed", "schedule_ref", "onboarding_name_collected", "pending_name", "name_confirmation_ready",
                     "name_confirmation_attempts", "name_confirmation_return_to_age", "reported_age", "age_clarification_issued", "stt_busy_notified", "activity_notice_target", "pending_initiative", "dialogue_recovery_count"):
            setattr(state, name, getattr(fresh, name))
        state.history_tail.clear()
        state.dialogue_memory.clear(new_visit=not preserve_creative_choice)
        state.mood_result = None
        state.identity_request_id = None
        state.identity_ready_deadline = None
        state.identity_expires_monotonic = None
        state.identity_capabilities = []

    def clear_identity(self, state: CanonicalState, *, preserve_creative_choice=False) -> None:
        """Scrub private and derived identity independently of local safety mode."""
        state._story_memory_owner = None
        state.handset_invitation = None
        state._guest_episode_adoption = None
        state.activity_return_mode = state.dialogue_information_kind = None
        state.interaction_idle = False
        fresh = self._new_state(state.session_id, None)
        for name in (
            "profile_ref", "profile_status", "display_name", "grammatical_gender",
            "language", "timezone", "age_band", "age_band_source", "age_years",
            "age_policy", "profile_data_incomplete", "current_date",
            "accessibility_policy", "interests", "active_trigger_topics", "acquaintance_kind",
            "personal_story_selection", "personal_story_seed", "schedule_ref", "onboarding_name_collected",
            "pending_name", "name_confirmation_ready", "name_confirmation_attempts", "name_confirmation_return_to_age", "reported_age", "age_clarification_issued", "stt_busy_notified", "activity_notice_target", "pending_initiative", "dialogue_recovery_count",
        ):
            setattr(state, name, getattr(fresh, name))
        state.story_menu_hint_seen = state.story_menu_hint_active = False
        state.story_menu_skip_button = None
        state.scene_menu_seen.clear(); state.scene_menu_answers.clear(); state.scene_menu_pages.clear()
        state.root_menu_heard = state.root_menu_entered = state.root_listing_pending = False
        state.menu_entries.clear()
        state.scene_menu_active=None; state.scene_menu_phase="idle"; state.scene_menu_refresh_required=False; state.scene_menu_held.clear()
        state.scene_menu_descriptor={}
        state.menu_pressed_buttons.clear()
        state.history_tail.clear()
        state.dialogue_memory.clear(new_visit=not preserve_creative_choice)
        state.pending_tool = None
        state.pending_mode = None
        state.active_story_id = state.active_game_id = None
        state.story_checkpoint_confirmed = state.public_story_checkpoint_pending = False
        state.game_level = state.game_attempts = state.game_hint_stage = state.game_success_streak = 0
        state.game_parameters = {}
        state.game_progress.clear()
        state.question_deck_seeds.clear()
        state.quiz_rules_spoken = False
        state.last_praise_text = None
        state.game_entry_seed = 0
        state.quiet_pattern_seed = None
        state.quiet_pair_seeds.clear()
        state.word_deck_seed = None
        state.word_openers_seen = ()
        state.game_audio_stage = "idle"
        state.game_intro_mode = "full"
        state.game_prompt_is_hint = False
        state.game_prompt_audible = False
        state.game_prompt_retry_count = 0
        state.mood_result = None
        state.identity_request_id = None
        state.identity_ready_deadline = None
        state.identity_expires_monotonic = None
        state.identity_capabilities = []

    @staticmethod
    def has_private_context(state: CanonicalState) -> bool:
        return bool(state.profile_ref or state.display_name or state.onboarding_name_collected or state.pending_name or state.reported_age
                    or state.history_tail or state.dialogue_memory.bounded_turns
                    or state.dialogue_memory.story_checkpoint or state.dialogue_memory.last_game
                    or state.dialogue_memory.last_story or state.dialogue_memory.named_interest
                    or state.dialogue_memory.greeting_exchanged or state.active_story_id
                    or state.active_game_id or state.pending_game_offer or state.activity_notice_target or state.pending_initiative or state.game_progress)

    def _start_exhibition_welcome(self, state, monotonic_now, *, reason, preserve_lighting=False):
        state.mode = "voice_welcome"
        state.expected_inputs = ["handset_down"]
        # _decision will replace the pre-lift scan substate with the lift reason.
        state._welcome_scan_pending = state.substate == "rfid_scan_started"
        state.welcome_t0_monotonic = monotonic_now
        state.welcome_deadline_monotonic = monotonic_now + EXHIBITION_WELCOME_DELAY_SECONDS
        state.welcome_status = "pending"
        return self._decision(state, [
            {"type": "lighting_wave_intent", "pattern": "handset_lift_wave", "source": "canonical", **({"preserve_current": True} if preserve_lighting else {})},
            {"type": "play_asset", "asset_id": "assets/sounds/welcome_ring.wav", "content_id": "WELCOME_RING"},
            {"type": "welcome_timer_scheduled", "phrase_id": "PHRASE_001",
             "delay_seconds": EXHIBITION_WELCOME_DELAY_SECONDS,
             "t0_monotonic": state.welcome_t0_monotonic,
             "deadline_monotonic": state.welcome_deadline_monotonic},
        ], reason)

    def _complete_deferred_handset_action(self, state: CanonicalState, monotonic_now: float) -> dict[str, Any] | None:
        if state.pending_mode == 'personal_story_topic':
            state.pending_mode = None
            state.mode = 'personal_story_theme'
            return self._request_story_topic(state)
        if state.mode == "schedule_weather" and state.pending_tool:
            state.expected_inputs = ["button", "speech", "handset_down"]
            return self._decision(state, [{"type": "capture_open"}, self._information_effect(state, state.pending_tool)],
                                  "typed_info_after_handset", clear_audio=True)
        if state.pending_mode == "personal_story_generating" and state.pending_story_theme:
            theme, state.pending_mode = state.pending_story_theme, None
            return self._request_personal_story(state, theme)
        if state.pending_mode == "game_active" and state.pending_game_id:
            gid = state.pending_game_id
            state.pending_game_id = None
            state.pending_mode = None
            return self._start_game(state, gid, monotonic_now)
        if state.pending_mode == "fixed_story_playing" and state.active_story_id:
            story_id = state.active_story_id
            verified = self.stories.get_verified(story_id) if self.stories else None
            placeholder = self.stories.get_development_placeholder() if self.stories and self.allow_development_placeholders else None
            state.pending_mode = None
            if verified is None and placeholder is None:
                # An accepted quiet selection owns this exact recording, never
                # whatever might now occupy its former button. Recovery must
                # not present playback controls for audio that cannot start.
                state.active_story_id = None
                state.mode = "fixed_story_menu"
                return self._decision(state, [
                    {"type": "content_blocked", "story_id": story_id},
                    {"type": "capture_open"},
                    self._dialogue_prompt("DIALOGUE_FINISH",
                        "Эта сказка сейчас недоступна. Можно выбрать другую или нажать стрелочку."),
                ], "fixed_story_unavailable_after_handset", clear_audio=True)
            state.mode = "fixed_story_playing"
            state.expected_inputs = ["button_6", "button_7", "handset_down"]
            story_wave = {"type": "lighting_wave_intent", "pattern": "story_playback_wave", "groups": "story_playback", "source": "canonical", "loop": True, "stage_ms": 620}
            if verified is not None:
                return self._decision(state, [story_wave, {"type": "play_fixed_story", "story_id": story_id, "asset": verified["audio_file"], "duration_ms": verified["duration_ms"]}], "fixed_story_started_after_handset", clear_audio=True)
            if placeholder is not None:
                return self._decision(state, [story_wave, {"type": "play_placeholder", "content_kind": "fixed_story", "story_id": story_id, "asset": placeholder["audio_file"], "development_only": True}], "fixed_story_placeholder_after_handset", clear_audio=True)
        if state.pending_mode:
            pending = state.pending_mode
            state.pending_mode = None
            state.mode = pending
            if pending == "bear_dialogue":
                state.substate = "dialogue_started"
                state.expected_inputs = ["speech", "button_7", "handset_down"]
                state.dialogue_memory.touch(self.now())
                return self._decision(state, [
                    {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"},
                    {"type": "capture_open"},
                    self._dialogue_prompt("DIALOGUE_INTRO", self.chat_invitations.select(state)),
                ], "voice_open_pending_activity", clear_audio=True)
            if pending == "wellbeing_check":
                return self._decision(state, [
                    {"type": "lighting_preset", "preset": "HELP"},
                    *self._help_entry(state),
                ], "support_question_after_handset", clear_audio=True)
            if pending == "schedule_weather":
                state.expected_inputs = ["button", "speech", "handset_down"]
                return self._decision(state, [
                    {"type": "capture_open"},
                    {"type": "lighting_preset", "preset": "SCHEDULE_WEATHER"},
                    {"type": "typed_info_request", "kind": "menu"},
                ], "typed_menu_after_handset", clear_audio=True)
            if pending == "support_menu":
                state.expected_inputs = ["button", "speech", "handset_down"]
                return self._decision(state, [{"type": "capture_open"}], "voice_open_pending_activity", clear_audio=True)
            preset = {"support_intake": "SUPPORT", "personal_story_theme": "PERSONAL_STORY"}.get(pending, "LISTENING")
            if pending == "support_intake" and is_information_dialogue(state.mode, state.safety_severity):
                return self._decision(state, [{"type": "lighting_preset", "preset": preset}]
                    + self._support_entry_effects(state), "voice_open_pending_activity", clear_audio=True)
            state.expected_inputs = ["button", "speech", "handset_down"]
            return self._decision(state, [{"type": "capture_open"}, {"type": "lighting_preset", "preset": preset}], "voice_open_pending_activity", clear_audio=True)
        return None

    def quiet_menu_expires_to_idle(self, state: CanonicalState | None) -> bool:
        return bool(self.exhibition_mode and state is not None and state.handset == "down"
                    and state.silent_mode and state.interaction_route == "panel"
                    and state.profile_status == "anonymous" and not state.profile_ref
                    and not state.identity_request_id and state.safety_severity == "none"
                    and not state.support_alert_kind and not state.non_critical_alert_kind
                    and state.mode in QUIET_EXPIRABLE_MENU_MODES)

    def _start_silent_session(self, state: CanonicalState, monotonic_now: float, *, reason: str) -> dict[str, Any]:
        if (self.optional_identity and state.profile_status == "identified"
                and state.identity_expires_monotonic is not None
                and monotonic_now >= state.identity_expires_monotonic):
            self.clear_identity(state)
        state.interaction_route = "panel"
        state.silent_mode = True
        state.interaction_idle = False
        state.identity_ready_deadline = None
        state.silent_hold_active = False
        state.silent_hold_started_monotonic = None
        state.silent_hold_next_deadline = None
        state.silent_hold_step = 0
        state.mode = "menu_ready" if self.exhibition_mode else "root_menu"
        state.substate = None
        state.expected_inputs = ["button", "handset_up"]
        state.state_version += 1
        return self._decision(state, [
            {"type": "lighting_wave_intent", "pattern": "silent_menu_fill", "source": "canonical", "stage_ms": 60},
            {"type": "lighting_preset", "preset": "ROOT_MENU"},
            {"type": "audio_stop"},
            {"type": "capture_close"},
        ], reason, clear_audio=True)

    @staticmethod
    def _record_non_critical_alert(state: CanonicalState, kind: str) -> None:
        episode_id = f"{state.session_id}:{kind}"
        if state.non_critical_alert_episode_id == episode_id:
            return
        state.non_critical_alert_episode_id = episode_id
        state.non_critical_alert_kind = kind
        state.non_critical_alert_seq += 1

    @staticmethod
    def _ambiguous_bare_distress(text: str | None) -> str | None:
        clean = " ".join(re.sub(r"[?!.,…:;«»\"'()]+", " ", str(text or "")).split()).casefold()
        if not clean:
            return None
        if re.fullmatch(r"(?:мишка\s+)?(?:мне\s+)?(?:сейчас\s+)?(?:очень\s+)?больно", clean):
            return "pain"
        if re.fullmatch(r"(?:мишка\s+)?(?:мне\s+)?(?:сейчас\s+)?(?:очень\s+)?страшно", clean):
            return "fear"
        return None

    def _enter_local_safety(self, state: CanonicalState, *, severity: str,
                            reason: str, guidance: bool = True) -> dict[str, Any]:
        state.mode = "safety_stop"
        state.safety_severity = severity
        if reason in {"help_requested", "urgent_safety"}:
            state.support_alert_kind = reason
        state.expected_inputs = ["handset_down", "reset"]
        state.pending_tool = state.pending_mode = state.support_question_kind = None
        state.active_story_id = state.active_game_id = None
        state.welcome_status = "cancelled"
        state.welcome_t0_monotonic = state.welcome_deadline_monotonic = None
        state.dialogue_memory.clear()
        state.state_version += 1
        effects = [{"type": "audio_stop"}, {"type": "capture_close"},
                   {"type": "lighting_preset", "preset": "SAFE_STOP"}]
        if guidance:
            effects.append({"type": "speak", "phrase_id": "PHRASE_091"})
        return self._decision(state, effects, reason, clear_audio=True)

    def _finish_local_safety(self, state: CanonicalState, event: CanonicalEvent,
                             *, panel_end: bool = False) -> dict[str, Any]:
        prior_deadline = state.welcome_deadline_monotonic
        fresh = self._new_state(state.session_id, None)
        fresh.handset = "down" if event.event_type == "HandsetPlaced" else state.handset
        fresh.interaction_route = None
        fresh.mode = "session_closed" if panel_end or fresh.handset == "up" else "idle"
        fresh.expected_inputs = ["handset_up"] if fresh.handset == "down" else ["handset_down"]
        fresh.state_version = state.state_version + 1
        fresh.last_sequence_by_source = dict(state.last_sequence_by_source)
        fresh.seen_correlations = set(state.seen_correlations)
        self.sessions[state.session_id] = fresh
        return self._decision(fresh, [
            {"type": "audio_stop"}, {"type": "capture_close"},
            {"type": "welcome_timer_cancelled", "deadline_monotonic": prior_deadline},
            {"type": "exhibition_effects_cancelled"}, {"type": "identity_cleared"},
            {"type": "standby_started"} if fresh.handset == "down" else {"type": "lighting_dark"},
        ], "soft_end" if panel_end else "local_safety_closed",
            reset_session=not panel_end, clear_audio=True)

    def _help_entry(self, state, *, origin=None, question="listen"):
        """Open a conversation, not a yes/no questionnaire or an alarm."""
        if origin:
            state.support_alert_kind = origin
            state.activity_return_mode = None
            state.voice_retry_count = 0
            state.pending_initiative = None
            state.pending_game_offer = state.game_offer_id = None
            state.game_offer_ready = False
        state.support_question_kind = question
        if not state.audio_open:
            state.expected_inputs = ["button_7", "handset_up"]
            return [{"type": "visual", "view": "lift_handset"}]
        state.expected_inputs = ["button_5", "button_7", "speech", "handset_down"]
        state.dialogue_memory.touch(self.now())
        return [{"type": "capture_open"}, self._dialogue_prompt(*HELP_PROMPTS[question])]

    def _leave_help(self, state, now):
        state.root_menu_back_guard_until = now + 0.65
        state.activity_return_mode = None
        return self._activity_back(state, "help_back")

    def _help_answer(self, state, intent, text, now):
        # Mandatory safety/explicit adult-request handling runs before this.
        # A bare 'yes' has nothing to confirm in an open-ended conversation.
        from .s2s import dialogue_exit_requested
        from .voice_controls import command_text
        from .canonical_services import wellbeing_reassurance
        from .voice_controls import explicit_root_requested
        if intent == "wellbeing_listen":
            return self._session_action_noop(state, "help_listening")
        if (intent == "wellbeing_back" or dialogue_exit_requested(text)
                or explicit_root_requested(text) or wellbeing_reassurance(text, "listen")):
            return self._leave_help(state, now)
        if intent == "wellbeing_repeat":
            return self._repeat_wellbeing_question(state)
        if not command_text(text):
            return self._repeat_wellbeing_question(state, question="clarify")
        question = intent.removeprefix("wellbeing_")
        if intent.startswith("wellbeing_") and question in HELP_PROMPTS:
            return self._repeat_wellbeing_question(state, question=question)
        # Share through the existing validated voice path, not through the
        # story/interest collector. Never downgrade a prior concern to sharing.
        if state.non_critical_alert_kind not in {"child_complaint", "ambiguous_distress"}:
            self._record_non_critical_alert(state, "help_shared")
        state.mode = "support_intake"
        state.support_question_kind = "sharing"
        state.state_version += 1
        state.expected_inputs = ["speech", "button_7", "handset_down"]
        state.dialogue_memory.touch(self.now())
        information = self._dialogue_information_effect(state, text)
        return self._decision(state, [
            {"type": "audio_stop"}, {"type": "capture_close"},
            {"type": "lighting_preset", "preset": "SUPPORT"},
            information or {"type": "bounded_dialogue_turn", "intent": "free_speech"},
        ], "help_conversation", clear_audio=True)

    def _personal_welcome_menu(self, state, reason):
        state.mode = "exhibition_menu_tutorial_prompt"
        state.expected_inputs = ["audio_completed", "handset_down"]
        state.menu_prompt_after_wave = True
        state.state_version += 1
        return self._decision(state, [{"type": "capture_close"}, {"type": "audio_stop"},
            {"type": "speak", "phrase_id": "PHRASE_007"}], reason, clear_audio=True)

    @staticmethod
    def _game_lighting(engine: GameState | None) -> dict[str, Any]:
        challenge = current_challenge(engine) if engine else None
        buttons = list(desired_buttons(engine)) if engine else []
        effect = {"type": "lighting_preset", "preset": "GAME_OUTPUT",
                  "buttons": buttons,
                  "display":getattr(challenge, 'display', 'digits') if challenge else 'colors'}
        if engine and engine.game_id == "press_together" and len(buttons) >= 2:
            effect["pattern"] = "simultaneous"
        if engine and engine.game_id == "free_lights":
            effect["buttons"] = list(engine.painted or range(1, 8))
            effect["display"] = "colors" if engine.painted else "digits"
        if engine and engine.game_id == "repeat_pattern" and engine.phase == "playing" and engine.answer_index:
            # Keep the last confirmed tap visible until the next step in both
            # silent and voice modes. Seven commits on release, so no unconfirmed tap reveals a cue.
            last = engine.pattern[engine.answer_index - 1]
            effect["collected"] = [last]
            # The selectable color frame stays steady. The last accepted
            # numeral alone changes; releasing the key must not flash every
            # other candidate off/on or reset their hardware fades.
        if engine and engine.quiet_start:
            if engine.game_id == "find_pair" and engine.found:
                effect["collected"] = list(engine.found)
            elif engine.game_id == "press_together":
                anchors = [b for b in buttons if b in dict(engine.down_times)]
                if len(anchors) == 1:
                    effect["steady"] = anchors
        if engine and engine.waiting_quiet_first_frame and engine.phase == 'demonstrate' and not buttons:
            effect["initial_quiet_sequence_lead"] = True
        return effect

    def _game_exit(self, state: CanonicalState, reason: str, *, preserve_output: bool = False, to_stories: bool = False) -> dict[str, Any]:
        engine = state.game_engine_state
        if engine is not None:
            state.game_progress[engine.game_id] = max(
                state.game_progress.get(engine.game_id, 0), getattr(engine, 'level', 0))
        returning = (state.game_return_mode == "bear_dialogue" or state.activity_return_mode == "bear_dialogue") and state.interaction_open
        return_to_game_menu = state.game_return_mode == "game_menu" and not returning
        target_mode = "bear_dialogue" if returning else "game_menu" if return_to_game_menu else "root_menu"
        if to_stories:
            target_mode = "fixed_story_menu"
        ask_about_game = False
        if (engine is not None and reason in GAME_MEMORY_EXIT_REASONS and state.safety_severity == "none"
                and isinstance(engine.run_id, str) and GAME_MEMORY_RUN_ID.fullmatch(engine.run_id)):
            result = {"game_id": engine.game_id, "run_id": engine.run_id, "terminal_reason": reason,
                "caller": target_mode, "feedback_question_issued": False}
            if (engine.game_id not in {"free_lights", "visual_free_play"}
                    and type(engine.round) is int and 0 <= engine.round <= GAME_MEMORY_MAX_ROUNDS):
                result["completed_rounds"] = engine.round
                ask_about_game = returning and not preserve_output and not to_stories and engine.round > 0
            result["feedback_question_issued"] = ask_about_game
            state.dialogue_memory.touch(self.now())
            state.dialogue_memory.last_game = result
        state.mode, state.active_game_id = target_mode, None
        if target_mode in {"root_menu", "menu_ready"}:
            state.root_menu_back_guard_until = self.monotonic_now() + 0.65
        state.game_return_mode = None
        state.activity_return_mode = "bear_dialogue" if to_stories and returning else None
        state.game_audio_stage = "idle"
        state.game_intro_mode = "full"
        state.game_prompt_is_hint = False
        state.game_prompt_audible = False
        state.game_prompt_retry_count = 0
        state.game_target = None
        state.game_parameters = {}
        state.selected_menu_button = None
        state.scene_menu_held = []
        state.expected_inputs = (["speech", "button_7", "handset_down"] if returning else
                                 [f"button_{i}" for i in range(1, 8)] + ["handset_down"])
        state.state_version += 1
        preset = "STORY_MENU" if to_stories else "BEAR_DIALOGUE" if returning else "GAME_MENU" if return_to_game_menu else "ROOT_MENU"
        effects = ([] if preserve_output else [{"type":"audio_stop"}, {"type":"capture_close"}]) + [{"type":"game_exit"},
                   {"type":"lighting_preset","preset":preset}]
        if returning and not preserve_output and not to_stories:
            effects.append(self._dialogue_prompt("DIALOGUE_RETURN",
                "Как тебе игра? Чтобы вернуться в меню, нажми стрелочку." if ask_about_game
                else DEFAULT_DIALOGUE_RETURN))
        elif returning and preserve_output:
            effects.append({"type": "capture_open"})
        elif reason == "word_game_finished" and not preserve_output:
            effects.append(self._dialogue_prompt("DIALOGUE_FINISH", "Хорошо поиграли! Теперь можно выбрать другое занятие."))
        elif reason == "game_completed" and state.interaction_open and not return_to_game_menu:
            effects.append({"type": "speak", "phrase_id": "PHRASE_028"})
        if to_stories:
            state.scene_menu_phase = "idle"
            reason = "voice_open_activity"
        return self._decision(state, effects, reason, clear_audio=True)

    @staticmethod
    def _dialogue_prompt(content_id: str, text: str) -> dict[str, Any]:
        return {"type": "dialogue_prompt", "content_id": content_id, "text": text}

    @staticmethod
    def _next_praise(state: CanonicalState, *, label: str | None = None) -> str:
        candidates = list(PRAISE_PHRASES)
        if label and isinstance(label, str) and len(label) <= 24:
            clean = label.strip().lower()
            candidates = [f"Точно, {clean}!", "Верно!", f"Правильно, {clean}!", "Получилось!", "Отлично!", "Здорово получилось!", "Молодец!"]
        idx = 0
        if state.last_praise_text in candidates:
            idx = (candidates.index(state.last_praise_text) + 1) % len(candidates)
        phrase = candidates[idx]
        state.last_praise_text = phrase
        return phrase

    def _dialogue_recovery(self, state, reason, *, unclear_input=False, boundary=None):
        if state.active_audio_id in {'PHRASE_104', 'PHRASE_074', 'DIALOGUE_RECOVERY'} and state.playback_lease:
            return self._session_action_noop(state, 'dialogue_recovery_waiting')
        can_return = 'button_7' in state.expected_inputs and state.activity_return_mode != 'bear_dialogue'
        state.dialogue_recovery_count = min(3, state.dialogue_recovery_count + 1)
        state.expected_inputs = ['speech', 'button_5', 'button_7', 'handset_down']
        state.state_version += 1
        effects = [{'type': 'audio_stop'}, {'type': 'capture_open'},
                   {'type': 'lighting_preset', 'preset': 'BEAR_DIALOGUE' if state.mode == 'bear_dialogue' else 'SUPPORT'}]
        redirect = None
        if (boundary and state.mode == 'bear_dialogue' and state.safety_severity == 'none'
                and reason == 'blocked_input' and state.dialogue_recovery_count <= 2):
            from .dialogue_boundary import boundary_line
            redirect = boundary_line(boundary.get('boundary'), boundary.get('subject'),
                                     young=state.age_band == '1-3', again=state.dialogue_recovery_count == 2)
        if redirect:
            effects.append(self._dialogue_prompt('DIALOGUE_RECOVERY', redirect))
            result = 'dialogue_role_boundary'
        elif reason in {'asr_retry', 'oversized_input'} and state.dialogue_recovery_count <= 2:
            text = 'Я не расслышал.' if reason == 'asr_retry' else 'Попробуем по частям.'
            if state.dialogue_recovery_count == 2:
                text = 'Можно повторить.' + (' Стрелочка вернёт в меню.' if can_return else '')
            effects.append(self._dialogue_prompt('DIALOGUE_RECOVERY', text))
            result = 'dialogue_recovery_prompt'
        elif state.dialogue_recovery_count == 1:
            effects.append({'type': 'speak', 'phrase_id': 'PHRASE_074' if unclear_input else 'PHRASE_104'})
            result = 'input_safety_retry' if unclear_input else 'dialogue_fallback'
        elif state.dialogue_recovery_count == 2:
            back = 'назад' if state.activity_return_mode == 'bear_dialogue' else 'в меню'
            if unclear_input:
                text = 'Скажи короткий вопрос. Или выбери занятие кнопкой.'
            elif reason in {'blocked_input', 'safety_signal', 'unknown_topic', 'oversized_input'}:
                text = 'Давай выберем другую тему. Можно поговорить об играх или сказках.'
            else:
                text = 'Попробуй задать короткий вопрос. Можно выбрать другое занятие кнопкой.'
            if state.age_band == '1-3':
                text = 'Скажи коротко.' if unclear_input else 'Попробуем другой вопрос.'
            guide = ('В меню — нажми стрелочку.' if state.age_band == '1-3'
                     else f'Нажми стрелочку, чтобы вернуться {back}.')
            effects.append(self._dialogue_prompt('DIALOGUE_RECOVERY', text + ' ' + guide))
            result = 'dialogue_recovery_prompt'
        else:
            result = 'dialogue_recovery_listening'
        return self._decision(state, effects, result, clear_audio=True)

    def _support_entry_effects(self, state: CanonicalState) -> list[dict[str, Any]]:
        if state.mode != "support_intake" or not is_information_dialogue(state.mode, state.safety_severity) or not state.audio_open:
            return []
        state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
        back = "назад" if state.activity_return_mode == "bear_dialogue" else "в меню"
        return [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "capture_open"},
            self._dialogue_prompt("DIALOGUE_INTRO", f"Давай поговорим. Чтобы вернуться {back}, нажми стрелочку.")]

    def _start_support_conversation(self, state, choice, *, current_question=None):
        from .clinic_content import (ASK_INTRO, TELL_INTRO, DIRECT_ASK_INTRO, DIRECT_TELL_INTRO, clinic_intro)
        guided = state.mode == 'support_menu'
        state.mode = 'bear_dialogue'
        state.activity_return_mode = None
        state.pending_initiative = None
        state.pending_game_offer = state.game_offer_id = None
        state.game_offer_ready = False
        state.support_question_kind = None
        # A question already supplied by voice is not an opt-in for later turns.
        state.support_conversation_choice = None if current_question else choice
        state.state_version += 1
        state.expected_inputs = ['speech', 'button_7', 'handset_down']
        state.dialogue_memory.touch(self.now())
        effects = [{'type':'audio_stop'}, {'type':'capture_close'},
            {'type':'lighting_preset','preset':'BEAR_DIALOGUE'}, {'type':'capture_open'}]
        if current_question:
            effects.append(self._dialogue_information_effect(state, current_question) or
                           {'type': 'bounded_dialogue_turn', 'intent': 'free_speech'})
        else:
            effects.append(self._dialogue_prompt('CLINIC_INTRO' if choice == 'clinic' else 'DIALOGUE_INTRO',
                {'clinic':clinic_intro(state.accessibility_policy.get('content_constraints', ())),
                 'tell': TELL_INTRO if guided else DIRECT_TELL_INTRO,
                 'ask': ASK_INTRO if guided else DIRECT_ASK_INTRO}[choice]))
        return self._decision(state, effects, 'support_conversation_started', clear_audio=True)

    def _activity_back(self, state, reason):
        self._finish_story_memory(state, 'cancelled')
        returning = state.activity_return_mode == "bear_dialogue" and state.interaction_open
        state.mode = "bear_dialogue" if returning else "root_menu"
        state.activity_return_mode = None
        state.active_story_id = None
        state.story_checkpoint_confirmed = False
        state.dialogue_memory.story_checkpoint = None
        state.state_version += 1
        state.expected_inputs = (["speech", "button_7", "handset_down"] if returning else
                                 [f"button_{i}" for i in range(1, 8)] + ["handset_down"])
        effects = [{"type":"audio_stop"}, {"type":"capture_close"},
                   {"type":"lighting_preset", "preset":"BEAR_DIALOGUE" if returning else "ROOT_MENU"}]
        if reason == "personal_story_playback_failed":
            effects.append({"type": "speak", "phrase_id": "PHRASE_080"})
        elif returning:
            effects.append(self._dialogue_prompt("DIALOGUE_RETURN", DEFAULT_DIALOGUE_RETURN))
        return self._decision(state, effects, reason, clear_audio=True)

    def _begin_story_memory(self, state, story_id, kind, title=None):
        self._finish_story_memory(state, 'cancelled')
        state._story_memory_owner = {
            'story_id': story_id, 'kind': kind,
            'caller': 'bear_dialogue' if state.activity_return_mode == 'bear_dialogue' else 'root_menu',
            'playback_started': False, 'playback_completed': False,
            **({'title': title} if isinstance(title, str) and title.strip() else {}),
        }

    def _finish_story_memory(self, state, outcome, *, completed=False):
        owner = getattr(state, '_story_memory_owner', None)
        if owner is None:
            return
        state._story_memory_owner = None
        if state.safety_severity != 'none' or not state.interaction_open:
            return
        current_started = bool(owner.get('current_lease_started') or (
            state.active_audio_id == state.active_story_id and state.audio_status == 'playing'
            and owner.get('playback_lease') == state.playback_lease))
        started = bool(owner['playback_started'] or current_started)
        state.dialogue_memory.last_story = {
            **{key: value for key, value in owner.items() if key not in {'playback_lease', 'current_lease_started'}},
            'outcome': outcome, 'playback_started': started,
            'playback_completed': bool(completed and current_started),
        }
        state.dialogue_memory.touch(self.now())

    def _voice_root_selection(self, state, intent, text=None):
        if intent in {'open_tell_mishka','open_ask_mishka','ask_mishka_now'}:
            if state.handset != 'up' or not state.audio_open:
                return self._decision(state, [], 'voice_requires_handset')
            return self._start_support_conversation(state,
                'tell' if intent == 'open_tell_mishka' else 'ask',
                current_question=text if intent == 'ask_mishka_now' else None)
        targets = {
            'open_game_menu': ('game_menu', 'GAME_MENU'),
            'open_fixed_story_menu': ('fixed_story_menu', 'STORY_MENU'),
            'open_personal_story_theme': ('personal_story_theme', 'PERSONAL_STORY'),
            'open_bear_dialogue': ('bear_dialogue', 'BEAR_DIALOGUE'),
            'open_support_intake': ('support_intake', 'SUPPORT'),
            'open_support_menu': ('support_menu', 'SUPPORT'),
            'open_wellbeing_check': ('wellbeing_check', 'HELP'),
            'open_schedule_weather': ('schedule_weather', 'SCHEDULE_WEATHER'),
        }
        if intent not in targets:
            return None
        if state.handset != 'up' or not state.audio_open:
            return self._decision(state, [], 'voice_requires_handset')
        prev_mode = state.mode
        if targets[intent][0] == 'bear_dialogue':
            state.activity_return_mode = None
        elif prev_mode == 'bear_dialogue' or state.activity_return_mode == 'bear_dialogue' or state.game_return_mode == 'bear_dialogue':
            state.activity_return_mode = 'bear_dialogue'
        state.active_story_id = state.active_game_id = None
        state.game_engine_state = None
        state.mode, preset = targets[intent]
        state.scene_menu_phase = 'idle'
        state.pending_game_offer = state.game_offer_id = None
        state.game_offer_ready = False
        state.pending_initiative = None
        state.selected_menu_button = None
        state.menu_pressed_buttons = []
        state.state_version += 1
        state.expected_inputs = ['speech', 'button_7', 'handset_down']
        effects = [{'type': 'audio_stop'}, {'type': 'capture_close'},
                   {'type': 'lighting_preset', 'preset': preset}]
        if state.mode == 'bear_dialogue':
            state.dialogue_memory.touch(self.now())
            effects.extend([{'type': 'capture_open'}, self._dialogue_prompt(
                'DIALOGUE_INTRO', self.chat_invitations.select(state, text))])
        elif state.mode == 'support_intake':
            effects.extend(self._support_entry_effects(state))
        elif state.mode == 'wellbeing_check':
            effects.extend(self._help_entry(state, origin="help_voice"))
        return self._decision(state, effects, 'voice_open_activity', clear_audio=True)

    def _root_menu_prompt(self, state):
        from .scene_menus import section_prompt
        return (section_prompt(state.mode) if state.root_menu_entered or state.root_menu_heard else
                {'type': 'speak', 'phrase_id': 'PHRASE_008'})

    def _voice_direct_catalogue_launch(self, state, text: str, monotonic_now: float):
        """Allow direct voice game/story selection from root_menu and cross-submenu jumps."""
        if not text or not text.strip() or state.handset != 'up' or not state.audio_open:
            return None
        from .activity_requests import current_request_evidence
        from .menu_content import catalogue_choice
        if state.mode == "game_active" and state.active_game_id == "word_game":
            # A valid answer (e.g. "телефон") can also be a catalogue title.
            # Explicit requests still use the existing navigation path.
            from .word_game import noun
            if noun(text, state.age_band)[0] is not None:
                return None
        root_scope = state.mode in {'root_menu', 'menu_ready'}
        # In game_menu / fixed_story_menu, same-menu selection stays inside _scene_menu_answer
        # so scene_menu_answers and stale-descriptor checks behave consistently.
        named_game = None
        if state.mode != 'game_menu' and current_request_evidence(text, 'offer_game'):
            named_game = catalogue_choice(text, 'game_menu', state.age_band,
                                          game_specs=IMMERSIVE_GAME_SPECS, dialogue_context=root_scope)
        named_story = None
        if state.mode != 'fixed_story_menu' and (current_request_evidence(text, 'play_story') or ('?' not in text and not root_scope)):
            named_story = catalogue_choice(text, 'fixed_story_menu', state.age_band,
                                           stories=self.stories, dialogue_context=root_scope)
        if ((named_game is not None or named_story is not None)
                and state.mode == 'game_active' and state.active_game_id in {'quiz', 'odd_one_out'}
                and state.game_engine_state is not None
                and current_challenge(state.game_engine_state) is not None
                and self._match_game_voice_button(state.game_engine_state, text) is not None):
            # An actually offered answer (even a wrong answer or an early
            # reply) belongs to its current question, not a coincident story
            # title. Let the existing prompt/answer owner decide when to score.
            # Explicit story requests are not question-answer matches.
            return None
        if named_game is not None and named_story is not None:
            return None
        if named_game is not None:
            from_dialogue = state.activity_return_mode == 'bear_dialogue' or state.game_return_mode == 'bear_dialogue'
            state.scene_menu_phase = 'ready'
            state.pending_game_offer = state.game_offer_id = None
            state.pending_initiative = None
            state.activity_return_mode = 'bear_dialogue' if from_dialogue else None
            return self._start_game(state, named_game, monotonic_now, from_dialogue=from_dialogue)
        if named_story is not None:
            from_dialogue = state.activity_return_mode == 'bear_dialogue' or state.game_return_mode == 'bear_dialogue'
            state.scene_menu_phase = 'ready'
            state.pending_game_offer = state.game_offer_id = None
            state.pending_initiative = None
            state.activity_return_mode = 'bear_dialogue' if from_dialogue else None
            return self._start_fixed_story(state, named_story)
        return None

    def _repeat_wellbeing_question(self, state, *, question=None):
        if question is None:
            question = state.support_question_kind if state.support_question_kind in HELP_PROMPTS else "listen"
        if not state.audio_open:
            return self._session_action_noop(state, "support_handset_required")
        state.state_version += 1
        return self._decision(state, [{"type": "audio_stop"},
            *self._help_entry(state, question=question)], "wellbeing_repeat", clear_audio=True)

    def _dialogue_information_effect(self, state, text, followup=None):
        from .canonical_services import dialogue_information_request
        kind, reply = dialogue_information_request(text)
        if reply:
            return self._dialogue_prompt('DAY_CLARIFY', reply)
        if kind or followup:
            return self._information_effect(state, kind or followup)
        return None

    def _information_effect(self, state, kind, *, button_choice=False):
        kind = self._day_kind(state, kind)
        # Only a menu button can retain authority for the configured weather point.
        if state.mode == 'schedule_weather' and not state.audio_open:
            state.pending_tool = kind
            return {'type': 'visual', 'view': 'information_audio_required'}
        state.pending_tool = None
        if is_information_dialogue(state.mode, state.safety_severity):
            state.dialogue_information_kind = kind
        return {'type':'typed_info_request', 'kind':kind}

    def _request_story_topic(self, state, *, clarifying: bool = False):
        from .scene_menus import STORY_TOPIC_PROMPT, STORY_TOPIC_CLARIFY_PROMPT
        state.state_version += 1
        state.substate = 'individual_story_topic'
        if not state.audio_open:
            state.pending_mode, state.mode = 'personal_story_topic', 'awaiting_handset'
            return self._decision(state, [], 'story_topic_audio_required', clear_audio=True)
        state.scene_menu_phase = 'ready'
        if not getattr(self, 'personal_story_individual_capable', False):
            state.substate = None
            return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                self._dialogue_prompt('DIALOGUE_FINISH', 'Сейчас свою сказку придумать не получается. Выбери готовую историю.')],
                'personal_story_individual_unavailable', clear_audio=True)
        prompt_text = (STORY_TOPIC_CLARIFY_PROMPT if clarifying else STORY_TOPIC_PROMPT)
        return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
            self._dialogue_prompt('PERSONAL_STORY_TOPIC', prompt_text)],
            'personal_story_topic_requested', clear_audio=True)

    @staticmethod
    def _story_starting_acknowledgement(custom_topic: str, *, spoken_name: str | None = None) -> str:
        """Speak the child's topic naturally ('меня' -> 'тебя', single nominative noun -> accusative)."""
        spoken = str(custom_topic or "").strip()
        spoken = re.sub(r"\bсо\s+мной\b", "с тобой", spoken, flags=re.I)
        spoken = re.sub(r"\bобо\s+мне\b", "о тебе", spoken, flags=re.I)
        spoken = re.sub(r"\b(?:меня|себя)\b", "тебя", spoken, flags=re.I)
        words = spoken.split()
        from .word_game import _morphology
        try:
            morph = _morphology()
            if morph is None:
                return (f"Хорошо, {spoken_name}, придумаю такую сказку." if spoken_name
                        else "Хорошо, придумаю такую сказку.")
            # A requested event is not a noun phrase. Do not speak
            # «сказку про кот летает» or adopt the child's first-person roles.
            if len(words) > 1 and morph:
                parses = [morph.parse(word) for word in words]
                finite = any(p and p[0].is_known and p[0].tag.POS == "VERB" for p in parses)
                # Only test the head noun phrase before an embedded
                # preposition. «ёжика по имени Рома» is already natural;
                # the dative after «по» is not governed by our «про».
                head_end = next((i for i, word in enumerate(words) if i and word.casefold() in
                                 {"по", "с", "со", "в", "во", "на", "у", "к", "из", "для",
                                  "о", "об", "от", "до", "без", "возле", "около"}), len(words))
                wrong_case = any(
                    ((known := [p for p in variants if p.is_known and p.tag.POS in {"NOUN", "ADJF"}])
                     and variants[0].tag.POS in {"NOUN", "ADJF"}
                     and not any(p.tag.case == "accs" for p in known))
                    for variants in parses[:head_end]
                )
                if finite or wrong_case:
                    return (f"Хорошо, {spoken_name}, придумаю такую сказку." if spoken_name
                            else "Хорошо, придумаю такую сказку.")
            if len(words) == 1 and re.fullmatch(r"[А-Яа-яЁё-]+", words[0]) and morph:
                parses = [p for p in morph.parse(words[0]) if p.is_known and p.tag.POS == "NOUN"]
                if parses and not any(p.tag.case == "accs" for p in parses):
                    accs_forms = {form.word for p in parses if (form := p.inflect({"accs"})) is not None}
                    if len(accs_forms) == 1:
                        spoken = next(iter(accs_forms))
        except (ImportError, OSError, AttributeError, ValueError):
            pass
        if spoken_name:
            return f"Хорошо, {spoken_name}, придумаю сказку про {spoken}."
        return f"Хорошо, придумаю сказку про {spoken}."

    def _request_personal_story(self, state, theme, *, button=None, reason="personal_story_requested",
                                custom_topic=None, spoken_guest_name=None):
        ack_name = None
        if spoken_guest_name and state.profile_status != "identified":
            clean_name = normalize_exhibition_name(f"Меня зовут {spoken_guest_name}")
            if clean_name:
                self._store_exhibition_name(state, clean_name, self.now())
                ack_name = clean_name
        selected = next((item for item in state.personal_story_selection if item['id'] == theme), None)
        self._begin_story_memory(state, 'PERSONAL_STORY', 'authored',
                                 custom_topic or (selected.get('title') if selected else None))
        state.state_version += 1
        if not state.audio_open:
            state.pending_story_theme = theme
            state.pending_mode, state.mode = "personal_story_generating", "awaiting_handset"
            state.expected_inputs = ["handset_up", "button_7"]
            return self._decision(state, [{"type": "visual", "view": "lift_handset"}], "story_audio_required")
        state.mode, state.substate = "personal_story_generating", 'story_requested'
        local = bool(selected and not custom_topic)
        from .story_creative_context import eligible_story_motifs
        session_notes = eligible_story_motifs(state.dialogue_memory)
        brief = {"age_band": state.age_band, "theme": theme,
            "catalogue_story_id": theme if any(item["id"] == theme for item in state.personal_story_selection) else None,
            "custom_topic": custom_topic,
            "session_context": session_notes,
            "forbidden_topics": ["diagnosis", "treatment", "real_schedule", "secrets"],
            "content_constraints": list(state.accessibility_policy.get("content_constraints", ()))}
        if local:
            brief['force_local_catalog'] = True
        state.expected_inputs = ['button_5', 'button_7', 'handset_down']
        if not local:
            state.expected_inputs.append('audio_completed')
        return self._decision(state, [{'type': 'audio_stop'},
            # Replace the chooser immediately, before voice or model latency.
            {"type": "lighting_wave_intent", "pattern": "story_preparing_wave", **({"button_id": button} if button else {})},
            *([] if local else ([self._dialogue_prompt('PERSONAL_STORY_STARTING', self._story_starting_acknowledgement(custom_topic, spoken_name=ack_name))] if custom_topic else [{'type': 'speak', 'phrase_id': 'PHRASE_079'}])),
            {"type": "generate_personal_story", "brief": brief}], reason)

    def _start_fixed_story(self, state, story_id):
        from .menu_content import catalogue_items
        available = dict(catalogue_items('fixed_story_menu', state.age_band, stories=self.stories))
        verified = self.stories.get_verified(story_id) if story_id in available else None
        if verified is None:
            return self._decision(state, [{"type":"content_blocked", "story_id":story_id},
                {"type":"speak", "phrase_id":"PHRASE_080"}], "fixed_story_blocked", clear_audio=True)
        # Retain only the public slots the child could have heard before
        # playback. A fresh catalogue may reuse those numbers after a fault.
        state._recording_slots = tuple((i['slot'], i['id']) for i in state.scene_menu_descriptor.get('items', ()))
        self._begin_story_memory(state, story_id, 'recorded', available[story_id])
        state.active_story_id = story_id
        state.story_checkpoint_confirmed = False
        state.dialogue_memory.story_checkpoint = None
        state.state_version += 1
        if not state.audio_open:
            state.pending_mode, state.mode = 'fixed_story_playing', 'awaiting_handset'
            return self._decision(state, [{"type": "lighting", "elements": [14], "state": 1}, {"type": "visual", "view": "lift_handset"}], 'story_handset_required')
        state.mode = 'fixed_story_playing'
        state.expected_inputs = ['button_5','button_6','button_7','speech','handset_down']
        return self._decision(state, [{"type":"audio_stop"}, {"type":"capture_close"},
            {"type":"lighting_wave_intent", "pattern":"story_playback_wave", "groups":"story_playback", "source":"canonical", "loop":True, "stage_ms":620},
            {"type":"play_fixed_story", "story_id":story_id, "asset":verified['audio_file'], "duration_ms":verified['duration_ms']}],
            'fixed_story_started', clear_audio=True)

    def _finish_story_choice_wave(self, state):
        state.mode, state.substate = "fixed_story_menu", "story_choice_ready"
        state.expected_inputs = [f"button_{item}" for item in range(1, 6)] + ["button_7", "handset_down"]
        state.state_version += 1
        return self._decision(state, [{"type": "lighting_preset", "preset": "STORY_MENU"}],
                              "story_choice_wave_complete", clear_audio=True)

    @staticmethod
    def _confirmed_story_checkpoint(state):
        checkpoint = state.dialogue_memory.story_checkpoint
        return bool(state.story_checkpoint_confirmed and isinstance(checkpoint, dict)
                    and checkpoint.get('story_id') == state.active_story_id
                    and type(checkpoint.get('offset_ms')) is int and checkpoint['offset_ms'] >= 0)

    def _resume_paused_story(self, state):
        if state.public_story_checkpoint_pending:
            return self._decision(state, [], 'public_story_checkpoint_pending')
        if not self._confirmed_story_checkpoint(state):
            state.expected_inputs = ['button_7', 'handset_down']
            return self._decision(state, [], 'story_checkpoint_pending')
        state.state_version += 1
        if state.audio_status == 'failed' and state.audio_failure_code == 'story_announcement_unavailable':
            personal = state.active_story_id == 'PERSONAL_STORY'
            state.mode = 'personal_story_playing' if personal else 'fixed_story_playing'
            state.expected_inputs = ['button_6', 'button_7', 'handset_down']
            play = ({'type': 'play_personal_story', 'content_id': 'PERSONAL_STORY',
                     'checkpoint': state.dialogue_memory.story_checkpoint} if personal else
                    {'type': 'story_audio_resume', 'story_id': state.active_story_id,
                     'checkpoint': state.dialogue_memory.story_checkpoint})
            return self._decision(state, [{'type': 'lighting_wave_resume'}, play],
                                  'story_resumed_after_announcement_failure', clear_audio=True)
        state.mode = 'story_resume_announcement'
        state.expected_inputs = ['audio_completed', 'button_7', 'handset_down']
        return self._decision(state, [{'type': 'lighting_wave_resume'}, {'type': 'speak', 'phrase_id': 'PHRASE_064'}],
                              'story_resume_requested', clear_audio=True)

    @staticmethod
    def _game_intro_mode(state: CanonicalState, engine: GameState) -> str:
        # A past correct round count in the private, owned result is evidence
        # of actual experience. A raw level, age or menu selection is not.
        result = state.dialogue_memory.last_game
        if engine.game_id not in {"quiz", "word_game"} or engine.age_band == "1-3":
            return "full"
        if (not isinstance(result, dict) or result.get("game_id") != engine.game_id
                or not isinstance(result.get("run_id"), str) or not GAME_MEMORY_RUN_ID.fullmatch(result["run_id"])
                or type(result.get("completed_rounds")) is not int
                or not 2 <= result["completed_rounds"] <= GAME_MEMORY_MAX_ROUNDS
                or result.get("terminal_reason") not in {
                    "game_exited_by_long_button",
                    "word_game_finished" if engine.game_id == "word_game" else "game_completed"}):
            return "full"
        return "brief_exit_known" if result["terminal_reason"] == "game_exited_by_long_button" else "brief"

    def _start_game(self, state: CanonicalState, game_id: str, now: float, selection_button: int = 0,
                    *, from_dialogue: bool = False) -> dict[str, Any]:
        from_dialogue = from_dialogue or state.activity_return_mode == "bear_dialogue"
        selected = next((spec for spec in ALL_GAME_SPECS if spec.game_id == game_id), None)
        if selected is None:
            return self._decision(state, [], "game_unavailable")
        if not state.audio_open and selected.game_id in {"quiz", "odd_one_out", "word_game"}:
            state.pending_mode = "game_active"
            state.pending_game_id = selected.game_id
            state.mode = "awaiting_handset"
            state.expected_inputs = ["handset_up", "button_7"]
            state.state_version += 1
            return self._decision(state, [{"type": "lighting", "elements": [14], "state": 1}, {"type": "visual", "view": "lift_handset"}], "game_handset_required")
        if state.mode != "game_menu":
            state.game_entry_seed = uuid.uuid4().int & ((1 << 63) - 1)
        game_seed = state.game_entry_seed
        if selected.game_id in {"quiz", "odd_one_out"}:
            game_seed = state.question_deck_seeds.setdefault(selected.game_id, game_seed)
        elif selected.game_id == "repeat_pattern" and not state.audio_open:
            # Keep a visit-local starter deck while menu entries themselves
            # continue to receive fresh seeds for other activities. Only actual
            # completed rounds advance this deck; no inferred child ability.
            if state.quiet_pattern_seed is None:
                state.quiet_pattern_seed = game_seed
            game_seed = state.quiet_pattern_seed
        elif selected.game_id in {"find_pair", "press_together"} and not state.audio_open:
            # The actual earned round cursor crosses menu re-entry. Keep its
            # same private public-cue deck until the visit ends, rather than
            # reshuffling a half-finished cycle and repeating old pairs.
            game_seed = state.quiet_pair_seeds.setdefault(selected.game_id, game_seed)
        policy = policy_for_band(state.age_band)
        engine = start_game(selected.game_id, sequence=0, now=now, selection_button=selection_button,
            held_buttons=tuple(state.accepted_buttons_down), run_id=uuid.uuid4().hex,
            response_window_s=policy.game_response_window_ms / 1000., first_hint_s=policy.first_hint_after_seconds,
            hint_limit=policy.repeat_count, age_band=state.age_band,
            level=state.game_progress.get(selected.game_id, 0), seed=game_seed, immersive=True,
            quiet_start=not state.audio_open)
        if selected.game_id == "word_game":
            from .word_game import choose_opening
            if state.word_deck_seed is None:
                state.word_deck_seed = engine.seed
            word, state.word_openers_seen = choose_opening(state.word_deck_seed, state.word_openers_seen)
            engine = replace(engine, word_opener=word)
        quiet_sequence_start = selected.game_id == "repeat_pattern" and not state.audio_open
        if quiet_sequence_start:
            # Unlike the spoken path, initial quiet entry has no owned audio
            # terminal. Arm the same lead-in after its owned dark frame.
            engine = replace(begin_demonstration(engine, now), demonstration_deadline=None,
                             waiting_quiet_first_frame=True)
        state.game_return_mode = ("bear_dialogue" if from_dialogue
                                  else "game_menu" if state.mode == "game_menu"
                                  else None)
        state.game_engine_state = engine
        state.game_intro_mode = self._game_intro_mode(state, engine)
        state.quiz_rules_spoken = False
        state.game_audio_stage = "starting" if state.audio_open else "playing"
        if not state.audio_open:
            state.game_engine_state = finish_prompt(engine, now).state
        state.activity_return_mode = "bear_dialogue" if from_dialogue else None
        state.pending_game_offer = state.game_offer_id = None
        state.game_offer_ready = False
        state.mode, state.active_game_id = "game_active", selected.game_id
        state.expected_inputs = ["button", "handset_down", "handset_up"]
        state.game_target = None
        state.game_level = engine.level
        state.game_parameters = {"game_id": selected.game_id, "engineering_parameter": True,
                                 "session_progress": True, "automatic_exit": False}
        state.state_version += 1
        frame = self._game_lighting(engine)
        effects = [{"type": "audio_stop"}, {"type": "capture_close"}, frame,
                   {"type": "game_started", "game_id": selected.game_id}]
        if state.audio_open:
            effects.append({"type": "speak", "phrase_id": "PHRASE_020"})
        return self._decision(state, effects, "game_started", clear_audio=True)

    def _game_prompt(self, state: CanonicalState, text: str | None = None, feedback_id: str | None = None,
                     *, full_intro: bool = False) -> dict[str, Any]:
        engine = state.game_engine_state
        # Never assume a failed or interrupted initial prompt was heard.
        full_intro = full_intro or bool(engine and engine.round == 0 and text is None
            and state.game_audio_stage in {"prompt", "prompt_failed"} and state.quiz_rules_spoken)
        prompt = self.describe_game_prompt(state, text, feedback_id, full_intro=full_intro)
        # One initial recap only; prewarm uses describe_game_prompt without
        # consuming the flag, while retries and explicit repeats stay full.
        state.game_intro_mode = "full"
        state._game_prompt_completed = None
        state.game_audio_stage = "prompt"
        state.game_prompt_is_hint = prompt["is_hint"]
        state.game_prompt_audible = False
        if prompt["rules_intro"]:
            state.quiz_rules_spoken = True
        if feedback_id:
            prompt["feedback_text"] = self._next_praise(state)
        return prompt

    @staticmethod
    def describe_game_prompt(state: CanonicalState, text: str | None = None, feedback_id: str | None = None,
                             *, full_intro: bool = False) -> dict[str, Any]:
        """Preview the same public prompt without advancing play or consuming praise."""
        engine = state.game_engine_state
        challenge = current_challenge(engine)
        spec = next(item for item in ALL_GAME_SPECS if item.game_id == engine.game_id)
        from .word_game import introduction, opening_parts
        initial = engine.round == 0 and text is None
        compact = initial and not full_intro and state.game_intro_mode != "full"
        exit_known = compact and state.game_intro_mode == "brief_exit_known"
        word_prompt = introduction(engine.age_band, opening=engine.round == 0, word=engine.word_opener)
        word_opening = (opening_parts(engine.age_band, engine.word_opener)
                        if engine.game_id == "word_game" and initial else None)
        if compact and word_opening:
            rules = ("Играем на последнюю букву, без имён и повторов." if engine.age_band == "6-7"
                     else "Называй слова на последнюю букву, без повторов.")
            word_opening = (rules, word_opening[1])
            word_prompt = " ".join(word_opening)
        prompt = text or (challenge.prompt if challenge else {
            "free_lights":"Нажимай кнопки и смотри, как расходится свет.",
            "repeat_pattern":"Посмотри на огоньки. Потом повтори их порядок.",
            "catch_light":"Нажми кнопку с огоньком. Потом найди следующий огонёк.",
            "find_pair":"Горят два огонька. Нажми каждую из этих кнопок.",
            "press_together":"Горят два огонька. Нажми обе кнопки вместе.",
            "word_game": word_prompt,
        }.get(engine.game_id, "Выбери ответ."))
        answer_buttons = list(game_answer_buttons(engine))
        allowed = set(answer_buttons)
        is_hint = bool(text is not None and feedback_id is None)
        rules_intro = None
        if engine.game_id == "quiz" and text is None and (not state.quiz_rules_spoken or (initial and full_intro)):
            rules_intro = ("Выбери цвет или цифру. Для выхода удерживай стрелочку."
                           if exit_known else
                           "Выбери цвет или цифру. Чтобы выйти, удерживай стрелочку, пока не загорятся все кнопки."
                           if compact else
                           "Нажимай нужный цвет или цифру. А если захочешь выйти, удерживай стрелочку, пока не загорятся все кнопки.")
        exit_hint = (("Для выхода удерживай стрелочку." if exit_known else
                      "Чтобы выйти, удерживай стрелочку, пока не загорятся все кнопки." if compact else
                      "А если захочешь выйти, удерживай стрелочку, пока не загорятся все кнопки.")
                     if engine.game_id != "quiz" and initial else None)
        return {"type":"game_prompt", "content_id":"GAME_PROMPT", "game_id":engine.game_id,
            "challenge_id":challenge.id if challenge else None, "prompt":prompt,
            "rules_intro": rules_intro,
            "feedback_phrase_id": "GAME_PRAISE" if feedback_id else None,
            "feedback_text": None,
            "options":[item for item in challenge.options if item[0] in allowed] if challenge else [],
            "is_hint": is_hint,
            "phrase_id":(challenge.phrase_id if challenge else spec.instruction_phrase_id
                         if engine.game_id in {'free_lights','repeat_pattern'} else None) if text is None else None,
            "answer_buttons":answer_buttons,
            **({"word_opening_parts": word_opening} if word_opening else {}),
            "exit_hint": exit_hint,
            "display":(getattr(challenge, "display", "digits") if challenge
                       else ("colors" if engine.painted else "digits") if engine.game_id == "free_lights"
                       else "colors")}

    @staticmethod
    def _match_game_voice_button(engine: GameState, text: str) -> int | None:
        from .voice_controls import command_text
        normalized = command_text(text)
        if not normalized:
            return None
        allowed = set(game_answer_buttons(engine))
        if not allowed:
            return None
        num_words = {
            "1": 1, "один": 1, "одна": 1, "первый": 1, "первая": 1, "раз": 1,
            "2": 2, "два": 2, "две": 2, "второй": 2, "вторая": 2,
            "3": 3, "три": 3, "третий": 3, "третья": 3,
            "4": 4, "четыре": 4, "четвертый": 4, "четвёртый": 4, "четвертая": 4,
            "5": 5, "пять": 5, "пятый": 5, "пятая": 5,
            "6": 6, "шесть": 6, "шестой": 6, "шестая": 6,
            "7": 7, "семь": 7, "седьмой": 7, "седьмая": 7,
        }
        for number, forms in enumerate((
            "первый первая первую первое первого первой первому первым",
            "второй вторая вторую второе второго второй второму вторым",
            "третий третья третью третье третьего третьей третьему третьим",
            "четвертый четвертая четвертую четвертое четвертого четвертой четвертому четвертым",
            "пятый пятая пятую пятое пятого пятой пятому пятым",
            "шестой шестая шестую шестое шестого шестой шестому шестым",
            "седьмой седьмая седьмую седьмое седьмого седьмой седьмому седьмым",
        ), 1):
            num_words.update((form, number) for form in forms.split())
        # The answer owns the whole utterance, not a number mentioned inside
        # a refusal, quotation, story or competing alternatives.
        candidates = {normalized}
        value = normalized
        for _ in range(5):
            match = re.fullmatch(r'(?:(?:мой )?ответ|вариант|номер|кнопка|кнопку|'
                r'(?:я )?(?:выбираю|беру|возьму|хочу(?: выбрать)?)|выбери|нажми|'
                r'это|ну|а|конечно|(?:я )?думаю(?:,? что)?|мне кажется(?:,? что)?)[,:]?\s+(.+)', value)
            if not match:
                break
            value = match[1]
            candidates.add(value)
        candidates.update(match[1] for value in tuple(candidates)
                          if (match := re.fullmatch(r'(.+) (?:вариант|кнопк[ау]|ответ)', value)))
        challenge = current_challenge(engine)
        addressed_button = any(re.search(r'^(?:кнопк[ау]|номер|вариант)\s|\s(?:вариант|кнопк[ау])$', value)
                               for value in candidates)
        if engine.game_id == 'odd_one_out':
            # Authored numeric content is independent of the five button addresses.
            numeric_labels = {'один': '1', 'одна': '1', 'одно': '1', 'два': '2', 'две': '2',
                'три': '3', 'четыре': '4', 'пять': '5', 'шесть': '6', 'семь': '7', 'восемь': '8',
                'десять': '10', 'двенадцать': '12', 'двадцать': '20', 'тридцать': '30'}
            if challenge is not None and not addressed_button:
                content_candidates = set(candidates)
                for value in candidates:
                    match = re.fullmatch(r'(?:лишнее\s+)?(?:число\s+)?([а-я]+|\d+)(?:\s+лишнее)?', value)
                    if match and (match[1] in numeric_labels or match[1].isdecimal()):
                        content_candidates.add(match[1])
                values = {numeric_labels.get(value, value) for value in content_candidates}
                content = {button for button, label in challenge.options
                           if numeric_labels.get(str(label).casefold(), str(label).casefold()) in values}
                if content:
                    return next(iter(content)) if len(content) == 1 and content <= allowed else None
        matches = {num_words[value] for value in candidates
                   if value in num_words and num_words[value] in allowed}
        if matches:
            return next(iter(matches)) if len(matches) == 1 else None
        if engine.game_id == 'odd_one_out' and addressed_button and any(
                value in num_words or value in numeric_labels or value.isdecimal() for value in candidates):
            return None
        if challenge is not None:
            for btn, label in challenge.options:
                if btn not in allowed:
                    continue
                opt = " ".join(str(label or "").casefold().replace('ё', 'е').split()).strip(" .,!?…")
                if opt and opt in candidates:
                    matches.add(btn)
            if not matches:
                # Inflections and sentence answers must still describe this
                # question, never a number in unrelated or reported speech.
                from .word_game import _morphology
                morphology = _morphology()
                if morphology is not None:
                    def lemmas(word):
                        return {parse.normal_form.replace('ё', 'е') for parse in morphology.parse(word)
                                if parse.is_known}
                    question_words = set().union(*(lemmas(word) for word in re.findall(r'[а-яё]+', challenge.prompt.casefold())))
                    grammar = {'у', 'на', 'в', 'во', 'их', 'всего', 'там', 'тут', 'есть', 'будет', 'получится'}
                    for candidate in candidates:
                        tokens = re.findall(r'[а-яё]+|\d+', candidate)
                        if not tokens or re.search(r'\b(?:не|нет|или|сказал[аи]?|говорил[аи]?)\b', candidate):
                            continue
                        if engine.game_id == 'odd_one_out':
                            numbers = [word for word in tokens if word in numeric_labels or word.isdecimal()]
                        else:
                            numbers = [word for word in tokens if word in num_words]
                        if (len(numbers) == 1 and (engine.game_id == 'odd_one_out' or num_words[numbers[0]] in allowed)
                                and all(word in numbers or word in grammar or bool(lemmas(word) & question_words)
                                        for word in tokens)):
                            if engine.game_id == 'odd_one_out':
                                value = numeric_labels.get(numbers[0], numbers[0])
                                matches.update(button for button, label in challenge.options if button in allowed
                                    and numeric_labels.get(str(label).casefold(), str(label).casefold()) == value)
                            else:
                                matches.add(num_words[numbers[0]])
                            continue
                        color_words = {'цвет', 'огонек'} if challenge.display == 'colors' else set()
                        answer = [lemmas(word) for word in tokens if not lemmas(word) & color_words]
                        for btn, label in challenge.options:
                            option = [lemmas(word) for word in re.findall(r'[а-яё]+', label.casefold())]
                            if (btn in allowed and len(answer) == len(option)
                                    and all(left & right for left, right in zip(answer, option))):
                                matches.add(btn)
        return next(iter(matches)) if len(matches) == 1 else None

    def _question_sweep(self, state: CanonicalState, event: CanonicalEvent, now: float, *, staged: bool) -> bool:
        """Do not score the tail of a mixed physical sweep as a fresh choice.

        Only admitted presses count. Keep at most four, scoped to one input
        owner and game, across the instruction -> question -> answer boundary.
        No delayed replay, no reaction deadline and no lock on exit gestures.
        """
        ingress = self._button_ingress.get()
        if ingress:
            owner = ingress[0]
            if not owner.startswith("physical:"):
                return False
        elif event.source in {"physical_hid", "hid", "uart", "hardware", "gpio"}:
            owner = "legacy:" + event.source
        else:
            return False
        scope = (state.game_engine_state.run_id, owner)
        previous, recent, sweeping = getattr(state, "_question_presses", (None, (), False))
        if previous != scope or (recent and now - recent[-1][0] >= .65):
            recent, sweeping = (), False
        recent = (*recent[-3:], (now, int(event.payload["button_id"])))
        # Only a series already present during the prompt can cross its
        # end. Repeated hits on one button neither establish a mixed sweep
        # nor prove a new choice in its tail. Opening a turn never queues a hit.
        if staged and len(recent) == 4 and now - recent[0][0] <= .8:
            sweeping = sweeping or len({key for _, key in recent}) >= 3
        state._question_presses = (scope, recent, sweeping)
        return sweeping

    def _game_input(self, state: CanonicalState, event: CanonicalEvent, now: float, *, voice_answer: bool = False) -> dict[str, Any]:
        engine = state.game_engine_state
        if engine is None:
            return self._decision(state, [], "game_unavailable")
        immersive = getattr(engine, 'immersive', False)
        button_id = int(event.payload["button_id"])
        if (immersive and state.game_audio_stage == 'prompt_failed' and button_id == 5
                and event.event_type == 'ButtonPressed' and engine.seven_exit_phase == 'idle'):
            state.game_engine_state = advance_game(engine, edge=event.event_type, button=button_id,
                sequence=engine.last_sequence + 1, now=now, paused=True).state
            state.game_prompt_retry_count = 0
            state.state_version += 1
            return self._decision(state, [self._game_prompt(state)], 'game_prompt_manual_retry', clear_audio=True)
        staged = immersive and engine.game_id != 'free_lights' and state.game_audio_stage in {'starting', 'prompt', 'prompt_failed'}
        sweep = (not voice_answer and event.event_type == "ButtonPressed"
                 and current_challenge(engine) is not None and self._question_sweep(state, event, now, staged=staged))
        # _track_button_gesture has already admitted this normal release
        # and removed its physical/virtual level. An extra released key can
        # make two genuinely held correct targets become the exact chord.
        # Both remaining levels must still belong to this current ingress;
        # never merge owners, inherited targets, stale/recovery cleanup,
        # cancelled contacts or keys under a prompt.
        release_overlap = False
        if (not voice_answer and not staged and not sweep and
                event.event_type == 'ButtonReleased' and event.payload.get('cancelled') is not True
                and engine.quiet_start and engine.game_id == 'press_together'
                and engine.phase == 'playing' and state.safety_severity == 'none'):
            pair = set(desired_buttons(engine))
            ingress = self._button_ingress.get()
            owners = getattr(state, '_button_gesture_owners', {})
            release_overlap = bool(ingress and len(pair) == 2 and button_id not in pair
                and set(state.accepted_buttons_down) == pair
                and all(owners.get(b, (None,))[0] == ingress[0] for b in pair))
        # A non-solo seven may finish only a genuine current quiet visual
        # successor tap. The gesture tracker already owns its press/release;
        # never merge another HID/browser owner or admit recovery cleanup.
        short_seven_overlap = False
        if (not voice_answer and not staged and not sweep and button_id == 7
                and event.event_type in {'ButtonPressed', 'ButtonReleased'}
                and event.payload.get('cancelled') is not True
                and engine.quiet_start and engine.game_id in {'catch_light', 'repeat_pattern'}
                and engine.phase == 'playing' and state.safety_severity == 'none'):
            ingress = self._button_ingress.get()
            owners = getattr(state, '_button_gesture_owners', {})
            short_seven_overlap = bool(ingress and
                all(owners.get(b, (None,))[0] == ingress[0] for b in state.accepted_buttons_down))
        if voice_answer:
            from .game_engine import answer_by_voice
            outcome = answer_by_voice(engine, button=button_id, sequence=engine.last_sequence + 1, now=now)
        else:
            outcome = advance_game(engine, edge=event.event_type, button=button_id,
                                   sequence=engine.last_sequence + 1, now=now, paused=staged or sweep,
                                   cancelled=event.payload.get('cancelled') is True,
                                   allow_release_overlap=release_overlap,
                                   allow_short_seven_overlap=short_seven_overlap)
        # A successful chord release acknowledges the latest actual correct
        # down edge, not the extraneous key just removed from the chord.
        success_origin = button_id
        if release_overlap and outcome.status == 'progress':
            anchors = dict(engine.down_times)
            success_origin = max(desired_buttons(engine), key=lambda b: (anchors[b], b))
        state.game_engine_state = outcome.state
        overlap_aborted = (button_id != 7 and engine.seven_exit_phase in {'pending', 'progress', 'ready'}
                           and outcome.state.seven_exit_phase == 'idle')
        preview_aborted = overlap_aborted and engine.seven_exit_phase in {'progress', 'ready'}
        if preview_aborted:
            if (engine.phase == 'playing' and engine.game_id != 'word_game') or engine.game_id == 'free_lights':
                state.game_audio_stage = 'playing'
            else:
                # Exit preview interrupted a prompt/demonstration rather than
                # a playable answer. Restore that prompt, without inventing
                # a new input while it was closed.
                outcome = replace(outcome, status='exit_aborted')
        if outcome.status == "exit_requested":
            return self._game_exit(state, "game_exited_by_long_button")
        # A first, genuinely playable seven in a quiet chord is also an
        # observed down anchor. Show the same steady numeral as every other
        # first target while its solo Back recognition is still pending. The
        # normal hold preview/commit keeps precedence at its unchanged timer.
        quiet_chord_anchor_changed = (
            button_id == 7 and outcome.status in {'exit_pending', 'exit_aborted'}
            and engine.quiet_start and engine.game_id == "press_together"
            # Lifting the handset preserves this quiet-start visual game.
            # Preserve the actual anchor through pickup, but never let a
            # short release replace an owned instruction/question frame.
            and engine.phase == 'playing' and not staged
            and self._game_lighting(engine) != self._game_lighting(outcome.state)
        )
        if outcome.status == 'exit_pending':
            effects = [self._game_lighting(outcome.state)] if quiet_chord_anchor_changed else []
            return self._decision(state, effects, 'game_exit_pending')
        if outcome.status == 'exit_aborted':
            if engine.waiting_quiet_first_frame:
                # Back was aborted, not committed. The successor owns a new
                # dark frame if an exit preview superseded the original one.
                return self._decision(state, [self._game_lighting(outcome.state)], 'game_exit_aborted')
            recognized = (engine.seven_exit_phase in {'progress', 'ready'}
                          or (engine.seven_exit_down_at is not None and now >= engine.seven_exit_down_at + EXIT_RECOGNITION_S))
            if not recognized:
                # A cancelled short contact may have published the real
                # chord anchor above. Restore the unheld pair, not a stale
                # white numeral; no score or new cue is invented.
                effects = [self._game_lighting(outcome.state)] if quiet_chord_anchor_changed else []
                return self._decision(state, effects, 'game_exit_aborted')
            remaining_index = 0
            if engine.game_id == 'repeat_pattern':
                # A released Back preview is not a wrong answer. Retain the
                # accepted prefix, replay the unfinished suffix, and restore
                # the same run with fresh timing. This also covers aborting
                # while a previous suffix reminder was being demonstrated.
                remaining_index = (engine.answer_index if engine.phase == 'playing'
                                   else engine.demonstration_resume_index)
            state.game_engine_state = replace(pause_game(outcome.state),
                phase='instruction' if engine.game_id == 'repeat_pattern' else 'awaiting_prompt',
                demonstration_resume_index=remaining_index)
            state.state_version += 1
            effects = [{'type':'audio_stop'}, {'type':'capture_close'}, self._game_lighting(state.game_engine_state)]
            if state.audio_open:
                prompt = self._game_prompt(state)
                continuation = ('Посмотри на оставшиеся огоньки, потом повтори их.'
                                if remaining_index else 'Продолжаем игру. ' + prompt['prompt'])
                prompt.update(prompt=continuation, phrase_id=None, exit_hint=None)
                effects.append(prompt)
            else:
                state.game_engine_state = finish_prompt(state.game_engine_state, now).state
                state.game_audio_stage = 'playing'
                effects[-1] = self._game_lighting(state.game_engine_state)
            return self._decision(state, effects, 'game_exit_aborted', clear_audio=True)
        if outcome.state.seven_exit_phase != 'idle':
            return self._session_action_noop(state, 'game_exit_gesture_held')
        if outcome.status == 'pair_already_collected' and not preview_aborted:
            # The engine has updated the real key level (including a short
            # seven release), but no new target was collected. Preserve the
            # live feedback owner and the genuine answer/result journal.
            return self._session_action_noop(state, 'game_pair_already_collected')
        if engine.waiting_quiet_first_frame and outcome.status in {'paused', 'held', 'released', 'released_cancelled', 'ignored'}:
            # Before the first cue there is no answer. Keep real key levels
            # without superseding the one owned dark frame.
            return self._session_action_noop(state, 'game_' + outcome.status)
        if (immersive and not state.audio_open and outcome.speech_text
                and outcome.state.phase == "awaiting_prompt"):
            outcome = replace(outcome, state=finish_prompt(outcome.state, now).state)
            state.game_engine_state = outcome.state
        if not staged and current_challenge(engine) is not None:
            if sweep and outcome.status == "paused":
                return self._decision(state, [], "game_answer_sweep")
            # Level bookkeeping alone does not revoke the open answer turn.
            if outcome.status in {"released", "released_cancelled", "held"} and not preview_aborted:
                return self._decision(state, [], "game_" + outcome.status)
        if immersive and engine.game_id == 'word_game':
            # Unrelated keys are not a new speech turn or scene owner. In
            # particular, they cannot revoke a running word response/history.
            return self._decision(state, [], 'game_' + outcome.status)
        state.game_target = None if immersive else outcome.state.target if outcome.state.game_id != "visual_free_play" else None
        if immersive:
            state.game_level = outcome.state.level
        # Key levels still update while narration owns this prompt, but they
        # must not invalidate that narration's semantic state/version lease.
        if staged:
            return self._decision(state, [], "game_prompt_waiting")
        if (immersive and engine.game_id == 'free_lights'
                and outcome.status in {'released', 'released_cancelled'}
                and outcome.state.seven_gesture_generation == engine.seven_gesture_generation):
            # The engine already cleared the key level. An unrelated release
            # cannot replace the live instruction while its producer is between chunks.
            return self._session_action_noop(state, 'game_' + outcome.status)
        if (self.exhibition_mode and outcome.status == 'free_play'
                and engine.game_id in {'free_lights', 'visual_free_play'}
                and outcome.state.seven_gesture_generation == engine.seven_gesture_generation):
            decision = self._session_action_noop(state, 'game_free_play')
            if outcome.wave_origin is not None:
                decision['effects'].append({"type": "game_lighting", "animation": "ripple",
                                            "origin_button": outcome.wave_origin})
            return decision
        # Key bookkeeping in an unchanged game is not a new presentation
        # owner. This applies equally after joining a quiet game by handset;
        # ignored presses and ordinary releases must not revoke the current
        # feedback animation or its pending spoken praise/hint.
        if (immersive and not preview_aborted
                and outcome.status in {"ignored", "released", "released_cancelled", "held"}
                and self._game_lighting(engine) == self._game_lighting(outcome.state)
                and outcome.state.seven_exit_phase == engine.seven_exit_phase):
            return self._session_action_noop(state, 'game_' + outcome.status)
        state.state_version += 1
        if immersive:
            state.game_progress[engine.game_id] = max(state.game_progress.get(engine.game_id, 0),
                                                      getattr(outcome.state, 'level', 0))
            if outcome.completed:
                decision = self._game_exit(state, "game_completed")
                if engine.game_id != 'free_lights':
                    decision["effects"].insert(0, {
                        "type": "game_lighting", "animation": "success",
                        "origin_button": button_id,
                        "next_preset": {"bear_dialogue": "BEAR_DIALOGUE", "game_menu": "GAME_MENU"}.get(state.mode, "ROOT_MENU"),
                    })
                return decision
            effects = []
            # A release must not replace an in-flight free-light ripple.
            # The next demonstration owns its whole cue duration, including its first frame.
            success_wave = (outcome.status == "progress" and engine.game_id != "free_lights")
            retry_blink = (
                engine.game_id in {"catch_light", "find_pair", "press_together"}
                and outcome.state.phase != "demonstrate"
                and (
                    outcome.status == "retry"
                    or (
                        engine.game_id == "press_together"
                        and event.event_type == "ButtonPressed"
                        and outcome.status == "waiting_overlap"
                        and button_id not in desired_buttons(outcome.state)
                    )
                )
            )
            # A stray key while the correct first button is held must not
            # reset the partner's breathing clock or cancel that steady anchor.
            preserve_anchor = (retry_blink and engine.quiet_start and engine.game_id == "press_together"
                and "steady" in self._game_lighting(engine)
                and self._game_lighting(engine) == self._game_lighting(outcome.state))
            noop_release = (
                event.event_type == "ButtonReleased"
                and outcome.status in {"released", "ignored", "waiting_overlap"}
                and desired_buttons(outcome.state) == desired_buttons(engine)
                and (not engine.quiet_start or engine.game_id not in {"repeat_pattern", "press_together"}
                     or self._game_lighting(engine) == self._game_lighting(outcome.state))
            )
            if outcome.wave_origin is not None:
                effects.append({"type":"game_lighting", "animation":"ripple", "origin_button":outcome.wave_origin})
            elif success_wave:
                if outcome.state.phase == "demonstrate" and outcome.state.demonstration_deadline is not None:
                    outcome = replace(outcome, state=replace(outcome.state, demonstration_deadline=outcome.state.demonstration_deadline + 0.35))
                    state.game_engine_state = outcome.state
                ch = current_challenge(outcome.state)
                nxt = list(desired_buttons(outcome.state) if engine.game_id in {"catch_light", "find_pair", "press_together", "repeat_pattern"} else game_answer_buttons(outcome.state))
                eff = {
                    "type": "game_lighting",
                    "animation": "success",
                    "origin_button": success_origin,
                    "next_buttons": nxt,
                    "display": getattr(ch, "display", "digits") if ch else "colors",
                }
                if engine.game_id == "press_together" and len(nxt) >= 2:
                    eff["next_pattern"] = "simultaneous"
                effects.append(eff)
            elif retry_blink and not preserve_anchor:
                nxt = list(desired_buttons(outcome.state))
                eff = {
                    "type": "game_lighting",
                    "animation": "retry",
                    "wrong_button": button_id,
                    "next_buttons": nxt,
                    "display": "colors",
                }
                if engine.quiet_start and engine.game_id == "find_pair" and engine.found:
                    eff["collected"] = list(engine.found)
                if engine.game_id == "press_together" and len(nxt) >= 2:
                    eff["next_pattern"] = "simultaneous"
                effects.append(eff)
            elif (engine.game_id != 'free_lights' and not noop_release and not preserve_anchor
                    and not (not state.audio_open and state.handset == "down"
                             and event.event_type == "ButtonPressed"
                             and outcome.status == "ignored"
                             and desired_buttons(outcome.state) == desired_buttons(engine))):
                # A non-game key cannot replace owned quiet feedback with a static frame.
                effects.append(self._game_lighting(outcome.state))
            if outcome.speech_text and state.audio_open:
                effects = [{"type":"audio_stop"}, {"type":"capture_close"},
                           *(effects if (success_wave or engine.game_id == 'free_lights') else [self._game_lighting(outcome.state)]),
                           self._game_prompt(state, outcome.speech_text, outcome.feedback_id)]
            elif (outcome.status == "progress"
                    and engine.game_id in {"catch_light", "find_pair", "press_together", "repeat_pattern"}
                    and state.audio_open):
                effects = [{"type": "audio_stop"}, *effects,
                           self._dialogue_prompt("GAME_PRAISE", self._next_praise(state))]
            elif (outcome.status in {"retry", "sequence_retry"}
                    and engine.game_id in {"catch_light", "find_pair", "press_together", "repeat_pattern"}
                    and state.audio_open and not outcome.speech_text):
                if engine.game_id == "repeat_pattern" and outcome.state.phase == "demonstrate":
                    state.game_engine_state = replace(
                        outcome.state, phase="instruction", demonstration_deadline=None, demonstration_on=False,
                    )
                back_hint = "Чтобы выйти, удерживай стрелочку."
                retry_txt = ("Попробуй ещё раз. " + back_hint
                             if state.game_attempts % 2 == 1 else "Ничего страшного, попробуй ещё раз.")
                state.game_attempts += 1
                effects = [{"type": "audio_stop"}, *effects,
                           self._dialogue_prompt("GAME_HINT", retry_txt)]
            elif outcome.feedback_id and state.audio_open:
                effects.append({"type":"speak", "phrase_id":outcome.feedback_id})
            if preview_aborted and not any(e.get('type') in {'game_lighting', 'game_prompt'} for e in effects):
                effects.insert(0, self._game_lighting(outcome.state))
            return self._decision(state, effects, "game_" + outcome.status)
        effects = [self._game_lighting(outcome.state)]
        if (engine.game_id == "repeat_pattern" and event.event_type == "ButtonPressed"
                and outcome.status in {"sequence_partial", "sequence_retry", "progress", "completed"}):
            effects.insert(0, {"type": "audio_stop"})
        if outcome.feedback_id and not outcome.completed and state.audio_open:
            effects.append({"type": "speak", "phrase_id": outcome.feedback_id})
        if outcome.completed:
            state.mode = "root_menu"
            effects.append({"type": "lighting_preset", "preset": "ROOT_MENU"})
            if state.audio_open:
                effects.append({"type": "speak", "phrase_id": "PHRASE_028"})
        return self._decision(state, effects, "game_" + outcome.status)

    def _public_story_after_expiry(self, state, effects, public):
        # Only the application supplies this verified, private-free receipt.
        state.active_story_id = public["story_id"]
        offset = public["offset_ms"]
        state.public_story_checkpoint_pending = offset is None
        state.story_checkpoint_confirmed = offset is not None
        state.mode = "story_paused"
        state.expected_inputs = ["button_7", "handset_down"]
        if offset is not None:
            state.dialogue_memory.story_checkpoint = {"story_id": public["story_id"], "offset_ms": offset}
            state.expected_inputs.insert(0, "button_6")
            if public["resume"]:
                state.mode = "fixed_story_playing"
                effects.append({"type": "story_audio_resume", "story_id": public["story_id"],
                                "checkpoint": state.dialogue_memory.story_checkpoint})
        if state.mode == "story_paused":
            effects.append({"type": "lighting_story_pause_flash", "public_expiry_frame": True})
        else:
            effects.extend([{"type": "lighting_dark"}, {"type": "lighting_select_button", "button": 7}])
            if offset is not None:
                effects.append({"type": "lighting_select_button", "button": 6})
        return self._decision(state, effects, "public_story_identity_expired", clear_audio=True)

    @staticmethod
    def handset_button_available(state, button):
        if state.mode == "awaiting_handset" and state.handset_invitation:
            return button == 7
        if state.handset == "up":
            return True
        if state.mode == "wellbeing_check":
            return button != 5
        return True

    def _prepare_handset_invitation(self, state, effects):
        invitation = state.handset_invitation
        target = (state.pending_mode if state.mode == "awaiting_handset" else
                  "information" if state.mode == "schedule_weather" and state.pending_tool else None)
        eligible = target in {"fixed_story_playing", "personal_story_generating", "personal_story_topic", "bear_dialogue", "support_intake", "support_menu", "information"}
        # A lift keeps the same invitation lease, including an in-page Day
        # choice. Its terminal callback is still the only playback owner.
        if (invitation and state.mode == invitation["wait_mode"] and eligible
                and state.audio_open and state.pickup_ring_pending):
            return effects
        if invitation and (state.audio_open or not eligible or state.mode != invitation["wait_mode"]):
            if not state.audio_open and state.mode != invitation['wait_mode']:
                state.pending_mode = state.pending_game_id = state.pending_story_theme = state.pending_tool = None
                if state.active_story_id == invitation['target']:
                    state.active_story_id = None
            state.handset_invitation = None
            effects = [{"type": "audio_stop"}, {"type": "capture_close"}] + [
                e for e in effects if e.get("type") not in {"audio_stop", "capture_close"}]
            invitation = None
        if state.audio_open or not eligible or not state.interaction_open:
            return effects
        item_id = (state.active_story_id if target == "fixed_story_playing" else
                   state.pending_story_theme if target == "personal_story_generating" else
                   state.pending_tool if target == "information" else target)
        if invitation and invitation["target"] == item_id:
            return effects
        source = getattr(state, "_navigation_mode", None) or "root_menu"
        if source == "awaiting_handset":
            source = "root_menu"
        page = state.scene_menu_descriptor
        button = next((item["slot"] for item in page.get("items", ())
                       if (self._day_kind(state, item["id"]) if target == "information" else item.get("id")) == item_id),
                      6 if target in {"bear_dialogue", "personal_story_topic"} else 4 if target in {"support_intake", "support_menu"} else 1)
        state.handset_invitation = {"target": item_id, "source": source, "button": button, "wait_mode": state.mode}
        state.expected_inputs = ["handset_up", "button_7"]
        effects = [e for e in effects if e.get("type") not in {"audio_stop", "capture_open", "capture_close", "lighting", "visual"}]
        return [{"type": "audio_stop"}, {"type": "capture_close"}] + effects + [
            {"type": "lighting_handset_invitation", "button": button},
            {"type": "visual", "view": "lift_handset"},
            {"type": "play_asset", "asset_id": "assets/sounds/ringtone.wav", "content_id": "RINGTONE"}]

    @staticmethod
    def _session_action_noop(state, reason):
        return {"reason": reason, "state": state.snapshot(), "effects": [],
                "guards": {"expected_state_version": state.state_version}, "reset_session": False}

    def _decision(self, state: CanonicalState, effects: list[dict[str, Any]], reason: str, *,
                  reset_session: bool = False, clear_audio: bool = False,
                  _scene_menu_listing: bool = False) -> dict[str, Any]:
        # Ask/tell only disambiguates speech in the selected live conversation.
        if state.mode != "bear_dialogue" or not state.audio_open:
            state.support_conversation_choice = None
        # A button/voice opening is a provisional notice. Leaving the scene
        # cannot clear an explicit help request, urgent stop or visit notice.
        if state.mode != "wellbeing_check":
            if state.support_alert_kind in {"help_button", "help_voice"}:
                state.support_alert_kind = None
            if state.support_question_kind in HELP_PROMPTS or (
                    state.support_question_kind == "sharing" and state.mode != "support_intake"):
                state.support_question_kind = None
        # Retire only the live visit notice and its duplicate guard. The operator
        # keeps the event history. A suspended conversation is still the same visit.
        if state.mode in {"idle", "session_closed", "soft_end"}:
            state.non_critical_alert_kind = state.non_critical_alert_episode_id = None
            state.non_critical_alert_seq = 0
        # A nonterminal concern belongs to its support episode, never the next activity.
        if state.safety_severity == 'concern' and state.mode in {'root_menu', 'menu_ready', 'bear_dialogue'}:
            state.safety_severity = 'none'
            state.concern_guidance_given = False
            state.support_question_kind = None
        if (self.exhibition_mode and state.mode in {"exhibition_name_question", "exhibition_name_capture"}
                and state.safety_severity == "none"):
            state.expected_inputs = [*(f"button_{b}" for b in range(1, 8)),
                *(item for item in state.expected_inputs if not item.startswith("button_"))]
        effects = self._prepare_handset_invitation(state, effects)
        story_owner = getattr(state, '_story_memory_owner', None)
        if (story_owner is not None and state.active_audio_id == state.active_story_id
                and state.audio_status == 'playing' and state.playback_lease
                and story_owner.get('playback_lease') == state.playback_lease):
            # Native/browser lifecycle can mark playing directly, without an
            # AudioStarted event. Remember it before a pause owns other audio.
            story_owner['playback_started'] = story_owner['current_lease_started'] = True
        previous_mode = getattr(state, '_navigation_mode', None)
        mode_changed = previous_mode is not None and previous_mode != state.mode
        tutorial_modes = {"exhibition_menu_tutorial_intro", "exhibition_menu_tutorial_prompt",
            "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons", "exhibition_menu_wave",
            "exhibition_menu_repeat_prompt", "exhibition_menu_repeat_listen"}
        if (previous_mode in {"exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"}
                and state.mode not in tutorial_modes
                and not any(item.get("type") == "exhibition_menu_tutorial_skip" for item in effects)):
            state.menu_tutorial_phase = "selected"
            state.menu_repeat_attempts = 0
            effects = [{"type": "exhibition_menu_tutorial_skip"},
                       {"type": "exhibition_effects_cancelled"}, *effects]
        if mode_changed:
            state._navigation_epoch = getattr(state, '_navigation_epoch', 0) + 1
            if not any(e.get("content_id") == "WELCOME_RING" for e in effects):
                state.pickup_ring_pending = False
        state._navigation_mode = state.mode
        if state.safety_severity != 'none':
            state.dialogue_memory.last_story = None
            state._story_memory_owner = None
        elif (getattr(state, '_story_memory_owner', None) is not None and state.mode not in {
                'fixed_story_playing', 'story_speech_analysis', 'story_pause_announcement', 'story_paused',
                'story_resume_announcement', 'personal_story_generating', 'personal_story_validating',
                'personal_story_playing', 'awaiting_handset'}):
            self._finish_story_memory(state, 'failed' if 'failed' in reason or 'unavailable' in reason else 'cancelled')
        if (getattr(state, '_story_choice_visual_ready_lease', None) is not None
                and (state.mode != 'fixed_story_choice_wave'
                     or any(item.get('pattern') == 'story_choice_wave' for item in effects))):
            # A visual receipt belongs to one exact question, never a later story.
            state._story_choice_visual_ready_lease = None
        if state.mode == 'fixed_story_choice_wave':
            # The completed or stopped recording lives only in last_story.
            # Neither the next chooser nor Home can resume its old position.
            state.active_story_id = None
            state.story_checkpoint_confirmed = False
            state.dialogue_memory.story_checkpoint = None
        if (mode_changed and state.mode in {'root_menu', 'menu_ready'} and state.audio_open
                and not state.interaction_idle and reason != 'speech_started_interrupted'):
            from .scene_menus import section_prompt
            # A return has one owner: replace the old generic finish speech,
            # never overlap the guided onboarding or a safety/failure prompt.
            replaceable = {'PHRASE_028', 'PHRASE_095'} | ({'DIALOGUE_FINISH'} if reason != 'profile_adopted' else set())
            audio_types = {'speak', 'play_asset', 'play_fixed_story', 'resume_fixed_story', 'play_placeholder',
                'story_audio_resume', 'speak_dynamic', 'support_question', 'support_response',
                'play_private_welcome', 'typed_info_request', 'play_personal_story', 'narrate_scene_menu',
                'game_prompt', 'dialogue_prompt'}
            if all(e.get('type') not in audio_types
                   or (e.get('phrase_id') or e.get('content_id')) in replaceable for e in effects):
                effects = [e for e in effects if e.get('type') not in audio_types]
                # The Day route already closed capture. Preserve its position
                # relative to lighting without publishing two closes.
                last_capture = next((e['type'] for e in reversed(effects)
                                     if e.get('type') in {'capture_open', 'capture_close'}), None)
                if last_capture != 'capture_close':
                    effects.append({'type': 'capture_close'})
                # An explicit farewell or inactivity is not a request for the
                # seven-item tutorial. Do not mark the unheard listing as heard.
                # Preserve the recorded recovery route if synthesis already failed.
                quiet_return = (reason in {'dialogue_idle_menu', 'dialogue_goodbye_finished'}
                                and state.active_audio_id != 'PHRASE_012'
                                and getattr(self, 'menu_voice_capable', False))
                effects.append(section_prompt('root_menu') if quiet_return else self._root_menu_prompt(state))
        if state.mode != "bear_dialogue" or not state.interaction_open or state.safety_severity != "none":
            state.activity_notice_target = None
            state.pending_initiative = None
        if state.mode not in {"exhibition_name_capture", "exhibition_age_selection"} or not state.interaction_open or state.safety_severity != "none":
            state.stt_busy_notified = False
        if state.mode not in {"exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"} or not state.interaction_open or state.safety_severity != "none":
            state.age_clarification_issued = False
        if state.mode != "exhibition_name_capture" or not state.interaction_open or state.safety_severity != "none":
            state.pending_name = None
            state.name_confirmation_ready = False
            state.name_confirmation_attempts = 0
            state.name_confirmation_return_to_age = False
        if (state.mode not in {"game_menu", "game_active", "fixed_story_menu", "fixed_story_playing",
                "story_speech_analysis", "story_pause_announcement", "story_paused", "story_resume_announcement",
                "fixed_story_choice_wave", "personal_story_theme", "personal_story_generating", "personal_story_validating", "personal_story_playing",
                "schedule_weather", "support_intake"} or not state.interaction_open or state.safety_severity != "none"):
            state.activity_return_mode = None
        if not is_information_dialogue(state.mode, state.safety_severity):
            state.dialogue_information_kind = None
        if state.mode not in {"personal_story_generating", "personal_story_validating", "personal_story_playing",
                              "story_pause_announcement", "story_paused", "story_resume_announcement"}:
            if state.active_story_id == "PERSONAL_STORY":
                state.active_story_id = None
            checkpoint = state.dialogue_memory.story_checkpoint
            if isinstance(checkpoint, dict) and checkpoint.get("story_id") == "PERSONAL_STORY":
                state.dialogue_memory.story_checkpoint = None
                state.story_checkpoint_confirmed = False
        if state.mode != "bear_dialogue" or not state.interaction_open or state.safety_severity != "none":
            state.pending_game_offer = state.game_offer_id = None
            state.game_offer_ready = False
        if state.mode != "game_active" or not state.interaction_open or state.safety_severity != "none":
            state.game_return_mode = None
            if (state.game_engine_state is not None and state.game_engine_state.seven_exit_phase != 'idle'
                    and (state.mode != 'game_active' or state.safety_severity != 'none')):
                state.game_engine_state = cancel_exit_gesture(state.game_engine_state)
        if state.mode != "story_paused":
            state.public_story_checkpoint_pending = False
        if state.mode != "game_active":
            state.game_engine_state = None
            state.active_game_id = None
            state.game_audio_stage = "idle"
            state.game_prompt_is_hint = False
            state.game_target = None
            state.game_parameters = {}
        if state.mode != "awaiting_handset":
            state.pending_story_theme = None
        if state.mode != "schedule_weather":
            state.pending_tool = None
        effects = self._prepare_scene_menu(state, effects, reason, listing_requested=_scene_menu_listing)
        # Entry and completion are distinct. An intentional interruption counts
        # as a visit, but a quiet on-hook choice or a failed first render does not.
        if mode_changed:
            state.root_listing_pending = False
        if state.audio_open:
            for index, effect in enumerate(effects):
                if effect.get("type") == "narrate_scene_menu" and state.mode not in state.menu_entries:
                    state.menu_entries.append(state.mode)
                if effect.get("phrase_id") == "PHRASE_008" and not state.root_menu_entered:
                    state.root_menu_entered = True
                    if getattr(self, "menu_voice_capable", False):
                        from .scene_menus import section_prompt
                        state.root_listing_pending = True
                        effects[index] = section_prompt("root_menu")
        if not state.audio_open:
            effects = [effect for effect in effects if effect.get("type") != "capture_open"]
            state.expected_inputs = [item for item in state.expected_inputs if item != "speech"]
        if (state.audio_open and state.mode in {'root_menu', 'menu_ready', 'fixed_story_playing', 'personal_story_playing',
                'personal_story_generating', 'personal_story_validating',
                'story_speech_analysis', 'story_paused'} and 'speech' not in state.expected_inputs):
            state.expected_inputs.append('speech')
        # Acknowledgements, audio completion and handset changes cannot answer
        # an exit question. Its explicit 6/7 choices change substate/mode first.
        if (not (state.mode == "game_active"
                 and state.substate == "game_exit_confirmation")
                and not (state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic')
                and (state.mode != "safety_stop" or effects)):
            state.substate = reason
        state.timeout_at = state.dialogue_memory.expires_at
        audio_effects = [item for item in effects if item.get("type") in {
            "speak", "play_asset", "play_fixed_story", "resume_fixed_story", "play_placeholder",
            "story_audio_resume", "speak_dynamic", "support_question", "support_response", "play_private_welcome", "typed_info_request", "play_personal_story", "narrate_scene_menu", "game_prompt", "dialogue_prompt",
        }]
        if audio_effects:
            for audio_effect in audio_effects:
                if audio_effect.get("type") == "typed_info_request":
                    audio_effect["content_id"] = "TYPED_" + str(audio_effect["kind"]).upper()
                if audio_effect.get("type") == "support_question":
                    audio_effect["phrase_id"] = {
                        "pain_or_discomfort": "PHRASE_084", "fear": "PHRASE_085",
                    }.get(str(audio_effect.get("question")), "PHRASE_094")
                elif audio_effect.get("type") == "support_response":
                    audio_effect["phrase_id"] = (
                        "PHRASE_071" if str(audio_effect.get("kind")) == "concern"
                        else "PHRASE_094"
                    )
                if audio_effect.get("type") == "game_prompt":
                    audio_effect["phrase_asset_id"] = audio_effect.pop("phrase_id", None)
                content_id = str(audio_effect.get("phrase_id") or audio_effect.get("story_id")
                                 or audio_effect.get("content_id") or "dynamic")
                ring_invitation = (content_id == "RINGTONE" and state.handset_invitation is not None)
                if not state.audio_open and not ring_invitation:
                    audio_effect["deferred_until_handset"] = True
                    continue
                audio_effect["playback_lease"] = f"{state.session_id}:{uuid.uuid4().hex}"
                state.active_audio_id = content_id
                state.playback_lease = audio_effect["playback_lease"]
                story_owner = getattr(state, '_story_memory_owner', None)
                if story_owner is not None and content_id == state.active_story_id:
                    story_owner['playback_lease'] = state.playback_lease
                    story_owner['current_lease_started'] = False
            ring_invitation = any(e.get("content_id") == "RINGTONE" for e in audio_effects) and state.handset_invitation is not None
            if not any(e.get("content_id") == "WELCOME_RING" for e in audio_effects):
                state.pickup_ring_pending = False
            state.audio_status = "queued" if state.audio_open or ring_invitation else "idle"
            if not state.audio_open and not ring_invitation:
                state.active_audio_id = state.playback_lease = None
            state.audio_failure_code = None
        elif clear_audio or any(item.get("type") == "audio_stop" for item in effects):
            state.pickup_ring_pending = False
            state.active_audio_id = None
            state.playback_lease = None
            state.audio_status = (
                "failed" if state.audio_status == "failed"
                else "cancelled" if any(item.get("type") == "audio_stop" for item in effects)
                else "idle"
            )
        pre_mode = getattr(state, "_pre_button_mode", None)
        if pre_mode is not None:
            state._pre_button_mode = None
            if state.mode != pre_mode:
                state._last_button_transition_monotonic = getattr(state, "_pre_button_monotonic", self.monotonic_now())
                state._last_button_transition_id = getattr(state, "_pre_button_id", None)
                state._last_button_transition_version = state.state_version
                state._last_button_transition_physical_scope = getattr(state, "_pre_button_physical_scope", None)
                # Back and My Day share key 7. Only arm the repeat guard on
                # arrival at Home, never between nested menus or on another key.
                if (state._last_button_transition_id == 7 and state.mode in {"root_menu", "menu_ready"}
                        and reason in {"handset_wait_cancelled", "support_menu_back", "activity_back",
                                       "game_menu_back", "story_menu_back", "personal_story_back",
                                       "personal_story_cancelled", "info_back", "game_exit_confirmed",
                                       "game_exited_by_button"}):
                    state.root_menu_back_guard_until = state._last_button_transition_monotonic + 0.65
                    if state.interaction_open and not state.interaction_idle and state.safety_severity == "none":
                        state.expected_inputs = [f"button_{i}" for i in range(1, 8)]
                        state.expected_inputs.extend(["speech", "handset_down"] if state.audio_open else ["handset_up"])
                state._physical_menu_failure_version = None
            state._pre_button_physical_scope = None
        if (reason in {'scene_menu_audio_failed', 'scene_menu_orientation_failed'}
                and not mode_changed
                and getattr(state, '_last_button_transition_physical_scope', None) is not None
                and getattr(state, '_last_button_transition_version', None) == state.state_version - 1):
            # A failed narration changes the version, not the newly opened chooser.
            # Keep only the original reader's remaining window, never restart it.
            state._physical_menu_failure_version = state.state_version
        return {"reason": reason, "state": state.snapshot(), "effects": effects,
                "guards": {"expected_state_version": state.state_version},
                "reset_session": bool(reset_session)}

    def _admit(self, event: CanonicalEvent, state: CanonicalState) -> str | None:
        if event.correlation_id and event.correlation_id in state.seen_correlations:
            return "idempotent_duplicate"
        if event.state_version != state.state_version:
            return "stale_state_version"
        if event.sequence <= state.last_sequence_by_source.get(event.source, -1):
            return "stale_sequence"
        state.last_sequence_by_source[event.source] = event.sequence
        if event.correlation_id:
            state.seen_correlations.add(event.correlation_id)
        return None

    def reserve_voice(self, event: CanonicalEvent) -> tuple[_VoiceAdmission | None, str | None]:
        """Admit once before async classification; no transition or effects yet."""
        event.validate()
        if event.event_type != "VoiceIntentReady":
            raise ValueError("only speech can be reserved")
        state = self.sessions.get(event.session_id)
        if state is None:
            state = self._new_state(event.session_id, None)
            self.sessions[event.session_id] = state
        reason = self._admit(event, state)
        if reason:
            return None, reason
        return _VoiceAdmission((event.session_id, event.source, event.sequence, event.correlation_id)), None

    def handle(self, event: CanonicalEvent, profile: Mapping[str, Any] | None = None, *,
               transient_text: str | None = None,
               speech_started_authorized: bool = False,
               stt_busy_authorized: bool = False,
               early_word_authorized: bool = False,
               activity_notice_choice_authorized: bool = False,
               initiative_offer: Any = None,
               initiative_execution: tuple[str, str] | None = None,
               _voice_admission: _VoiceAdmission | None = None,
               dialogue_fallback_authorized: bool = False,
               personal_story_authorized: bool = False,
               identity_event_authorized: bool = False,
               profile_adoption_authorized: bool = False,
               session_action_authorized: bool = False,
               identity_context_present: bool = False,
               public_story_expiry: dict | None = None,
               public_story_checkpoint_authorized: bool = False,
               game_timer_authorized: bool = False,
               interaction_idle_authorized: bool = False,
               dialogue_idle_to_menu: bool = False,
               private_welcome_ready: bool = False,
               clinical_intro_finished: bool = False,
               personal_welcome_answer_verified: bool = False,
               newer_name_input: bool = False,
               menu_tour_answer_authorized: bool = False,
               repeat_guide_followup_authorized: bool = False,
               game_confirmation_authorized: bool = False,
               catalogue_descriptor: dict | None = None,
               information_followup: str | None = None) -> dict[str, Any]:
        event.validate()
        now = event.timestamp or self.now()
        monotonic_now = event.monotonic_timestamp if event.monotonic_timestamp is not None else self.monotonic_now()
        state = self.sessions.get(event.session_id)
        if state is None:
            # A ready card enters only through the private JSON boundary.
            initial_profile = None if event.event_type in {"ClientProfileReady", "ClientProfileCleared"} else profile
            state = self._new_state(event.session_id, initial_profile)
            self.sessions[event.session_id] = state
        # Authority is an out-of-band server argument, never event.source or
        # client-controlled payload. Untrusted resolve does not consume sequence.
        if event.event_type == "SpeechStarted" and not speech_started_authorized:
            return self._session_action_noop(state, "speech_started_untrusted")
        if event.event_type == "VoiceIntentReady" and event.payload.get("intent") == "input_busy" and not stt_busy_authorized:
            return self._session_action_noop(state, "stt_busy_untrusted")
        if event.event_type in {"SessionStarted", "SessionAudioEnabled", "InterviewSkipped"} and not session_action_authorized:
            return self._session_action_noop(state, "session_action_untrusted")
        if event.event_type in {"ClientProfileReady", "ClientProfileCleared", "IdentityReadyExpired", "IdentityAuthorizationExpired", "ClientRfidScanStarted", "ClientRfidScanRejected"} and not identity_event_authorized:
            return self._decision(state, [], "identity_outcome_untrusted")
        if event.event_type == "InteractionIdleExpired" and not interaction_idle_authorized:
            return self._decision(state, [], "interaction_idle_untrusted")
        if event.event_type == "GameTimer" and not game_timer_authorized:
            return self._decision(state, [], "game_timer_untrusted")
        if event.event_type in {"PersonalStoryReady", "PersonalStoryProgress"} and not personal_story_authorized:
            return self._decision(state, [], "personal_story_result_untrusted")
        if event.event_type == "DialogueFallback" and not dialogue_fallback_authorized:
            return self._decision(state, [], "dialogue_fallback_untrusted")
        if _voice_admission is None:
            reason = self._admit(event, state)
            if reason:
                return self._session_action_noop(state, reason)
        else:
            # This single-use receipt is private server state, never payload.
            if (event.event_type != "VoiceIntentReady" or _voice_admission.consumed
                    or _voice_admission.key != (event.session_id, event.source, event.sequence, event.correlation_id)):
                raise ValueError("invalid voice admission")
            _voice_admission.consumed = True
        if state.mode == "safety_stop":
            if event.event_type == "ButtonReleased":
                _, rejected = self._track_button_gesture(state, event)
                return self._session_action_noop(state, rejected or "safety_stop_active")
            # A quiet help request can start with the handset already down.
            # Replaying that level is not a hangup and must not end the alert.
            if (event.event_type == "HandsetPlaced" and state.handset == "down"
                    and state.support_alert_kind in {"help_requested", "urgent_safety"}):
                return self._session_action_noop(state, "handset_already_placed")
            if event.event_type in {"HandsetPlaced", "SessionCancel", "SessionReset"}:
                return self._finish_local_safety(state, event,
                    panel_end=session_action_authorized and event.event_type == "SessionCancel")
            if event.event_type == "VoiceIntentReady":
                severity = str(event.payload.get("safety_severity", "none"))
                if severity == "urgent" and state.safety_severity != "urgent":
                    state.safety_severity = "urgent"
                    state.support_alert_kind = "urgent_safety"
                    state.state_version += 1
                    return self._decision(state, [], "safety_severity_raised")
            elif event.event_type == "HandsetLifted" and state.handset != "up":
                state.handset = "up"
                state.state_version += 1
                return self._decision(state, [], "safety_stop_handset_lifted")
            elif event.event_type in {"AudioStarted", "AudioCompleted", "AudioFailed"}:
                # Only the current local guide owns audio state. Late playback
                # callbacks from the interrupted scene cannot alter this stop.
                if (state.active_audio_id == "PHRASE_091"
                        and event.payload.get("response_id") == "PHRASE_091"
                        and state.playback_lease
                        and event.payload.get("playback_lease") == state.playback_lease):
                    if event.event_type == "AudioStarted":
                        if state.audio_status != "playing":
                            state.audio_status = "playing"
                            state.state_version += 1
                        return self._decision(state, [], "safety_guidance_started")
                    failed = event.event_type == "AudioFailed"
                    state.audio_status = "failed" if failed else "finished"
                    state.audio_failure_code = str(event.payload.get("error_code") or "audio_failed")[:80] if failed else None
                    state.state_version += 1
                    return self._decision(state, [], "safety_guidance_failed" if failed else "safety_guidance_finished", clear_audio=True)
            if event.event_type not in {
                "HardwareDisconnected", "HardwareReconnected", "ClientProfileCleared",
                "IdentityReadyExpired", "IdentityAuthorizationExpired",
            }:
                # Sequence/correlation admission remains live; scenario state,
                # revision, LEDs and the one guidance recording stay unchanged.
                return {"reason": "safety_stop_active", "state": state.snapshot(), "effects": [],
                        "guards": {"expected_state_version": state.state_version}, "reset_session": False}
        if event.event_type == "HardwareDisconnected":
            return self._enter_local_safety(state, severity=state.safety_severity,
                                            reason="hardware_disconnected", guidance=False)
        if event.event_type == "SpeechStarted":
            if self.exhibition_mode and state.mode != 'bear_dialogue':
                return self._session_action_noop(state, 'speech_started_background')
            if (state.mode == 'game_active' and state.active_game_id == 'word_game'
                    and state.game_audio_stage == 'prompt' and state.active_audio_id == 'GAME_PROMPT'):
                # Ambient speech/onset alone never owns an active word cue.
                # Its verified same-game answer may retire playback below.
                return self._session_action_noop(state, 'speech_started_game_waiting')
            if (not state.audio_open or state.interaction_idle or state.safety_severity != 'none'
                    or state.mode not in {'exhibition_name_question', 'exhibition_name_capture',
                        'exhibition_age_selection', 'game_active', 'root_menu', 'menu_ready',
                        'exhibition_age_prompt', 'exhibition_menu_repeat_prompt',
                        'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons',
                        'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather',
                        'personal_story_generating', 'personal_story_validating',
                        'support_intake', 'bear_dialogue', 'wellbeing_check'}):
                return self._session_action_noop(state, 'speech_started_ineligible')
            if state.active_audio_id:
                if (not state.playback_lease or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'speech_started_stale_audio')
                if (state.audio_status != 'playing' and not (state.audio_status == 'queued'
                        and (state.mode, state.active_audio_id) in {
                            ('exhibition_age_prompt', 'PHRASE_108'),
                            ('exhibition_menu_repeat_prompt', 'PHRASE_009')})):
                    return self._session_action_noop(state, 'speech_started_waiting_for_audio')
            elif (event.payload.get('playback_lease') or not (
                    is_information_dialogue(state.mode, state.safety_severity)
                    or (state.mode == 'game_active' and state.active_game_id == 'word_game'
                        and state.game_audio_stage == 'playing' and state.game_engine_state is not None
                        and state.game_engine_state.phase == 'playing'))):
                return self._session_action_noop(state, 'speech_started_no_audio')
            if state.mode in {'fixed_story_playing', 'personal_story_playing', 'story_speech_analysis'}:
                if state.active_audio_id != state.active_story_id or not state.active_story_id:
                    return self._session_action_noop(state, 'speech_started_stale_audio')
                owner = getattr(state, '_story_memory_owner', None)
                if owner is not None and owner.get('playback_lease') == state.playback_lease:
                    owner['playback_started'] = owner['current_lease_started'] = True
                state.mode, state.audio_status = 'story_paused', 'paused'
                state.dialogue_memory.story_checkpoint = None
                state.story_checkpoint_confirmed = False
                state.expected_inputs = ['button_7', 'speech', 'handset_down']
                state.state_version += 1
                # Keep the old lease until the real pause position or failure arrives.
                return self._decision(state, [
                    {'type': 'story_audio_pause', 'story_id': state.active_story_id},
                    {'type': 'lighting_wave_pause'}, {'type': 'capture_open'},
                ], 'story_speech_started_paused')
            previous_mode = state.mode
            effects = [{'type': 'audio_stop'}, {'type': 'capture_open'}]
            if state.mode in {'exhibition_age_prompt', 'exhibition_menu_repeat_prompt'}:
                state.mode = ('exhibition_age_selection' if state.mode == 'exhibition_age_prompt'
                              else 'exhibition_menu_repeat_listen')
                state.substate = 'awaiting_age_button' if state.mode == 'exhibition_age_selection' else 'awaiting_repeat_answer'
                state.expected_inputs = ([*(f'button_{button}' for button in range(1, 8))]
                    if state.mode == 'exhibition_age_selection' else []) + ['speech', 'handset_down']
                state.state_version += 1
            if state.mode in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'}:
                if getattr(state, '_navigation_mode', None) is None:
                    state._navigation_mode = state.mode
                state.mode, state.substate = 'root_menu', 'menu_tutorial_interrupted'
                state.state_version += 1
                state.expected_inputs = [*(f'button_{button}' for button in range(1, 8)), 'speech', 'handset_down']
                effects.append({'type': 'lighting_preset', 'preset': 'ROOT_MENU'})
            if state.mode == 'game_active':
                engine = state.game_engine_state
                if state.game_audio_stage == 'starting':
                    return self._session_action_noop(state, 'speech_started_game_waiting')
                if (engine is not None and state.active_audio_id == 'GAME_PROMPT'
                        and state.game_audio_stage == 'prompt'):
                    if engine.game_id in {'word_game', 'quiz', 'odd_one_out'}:
                        outcome = finish_prompt(engine, monotonic_now)
                        if outcome.status != 'prompt_finished':
                            return self._session_action_noop(state, 'speech_started_game_waiting')
                        state.game_engine_state = outcome.state
                        effects.append(self._game_lighting(outcome.state))
                    # A sequence instruction may be repeated by voice; it has not
                    # completed and cannot start a demonstration on interruption.
                    state.game_audio_stage = 'playing'
                # A genuinely admitted interruption retires this praise; the
                # subsequent visual cue gets a fresh lead, not its old overdue clock.
                _resume_repeat_praise_demo(state, monotonic_now)
                state.expected_inputs = ['button', 'speech', 'handset_down']
            if state.mode == 'exhibition_name_question':
                state.mode = 'exhibition_name_capture'
                state.state_version += 1
                effects.append({'type': 'lighting_preset', 'preset': 'NAME_LISTENING'})
            state.expected_inputs = [item for item in state.expected_inputs if item != 'audio_completed']
            if 'speech' not in state.expected_inputs:
                state.expected_inputs.append('speech')
            substate = state.substate
            result = self._decision(state, effects, 'speech_started_interrupted', clear_audio=True)
            # Same-question interruption is an acknowledgement, not a new turn.
            if state.mode == previous_mode:
                state.substate = result['state']['substate'] = substate
            return result
        fresh_button_press = False
        if event.event_type in {"ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld"}:
            button = int(event.payload["button_id"])
            fresh_button_press, rejected = self._track_button_gesture(state, event)
            if rejected:
                return self._session_action_noop(state, rejected)
            if event.event_type == "ButtonPressed" and fresh_button_press:
                legacy_debounce = event.source in {"uart", "hid", "hardware", "gpio"}
                press_times = None
                if legacy_debounce:
                    press_times = getattr(state, "_last_button_press_monotonic", None)
                    if press_times is None:
                        press_times = {}
                        state._last_button_press_monotonic = press_times
                    last_btn_entry = press_times.get(button)
                    if last_btn_entry is not None:
                        last_btn_t, last_btn_ver = last_btn_entry
                        if last_btn_ver == state.state_version and 0.0 < (monotonic_now - last_btn_t) < 0.14:
                            return self._session_action_noop(state, "button_spam_debounced")
                ingress = self._button_ingress.get()
                # The headless reader supplies trusted ownership separately
                # from the event source. Do not suppress fast gameplay taps.
                physical_scope = ingress[3] if event.source == "physical_hid" and ingress else None
                physical_menu_press = (physical_scope is not None
                    and self.physical_menu_repeat_guard_applies(state, button))
                if ((legacy_debounce or physical_menu_press)
                        and self.button_transition_debounced(state, button, monotonic_now,
                            physical_menu_scope=physical_scope if physical_menu_press else None)):
                    return self._session_action_noop(state, "button_transition_debounced")
                if press_times is not None:
                    press_times[button] = (monotonic_now, state.state_version)
            if event.event_type == "ButtonPressed" and not fresh_button_press:
                # A held edge cannot answer or navigate in a successor scene.
                if self.exhibition_mode and state.mode in {"exhibition_name_question", "exhibition_name_capture"}:
                    reason = "exhibition_name_button_release_required"
                elif self.exhibition_mode and state.mode in {"exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"}:
                    reason = "exhibition_age_button_release_required"
                else:
                    reason = ("exhibition_menu_choice_held"
                        if button == state.menu_early_choice_button
                        or (self.exhibition_mode and state.mode.startswith("exhibition_menu_"))
                        else "button_held")
                return self._session_action_noop(state, reason)
        if event.event_type == "HandsetPlaced" and state.handset == "down":
            return self._session_action_noop(state, "handset_already_placed")
        if event.event_type == "HandsetLifted" and state.handset == "up":
            return self._session_action_noop(state, "handset_already_lifted")
        if event.event_type != "TimeoutFired" and state.dialogue_memory.expires_at and now >= state.dialogue_memory.expires_at:
            state.dialogue_memory.clear()
            state.pending_name = None
            state.name_confirmation_ready = False
            if state.mode in {"dialogue_suspended_ram", "story_suspended_ram"}:
                state.mode = "dialogue_memory_expired"
        effects: list[dict[str, Any]] = []
        if event.event_type == "InteractionIdleExpired":
            if state.safety_severity == "urgent" or state.mode == "safety_stop":
                return self._decision(state, [], "interaction_idle_safety_preserved")
            if (dialogue_idle_to_menu and state.mode == 'bear_dialogue' and state.audio_open
                    and state.handset == 'up' and state.safety_severity == 'none'):
                state.mode, state.substate = 'root_menu', 'menu_announced'
                state.pending_initiative = None
                state.activity_return_mode = state.activity_notice_target = None
                state.expected_inputs = [*(f'button_{i}' for i in range(1, 8)), 'speech', 'handset_down']
                state.state_version += 1
                return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                    {'type': 'lighting_preset', 'preset': 'ROOT_MENU'}], 'dialogue_idle_menu', clear_audio=True)
            # A quiet anonymous chooser is a complete visit in its own right.
            # Once the existing application-owned waiting deadline expires, the
            # dark phone must actually require a new hold-six/pickup, not retain
            # a hidden root menu. Keep the parked-visit semantics for off-hook
            # conversations, identified visitors, games and all live alerts.
            if self.quiet_menu_expires_to_idle(state):
                prior = state
                state = self._new_state(event.session_id, None)
                state.state_version = prior.state_version + 1
                state.interaction_route = None
                state.expected_inputs = ["handset_up"]
                state.silent_hold_generation = prior.silent_hold_generation + 1
                # Preserve ingress replay/hold ownership only. An inherited
                # pressed six cannot activate the next visit until released.
                state.last_sequence_by_source = dict(prior.last_sequence_by_source)
                state.seen_correlations = set(prior.seen_correlations)
                state.accepted_buttons_down = list(prior.accepted_buttons_down)
                state._button_gesture_owners = dict(getattr(prior, "_button_gesture_owners", {}))
                state._button_gesture_terminals = {
                    k: list(v) for k, v in getattr(prior, "_button_gesture_terminals", {}).items()}
                self.clear_identity(prior)
                self.sessions[event.session_id] = state
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                                             {"type": "standby_started"}], "interaction_idle", clear_audio=True)
            state.interaction_idle = True
            if self.exhibition_mode:
                state.dialogue_memory.clear()
                state.history_tail.clear()
            elif state.dialogue_memory.status != "suspended":
                state.dialogue_memory.suspend(now)
            state.mode = "root_menu"
            state.expected_inputs = ["button", "handset_up", "handset_down"]
            state.state_version += 1
            return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                                         {"type": "standby_started"}], "interaction_idle", clear_audio=True)
        if event.event_type == "ButtonReleased":
            button = int(event.payload["button_id"])
            # A chooser press may have moved into the pickup invitation. Its
            # release still retires the chooser latch before waiting guards.
            if button in state.scene_menu_held:
                state.scene_menu_held.remove(button)
            if state.menu_early_choice_button == button:
                state.menu_early_choice_button = None
            if button == 6 and state.silent_entry_completed:
                state.silent_entry_completed = False
                engine = state.game_engine_state
                if state.mode == 'game_active' and engine is not None:
                    # A second hand may select a game before releasing the
                    # activation key. Retire that inherited key level without
                    # scoring it or stealing the game's output owner.
                    state.game_engine_state = advance_game(engine, edge=event.event_type,
                        button=button, sequence=engine.last_sequence + 1, now=monotonic_now,
                        paused=True, cancelled=True).state
                return self._decision(state, [], "silent_hold_release_consumed")
            if button == 6 and state.silent_hold_active:
                if (event.payload.get('cancelled') is not True
                        and state.silent_hold_started_monotonic is not None
                        and monotonic_now >= state.silent_hold_started_monotonic + SILENT_HOLD_SECONDS):
                    state.silent_hold_generation += 1
                    return self._start_silent_session(state, monotonic_now, reason="silent_hold_6_started")
                state.silent_hold_active = False
                state.silent_hold_started_monotonic = None
                state.silent_hold_next_deadline = None
                state.silent_hold_step = 0
                state.silent_hold_generation += 1
                state.state_version += 1
                restore = ({"type": "profile_ready_lighting"} if state.mode == "profile_ready"
                           else {"type": "standby_started"})
                return self._decision(state, [restore], "silent_hold_cancelled")
            if button in state.readiness_held_buttons:
                state.readiness_held_buttons.remove(button)
                engine = state.game_engine_state
                if state.mode == 'game_active' and engine is not None:
                    state.game_engine_state = advance_game(engine, edge=event.event_type,
                        button=button, sequence=engine.last_sequence + 1, now=monotonic_now,
                        paused=True, cancelled=True).state
                return self._decision(state, [], "readiness_button_released")
        if event.event_type == "SilentHoldTick":
            if (not state.silent_hold_active or state.handset != "down"
                    or event.payload.get("generation") != state.silent_hold_generation
                    or state.silent_hold_started_monotonic is None):
                return self._decision(state, [], "silent_hold_tick_stale")
            elapsed = monotonic_now - state.silent_hold_started_monotonic
            if monotonic_now >= state.silent_hold_started_monotonic + SILENT_HOLD_SECONDS:
                state.silent_entry_completed = True
                state.silent_hold_generation += 1
                return self._start_silent_session(state, monotonic_now, reason="silent_hold_6_started")
            step = min(len(SILENT_HOLD_WAVE_ORDER), max(state.silent_hold_step + 1, int(elapsed / SILENT_HOLD_STEP_SECONDS) + 1))
            state.silent_hold_step = step
            state.silent_hold_next_deadline = min(state.silent_hold_started_monotonic + SILENT_HOLD_SECONDS,
                                                  state.silent_hold_started_monotonic + step * SILENT_HOLD_STEP_SECONDS)
            state.state_version += 1
            return self._decision(state, [{"type": "lighting", "elements": _silent_hold_wave_elements(step), "state": 1}], "silent_hold_progress")
        if (event.event_type in {"ButtonPressed", "ButtonHeld", "ButtonLongHeld"}
                and int(event.payload['button_id']) == 6 and state.silent_entry_completed):
            return self._decision(state, [], "silent_hold_release_pending")
        if (event.event_type in {"ButtonHeld", "ButtonLongHeld"}
                and int(event.payload['button_id']) in state.readiness_held_buttons):
            return self._decision(state, [], "readiness_button_held")
        if (event.event_type in {"ButtonPressed", "ButtonHeld", "ButtonLongHeld"}
                and int(event.payload['button_id']) == state.menu_early_choice_button):
            return self._decision(state, [], "exhibition_menu_choice_held")
        if event.event_type == "ButtonPressed":
            # Keep gesture ownership until release. A tour or pickup must not
            # turn an unassigned key into a Home selection on this same edge.
            if button == 5 and not state.five_available():
                if state.mode == 'game_active' and state.game_engine_state is not None and state.substate != 'game_exit_confirmation':
                    # An unassigned physical key is still down. The game must
                    # see it, notably to invalidate an overlapping exit hold.
                    return self._game_input(state, event, monotonic_now)
                return self._session_action_noop(state, "game_ignored" if state.mode == "game_active" else "button_unassigned")
            state._pre_button_mode = state.mode
            state._pre_button_monotonic = monotonic_now
            state._pre_button_id = button
            ingress = self._button_ingress.get()
            state._pre_button_physical_scope = ingress[3] if event.source == "physical_hid" and ingress else None
            state.voice_retry_count = 0
            button = int(event.payload["button_id"])
            menu_entry_effects = []
            menu_cancel_effects = []
            if (button == 6 and state.handset == "down"
                    and ((not state.interaction_open and (
                        state.mode in {"idle", "profile_ready", "session_closed"}
                    )) or state.interaction_idle)):
                if not state.silent_hold_active:
                    state.silent_hold_active = True
                    state.silent_hold_started_monotonic = monotonic_now
                    state.silent_hold_next_deadline = monotonic_now + SILENT_HOLD_STEP_SECONDS
                    state.silent_hold_step = 1
                    state.silent_hold_generation += 1
                    state.silent_entry_completed = False
                    state.state_version += 1
                    return self._decision(state, [{"type": "lighting", "elements": _silent_hold_wave_elements(1), "state": 1}], "silent_hold_started")
                return self._decision(state, [], "silent_hold_active")
            if button in state.readiness_held_buttons:
                return self._decision(state, [], "readiness_button_held")
            ready = state.mode == "profile_ready" or (state.interaction_idle and state.handset == "down" and bool(state.identity_request_id))
            if ready and self.exhibition_mode:
                waking = state.interaction_idle
                state.readiness_held_buttons.append(button)
                state.identity_ready_deadline = None
                state.interaction_idle = False
                if self.exhibition_mode:
                    state.mode = "profile_ready"
                    state.state_version += 1
                    return self._decision(state, [{"type": "profile_ready_lighting"}] if waking else [], "profile_ready_engaged")
            state.interaction_idle = False
        if event.event_type == "HandsetLifted" and state.interaction_idle:
            state.interaction_idle = False
            state.mode = "idle"
        if self.optional_identity and event.event_type == "ClientRfidScanStarted":
            if state.handset == "down" and state.mode in {"idle", "profile_ready"} and not state.silent_hold_active:
                state.substate = "rfid_reading"
                state.state_version += 1
                return self._decision(state, [{"type": "rfid_reading_lighting"}], "rfid_scan_started")
            return self._decision(state, [], "rfid_scan_ignored")
        if self.optional_identity and event.event_type == "ClientRfidScanRejected":
            if state.handset == "down" and state.mode == "idle" and not state.silent_hold_active:
                state.substate = None
                state.state_version += 1
                return self._decision(state, [{"type": "rfid_rejected_lighting"}], "rfid_scan_rejected")
            return self._decision(state, [], "rfid_reject_ignored")
        if self.optional_identity and event.event_type == "ClientProfileReady":
            if state.silent_hold_active:
                return self._decision(state, [], "profile_ignored_during_silent_hold")
            adopting = profile_adoption_authorized and can_adopt_profile_in_visit(state)
            waking_parked_visit = adopting and state.interaction_idle
            guest_upgrade = adopting and state.profile_ref is None
            if not adopting and state.mode not in {"idle", "profile_ready"} and not (
                state.mode == "session_closed" and state.substate == "soft_end" and state.interaction_route is None
            ):
                return self._decision(state, [], "profile_active_session_ignored")
            if not profile or float(event.payload.get("expires_monotonic") or 0) <= monotonic_now:
                return self._decision(state, [], "profile_expired")
            from .clinic_content import clinic_intro
            previous_clinic_intro = (clinic_intro(state.accessibility_policy.get('content_constraints', ()))
                if adopting and state.mode == 'bear_dialogue' and state.audio_open
                and state.active_audio_id == 'CLINIC_INTRO' else None)
            if adopting and state.profile_ref:
                checkpoint = state.dialogue_memory.story_checkpoint
                self._clear_identity_only(state)
                state.dialogue_memory.story_checkpoint = checkpoint
                if state.game_return_mode == 'bear_dialogue':
                    state.game_return_mode = 'game_menu'
                state.activity_return_mode = None
            fresh = self._new_state(state.session_id, profile)
            active_authored = (guest_upgrade and (state.active_story_id == 'PERSONAL_STORY'
                or state.mode in {'personal_story_generating', 'personal_story_validating'}
                or (state.mode == 'awaiting_handset' and state.pending_mode == 'personal_story_generating')))
            new_story_restrictions = (
                set(fresh.accessibility_policy.get('content_constraints', ())) - set(state.accessibility_policy.get('content_constraints', ()))
                or set(fresh.active_trigger_topics) - set(state.active_trigger_topics)
                or set(fresh.accessibility_policy.get('sensory', ())) - set(state.accessibility_policy.get('sensory', ())))
            stricter_story = active_authored and new_story_restrictions
            for name in ("profile_ref", "profile_status", "display_name", "grammatical_gender", "language", "timezone", "age_band", "age_band_source", "age_years", "age_policy", "profile_data_incomplete", "current_date", "accessibility_policy", "interests", "active_trigger_topics", "personal_story_selection", "personal_story_seed", "schedule_ref"):
                if guest_upgrade and not new_story_restrictions and name in {'personal_story_selection', 'personal_story_seed'}:
                    continue
                setattr(state, name, getattr(fresh, name))
            state.interaction_idle = False
            state.identity_request_id = event.payload["request_id"]
            state.identity_capabilities = ["personalize"]
            state.identity_expires_monotonic = float(event.payload["expires_monotonic"])
            state.identity_ready_deadline = min(float(event.payload["ready_deadline"]), state.identity_expires_monotonic)

            if adopting:
                if (guest_upgrade and not new_story_restrictions and state.mode == 'awaiting_handset'
                        and state.pending_mode == 'personal_story_generating'):
                    self._refresh_story_variant(state)
                for name in ('pending_name', 'name_confirmation_ready', 'name_confirmation_attempts',
                             'name_confirmation_return_to_age', 'reported_age', 'age_clarification_issued',
                             'onboarding_name_collected', 'pending_initiative', 'activity_notice_target'):
                    setattr(state, name, getattr(fresh, name))
                state.pending_game_offer = state.game_offer_id = None
                state.game_offer_ready = False
                state.identity_ready_deadline = None
                state.dialogue_memory.bounded_turns[:] = [item for item in state.dialogue_memory.bounded_turns
                    if not isinstance(item, dict) or item.get('kind') not in {'name', 'age_selection'}]
                state.state_version += 1
                if previous_clinic_intro is not None and previous_clinic_intro != clinic_intro(
                        state.accessibility_policy.get('content_constraints', ())):
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                        self._dialogue_prompt('CLINIC_INTRO', clinic_intro(
                            state.accessibility_policy.get('content_constraints', ())))],
                        'profile_adopted', clear_audio=True)
                if stricter_story:
                    state.mode, state.substate = 'root_menu', None
                    state.active_story_id = state.pending_mode = state.pending_story_theme = None
                    state.story_checkpoint_confirmed = state.public_story_checkpoint_pending = False
                    state.dialogue_memory.story_checkpoint = None
                    state.expected_inputs = [*(f'button_{b}' for b in range(1, 8)), 'speech', 'handset_down']
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                        {'type': 'lighting_preset', 'preset': 'ROOT_MENU'},
                        self._dialogue_prompt('DIALOGUE_FINISH', 'Давай выберем другую сказку.')],
                        'profile_adopted', clear_audio=True)
                if state.mode.startswith('exhibition_'):
                    state.mode, state.substate = 'root_menu', None
                    state.expected_inputs = [*(f'button_{b}' for b in range(1, 8)), 'speech', 'handset_down']
                    from .scene_menus import section_prompt
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                        {'type': 'lighting_preset', 'preset': 'ROOT_MENU'}, self._root_menu_prompt(state)],
                        'profile_adopted', clear_audio=True)
                if state.active_audio_id in {'DIALOGUE_GOODBYE', 'NAME_ANSWER', 'NAME_CONFIRMATION', 'AGE_ACCEPTED', 'AGE_CLARIFY',
                                              'INITIATIVE_OFFER', 'DIALOGUE_OFFER', 'ACTIVITY_UNAVAILABLE'}:
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'}],
                        'profile_adopted', clear_audio=True)
                if guest_upgrade and new_story_restrictions and state.mode == 'personal_story_theme':
                    return self._decision(state, [], 'profile_adopted')
                if waking_parked_visit and state.mode in {'root_menu', 'menu_ready'}:
                    state.expected_inputs = [*(f'button_{b}' for b in range(1, 8)), 'handset_down']
                    return self._decision(state, [{'type': 'lighting_preset', 'preset': 'ROOT_MENU'},
                        {'type': 'capture_open'}], 'profile_adopted')
                return self._session_action_noop(state, 'profile_adopted')

            state.mode, state.expected_inputs = "profile_ready", ["handset_up"]
            state.state_version += 1
            if state.interaction_open:
                state.identity_ready_deadline = None
                if state.silent_mode and state.handset == "down":
                    return self._start_silent_session(state, monotonic_now, reason="profile_ready")
                return self._start_exhibition_welcome(state, monotonic_now, reason="profile_ready")
            return self._decision(state, [{"type": "profile_ready_lighting"}], "profile_ready")
        if self.optional_identity and event.event_type == "ClientProfileCleared":
            if not self.has_private_context(state) and not identity_context_present:
                return self._decision(state, [], "profile_already_clear")
            if (event.payload.get("reason_code") in {"session_expired", "scan_started"} and state.interaction_open
                    and state.safety_severity == "none"
                    and (state.mode in {"game_menu", "root_menu", "menu_ready", "fixed_story_menu"}
                         or (state.mode == "game_active" and state.active_game_id != "word_game"))):
                self._clear_identity_only(state, preserve_creative_choice=event.payload.get("reason_code") == "session_expired")
                if state.game_return_mode == "bear_dialogue":
                    state.game_return_mode = "game_menu"
                state.activity_return_mode = None
                state.state_version += 1
                reason_code = "public_game_identity_expired" if state.mode == "game_active" else "public_menu_identity_expired"
                effects = [{"type": "identity_cleared"}]
                if state.active_audio_id == "NAME_ANSWER":
                    state.expected_inputs = ["speech", *(f"button_{b}" for b in range(1, 8)), "handset_down"]
                    effects = [{"type": "audio_stop"}, {"type": "capture_open"}, *effects]
                return self._decision(state, effects, reason_code)
            self.clear_identity(state, preserve_creative_choice=bool(
                public_story_expiry and event.payload.get("reason_code") == "session_expired"))
            state.state_version += 1
            effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "identity_cleared"}]
            if public_story_expiry:
                return self._public_story_after_expiry(state, effects, public_story_expiry)
            if state.mode == "safety_stop":
                return self._decision(state, effects + [{"type": "lighting_preset", "preset": "SAFE_STOP"}], "profile_cleared_safety_preserved")
            state.mode = "session_closed" if state.handset == "up" else "idle"
            state.expected_inputs = ["handset_down"] if state.handset == "up" else ["handset_up"]
            return self._decision(state, effects + [{"type": "standby_started" if state.handset == "down" else "lighting_dark"}], "profile_cleared")
        if self.optional_identity and event.event_type in {"IdentityReadyExpired", "IdentityAuthorizationExpired"}:
            if not state.identity_request_id or event.payload.get("request_id") != state.identity_request_id:
                return self._decision(state, [], "stale_identity_expiry")
            deadline = state.identity_ready_deadline if event.event_type == "IdentityReadyExpired" else state.identity_expires_monotonic
            if deadline is None or monotonic_now < deadline:
                return self._decision(state, [], "identity_expiry_not_due")
            if (event.event_type == "IdentityAuthorizationExpired" and state.interaction_open
                    and state.safety_severity == "none"
                    and (state.mode in {"game_menu", "root_menu", "fixed_story_menu"}
                         or (state.mode == "game_active" and state.active_game_id != "word_game"))):
                # The same handset visit continues anonymously. Forget the card
                # and its details, not the visitor’s choice about creative reuse.
                self._clear_identity_only(state, preserve_creative_choice=True)
                if state.game_return_mode == "bear_dialogue":
                    state.game_return_mode = "game_menu"
                state.activity_return_mode = None
                state.state_version += 1
                reason_code = "public_game_identity_expired" if state.mode == "game_active" else "public_menu_identity_expired"
                effects = [{"type": "identity_cleared"}]
                if state.active_audio_id == "NAME_ANSWER":
                    state.expected_inputs = ["speech", *(f"button_{b}" for b in range(1, 8)), "handset_down"]
                    effects = [{"type": "audio_stop"}, {"type": "capture_open"}, *effects]
                return self._decision(state, effects, reason_code)
            self.clear_identity(state, preserve_creative_choice=bool(public_story_expiry))
            state.state_version += 1
            effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "identity_cleared"}]
            if public_story_expiry:
                return self._public_story_after_expiry(state, effects, public_story_expiry)
            if state.mode == "safety_stop":
                return self._decision(state, effects + [{"type": "lighting_preset", "preset": "SAFE_STOP"}], "identity_expired_safety_preserved")
            state.mode = "session_closed" if state.handset == "up" else "idle"
            state.expected_inputs = ["handset_down"] if state.handset == "up" else ["handset_up"]
            state.interaction_route = None
            return self._decision(state, effects + [{"type": "standby_started" if state.handset == "down" else "lighting_dark"}], "identity_expired")
        if (self.optional_identity or state.substate == "soft_end") and state.mode == "session_closed" and event.event_type == "HandsetPlaced":
            state.handset, state.mode, state.substate, state.expected_inputs = "down", "idle", None, ["handset_up"]
            state.state_version += 1
            return self._decision(state, [{"type": "standby_started"}], "closed_handset_placed")
        if event.event_type in {"SessionCancel", "SessionReset"}:
            self.clear_identity(state)
            state.interaction_route = None
            state.silent_mode = False
            state.pending_game_id = None
            state.silent_hold_active = False
            state.silent_hold_started_monotonic = None
            state.silent_hold_next_deadline = None
            state.silent_hold_step = 0
            state.silent_hold_generation += 1
            state.silent_entry_completed = False
            state.mode = ("session_closed" if state.handset == "up" else "idle") if self.optional_identity else ("soft_end" if event.event_type == "SessionCancel" else "session_closed")
            if session_action_authorized and event.event_type == "SessionCancel":
                state.mode = "session_closed"
                state.substate = "soft_end"
            state.expected_inputs = ["handset_down"] if state.handset == "up" else ["handset_up"]
            state.state_version += 1
            lighting = ({"type": "standby_started" if state.handset == "down" else "lighting_dark"} if self.optional_identity
                        or (session_action_authorized and event.event_type == "SessionCancel")
                        else {"type": "lighting_preset", "preset": "READY"})
            return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "identity_cleared"}, lighting], "soft_end" if event.event_type == "SessionCancel" else "session_closed")
        if event.event_type == "SessionStarted":
            if state.substate == "profile_cleanup_failed":
                return self._session_action_noop(state, "session_start_cleanup_failed")
            if state.interaction_open and state.mode not in {"idle", "profile_ready", "soft_end", "session_closed"}:
                return self._session_action_noop(state, "interaction_already_started")
            if state.handset == "down":
                return self._start_silent_session(state, monotonic_now, reason="panel_silent_session_started")
            state.interaction_route = "panel"
            state.silent_mode = False
            state.interaction_idle = False
            state.identity_ready_deadline = None
            state.state_version += 1
            return self._start_exhibition_welcome(state, monotonic_now, reason="panel_session_started")
        if event.event_type == "SessionAudioEnabled":
            if (not state.interaction_open or state.handset != "up" or state.interaction_route != "panel"
                    or state.substate == "profile_cleanup_failed" or state.interaction_idle):
                return self._session_action_noop(state, "panel_audio_unavailable")
            if not state.silent_mode:
                return self._session_action_noop(state, "panel_audio_already_enabled")
            state.silent_mode = False
            state.state_version += 1
            if state.mode == "schedule_weather" and state.pending_tool:
                return self._decision(state, [self._information_effect(state, state.pending_tool)],
                                      "typed_info_after_audio_enabled")
            pending = state.pending_mode
            state.pending_mode = None
            if pending == 'personal_story_topic':
                state.mode = 'personal_story_theme'
                return self._request_story_topic(state)
            if pending == "personal_story_generating" and state.pending_story_theme:
                return self._request_personal_story(state, state.pending_story_theme)
            if pending == "game_active" and state.pending_game_id:
                game_id, state.pending_game_id = state.pending_game_id, None
                return self._start_game(state, game_id, monotonic_now)
            if pending == "fixed_story_playing" and state.active_story_id:
                return self._start_fixed_story(state, state.active_story_id)
            if pending == 'support_menu':
                state.mode = pending
                return self._decision(state, [{'type':'capture_open'}], 'voice_open_pending_activity', clear_audio=True)
            if pending in {"bear_dialogue", "support_intake"}:
                state.mode = pending
                state.expected_inputs = ["speech", "button_7", "handset_down"]
                effects = [{"type": "capture_open"}, {"type": "lighting_preset",
                    "preset": "BEAR_DIALOGUE" if pending == "bear_dialogue" else "SUPPORT"}]
                if pending == "bear_dialogue":
                    state.substate = "dialogue_started"
                    state.dialogue_memory.touch(now)
                    effects.append(self._dialogue_prompt("DIALOGUE_INTRO", self.chat_invitations.select(state)))
                elif pending == "support_intake":
                    effects = [{"type": "lighting_preset", "preset": "SUPPORT"}] + self._support_entry_effects(state)
                return self._decision(state, effects, "panel_audio_pending_started", clear_audio=True)
            effects = self._help_entry(state) if state.mode == "wellbeing_check" else []
            return self._decision(state, effects, "panel_audio_enabled")
        if event.event_type == "InterviewSkipped":
            if (not state.interaction_open or state.profile_status == "identified"
                    or state.mode not in {"exhibition_introduction", "exhibition_name_question",
                        "exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"}):
                return self._session_action_noop(state, "interview_skip_unavailable")
            return self._personal_welcome_menu(state, "exhibition_interview_skipped")
        # A closed/soft-ended session is inert until an authorized profile or explicit
        # anonymous start creates a fresh scenario context. Stray handset,
        # audio and button events must not resurrect it.
        if state.mode in {"soft_end", "session_closed"} and event.event_type not in {"AnonymousStart", "SessionReset"}:
            if not (state.mode == "session_closed" and state.handset == "down"
                    and state.substate == "soft_end" and event.event_type == "HandsetLifted"):
                return self._decision(state, [], "session_closed")
        if event.event_type == "ExhibitionOnboardingComplete":
            if not self.exhibition_mode or state.mode != "exhibition_onboarding_complete":
                return self._decision(state, [], "exhibition_menu_handoff_ignored")
            # The onboarding closing wave is already complete and dark here.
            state.mode, state.substate = "exhibition_menu_tutorial_buttons", "awaiting_menu_audio"
            state.expected_inputs = ["audio_completed", "handset_down"]
            state.menu_tutorial_step = 0
            state.menu_tutorial_phase = "idle"
            state.menu_tutorial_audio_complete = False
            state.menu_prompt_after_wave = True
            state.menu_lit_buttons = []
            state.menu_pressed_buttons = []
            state.menu_repeat_attempts = 0
            state.selected_menu_button = None
            state.selected_menu_action = None
            state.state_version += 1
            return self._decision(state, [
                {"type": "speak", "phrase_id": "PHRASE_008"},
                {"type": "exhibition_menu_tutorial_step", "step": "menu_audio"},
            ], "exhibition_menu_tutorial_started")
        if event.event_type == "MenuTutorialStep":
            if state.root_listing_pending:
                return self._decision(state, [], "exhibition_menu_tutorial_step_ignored")
            if not self.exhibition_mode or state.mode not in {
                "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons",
            }:
                return self._decision(state, [], "exhibition_menu_tutorial_step_ignored")
            phase = str(event.payload.get("phase") or "")
            # Legacy operator/test events remain accepted; production sends
            # explicit digit/full phases tied to the recorded WAV.
            if not phase:
                try:
                    step = int(event.payload.get("step"))
                except (TypeError, ValueError):
                    return self._decision(state, [], "exhibition_menu_tutorial_step_invalid")
                if step != state.menu_tutorial_step + 1 or step not in range(1, 8):
                    return self._decision(state, [], "exhibition_menu_tutorial_step_duplicate")
                state.menu_tutorial_step = step
                state.menu_tutorial_phase = "full"
                state.menu_lit_buttons = list(range(1, step + 1))
                state.state_version += 1
                lighting = {"type": "lighting_preset", "preset": "EXHIBITION_MENU_TUTORIAL",
                            "buttons": list(state.menu_lit_buttons), "tutorial_step": step}
                if step == 7:
                    state.mode, state.substate = "menu_ready", "menu_tutorial_complete"
                    state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                    return self._decision(state, [
                        lighting,
                        {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons)},
                    ], "menu_tutorial_complete")
                state.substate = f"explaining_button_{step}"
                state.expected_inputs = ["menu_tutorial_step", "handset_down"]
                return self._decision(state, [
                    lighting,
                    {"type": "exhibition_menu_tutorial_step", "step": step,
                     "button": step, "buttons": list(state.menu_lit_buttons)},
                ], "menu_tutorial_button_lit")

            try:
                button = int(event.payload.get("button"))
            except (TypeError, ValueError):
                return self._decision(state, [], "exhibition_menu_tutorial_step_invalid")
            expected = state.menu_tutorial_step + 1
            if button != expected or button not in range(1, 8):
                return self._decision(state, [], "exhibition_menu_tutorial_step_duplicate")
            if phase == "digit":
                if state.menu_tutorial_phase not in {"idle", "full"}:
                    return self._decision(state, [], "exhibition_menu_tutorial_phase_duplicate")
                state.menu_tutorial_phase = "digit"
                state.substate = f"explaining_button_{button}_digit"
                state.expected_inputs = ["menu_tutorial_step", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "lighting_preset", "preset": "EXHIBITION_MENU_TUTORIAL_DIGIT",
                     "buttons": list(state.menu_lit_buttons), "digit_button": button,
                     "tutorial_phase": "digit"},
                    {"type": "exhibition_menu_tutorial_step", "button": button,
                     "phase": "digit", "buttons": list(state.menu_lit_buttons)},
                ], "menu_tutorial_digit_lit")
            if phase == "full":
                if state.menu_tutorial_phase != "digit":
                    return self._decision(state, [], "exhibition_menu_tutorial_phase_invalid")
                state.menu_tutorial_step = button
                state.menu_tutorial_phase = "full"
                state.menu_lit_buttons = list(range(1, button + 1))
                state.substate = f"explaining_button_{button}"
                state.expected_inputs = ["menu_tutorial_step", "audio_completed", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "lighting_preset", "preset": "EXHIBITION_MENU_TUTORIAL",
                     "buttons": list(state.menu_lit_buttons), "tutorial_step": button,
                     "tutorial_phase": "full"},
                    {"type": "exhibition_menu_tutorial_step", "button": button,
                     "phase": "full", "buttons": list(state.menu_lit_buttons)},
                ], "menu_tutorial_button_lit")
            return self._decision(state, [], "exhibition_menu_tutorial_phase_invalid")
        # Keep the five-second fallback for failed/late output and pending personalization.
        early_welcome = (clinical_intro_finished and event.event_type == "AudioCompleted"
                         and state.mode == "voice_welcome" and state.welcome_status == "pending"
                         and state.active_audio_id == "WELCOME_RING" and state.playback_lease
                         and event.payload.get("playback_lease") == state.playback_lease
                         and (private_welcome_ready or (state.profile_status == "anonymous"
                              and not state.identity_request_id and not getattr(state, "_welcome_scan_pending", True))))
        if event.event_type == "WelcomeTimerFired" or early_welcome:
            deadline = state.welcome_deadline_monotonic
            if state.mode != "voice_welcome" or state.welcome_status != "pending" or deadline is None:
                return self._decision(state, [], "welcome_timer_not_pending")
            if monotonic_now < deadline and not early_welcome:
                return self._decision(state, [], "welcome_not_due")
            state.welcome_status = "started"
            state.state_version += 1
            if private_welcome_ready:
                return self._decision(state, [{"type": "welcome_ring_stop"}, {
                    "type": "play_private_welcome", "content_id": "PERSONAL_WELCOME",
                }], "personal_welcome_started")
            if self.exhibition_mode and not (self.optional_identity and state.profile_status == 'identified'
                    and state.profile_ref and state.identity_request_id
                    and 'personalize' in state.identity_capabilities
                    and state.identity_expires_monotonic is not None
                    and state.identity_expires_monotonic > monotonic_now):
                state.mode, state.substate = 'exhibition_name_question', 'awaiting_name_question_audio'
                state.expected_inputs = ['button_5', 'button_7', 'audio_completed', 'handset_down']
                state.welcome_status = 'completed'
                return self._decision(state, [{'type': 'welcome_ring_stop'},
                    {'type': 'lighting_preset', 'preset': 'NAME_LISTENING'},
                    {'type': 'speak', 'phrase_id': 'PHRASE_099',
                     'scheduled_deadline_monotonic': deadline, 'started_at_monotonic': monotonic_now},
                    {'type': 'exhibition_onboarding_step', 'step': 'name_question'}],
                    'exhibition_name_question_started')
            return self._decision(state, [{"type": "welcome_ring_stop"}, {
                "type": "speak", "phrase_id": "PHRASE_001",
                "scheduled_deadline_monotonic": deadline,
                "started_at_monotonic": monotonic_now,
            }], "welcome_started")
        if event.event_type == "GameTimer":
            engine = state.game_engine_state
            if (state.mode != "game_active" or state.substate == "game_exit_confirmation" or engine is None
                    or event.payload.get("run_id") != engine.run_id
                    or event.payload.get("round_generation") != engine.round_generation
                    or event.payload.get("timer_generation") != engine.timer_generation
                    or event.payload.get('gesture_generation', 0) != engine.seven_gesture_generation
                    or event.payload.get("deadline") != next_deadline(engine)):
                return self._decision(state, [], "game_timer_stale")
            if state.audio_open and repeat_praise_pending(state) and engine.seven_exit_phase == "idle":
                return self._session_action_noop(state, "game_praise_waiting")
            outcome = timer_step(engine, monotonic_now)
            if (not state.audio_open and outcome.speech_text and outcome.state.phase == "awaiting_prompt"):
                outcome = replace(outcome, state=finish_prompt(outcome.state, monotonic_now).state)
            if (outcome.feedback_id == "PHRASE_041" and state.audio_open and not state.active_audio_id):
                outcome = replace(outcome, state=replace(outcome.state, phase="instruction", demonstration_deadline=None))
            state.game_engine_state = outcome.state
            state.state_version += 1
            if outcome.status == 'exit_requested':
                state.menu_early_choice_button = 7
                decision = self._game_exit(state, "game_exited_by_long_button")
                decision['effects'].insert(0, {'type':'lighting_preset','preset':'GAME_EXIT_HOLD','step':7})
                return decision
            if outcome.status in {'exit_progress','exit_ready'}:
                effects = [{'type':'lighting_preset','preset':'GAME_EXIT_HOLD','step':outcome.state.seven_exit_step}]
                # A delayed first tick may already be showing step 2 or later.
                # Revoke speech on the actual transition, not a frame number.
                if outcome.status == 'exit_progress' and engine.seven_exit_phase == 'pending':
                    state.game_audio_stage = 'idle'
                    effects = [{'type':'audio_stop'}, {'type':'capture_close'}] + effects
                if outcome.status == 'exit_ready' and state.audio_open:
                    effects.append({'type':'speak','phrase_id':'PHRASE_036'})
                return self._decision(state, effects, 'game_' + outcome.status)
            effects = [{"type": "game_wait", "reason": outcome.status,
                        "hints_emitted": outcome.state.hints_emitted}]
            if getattr(engine, 'immersive', False) and outcome.speech_text and state.audio_open:
                return self._decision(state, [{'type':'audio_stop'}, {'type':'capture_close'},
                    self._game_prompt(state, outcome.speech_text, outcome.feedback_id)], 'game_' + outcome.status)
            if outcome.status in {"sequence_demonstration", "sequence_input", "light_hop"}:
                effects.append(self._game_lighting(outcome.state))
            # Do not replace an instruction still playing or fabricate audio
            # on the silent clinical on-hook visual path.
            if outcome.feedback_id and state.audio_open and not state.active_audio_id:
                effects.append({"type": "speak", "phrase_id": outcome.feedback_id})
            return self._decision(state, effects, "game_" + outcome.status)
        if event.event_type == "TimeoutFired":
            if (event.payload.get("state_version") is not None
                    and event.payload.get("state_version") != state.state_version):
                return self._session_action_noop(state, "timeout_stale")
            if state.scene_menu_phase == "repeat_listen":
                repeat_silence = self._scene_menu_repeat_silence(state)
                if repeat_silence is not None:
                    return repeat_silence
            if self.exhibition_mode and state.mode == "exhibition_menu_repeat_listen":
                state.mode, state.substate = "menu_ready", "menu_repeat_defaulted"
                state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "capture_close"},
                    {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons), "repeat_defaulted": True},
                    {"type": "lighting_preset", "preset": "ROOT_MENU"},
                ], "exhibition_menu_repeat_defaulted", clear_audio=True)
            if state.mode == "game_active" and state.substate == "game_exit_confirmation":
                return self._decision(state, [], "game_exit_confirmation_pending")
            if state.mode == "game_active":
                return self._decision(state, [], "game_waiting")
            if state.dialogue_memory.expires_at and now >= state.dialogue_memory.expires_at:
                state.dialogue_memory.clear()
                if state.mode in {"dialogue_suspended_ram", "story_suspended_ram"}:
                    state.mode = "dialogue_memory_expired"
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "clear_private_display"}], "ram_ttl_expired")
            return self._decision(state, [], "timeout_not_due")
        if event.event_type == 'PersonalStoryProgress':
            if state.mode != 'personal_story_generating' or not state.audio_open or state.active_audio_id:
                return self._session_action_noop(state, 'personal_story_progress_skipped')
            return self._decision(state, [{'type': 'speak', 'phrase_id': 'PHRASE_079'}],
                'personal_story_progress')
        if event.event_type == "PersonalStoryReady":
            if state.mode != "personal_story_generating" or not state.interaction_open:
                return self._decision(state, [], "personal_story_result_stale")
            state.mode = "personal_story_playing"
            state.active_story_id = "PERSONAL_STORY"
            state.state_version += 1
            state.expected_inputs = ["button_5", "button_6", "button_7", "handset_down"]
            story_wave = {"type": "lighting_wave_intent", "pattern": "story_preparing_wave", "source": "canonical"}
            return self._decision(state, [{'type':'audio_stop'}, story_wave,
                {"type":"play_personal_story", "content_id":"PERSONAL_STORY"}], "personal_story_ready")
        if event.event_type == "DialogueFallback":
            if (event.source == "local_game_output"
                    and event.payload.get("reason") == "quiet_sequence_output_unavailable"):
                engine = state.game_engine_state
                if (state.mode == "game_active" and state.active_game_id == "repeat_pattern"
                        and state.safety_severity == "none" and engine is not None
                        and engine.waiting_quiet_first_frame and engine.seven_exit_phase == "idle"
                        and engine.run_id == event.payload.get("game_run_id")):
                    return self._game_exit(state, "quiet_sequence_output_unavailable")
                return self._session_action_noop(state, "quiet_sequence_output_stale")
            if event.source == 'name_wait' and event.payload.get('reason') == 'optional_name_wait':
                if (not self.exhibition_mode or state.mode != 'exhibition_name_capture'
                        or state.profile_status != 'anonymous' or state.handset != 'up' or not state.audio_open
                        or state.active_audio_id or state.safety_severity != 'none' or state.interaction_idle
                        or state.onboarding_name_collected or state.display_name or state.name_confirmation_return_to_age
                        or event.payload.get('step') not in {-1, 0, 1}):
                    return self._session_action_noop(state, 'optional_name_wait_stale')
                if event.payload['step'] == -1:
                    if state.pending_name:
                        return self._session_action_noop(state, 'optional_name_wait_stale')
                    return self._exhibition_name_hint(state, 'name_quiet_hint')
                state.pending_name = None
                state.name_confirmation_ready = False
                state.name_confirmation_attempts = state.voice_retry_count = 0
                if event.payload['step'] == 0:
                    return self._exhibition_name_hint(state, 'optional_name_ack', 'Давай без имени.')
                return self._start_exhibition_age(state, 'exhibition_name_skipped_to_age')
            if event.payload.get("reason") == "asr_long_turn" and event.source == "dialogue_asr":
                if (state.mode != "bear_dialogue" or state.safety_severity != "none" or not state.audio_open
                        or state.active_audio_id or state.pending_initiative or state.pending_game_offer):
                    return self._session_action_noop(state, "dialogue_long_retry_stale")
                state.state_version += 1
                return self._decision(state, [self._dialogue_prompt("DIALOGUE_RECOVERY",
                    "Я не всё расслышал. Скажи сначала самое главное.")], "dialogue_recovery_prompt")
            if event.payload.get("reason") == "dialogue_hint":
                if (state.mode != "bear_dialogue" or not state.audio_open or state.active_audio_id
                        or state.safety_severity != "none" or state.pending_initiative or state.pending_game_offer):
                    return self._session_action_noop(state, "dialogue_hint_stale")
                if event.payload.get("step") == 0:
                    text = free_chat_hint(state)
                elif event.payload.get("step") == 2:
                    text = "Можно сказать одно слово. Я подожду."
                else:
                    text = "Я подожду. В меню вернёт стрелочка."
                state.state_version += 1
                return self._decision(state, [self._dialogue_prompt("DIALOGUE_RECOVERY", text)], "dialogue_hint")
            if event.payload.get("reason") == "initiative_offer":
                if (initiative_offer is None or state.mode != "bear_dialogue"
                        or not state.interaction_open or state.safety_severity != "none"):
                    return self._decision(state, [], "initiative_offer_stale")
                state.pending_initiative = initiative_offer
                state.pending_game_offer = state.game_offer_id = None
                state.game_offer_ready = False
                state.activity_notice_target = None
                state.state_version += 1
                state.expected_inputs = ["button_5", "button_7", "audio_completed", "handset_down"]
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                    self._dialogue_prompt("INITIATIVE_OFFER", "")], "initiative_offer_started", clear_audio=True)
            if event.payload.get("reason") == "initiative_execute":
                if (initiative_execution is None or state.mode != "bear_dialogue"
                        or not state.interaction_open or state.safety_severity != "none"):
                    return self._decision(state, [], "initiative_execution_stale")
                kind, target = initiative_execution
                state.pending_initiative = None
                if kind == "game" and any(spec.game_id == target and spec.available for spec in IMMERSIVE_GAME_SPECS):
                    return self._start_game(state, target, monotonic_now, from_dialogue=True)
                if kind == "story":
                    state.activity_return_mode = "bear_dialogue"
                    return self._start_fixed_story(state, target)
                if kind == "catalog" and target in {"games", "stories", "new_stories"}:
                    if target == "new_stories" and not getattr(self, "personal_story_capable", False):
                        return self._decision(state, [], "initiative_execution_invalid")
                    state.activity_return_mode = "bear_dialogue"
                    state.mode = {"games": "game_menu", "stories": "fixed_story_menu",
                                  "new_stories": "personal_story_theme"}[target]
                    state.state_version += 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"}],
                                          "voice_open_activity", clear_audio=True)
                return self._decision(state, [], "initiative_execution_invalid")
            if event.payload.get("reason") == "unsupported_activity_offer":
                if state.mode == "bear_dialogue" and state.interaction_open and state.safety_severity == "none":
                    return self._activity_unavailable(state, "dialogue")
                return self._decision(state, [], "activity_notice_stale")
            if event.payload.get('reason') == 'catalogue_request':
                if state.mode != 'bear_dialogue' or not state.interaction_open or state.safety_severity != 'none':
                    return self._decision(state, [], 'catalogue_request_stale')
                action, target = event.payload.get('action'), event.payload.get('target')
                if action == 'open_catalog' and target in {'games','stories','new_stories'}:
                    if target == 'new_stories' and not getattr(self, 'personal_story_capable', False):
                        return self._decision(state, [], 'catalogue_request_invalid')
                    if target == 'games' and event.payload.get('notice_code') == 'riddles_unavailable':
                        return self._activity_unavailable(state, 'games')
                    state.activity_return_mode = 'bear_dialogue'
                    state.mode = {'games': 'game_menu', 'stories': 'fixed_story_menu',
                                  'new_stories': 'personal_story_theme'}[target]
                    state.state_version += 1
                    return self._decision(state, [{'type':'audio_stop'}, {'type':'capture_close'}], 'voice_open_activity',
                        clear_audio=True, _scene_menu_listing=event.payload.get('listing_requested') is True)
                if action == 'play_story':
                    state.activity_return_mode = 'bear_dialogue'
                    return self._start_fixed_story(state, target)
                if action == 'request_information' and target in {'date','weather','schedule','what_next','where_now','card_doctors'}:
                    state.state_version += 1
                    return self._decision(state, [{'type':'audio_stop'}, {'type':'capture_close'},
                        self._information_effect(state, target)], 'typed_info_requested', clear_audio=True)
                return self._decision(state, [], 'catalogue_request_invalid')
            if event.payload.get("reason") == "direct_game_request":
                game_id = event.payload.get("game_id")
                if (state.mode != "bear_dialogue" or not state.interaction_open
                        or state.safety_severity != "none" or not any(
                            spec.game_id == game_id and spec.available for spec in IMMERSIVE_GAME_SPECS)):
                    return self._decision(state, [], "direct_game_request_stale")
                state.pending_initiative = None
                return self._start_game(state, game_id, monotonic_now, from_dialogue=True)
            if event.payload.get("reason") == "game_offer":
                game_id = event.payload.get("game_id")
                selected = next((spec for spec in IMMERSIVE_GAME_SPECS if spec.game_id == game_id), None)
                question = GAME_OFFER_QUESTIONS.get(selected.game_id) if selected else None
                if state.mode != "bear_dialogue" or not state.interaction_open or selected is None or question is None or state.safety_severity != "none":
                    return self._decision(state, [], "game_offer_stale")
                state.pending_game_offer = selected.game_id
                state.pending_initiative = None
                state.game_offer_id = uuid.uuid4().hex
                state.game_offer_ready = False
                state.expected_inputs = ["audio_completed", "button_7", "handset_down"]
                state.state_version += 1
                prompt = f"{question} {INITIATIVE_CONTROLS}"
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                    {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"},
                    self._dialogue_prompt("DIALOGUE_OFFER", prompt)], "game_offered", clear_audio=True)
            if event.payload.get("reason") in {"word_retry_complete", "word_turn_complete"}:
                if (state.mode != "game_active" or state.active_game_id != "word_game"
                        or state.game_engine_state is None
                        or event.payload.get("game_run_id") != state.game_engine_state.run_id):
                    return self._session_action_noop(state, "word_game_result_stale")
            if (event.payload.get("reason") == "word_retry_complete" and state.mode == "game_active"
                    and state.active_game_id == "word_game" and state.game_engine_state is not None):
                state.game_engine_state = arm_wait(state.game_engine_state, monotonic_now)
                state.state_version += 1
                return self._decision(state, [], "word_game_retry_finished")
            if (event.payload.get("reason") == "word_turn_complete" and state.mode == "game_active"
                    and state.active_game_id == "word_game" and state.game_engine_state is not None):
                engine = state.game_engine_state
                from .age_policy import POLICIES
                limit = POLICIES.get(state.age_band, POLICIES["3-5"]).dialogue_turn_limit
                if engine.round + 1 >= limit:
                    state.game_engine_state = replace(engine, round=engine.round + 1)
                    return self._game_exit(state, "word_game_finished", preserve_output=True)
                state.game_engine_state = arm_wait(replace(engine, round=engine.round + 1,
                    round_generation=engine.round_generation + 1), monotonic_now)
                state.state_version += 1
                return self._decision(state, [], "word_game_turn_finished")
            if (state.mode == "game_active" and state.active_game_id == "word_game"
                    and state.interaction_open):
                reason = str(event.payload.get('reason') or 'provider_or_validation_failure')
                if reason in {'bounded_limit', 'dialogue_exit'}:
                    return self._game_exit(state, 'word_game_finished')
                state.state_version += 1
                return self._decision(state, [{'type':'speak','phrase_id':'PHRASE_104'}],
                                      'word_game_retry', clear_audio=True)
            if (event.payload.get("reason") == "typed_information_unavailable"
                    and (state.mode == "schedule_weather" or is_information_dialogue(state.mode, state.safety_severity))
                    and state.interaction_open):
                state.state_version += 1
                phrase = "PHRASE_101" if event.payload.get("kind") in {"schedule", "what_next", "where_now", 'card_doctors'} else "PHRASE_100"
                return self._decision(state, [{"type": "audio_stop"}, {"type": "speak", "phrase_id": phrase}],
                                      "typed_information_unavailable", clear_audio=True)
            if (event.payload.get("reason") == "personal_story_unavailable"
                    and state.mode in {"personal_story_generating", "personal_story_validating", "personal_story_playing"}
                    and state.interaction_open):
                # One owned failure recording, then a functioning fixed-story
                # chooser. Do not claim a generated story exists or queue two
                # prompts on the same playback lease.
                state.mode = "fixed_story_menu"
                state.expected_inputs = [f"button_{item}" for item in range(1, 6)] + ["button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "STORY_MENU"},
                    {"type": "speak", "phrase_id": "PHRASE_080"},
                ], "personal_story_unavailable", clear_audio=True)
            if state.mode not in {"bear_dialogue", "support_intake"} or not state.interaction_open:
                return self._decision(state, [], "dialogue_fallback_ignored")
            reason = str(event.payload.get("reason") or "provider_or_validation_failure")
            # A current complaint can be admitted by input safety and then
            # deliberately withheld from the language model. A prior notice
            # alone cannot redirect an unrelated failure on a later turn.
            if (event.payload.get("complaint_turn") is True and reason in {"safety_signal", "blocked_input"}
                    and state.mode == "bear_dialogue" and state.non_critical_alert_kind == "child_complaint"):
                state.dialogue_recovery_count = 0
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                    {"type": "speak", "phrase_id": "PHRASE_091"}], "complaint_guidance", clear_audio=True)
            leaving = reason in {"bounded_limit", "dialogue_exit"}
            if not leaving and is_information_dialogue(state.mode, state.safety_severity):
                boundary = (event.payload if event.source == 'bounded_dialogue'
                            and not event.payload.get('complaint_turn') else None)
                return self._dialogue_recovery(state, reason, boundary=boundary)
            phrase_id = "PHRASE_095" if leaving else "PHRASE_104"
            if (leaving and state.mode == "support_intake" and state.safety_severity == "none"
                    and state.activity_return_mode == "bear_dialogue"):
                return self._activity_back(state, "support_returned_to_dialogue")
            if leaving:
                state.mode = "root_menu"
                state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "ROOT_MENU"},
                    {"type": "speak", "phrase_id": phrase_id},
                ], "dialogue_fallback", clear_audio=True)
            state.state_version += 1
            return self._decision(state, [{"type": "speak", "phrase_id": phrase_id}],
                                  "dialogue_fallback", clear_audio=True)
        if event.event_type == "StoryPositionUpdated":
            if state.public_story_checkpoint_pending and not public_story_checkpoint_authorized:
                return self._decision(state, [], "story_checkpoint_ignored")
            if (state.mode not in {"story_pause_announcement", "story_paused"}
                    or str(event.payload.get("story_id") or "") != str(state.active_story_id or "")):
                return self._decision(state, [], "story_checkpoint_ignored")
            state.dialogue_memory.story_checkpoint = {"story_id": state.active_story_id, "offset_ms": max(0, int(event.payload.get("offset_ms", 0)))}
            state.story_checkpoint_confirmed = True
            state.state_version += 1
            if state.mode == 'story_paused':
                state.expected_inputs = ['button_6', 'button_7', 'handset_down']
            pause_cue = {"type": "lighting_story_pause_flash"}
            if state.public_story_checkpoint_pending:
                state.public_story_checkpoint_pending = False
                state.expected_inputs = ["button_6", "button_7", "handset_down"]
                if event.payload.get("resume"):
                    state.mode = "fixed_story_playing"
                    return self._decision(state, [{"type": "story_audio_resume", "story_id": state.active_story_id,
                        "checkpoint": state.dialogue_memory.story_checkpoint}], "public_story_checkpoint_resumed")
                # Same public pause as an already-confirmed handoff. The
                # pending frame suppressed indicator compensation until now.
                pause_cue["public_expiry_frame"] = True
            return self._decision(state, [pause_cue],
                                  "story_checkpoint_updated", clear_audio=state.audio_status == 'paused')
        if event.event_type == 'AudioStarted':
            owner = getattr(state, '_story_memory_owner', None)
            if (owner is not None and state.active_story_id
                    and event.payload.get('response_id') == state.active_story_id == state.active_audio_id
                    and state.playback_lease and event.payload.get('playback_lease') == state.playback_lease
                    and owner.get('playback_lease') == state.playback_lease):
                owner['playback_started'] = True
                owner['current_lease_started'] = True
                state.audio_status = 'playing'
                return self._decision(state, [], 'story_playback_started')
            if (state.audio_open and state.active_audio_id
                    and event.payload.get('response_id') == state.active_audio_id
                    and state.playback_lease and event.payload.get('playback_lease') == state.playback_lease
                    and state.audio_status in {'queued', 'playing'}):
                state.audio_status = 'playing'
                return self._session_action_noop(state, 'audio_playback_started')
            return self._session_action_noop(state, 'audio_playback_start_ignored')
        if event.event_type in {"AudioCompleted", "AudioFailed"}:
            response_id = str(event.payload.get("response_id") or event.payload.get("content_id") or "")
            if state.active_audio_id and response_id != state.active_audio_id:
                return self._decision(state, [], "event_ignored")
            if event.payload.get("playback_lease") and event.payload.get("playback_lease") != state.playback_lease:
                return self._decision(state, [], "event_ignored")
            if (response_id == 'SECTION_ROOT' and state.root_listing_pending
                    and state.active_audio_id == response_id and state.playback_lease
                    and event.payload.get('playback_lease') == state.playback_lease and state.audio_open
                    and state.mode in {'root_menu', 'menu_ready', 'exhibition_menu_tutorial_buttons'}):
                # The separately owned, validated title has ended. Only now
                # may the measured recording and its own light clock start.
                state.root_listing_pending = False
                state.state_version += 1
                return self._decision(state, [{'type': 'speak', 'phrase_id': 'PHRASE_008'}],
                                      'root_menu_listing_started', clear_audio=True)
            if response_id == 'PHRASE_008' and event.event_type == 'AudioFailed' and not state.root_menu_heard:
                state.root_menu_entered = False
            if response_id in {'PHRASE_079', 'PERSONAL_STORY_STARTING'}:
                if (state.mode != 'personal_story_generating' or not state.audio_open
                        or state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._decision(state, [], 'personal_story_cue_stale')
                # This cue acknowledges the same generation, never a new turn.
                failed = event.event_type == 'AudioFailed'
                state.audio_status = 'failed' if failed else 'finished'
                state.expected_inputs = [item for item in state.expected_inputs if item != 'audio_completed']
                return self._decision(state, [],
                    'personal_story_cue_failed' if failed else 'personal_story_cue_finished', clear_audio=True)
            if (event.event_type == 'AudioFailed' and event.payload.get('error_code') == 'story_pause_failed'
                    and state.mode == 'story_paused' and state.audio_status == 'paused'
                    and response_id == state.active_story_id == state.active_audio_id
                    and state.playback_lease and event.payload.get('playback_lease') == state.playback_lease):
                state.audio_status, state.audio_failure_code = 'failed', 'story_pause_failed'
                state.expected_inputs = ['button_7', 'speech', 'handset_down']
                state.state_version += 1
                return self._decision(state, [{'type': 'lighting_wave_pause'}, {'type': 'capture_open'}],
                    'story_pause_failed', clear_audio=True)
            if (state.mode == 'story_paused' and state.audio_status == 'paused'
                    and response_id == state.active_story_id == state.active_audio_id):
                return self._session_action_noop(state, 'story_pause_terminal_ignored')
            if state.mode in {'root_menu', 'menu_ready'} and response_id in {'SECTION_ROOT', 'PHRASE_008'}:
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._decision(state, [], 'root_menu_stale_audio')
                state.audio_status = 'finished' if event.event_type == 'AudioCompleted' else 'failed'
                if event.event_type == 'AudioCompleted' and response_id == 'PHRASE_008':
                    state.root_menu_heard = True
                state.state_version += 1
                return self._decision(state, [{'type': 'lighting_preset', 'preset': 'ROOT_MENU'},
                                              {'type': 'capture_open'}],
                    'root_menu_audio_finished' if event.event_type == 'AudioCompleted' else 'root_menu_audio_failed', clear_audio=True)
            fixed_story_resume_failure = (event.event_type == 'AudioFailed'
                and event.payload.get('error_code') == 'story_resume_failed'
                and state.mode == 'fixed_story_playing'
                and response_id == state.active_story_id == state.active_audio_id
                and state.playback_lease
                and event.payload.get('playback_lease') == state.playback_lease)
            owner = getattr(state, '_story_memory_owner', None)
            # A confirmed, retryable resume failure retires this playback
            # lease, not the selected story episode. Its eventual real
            # completion, cancellation or terminal failure owns memory.
            if (owner is not None and response_id == state.active_story_id == state.active_audio_id
                    and state.playback_lease and event.payload.get('playback_lease') == state.playback_lease
                    and owner.get('playback_lease') == state.playback_lease
                    and not (fixed_story_resume_failure and self._confirmed_story_checkpoint(state))):
                self._finish_story_memory(state,
                    'completed' if event.event_type == 'AudioCompleted' else 'failed',
                    completed=event.event_type == 'AudioCompleted')
            if response_id == "INITIATIVE_OFFER":
                if (state.mode != "bear_dialogue" or not state.pending_initiative
                        or state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "initiative_offer_stale_audio")
                ready = event.event_type == "AudioCompleted"
                state.pending_initiative = replace(state.pending_initiative, ready=True) if ready else None
                state.state_version += 1
                state.expected_inputs = ["speech", *(["button_1"] if ready else []), "button_5", "button_7", "handset_down"]
                return self._decision(state, [{"type": "capture_open"},
                    {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}],
                    "initiative_offer_ready" if ready else "initiative_offer_failed", clear_audio=True)
            if response_id == "ACTIVITY_UNAVAILABLE":
                if (state.mode != "bear_dialogue" or state.safety_severity != "none" or not state.interaction_open
                        or state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "activity_notice_stale_audio")
                choose_games = state.activity_notice_target == "games" and activity_notice_choice_authorized
                state.activity_notice_target = None
                state.state_version += 1
                if choose_games:
                    state.mode, state.activity_return_mode = "game_menu", "bear_dialogue"
                    return self._decision(state, [{"type": "capture_close"}], "activity_notice_chooser", clear_audio=True)
                state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                return self._decision(state, [{"type": "capture_open"}, {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}],
                    "activity_notice_finished", clear_audio=True)
            if (not self.exhibition_mode and state.mode == "voice_welcome"
                    and state.welcome_status == "started" and response_id == "PHRASE_001"
                    and state.active_audio_id == response_id and state.playback_lease
                    and event.payload.get("playback_lease") == state.playback_lease):
                failed = event.event_type == "AudioFailed"
                state.mode, state.welcome_status = "root_menu", "completed"
                state.audio_status = "failed" if failed else "finished"
                state.audio_failure_code = (str(event.payload.get("error_code") or "audio_failed")[:80]
                                            if failed else None)
                state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                state.state_version += 1
                effects = ([{"type": "audio_stop"},
                            {"type": "content_blocked", "error_code": state.audio_failure_code}] if failed else [])
                return self._decision(state, effects + [{"type": "lighting_preset", "preset": "ROOT_MENU"}],
                    "clinical_welcome_failed" if failed else "clinical_welcome_finished", clear_audio=True)
            if (self.exhibition_mode and event.event_type == "AudioFailed"
                    and state.mode == "exhibition_name_question" and response_id == "PHRASE_099"
                    and state.active_audio_id == response_id and state.playback_lease
                    and event.payload.get("playback_lease") == state.playback_lease):
                state.mode = "exhibition_name_capture"
                state.audio_status = "failed"
                state.audio_failure_code = str(event.payload.get("error_code") or "audio_failed")[:80]
                state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"}, {"type": "lighting_preset", "preset": "NAME_LISTENING"},
                    {"type": "capture_open"},
                    {"type": "content_blocked", "error_code": "exhibition_name_audio_unavailable"},
                ], "exhibition_name_question_failed", clear_audio=True)
            if response_id == "NAME_GREETING":
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease
                        or not self.guest_greeting_name(state)):
                    return self._session_action_noop(state, "guest_greeting_stale")
                if (event.event_type == "AudioFailed" and event.source == "canonical_audio_failure"
                        and event.payload.get("error_code") == "dialogue_prompt_unavailable"):
                    # Render failed before any PCM. Never repeat a partly heard line.
                    state.state_version += 1
                    return self._decision(state, [{"type": "speak", "phrase_id": "PHRASE_107"}],
                        "guest_greeting_unavailable", clear_audio=True)
            if response_id == "NAME_ANSWER":
                if (state.mode not in NAME_ANSWER_MODES or state.active_audio_id != response_id
                        or not state.playback_lease or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "name_answer_stale_audio")
                state.audio_status = "failed" if event.event_type == "AudioFailed" else "finished"
                state.state_version += 1
                if state.mode == "exhibition_name_question":
                    state.mode = "exhibition_name_capture"
                elif state.mode == "exhibition_age_prompt":
                    state.mode = "exhibition_age_selection"
                if state.mode == "exhibition_name_capture":
                    if state.pending_name and not state.name_confirmation_ready:
                        return self._decision(state, [{"type": "dialogue_prompt", "content_id": "NAME_CONFIRMATION"}],
                            "name_answer_finished", clear_audio=True)
                    buttons = [1, 5, 7] if state.pending_name else [5, 7]
                elif state.mode in {"root_menu", "menu_ready", "exhibition_age_selection"}:
                    buttons = range(1, 8)
                else:
                    buttons = [5, 7]
                state.expected_inputs = ["speech", *(f"button_{button}" for button in buttons), "handset_down"]
                return self._decision(state, [{"type": "capture_open"}], "name_answer_finished", clear_audio=True)
            if (self.exhibition_mode and response_id in {"NAME_CONFIRMATION", "AGE_ACCEPTED"}):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "onboarding_prompt_stale_audio")
                if response_id == "NAME_CONFIRMATION" and state.mode == "exhibition_name_capture" and state.pending_name:
                    if event.event_type == "AudioFailed":
                        return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
                    state.name_confirmation_ready = True
                    state.expected_inputs = ["speech", "button_1", "button_5", "button_7", "handset_down"]
                    state.state_version += 1
                    return self._decision(state, [{"type": "capture_open"}],
                        "exhibition_name_confirmation_ready", clear_audio=True)
                if response_id == "AGE_ACCEPTED" and state.mode == "exhibition_age_complete":
                    state.state_version += 1
                    return self._decision(state, [self._guest_greeting_effect(state)],
                        "exhibition_age_acknowledged", clear_audio=True)
                return self._decision(state, [], "onboarding_prompt_stale_audio")
            if (self.exhibition_mode and state.mode in {"exhibition_name_capture", "exhibition_age_selection"}
                    and response_id == "STT_BUSY"):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "stt_busy_stale_audio")
                state.audio_status = "failed" if event.event_type == "AudioFailed" else "finished"
                state.expected_inputs = ([*(f"button_{button}" for button in range(1, 8))]
                    if state.mode == "exhibition_age_selection" else
                    (["button_1", "button_5", "button_7"] if state.pending_name and state.name_confirmation_ready else ["button_5", "button_7"])) + ["speech", "handset_down"]
                state.state_version += 1
                return self._decision(state, [{"type": "capture_open"}], "stt_busy_retry_ready", clear_audio=True)
            if (self.exhibition_mode and state.mode == "exhibition_age_selection" and response_id == "AGE_CLARIFY"):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "exhibition_age_clarification_stale_audio")
                state.audio_status = "failed" if event.event_type == "AudioFailed" else "finished"
                state.state_version += 1
                state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
                return self._decision(state, [{"type": "capture_open"}], "exhibition_age_clarification_ready", clear_audio=True)
            if (self.exhibition_mode and state.mode == "exhibition_age_selection"
                    and response_id in {"PHRASE_074", "PHRASE_075"}
                    and (event.event_type == "AudioCompleted" or response_id == "PHRASE_074")):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "exhibition_age_hint_stale_audio")
                state.state_version += 1
                state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
                return self._decision(state, [{"type": "capture_open"}], "exhibition_age_retry_ready", clear_audio=True)
            if (self.exhibition_mode and state.mode == "exhibition_name_capture"
                    and response_id == "NAME_BUTTON_HINT"):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._decision(state, [], "exhibition_name_hint_stale_audio")
                failed = event.event_type == "AudioFailed"
                state.audio_status = "failed" if failed else "finished"
                state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [{"type": "capture_open"}],
                    "exhibition_name_hint_failed" if failed else "exhibition_name_hint_finished", clear_audio=True)
            if (self.exhibition_mode and event.event_type == "AudioFailed"
                    and state.mode in {"exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"}
                    and response_id in {"PHRASE_108", "PHRASE_075"}
                    and state.active_audio_id == response_id and state.playback_lease
                    and event.payload.get("playback_lease") == state.playback_lease):
                state.mode = "exhibition_age_selection"
                state.audio_status = "failed"
                state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "lighting_wave_intent", "pattern": "age_digits_wave", "groups": "digits", "source": "canonical"},
                    {"type": "capture_open"},
                    {"type": "content_blocked", "error_code": "exhibition_age_audio_unavailable"},
                ], "exhibition_age_audio_failed", clear_audio=True)
            if response_id in HELP_AUDIO:
                if (state.mode != "wellbeing_check" or not state.audio_open or state.safety_severity != "none"
                        or not owns_prompt(state.support_question_kind, response_id) or state.active_audio_id != response_id
                        or not state.playback_lease or event.payload.get("playback_lease") != state.playback_lease):
                    return self._session_action_noop(state, "wellbeing_audio_stale")
                failed = event.event_type == "AudioFailed"
                state.audio_status = "failed" if failed else "finished"
                state.audio_failure_code = "wellbeing_audio_unavailable" if failed else None
                state.expected_inputs = ["button_5", "button_7", "speech", "handset_down"]
                # Keep the same ownership for speech admitted during this prompt.
                effects = ([{"type": "audio_stop"}, {"type": "lighting_preset", "preset": "HELP"}]
                           if failed else [])
                return self._decision(state, effects + [{"type": "capture_open"}],
                    "wellbeing_audio_failed" if failed else "wellbeing_audio_finished", clear_audio=True)
            if (response_id in {'PHRASE_071', 'CONCERN_GUIDE'}
                    and state.mode == 'support_intake' and state.safety_severity == 'concern'):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'concern_stale_audio')
                failed = event.event_type == 'AudioFailed'
                state.audio_status = 'failed' if failed else 'finished'
                state.expected_inputs = ['speech', 'button_5', 'button_7', 'handset_down']
                state.state_version += 1
                return self._decision(state, [{'type': 'capture_open'},
                    {'type': 'lighting_preset', 'preset': 'CONCERN'}],
                    'concern_audio_failed' if failed else 'concern_audio_finished', clear_audio=True)
            if (response_id in {'PHRASE_104', 'PHRASE_074', 'DIALOGUE_RECOVERY', 'PHRASE_091'}
                    and is_information_dialogue(state.mode, state.safety_severity)):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'dialogue_recovery_stale_audio')
                failed = event.event_type == 'AudioFailed'
                state.audio_status = 'failed' if failed else 'finished'
                state.expected_inputs = ['speech', 'button_5', 'button_7', 'handset_down']
                state.state_version += 1
                return self._decision(state, ([{'type': 'audio_stop'}] if failed else []) +
                    [{'type': 'capture_open'}, {'type': 'lighting_preset',
                        'preset': 'BEAR_DIALOGUE' if state.mode == 'bear_dialogue' else 'SUPPORT'}],
                    'dialogue_recovery_failed' if failed else 'dialogue_recovery_finished',
                    clear_audio=True)
            if response_id in {'DIALOGUE_GOODBYE', 'PHRASE_012'} and state.mode == 'bear_dialogue':
                if (not state.audio_open or state.safety_severity != 'none'
                        or state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'dialogue_goodbye_stale')
                failed = event.event_type == 'AudioFailed'
                if (failed and response_id == 'DIALOGUE_GOODBYE'
                        and event.source == 'canonical_audio_failure'
                        and event.payload.get('error_code') == 'dialogue_prompt_unavailable'):
                    # The renderer failed before any PCM was dispatched. Only in
                    # this case may a single recorded, nameless goodbye replace it.
                    state.state_version += 1
                    return self._decision(state, [{'type': 'speak', 'phrase_id': 'PHRASE_012'}],
                        'dialogue_goodbye_fallback', clear_audio=True)
                state.mode = 'root_menu'
                state.expected_inputs = [*(f'button_{i}' for i in range(1, 8)), 'speech', 'handset_down']
                state.state_version += 1
                # Only this terminal may give Home the speaker. Never replay a
                # possibly partly heard farewell after a late playback failure.
                return self._decision(state, ([{'type': 'audio_stop'}] if failed else []) +
                    [{'type': 'lighting_preset', 'preset': 'ROOT_MENU'}],
                    'dialogue_goodbye_failed' if failed else 'dialogue_goodbye_finished', clear_audio=True)
            if response_id in {"GAME_PRAISE", "GAME_HINT"}:
                feedback = "game_praise" if response_id == "GAME_PRAISE" else "game_hint"
                if (state.mode != "game_active" or state.active_audio_id != response_id
                        or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._session_action_noop(state, feedback + "_stale")
                failed = event.event_type == "AudioFailed"
                if response_id == "GAME_PRAISE":
                    # Only this matching natural/failure terminal transfers
                    # the spoken reward floor back to the next demonstration.
                    _resume_repeat_praise_demo(state, monotonic_now)
                state.audio_status = "failed" if failed else "finished"
                state.state_version += 1
                effects = [{"type": "capture_open"}] if state.interaction_open else []
                if (state.game_engine_state is not None
                        and state.game_engine_state.game_id == "repeat_pattern"
                        and state.game_engine_state.phase == "instruction"):
                    state.game_engine_state = begin_demonstration(state.game_engine_state, monotonic_now)
                    effects.append(self._game_lighting(state.game_engine_state))
                return self._decision(
                    state, effects,
                    feedback + ("_failed" if failed else "_finished"),
                    clear_audio=True,
                )
            if response_id in {"DIALOGUE_INTRO", "DIALOGUE_OFFER", "DIALOGUE_RETURN", "DIALOGUE_FINISH", "CLINIC_INTRO", "PROCEDURE_PAIN_QUESTION", "PROCEDURE_PAIN_CLARIFY", "PAIN_CLARIFY", "FEAR_CLARIFY"}:
                if (not state.active_audio_id or not event.payload.get("playback_lease")
                        or event.payload["playback_lease"] != state.playback_lease):
                    return self._decision(state, [], "dialogue_prompt_stale_audio")
                state.state_version += 1
                if (event.event_type == "AudioCompleted" and state.mode == "bear_dialogue"
                        and response_id in {"DIALOGUE_INTRO", "DIALOGUE_RETURN"}):
                    state._native_chat_natural_terminal = (response_id, state.playback_lease, state.state_version)
                if response_id == "DIALOGUE_OFFER" and state.pending_game_offer:
                    if event.event_type == "AudioFailed":
                        state.pending_game_offer = state.game_offer_id = None
                        state.game_offer_ready = False
                        state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                        return self._decision(state, [{"type": "capture_open"},
                            {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}], "game_offer_failed", clear_audio=True)
                    state.game_offer_ready = True
                    state.expected_inputs = ["speech", "button_1", "button_7", "handset_down"]
                    return self._decision(state, [{"type": "capture_open"},
                        {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}], "game_offer_ready", clear_audio=True)
                return self._decision(state, [{"type": "capture_open"}] if (state.mode == "bear_dialogue"
                    or (response_id == "DIALOGUE_INTRO" and is_information_dialogue(state.mode, state.safety_severity))) else [],
                                      "dialogue_prompt_finished", clear_audio=True)
            if response_id in {'DAY_CLARIFY', 'MENU_CLARIFY', 'STORY_GUIDE'}:
                if state.active_audio_id != response_id or event.payload.get('playback_lease') != state.playback_lease:
                    return self._decision(state, [], 'stale_audio_completed')
                state.audio_status = 'failed' if event.event_type == 'AudioFailed' else 'finished'
                state.state_version += 1
                return self._decision(state, [{'type': 'capture_open'}], 'clarify_audio_ready', clear_audio=True)
            if response_id == 'PERSONAL_STORY_TOPIC':
                if (state.mode != 'personal_story_theme' or state.substate != 'individual_story_topic'
                        or state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'story_topic_stale_audio')
                state.state_version += 1
                return self._decision(state, [{'type': 'capture_open'}],
                    'personal_story_topic_failed' if event.event_type == 'AudioFailed' else 'personal_story_topic_ready',
                    clear_audio=True)
            menu_result = self._scene_menu_audio(state, event, response_id)
            if menu_result is not None: return menu_result
            if response_id == "RINGTONE" and state.handset_invitation and not state.pickup_ring_pending:
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._session_action_noop(state, "handset_ring_stale")
                state.audio_status = "finished" if event.event_type == "AudioCompleted" else "failed"
                state.state_version += 1
                return self._decision(state, [], "handset_ring_finished" if event.event_type == "AudioCompleted" else "handset_ring_failed", clear_audio=True)
            if response_id == "WELCOME_RING" and state.mode == "voice_welcome" and state.welcome_status == "pending":
                # The optional ring must never complete the welcome or cancel
                # its timer. It still has an owned terminal playback state.
                state.audio_status = "finished" if event.event_type == "AudioCompleted" else "failed"
                state.state_version += 1
                return self._decision(state, [], "ringtone_finished" if event.event_type == "AudioCompleted"
                                      else "ringtone_failed", clear_audio=True)
            if (state.pickup_ring_pending and (response_id == "WELCOME_RING"
                    or (response_id == "RINGTONE" and state.handset_invitation and state.audio_open))):
                if (state.active_audio_id != response_id or not state.playback_lease
                        or event.payload.get("playback_lease") != state.playback_lease):
                    return self._session_action_noop(state, "pickup_ring_stale")
                state.pickup_ring_pending = False
                state.audio_status = "finished" if event.event_type == "AudioCompleted" else "failed"
                state.state_version += 1
                # Consume exactly the original item/page, including an in-page tool.
                state.handset_invitation = None
                deferred = self._complete_deferred_handset_action(state, monotonic_now)
                if deferred is not None:
                    return deferred
                effects: list[dict[str, Any]] = []
                if state.mode in {"game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather", "support_menu"}:
                    from .scene_menus import SCENE_AUDIO, section_prompt
                    if state.mode not in state.menu_entries and getattr(self, "menu_voice_capable", False):
                        state.scene_menu_phase = "narrating"
                        can_voice_interrupt = (
                            state.mode in {"game_menu", "fixed_story_menu", "support_menu", "schedule_weather"}
                            or (state.mode == "personal_story_theme" and getattr(self, "personal_story_capable", False))
                        )
                        effects.extend([
                            {"type": "capture_open" if can_voice_interrupt else "capture_close"},
                            {"type": "narrate_scene_menu", "content_id": SCENE_AUDIO[state.mode], "scene": state.mode},
                        ])
                    else:
                        state.scene_menu_phase = "orienting"
                        effects.extend([section_prompt(state.mode), {"type": "capture_open"}])
                elif state.mode in {"root_menu", "menu_ready"}:
                    effects.extend([self._root_menu_prompt(state), {"type": "capture_open"}])
                elif state.mode == "wellbeing_check":
                    effects.extend(self._help_entry(state))
                elif state.mode == "game_active":
                    if (state.game_engine_state is not None
                            and getattr(state.game_engine_state, "immersive", False)
                            and state.game_audio_stage in {"starting", "prompt"}):
                        effects.append(self._game_prompt(state))
                    else:
                        effects.append({"type": "capture_open"})
                else:
                    effects.append({"type": "capture_open"})
                return self._decision(
                    state,
                    effects,
                    "pickup_ring_finished" if event.event_type == "AudioCompleted" else "pickup_ring_failed",
                    clear_audio=True,
                )
            if response_id == "WELCOME_RING":
                return self._session_action_noop(state, "pickup_ring_stale")
            if (state.mode == "game_active" and state.game_engine_state is not None
                    and getattr(state.game_engine_state, 'immersive', False)
                    and response_id in {"PHRASE_020", "GAME_PROMPT"}):
                if (not state.active_audio_id or not event.payload.get('playback_lease')
                        or event.payload['playback_lease'] != state.playback_lease):
                    return self._decision(state, [], 'game_prompt_stale_audio')
                if response_id == 'PHRASE_020' and state.game_audio_stage == 'starting':
                    state.state_version += 1
                    return self._decision(state, [self._game_prompt(state)], 'game_prompt_started', clear_audio=True)
                if response_id == 'GAME_PROMPT' and state.game_audio_stage == 'prompt':
                    if event.event_type == 'AudioFailed':
                        if state.active_game_id == "word_game":
                            state.game_engine_state = arm_wait(replace(state.game_engine_state, phase="playing"),
                                                               monotonic_now, reset_hints=False)
                            state.game_audio_stage = "playing"
                            state.state_version += 1
                            return self._decision(state, [{"type": "capture_open"}],
                                                  "word_game_prompt_recovered", clear_audio=True)
                        if state.game_prompt_retry_count < 1:
                            state.game_prompt_retry_count += 1
                            state.state_version += 1
                            return self._decision(state, [self._game_prompt(state)], 'game_prompt_retried', clear_audio=True)
                        # Do not open silent answers or arm a 15s wait timer when the question was never heard.
                        state.game_audio_stage = 'prompt_failed'
                        state.audio_status = 'failed'
                        state.audio_failure_code = 'game_prompt_audio_unavailable'
                        state.expected_inputs = ['button_5', 'button_7', 'handset_down']
                        state.state_version += 1
                        return self._decision(state, [
                            {"type": "content_blocked", "error_code": "game_prompt_audio_unavailable"},
                            {"type": "lighting_preset", "preset": "CONCERN"},
                        ], 'game_prompt_audio_failed', clear_audio=True)
                    state.game_prompt_retry_count = 0
                    outcome = finish_prompt(state.game_engine_state, monotonic_now)
                    state.game_engine_state = outcome.state
                    state._game_prompt_completed = (outcome.state.run_id, outcome.state.round_generation,
                        outcome.state.seven_gesture_generation, state.playback_lease)
                    state.game_audio_stage = 'playing'
                    state.expected_inputs = ['button','speech','handset_down']
                    state.state_version += 1
                    return self._decision(state, [self._game_lighting(outcome.state),
                        {'type':'capture_open'}], 'game_prompt_finished', clear_audio=True)
                return self._decision(state, [], 'game_prompt_terminal_ignored')
            if (state.mode == 'game_active' and state.active_game_id == 'word_game'
                    and response_id == 'PHRASE_104' and state.active_audio_id == 'PHRASE_104'):
                if (not event.payload.get('playback_lease')
                        or event.payload['playback_lease'] != state.playback_lease):
                    return self._decision(state, [], 'word_game_retry_stale_audio')
                state.audio_status = 'failed' if event.event_type == 'AudioFailed' else 'finished'
                if state.game_engine_state is not None:
                    state.game_engine_state = arm_wait(state.game_engine_state, monotonic_now, reset_hints=False)
                state.state_version += 1
                return self._decision(state, [{'type':'capture_open'}], 'word_game_retry_finished', clear_audio=True)
            game_instruction_ids = {spec.instruction_phrase_id for spec in AVAILABLE_GAME_SPECS} | {"PHRASE_036", "PHRASE_041", "PHRASE_042"}
            if ((state.mode == "game_active" and state.substate != "game_exit_confirmation"
                    and response_id in game_instruction_ids)
                    or (state.mode == "root_menu"
                        and response_id == "PHRASE_028")) and state.active_audio_id == response_id:
                # Optional instructions never own playable visual state. Only
                # this exact active lease may finish; no scoring/navigation.
                if not event.payload.get("playback_lease") or event.payload["playback_lease"] != state.playback_lease:
                    return self._decision(state, [], "game_instruction_stale_audio")
                failed = event.event_type == "AudioFailed"
                state.audio_status = "failed" if failed else "finished"
                state.audio_failure_code = "game_instruction_audio_unavailable" if failed else None
                state.state_version += 1
                effects = ([{"type": "content_blocked", "error_code": "game_instruction_audio_unavailable"}]
                           if failed else [])
                if (state.mode == "game_active" and state.interaction_open and response_id == "PHRASE_035"
                        and state.game_engine_state is not None and state.game_engine_state.hold_ready
                        and state.game_engine_state.target in state.game_engine_state.held):
                    effects.append({"type": "speak", "phrase_id": "PHRASE_036"})
                if (state.game_engine_state is not None and state.game_engine_state.phase == "instruction"
                        and state.game_engine_state.game_id == "repeat_pattern" and response_id in {"PHRASE_040", "PHRASE_041"}):
                    state.game_engine_state = begin_demonstration(state.game_engine_state, monotonic_now)
                    effects.append(self._game_lighting(state.game_engine_state))
                return self._decision(state, effects,
                    "game_instruction_audio_failed" if failed else "game_instruction_audio_finished", clear_audio=True)
            if (state.mode == "game_active" and state.substate == "game_exit_confirmation"
                    and response_id == "PHRASE_062" and state.active_audio_id == "PHRASE_062"):
                # This optional voice hint does not own the visual choice. A
                # failed speaker must not turn working buttons into a dead end.
                failed = event.event_type == "AudioFailed"
                state.audio_status = "failed" if failed else "finished"
                state.audio_failure_code = "game_exit_audio_unavailable" if failed else None
                state.state_version += 1
                effects = ([{"type": "content_blocked", "error_code": "game_exit_audio_unavailable"}]
                           if failed else [])
                return self._decision(state, effects,
                    "game_exit_audio_failed" if failed else "game_exit_audio_finished", clear_audio=True)
        if (event.event_type in {"AudioCompleted", "AudioFailed"} and state.mode == "personal_story_playing"
                and event.payload.get("response_id") == "PERSONAL_STORY"):
            if (state.active_audio_id != "PERSONAL_STORY" or not event.payload.get("playback_lease")
                    or event.payload["playback_lease"] != state.playback_lease):
                return self._decision(state, [], "personal_story_completion_stale")
            if event.event_type == "AudioFailed":
                return self._activity_back(state, "personal_story_playback_failed")
            if state.activity_return_mode == "bear_dialogue" and state.interaction_open:
                return self._activity_back(
                    state,
                    "personal_story_finished" if event.event_type == "AudioCompleted" else "personal_story_playback_failed",
                )
            state.mode = "root_menu"
            state.active_story_id = None
            state.state_version += 1
            return self._decision(state, [{"type":"audio_stop"}, {"type":"lighting_preset","preset":"ROOT_MENU"}],
                                  "personal_story_finished" if event.event_type == "AudioCompleted" else "personal_story_playback_failed", clear_audio=True)
        if (event.event_type in {"AudioCompleted", "AudioFailed"} and state.mode == "schedule_weather"
                and (response_id.startswith("TYPED_") or response_id in {"PHRASE_100", "PHRASE_101"})):
            failed = event.event_type == "AudioFailed"
            state.audio_status = "failed" if failed else "finished"
            state.audio_failure_code = str(event.payload.get("error_code") or "audio_failed")[:80] if failed else None
            state.state_version += 1
            effects = [{"type": "capture_open"}] if state.audio_open and state.interaction_open else []
            return self._decision(state, effects, "typed_information_finished", clear_audio=True)
        if (event.event_type in {'AudioCompleted', 'AudioFailed'}
                and is_information_dialogue(state.mode, state.safety_severity)
                and state.dialogue_information_kind and response_id in {
                    'TYPED_'+state.dialogue_information_kind.upper(), 'PHRASE_100', 'PHRASE_101'}):
            state.dialogue_information_kind = None
            state.state_version += 1
            return self._decision(state, [{'type':'capture_open'}], 'typed_information_finished', clear_audio=True)
        if (event.event_type in {"AudioCompleted", "AudioFailed"}
                and state.mode in {"fixed_story_menu", "root_menu", "bear_dialogue"}
                and response_id == "PHRASE_080" and state.active_audio_id == "PHRASE_080"):
            if not event.payload.get("playback_lease") or event.payload["playback_lease"] != state.playback_lease:
                return self._decision(state, [], "personal_story_failure_stale_audio")
            state.state_version += 1
            effects = [{"type": "capture_open"}] if state.mode == "bear_dialogue" and state.interaction_open else []
            return self._decision(state, effects,
                "personal_story_failure_finished" if event.event_type == "AudioCompleted"
                else "personal_story_failure_audio_failed", clear_audio=True)
        if event.event_type == "AudioCompleted" and state.mode == "fixed_story_menu" and state.story_menu_hint_active:
            if (response_id != "PHRASE_075" or not event.payload.get("playback_lease")
                    or event.payload["playback_lease"] != state.playback_lease):
                return self._decision(state, [], "story_menu_hint_stale_audio")
            state.story_menu_hint_active = False
            return self._decision(state, [], "story_menu_hint_finished", clear_audio=True)
        if (event.event_type == "AudioCompleted" and state.mode == "personal_welcome_listen"
                and response_id == "PHRASE_074"):
            state.state_version += 1
            return self._decision(state, [{"type": "capture_open"}], "personal_welcome_retry_ready", clear_audio=True)
        if (event.event_type == "AudioCompleted" and state.mode == "voice_welcome"
                and response_id == "PERSONAL_WELCOME" and state.welcome_status == "started"):
            state.welcome_status = "completed"
            return self._personal_welcome_menu(state, "personal_welcome_menu_started")
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "voice_welcome":
            if str(event.payload.get("response_id") or "") != "PHRASE_001" or state.welcome_status != "started":
                return self._decision(state, [], "exhibition_welcome_completion_ignored")
            if (self.optional_identity and state.profile_status == "identified"
                    and state.profile_ref and state.identity_request_id
                    and "personalize" in state.identity_capabilities
                    and state.identity_expires_monotonic is not None
                    and state.identity_expires_monotonic > monotonic_now):
                # The validated JSON card owns personalization. Do not replace
                # its name/age with the exhibition interview, including when an
                # optional field is missing: the existing unknown-age policy is
                # a difficulty default, not a claim about this child's age.
                state.mode, state.substate = "exhibition_menu_tutorial_prompt", "awaiting_menu_prompt_audio"
                state.expected_inputs = ["audio_completed", "handset_down"]
                state.welcome_status = "completed"
                state.menu_prompt_after_wave = True
                state.state_version += 1
                return self._decision(state, [
                    {"type": "speak", "phrase_id": "PHRASE_007"},
                    {"type": "exhibition_onboarding_step", "step": "authorized_profile_ready"},
                ], "authorized_profile_menu_started", clear_audio=True)
            state.mode, state.substate = "exhibition_name_question", "awaiting_name_question_audio"
            state.expected_inputs = ["button_5", "button_7", "audio_completed", "handset_down"]
            state.welcome_status = "completed"
            state.state_version += 1
            return self._decision(state, [
                {"type": "lighting_preset", "preset": "NAME_LISTENING"},
                {"type": "speak", "phrase_id": "PHRASE_099"},
                {"type": "exhibition_onboarding_step", "step": "name_question"},
            ], "exhibition_name_question_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_introduction":
            if str(event.payload.get("response_id") or "") != "PHRASE_078":
                return self._decision(state, [], "exhibition_introduction_completion_ignored")
            state.mode, state.substate = "exhibition_name_question", "awaiting_name_question_audio"
            state.expected_inputs = ["button_5", "button_7", "audio_completed", "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "lighting_preset", "preset": "NAME_LISTENING"},
                {"type": "speak", "phrase_id": "PHRASE_099"},
                {"type": "exhibition_onboarding_step", "step": "name_question"},
            ], "exhibition_name_question_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_name_question":
            if (event.payload.get("response_id") != "PHRASE_099" or state.active_audio_id != "PHRASE_099"
                    or not state.playback_lease or event.payload.get("playback_lease") != state.playback_lease):
                return self._decision(state, [], "exhibition_name_question_completion_ignored")
            # Open listening immediately. Only the monitor may later offer
            # the optional skip; do not interrupt a reply at the question edge.
            state.mode = "exhibition_name_capture"
            state.expected_inputs = ["speech", *(f"button_{n}" for n in range(1,8)), "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "capture_open"}, {"type": "lighting_preset", "preset": "NAME_LISTENING"},
                {"type": "exhibition_onboarding_step", "step": "name_capture"},
            ], "exhibition_name_capture_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_name_capture":
            if str(event.payload.get("response_id") or "") != "PHRASE_074":
                return self._decision(state, [], "exhibition_name_audio_completion_ignored")
            state.state_version += 1
            return self._decision(state, [{"type": "capture_open"}], "exhibition_name_retry_ready", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode in {"exhibition_age_prompt", "exhibition_age_hint"}:
            expected_audio = "PHRASE_108" if state.mode == "exhibition_age_prompt" else "PHRASE_075"
            if (str(event.payload.get("response_id") or "") != expected_audio
                    or state.active_audio_id != expected_audio or not state.playback_lease
                    or event.payload.get("playback_lease") != state.playback_lease):
                return self._decision(state, [], "exhibition_age_question_completion_ignored")
            state.mode, state.substate = "exhibition_age_selection", "awaiting_age_button"
            state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "lighting_wave_intent", "pattern": "age_digits_wave", "groups": "digits", "source": "canonical"},
                {"type": "capture_open"},
                {"type": "exhibition_onboarding_step", "step": "age_selection"},
            ], "exhibition_age_selection_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_age_complete":
            if (str(event.payload.get("response_id") or "") not in {"PHRASE_107", "NAME_GREETING"}
                    or event.payload.get("response_id") != state.active_audio_id):
                return self._decision(state, [], "exhibition_closing_audio_completion_ignored")
            state.mode, state.substate = "exhibition_onboarding_complete", "awaiting_onboarding_wave"
            state.expected_inputs = ["onboarding_wave_complete", "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "lighting_wave_intent", "pattern": "onboarding_closing_wave",
                 "groups": "buttons", "source": "canonical", "hold_on_complete": False,
                 "completion_event": "ExhibitionOnboardingComplete"},
                {"type": "exhibition_onboarding_step", "step": "onboarding_ready"},
            ], "exhibition_onboarding_ready", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_menu_tutorial_intro":
            if str(event.payload.get("response_id") or "") != "PHRASE_016":
                return self._decision(state, [], "exhibition_menu_audio_completion_ignored")
            state.mode, state.substate = "exhibition_menu_tutorial_prompt", "awaiting_menu_prompt_audio"
            state.expected_inputs = ["audio_completed", "handset_down"]
            state.state_version += 1
            return self._decision(state, [{"type": "speak", "phrase_id": "PHRASE_007"}], "exhibition_menu_prompt_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_menu_tutorial_prompt":
            if str(event.payload.get("response_id") or "") != "PHRASE_007":
                return self._decision(state, [], "exhibition_menu_audio_completion_ignored")
            state.mode, state.substate = "exhibition_menu_tutorial_buttons", "explaining_button_1"
            state.expected_inputs = ["menu_tutorial_step", "audio_completed", "handset_down"]
            state.menu_tutorial_step = 0
            state.menu_tutorial_audio_complete = False
            state.state_version += 1
            return self._decision(state, [{"type": "speak", "phrase_id": "PHRASE_008"}], "exhibition_menu_buttons_started", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode in {
            "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons",
        }:
            if (str(event.payload.get("response_id") or "") != "PHRASE_008" or state.menu_tutorial_audio_complete
                    or state.active_audio_id != 'PHRASE_008' or not state.playback_lease
                    or event.payload.get('playback_lease') != state.playback_lease):
                return self._decision(state, [], "exhibition_menu_audio_completion_ignored")
            state.root_menu_heard = True
            state.menu_tutorial_audio_complete = True
            state.mode, state.substate = "exhibition_menu_wave", "awaiting_menu_wave"
            state.expected_inputs = ["menu_wave_complete", "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "lighting_wave_intent", "pattern": "menu_buttons_wave",
                 "groups": "menu_buttons", "source": "canonical", "hold_on_complete": True,
                 "completion_event": "ExhibitionMenuWaveComplete"},
                {"type": "exhibition_menu_tutorial_step", "step": "menu_wave"},
            ], "exhibition_menu_audio_completed", clear_audio=True)
        if event.event_type == "ExhibitionMenuWaveComplete" and self.exhibition_mode:
            if state.mode != "exhibition_menu_wave":
                return self._decision(state, [], "exhibition_menu_wave_completion_ignored")
            state.state_version += 1
            if state.menu_prompt_after_wave:
                state.mode, state.substate = "exhibition_menu_repeat_prompt", "awaiting_repeat_prompt_audio"
                state.expected_inputs = ["audio_completed", "handset_down"]
                state.menu_repeat_attempts = 0
                return self._decision(state, [
                    {"type": "speak", "phrase_id": "PHRASE_009"},
                    {"type": "exhibition_menu_tutorial_step", "step": "repeat_prompt"},
                ], "exhibition_menu_repeat_prompt_started")
            state.mode, state.substate = "menu_ready", "menu_tutorial_complete"
            state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
            return self._decision(state, [
                {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons)},
            ], "exhibition_menu_replay_complete")
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_menu_repeat_prompt":
            if str(event.payload.get("response_id") or "") != "PHRASE_009":
                return self._decision(state, [], "exhibition_menu_repeat_prompt_completion_ignored")
            state.mode, state.substate = "exhibition_menu_repeat_listen", "awaiting_repeat_answer"
            state.expected_inputs = ["speech", "handset_down"]
            state.menu_repeat_attempts = 0
            state.state_version += 1
            return self._decision(state, [
                {"type": "capture_open"},
                {"type": "exhibition_menu_tutorial_step", "step": "repeat_listen"},
            ], "exhibition_menu_repeat_listen_ready", clear_audio=True)
        if event.event_type == "AudioCompleted" and self.exhibition_mode and state.mode == "exhibition_menu_repeat_listen":
            if str(event.payload.get("response_id") or "") != "PHRASE_074":
                return self._decision(state, [], "exhibition_menu_repeat_retry_completion_ignored")
            state.expected_inputs = ["speech", "handset_down"]
            state.state_version += 1
            return self._decision(state, [{"type": "capture_open"}], "exhibition_menu_repeat_listen_ready", clear_audio=True)
        if event.event_type == 'AudioFailed' and state.mode in {'story_pause_announcement', 'story_resume_announcement'}:
            phrase = 'PHRASE_062' if state.mode == 'story_pause_announcement' else 'PHRASE_064'
            if (response_id != phrase or state.active_audio_id != phrase
                    or not event.payload.get('playback_lease')
                    or event.payload['playback_lease'] != state.playback_lease):
                return self._decision(state, [], 'story_announcement_failure_stale')
            state.mode = 'story_paused'
            state.audio_status, state.audio_failure_code = 'failed', 'story_announcement_unavailable'
            state.expected_inputs = (['button_6'] if self._confirmed_story_checkpoint(state) else []) + ['button_7', 'handset_down']
            state.state_version += 1
            return self._decision(state, [{'type': 'lighting_wave_pause'}],
                                  'story_announcement_audio_failed', clear_audio=True)
        if event.event_type == "AudioCompleted" and state.mode == "story_pause_announcement":
            if response_id != "PHRASE_062":
                return self._decision(state, [], "story_pause_announcement_completion_ignored")
            state.mode, state.substate = "story_paused", "story_paused_ready"
            state.expected_inputs = (['button_6'] if self._confirmed_story_checkpoint(state) else []) + ['button_7', 'handset_down']
            state.state_version += 1
            return self._decision(state, [], "story_pause_announcement_completed", clear_audio=True)
        if event.event_type == "AudioCompleted" and state.mode == "story_resume_announcement":
            if response_id != "PHRASE_064":
                return self._decision(state, [], "story_resume_announcement_completion_ignored")
            if not self._confirmed_story_checkpoint(state):
                state.mode = 'story_paused'
                state.expected_inputs = ['button_7', 'handset_down']
                state.state_version += 1
                return self._decision(state, [{'type': 'lighting_wave_pause'}], 'story_checkpoint_pending', clear_audio=True)
            if state.active_story_id == "PERSONAL_STORY":
                state.mode = "personal_story_playing"
                state.expected_inputs = ['button_6', 'button_7', 'handset_down']
                state.state_version += 1
                return self._decision(state, [{"type":"play_personal_story", "content_id":"PERSONAL_STORY",
                    "checkpoint":state.dialogue_memory.story_checkpoint}], "personal_story_resumed", clear_audio=True)
            state.mode, state.substate = "fixed_story_playing", "story_resumed_after_prompt"
            state.expected_inputs = ["button_6", "button_7", "handset_down"]
            state.state_version += 1
            return self._decision(state, [{"type": "story_audio_resume", "story_id": state.active_story_id, "checkpoint": state.dialogue_memory.story_checkpoint}], "story_resumed_after_prompt", clear_audio=True)
        if (event.event_type == "AudioFailed" and state.mode == "fixed_story_choice_wave"
                and state.safety_severity == "none" and state.audio_open):
            if (response_id != "PHRASE_066" or state.active_audio_id != response_id
                    or not state.playback_lease or event.payload.get("playback_lease") != state.playback_lease):
                return self._session_action_noop(state, "story_choice_failure_stale")
            # A failed question must not cancel the choice along with the wave.
            state.mode = "fixed_story_menu"
            state.audio_status = "failed"
            state.audio_failure_code = str(event.payload.get("error_code") or "audio_failed")[:80]
            state.state_version += 1
            return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"}],
                                  "story_choice_prompt_failed", clear_audio=True)
        if event.event_type == "StoryChoiceWaveComplete" and state.mode == "fixed_story_choice_wave":
            if (state.audio_open and state.safety_severity == "none"
                    and state.active_audio_id == "PHRASE_066" and state.playback_lease):
                # The wave's final frame already holds the real choice digits.
                # Keep their early presses available, but a visual receipt is
                # not a speech terminal and must not replace this question.
                state._story_choice_visual_ready_lease = state.playback_lease
                return self._session_action_noop(state, "story_choice_wave_waiting_question")
            return self._finish_story_choice_wave(state)
        if (event.event_type == "AudioCompleted" and state.mode == "fixed_story_choice_wave"
                and state.audio_open and state.safety_severity == "none"
                and response_id == state.active_audio_id == "PHRASE_066" and state.playback_lease
                and event.payload.get("playback_lease") == state.playback_lease):
            if getattr(state, "_story_choice_visual_ready_lease", None) == state.playback_lease:
                # Both independently owned boundaries have now completed, in
                # the opposite order. The chooser may take its next audio.
                return self._finish_story_choice_wave(state)
            # Natural speech ended first. Clear this canonical lease as well
            # as the application's playback receipt; otherwise the later wave
            # callback would mistake an already-finished question for a live one.
            # Do not replace the independently running visual generation.
            return self._decision(state, [], "story_choice_question_finished", clear_audio=True)
        if event.event_type == "AudioCompleted" and state.mode in {"fixed_story_playing", "story_speech_analysis"}:
            if (not state.active_story_id or state.active_audio_id != state.active_story_id
                    or response_id != state.active_story_id or not state.playback_lease
                    or event.payload.get('playback_lease') != state.playback_lease):
                return self._decision(state, [], 'fixed_story_completion_stale')
            if state.activity_return_mode == 'bear_dialogue':
                return self._activity_back(state, 'fixed_story_finished')
            state.mode, state.substate = "fixed_story_choice_wave", "story_finished"
            state.expected_inputs = ["story_choice_wave_complete", "button_7", "handset_down"]
            state.state_version += 1
            return self._decision(state, [
                {"type": "audio_stop"},
                {"type": "lighting_preset", "preset": "STORY_MENU"},
                {"type": "speak", "phrase_id": "PHRASE_066"},
                {"type": "lighting_wave_intent", "pattern": "story_choice_wave", "groups": "story_choice",
                 "base": "story_menu", "source": "canonical", "hold_on_complete": False,
                 "completion_event": "StoryChoiceWaveComplete", "stage_ms": 420},
            ], "fixed_story_finished", clear_audio=True)
        if event.event_type == "AudioFailed":
            if fixed_story_resume_failure:
                state.mode = "story_paused"
                state.audio_status, state.audio_failure_code = "failed", "story_resume_failed"
                state.expected_inputs = (["button_6"] if self._confirmed_story_checkpoint(state) else []) + ["button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [{"type": "lighting_wave_pause"}],
                                      "story_resume_failed", clear_audio=True)
            if state.mode in {'fixed_story_playing', 'story_speech_analysis'}:
                if (not state.active_story_id or response_id != state.active_story_id
                        or response_id != state.active_audio_id or not state.playback_lease
                        or event.payload.get('playback_lease') != state.playback_lease):
                    return self._session_action_noop(state, 'fixed_story_failure_stale')
                if (state.activity_return_mode != 'bear_dialogue' and state.audio_open
                        and state.safety_severity == 'none'):
                    state.mode = 'fixed_story_menu'
                    state.active_story_id = None
                    state.story_checkpoint_confirmed = False
                    state.dialogue_memory.story_checkpoint = None
                    state.state_version += 1
                    code = str(event.payload.get('error_code') or event.payload.get('code') or 'audio_failed')[:80]
                    return self._decision(state, [
                        {'type': 'audio_stop'}, {'type': 'capture_close'},
                        {'type': 'content_blocked', 'story_id': response_id, 'error_code': code},
                    ], 'fixed_story_playback_failed', clear_audio=True)
            if state.activity_return_mode == 'bear_dialogue' and state.mode in {
                    'fixed_story_playing','story_speech_analysis','story_pause_announcement','story_paused','story_resume_announcement'}:
                return self._activity_back(state, 'fixed_story_playback_failed')
            state.audio_failure_code = str(event.payload.get("error_code") or event.payload.get("code") or "audio_failed")[:80]
            if state.safety_severity == "urgent" or state.mode == "safety_stop":
                state.audio_status = "failed"
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "SAFE_STOP"},
                ], "audio_failed_safety_preserved", clear_audio=True)
            state.audio_status = "failed"
            state.expected_inputs = ["handset_down", "reset"]
            state.state_version += 1
            return self._decision(state, [{"type": "audio_stop"},
                                          {"type": "content_blocked", "error_code": state.audio_failure_code},
                                          {"type": "lighting_preset", "preset": "ERROR_RECOVERABLE"}],
                                  "audio_failed_safe_stop", clear_audio=True)
        if event.event_type == "AnonymousStart":
            self.clear_identity(state)
            state.mode, state.state_version = ("session_closed" if self.optional_identity and state.handset == "up" else "idle" if self.optional_identity else "anonymous_visual"), state.state_version + 1
            effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "identity_cleared"}]
            effects.append({"type": "lighting_dark"} if self.optional_identity else {"type": "lighting", "elements": [14], "state": 1})
            return self._decision(state, effects, "anonymous_started")
        if event.event_type == "HandsetPlaced":
            if self.exhibition_mode:
                if state.handset == "down":
                    return self._decision(state, [], "handset_already_down")
                # Exhibition handset-down is a hard physical-session boundary.
                # Do not enter clinical suspended RAM or preserve any dialogue.
                prior_version = state.state_version
                prior_sequences = dict(state.last_sequence_by_source)
                prior_deadline = state.welcome_deadline_monotonic
                # Revoke transient slots even in the old object retained by a renderer.
                state.pending_name = state.reported_age = None
                state.name_confirmation_ready = False
                state.name_confirmation_attempts = 0
                state = self._new_state(event.session_id, None)
                state.state_version = prior_version + 1
                state.handset = "down"
                state.mode, state.substate = "idle", "exhibition_reset"
                state.expected_inputs = ["handset_up"]
                state.last_sequence_by_source = prior_sequences
                self.sessions[event.session_id] = state
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "capture_close"},
                    {"type": "welcome_timer_cancelled", "deadline_monotonic": prior_deadline},
                    {"type": "exhibition_effects_cancelled"},
                    {"type": "exhibition_reset"},
                    {"type": "standby_started"},
                ], "exhibition_reset", reset_session=True)
            was_pickup_ring = bool(state.pickup_ring_pending)
            state.handset = "down"
            state.pickup_ring_pending = False
            if was_pickup_ring and (state.pending_mode or (state.mode == "schedule_weather" and state.pending_tool)):
                state.pending_mode = state.pending_game_id = state.pending_story_theme = state.pending_tool = None
                state.active_story_id = None
                state.handset_invitation = None
                state.mode = "root_menu"
                state.expected_inputs = ["button", "handset_up"]
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                                              {"type": "lighting_preset", "preset": "ROOT_MENU"}],
                                      "pickup_ring_cancelled", clear_audio=True)
            if state.mode == "voice_welcome" and state.welcome_status == "pending":
                state.welcome_status = "cancelled"
                state.mode, state.expected_inputs = "idle", ["handset_up"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"}, {"type": "capture_close"},
                    {"type": "welcome_timer_cancelled", "deadline_monotonic": state.welcome_deadline_monotonic},
                    {"type": "standby_started"},
                ], "exhibition_standby")
            state.dialogue_memory.suspend(now)
            if state.mode == "game_active" and state.active_game_id in {"quiz", "odd_one_out", "word_game"}:
                state.mode = "root_menu"
                state.pending_mode = state.pending_game_id = None
                effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "game_exit"},
                           {"type": "lighting_preset", "preset": "ROOT_MENU"}]
            elif state.mode == "game_active":
                effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "game_continue_visual"}]
                # Hanging up legitimately retires this reward. Continue the
                # same memory pattern visually, with a fresh dark lead.
                _resume_repeat_praise_demo(state, monotonic_now)
                if state.game_engine_state is not None and state.game_engine_state.seven_exit_phase != 'idle':
                    state.game_engine_state = cancel_exit_gesture(state.game_engine_state)
                    state.game_audio_stage = 'prompt' if state.game_engine_state.phase == 'awaiting_prompt' else 'playing'
                    effects.append(self._game_lighting(state.game_engine_state))
                if (state.substate != "game_exit_confirmation" and state.game_engine_state is not None
                        and state.game_engine_state.phase == "instruction"):
                    state.game_engine_state = begin_demonstration(state.game_engine_state, monotonic_now)
                    if getattr(state.game_engine_state, 'immersive', False):
                        state.game_audio_stage = 'playing'
                    effects.append(self._game_lighting(state.game_engine_state))
                elif (state.game_engine_state is not None
                        and state.game_engine_state.game_id == 'free_lights'):
                    state.game_audio_stage = 'playing'
                elif (state.game_engine_state is not None
                        and state.game_engine_state.waiting_quiet_first_frame):
                    effects.append(self._game_lighting(state.game_engine_state))
                elif (state.interaction_open and not state.interaction_idle
                        and state.safety_severity == 'none'
                        and state.substate != 'game_exit_confirmation'
                        and state.game_engine_state is not None
                        and state.game_engine_state.quiet_start
                        and state.active_game_id == state.game_engine_state.game_id
                        and state.active_game_id in {'catch_light', 'find_pair', 'press_together'}
                        and state.game_engine_state.phase == 'awaiting_prompt'
                        and ((state.game_audio_stage == 'prompt'
                              and state.active_audio_id == 'GAME_PROMPT' and state.playback_lease)
                             or (state.game_audio_stage == 'prompt_failed'
                                 and state.active_audio_id is None and state.playback_lease is None))):
                    # Clinical on-hook continuation of the same originally
                    # visual game does not need its now-retired spoken recap
                    # to hear the current light clue. Arm a fresh visual wait
                    # without scoring, inventing an audio terminal, changing
                    # its targets, or making any inherited contact an answer.
                    # Spoken questions and exhibition hard resets never enter
                    # this branch.
                    state.game_engine_state = finish_prompt(state.game_engine_state, monotonic_now).state
                    state.game_audio_stage = 'playing'
                    state.game_prompt_retry_count = 0
                    state.game_prompt_is_hint = state.game_prompt_audible = False
                    state._game_prompt_completed = None
                    state.expected_inputs = ['button', 'handset_down', 'handset_up']
                    effects.append(self._game_lighting(state.game_engine_state))
            elif state.mode == "fixed_story_playing":
                state.dialogue_memory.story_checkpoint = {"story_id": state.active_story_id, "offset_ms": int(event.payload.get("offset_ms", 0))}
                state.mode = "story_suspended_ram"; effects = [{"type": "audio_stop"}, {"type": "capture_close"}]
            else:
                state.mode = "dialogue_suspended_ram"; effects = [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "clear_private_display"}]
            state.state_version += 1
            return self._decision(state, effects, "handset_down")
        if event.event_type == "HandsetLifted":
            if state.handset == "up" and state.pickup_ring_pending:
                return self._session_action_noop(state, "handset_already_up")
            if state.silent_hold_active:
                state.silent_hold_active = False
                state.silent_hold_started_monotonic = None
                state.silent_hold_next_deadline = None
                state.silent_hold_step = 0
                state.silent_hold_generation += 1
            state.silent_mode = False
            preserve_lighting = state.mode == "profile_ready"
            if self.optional_identity and state.mode == "profile_ready":
                if (state.identity_ready_deadline is not None and monotonic_now >= state.identity_ready_deadline):
                    self.clear_identity(state)
                state.identity_ready_deadline = None

                state.mode = "idle"
            elif state.mode == "session_closed" and state.handset == "down" and state.substate == "soft_end":
                state.mode = "idle"
                state.substate = None
            has_deferred = bool(
                state.pending_mode
                or state.handset_invitation
                or (state.mode == "schedule_weather" and state.pending_tool)
            )
            if state.handset == "down" and has_deferred:
                invitation = state.handset_invitation
                had_active_ring = bool(
                    invitation and state.active_audio_id == "RINGTONE" and state.playback_lease
                )
                state.handset = "up"
                state.interaction_route = "handset"
                state.pickup_ring_pending = True
                state.expected_inputs = ["button_7", "handset_down"]
                state.state_version += 1
                # Use the exact same welcoming 7-button pickup wave + full-panel
                # warm hold as an ordinary handset lift from idle. Never drop
                # back into silent breathing digit 6 or a premature blip.
                wave = {"type": "lighting_wave_intent", "pattern": "handset_lift_wave", "source": "canonical"}
                if had_active_ring:
                    # Reuse the active invitation ringtone: finish only the
                    # current audible strike (no second ring, no dead tail),
                    # sweep handset_lift_wave into warm full-panel hold, then
                    # open the selected mode when the strike completes.
                    return self._decision(
                        state,
                        [wave, {"type": "capture_close"}],
                        "pickup_ring_before_deferred_action",
                    )
                # The invitation ringtone already finished or failed while on
                # the cradle. Play one crisp welcoming strike with the same
                # coordinated pickup wave so lifting feels identical.
                return self._decision(
                    state,
                    [
                        wave,
                        {"type": "capture_close"},
                        {"type": "play_asset", "asset_id": "assets/sounds/welcome_ring.wav", "content_id": "WELCOME_RING"},
                    ],
                    "pickup_ring_before_deferred_action",
                )
            if (state.interaction_route == "panel"
                    and not state.interaction_idle
                    and state.mode not in {"idle", "awaiting_handset"}
                    and not state.pending_mode):
                state.handset = "up"
                state.pickup_ring_pending = True
                state.state_version += 1
                effects = [{"type": "lighting_wave_intent", "pattern": "handset_join"},
                           {"type": "play_asset", "asset_id": "assets/sounds/welcome_ring.wav", "content_id": "WELCOME_RING"}]
                if state.mode in {"root_menu", "menu_ready"}:
                    effects.append({"type": "lighting_preset", "preset": "ROOT_MENU"})
                elif state.mode in {"game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather", "support_menu"}:
                    effects.append({"type": "scene_menu_page", "descriptor": self._menu_page(state).as_dict(), "transition_ms": 120})
                elif state.mode == "game_active" and state.game_engine_state is not None:
                    effects.append(self._game_lighting(state.game_engine_state))
                return self._decision(state, effects, "panel_handset_lifted")
            state.interaction_route = "handset"
            state.handset = "up"; state.state_version += 1
            if state.mode == "idle" or state.interaction_idle:
                state.interaction_idle = False
                state.mode = "idle"
                return self._start_exhibition_welcome(state, monotonic_now,
                    reason="exhibition_handset_lifted", preserve_lighting=preserve_lighting)
            if state.mode == "schedule_weather":
                state.expected_inputs = ["button", "speech", "handset_down"]
                pending = state.pending_tool
                return self._decision(state, [{"type": "capture_open"},
                    self._information_effect(state, pending or "menu")],
                    "typed_info_after_handset" if pending else "typed_menu_after_handset")
            if state.mode == "wellbeing_check":
                return self._decision(state, [
                    {"type": "lighting_preset", "preset": "HELP"}, *self._help_entry(state)
                ], "support_question_after_handset")
            if state.mode == "game_active":
                state.expected_inputs = ["button", "speech", "handset_down"]
                # Re-own a prompt interrupted by the clinical handset-down path.
                if (state.game_engine_state is not None and getattr(state.game_engine_state, 'immersive', False)
                        and state.game_audio_stage in {'starting','prompt'}):
                    return self._decision(state, [self._game_prompt(state)], 'game_prompt_rejoined')
                # Joining voice must not erase the visual game's current target.
                effects = [{"type": "capture_open"}]
                if state.game_engine_state is not None and state.game_engine_state.waiting_quiet_first_frame:
                    effects.insert(0, self._game_lighting(state.game_engine_state))
                return self._decision(state, effects, "game_voice_join")
            if state.dialogue_memory.status == "suspended" and state.dialogue_memory.expires_at and now < state.dialogue_memory.expires_at:
                if state.mode == "story_suspended_ram":
                    state.mode = "story_paused"
                    state.expected_inputs = ["button", "speech", "handset_down"]
                    return self._decision(state, [{"type": "capture_open"}, {"type": "speak", "phrase_id": "PHRASE_063"}], "story_resume_offer")
                state.mode = "awaiting_handset"
                state.expected_inputs = ["button", "speech", "handset_down"]
                return self._decision(state, [{"type": "capture_open"}, {"type": "speak", "phrase_id": "PHRASE_002"}], "resume_offer")
            if state.mode in {"game_menu", "fixed_story_menu", "support_intake", "personal_story_theme", "wellbeing_check", "bear_dialogue", "schedule_weather", "support_menu"}:
                state.expected_inputs = ["button", "speech", "handset_down"]
                # The active menu owns its button affordances; microphone admission
                # is not a navigation event and must preserve that lighting.
                return self._decision(state, [{"type": "capture_open"}], "voice_open_activity")
            if state.profile_status == "identified":
                state.mode = "root_menu"
                state.expected_inputs = ["button", "speech", "handset_down"]
                greeting = f"Привет, {state.display_name}. Я Мишка" if state.display_name else "Привет. Я Мишка"
                return self._decision(state, [{"type": "speak_dynamic", "text": greeting, "personalized": bool(state.display_name)}, {"type": "lighting_preset", "preset": "ROOT_MENU"}], "identified_menu_opened")
            state.mode = "voice_welcome"
            state.expected_inputs = ["button", "speech", "handset_down"]
            return self._decision(state, [{"type": "capture_open"}, {"type": "lighting_preset", "preset": "LISTENING"}], "voice_open")
        if (event.event_type in {"ButtonPressed", "ButtonHeld", "ButtonLongHeld"}
                and not self.handset_button_available(state, int(event.payload["button_id"]))):
            return self._session_action_noop(state, "handset_action_unavailable")
        if (state.handset_invitation and state.mode == "awaiting_handset"
                and event.event_type.startswith("Button") and int(event.payload["button_id"]) != 7):
            return self._session_action_noop(state, "handset_invitation_waiting")
        if (event.event_type.startswith("Button") and state.mode == "game_active"
                and state.substate == "game_exit_confirmation" and state.game_engine_state is not None
                and int(event.payload["button_id"]) in (1, 2, 3, 4)):
            state.game_engine_state = advance_game(state.game_engine_state, edge=event.event_type,
                button=int(event.payload["button_id"]), sequence=state.game_engine_state.last_sequence + 1, now=monotonic_now, paused=True).state
            return self._decision(state, [], "game_exit_confirmation_pending")
        if (event.event_type in {"ButtonReleased", "ButtonHeld", "ButtonLongHeld"}
                and state.mode == "game_active" and state.substate != "game_exit_confirmation"):
            return self._game_input(state, event, monotonic_now)
        if event.event_type in {"ButtonPressed","ButtonReleased","ButtonHeld","ButtonLongHeld"}:
            menu_result = self._scene_menu_button(state,event)
            if menu_result is not None: return menu_result
        if event.event_type == "ButtonReleased" and state.story_menu_skip_button == int(event.payload["button_id"]):
            state.story_menu_skip_button = None
            return self._decision(state, [], "story_menu_hint_skip_released")
        if event.event_type == "ButtonReleased" and self.exhibition_mode and state.mode == "menu_ready":
            button = int(event.payload["button_id"])
            if button not in state.menu_pressed_buttons:
                return self._decision(state, [], "exhibition_menu_button_release_ignored")
            state.menu_pressed_buttons.remove(button)
            state.state_version += 1
            return self._decision(state, [], "exhibition_menu_button_released")
        if event.event_type == "ButtonPressed":
            state.voice_retry_count = 0
            button = int(event.payload["button_id"])
            if state.mode == "bear_dialogue" and state.pending_initiative:
                if button == 7:
                    state.pending_initiative = None
                    state.state_version += 1
                    state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                        {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}], "initiative_declined", clear_audio=True)
                if button == 1:
                    if not fresh_button_press or not state.pending_initiative.ready or state.active_audio_id:
                        return self._decision(state, [], "initiative_offer_waiting")
                    state.pending_initiative = None
                    state.state_version += 1
                    state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                    return self._decision(state, [{"type": "bounded_dialogue_turn", "intent": "initiative_accept"}],
                        "initiative_accepted", clear_audio=True)
            if state.mode == "bear_dialogue" and state.activity_notice_target and button == 7:
                state.activity_notice_target = None
                state.expected_inputs = ["speech", "button_5", "button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                    {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"}], "activity_notice_cancelled", clear_audio=True)
            if state.mode == "bear_dialogue" and state.pending_game_offer:
                if button == 7:
                    state.pending_game_offer = state.game_offer_id = None
                    state.game_offer_ready = False
                    state.expected_inputs = ["speech", "button_7", "handset_down"]
                    state.state_version += 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                        {"type": "lighting_preset", "preset": "LISTENING"}], "game_offer_declined", clear_audio=True)
                if button == 1 and fresh_button_press and state.game_offer_ready and not state.active_audio_id:
                    return self._start_game(state, state.pending_game_offer, monotonic_now, button, from_dialogue=True)
                return self._decision(state, [], "game_offer_prompt_waiting")
            if self.exhibition_mode and state.mode in {"idle", "voice_welcome"}:
                return self._decision(state, [], "exhibition_age_not_ready")
            if state.story_menu_skip_button == button:
                return self._decision(state, [], "story_menu_hint_skip_held")
            if state.mode == "fixed_story_menu" and state.story_menu_hint_active and button != 5:
                state.story_menu_hint_active = False
                state.story_menu_skip_button = button
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}], "story_menu_hint_skipped", clear_audio=True)
            if self.exhibition_mode and state.mode in {"exhibition_name_question", "exhibition_name_capture"}:
                if not fresh_button_press:
                    return self._decision(state, [], "exhibition_name_button_release_required")
                state.pending_name = None
                state.name_confirmation_ready = False
                state.name_confirmation_attempts = 0
                return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
            if self.exhibition_mode and state.mode in {"exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"}:
                if not fresh_button_press:
                    return self._decision(state, [], "exhibition_age_button_release_required")
                return self._select_exhibition_age(state, button, source="exhibition_button", now=now)
            if self.exhibition_mode and state.mode in {"exhibition_onboarding_complete", "exhibition_age_complete"}:
                return self._decision(state, [], "exhibition_onboarding_button_ignored")
            if self.exhibition_mode and state.mode in HOME_CHOICE_PHASES:
                if not fresh_button_press:
                    return self._decision(state, [], "exhibition_menu_choice_held")
                # The same fresh edge stops the tour and selects its advertised
                # root action below, even if that button has not lit up yet.
                state.mode, state.substate = "menu_ready", "menu_tutorial_selected"
                state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                state.menu_lit_buttons = list(range(1, 8))
                state.menu_pressed_buttons = []
                state.menu_early_choice_button = button
                state.menu_tutorial_phase = "selected"
                state.menu_repeat_attempts = 0
                state.state_version += 1
                menu_entry_effects = [
                    {"type": "exhibition_menu_tutorial_skip", "button": button},
                    {"type": "exhibition_effects_cancelled"},
                    {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons), "skipped": True},
                ]
                menu_cancel_effects = [{"type": "audio_stop"}, {"type": "capture_close"}]
            if self.exhibition_mode and state.mode == "menu_ready":
                if button == 7 and state.root_menu_back_guard_until is not None and monotonic_now < state.root_menu_back_guard_until:
                    return self._decision(state, [], "submenu_back_bounce_ignored")
                if button in state.menu_pressed_buttons:
                    return self._decision(state, [], "exhibition_menu_button_duplicate")
                action = {
                    1: "games", 2: "stories", 3: "new_story", 4: "tell_or_ask",
                    5: "help", 6: "talk", 7: "day_and_plans",
                }[button]
                state.menu_pressed_buttons.append(button)
                state.selected_menu_button = button
                state.selected_menu_action = action
                state.state_version += 1
                selection = {
                    "type": "exhibition_menu_selected", "event_type": "ExhibitionMenuSelected",
                    "session_id": state.session_id, "button_number": button, "action": action,
                    "source": "exhibition_menu", "target_state": "menu_ready",
                    "downstream_owner": "exhibition_menu_boundary",
                }
                if button in {1, 3, 4, 5, 7}:
                    mode = BUTTON_MODES[button]
                    state.menu_pressed_buttons = []
                    if button == 4 and not state.audio_open:
                        state.pending_mode = mode
                        state.mode = "awaiting_handset"
                        selection["target_state"] = "awaiting_handset"
                        selection["downstream_owner"] = mode
                        state.expected_inputs = ["handset_up", "handset_down"]
                        return self._decision(state, menu_entry_effects + menu_cancel_effects + [
                            selection,
                            {"type": "lighting", "elements": [14], "state": 1},
                            {"type": "visual", "view": "lift_handset"},
                        ], "handset_required")
                    state.mode = mode
                    state.expected_inputs = (
                        ["button", "speech", "handset_down"] if state.interaction_open
                        else ["button", "handset_down"]
                    )
                    selection["target_state"] = mode
                    selection["downstream_owner"] = mode
                    preset = {1: "GAME_MENU", 3: "PERSONAL_STORY", 4: "SUPPORT",
                              5: "HELP", 7: "SCHEDULE_WEATHER"}[button]
                    entry_effects = menu_entry_effects + menu_cancel_effects + [selection, {"type": "lighting_preset", "preset": preset}]
                    if button == 7:
                        entry_effects.append({"type": "typed_info_request", "kind": "menu"})
                    if button == 5:
                        state.dialogue_memory.last_game = None
                        state.dialogue_memory.last_story = None
                        entry_effects.extend(self._help_entry(state, origin="help_button"))
                    if button == 4:
                        entry_effects.extend(self._support_entry_effects(state))
                    return self._decision(state, entry_effects, "button_mode")
                if button == 2:
                    state.mode, state.substate = "fixed_story_menu", "story_menu_opened"
                    state.menu_pressed_buttons = []
                    state.expected_inputs = [f"button_{item}" for item in range(1, 6)] + ["button_7", "handset_down"]
                    selection["target_state"] = "fixed_story_menu"
                    selection["downstream_owner"] = "fixed_story_menu"
                    return self._decision(state, menu_entry_effects + menu_cancel_effects + [
                        selection,
                        {"type": "lighting_preset", "preset": "STORY_MENU"},
                        {"type": "speak", "phrase_id": "PHRASE_054"},
                    ], "fixed_story_menu_opened", clear_audio=True)
                if button == 6:
                    if not state.audio_open:
                        state.pending_mode = "bear_dialogue"
                        state.mode = "awaiting_handset"
                        selection["target_state"] = "awaiting_handset"
                        selection["downstream_owner"] = "bear_dialogue"
                        state.expected_inputs = ["handset_up", "handset_down"]
                        return self._decision(state, menu_entry_effects + menu_cancel_effects + [
                            selection,
                            {"type": "lighting", "elements": [14], "state": 1},
                            {"type": "visual", "view": "lift_handset"},
                        ], "handset_required")
                    state.mode, state.substate = "bear_dialogue", "dialogue_started"
                    state.expected_inputs = ["speech", "button_7", "handset_down"]
                    state.dialogue_memory.touch(now)
                    selection["target_state"] = "bear_dialogue"
                    selection["downstream_owner"] = "bear_dialogue"
                    return self._decision(state, menu_entry_effects + [
                        selection,
                        {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"},
                    ] + menu_cancel_effects + [
                        {"type": "capture_open"},
                        self._dialogue_prompt("DIALOGUE_INTRO", self.chat_invitations.select(state)),
                    ], "bear_dialogue_started", clear_audio=True)
            if state.mode == "session_closed":
                return self._decision(state, [], "session_closed")
            if button == 5 and state.mode == "root_menu":
                state.pending_name = None
                state.name_confirmation_ready = False
                state.name_confirmation_attempts = 0
                state.dialogue_memory.last_game = None
                state.dialogue_memory.last_story = None
                state.mode, state.state_version = "wellbeing_check", state.state_version + 1
                return self._decision(state, [{"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "HELP"},
                    *self._help_entry(state, origin="help_button")], "help_priority")
            if state.mode == "awaiting_handset" and button == 7:
                source = (state.handset_invitation or {}).get("source", "root_menu")
                state.menu_pressed_buttons.clear()
                state.pending_mode = state.pending_game_id = state.pending_story_theme = state.pending_tool = None
                state.active_story_id = None
                state.pickup_ring_pending = False
                state.handset_invitation = None
                state.mode, state.state_version = source, state.state_version + 1
                if state.handset == "up":
                    state.expected_inputs = ["button", "speech", "handset_down"]
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                        {"type": "lighting_preset", "preset": "ROOT_MENU"}], "handset_wait_cancelled", clear_audio=True)
                state.expected_inputs = ["button", "handset_up", "handset_down"]
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                    {"type": "lighting_preset", "preset": "ROOT_MENU"}], "handset_wait_cancelled", clear_audio=True)
            if state.mode == "personal_welcome_listen":
                if state.audio_status == "failed":
                    return self._decision(state, [], "personal_welcome_audio_failed")
                if button == 7:
                    return self._personal_welcome_menu(state, "personal_welcome_menu_escape")
                return self._decision(state, [], "personal_welcome_waiting")
            if state.mode == "automatic_mood_check":
                mood = "low" if button in {1, 2, 3} else "calm" if button in {4, 5} else "good"
                state.mood_result = mood
                state.mode, state.state_version = "root_menu", state.state_version + 1
                return self._decision(state, [{"type": "mood_report", "value": mood, "input": f"button_{button}"}, {"type": "speak", "phrase_id": "PHRASE_017"}, {"type": "lighting_preset", "preset": "ROOT_MENU"}], "mood_report")
            if (button == 7 and (state.mode == "personal_story_playing" or
                    (state.active_story_id == "PERSONAL_STORY" and state.mode in {
                        "story_pause_announcement", "story_paused", "story_resume_announcement"}))):
                if state.activity_return_mode == "bear_dialogue" and state.interaction_open:
                    return self._activity_back(state, "personal_story_back")
                state.mode = "root_menu"
                state.active_story_id = None
                state.state_version += 1
                return self._decision(state, [{"type":"audio_stop"},{"type":"lighting_preset","preset":"ROOT_MENU"}], "personal_story_back", clear_audio=True)
            if state.mode in {"fixed_story_playing", "story_speech_analysis", "personal_story_playing"}:
                if button == 6:
                    state.mode, state.substate = "story_pause_announcement", "story_pause_requested"
                    state.state_version += 1
                    state.dialogue_memory.story_checkpoint = {"story_id": state.active_story_id, "offset_ms": int(event.payload.get("offset_ms", 0))}
                    state.story_checkpoint_confirmed = False
                    state.expected_inputs = ["audio_completed", "button_7", "handset_down"]
                    return self._decision(state, [
                        {"type": "story_audio_pause", "story_id": state.active_story_id},
                        {"type": "lighting_wave_pause"},
                        {"type": "lighting_story_pause_flash"},
                        self._dialogue_prompt('PHRASE_062', STORY_PAUSE_GUIDE),
                    ], "story_pause_requested", clear_audio=True)
                if button == 7:
                    if state.activity_return_mode == 'bear_dialogue':
                        return self._activity_back(state, 'story_stopped_by_button')
                    state.mode, state.substate = "fixed_story_choice_wave", "story_stop_requested"
                    state.state_version += 1
                    state.expected_inputs = ["story_choice_wave_complete", "handset_down"]
                    return self._decision(state, [
                        {"type": "audio_stop"},
                        {"type": "lighting_preset", "preset": "STORY_MENU"},
                        {"type": "speak", "phrase_id": "PHRASE_066"},
                        {"type": "lighting_wave_intent", "pattern": "story_choice_wave", "groups": "story_choice",
                         "base": "story_menu", "source": "canonical", "hold_on_complete": False,
                         "completion_event": "StoryChoiceWaveComplete", "stage_ms": 420},
                    ], "story_stopped_by_button", clear_audio=True)
                return self._decision(state, [{"type": "invalid_input", "button_id": button}], "invalid_story_input")
            if state.mode in {"story_pause_announcement", "story_resume_announcement", "story_paused"} and button == 7:
                if state.activity_return_mode == 'bear_dialogue':
                    return self._activity_back(state, 'story_stopped_by_button')
                state.mode, state.substate = "fixed_story_choice_wave", "story_stop_requested"
                state.state_version += 1
                state.expected_inputs = ["story_choice_wave_complete", "handset_down"]
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "STORY_MENU"},
                    {"type": "speak", "phrase_id": "PHRASE_066"},
                    {"type": "lighting_wave_intent", "pattern": "story_choice_wave", "groups": "story_choice",
                     "base": "story_menu", "source": "canonical", "hold_on_complete": False,
                     "completion_event": "StoryChoiceWaveComplete", "stage_ms": 420},
                ], "story_stopped_by_button", clear_audio=True)
            if state.mode == "fixed_story_choice_wave" and button != 7:
                # The common gesture guard above has already required a fresh press.
                story_id = (self._menu_selection(replace(state, mode="fixed_story_menu"), button)
                            if 1 <= button <= 5 else None)
                if story_id is None:
                    return self._session_action_noop(state, "story_menu_ignored")
                return self._start_fixed_story(state, story_id)
            if state.mode in {"fixed_story_menu", "fixed_story_choice_wave"} and button == 7:
                if state.activity_return_mode == 'bear_dialogue':
                    return self._activity_back(state, 'story_menu_back')
                state.mode, state.state_version = "root_menu", state.state_version + 1
                return self._decision(state, [{"type": "audio_stop"},
                    {"type": "lighting_preset", "preset": "ROOT_MENU"}], "story_menu_back", clear_audio=True)
            if state.mode == "game_menu" and button == 7:
                if state.activity_return_mode == 'bear_dialogue':
                    return self._activity_back(state, 'game_menu_back')
                state.mode, state.state_version = "root_menu", state.state_version + 1
                return self._decision(state, [{"type": "lighting_preset", "preset": "ROOT_MENU"}], "game_menu_back")
            if state.mode in {"support_intake", "bear_dialogue", "personal_story_generating",
                              "personal_story_validating", "personal_story_playing"} and button == 7:
                if state.mode != "bear_dialogue" and state.activity_return_mode == "bear_dialogue" and state.interaction_open:
                    return self._activity_back(state, "activity_back")
                state.mode, state.state_version = "root_menu", state.state_version + 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "lighting_preset", "preset": "ROOT_MENU"}], "activity_back")
            if state.mode == 'support_menu':
                if button == 7:
                    return self._activity_back(state, 'support_menu_back')
                choice = self._menu_selection(state, button)
                return (self._start_support_conversation(state, choice) if choice else
                    self._decision(state, [], 'support_menu_ignored'))
            if state.mode == "wellbeing_check":
                if button == 7:
                    return self._leave_help(state, monotonic_now)
                if button == 5 and state.audio_open and not state.active_audio_id:
                    return self._repeat_wellbeing_question(state)
                return self._session_action_noop(state, "help_button_ignored")
            if state.mode in {"idle", "visual_welcome", "anonymous_visual", "root_menu", "dialogue_memory_expired", "dialogue_suspended_ram", "voice_welcome", "automatic_mood_check", "awaiting_handset"}:
                if state.mode == "root_menu" and button == 7 and state.root_menu_back_guard_until is not None and monotonic_now < state.root_menu_back_guard_until:
                    return self._decision(state, [], "submenu_back_bounce_ignored")
                mode = BUTTON_MODES[button]
                if mode in {"game_menu", "fixed_story_menu", "personal_story_theme", "schedule_weather"}:
                    state.scene_menu_held = [button]
                if button in {4, 6} and not state.audio_open:
                    state.pending_mode = mode
                    state.mode, state.state_version = "awaiting_handset", state.state_version + 1
                    return self._decision(state, [{"type": "lighting", "elements": [14], "state": 1}, {"type": "visual", "view": "lift_handset"}], "handset_required")
                state.mode, state.state_version = mode, state.state_version + 1
                state.expected_inputs = (["speech", "button_7", "handset_down"]
                                         if mode == "bear_dialogue" and state.interaction_open
                                         else ["button", "speech"] if state.interaction_open else ["button"])
                preset = {
                    "game_menu": "GAME_MENU", "fixed_story_menu": "STORY_MENU",
                    "support_intake": "SUPPORT", "personal_story_theme": "PERSONAL_STORY",
                    "wellbeing_check": "HELP", "bear_dialogue": "BEAR_DIALOGUE",
                    "schedule_weather": "SCHEDULE_WEATHER",
                }.get(mode, "ROOT_MENU")
                effects = [{"type": "lighting_preset", "preset": preset}]
                if mode == "support_intake":
                    effects.extend(self._support_entry_effects(state))
                if mode == "schedule_weather":
                    effects.append({"type": "typed_info_request", "kind": "menu"})
                if mode == "bear_dialogue" and state.interaction_open:
                    state.substate = "dialogue_started"
                    state.dialogue_memory.touch(now)
                    effects.extend([
                        {"type": "capture_open"},
                        self._dialogue_prompt("DIALOGUE_INTRO", self.chat_invitations.select(state)),
                    ])
                    return self._decision(state, effects, "bear_dialogue_started", clear_audio=True)
                return self._decision(state, effects, "button_mode")
            if state.mode == "personal_story_theme":
                theme = self._menu_selection(state, button)
                if button == 7:
                    if state.activity_return_mode == "bear_dialogue" and state.interaction_open:
                        return self._activity_back(state, "personal_story_cancelled")
                    state.mode, state.state_version = "root_menu", state.state_version + 1
                    return self._decision(state, [{"type": "lighting_preset", "preset": "ROOT_MENU"}], "personal_story_cancelled")
                if theme is not None:
                    return self._request_personal_story(state, theme, button=button,
                        reason="personal_story_requested_by_button")
            if state.mode == "story_paused" and button == 6:
                return self._resume_paused_story(state)
            if state.mode == "game_menu":
                game_id = self._menu_selection(state, button)
                return self._start_game(state, game_id, monotonic_now, button)
            if state.mode == "game_active" and state.substate == "game_exit_confirmation":
                if button == 7:
                    state.mode, state.substate, state.state_version = "root_menu", "game_exit_confirmed", state.state_version + 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "lighting_preset", "preset": "ROOT_MENU"}], "game_exit_confirmed")
                if button == 6:
                    if state.game_engine_state is not None:
                        state.game_engine_state = arm_wait(state.game_engine_state, monotonic_now)
                    state.substate, state.state_version = "game_active", state.state_version + 1
                    return self._decision(state, [{"type": "audio_stop"}, self._game_lighting(state.game_engine_state)], "game_exit_cancelled", clear_audio=True)
                # Other game buttons cannot score or dismiss a pending exit.
                return self._decision(state, [], "game_exit_confirmation_pending")
            if (state.mode == "game_active" and button == 7 and state.game_engine_state is None):
                if state.game_engine_state is not None:
                    state.game_engine_state = pause_game(state.game_engine_state)
                state.substate, state.state_version = "game_exit_confirmation", state.state_version + 1
                effects = [{"type": "audio_stop"},
                           {"type": "lighting_preset", "preset": "PAUSED"},
                           {"type": "game_exit_confirmation", "requires_explicit_choice": True}]
                if state.interaction_open:
                    effects.append(self._dialogue_prompt('PHRASE_062', STORY_PAUSE_GUIDE))
                return self._decision(state, effects, "game_exit_confirmation", clear_audio=True)
            if state.mode == "game_active":
                return self._game_input(state, event, monotonic_now)
            if state.mode == "fixed_story_menu":
                story_id = self._menu_selection(state, button)
                if story_id is None:
                    return self._decision(state, [], "story_menu_ignored")
                if self.stories and self.stories.get_verified(story_id):
                    return self._start_fixed_story(state, story_id)
                verified = self.stories.get_verified(story_id) if self.stories else None
                placeholder = self.stories.get_development_placeholder() if self.stories and self.allow_development_placeholders else None
                if verified is None and placeholder is None:
                    return self._decision(state, [{"type": "content_blocked", "story_id": story_id}, {"type": "lighting_preset", "preset": "ERROR_RECOVERABLE"}], "fixed_story_blocked")
                state.active_story_id, state.state_version = story_id, state.state_version + 1
                if not state.interaction_open:
                    state.pending_mode = "fixed_story_playing"
                    state.mode = "awaiting_handset"
                    return self._decision(state, [{"type": "lighting", "elements": [14], "state": 1}, {"type": "visual", "view": "lift_handset"}], "story_handset_required")
                state.mode, state.substate = "fixed_story_playing", "story_started"
                state.expected_inputs = ["button_6", "button_7", "handset_down"]
                story_wave = {"type": "lighting_wave_intent", "pattern": "story_playback_wave", "groups": "story_playback", "source": "canonical", "loop": True, "stage_ms": 620}
                if verified is not None:
                    return self._decision(state, [story_wave, {"type": "play_fixed_story", "story_id": story_id, "asset": verified["audio_file"], "duration_ms": verified["duration_ms"]}], "fixed_story_started")
                return self._decision(state, [story_wave, {"type": "play_placeholder", "content_kind": "fixed_story", "story_id": story_id, "asset": placeholder["audio_file"], "development_only": True}], "fixed_story_placeholder")
            if state.mode == "schedule_weather":
                action = "back" if button==7 else self._menu_selection(state,button)
                if action == "back":
                    state.pending_tool = None
                    state.pickup_ring_pending = False
                    state.handset_invitation = None
                    if state.activity_return_mode == "bear_dialogue" and state.interaction_open:
                        return self._activity_back(state, "info_back")
                    state.mode, state.state_version = "root_menu", state.state_version + 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                        {"type": "lighting_preset", "preset": "ROOT_MENU"}], "info_back", clear_audio=True)
                if action in {"what_next", "where_now", 'card_doctors'} and state.profile_status != "identified":
                    return self._decision(state, [{"type": "privacy_blocked"}, {"type": "speak", "phrase_id": "PHRASE_101"}], "schedule_requires_profile")
                if action:
                    # The same item may still own its invitation, generation
                    # or reply. Do not cancel it while acknowledging a second
                    # press. Other choices and Back stay immediately usable.
                    invitation = state.handset_invitation
                    chosen = self._day_kind(state, action)
                    same_ring = (invitation and state.pending_tool == chosen
                                 and invitation["target"] == chosen
                                 and state.active_audio_id in {"RINGTONE", "WELCOME_RING"})
                    if (state.playback_lease and state.audio_status in {"queued", "playing"}
                            and (same_ring or state.active_audio_id == "TYPED_" + chosen.upper())):
                        return self._session_action_noop(state, "day_choice_pending")
                    if (invitation and state.pending_tool == chosen and not state.audio_open
                            and not state.playback_lease):
                        # A deliberate new press after the sound ended may
                        # invite again. A lift alone still starts immediately.
                        state.handset_invitation = None
                    state.state_version += 1
                    return self._decision(state, [self._information_effect(state, action, button_choice=True)], "typed_info_requested")
        if event.event_type == "VoiceIntentReady":
            severity = str(event.payload.get("safety_severity", "none"))
            if severity not in {"none", "concern", "urgent"}:
                return self._decision(state, [], "invalid_safety_severity")
            if severity == "urgent":
                return self._enter_local_safety(state, severity="urgent", reason="urgent_safety")
            if not state.audio_open:
                return self._session_action_noop(state, "voice_handset_required")
            intent = str(event.payload.get("intent", "free_speech"))
            if intent == "input_busy":
                if state.mode not in {"exhibition_name_capture", "exhibition_age_selection"} or not state.interaction_open or state.safety_severity != "none":
                    return self._session_action_noop(state, "stt_busy")
                if state.stt_busy_notified or state.active_audio_id:
                    return self._session_action_noop(state, "stt_busy")
                state.stt_busy_notified = True
                state.state_version += 1
                return self._decision(state, [{"type": "capture_close"},
                    self._dialogue_prompt("STT_BUSY", "Мне нужна секундочка. Можно нажать кнопку или сказать ещё раз чуть позже.")],
                    "stt_busy", clear_audio=True)
            if transient_text:
                state.stt_busy_notified = False
            if intent == "input_retry":
                if self.exhibition_mode and event.source == "uart_audio" and state.mode in {
                        "root_menu", "menu_ready", "game_menu", "fixed_story_menu", "support_menu",
                        "schedule_weather", "fixed_story_playing", "personal_story_playing", "story_speech_analysis"}:
                    return self._session_action_noop(state, "background_speech_ignored")
                if state.mode == 'support_intake' and state.safety_severity == 'concern':
                    return self._session_action_noop(state, 'concern_listening')
                if state.scene_menu_phase == "repeat_listen":
                    repeat_silence = self._scene_menu_repeat_silence(state)
                    if repeat_silence is not None:
                        return repeat_silence
                if is_information_dialogue(state.mode, state.safety_severity):
                    return self._dialogue_recovery(state, 'input_retry', unclear_input=True)
                if state.mode == "personal_welcome_listen" and state.audio_status == "failed":
                    return self._decision(state, [], "personal_welcome_audio_failed")
                # A failed/uncertain classifier cannot authorize a command or
                # identity capture, but it is not an adult-help request either.
                # Preserve current safety classification and approved story playback.
                mic_unavailable = bool(event.payload.get("mic_unavailable"))
                if not mic_unavailable and state.voice_retry_count < 1:
                    state.voice_retry_count += 1
                    retry_modes = {
                        "exhibition_name_capture", "exhibition_age_selection",
                        "exhibition_menu_repeat_listen", "bear_dialogue",
                        "wellbeing_check", "personal_story_theme", "automatic_mood_check", "personal_welcome_listen",
                    }
                    retry_effects = ([{"type": "speak", "phrase_id": "PHRASE_074"}]
                        if state.interaction_open and state.mode in retry_modes else [])
                    prior_substate = state.substate
                    result = self._decision(state, retry_effects, "input_safety_retry")
                    state.substate = prior_substate
                    result["state"]["substate"] = prior_substate
                    return result
                state.voice_retry_count = 0
                if self.exhibition_mode and state.mode == "exhibition_name_capture":
                    return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
                if self.exhibition_mode and state.mode == "exhibition_age_selection":
                    state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                    state.state_version += 1
                    return self._decision(state, ([{"type": "speak", "phrase_id": "PHRASE_075"}] if state.interaction_open else []), "exhibition_age_button_hint")
                if self.exhibition_mode and state.mode == "exhibition_menu_repeat_listen":
                    state.mode, state.substate = "menu_ready", "menu_repeat_defaulted"
                    state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                    state.state_version += 1
                    return self._decision(state, [
                        {"type": "capture_close"},
                        {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons), "repeat_defaulted": True},
                        {"type": "lighting_preset", "preset": "ROOT_MENU"},
                    ], "exhibition_menu_repeat_defaulted", clear_audio=True)
                button_fallback_modes = {"wellbeing_check", "personal_story_theme", "fixed_story_menu", "game_menu", "schedule_weather"}
                fallback_effects = ([{"type": "speak", "phrase_id": "PHRASE_075"}]
                    if state.interaction_open and state.mode in button_fallback_modes else [])
                return self._decision(state, fallback_effects, "input_retry_button_fallback")
            if intent == "help_request":
                return self._enter_local_safety(state, severity="concern", reason="help_requested")
            procedure_pain_kind = event.payload.get("procedure_pain_kind")
            if (severity != "urgent" and procedure_pain_kind in {"question", "ambiguous"}
                    and state.interaction_open):
                from .clinic_content import PROCEDURE_PAIN_QUESTION, procedure_pain_clarify_text
                state.dialogue_information_kind = None
                if state.mode == "wellbeing_check" and not state.non_critical_alert_kind:
                    self._record_non_critical_alert(state, "help_shared")
                content_id = (
                    "PROCEDURE_PAIN_QUESTION" if procedure_pain_kind == "question"
                    else "PROCEDURE_PAIN_CLARIFY"
                )
                prompt_text = (
                    PROCEDURE_PAIN_QUESTION if procedure_pain_kind == "question"
                    else procedure_pain_clarify_text(transient_text)
                )
                state.mode = "bear_dialogue"
                state.safety_severity = "none"
                state.expected_inputs = ["speech", "button_7", "handset_down"]
                state.state_version += 1
                return self._decision(state, [
                    {"type": "audio_stop"},
                    {"type": "capture_close"},
                    {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"},
                    self._dialogue_prompt(content_id, prompt_text),
                ], f"procedure_pain_{procedure_pain_kind}", clear_audio=True)
            if severity == "concern" and intent == "stale_concern":
                # Safety classification finished in this visit, but a different
                # question owns the audio. Publish the alert without replaying
                # the transcript, interrupting the prompt or changing mode.
                self._record_non_critical_alert(state, "child_complaint")
                state.state_version += 1
                return self._decision(state, [], "stale_concern_alert")
            if severity == "concern":
                # An in-flight answer must not outlive the turn even if both
                # the question and the new concern use the same dialogue node.
                state.dialogue_information_kind = None
                state.pending_name = None
                state.name_confirmation_ready = False
                state.name_confirmation_attempts = 0
                state.pending_tool = state.pending_mode = None
                state.support_question_kind = None
                state.welcome_status = "cancelled"
                state.welcome_t0_monotonic = state.welcome_deadline_monotonic = None
                # Neither a brief clarification nor an empathy turn may inherit
                # the interrupted story's lease, checkpoint or running game.
                state.active_story_id = state.active_game_id = None
                state.game_engine_state = state.game_target = None
                state.game_parameters = {}
                state.dialogue_memory.story_checkpoint = None
                # An accepted complaint keeps the conversation open. Do not
                # let activity results steer the next ordinary question or
                # let the interrupted story create a new result on exit.
                state.dialogue_memory.last_game = state.dialogue_memory.last_story = None
                state._story_memory_owner = None
                state.story_menu_hint_active = False
                state.story_menu_skip_button = None
                ambiguous_kind = self._ambiguous_bare_distress(transient_text)
                if ambiguous_kind is not None and state.interaction_open:
                    from .clinic_content import FEAR_CLARIFY, PAIN_CLARIFY
                    cid = "PAIN_CLARIFY" if ambiguous_kind == "pain" else "FEAR_CLARIFY"
                    prompt_txt = PAIN_CLARIFY if ambiguous_kind == "pain" else FEAR_CLARIFY
                    self._record_non_critical_alert(state, "ambiguous_distress")
                    state.mode = "bear_dialogue"
                    state.safety_severity = "none"
                    state.expected_inputs = ["speech", "button_7", "handset_down"]
                    state.state_version += 1
                    return self._decision(state, [
                        {"type": "audio_stop"},
                        {"type": "capture_close"},
                        {"type": "lighting_preset", "preset": "BEAR_DIALOGUE"},
                        self._dialogue_prompt(cid, prompt_txt),
                    ], f"ambiguous_{ambiguous_kind}_clarify", clear_audio=True)
                self._record_non_critical_alert(state, "child_complaint")
                was_dialogue = state.mode == "bear_dialogue"
                state.mode = "bear_dialogue"
                state.safety_severity = "none"
                state.expected_inputs = (["speech", "button_7", "handset_down"]
                                         if state.interaction_open else ["handset_up"])
                state.dialogue_memory.touch(self.now())
                state.state_version += 1
                effects = [{"type": "audio_stop"}, {"type": "capture_close"}] if not was_dialogue else []
                effects.append({"type": "lighting_preset", "preset": "BEAR_DIALOGUE"})
                if state.interaction_open and (transient_text or "").strip():
                    effects.append({"type": "bounded_dialogue_turn", "intent": "free_speech"})
                return self._decision(state, effects, "concern_dialogue_empathy", clear_audio=not was_dialogue)
            if state.mode == 'support_intake' and state.safety_severity == 'concern':
                from .voice_controls import command_text
                from .s2s import dialogue_exit_requested
                value = command_text(transient_text)
                if personal_welcome_answer_verified and dialogue_exit_requested(transient_text or ''):
                    return self._activity_back(state, 'concern_back')
                if (personal_welcome_answer_verified and value is not None and re.fullmatch(
                        r'(?:давай(?:те)?\s+)?(?:(?:поговорим|поболтаем)\s+(?:о\s+другом|(?:про|о|об)\s+.+)|о\s+другом)', value)):
                    state.mode = 'bear_dialogue'
                    state.state_version += 1
                    state.expected_inputs = ['speech', 'button_7', 'handset_down']
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                        {'type': 'lighting_preset', 'preset': 'BEAR_DIALOGUE'},
                        self._dialogue_prompt('DIALOGUE_INTRO', DEFAULT_DIALOGUE_INTRO)],
                        'concern_new_conversation', clear_audio=True)
                if not personal_welcome_answer_verified or state.concern_guidance_given:
                    return self._session_action_noop(state, 'concern_listening')
                from .clinic_content import CONCERN_GUIDE
                state.concern_guidance_given = True
                state.state_version += 1
                return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                    self._dialogue_prompt('CONCERN_GUIDE', CONCERN_GUIDE)], 'concern_guidance', clear_audio=True)
            if state.mode == "wellbeing_check":
                if not personal_welcome_answer_verified or not state.interaction_open:
                    return self._session_action_noop(state, "help_listening")
                return self._help_answer(state, intent, transient_text, monotonic_now)
            if (self.exhibition_mode and personal_welcome_answer_verified and state.audio_open
                    and state.handset == 'up' and state.interaction_open and not state.interaction_idle
                    and state.safety_severity == severity == 'none' and intent == 'story_menu_guide'):
                guide = self._story_menu_guide(
                    state, transient_text, monotonic_now,
                    repeat_followup=repeat_guide_followup_authorized)
                if guide is not None:
                    return guide
            if (state.mode in {'root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu',
                               'personal_story_theme', 'schedule_weather', 'support_menu'}
                    and state.interaction_open and state.safety_severity == 'none'
                    and severity == 'none' and personal_welcome_answer_verified):
                from .voice_controls import bare_attention_requested
                if bare_attention_requested(transient_text):
                    return self._session_action_noop(state, 'voice_attention_ignored')
            if (state.mode in NAME_ANSWER_MODES and state.interaction_open and state.safety_severity == "none"
                    and severity == "none" and personal_welcome_answer_verified and name_question(transient_text)):
                state.pending_game_offer = state.game_offer_id = None
                state.game_offer_ready = False
                state.pending_initiative = None
                state.state_version += 1
                state.expected_inputs = ["audio_completed", "button_5", "button_7", "handset_down"]
                return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_close"},
                    {"type": "dialogue_prompt", "content_id": "NAME_ANSWER"}], "name_answer_requested", clear_audio=True)
            if (self.exhibition_mode and state.mode in {"exhibition_name_question", "exhibition_name_capture"}
                    and personal_welcome_answer_verified and severity == "none"
                    and state.safety_severity == "none" and state.audio_open and state.handset == "up"
                    and state.profile_status == "anonymous" and not state.profile_ref and not state.identity_request_id
                    and not state.display_name and not state.onboarding_name_collected):
                choice = guest_name_choice(transient_text or "")
                if choice and newer_name_input:
                    return self._session_action_noop(state, "exhibition_name_retry_yields_to_speech")
                if choice == "wait":
                    return self._session_action_noop(state, "guest_name_wait_requested")
                if choice == "skip":
                    state.pending_name = None
                    state.name_confirmation_ready = False
                    state.name_confirmation_attempts = 0
                    return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
            # A complete, independently verified self-contrast is a name
            # answer rather than a refusal. Do not retain the rejected name,
            # and never let this narrow identity route bypass safety.
            explicit_name_contrast = False
            if (self.exhibition_mode and state.mode in {"exhibition_name_question", "exhibition_name_capture"}
                    and personal_welcome_answer_verified and severity == state.safety_severity == "none"
                    and state.profile_status == "anonymous" and state.audio_open and state.handset == "up"):
                contrast_reply = _explicit_self_contrast_name_reply(transient_text or "")
                if contrast_reply is not None:
                    transient_text = contrast_reply
                    explicit_name_contrast = True
            # A verified, bounded self-contrast can also correct the just
            # collected guest name while selecting age. It is not a refusal
            # of onboarding; retain the age step and never copy the rejected
            # name forward into the visit.
            age_name_contrast = (_explicit_self_contrast_name_reply(transient_text or "")
                if (self.exhibition_mode and state.mode == "exhibition_age_selection"
                    and personal_welcome_answer_verified and severity == state.safety_severity == "none"
                    and state.profile_status == "anonymous" and state.audio_open and state.handset == "up"
                    and state.age_years is None and not state.active_audio_id)
                else None)
            if (self.exhibition_mode and state.mode in {"exhibition_name_capture", "exhibition_age_selection"}
                    and onboarding_declined(transient_text or "")
                    and not (state.mode == "exhibition_name_capture" and state.pending_name
                             and (re.fullmatch(r"(?:нет|неа)[ .!?…]*", (transient_text or "").strip(), re.I)
                                  or _pending_name_correction(transient_text or "") is not None))
                    and not (state.mode == "exhibition_age_selection"
                             and (age_name_contrast is not None
                                  or _current_age_answer(transient_text) is not None
                                  or exhibition_age_clarification_kind(transient_text or "", allow_extended=True) is not None))):
                # No fabricated slot, no repeated interrogation, no new identity.
                return self._personal_welcome_menu(state, "exhibition_onboarding_declined")
            if not state.interaction_open:
                return self._decision(state, [{"type": "visual", "view": "lift_handset"}], "voice_requires_handset")
            if (self.exhibition_mode and state.mode == "exhibition_age_prompt"
                    and personal_welcome_answer_verified and severity == "none"):
                # An exact answer can take this prompt's lease, never raw VAD.
                # A verified explicit name correction is also relevant to
                # onboarding. Do not lose it merely because age is being asked.
                if (state.profile_status == "anonymous" and state.audio_open and state.handset == "up"
                        and state.safety_severity == "none" and state.age_years is None
                        and state.active_audio_id == "PHRASE_108" and state.playback_lease):
                    correction = (_explicit_self_contrast_name_reply(transient_text or "")
                                  or exhibition_name_correction(transient_text or ""))
                    if correction:
                        corrected = self._correct_name_during_age(state, correction, now=now,
                            native_confident=event.source != "uart_audio" or event.payload.get("_name_confident") is True,
                            prompt_active=True)
                        if corrected is not None:
                            return corrected
                age = _current_age_answer(transient_text)
                if age is not None:
                    return self._select_exhibition_age(state, age, source="exhibition_voice", now=now)
                return self._session_action_noop(state, "exhibition_age_not_ready")
            repeat_prompt_owned = (self.exhibition_mode and state.mode == "exhibition_menu_repeat_prompt"
                and personal_welcome_answer_verified and severity == "none"
                and normalize_exhibition_repeat_answer(transient_text or "") in {"yes", "no"})
            if (state.mode == "game_active" and intent == "game_to_stories"
                    and personal_welcome_answer_verified and severity == "none"):
                from .voice_controls import game_to_stories_requested
                if game_to_stories_requested(transient_text):
                    return self._game_exit(state, "game_exited_by_voice", to_stories=True)
            if state.mode == 'exhibition_menu_wave':
                from .voice_controls import navigation_intent
                if not (menu_tour_answer_authorized and personal_welcome_answer_verified and severity == 'none'
                        and state.safety_severity == 'none'
                        and (navigation_intent(transient_text, mode='root_menu') == intent
                             or (intent == '__invent_story__' and event.payload.get('custom_story_topic')))):
                    return self._session_action_noop(state, 'menu_tour_answer_unowned')
                state.mode = 'root_menu'
            if (state.mode in {"bear_dialogue", "root_menu", "menu_ready", "game_menu", "fixed_story_menu",
                    "schedule_weather", "support_menu", "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"}
                    and intent == "__invent_story__" and event.payload.get("custom_story_topic")
                    and personal_welcome_answer_verified and severity == 'none'):
                if not getattr(self, 'personal_story_capable', False):
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'speak', 'phrase_id': 'PHRASE_080'}],
                        'personal_story_unavailable', clear_audio=True)
                if state.mode == 'bear_dialogue':
                    state.activity_return_mode = 'bear_dialogue'
                return self._request_personal_story(state, str(event.payload.get('custom_story_theme') or 'лес'),
                    custom_topic=str(event.payload['custom_story_topic']),
                    spoken_guest_name=event.payload.get('custom_story_guest_name'))
            if intent == 'open_root_menu' and personal_welcome_answer_verified and severity == 'none':
                from .voice_controls import explicit_root_requested
                if explicit_root_requested(transient_text):
                    if getattr(state, '_navigation_mode', None) is None:
                        state._navigation_mode = state.mode
                    state.activity_return_mode = state.game_return_mode = None
                    story_owner = getattr(state, '_story_memory_owner', None)
                    if story_owner is not None:
                        story_owner['caller'] = 'root_menu'
                    if state.mode == 'game_active':
                        return self._game_exit(state, 'game_exited_by_voice')
                    if state.mode in {'root_menu', 'menu_ready'}:
                        from .scene_menus import section_prompt
                        state.state_version += 1
                        return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                            self._root_menu_prompt(state)], 'root_menu_announced', clear_audio=True)
                    return self._activity_back(state, 'voice_main_menu')
            if (state.mode in {'personal_story_generating', 'personal_story_validating'}
                    and intent in {'stop', 'stop_story', 'exit_story'} and personal_welcome_answer_verified):
                return self._activity_back(state, 'personal_story_cancelled')
            if (state.mode == 'bear_dialogue' and intent in {'open_tell_mishka','open_ask_mishka'}
                    and personal_welcome_answer_verified and severity == 'none'):
                from .voice_controls import navigation_intent
                if navigation_intent(transient_text, mode=state.mode) == intent:
                    return self._voice_root_selection(state, intent)
            if (state.mode in {'root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu',
                               'personal_story_theme', 'schedule_weather', 'support_menu',
                               'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons',
                               'game_active', 'fixed_story_playing', 'personal_story_playing',
                               'story_paused', 'story_pause_announcement', 'story_resume_announcement',
                               'story_speech_analysis', 'personal_story_generating', 'personal_story_validating'}
                    and not (state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic')
                    and personal_welcome_answer_verified and severity == 'none'):
                from .voice_controls import navigation_intent
                if navigation_intent(transient_text, mode=state.mode, descriptor=state.scene_menu_descriptor) == intent:
                    selected = self._voice_root_selection(state, intent, transient_text)
                    if selected is not None:
                        return selected
                if not state.scene_menu_refresh_required and intent not in {'menu_repeat', 'return_to_menu', 'open_root_menu', 'help_request', 'menu_next'} and not str(intent).startswith('menu_select_'):
                    direct_launch = self._voice_direct_catalogue_launch(state, transient_text or '', monotonic_now)
                    if direct_launch is not None:
                        return direct_launch
            if state.mode in {'root_menu', 'menu_ready', 'exhibition_menu_tutorial_buttons',
                              'exhibition_menu_replay_buttons'} and personal_welcome_answer_verified:
                if intent == 'menu_repeat' and state.handset == 'up':
                    state.mode, state.substate = 'root_menu', 'menu_repeated'
                    state.state_version += 1
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                        {'type': 'speak', 'phrase_id': 'PHRASE_008'}], 'root_menu_repeated', clear_audio=True)
                if intent == 'return_to_menu' and state.handset == 'up':
                    state.mode, state.substate = 'root_menu', 'menu_announced'
                    state.state_version += 1
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                        self._root_menu_prompt(state)], 'root_menu_announced', clear_audio=True)
            # The child's verified farewell is independent of whether an optional
            # game's question has finished playing. Never let a model action, an
            # untrusted transcript or an offer's yes/no parse grant this exit.
            from .voice_controls import dialogue_farewell
            farewell = (state.mode == 'bear_dialogue' and state.audio_open and state.handset == 'up'
                        and severity == 'none' and state.safety_severity == 'none'
                        and personal_welcome_answer_verified and intent != 'help_request'
                        and dialogue_farewell(transient_text))
            if farewell:
                if state.active_audio_id in {'DIALOGUE_GOODBYE', 'PHRASE_012'} and state.playback_lease:
                    return self._session_action_noop(state, 'dialogue_goodbye_waiting')
                state.pending_game_offer = state.game_offer_id = state.pending_initiative = None
                state.game_offer_ready = False
                state.activity_notice_target = state.dialogue_information_kind = None
                state.dialogue_memory.touch(now)
                state.state_version += 1
                state.expected_inputs = ['speech', 'button_7', 'handset_down']
                return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                    {'type': 'dialogue_prompt', 'content_id': 'DIALOGUE_GOODBYE'}],
                    'dialogue_goodbye', clear_audio=True)
            if state.mode == "bear_dialogue" and state.pending_game_offer:
                if not state.game_offer_ready or not game_confirmation_authorized:
                    return self._decision(state, [], "game_offer_prompt_waiting")
                if intent == "yes":
                    return self._start_game(state, state.pending_game_offer, monotonic_now, from_dialogue=True)
                state.pending_game_offer = state.game_offer_id = None
                state.game_offer_ready = False
                if intent == "no":
                    state.state_version += 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                        {"type": "lighting_preset", "preset": "LISTENING"}], "game_offer_declined", clear_audio=True)
            if state.mode in {"game_active", "game_menu"} and severity == "none":
                text = " ".join(str(transient_text or "").casefold().split()).strip(" .!?…")
                from .voice_controls import game_exit_requested
                leaving = ((not text and intent in {'stop', 'stop_game', 'exit_game', 'return_to_menu'})
                           or game_exit_requested(text))
                if leaving:
                    return self._game_exit(state, 'game_exited_by_voice')
                if (self.exhibition_mode and personal_welcome_answer_verified
                        and state.mode == 'game_active' and state.active_game_id in {'quiz', 'odd_one_out'}
                        and state.game_engine_state is not None and state.game_audio_stage == 'prompt'
                        and state.active_audio_id == 'GAME_PROMPT' and state.audio_status == 'playing'
                        and state.game_engine_state.seven_exit_phase == 'idle'):
                    from .voice_controls import addressed_question_repeat
                    if (intent == 'game_question_repeat' and event.source == 'uart_audio'
                            and state.audio_open and state.handset == 'up' and state.interaction_open
                            and not state.interaction_idle and state.safety_severity == 'none'
                            and addressed_question_repeat(transient_text)):
                        if (getattr(state, '_game_repeated_prompt_lease', None) == state.playback_lease
                                or current_challenge(state.game_engine_state) is None):
                            return self._session_action_noop(state, 'game_repeat_prompt_playing')
                        state.game_engine_state = replace(pause_game(state.game_engine_state),
                                                         phase='awaiting_prompt')
                        state.dialogue_memory.touch(now)
                        state.state_version += 1
                        repeated = self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                            self._game_lighting(state.game_engine_state), self._game_prompt(state, full_intro=True)],
                            'game_voice_repeated', clear_audio=True)
                        state._game_repeated_prompt_lease = state.playback_lease
                        return repeated
                    button = self._match_game_voice_button(state.game_engine_state, transient_text or "")
                    if button is not None:
                        ready = finish_prompt(state.game_engine_state, monotonic_now)
                        if ready.status == 'prompt_finished':
                            state.game_engine_state = ready.state
                            state.game_audio_stage = 'playing'
                            state.expected_inputs = ['button', 'speech', 'handset_down']
                            synth_event = CanonicalEvent("ButtonPressed", event.session_id, event.sequence,
                                event.timestamp, event.source, {"button_id": button, "voice_answer": True},
                                event.correlation_id, monotonic_now)
                            return self._game_input(state, synth_event, monotonic_now, voice_answer=True)
                if (state.mode == 'game_active' and state.active_game_id != 'word_game'
                        and state.game_engine_state is not None):
                    if state.game_audio_stage != 'playing' or state.active_audio_id:
                        return self._session_action_noop(state, 'game_voice_waiting')
                    if state.game_engine_state.seven_exit_phase != 'idle':
                        return self._session_action_noop(state, 'game_exit_gesture_held')
                    from .voice_controls import addressed_question_repeat, command_text
                    command = command_text(transient_text)
                    hint = bool(command and re.fullmatch(
                        r'(?:подскажи(?: мне)?|помоги(?: мне)?|дай подсказку|(?:я )?не знаю(?: ответ)?(?:,? помоги(?: мне)?)?|'
                        r'(?:я )?не помню|(?:я )?забыл[а]?)', command))
                    repeat = addressed_question_repeat(transient_text) or bool(command and re.fullmatch(
                        r'(?:повтори(?: пожалуйста| вопрос| задание| еще раз)?|еще раз|'
                        r'(?:я )?не расслышал[а]?|что (?:мне )?(?:делать|нажимать)|как (?:тут )?играть)', command))
                    engine = state.game_engine_state
                    challenge = current_challenge(engine)
                    alternatives = (command.split(' или ') if command and ' или ' in command else ())
                    clarify = bool(challenge and len(alternatives) > 1 and all(
                        self._match_game_voice_button(engine, part) is not None for part in alternatives))
                    if hint or repeat or clarify:
                        state.game_engine_state = replace(pause_game(engine),
                            phase='instruction' if engine.game_id == 'repeat_pattern' else 'awaiting_prompt')
                        if clarify:
                            prompt_text = 'Выбери один ответ. Можно сказать его или нажать кнопку.'
                        elif hint and challenge:
                            from .game_engine import _narrow_challenge_options
                            hints = challenge.hints or (challenge.prompt,)
                            prompt_text = hints[min(engine.challenge_attempts, len(hints) - 1)]
                            narrowed = engine.narrowed_options
                            if engine.game_id == 'quiz' and not narrowed and prompt_text.startswith('Осталось три огонька'):
                                narrowed = _narrow_challenge_options(engine, challenge, 0)
                            state.game_engine_state = replace(state.game_engine_state,
                                narrowed_options=narrowed,
                                challenge_attempts=engine.challenge_attempts + 1)
                        else:
                            prompt_text = None
                        state.dialogue_memory.touch(now)
                        state.state_version += 1
                        decision = self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                            self._game_lighting(state.game_engine_state), self._game_prompt(state, prompt_text,
                                full_intro=repeat and not (clarify or hint))],
                            'game_voice_clarified' if clarify else 'game_voice_hint' if hint else 'game_voice_repeated',
                            clear_audio=True)
                        if repeat and not (clarify or hint):
                            state._game_repeated_prompt_lease = state.playback_lease
                        return decision
                if (state.mode == 'game_active' and state.active_game_id == 'word_game'
                        and state.game_engine_state is not None
                        and state.game_engine_state.game_id == 'word_game'):
                    early = (early_word_authorized and personal_welcome_answer_verified
                        and state.audio_open and state.game_audio_stage == 'prompt'
                        and state.active_audio_id == 'GAME_PROMPT' and state.audio_status == 'playing'
                        and bool(state.playback_lease) and state.game_engine_state.seven_exit_phase == 'idle')
                    if not early and (state.game_audio_stage != 'playing' or state.active_audio_id):
                        return self._session_action_noop(state, 'word_game_prompt_waiting')
                    if self.exhibition_mode and event.source == "uart_audio":
                        from .voice_controls import command_text
                        from .word_game import noun
                        from .word_game_hints import local_hint_request
                        command = command_text(transient_text)
                        # Maintain help and replies of one word, including malformed
                        # attempts that need guidance; do not score unrelated sentences.
                        if (not command or (len(command.split()) > 1
                                and not local_hint_request(command) and noun(command, state.age_band)[0] is None)):
                            return self._session_action_noop(state, "background_speech_ignored")
                    effects = []
                    if early:
                        ready = finish_prompt(state.game_engine_state, monotonic_now)
                        if ready.status != 'prompt_finished':
                            return self._session_action_noop(state, 'word_game_prompt_waiting')
                        state.game_engine_state = ready.state
                        state.game_audio_stage = 'playing'
                        state.expected_inputs = ['button', 'speech', 'handset_down']
                        effects.extend([{'type': 'audio_stop'}, self._game_lighting(ready.state)])
                    state.game_engine_state = pause_game(state.game_engine_state)
                    state.dialogue_memory.touch(now)
                    state.state_version += 1
                    effects.append({'type': 'bounded_dialogue_turn', 'intent': intent,
                                    'game_id': 'word_game', 'age_band': state.age_band})
                    return self._decision(state, effects, 'word_game_turn', clear_audio=early)
                if (state.mode == 'game_active' and state.active_game_id in {'quiz', 'odd_one_out'}
                        and state.game_engine_state is not None):
                    if state.game_audio_stage != 'playing' or state.active_audio_id:
                        return self._session_action_noop(state, 'game_voice_waiting')
                    matched_button = self._match_game_voice_button(state.game_engine_state, transient_text or "")
                    if matched_button is not None:
                        state.voice_retry_count = 0
                        synth_event = CanonicalEvent(
                            "ButtonPressed", event.session_id, event.sequence, event.timestamp,
                            event.source, {"button_id": matched_button, "voice_answer": True},
                            event.correlation_id, monotonic_now,
                        )
                        return self._game_input(state, synth_event, monotonic_now, voice_answer=True)
                    return self._session_action_noop(state, 'game_voice_ignored')
                if state.mode == 'game_active':
                    return self._session_action_noop(state, 'game_voice_ignored')
            if state.mode == "personal_welcome_listen":
                if state.audio_status == "failed" or state.active_audio_id or not personal_welcome_answer_verified:
                    return self._decision(state, [], "personal_welcome_waiting")
                return self._personal_welcome_menu(state, "personal_welcome_answer_received")
            if severity == "none":
                menu_result = self._scene_menu_answer(state,intent,transient_text,personal_welcome_answer_verified,
                    catalogue_descriptor, passive_capture=self.exhibition_mode and event.source == "uart_audio")
                if menu_result is not None: return menu_result
            if self.exhibition_mode and (state.mode == "exhibition_menu_repeat_listen" or repeat_prompt_owned):
                early_repeat_cleanup = [{"type": "audio_stop"}] if repeat_prompt_owned else []
                raw_repeat_text = str(transient_text or "").strip()
                cmd_text = re.sub(
                    r"^(?:да\s+)?(?:нет|неа|не надо|не нужно|не повторяй)[,\s]+",
                    "",
                    raw_repeat_text,
                    flags=re.I,
                ).strip()
                if cmd_text and personal_welcome_answer_verified and severity == "none" and state.safety_severity == "none":
                    direct = self._voice_direct_catalogue_launch(state, cmd_text, monotonic_now)
                    if direct is not None:
                        return direct
                    from .voice_controls import navigation_intent
                    cmd_intent = navigation_intent(cmd_text, mode="root_menu")
                    if cmd_intent:
                        routed = self._voice_root_selection(state, cmd_intent, cmd_text)
                        if routed is not None:
                            return routed
                # A nonempty transcript takes precedence over a classifier's yes/no.
                # A stray "да" inside another command must not replay the menu.
                repeat_answer = (
                    normalize_exhibition_repeat_answer(raw_repeat_text) if raw_repeat_text
                    else intent if intent in {"yes", "no"} else None
                )
                if repeat_answer == "yes":
                    state.mode, state.substate = "exhibition_menu_replay_buttons", "awaiting_menu_audio"
                    state.expected_inputs = ["audio_completed", "handset_down"]
                    state.menu_tutorial_step = 0
                    state.menu_tutorial_phase = "idle"
                    state.menu_tutorial_audio_complete = False
                    state.menu_prompt_after_wave = False
                    state.menu_lit_buttons = []
                    state.menu_repeat_attempts = 0
                    state.state_version += 1
                    return self._decision(state, early_repeat_cleanup + [
                        {"type": "capture_close"},
                        {"type": "speak", "phrase_id": "PHRASE_008"},
                        {"type": "exhibition_menu_tutorial_step", "step": "menu_replay"},
                    ], "exhibition_menu_replay_started", clear_audio=True)
                if repeat_answer == "no":
                    state.mode, state.substate = "menu_ready", "menu_repeat_declined"
                    state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["speech", "handset_down"]
                    state.state_version += 1
                    state.menu_repeat_attempts = 0
                    return self._decision(state, early_repeat_cleanup + [
                        {"type": "capture_open"},
                        {"type": "menu_tutorial_complete", "buttons": list(state.menu_lit_buttons)},
                    ], "exhibition_menu_repeat_declined", clear_audio=True)
                return self._decision(state, [], "exhibition_menu_repeat_noise_ignored")
            if self.exhibition_mode and state.mode == "exhibition_age_selection":
                if state.active_audio_id == "AGE_CLARIFY":
                    return self._session_action_noop(state, "exhibition_age_clarification_waiting")
                correction = age_name_contrast or exhibition_name_correction(transient_text or "")
                if correction and state.age_years is None and not state.active_audio_id:
                    corrected = self._correct_name_during_age(state, correction, now=now,
                        native_confident=event.source != "uart_audio" or event.payload.get("_name_confident") is True)
                    if corrected is not None:
                        return corrected
                age_years = _current_age_answer(transient_text)
                clarify_kind = (exhibition_age_clarification_kind(transient_text or "", allow_extended=True)
                                if age_years is None else None)
                if age_years is None and clarify_kind in {"conflict", "uncertain", "negation"}:
                    state.expected_inputs = [*(f"button_{button}" for button in range(1, 8)), "speech", "handset_down"]
                    state.state_version += 1
                    if clarify_kind in {"conflict", "uncertain"}:
                        if state.age_clarification_issued:
                            return self._decision(state, [], "exhibition_age_range_unresolved")
                        state.age_clarification_issued = True
                    clarify_text = ("Тогда сколько тебе лет? Скажи число или нажми кнопку."
                                    if clarify_kind == "negation" else
                                    "Сколько тебе лет сейчас? Назови одно число.")
                    return self._decision(state, [
                        {"type": "audio_stop"}, {"type": "capture_close"},
                        self._dialogue_prompt("AGE_CLARIFY", clarify_text),
                    ], "exhibition_age_clarification_started", clear_audio=True)
                if age_years is None:
                    mic_unavailable = bool(event.payload.get("mic_unavailable"))
                    state.state_version += 1
                    if not mic_unavailable and state.voice_retry_count < 1:
                        state.voice_retry_count += 1
                        return self._decision(state, [
                            {"type": "speak", "phrase_id": "PHRASE_075"},
                            {"type": "capture_open"},
                        ], "exhibition_age_unrecognized", clear_audio=True)
                    state.voice_retry_count = 0
                    state.expected_inputs = [f"button_{item}" for item in range(1, 8)] + ["handset_down"]
                    return self._decision(state, [
                        {"type": "speak", "phrase_id": "PHRASE_075"},
                    ], "exhibition_age_button_hint", clear_audio=True)
                state.voice_retry_count = 0
                return self._select_exhibition_age(state, age_years, source="exhibition_voice", now=now)
            if state.mode in {"fixed_story_playing", "personal_story_playing", "story_speech_analysis"} and intent in {"pause", "pause_story"}:
                state.mode, state.substate = "story_pause_announcement", "story_pause_requested"
                state.state_version += 1
                state.dialogue_memory.story_checkpoint = {"story_id": state.active_story_id, "offset_ms": int(event.payload.get("offset_ms", 0))}
                state.story_checkpoint_confirmed = False
                return self._decision(state, [{"type": "story_audio_pause", "story_id": state.active_story_id}, {"type": "lighting_wave_pause"}, {"type": "lighting_story_pause_flash"}, self._dialogue_prompt('PHRASE_062', STORY_PAUSE_GUIDE)], "story_pause_requested", clear_audio=True)
            if state.mode in {"fixed_story_playing", "personal_story_playing", "story_speech_analysis"} and intent in {"stop", "stop_story", "exit_story"}:
                if state.active_story_id == 'PERSONAL_STORY':
                    return self._activity_back(state, 'personal_story_back')
                if state.activity_return_mode == 'bear_dialogue':
                    return self._activity_back(state, 'story_stopped')
                state.mode, state.substate = "fixed_story_choice_wave", "story_stop_requested"
                state.state_version += 1
                return self._decision(state, [{"type": "audio_stop"}, {"type": "lighting_preset", "preset": "STORY_MENU"}, {"type": "speak", "phrase_id": "PHRASE_066"}, {"type": "lighting_wave_intent", "pattern": "story_choice_wave", "groups": "story_choice", "base": "story_menu", "hold_on_complete": False, "completion_event": "StoryChoiceWaveComplete", "stage_ms": 420}], "story_stopped", clear_audio=True)
            if (self.exhibition_mode and severity == "none" and intent != "__switch_story__"
                    and state.mode in {"fixed_story_playing", "personal_story_playing", "story_speech_analysis"}):
                return self._session_action_noop(state, "story_background_speech_ignored")
            if state.mode in {"fixed_story_playing", "story_speech_analysis"} and intent == "emotional_reaction":
                return self._decision(state, [{"type": "story_speech_analysis", "playback_continues": True, "intent": "emotional_reaction"}], "story_reaction_ignored")
            if state.mode in {"fixed_story_playing", "story_speech_analysis"}:
                # Low-confidence or unknown speech is analysed without taking the playback lease.
                state.mode, state.state_version = "story_speech_analysis", state.state_version + 1
                return self._decision(state, [{"type": "story_speech_analysis", "playback_continues": True}], "story_speech_analysis")
            if state.mode == "automatic_mood_check" and intent in {"mood", "free_speech"}:
                state.mode, state.state_version = "root_menu", state.state_version + 1
                return self._decision(state, [{"type": "mood_report", "value": intent}, {"type": "speak", "phrase_id": "PHRASE_017"}], "mood_report")
            if state.mode in {"personal_story_generating", "personal_story_validating", "personal_story_playing"} and intent == "__switch_story__":
                custom_topic = event.payload.get("custom_story_topic")
                if not custom_topic or state.safety_severity != "none" or not personal_welcome_answer_verified:
                    return self._decision(state, [], "story_choice_unrecognized")
                mapped_theme = str(event.payload.get("custom_story_theme") or "лес")
                self._finish_story_memory(state, 'cancelled')
                decision = self._request_personal_story(state, mapped_theme, reason="personal_story_theme_switched",
                                                        custom_topic=str(custom_topic),
                                                        spoken_guest_name=event.payload.get("custom_story_guest_name"))
                return decision
            if state.mode in {"personal_story_generating", "personal_story_validating"} and intent in {"generated","validated","validation_failed"}:
                return self._decision(state, [], "personal_story_result_untrusted")
            if (self.exhibition_mode and state.mode == "exhibition_name_question"
                    and personal_welcome_answer_verified and severity == "none"):
                if normalize_exhibition_name(transient_text or "") is None:
                    return self._session_action_noop(state, "background_speech_ignored")
                state.mode = "exhibition_name_capture"
            if self.exhibition_mode and state.mode == "exhibition_name_capture":
                if state.pending_name:
                    if not state.name_confirmation_ready:
                        return self._decision(state, [], "exhibition_name_confirmation_waiting")
                    answer = " ".join((transient_text or "").casefold().split()).strip(" .!?…")
                    if any(mark in answer for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
                        return self._decision(state, [], "exhibition_name_confirmation_unrecognized")
                    if re.fullmatch(r"(?:да(?:[\s,]+верно)?|верно|правильно|вс[её] правильно|ага|угу)", answer):
                        return self._commit_exhibition_name(state, state.pending_name, now)
                    if answer in {"нет", "неа"}:
                        state.pending_name = None
                        state.name_confirmation_ready = False
                        return self._exhibition_name_hint(
                            state,
                            "exhibition_name_correction_requested",
                            "Хорошо, тогда скажи, как тебя зовут.",
                        )
                    corrected_reply = _pending_name_correction(transient_text or "")
                    if corrected_reply is not None:
                        state.pending_name = None
                        state.name_confirmation_ready = False
                        transient_text = corrected_reply
                name = normalize_exhibition_name(transient_text or "")
                if name is None:
                    if event.source == "uart_audio" and state.active_audio_id:
                        return self._session_action_noop(state, "background_speech_ignored")
                    # An optional negative response must not retire an answer that
                    # started while this one was being checked. No permission is
                    # inherited by the newer turn: it still runs all its guards.
                    if (newer_name_input and event.source == "uart_audio"
                            and personal_welcome_answer_verified and not state.pending_name
                            and state.safety_severity == "none" and severity == "none"
                            and state.audio_open and state.handset == "up"):
                        return self._session_action_noop(state, "exhibition_name_retry_yields_to_speech")
                    if state.name_confirmation_attempts >= 1:
                        return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
                    if exhibition_name_cue_only(transient_text or ""):
                        state.name_confirmation_attempts += 1
                        return self._exhibition_name_hint(state, "exhibition_name_fragment_clarification",
                            NAME_FRAGMENT_HINT)
                    mic_unavailable = bool(event.payload.get("mic_unavailable"))
                    if not mic_unavailable and state.voice_retry_count < 2:
                        state.voice_retry_count += 1
                        if (event.source == "uart_audio" and personal_welcome_answer_verified
                                and event.payload.get("_name_confident") is True
                                and not event.payload.get("_chat_partial_audio") and not newer_name_input
                                and not state.pending_name and state.audio_open and state.handset == "up"
                                and state.safety_severity == severity == "none"):
                            # We did recognize a reliable utterance, but it did not
                            # establish the child's own name. Use the existing
                            # optional name prompt rather than claiming an acoustic miss.
                            return self._exhibition_name_hint(
                                state, "exhibition_name_unrecognized", NAME_FRAGMENT_HINT)
                        state.state_version += 1
                        return self._decision(state, [
                            {"type": "speak", "phrase_id": "PHRASE_074"},
                            {"type": "capture_open"},
                            {"type": "exhibition_name_rejected"},
                        ], "exhibition_name_unrecognized")
                    state.voice_retry_count = 0
                    return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
                if (exhibition_name_uncertain(transient_text or "")
                        or (event.source == "uart_audio" and event.payload.get("_name_confident") is not True
                            and (explicit_name_contrast or focused_name_reply(transient_text or "")
                                 or punctuated_self_name_reply(transient_text or "")
                                 or reversed_name_declaration(_strip_explicit_name_reply_prefix(transient_text or ""))))):
                    if state.name_confirmation_attempts >= 1:
                        return self._start_exhibition_age(state, "exhibition_name_skipped_to_age")
                    return self._confirm_exhibition_name(state, name, now)
                if (personal_welcome_answer_verified and severity == state.safety_severity == "none"
                        and intent in {"exhibition_name_verified", "free_speech"}
                        and event.source == "uart_audio" and event.payload.get("_name_confident") is True
                        and not event.payload.get("_chat_partial_audio") and not newer_name_input
                        and not state.pending_name and not state.name_confirmation_attempts
                        and not state.name_confirmation_return_to_age and state.profile_status == "anonymous"
                        and state.reported_age is None and state.age_years is None):
                    age = _introduced_age(transient_text or "", name)
                    if age is not None:
                        self._store_exhibition_name(state, name, now)
                        state.age_clarification_issued = state.stt_busy_notified = False
                        return self._select_exhibition_age(
                            state, age, source="exhibition_voice", now=now, acknowledge=True)
                return self._commit_exhibition_name(state, name, now)
            if state.mode == "support_intake" and not is_information_dialogue(state.mode, state.safety_severity):
                state.state_version += 1
                return self._decision(state, [{"type": "support_response", "kind": intent}], "support_response")
            if state.mode == "personal_story_theme":
                if state.scene_menu_phase != "ready" or not getattr(self, 'personal_story_capable', False):
                    return self._decision(state, [], "story_theme_not_accepting")
                if intent == "__custom_story__" and event.payload.get("custom_story_topic"):
                    state.voice_retry_count = 0
                    mapped_theme = str(event.payload.get("custom_story_theme") or "лес")
                    return self._request_personal_story(state, mapped_theme, custom_topic=str(event.payload["custom_story_topic"]),
                                                        spoken_guest_name=event.payload.get("custom_story_guest_name"))
                selected = next((item for item in state.personal_story_selection if item['id'] == intent), None)
                if selected is None:
                    if state.substate == 'individual_story_topic':
                        if state.voice_retry_count < 2:
                            state.voice_retry_count += 1
                            return self._request_story_topic(state, clarifying=True)
                        state.voice_retry_count = 0
                        state.substate = None
                        state.state_version += 1
                        return self._decision(state, [{"type": "audio_stop"}, {"type": "capture_open"},
                            self._dialogue_prompt("DIALOGUE_FINISH", "Можно выбрать готовую сказку кнопками от одного до пяти или вернуться стрелочкой.")],
                            "story_topic_clarification_exhausted", clear_audio=True)
                    from .scene_menus import CATALOGUE_CLARIFY, CATALOGUE_CLARIFY_TEXT
                    from .voice_controls import mishka_addressed
                    if not mishka_addressed(transient_text or ""):
                        return self._session_action_noop(state, "background_speech_ignored")
                    if state.active_audio_id == CATALOGUE_CLARIFY:
                        return self._decision(state, [], "scene_menu_choice_clarification_waiting")
                    state.scene_menu_answers[state.mode] = "skipped"
                    state.scene_menu_phase = "ready"
                    state.state_version += 1
                    return self._decision(
                        state,
                        [{"type": "audio_stop"}, {"type": "capture_close"}, {"type": "capture_open"},
                         self._dialogue_prompt(CATALOGUE_CLARIFY, CATALOGUE_CLARIFY_TEXT)],
                        "scene_menu_choice_clarification",
                        clear_audio=True,
                    )
                state.voice_retry_count = 0
                return self._request_personal_story(state, intent)
            if is_information_dialogue(state.mode, state.safety_severity):
                if (state.mode == 'bear_dialogue' and personal_welcome_answer_verified
                        and intent == 'dialogue_hold_floor'
                        and not state.pending_initiative and not state.pending_game_offer):
                    state.state_version += 1
                    state.expected_inputs = ['speech', 'button_5', 'button_7', 'handset_down']
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'}],
                                          'dialogue_wait_for_child', clear_audio=True)
                pending_information = state.dialogue_information_kind is not None
                pending_initiative = state.pending_initiative is not None
                state.pending_initiative = None
                pending_activity_notice = state.activity_notice_target is not None
                state.activity_notice_target = None
                dialogue_entry = state.active_audio_id in {"DIALOGUE_INTRO", "DIALOGUE_RETURN", "CLINIC_INTRO", "DIALOGUE_GOODBYE", "PHRASE_012"}
                state.dialogue_information_kind = None
                if state.mode == "bear_dialogue":
                    state.dialogue_memory.bounded_turns.append({"intent": intent})
                state.dialogue_memory.touch(now)
                state.state_version += 1
                # A model action is not the authority for real-world facts.
                # This runs only after the mandatory input safety/owner gates.
                followup = None
                if (personal_welcome_answer_verified
                        and information_followup in {'date', 'weather', 'schedule', 'what_next', 'where_now', 'card_doctors'}):
                    followup = information_followup
                effect = self._dialogue_information_effect(state, transient_text or "", followup)
                if effect:
                    reason = 'typed_info_requested' if effect['type'] == 'typed_info_request' else 'information_clarified'
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'}, effect],
                                          reason, clear_audio=True)
                replace_output = (pending_information or dialogue_entry or pending_activity_notice or pending_initiative
                    or (state.mode == 'bear_dialogue' and event.payload.get('_dialogue_confirmed_overlap') is True))
                return self._decision(state, ([{'type':'audio_stop'}, {'type':'capture_close'}] if replace_output else [])
                    + [{"type": "bounded_dialogue_turn", "intent": intent}],
                    "support_dialogue_turn" if state.mode == "support_intake" else "dialogue_turn",
                    clear_audio=replace_output)
            if state.mode == "schedule_weather":
                from .canonical_services import day_information_intent
                information = day_information_intent(transient_text or "")
                if information is None:
                    if self.exhibition_mode and event.source == "uart_audio":
                        from .voice_controls import mishka_addressed
                        if not mishka_addressed(transient_text):
                            return self._session_action_noop(state, "background_speech_ignored")
                    state.state_version += 1
                    from .scene_menus import DAY_CLARIFY_TEXT
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                        self._dialogue_prompt('DAY_CLARIFY', DAY_CLARIFY_TEXT)],
                        "info_request_ignored", clear_audio=True)
                if information in {"what_next", "where_now", 'card_doctors'} and state.profile_status != "identified":
                    return self._decision(state, [{"type": "privacy_blocked"}, {"type": "speak", "phrase_id": "PHRASE_101"}], "schedule_requires_profile")
                offered = {item[0] for item in getattr(self, 'day_menu_items', lambda sid: ())(state.session_id)}
                if information in {"date", "weather"} and information not in offered:
                    state.state_version += 1
                    return self._decision(state, [{"type": "audio_stop"}, {"type": "speak", "phrase_id": "PHRASE_100"}],
                                          "typed_information_unavailable", clear_audio=True)
                state.state_version += 1
                return self._decision(state, [self._information_effect(state, information)], "typed_info_requested")
            if state.mode == "story_paused" and intent in {"continue", "resume", "resume_story"}:
                return self._resume_paused_story(state)
            if state.mode == "story_paused" and intent in {"stop", "stop_story", "exit_story"}:
                return self._activity_back(state, 'story_returned_to_menu')
            if (transient_text and personal_welcome_answer_verified
                    and severity == "none" and state.safety_severity == "none"
                    and state.interaction_open):
                if state.mode == "support_menu":
                    if self.exhibition_mode and event.source == "uart_audio":
                        from .voice_controls import mishka_addressed
                        if not mishka_addressed(transient_text):
                            return self._session_action_noop(state, "background_speech_ignored")
                    state.state_version += 1
                    from .scene_menus import MENU_CLARIFY_SUPPORT_TEXT
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                        self._dialogue_prompt('MENU_CLARIFY', MENU_CLARIFY_SUPPORT_TEXT)],
                        'support_menu_clarification', clear_audio=True)
                if state.mode in {"root_menu", "menu_ready"}:
                    low_txt = " ".join(str(transient_text).casefold().split())
                    # A request for the current floor is not an invitation
                    # to open free chat. This does not hold tutorial playback.
                    if self.exhibition_mode and event.source == "uart_audio":
                        address = r"(?:мишка|здоровяк)"
                        wait = r"(?:погоди(?:те)?|подожди(?:те)?|постой(?:те)?)"
                        if re.fullmatch(rf"{address}[ ,.!?…]+{wait}|{wait}[ ,.!?…]+{address}",
                                        low_txt.strip(" ,.!?…")):
                            return self._session_action_noop(state, "menu_wait_request")

                    if self.exhibition_mode and event.source == "uart_audio":
                        from .canonical_services import conversational_information_intent
                        from .voice_controls import mishka_addressed
                        greeting = re.fullmatch(r'(?:привет|приветик|здравствуй|здравствуйте)[ .!?…]*', low_txt)
                        if (not mishka_addressed(transient_text) and not greeting
                                and conversational_information_intent(transient_text) is None):
                            return self._session_action_noop(state, "background_speech_ignored")
                    quoted_or_refusal = bool(
                        re.search(r'["\'«»“”‘’`]', transient_text)
                        or re.search(r'\b(?:сказал[аи]?|говорит|говорил[аи]?|не\s+открывай|не\s+хочу|не\s+надо|не\s+буду|хватит|не\s+повторяй)\b', low_txt)
                    )
                    from .menu_content import numbered_activity
                    from .activity_requests import activity_alternatives
                    from .scene_menus import HOME_LIST_HINTS, HOME_CHOICE_TEXT, MENU_CLARIFY_ROOT_TEXT
                    hint = HOME_LIST_HINTS.get(numbered_activity(transient_text))
                    if quoted_or_refusal or hint or activity_alternatives(transient_text):
                        state.state_version += 1
                        reply = MENU_CLARIFY_ROOT_TEXT if quoted_or_refusal else hint or HOME_CHOICE_TEXT
                        return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                            self._dialogue_prompt('MENU_CLARIFY', reply)],
                            'voice_menu_clarification', clear_audio=True)
                    state.mode = "bear_dialogue"
                    state.substate = None
                    state.activity_return_mode = None
                    state.dialogue_memory.touch(now)
                    state.state_version += 1
                    effect = self._dialogue_information_effect(state, transient_text)
                    if effect:
                        reason = 'typed_info_requested' if effect['type'] == 'typed_info_request' else 'information_clarified'
                        return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                            {'type': 'lighting_preset', 'preset': 'BEAR_DIALOGUE'}, effect], reason, clear_audio=True)
                    state.dialogue_memory.bounded_turns.append({"intent": intent})
                    return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_close'},
                        {'type': 'lighting_preset', 'preset': 'BEAR_DIALOGUE'},
                        {"type": "bounded_dialogue_turn", "intent": intent}],
                        'dialogue_turn', clear_audio=True)
        if event.event_type == "HardwareReconnected":
            state.state_version += 1
            return self._decision(state, [{"type": "hardware_reconnected", "reconcile_required": True}], "hardware_reconnected")
        if event.event_type in {"ButtonReleased", "ButtonHeld", "ButtonLongHeld"}:
            return self._decision(state, [{"type": "button_edge_ack", "button_id": event.payload.get("button_id"), "edge": event.event_type}], "button_edge_ack")
        return self._decision(state, [], "event_ignored")
