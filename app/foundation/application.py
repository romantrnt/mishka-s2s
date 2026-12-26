from __future__ import annotations

import asyncio
import copy
import contextlib
import hashlib
import inspect
import logging
import math
import os
import time
import uuid
from collections import deque
from dataclasses import replace
from functools import wraps
from typing import Any, Callable
from weakref import WeakSet, ref

from .game_engine import next_deadline as game_deadline, cancel_exit_gesture
from .engagement_idle import EngagementIdleMixin
from .domain import AudioOutput, DisplayController, Event, EventPublisher, IntentClassifier, LEDController, Lifecycle, PlaybackHandle, ScenarioRepository, SessionRecord, SessionRepository
from .lighting import BUTTON_WAVE_ELEMENTS, BUTTON_DIGIT_ELEMENTS, BUTTON_FILL_ELEMENTS, INDICATOR_ELEMENTS, LIGHTING_ELEMENT_IDS, LightingCommand, EXHIBITION_DIGIT_WAVE_GROUPS, EXHIBITION_MENU_WAVE_GROUPS, EXHIBITION_WAVE_STAGE_MS, READINESS_WAVE_DURATION_MS, READINESS_WAVE_GROUPS, PICTOGRAM_ELEMENTS
from .schedule_weather import ScheduleWeatherProviderError, validate_report
from .age_policy import trusted_canonical_age
from .canonical_services import LED_PRESETS, DIALOGUE_FILL_ELEMENTS, DIALOGUE_ANCHOR_ELEMENTS, BUTTON_ELEMENTS, RecordedPhraseResolver, TypedInfoRenderer, classify_intent, game_confirmation_intent, wellbeing_reassurance, weather_request_scope
from .config import settings_from_compat_env
from .identity import IdentityDecision, IdentityValidationError, validate_identity_decision, can_adopt_profile_in_visit
from .input_safety import InputSafetyGate
from .lifecycle import RuntimeBusyError
from .canonical_contract import CLINICAL_INTRO_SECONDS, INITIATIVE_CONTROLS, CanonicalEvent, CanonicalRuntime, FixedStoryManifest, is_information_dialogue, repeat_praise_pending
from .clinic_content import STORY_PAUSE_GUIDE
from .help_commands import HELP_AUDIO
from .system_prompt import build_system_prompt
from .private_welcome import PrivateWelcomeMixin
from .owned_speech import OwnedSpeechMixin, TYPED_AUDIO_IDS, MENU_AUDIO_IDS
from .personal_story import (
    PersonalStoryMixin, PersonalStoryService, STORY_MODES, STORY_ID,
    parse_story_topic_request, record_story_context_hint, story_theme,
)
from .dialogue_memory import DialogueMemoryMixin
from .game_presentation import GamePresentationMixin, game_light_commands, game_light_frame
from .session_journal_runtime import SessionJournalMixin
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer

logger = logging.getLogger("mishka.application")


def _seven_is_exit_only(state):
    """Role of the digit only; game mechanics, fill and pictogram stay unchanged."""
    if state is None:
        return False
    if state.mode == 'game_active':
        return state.active_game_id == 'word_game'
    if state.mode == 'bear_dialogue':
        return True  # Including decline/back from an owned offer or notice.
    return state.mode in {'game_menu','fixed_story_menu','personal_story_theme','schedule_weather','support_menu',
        'support_intake','fixed_story_playing','story_speech_analysis','story_paused','story_pause_announcement',
        'story_resume_announcement','personal_story_generating','personal_story_validating','personal_story_playing',
        'fixed_story_choice_wave','awaiting_handset'}

# PHRASE_008 is one approved 18.406 s WAV. These offsets are the measured
# starts of each spoken digit and its following action phrase in that file.
STORY_PLAYBACK_WAVE_GROUPS = tuple((BUTTON_FILL_ELEMENTS[button],) for button in range(1, 8))

EXHIBITION_MENU_PHASE_TIMINGS_MS = (
    (1, "digit", 380), (1, "full", 1520),
    (2, "digit", 2800), (2, "full", 3690),
    (3, "digit", 5160), (3, "full", 5960),
    (4, "digit", 7670), (4, "full", 8700),
    (5, "digit", 11110), (5, "full", 12200),
    (6, "digit", 13510), (6, "full", 14430),
    (7, "digit", 15910), (7, "full", 16830),
)


AUDIO_ASSET_STATUSES = frozenset({
    "absent", "placeholder", "recorded_pending_approval", "approved",
    "queued", "playing", "finished", "cancelled", "failed",
})


def _set_audio_effect_status(effect: dict[str, Any], *, asset_status: str,
                             queued: bool, resolution: str | None = None) -> None:
    """Attach honest transport-independent audio status to an effect."""
    normalized = str(asset_status or "absent")
    if normalized not in AUDIO_ASSET_STATUSES:
        normalized = "absent"
    effect["asset_status"] = normalized
    effect["audio_status"] = "queued" if queued else ("unavailable" if normalized in {"absent", "missing"} else "failed")
    effect["audio_requested"] = True
    effect["audio_resolved"] = normalized not in {"absent", "missing"}
    effect["audio_queued"] = bool(queued)
    effect["audio_started"] = False
    effect["audio_played"] = False
    effect["audio_cancelled"] = False
    effect["audio_failed"] = not queued and normalized not in {"absent", "missing"}
    effect["audio_unavailable"] = not queued and normalized in {"absent", "missing"}
    effect["played"] = False
    if resolution:
        effect["resolution"] = resolution


_MAINTENANCE_CLEANUP_EVENTS = frozenset({
    "HandsetPlaced", "SessionCancel", "SessionReset", "HardwareDisconnected",
    "ClientProfileCleared", "IdentityReadyExpired", "IdentityAuthorizationExpired",
    "InteractionIdleExpired", "TimeoutFired", "AudioStarted", "AudioCompleted", "AudioFailed",
    "StoryPositionUpdated",
})


def _runtime_ingress_guard(method):
    @wraps(method)
    async def guarded(self, *args, **kwargs):
        first = args[0] if args else kwargs.get("event", kwargs.get("session_id"))
        event = first if isinstance(first, Event) else None
        with self._runtime_work(cleanup=bool(event and event.event_type in _MAINTENANCE_CLEANUP_EVENTS)) as admitted:
            if not admitted:
                return self._identity_result(event.session_id if event else first, "runtime_unavailable")
            return await method(self, *args, **kwargs)
    return guarded


class ScenarioApplication(SessionJournalMixin, EngagementIdleMixin, PrivateWelcomeMixin, OwnedSpeechMixin, PersonalStoryMixin, DialogueMemoryMixin, GamePresentationMixin):
    """Use-case layer. It depends only on domain ports, never FastAPI/files/UART/LLM."""
    AUDIO_RECOVERABLE_FAILURES = frozenset({
        "vad_failure",
        "stt_failure",
        "stt_low_confidence",
        "audio_too_long",
    })

    def __init__(self, sessions: SessionRepository, scenarios: ScenarioRepository, classifier: IntentClassifier, audio: AudioOutput, led: LEDController, publisher: EventPublisher, now=time.time, installation_id="default", threshold=0.6, bounded_s2s=None, history=None, max_session_seconds=1200, idle_timeout_seconds: float | None = None, display: DisplayController | None = None, schedule_weather: Any = None, allow_quick_replies: bool | None = None, settings: Any = None, monotonic_now=time.monotonic, background_scheduler: bool = True):
        self.sessions, self.scenarios, self.classifier, self.audio, self.led, self.publisher = sessions, scenarios, classifier, audio, led, publisher
        self.now, self.monotonic_now, self.installation_id, self.threshold = now, monotonic_now, installation_id, threshold
        self.background_scheduler = bool(background_scheduler)
        self.settings = settings if settings is not None else settings_from_compat_env()
        settings = self.settings
        self.max_json = str(getattr(settings, "identity_mode", "guest_only")) == "max_json"
        self._max_client_boundary = None
        self.optional_identity = self.max_json
        self._identity_deadline_tasks: dict[str, asyncio.Task[Any]] = {}
        self._identity_requests: dict[str, dict[str, Any]] = {}
        self._identity_replacements: dict[str, tuple[Any, asyncio.Task[Any] | None]] = {}
        self._identity_shutdown = False
        self._init_session_journal(settings)
        profile = str(getattr(settings, "profile", None) or "mock").strip().lower()
        self.display = display
        self.schedule_weather = schedule_weather
        self.allow_quick_replies = (profile == "mock") if allow_quick_replies is None else bool(allow_quick_replies)
        self.bounded_s2s = bounded_s2s
        self.history = history
        self.max_session_seconds = max_session_seconds
        self.idle_timeout_seconds = None if idle_timeout_seconds is None else float(idle_timeout_seconds)
        if self.idle_timeout_seconds is not None and self.idle_timeout_seconds <= 0:
            raise ValueError("idle_timeout_seconds must be positive")
        self._idle_monitor_task: asyncio.Task[Any] | None = None
        self._idle_expiration_count = 0
        self._last_idle_cleanup: dict[str, Any] | None = None
        self.conversation_contexts: dict[str, Any] = {}
        self._suspended_dialogue_contexts: dict[str, Any] = {}
        self._game_callers: dict[str, Any] = {}
        self._dialogue_expiry_tasks: dict[str, asyncio.Task[Any]] = {}
        self.s2s_audio: Any = None
        # Stand integrations install an async callback here so that a
        # non-blocking browser audio turn can publish its completed result
        # without making the WebSocket receive loop wait for STT/LLM/TTS.
        self.audio_update_hook: Any = None
        # Browser PCM turns complete after the transport request has returned.
        # Keep those tasks owned by the application so reset/handset-down can
        # cancel and await them instead of leaving stale completions alive.
        self._audio_completions: dict[str, set[asyncio.Task[Any]]] = {}
        self._audio_completion_started_at: dict[str, float] = {}
        self._audio_completion_diagnostics: deque[dict[str, Any]] = deque(maxlen=100)
        self._audio_completion_observed: WeakSet[asyncio.Task[Any]] = WeakSet()
        self._audio_hook_counters: dict[str, int] = {
            "invocations": 0, "successes": 0, "failures": 0,
            "cancelled": 0, "mandatory_failures": 0, "duplicate_callbacks": 0,
        }
        # The stand's browser notification is observability-only.  A future
        # mandatory state/playback hook can opt in explicitly without
        # changing the detached completion ownership contract.
        self.audio_update_hook_mandatory = False
        self._last_audio_cleanup: dict[str, Any] | None = None
        self.audio_cleanup_timeout_seconds = max(0.01, float(getattr(settings, "audio_cleanup_timeout_s", 1.0)))
        self._init_engagement_idle()
        self._session_epochs: dict[str, int] = {}
        self._profile_context_generations: dict[str, int] = {}
        self._session_revisions: dict[str, int] = {}
        self._runtime_ingress: dict[asyncio.Task[Any], object] = {}
        self._runtime_maintenance: object | None = None
        # A physical reset owns cleanup until it has finished publishing.
        # New ingress for that session waits without holding a global lock.
        self._session_reset_waiters: dict[str, tuple[asyncio.Task[Any], asyncio.Future[None]]] = {}
        # One active immutable playback lease per session. Adapter callbacks
        # must match it before entering the canonical state machine.
        self._active_audio: dict[str, dict[str, Any]] = {}
        # Browser pause reports position after the pause command is published.
        # Retain only that immutable story execution until its one checkpoint.
        self._paused_story_playback: dict[str, dict[str, Any]] = {}
        self._public_story_checkpoint_transfers: dict[str, dict[str, Any]] = {}
        self._audio_timeout_tasks: dict[str, asyncio.Task[Any]] = {}
        self._audio_timeout_sequences: dict[str, int] = {}
        self._game_timer_tasks: dict[str, asyncio.Task[Any]] = {}
        self._game_timer_scopes: dict[str, tuple] = {}
        self._game_timer_sequences: dict[str, int] = {}
        self._game_speech_checks: dict[asyncio.Task, tuple] = {}
        self._game_audio_waits: dict[object, dict] = {}
        self._welcome_timers: dict[str, asyncio.Task[Any]] = {}
        self._private_welcomes: dict[str, Any] = {}
        self._private_welcome_tasks: set[asyncio.Task[Any]] = set()
        self._owned_text_jobs: set[asyncio.Task[Any]] = set()
        self._game_prompt_cues = {}
        self._game_cue_tasks = {}
        self._game_cue_started = set()
        self._personal_stories = {}
        self._personal_story_jobs = set()
        self._welcome_timer_sequences: dict[str, int] = {}
        self._menu_tutorial_tasks: dict[str, asyncio.Task[Any]] = {}
        self._menu_tutorial_sequences: dict[str, int] = {}
        self._menu_repeat_tasks: dict[str, asyncio.Task[Any]] = {}
        self._menu_repeat_deadlines: dict[str, tuple[tuple, float]] = {}
        self._menu_repeat_sequences: dict[str, int] = {}
        self._lighting_wave_tasks: dict[str, asyncio.Task[Any]] = {}
        self._lighting_wave_sequences: dict[str, int] = {}
        self._last_audio_ack_at: dict[str, float] = {}
        self.runtime_status: dict[str, Any] = {}
        self.last_canonical_effects: list[dict[str, Any]] = []
        self.last_canonical_state: dict[str, Any] = {}
        self.last_canonical_event: dict[str, Any] = {}
        self.canonical_trace: deque[dict[str, Any]] = deque(maxlen=200)
        self.canonical_diagnostics: deque[dict[str, Any]] = deque(maxlen=100)
        self.audio_runtime_diagnostics: deque[dict[str, Any]] = deque(maxlen=100)
        self.state_update_hook: Any = None
        self.technical_state_observer: Any = None
        self.technical_reset_observer: Any = None
        from .recovery_visit_generation import RecoveryVisitGeneration
        self._recovery_visit_generation = RecoveryVisitGeneration()
        self.runtime_manager: Any = None
        self.metrics: Any = None
        self.watchdog_interval_seconds = float(getattr(settings, "watchdog_interval_s", 5.0))
        self.watchdog_stale_after_seconds = float(getattr(settings, "watchdog_stale_after_s", 30.0))
        self.watchdog_cooldown_seconds = float(getattr(settings, "watchdog_cooldown_s", 30.0))
        self._watchdog_task: asyncio.Task[Any] | None = None
        self._watchdog_lifecycle: Any = None
        self._watchdog_runtime_manager: Any = None
        self._watchdog_cooldown_until: dict[tuple[str, str | None], float] = {}
        self.canonical_runtime = None
        self.allow_development_placeholders = profile in {"mock", "local_cpu", "local_gpu"} or str(getattr(settings, "hardware_mode", "physical")).lower() != "physical"
        if str(getattr(settings, "scenario_id", "")).lower() == "canonical_product":
            root = str(getattr(settings, "content_root", "content"))
            self.canonical_runtime = CanonicalRuntime(now=self.now, monotonic_now=self.monotonic_now, stories=FixedStoryManifest(f"{root}/stories/fixed_manifest.json", "."), allow_development_placeholders=self.allow_development_placeholders, exhibition_mode=(str(getattr(settings, "runtime_mode", "exhibition")).lower() == "exhibition"), optional_identity=self.optional_identity)
        self.history_repository: Any = history
        # Canonical scenario documents and LangGraph are the single source of
        self.voice_manifest = RecordedPhraseResolver(f"{getattr(settings, 'content_root', 'content')}/audio/voice_manifest.json", allow_development_assets=self.allow_development_placeholders)
        from .name_audio import NameAudioRegistry
        self.name_audio_registry = NameAudioRegistry(getattr(settings, "name_audio_manifest", "assets/names/manifest.json"))
        if self.bounded_s2s is not None:
            self.bounded_s2s.name_audio_registry = self.name_audio_registry
        self.safety_classifier = InputSafetyGate(settings, story_backend_contract=
            getattr(self.bounded_s2s, "story_backend_contracts", {}).get("validator"))
        self._canonical_profiles: dict[str, dict[str, Any] | None] = {}
        self._canonical_schedule_refs: dict[str, str | None] = {}
        self.transition_authorizer = CanonicalLangGraphAuthorizer() if self.canonical_runtime is not None else None
        self._support_lighting_owners: dict[str, tuple[Any, Callable[[], bool]]] = {}

    def identity_status(self) -> dict[str, Any]:
        """Safe readiness only; starting a client never implies a connected real reader."""
        if self.max_json:
            synthetic = bool(self.settings.max_synthetic_data or self.settings.max_client_source != "expo_phone")
            return {"identity_ready": self._max_client_boundary is not None and self._max_client_boundary._healthy,
                    "reader_ready": bool(self.settings.max_client_source in {"local_demo", "expo_phone"}
                                         and self._max_client_boundary is not None
                                         and self._max_client_boundary._reader_ready),
                    "synthetic": synthetic, "synthetic_data": synthetic, "pending": 0,
                    "source": self.settings.max_client_source,
                    "production_ready": False, "provider": "max_json"}
        return {"identity_ready": False, "reader_ready": False, "synthetic": False,
                "pending": 0, "production_ready": False, "provider": "guest_only"}

    def _identity_result(self, session_id: str, reason: str) -> dict[str, Any]:
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        snapshot = state.snapshot() if state is not None else {"mode": "idle", "handset": "down"}
        return {"reason": reason, "state": snapshot["mode"], "outputs": [], "canonical_state": snapshot}

    def _drop_identity_owner(self, session_id: str) -> None:
        self._discard_personal_story(session_id)
        # Drop authority before cancellation can yield. A cancellation-resistant
        # provider may finish, but it no longer owns an accepted request.
        self._discard_private_welcome(session_id)
        self._identity_requests.pop(session_id, None)
        try:
            current_task = asyncio.current_task()
        except RuntimeError:
            current_task = None
        for registry in (self._identity_deadline_tasks,):
            task = registry.pop(session_id, None)
            if task is not None and task is not current_task and not task.done():
                with contextlib.suppress(RuntimeError):
                    task.cancel()
        self._canonical_profiles.pop(session_id, None)
        self._canonical_schedule_refs.pop(session_id, None)
        self._game_callers.pop(session_id, None)
        self._drop_dialogue_context(session_id)

    def _has_private_identity_context(self, session_id: str) -> bool:
        state = self.canonical_runtime.sessions.get(session_id)
        return bool((state is not None and self.canonical_runtime.has_private_context(state))
                    or session_id in self.conversation_contexts or session_id in self._game_callers
                    or session_id in self._personal_stories
                    or any(key[0] == session_id and count for key, count in self._engagement_ingress.items())
                    or any(getattr(task, '_mishka_session_id', None) == session_id and not task.done()
                           for task in self._owned_text_jobs))

    def _adopt_profile_context(self, session_id, *, preserve_guest_history):
        """Rebind one visit's public activity without reusing a previous card's RAM."""
        state = self.canonical_runtime.sessions[session_id]
        self._discard_private_welcome(session_id)
        self._profile_context_generations[session_id] = self._profile_context_generations.get(session_id, 0) + 1
        if not preserve_guest_history:
            self._game_callers.pop(session_id, None)
            self._drop_dialogue_context(session_id)
            return
        if (state.mode == 'personal_story_generating'
                or (state.active_story_id == STORY_ID and state.mode in STORY_MODES)):
            state._guest_episode_adoption = self._profile_context_generations[session_id] - 1
            story = self._personal_stories.get(session_id)
            if (story is not None and not story.closed and story.identity == (None, None)
                    and story.epoch == self._session_epochs.get(session_id, 0)):
                story.identity = (state.profile_ref, state.identity_request_id)
        fresh = self._canonical_audio_context(session_id)
        contexts = [self.conversation_contexts.get(session_id),
                    getattr(self, '_suspended_dialogue_contexts', {}).get(session_id)]
        caller = self._game_callers.get(session_id)
        if caller:
            caller['owner'] = (self._session_epochs.get(session_id, 0), state.profile_ref, state.identity_request_id)
            contexts.append(caller['context'])
        for context in contexts:
            if context is None:
                continue
            owner = getattr(context, '_owner', (self._session_epochs.get(session_id, 0), None))
            context._owner = (owner[0], state.profile_ref, *owner[2:])
            context.profile = fresh.profile
            context.system_prompt = fresh.system_prompt
            # Keep existing guest exchanges under the adoption policy, but
            # never re-address newly verified identity using an older private
            # assistant-only opening. Public scene cues may remain.
            from .clinic_content import FREE_CHAT_INTROS, DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN
            normalizer = getattr(self.bounded_s2s, 'normalizer', None)
            public = {normalizer.normalize(line) for line in FREE_CHAT_INTROS | {
                DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN,
                'Как тебе игра? Чтобы вернуться в меню, нажми стрелочку.'}} if normalizer else set()
            context.history = [pair for pair in context.history if pair[0] or pair[1] in public]
            context.initiative = None
            context.__dict__.pop('_approved_information', None)
            context.__dict__.pop('_pending_activity_notice', None)

    def _fence_profile_turn(self, session_id, revision):
        """Revoke a detached old-profile turn before it can publish another PCM chunk."""
        engine = self.bounded_s2s
        if engine is None:
            return
        task = getattr(engine, 'active_tasks', {}).get(session_id)
        queue = getattr(engine, 'active_queues', {}).get(session_id)
        if task is None and queue is None:
            return
        state = self.canonical_runtime.sessions.get(session_id)
        epoch = self._session_epochs.get(session_id, 0)
        # A delayed private queue may stop only its own output, never an
        # already playing public story/game or a newer child's response.
        def cleanup_current():
            return (self.canonical_runtime.sessions.get(session_id) is state
                and self._session_epochs.get(session_id, 0) == epoch
                and self._session_revisions.get(session_id, 0) == revision
                and self._active_audio.get(session_id) is None)
        if queue is not None:
            queue._cleanup_ownership_guard = cleanup_current
            engine._retire_queue(session_id, queue)
        engine.cancel.cancel(session_id)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _prepare_fresh_profile(self, event: Event, identity_current=None) -> str | None:
        """Retire the old scenario before making any new profile readable."""
        sid = event.session_id
        runtime = self.canonical_runtime
        old = runtime.sessions.get(sid)
        fresh = runtime._new_state(sid, None)
        if old is not None:
            fresh.handset = old.handset
            carry_panel = old.interaction_open or (old.substate == "profile_cleared"
                and self._identity_replacements.get(sid, (None,))[0] is old)
            fresh.interaction_route = old.interaction_route if old.interaction_route != "panel" or carry_panel else None
            fresh.silent_mode = bool(old.silent_mode and fresh.handset == "down" and carry_panel)
            fresh.state_version = old.state_version + 1
            fresh.last_sequence_by_source = dict(old.last_sequence_by_source)
            fresh.seen_correlations = set(old.seen_correlations)
            fresh.accepted_buttons_down = list(old.accepted_buttons_down)
            fresh._button_gesture_owners = copy.deepcopy(getattr(old, '_button_gesture_owners', {}))
            fresh._button_gesture_terminals = copy.deepcopy(getattr(old, '_button_gesture_terminals', {}))
            fresh.readiness_held_buttons = list(dict.fromkeys(old.readiness_held_buttons + old.accepted_buttons_down))
            runtime.clear_identity(old)
        fresh.substate = 'profile_replacing'
        runtime.sessions[sid] = fresh
        # A fresh card retires old screen actions before cleanup can yield.
        self._profile_context_generations[sid] = self._profile_context_generations.get(sid, 0) + 1
        self._session_epochs[sid] = self._session_epochs.get(sid, 0) + 1
        self._session_revisions[sid] = self._session_revisions.get(sid, 0) + 1
        epoch, revision = self._session_epochs[sid], self._session_revisions[sid]
        boundary = self._max_client_boundary
        generation = event.payload['client_generation']

        def current():
            return (runtime.sessions.get(sid) is fresh and self._session_epochs.get(sid) == epoch
                    and self._session_revisions.get(sid) == revision
                    and self._max_client_boundary is boundary and boundary.generation == generation)

        self._drop_identity_owner(sid)
        self._identity_replacements[sid] = (fresh, asyncio.current_task())
        self._paused_story_playback.pop(sid, None)
        self.last_canonical_state = fresh.snapshot()
        record = self.sessions.get(sid)
        failed = False
        try:
            if record is not None:
                record.child_id, record.anonymous = None, True
                record.current_node = fresh.mode
                record.cancellation_token += 1
                self.sessions.save(record)
                self.audio.cancel(record.cancellation_token)
            close_capture = getattr(self.s2s_audio, 'close_capture', None)
            if callable(close_capture):
                close_capture(sid)
            cancel_effects = getattr(self.led, 'cancel_effects', None)
            cancel_effects(clear=True) if callable(cancel_effects) else self.led.clear_all()
        except Exception:
            failed = True
        try:
            cleanup = await self._cleanup_session_resources(sid)
            completion = cleanup.get('audio_completion_cleanup', {})
            failed = failed or not completion.get('cleanup_completed', False) or bool(completion.get('failed'))
            failed = failed or cleanup.get('audio_owner_cleanup', {}).get('status') != 'completed'
        except (asyncio.CancelledError, Exception):
            if current():
                fresh.mode, fresh.substate = 'session_closed', 'profile_cleanup_failed'
                self._identity_replacements[sid] = (fresh, None)
                self.last_canonical_state = fresh.snapshot()
            raise
        if not current() or cleanup.get('cleanup_stale'):
            return 'stale_profile_context'
        if failed:
            fresh.mode, fresh.substate = 'session_closed', 'profile_cleanup_failed'
            self._identity_replacements[sid] = (fresh, None)
            self.last_canonical_state = fresh.snapshot()
            return 'profile_cleanup_failed'
        if identity_current is not None and not identity_current():
            self._identity_replacements.pop(sid, None)
            return 'stale_profile_context'
        if (self.monotonic_now() >= float(event.payload['expires_monotonic'])
                or (fresh.handset == 'down' and self.monotonic_now() >= float(event.payload['ready_deadline']))):
            self._identity_replacements.pop(sid, None)
            return 'invalid_client_profile'
        fresh.readiness_held_buttons = list(dict.fromkeys(fresh.readiness_held_buttons + fresh.accepted_buttons_down))
        self._identity_replacements.pop(sid, None)
        return None

    def _profile_replacing(self, session_id):
        owner = self._identity_replacements.get(session_id)
        return bool(owner and owner[0] is self.canonical_runtime.sessions.get(session_id)
                    and owner[1] is not None and not owner[1].done())

    def _revoke_local_profile(self, session_id: str) -> None:
        """Fence an app-owned termination before any cleanup await.

        Not used for Max's incoming clear/replacement: those must preserve
        the source's newly started request.
        """
        if not self.max_json:
            return
        boundary = self._max_client_boundary
        if boundary is not None and boundary.session_id == session_id:
            boundary.clear_client()
        self._drop_identity_owner(session_id)
        self._session_epochs[session_id] = self._session_epochs.get(session_id, 0) + 1
        self._session_revisions[session_id] = self._session_revisions.get(session_id, 0) + 1
        state = self.canonical_runtime.sessions.get(session_id)
        if state is not None:
            self.canonical_runtime.clear_identity(state)
            state.state_version += 1
            if state.mode != "safety_stop":
                state.mode = "session_closed" if state.handset == "up" else "idle"
                state.expected_inputs = ["handset_down"] if state.handset == "up" else ["handset_up"]
            self.last_canonical_state = state.snapshot()
        record = self.sessions.get(session_id)
        if record is not None:
            record.child_id, record.anonymous = None, True
            if state is not None:
                record.current_node = state.mode
            self.sessions.save(record)

    def cancel_identity_work(self) -> None:
        """Synchronous authority revocation for Stand.close, also outside a loop."""
        if self._engagement_task is not None:
            self._engagement_task.cancel()
        self._engagement_owners.clear()
        self._game_callers.clear()
        self._identity_shutdown = True
        self._close_dialogue_journal()
        for session_id in tuple(self.conversation_contexts):
            self._drop_dialogue_context(session_id)
        for session_id in tuple(self._personal_stories):
            self._discard_personal_story(session_id)
        for task in tuple(self._owned_text_jobs):
            task.cancel()
        for session_id in tuple(self._private_welcomes):
            self._discard_private_welcome(session_id)
        if self.max_json and self._max_client_boundary is not None:
            self._revoke_local_profile(self._max_client_boundary.session_id)
        for session_id in set(self._identity_requests) | set(self._identity_deadline_tasks):
            self._drop_identity_owner(session_id)
    async def shutdown_identity(self) -> dict[str, int]:
        """Revoke first, then drain a bounded amount of provider work."""
        self._identity_shutdown = True
        self._close_dialogue_journal()
        tasks = set(self._identity_deadline_tasks.values()) | self._private_welcome_tasks | self._owned_text_jobs | self._personal_story_jobs
        tasks.discard(asyncio.current_task())
        try:
            if self.max_json and self._max_client_boundary is not None:
                await self._max_client_boundary.close()
        finally:
            self.cancel_identity_work()
            if self._journal_shutdown_task is not None:
                await asyncio.shield(self._journal_shutdown_task)
            from .story_archive import close_story_archive
            await close_story_archive(self)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=self.audio_cleanup_timeout_seconds)
        else:
            pending = set()
        return {"remaining": len(pending)}

    def _identity_scope_live(self, session_id: str, capability: str | None = None) -> bool:
        if not self.optional_identity:
            return True
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        request = self._identity_requests.get(session_id)
        if not (state is not None and request is not None
                and state.identity_request_id == request["request_id"]
                and state.identity_expires_monotonic is not None
                and self.monotonic_now() < state.identity_expires_monotonic
                and (state.identity_ready_deadline is None or self.monotonic_now() < state.identity_ready_deadline)
                and (capability is None or capability in state.identity_capabilities)):
            return False
        if request.get('revoked'):
            return False
        current = request.get('current')
        if current is None:
            return True
        try:
            live = bool(current())
        except Exception:
            live = False
        if not live:
            # A failed source check cannot revive this receipt on a later poll.
            request['revoked'] = True
        return live

    def _schedule_identity_deadline(self, session_id: str) -> None:
        old = self._identity_deadline_tasks.pop(session_id, None)
        if old is not None and old is not asyncio.current_task() and not old.done():
            old.cancel()
        if not self.background_scheduler or not self._identity_scope_live(session_id):
            return
        state = self.canonical_runtime.sessions[session_id]
        deadline = min(value for value in (state.identity_ready_deadline, state.identity_expires_monotonic) if value is not None)

        async def expire() -> None:
            try:
                await asyncio.sleep(max(0.0, deadline - self.monotonic_now()))
                await self.expire_identity_leases()
            except asyncio.CancelledError:
                return
            finally:
                if self._identity_deadline_tasks.get(session_id) is asyncio.current_task():
                    self._identity_deadline_tasks.pop(session_id, None)

        self._identity_deadline_tasks[session_id] = asyncio.create_task(expire(), name="mishka-identity-expiry")

    async def expire_identity_leases(self) -> list[dict[str, Any]]:
        """Process due owned deadlines, including simulator fake-clock advances."""
        if not self.optional_identity or self.canonical_runtime is None:
            return []
        results = []
        for session_id, request in tuple(self._identity_requests.items()):
            state = self.canonical_runtime.sessions.get(session_id)
            if state is None or state.identity_request_id != request["request_id"]:
                self._drop_identity_owner(session_id)
                continue
            now = self.monotonic_now()
            if state.mode == "profile_ready" and state.identity_ready_deadline is not None:
                deadline, kind = state.identity_ready_deadline, "IdentityReadyExpired"
            else:
                deadline, kind = state.identity_expires_monotonic, "IdentityAuthorizationExpired"
            if deadline is None or now < deadline:
                continue
            results.append(await self._receive_canonical_event(self._identity_event(
                session_id, kind, {"request_id": request["request_id"]}
            ), identity_event_authorized=True))
        return results

    def _public_story_expiry(self, event, state, *, authorized):
        request = self._identity_requests.get(event.session_id)
        boundary = self._max_client_boundary
        if (not authorized or not self.max_json or boundary is None
                or boundary.session_id != event.session_id or state is None
                or not state.profile_ref or not request
                or request["request_id"] != state.identity_request_id
                or event.payload.get("request_id") != state.identity_request_id
                or not state.interaction_open or state.safety_severity == "urgent"
                or state.mode not in {"fixed_story_playing", "story_paused",
                                      "story_pause_announcement", "story_resume_announcement"}):
            return None
        if event.event_type == "ClientProfileCleared":
            if event.payload.get("reason_code") not in {"session_expired", "scan_started"}:
                return None
        elif (event.event_type != "IdentityAuthorizationExpired"
                or state.identity_expires_monotonic is None
                or self.monotonic_now() < state.identity_expires_monotonic):
            return None
        asset = self.canonical_runtime.stories.get_verified(state.active_story_id)
        if not asset or int(asset.get("duration_ms") or 0) <= 0:
            return None
        offset = None
        checkpoint = state.dialogue_memory.story_checkpoint
        if state.mode != "fixed_story_playing" and state.story_checkpoint_confirmed and checkpoint:
            if checkpoint.get("story_id") == state.active_story_id:
                value = checkpoint.get("offset_ms")
                if type(value) is int and 0 <= value <= int(asset["duration_ms"]):
                    offset = value
        old = (self._active_audio.get(event.session_id) if state.mode == "fixed_story_playing"
               else self._paused_story_playback.get(event.session_id))
        if offset is None and (not old or old.get("content_id") != state.active_story_id
                or old.get("generation") != self._session_epochs.get(event.session_id, 0)):
            return None
        return {"story_id": state.active_story_id, "offset_ms": offset,
                "duration_ms": int(asset["duration_ms"]),
                "resume": state.mode in {"fixed_story_playing", "story_resume_announcement"},
                "old": {key: old[key] for key in ("generation", "token", "playback_id", "playback_lease")}
                       if offset is None else None}

    def _drop_public_story_transfer(self, sid):
        transfer = self._public_story_checkpoint_transfers.pop(sid, None)
        if transfer is not None:
            transfer["timer"].cancel()
            if not transfer["ready"].done():
                transfer["ready"].cancel()

    def _public_story_transfer(self, sid):
        transfer = self._public_story_checkpoint_transfers.get(sid)
        state = self.canonical_runtime.sessions.get(sid)
        if transfer is not None and (self.monotonic_now() >= transfer["expires"]
                or self._session_epochs.get(sid, 0) != transfer["epoch"]
                or self._session_revisions.get(sid, 0) != transfer["revision"]
                or state is not transfer["state"] or not state.public_story_checkpoint_pending
                or not state.interaction_open
                or (state.profile_ref, state.identity_request_id) != transfer.get('profile_owner', (None, None))
                or state.active_story_id != transfer["story_id"]):
            self._drop_public_story_transfer(sid)
            return None
        return transfer

    async def accept_public_story_checkpoint(self, sid, payload):
        transfer = self._public_story_transfer(sid)
        if transfer is None:
            return {"reason": "stale_story_checkpoint"}
        old = transfer["old"]
        if (any(type(payload.get(key)) is not int for key in ("generation", "token", "target_generation"))
                or payload.get("target_generation") != transfer["epoch"]
                or payload.get("story_id") != transfer["story_id"]
                or any(payload.get(key) != old.get(key) for key in
                       ("generation", "token", "playback_id", "playback_lease"))
                or type(payload.get("offset_ms")) is not int
                or not 0 <= payload["offset_ms"] <= transfer["duration_ms"]):
            return {"reason": "stale_story_checkpoint"}
        # Cleanup must finish before the new public lease can dispatch audio.
        await asyncio.wait({transfer["ready"]})
        if self._public_story_transfer(sid) is not transfer:
            return {"reason": "stale_story_checkpoint"}
        self._drop_public_story_transfer(sid)
        return await self._receive_canonical_event(self._identity_event(sid, "StoryPositionUpdated", {
            "story_id": transfer["story_id"], "offset_ms": payload["offset_ms"],
            "resume": transfer["resume"],
        }), public_story_checkpoint_authorized=True)

    def _identity_event(self, session_id: str, kind: str, payload: dict[str, Any]) -> Event:
        state = self.canonical_runtime.sessions.get(session_id)
        sequence = state.last_sequence_by_source.get("internal_identity", 0) + 1 if state else 1
        return Event(kind, session_id, sequence, self.now(), "internal_identity", payload,
                     "identity:" + uuid.uuid4().hex, self.monotonic_now())

    def _internal_followup(self, event: Event, kind: str, source: str, payload: dict, suffix: str) -> Event:
        state = self.canonical_runtime.sessions.get(event.session_id)
        sequence = state.last_sequence_by_source.get(source, 0) + 1 if state else 1
        origin = event.correlation_id or f"admitted:{(event.session_id, self._session_epochs.get(event.session_id, 0), event.source, event.sequence)!r}"
        return Event(kind, event.session_id, sequence, self.now(), source, payload,
                     f"{origin}:{suffix}", self.monotonic_now())


    def _set_name_confirmation_lighting(self, session_id, phase, *, current):
        state = self.canonical_runtime.sessions.get(session_id)
        if (not current() or state is None or state.mode != "exhibition_name_capture"
                or not state.interaction_open or state.safety_severity != "none"):
            return None
        if phase == "output":
            if state.active_audio_id != "NAME_CONFIRMATION" or not state.pending_name:
                return None
        elif state.active_audio_id or "speech" not in state.expected_inputs:
            return None
        breathing = getattr(self.led, "start_breathing", None)
        if not callable(breathing):
            return None
        lighting = dict(breathing(now=self.monotonic_now(), elements=DIALOGUE_FILL_ELEMENTS,
            base_elements=(), phase=phase, preserve_current=True, **self._runtime_breathing_options()))
        advance = getattr(self.led, "advance_effects", None)
        if callable(advance):
            advance(self.monotonic_now(), force=True)
        return lighting

    def _dialogue_initiative_scope(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        if state is None or state.mode != "bear_dialogue" or not state.interaction_open or state.safety_severity != "none":
            return None
        initiative = getattr(self.conversation_contexts.get(session_id), "initiative", None)
        return (id(state), self._session_epochs.get(session_id, 0),
            getattr(initiative, "nonce", None), getattr(initiative, "phase", None))

    def _initiative_capture_scope(self, session_id):
        # Capture consent at the first PCM frame. The dialogue itself remains
        # current when the offer finishes during a safety check.
        scope = self._dialogue_initiative_scope(session_id)
        if scope is None:
            return None
        offer = getattr(self.conversation_contexts.get(session_id), "initiative", None)
        return (*scope, bool(getattr(offer, "ready", False)))

    def _runtime_effect_value(self, key: str, default: int) -> int:
        controls = getattr(self, "runtime_controls", None)
        return int(controls.effect_value(key, default)) if controls is not None else default

    def _runtime_breathing_options(self) -> dict:
        if getattr(self, "runtime_controls", None) is None:
            return {}
        return {"phase_duration_ms": self._runtime_effect_value("lighting.breathing_phase_ms", 1000)}

    async def _set_dialogue_lighting_phase(self, session_id: str, phase: str, *, current=None) -> dict[str, Any] | None:
        """Drive the dialogue LED frame from the actual bounded-runtime phase.

        Safe support keeps its help digit beside the activity fill.
        Conversation keeps its bear anchor; exit-only seven stays unnumbered. The protocol is binary
        element/state/transition contract and the same frame is visible in
        the physical stand and the WebPanel.
        """
        if current is not None and not current():
            return None
        runtime = self.canonical_runtime
        state = runtime.sessions.get(session_id) if runtime is not None else None
        support = bool(state and state.mode == "support_intake"
                       and is_information_dialogue(state.mode, state.safety_severity))
        word_engine = state.game_engine_state if state is not None else None
        word_game = bool(state and state.mode == "game_active" and state.active_game_id == "word_game"
                         and state.game_audio_stage in {"starting", "prompt", "playing"}
                         and (word_engine is None or word_engine.seven_exit_phase == "idle"))
        if state is None or (state.mode != "bear_dialogue" and not word_game and not support) or not state.interaction_open:
            return None
        revision, epoch, version = (self._session_revisions.get(session_id, 0),
            self._session_epochs.get(session_id, 0), state.state_version)
        def support_current():
            return (runtime.sessions.get(session_id) is state and state.interaction_open
                and state.mode == "support_intake" and is_information_dialogue(state.mode, state.safety_severity)
                and state.state_version == version and self._session_revisions.get(session_id, 0) == revision
                and self._session_epochs.get(session_id, 0) == epoch and (current is None or current()))
        if support and not support_current():
            return None
        if self.optional_identity and state.identity_request_id and not self._identity_scope_live(session_id):
            await self.expire_identity_leases()
            return None
        if current is not None and not current():
            return None
        phase = str(phase or "listening")
        if support:
            if not support_current():
                return None
            phase = phase if phase in {"preparing", "processing", "output"} else "listening"
            # Safe support has its own geometry, not a separate microphone owner.
            # Like free chat, retain the previous frame until physical capture
            # accepts input; a later eligible frame resumes this exact scene.
            defer = getattr(self, '_defer_dialogue_listening', None)
            if defer is not None and defer(session_id, state, phase):
                return dict(self.runtime_status.get("dialogue_lighting") or {})
            anchors = (BUTTON_DIGIT_ELEMENTS[5][1],)
            fills = tuple(BUTTON_FILL_ELEMENTS[button] for button in (4, 5, 7))
            wave, breathing = getattr(self.led, "start_wave", None), getattr(self.led, "start_breathing", None)
            set_steady = getattr(self.led, "set_steady", None)
            if phase in {"preparing", "processing"} and callable(wave):
                lighting = wave(now=self.monotonic_now(), groups=tuple((element,) for element in fills),
                    base_elements=anchors, loop=True, follow_fill=False,
                    stage_duration_ms=self._runtime_effect_value("lighting.dialogue_wait_stage_ms", 520))
            elif phase == "listening" and callable(breathing):
                lighting = breathing(now=self.monotonic_now(), elements=(BUTTON_FILL_ELEMENTS[4],),
                    base_elements=anchors, phase=phase, follow_fill=False, **self._runtime_breathing_options())
            elif callable(set_steady):
                lighting = set_steady(now=self.monotonic_now(), elements=(BUTTON_FILL_ELEMENTS[4],),
                    base_elements=anchors, phase=phase, transition_ms=180, follow_fill=False)
            else:
                cancel = getattr(self.led, "cancel_effects", None)
                if callable(cancel):
                    cancel(clear=False)
                active = {BUTTON_FILL_ELEMENTS[4], *anchors}
                self.led.set_elements(tuple(LightingCommand(element, int(element in active), 0, follow_fill=False)
                    for element in LIGHTING_ELEMENT_IDS))
                lighting = {"effect": "steady", "phase": phase, "active_elements": sorted(active),
                    "protocol": "binary_transition"}
            self.runtime_status["dialogue_lighting_phase"] = phase
            self.runtime_status["dialogue_lighting"] = dict(lighting)
            return dict(lighting)
        # A later audio terminal or listening callback must not replace an
        # actionable one with the ordinary all-button breath. The printed
        # arrow declines the offer, and only the current completed prompt
        # can make one selectable.
        if state.mode == "bear_dialogue" and (state.pending_initiative or state.pending_game_offer):
            ready = (state.pending_initiative.ready if state.pending_initiative else state.game_offer_ready)
            ready = ready and not state.active_audio_id and "button_1" in state.expected_inputs
            if ready:
                breathing = getattr(self.led, "start_breathing", None)
                if not callable(breathing):
                    return None
                frame = breathing(now=self.monotonic_now(), phase="listening",
                    elements=(BUTTON_FILL_ELEMENTS[1],),
                    base_elements=(BUTTON_DIGIT_ELEMENTS[1][1],),
                    follow_fill=False,
                    **self._runtime_breathing_options())
                return dict(frame)
            set_steady = getattr(self.led, "set_steady", None)
            if callable(set_steady):
                frame = set_steady(now=self.monotonic_now(),
                    elements=(BUTTON_FILL_ELEMENTS[6],),
                    base_elements=(PICTOGRAM_ELEMENTS[6],),
                    phase="output", transition_ms=180, follow_fill=False)
                return dict(frame)
            cancel = getattr(self.led, "cancel_effects", None)
            if callable(cancel):
                cancel(clear=False)
            active = {BUTTON_FILL_ELEMENTS[6], PICTOGRAM_ELEMENTS[6]}
            self.led.set_elements(tuple(LightingCommand(element, int(element in active), 180, follow_fill=False)
                for element in LIGHTING_ELEMENT_IDS))
            return {"effect": "steady", "phase": "output", "active_elements": sorted(active),
                    "protocol": "binary_transition"}
        defer = getattr(self, '_defer_dialogue_listening', None)
        if defer is not None and defer(session_id, state, phase):
            # Preserve the current frame until the physical input accepts audio.
            return dict(self.runtime_status.get("dialogue_lighting") or {})
        fills = DIALOGUE_FILL_ELEMENTS
        anchors = tuple(element for element in DIALOGUE_ANCHOR_ELEMENTS
            if element != BUTTON_DIGIT_ELEMENTS[7][1] or not _seven_is_exit_only(state))
        if phase == "processing":
            start_wave = getattr(self.led, "start_wave", None)
            if not callable(start_wave):
                return None
            lighting = start_wave(
                now=self.monotonic_now(),
                groups=tuple((element_id,) for element_id in fills),
                base_elements=anchors,
                loop=True,
                follow_fill=False,
                stage_duration_ms=self._runtime_effect_value("lighting.dialogue_wait_stage_ms", 520),
            )
        elif phase in {"output", "preparing"} and (state.mode == "bear_dialogue" or word_game) and state.safety_severity == "none" and not state.non_critical_alert_kind:
            # The greeting bridges pickup/entry to conversation: its *shape* stays
            # wide from the warm welcome through actual output and mic admission.
            # Steady means Mishka is speaking; breathing starts only when it can hear.
            # Later turns and the word game keep their usual focused speaker cue.
            opening = state.mode == "bear_dialogue" and state.active_audio_id == "DIALOGUE_INTRO"
            speaking_fills = DIALOGUE_FILL_ELEMENTS if opening else (BUTTON_FILL_ELEMENTS[6],)
            set_steady = getattr(self.led, "set_steady", None)
            if callable(set_steady):
                lighting = set_steady(
                    now=self.monotonic_now(),
                    elements=speaking_fills,
                    base_elements=anchors,
                    phase=phase,
                    transition_ms=180,
                    follow_fill=False,
                )
            else:
                cancel = getattr(self.led, "cancel_effects", None)
                if callable(cancel):
                    cancel(clear=False)
                active = {*speaking_fills, *anchors}
                self.led.set_elements(tuple(LightingCommand(element, int(element in active), 180, follow_fill=False)
                    for element in LIGHTING_ELEMENT_IDS))
                lighting = {"effect": "steady", "phase": phase, "active_elements": sorted(active),
                    "protocol": "binary_transition"}
        else:
            phase = phase if phase in {"output", "preparing"} else "listening"
            start_breathing = getattr(self.led, "start_breathing", None)
            if not callable(start_breathing):
                return None
            options = self._runtime_breathing_options()
            if ((state.mode == "bear_dialogue" or word_game) and state.safety_severity == "none"
                    and not state.non_critical_alert_kind and phase == "listening"):
                options["entry_rise_ms"] = 180
            lighting = start_breathing(
                now=self.monotonic_now(), elements=fills, base_elements=anchors, phase=phase,
                follow_fill=False, **options,
            )
        self.runtime_status["dialogue_lighting_phase"] = phase
        self.runtime_status["dialogue_lighting"] = dict(lighting)
        return dict(lighting)

    async def dialogue_lifecycle(self, session_id: str, phase: str, **details: Any) -> None:
        """Callback used by bounded S2S when its backend phase changes."""
        owner = self._support_lighting_owners.get(session_id)
        task = owner[0] if owner is not None else self.bounded_s2s.active_tasks.get(session_id)
        current = owner[1] if owner is not None else None
        if task is None or (current is not None and not current()):
            return
        if phase == "output":
            queue = self.bounded_s2s.active_queues.get(session_id)
            token = details.get("token")
            if (self.bounded_s2s.active_tasks.get(session_id) is not task or queue is None
                    or token != queue.token or self.bounded_s2s.cancel.cancelled(session_id, token)):
                return
        elif asyncio.current_task() is not task:
            return
        await self._set_dialogue_lighting_phase(session_id, phase, current=current)

    def record_audio_diagnostic(self, kind: str, **fields: Any) -> dict[str, Any]:
        item = {"kind": str(kind), "at_monotonic": self.monotonic_now(), **fields}
        self.audio_runtime_diagnostics.append(item)
        self.canonical_diagnostics.append(item)
        self.runtime_status["audio_last_diagnostic"] = dict(item)
        return item

    def _cancel_audio_timeout(self, session_id: str) -> None:
        task = self._audio_timeout_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _audio_playback_watchdog(self, session_id: str, content_id: str, token: int,
                                       playback_id: str, playback_lease: str,
                                       generation: int, timeout_s: float) -> None:
        try:
            await asyncio.sleep(timeout_s)
            lease = self._active_audio.get(session_id)
            if (not lease or lease.get("content_id") != content_id
                    or lease.get("playback_id") != playback_id
                    or lease.get("playback_lease") != playback_lease):
                return
            self.record_audio_diagnostic("audio_playback_timeout", session_id=session_id,
                                        content_id=content_id, generation=generation,
                                        playback_lease=playback_lease, timeout_s=timeout_s)
            sequence = self._audio_timeout_sequences.get(session_id, 0) + 1
            self._audio_timeout_sequences[session_id] = sequence
            current = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
            state_version = current.state_version if current is not None else 0
            await self.receive_async(Event(
                "AudioFailed", session_id, sequence, self.now(), "audio_watchdog",
                {"response_id": content_id, "token": token, "playback_id": playback_id,
                 "playback_lease": playback_lease, "generation": generation,
                 "error_code": "audio_playback_timeout", "state_version": state_version},
                "audio-timeout:" + playback_id,
                self.monotonic_now(),
            ))
        except asyncio.CancelledError:
            return
        finally:
            if self._audio_timeout_tasks.get(session_id) is asyncio.current_task():
                self._audio_timeout_tasks.pop(session_id, None)

    def _register_audio_lease(self, session_id: str, content_id: str, token: int, playback_id: str,
                              playback_lease: str | None = None, *, duration_ms: int | None = None) -> None:
        self._cancel_audio_timeout(session_id)
        runtime = self.canonical_runtime
        state = runtime.sessions.get(session_id) if runtime is not None else None
        if state is not None:
            state.dialogue_memory.pending_spoken_prompt = None
        generation = int(self._session_epochs.get(session_id, 0))
        lease_value = str(playback_lease or "")
        timeout_s = max(0.01, float(getattr(self.settings, "playback_timeout_s", 60.0)))
        if duration_ms is not None:
            timeout_s = max(timeout_s, max(0, int(duration_ms)) / 1000 + 10.0)
        self._active_audio[session_id] = {
            "content_id": str(content_id), "token": int(token), "playback_id": str(playback_id),
            "playback_lease": lease_value, "generation": generation, "status": "queued",
            "timeout_s": timeout_s,
        }
        self._audio_timeout_tasks[session_id] = asyncio.create_task(
            self._audio_playback_watchdog(
                session_id, str(content_id), int(token), str(playback_id),
                lease_value, generation, timeout_s,
            ),
            name="mishka-audio-timeout-" + session_id,
        )

    def _play_owned_audio(self, session_id: str, response_id: str, asset_id: str,
                          token: int, effect: dict[str, Any], *, offset_ms: int = 0,
                          duration_ms: int | None = None) -> PlaybackHandle:
        lease = str(effect.get("playback_lease") or "")
        if not lease:
            raise ValueError("canonical playback lease is required")
        handle = PlaybackHandle(
            session_id=session_id, generation=int(self._session_epochs.get(session_id, 0)),
            playback_id=f"{session_id}:{uuid.uuid4().hex}", playback_lease=lease,
            response_id=response_id, token=int(token),
        )
        self.audio.play_owned(handle, asset_id, offset_ms=offset_ms)
        effect["playback_id"] = handle.playback_id
        effect["generation"] = handle.generation
        self._register_audio_lease(session_id, response_id, token, handle.playback_id, lease,
                                   duration_ms=duration_ms)
        self._journal_recorded_plan(session_id, response_id, asset_id)
        return handle

    def _audio_callback_is_current(self, event: Event) -> bool:
        lease = self._active_audio.get(event.session_id)
        payload = event.payload if isinstance(event.payload, dict) else {}
        response_id = str(payload.get("response_id") or payload.get("content_id") or "")
        token = payload.get("token")
        generation = payload.get("generation")
        if lease is None:
            return False
        if lease.get("content_id") in TYPED_AUDIO_IDS | MENU_AUDIO_IDS | {"PERSONAL_WELCOME", "PERSONAL_STORY", "GAME_PROMPT", "GAME_HINT"} and not payload.get("playback_id"):
            return False
        try:
            token_matches = int(token) == int(lease["token"])
        except (TypeError, ValueError, OverflowError):
            token_matches = False
        try:
            generation_matches = int(generation) == int(lease["generation"])
        except (TypeError, ValueError, OverflowError):
            generation_matches = False
        current = (
            response_id == lease["content_id"] and token_matches and generation_matches
            and int(lease.get("generation", -1)) == int(self._session_epochs.get(event.session_id, 0))
            and payload.get("playback_lease") == lease.get("playback_lease")
            and (payload.get("playback_id") is None
                 or payload.get("playback_id") == lease.get("playback_id"))
        )
        if not current:
            self._record_audio_completion_diagnostic(
                "stale_audio_callback", session_id=event.session_id,
                correlation_id=event.correlation_id, generation=lease.get("generation"),
                operation=event.event_type, content_id=response_id or None,
                token=token, reason="playback_lease_mismatch",
            )
        return current

    def _invalidate_audio_lease(self, session_id: str, status: str = "cancelled") -> None:
        self._cancel_audio_timeout(session_id)
        self._cancel_game_cues(session_id)
        runtime = self.canonical_runtime
        state = runtime.sessions.get(session_id) if runtime is not None else None
        if state is not None:
            state.dialogue_memory.pending_spoken_prompt = None
        journal_handle = self._journal_audio_for_lease(session_id, self._active_audio.get(session_id))
        lease = self._active_audio.pop(session_id, None)
        if lease is not None:
            self._journal_audio_state(journal_handle, status if status in {"completed", "failed"} else "cancelled")
            self.record_audio_diagnostic(
                "audio_lease_invalidated", session_id=session_id,
                content_id=lease.get("content_id"), generation=lease.get("generation"),
                reason=status,
            )

    def _finish_unstarted_safety_guidance(self, session_id, owner, epoch, lease, effect,
                                         *, code, status="failed") -> None:
        """Terminate only this declared, undispatched local guidance lease."""
        if (self.canonical_runtime.sessions.get(session_id) is not owner
                or self._session_epochs.get(session_id, 0) != epoch
                or owner.mode != "safety_stop" or owner.active_audio_id != "PHRASE_091"
                or owner.playback_lease != lease or session_id in self._active_audio):
            return
        owner.active_audio_id = owner.playback_lease = None
        owner.audio_status, owner.audio_failure_code = status, code
        owner.state_version += 1
        _set_audio_effect_status(effect, asset_status="approved", queued=False, resolution=code)
        if status == "cancelled":
            effect.update(audio_status="cancelled", audio_failed=False, audio_cancelled=True)
        self.last_canonical_state = owner.snapshot()
        self.record_audio_diagnostic(code, session_id=session_id)

    def _mark_audio_effect_lifecycle(
        self, response_id: str, status: str, *,
        session_id: str | None = None, generation: int | None = None,
        playback_id: str | None = None, playback_lease: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """Project only the exact playback execution into its effect."""
        allowed = {"queued", "playing", "paused", "finished", "cancelled", "failed", "unavailable"}
        if (status not in allowed or not session_id or generation is None
                or not playback_id or not playback_lease):
            return False
        owner = self._active_audio.get(session_id)
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        if (not owner or state is None or not state.interaction_open
                or self._session_epochs.get(session_id, 0) != generation
                or state.active_audio_id != response_id or state.playback_lease != playback_lease
                or any(owner.get(key) != value for key, value in {
                    "content_id": response_id, "generation": generation,
                    "playback_id": playback_id, "playback_lease": playback_lease,
                }.items())):
            return False
        owner["status"] = state.audio_status = status
        journal_state = {"queued": "queued", "playing": "dispatch_started", "finished": "completed",
                         "failed": "failed", "unavailable": "failed", "cancelled": "cancelled"}.get(status)
        if journal_state is not None:
            self._journal_audio_state(self._journal_audio_for_lease(session_id, owner), journal_state)
        if status == "playing" and response_id in {"GAME_PROMPT", "GAME_HINT"}:
            self._game_audio_started(session_id, playback_id, playback_lease, generation)
        for effect in self.last_canonical_effects:
            if (effect.get("session_id") != session_id
                    or effect.get("playback_id") != playback_id
                    or effect.get("playback_lease") != playback_lease
                    or effect.get("generation") != generation):
                continue
            if response_id not in {
                str(effect.get("phrase_id") or ""), str(effect.get("story_id") or ""),
                str(effect.get("content_id") or ""),
                str(effect.get("response_id") or ""),
                str(effect.get("story_id") or "") and
                "placeholder:fixed_story:" + str(effect.get("story_id")),
            }:
                continue
            effect["audio_status"] = status
            effect["audio_started"] = status in {"playing", "paused", "finished", "cancelled"}
            effect["audio_played"] = status == "finished"
            effect["audio_cancelled"] = status == "cancelled"
            effect["audio_failed"] = status == "failed"
            effect["audio_unavailable"] = status == "unavailable"
            if reason:
                effect["audio_failure_reason"] = str(reason)[:80]
            return True
        # A release/lighting acknowledgement can replace the last effect list
        # while this exact playback remains current.
        return True

    def _iter_sessions(self) -> tuple[SessionRecord, ...]:
        iterator = getattr(self.sessions, "iter_sessions", None)
        if callable(iterator):
            return tuple(iterator())
        items = getattr(self.sessions, "items", {})
        return tuple(items.values()) if isinstance(items, dict) else ()

    @contextlib.contextmanager
    def _runtime_work(self, *, cleanup=False):
        if self._runtime_maintenance is not None and not cleanup:
            yield False
            return
        task = asyncio.current_task()
        if task in self._runtime_ingress:
            yield True
            return
        # Reentrance belongs to this live task, never an inherited child context.
        token = object()
        self._runtime_ingress[task] = token
        try:
            yield True
        finally:
            if self._runtime_ingress.get(task) is token:
                self._runtime_ingress.pop(task, None)

    def maintenance_busy(self) -> bool:
        if (self._runtime_maintenance is not None or self._runtime_ingress
                or any(self._engagement_ingress.values()) or self._session_reset_waiters
                or self._active_audio):
            return True
        states = getattr(self.canonical_runtime, "sessions", {}).values()
        if any(state.handset == "up" or state.mode != "idle" or state.identity_request_id for state in states):
            return True
        jobs = (*self._owned_text_jobs, *self._private_welcome_tasks, *self._personal_story_jobs,
                *(task for tasks in self._audio_completions.values() for task in tasks))
        if any(not task.done() for task in jobs):
            return True
        for owner in (self.bounded_s2s, self.s2s_audio):
            for name in ("active_tasks", "pending_tasks"):
                if any(not task.done() for task in getattr(owner, name, {}).values()):
                    return True
            if getattr(owner, "active_queues", {}):
                return True
            if any(getattr(ingress, "active", False) for ingress in getattr(owner, "ingress", {}).values()):
                return True
        manager = self.runtime_manager
        for provider in (self.s2s_audio, getattr(self.s2s_audio, "recognizer", None), getattr(manager, "stt", None),
                         getattr(manager, "tts", None), getattr(manager, "voice", None),
                         self.safety_classifier, getattr(self.bounded_s2s, 'response_validator', None),
                         getattr(self.bounded_s2s, 'activity_request_gate', None)):
            snapshot = getattr(provider, "native_worker_snapshot", None)
            if callable(snapshot):
                try:
                    state = snapshot()
                    if state.get("active_jobs") or state.get("queued_jobs"):
                        return True
                except Exception:
                    return True
        return False

    def acquire_runtime_maintenance(self):
        if self.maintenance_busy():
            raise RuntimeBusyError("runtime_busy")
        token = object()
        self._runtime_maintenance = token

        def release():
            if self._runtime_maintenance is token:
                self._runtime_maintenance = None
        return release

    def _session_has_active_work(self, session_id: str) -> bool:
        for owner in (self.bounded_s2s, self.s2s_audio):
            if owner is None:
                continue
            active = getattr(owner, "is_active", None)
            if callable(active) and active(session_id):
                return True
            for registry_name in ("pending_tasks", "active_tasks"):
                task = getattr(owner, registry_name, {}).get(session_id)
                if task is not None and not task.done():
                    return True
        return bool(self._audio_completions.get(session_id))

    @staticmethod
    def _consume_detached_audio_cancel(task: asyncio.Task[Any]) -> None:
        """Consume a late cancellation result without an unhandled-task warning."""
        if task.cancelled():
            return
        try:
            task.exception()
        except (asyncio.CancelledError, Exception):
            return

    def _voice_safety_scope(self, guard):
        mode = getattr(guard, "admitted_mode", None)
        if mode in {"exhibition_name_capture", "exhibition_name_question"}:
            return "guest_name"
        if getattr(guard, "live_menu_input", False):
            return "native_voice"
        return None

    @staticmethod
    def _voice_safety_lifetime(guard, scope):
        # Hardware/capture and profile consent, not permission to answer the
        # new prompt. Do not resurrect a fragment across a native echo reset.
        if scope == "native_voice":
            return lambda: guard.lifecycle_current() and guard.capture_current()
        return guard.lifecycle_current

    @staticmethod
    def _active_safety_prefix(owner, session_id, sequence, epoch, scope="guest_name"):
        pipeline = owner.ingress.get(session_id)
        original = getattr(pipeline, "_canonical_private_owner", None)
        origin = getattr(original, "safety_prefix_origin", None)
        if not (origin and pipeline.active and origin[0] > sequence and origin[1] == epoch
                and owner.generations.get(session_id, 0) == origin[2]
                and origin[3] == scope and original.lifecycle_current() and original.capture_current()):
            return None
        return pipeline, original, origin

    def _guest_confirmation_continuation(self, session_id, state):
        """Only a native utterance that was already active before the question."""
        from .s2s import LocalS2SPipeline
        owner = self.s2s_audio
        if not (isinstance(owner, LocalS2SPipeline) and state.pending_name
                and not state.name_confirmation_ready and state.profile_status == "anonymous"
                and state.safety_severity == "none" and state.substate == "exhibition_name_confirmation_started"
                and session_id not in owner._background_queued):
            return False
        pipeline = owner.ingress.get(session_id)
        current = getattr(pipeline, "_canonical_private_owner", None)
        question = getattr(current, "confirmation_origin", None)
        if question:
            return (pipeline.active and question[0] is state and question[1:] == (state.state_version, state.playback_lease)
                    and current.lifecycle_current())
        # The lease is reserved before the cleanup coroutine runs. Allow
        # the same VAD to finish while that coroutine is still being queued.
        sequence = state.last_sequence_by_source.get("uart_audio")
        if sequence is None:
            return False
        active = self._active_safety_prefix(owner, session_id, sequence, self._session_epochs.get(session_id, 0))
        return bool(active and getattr(active[1], "live_menu_input", False))

    def _voice_safety_handoff(self, owner, session_id, boundary):
        """Keep exactly one already-admitted successor for safety, not for the next answer."""
        from .s2s import LocalS2SPipeline
        sequence, epoch, scope = boundary
        if (owner is not self.s2s_audio or not isinstance(owner, LocalS2SPipeline)
                or self._session_epochs.get(session_id, 0) != epoch):
            return None, False
        state = self.canonical_runtime.sessions.get(session_id)
        story_origin = (getattr(state, "_story_memory_owner", None)
                        if scope == "native_voice" and state and state.mode == "personal_story_generating" else None)
        queued = owner._background_queued.get(session_id)
        if queued is not None:
            review = getattr(queued, "_safety_review_owner", None)
            if (review and review[0] > sequence and review[1] == epoch
                    and review[3] == scope and review[2]()):
                if story_origin is not None:
                    queued._speech_story_safety = story_origin, review[2]
                return queued, False
            return None, False

        active = self._active_safety_prefix(owner, session_id, sequence, epoch, scope)
        if active is None:
            return None, False
        pipeline, original, origin = active

        # cancel_output preserves this active VAD and increments its generation.
        # Keep the older episode's physical identity, never its ordinary authority.
        generation = origin[2] + 1
        def safety_only():
            return False
        safety_only.safety_only_prefix = True
        safety_only.story_safety_origin = story_origin
        if (scope == "guest_name" and state and state.pending_name
                and getattr(original, "live_menu_input", False)):
            safety_only.confirmation_origin = (state, state.state_version, state.playback_lease)
        safety_only.admitted_mode = original.admitted_mode
        safety_only.physical_safety_prefix = scope == "native_voice"
        safety_only.capture_current = original.capture_current
        safety_only.capture_lifetime = lambda: original.lifecycle_current() and original.capture_current()
        safety_only.lifecycle_current = lambda: (
            owner is self.s2s_audio and owner.generations.get(session_id, 0) == generation
            and safety_only.capture_lifetime())
        pipeline._canonical_private_owner = safety_only
        return None, True

    def physical_safety_prefix(self, sid):
        """A continuation receipt for an active VAD, never a new listener."""
        state = self.canonical_runtime.sessions.get(sid)
        ingress = getattr(self.s2s_audio, "ingress", {}).get(sid)
        guard = getattr(ingress, "_canonical_private_owner", None)
        if (state is not None and state.audio_open and state.handset == "up" and not state.interaction_idle
                and state.mode != "safety_stop" and ingress is not None and ingress.active
                and getattr(guard, "physical_safety_prefix", False) and guard.lifecycle_current()):
            return guard
        return None

    def _same_story_safety_pending(self, sid, state):
        """A renderer becoming ready is not a second input-ownership change."""
        from .s2s import LocalS2SPipeline
        source = self.s2s_audio
        story_origin = getattr(state, "_story_memory_owner", None)
        if story_origin is None or not isinstance(source, LocalS2SPipeline):
            return False
        pending = [task for task in (source.pending_tasks.get(sid), source._background_queued.get(sid))
                   if task is not None and not task.done()]
        ingress = source.ingress.get(sid)
        if ingress is not None and (ingress.active or ingress._vad_pending or ingress._pre_roll):
            guard = getattr(ingress, "_canonical_private_owner", None)
            return (not pending and ingress.active and getattr(guard, "story_safety_origin", None) is story_origin
                    and getattr(guard, "physical_safety_prefix", False) and guard.lifecycle_current())
        if len(pending) != 1:
            return False
        receipt = getattr(pending[0], "_speech_story_safety", None)
        return bool(receipt and receipt[0] is story_origin and receipt[1]())

    def _decoded_safety_lifetime(self, sid, owner, capture_lifetime):
        """Same visit only, after one exact-generation decode."""
        state = self.canonical_runtime.sessions.get(sid)
        return lambda: (state is not None and self.canonical_runtime.sessions.get(sid) is state
            and state.audio_open and state.handset == "up" and not state.interaction_idle
            and state.mode != "safety_stop" and owner is self.s2s_audio and capture_lifetime())

    async def _cancel_audio_owner(self, owner: Any, session_id: str, *, operation: str,
                                  ownership_guard: Callable[[], bool] | None = None,
                                  cleanup_tasks: set[asyncio.Task[Any]] | None = None,
                                  preserve_capture: bool = False,
                                  safety_boundary=None, button_navigation=False) -> dict[str, Any]:
        """Bound provider cleanup so HID/reset cannot be held by native audio I/O."""
        cancel_session = getattr(owner, "cancel_output" if preserve_capture else "cancel_session", None)
        if not callable(cancel_session):
            return {"status": "unavailable", "operation": operation, "session_id": session_id}
        game_audio_waits = tuple(token for token, wait in self._game_audio_waits.items()
            if owner is self.s2s_audio and wait["owner"][0] == session_id)
        captured_lease = self._active_audio.get(session_id)
        def cleanup_current():
            # A transition can queue a new recording without a new revision
            # after its old provider exceeded the cleanup deadline.
            return (self._active_audio.get(session_id) is captured_lease
                and (ownership_guard is None or ownership_guard()))
        async def cancel_owned() -> None:
            # The cancellation task can start after a newer event has run.
            # Check authority in that task before touching the shared owner.
            if cleanup_current():
                if button_navigation:
                    from .s2s import LocalS2SPipeline
                    if isinstance(owner, LocalS2SPipeline) and owner.finish_native_review(session_id):
                        # The response engine has already been stopped separately.
                        return
                safety_review_turn = None
                if safety_boundary is not None:
                    safety_review_turn, keep_prefix = self._voice_safety_handoff(owner, session_id, safety_boundary)
                    if keep_prefix:
                        await owner.cancel_output(session_id, ownership_guard=cleanup_current)
                        return
                if safety_review_turn is not None and "safety_review_turn" in inspect.signature(cancel_session).parameters:
                    await cancel_session(session_id, ownership_guard=cleanup_current, safety_review_turn=safety_review_turn)
                elif "ownership_guard" in inspect.signature(cancel_session).parameters:
                    await cancel_session(session_id, ownership_guard=cleanup_current)
                else:
                    await cancel_session(session_id)

        task = asyncio.create_task(
            cancel_owned(),
            name=f"mishka-audio-cancel-{operation}-{session_id}",
        )
        if cleanup_tasks is not None:
            cleanup_tasks.add(task)
        timeout = self.audio_cleanup_timeout_seconds
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            # Do not let a late cleanup for the old physical session cancel a
            # new session that reuses the same session id. Native PortAudio
            # work may remain shielded inside the provider, but its owner
            # coroutine must stop carrying this session's cancellation intent.
            if not task.done():
                task.cancel()
            task.add_done_callback(self._consume_detached_audio_cancel)
            diagnostic = {
                "kind": "audio_owner_cleanup_timeout",
                "session_id": session_id,
                "operation": operation,
                "timeout_s": timeout,
            }
            self.audio_runtime_diagnostics.append(diagnostic)
            logger.warning("audio owner cleanup timed out; continuing reset", extra=diagnostic)
            return {**diagnostic, "status": "timed_out"}
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            task.add_done_callback(self._consume_detached_audio_cancel)
            raise
        except Exception as exc:
            diagnostic = {
                "kind": "audio_owner_cleanup_failed",
                "session_id": session_id,
                "operation": operation,
                "exception_type": type(exc).__name__,
                "detail": type(exc).__name__,
            }
            self.audio_runtime_diagnostics.append(diagnostic)
            logger.warning("audio owner cleanup failed; continuing reset: %s", diagnostic["detail"])
            return {**diagnostic, "status": "failed"}
        finally:
            if any(token in self._game_audio_waits for token in game_audio_waits):
                self._sync_game_timer(session_id)
        return {"status": "completed", "operation": operation, "session_id": session_id}

    async def _cleanup_session_resources(self, session_id: str, *, identity_request: dict[str, Any] | None = None,
                                         cleanup_tasks: set[asyncio.Task[Any]] | None = None,
                                         preserve_public_story_transfer: bool = False) -> dict[str, Any]:
        """Idempotently release all application-owned resources for a session."""
        revision = self._session_revisions.get(session_id, 0)
        epoch = self._session_epochs.get(session_id, 0)
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        audio_owner = self.s2s_audio if self.s2s_audio is not None else self.bounded_s2s

        def still_current() -> bool:
            current = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
            return (self._session_revisions.get(session_id, 0) == revision
                    and self._session_epochs.get(session_id, 0) == epoch
                    and current is state)

        # All direct mutations revoke the captured owner's resources before
        # yielding. A later accepted card/call owns whatever it installs next.
        self._cancel_owned_text(session_id)
        if not preserve_public_story_transfer:
            self._drop_public_story_transfer(session_id)
        self._drop_identity_owner(session_id)
        if identity_request is not None:
            self._identity_requests[session_id] = identity_request
        self._discard_private_welcome(session_id)
        self._drop_engagement(session_id, keys=True)
        if state is not None and state.game_engine_state is not None and state.game_engine_state.seven_exit_phase != 'idle':
            state.game_engine_state = cancel_exit_gesture(state.game_engine_state)
        self._cancel_game_timer(session_id)
        self._drop_game_audio_waits(session_id)
        # Resource cleanup can retain canonical admission history. Keep its
        # producer sequences monotonic until a full canonical session reset.
        self._cancel_welcome_timer(session_id)
        self._cancel_menu_tutorial(session_id)
        self._cancel_menu_repeat_timer(session_id)
        self._cancel_lighting_wave(session_id)
        self._invalidate_audio_lease(session_id)
        self._last_audio_ack_at.pop(session_id, None)
        completion_cleanup = await self._cancel_audio_completions(session_id, operation="session_cleanup")
        if not still_current():
            return {"session_id": session_id, "cleanup_stale": True, "audio_completion_cleanup": completion_cleanup}
        owner_cleanup = {"status": "completed"}
        if audio_owner is not None:
            owner_cleanup = await self._cancel_audio_owner(audio_owner, session_id, operation="session_cleanup",
                                           ownership_guard=still_current, cleanup_tasks=cleanup_tasks)
            if not still_current():
                return {"session_id": session_id, "cleanup_stale": True, "audio_completion_cleanup": completion_cleanup}
        snapshot = self.resource_snapshot()
        snapshot["session_id"] = session_id
        snapshot["audio_completion_cleanup"] = completion_cleanup
        snapshot["audio_owner_cleanup"] = owner_cleanup
        return snapshot

    async def expire_idle_sessions(self, now: float | None = None) -> list[dict[str, Any]]:
        """End abandoned sessions and drain their RAM/audio ownership."""
        self.expire_dialogue_memory()
        if self.idle_timeout_seconds is None:
            return []
        current_time = self.now() if now is None else float(now)
        expired: list[dict[str, Any]] = []
        for session in self._iter_sessions():
            if session.session_id in self._engagement_owners:
                continue
            if session.state in {Lifecycle.IDLE, Lifecycle.ENDED} or not session.started_at:
                continue
            last_activity = session.last_activity_at or session.started_at
            if current_time - last_activity < self.idle_timeout_seconds:
                continue
            if self._session_has_active_work(session.session_id):
                continue
            self._revoke_local_profile(session.session_id)
            cleanup_result = await self._cleanup_session_resources(session.session_id)
            if cleanup_result.get("cleanup_stale"):
                continue
            state = self.canonical_runtime.sessions.get(session.session_id)
            if state is not None and state.mode == "safety_stop":
                # A local stop ends through physical hangup or operator reset.
                continue
            outputs = self._end(session, "idle_timeout", session.last_sequence)
            self.sessions.save(session)
            self._idle_expiration_count += 1
            cleanup = self.resource_snapshot()
            cleanup["session_id"] = session.session_id
            report = {"session_id": session.session_id, "reason": "idle_timeout",
                      "idle_seconds": round(max(0.0, current_time - last_activity), 3),
                      "cleanup": cleanup, "outputs": outputs}
            self._last_idle_cleanup = report
            expired.append(report)
        return expired

    async def start_idle_monitor(self) -> None:
        if self.idle_timeout_seconds is None or self._idle_monitor_task is not None:
            return
        interval = min(30.0, max(0.5, self.idle_timeout_seconds / 4.0))

        async def monitor() -> None:
            while True:
                try:
                    await self.expire_idle_sessions()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.runtime_status["idle_monitor_error"] = type(exc).__name__
                await asyncio.sleep(interval)

        self._idle_monitor_task = asyncio.create_task(monitor(), name="mishka-idle-session-monitor")

    async def stop_idle_monitor(self) -> None:
        task, self._idle_monitor_task = self._idle_monitor_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _watchdog_engine(self) -> Any:
        manager = self._watchdog_runtime_manager or self.runtime_manager
        return getattr(manager, "engine", None) or self.bounded_s2s

    def _watchdog_record(self, event: dict[str, Any]) -> None:
        self.runtime_status["last_watchdog_event"] = dict(event)
        metrics = self.metrics or getattr(self._watchdog_engine(), "metrics", None)
        recorder = getattr(metrics, "record_watchdog_event", None)
        if callable(recorder):
            recorder(event)

    async def start_watchdog(self, lifecycle: Any = None, runtime_manager: Any = None) -> bool:
        """Start one internal watchdog loop; repeated calls are idempotent."""
        if self._watchdog_task is not None and not self._watchdog_task.done():
            return False
        self._watchdog_lifecycle = lifecycle
        self._watchdog_runtime_manager = runtime_manager or self.runtime_manager
        self._watchdog_task = asyncio.create_task(self._watchdog_loop(), name="mishka-stale-watchdog")
        return True

    async def stop_watchdog(self) -> None:
        task, self._watchdog_task = self._watchdog_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._watchdog_lifecycle = None
        self._watchdog_runtime_manager = None
        self._watchdog_cooldown_until.clear()

    @staticmethod
    def _watchdog_session_id(condition_key: str) -> str | None:
        return condition_key.split(":", 1)[1] if ":" in condition_key else condition_key

    async def watchdog_check_once(self) -> dict[str, Any]:
        """Run one bounded check and safely clean confirmed stale ownership."""
        now = self.monotonic_now()
        lifecycle = self._watchdog_lifecycle
        engine = self._watchdog_engine()
        pipeline = getattr(self._watchdog_runtime_manager or self.runtime_manager, "audio_pipeline", None) or self.s2s_audio
        source_metrics = getattr(engine, "metrics", None)
        metrics = self.metrics or source_metrics
        tasks = dict(getattr(engine, "task_started_at", {}))
        tasks.update({f"pending:{key}": value for key, value in getattr(pipeline, "pending_started_at", {}).items()})
        tasks.update({f"completion:{key}": value for key, value in self._audio_completion_started_at.items()})
        playback = dict(getattr(source_metrics, "active_playback", {}))
        queue_generations: dict[str, tuple[Any, Any]] = {}
        current_tokens = getattr(getattr(engine, "cancel", None), "tokens", {})
        for session_id, queue in getattr(engine, "active_queues", {}).items():
            queue_generations[session_id] = (getattr(queue, "token", None), current_tokens.get(session_id))
        try:
            check = metrics.watchdog_check(
                now, tasks=tasks, playback=playback,
                max_age_s=self.watchdog_stale_after_seconds,
                queue_generations=queue_generations, record=False,
            ) if metrics is not None and hasattr(metrics, "watchdog_check") else {
                "stale_tasks": [], "stale_playback": [], "stale_queue_generations": [],
            }
        except Exception as exc:
            state = lifecycle.snapshot() if lifecycle is not None else {}
            event = {"at_monotonic": now, "condition": "watchdog_check_exception",
                     "session_id": None, "generation": state.get("generation"),
                     "action": "observe", "outcome": "check_failed",
                     "error": type(exc).__name__,
                     "lifecycle_state": state.get("state")}
            self._watchdog_record(event)
            if lifecycle is not None and hasattr(lifecycle, "observe_noncritical"):
                lifecycle.observe_noncritical("watchdog_check_failed", {"error": event["error"]})
            logger.warning("watchdog check failed; continuing without lifecycle degradation: %s", event["error"])
            return {"stale_tasks": [], "stale_playback": [], "stale_queue_generations": [], "error": event["error"]}
        conditions = (
            [("stale_task", key) for key in check.get("stale_tasks", [])]
            + [("stale_playback", key) for key in check.get("stale_playback", [])]
            + [("generation_mismatch", key) for key in check.get("stale_queue_generations", [])]
        )
        if not conditions:
            state = lifecycle.snapshot() if lifecycle is not None else {}
            self._watchdog_record({"at_monotonic": now, "condition": "clean",
                                   "session_id": None, "generation": state.get("generation"),
                                   "action": "none", "outcome": "ok",
                                   "lifecycle_state": state.get("state")})
            return check
        for condition, key in conditions:
            session_id = self._watchdog_session_id(str(key))
            cooldown_key = (condition, session_id)
            if now < self._watchdog_cooldown_until.get(cooldown_key, 0.0):
                continue
            self._watchdog_cooldown_until[cooldown_key] = now + self.watchdog_cooldown_seconds
            action, outcome, error = "none", "detected", None
            try:
                if session_id:
                    self._revoke_local_profile(session_id)
                    await self._cleanup_session_resources(session_id)
                    action, outcome = "session_cleanup", "cleaned"
                elif lifecycle is not None:
                    lifecycle.observe_noncritical("watchdog_" + condition, {"key": key})
                    action, outcome = "observe", "noncritical"
                    logger.warning("watchdog observed noncritical condition=%s key=%s", condition, key)
            except Exception as exc:
                error = type(exc).__name__
                action, outcome = "observe", "cleanup_failed"
                if lifecycle is not None:
                    lifecycle.observe_noncritical("watchdog_cleanup_failed", {"condition": condition, "session_id": session_id, "error": error})
                logger.warning("watchdog cleanup failed; continuing without degrading runtime: %s", error)
            state = lifecycle.snapshot() if lifecycle is not None else {}
            event = {"at_monotonic": now, "condition": condition, "session_id": session_id,
                     "generation": state.get("generation"), "action": action,
                     "outcome": outcome, "lifecycle_state": state.get("state")}
            if error:
                event["error"] = error
            self._watchdog_record(event)
        return check

    async def _watchdog_loop(self) -> None:
        while True:
            try:
                await self.watchdog_check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                now = self.monotonic_now()
                state = self._watchdog_lifecycle.snapshot() if self._watchdog_lifecycle is not None else {}
                self._watchdog_record({"at_monotonic": now, "condition": "watchdog_loop_exception",
                                       "session_id": None, "generation": state.get("generation"),
                                       "action": "observe", "outcome": "loop_survived",
                                       "lifecycle_state": state.get("state"),
                                       "error": type(exc).__name__})
            await asyncio.sleep(self.watchdog_interval_seconds)

    def resource_snapshot(self) -> dict[str, Any]:
        base = dict(self.bounded_s2s.resource_snapshot()) if self.bounded_s2s is not None and hasattr(self.bounded_s2s, "resource_snapshot") else {}
        active_sessions = sum(1 for session in self._iter_sessions() if session.state not in {Lifecycle.IDLE, Lifecycle.ENDED})
        context_chars = sum(sum(len(user) + len(response) for user, response in getattr(context, "history", ())) for context in self.conversation_contexts.values())
        base.update({"application_active_sessions": active_sessions, "session_contexts": len(self.conversation_contexts),
                     "history_chars": context_chars, "idle_expirations": self._idle_expiration_count,
                     "last_idle_cleanup": self._last_idle_cleanup,
                     "generation_registry": len(getattr(self.s2s_audio, "generations", {})) if self.s2s_audio is not None else 0,
                     "audio_completion_registry": sum(len(tasks) for tasks in self._audio_completions.values()),
                     "audio_completion_sessions": len(self._audio_completions),
                     "audio_completion_diagnostics": list(self._audio_completion_diagnostics),
                     "audio_hook_counters": dict(self._audio_hook_counters),
                     "last_audio_cleanup": self._last_audio_cleanup,
                     "audio_runtime_diagnostics": list(self.audio_runtime_diagnostics)})
        for name, owner in (('asr_async_owners', self.s2s_audio),
                            ('input_safety_async_owners', self.safety_classifier),
                            ('output_validation_async_owners', getattr(self.bounded_s2s, 'response_validator', None)),
                            ('activity_request_async_owners', getattr(self.bounded_s2s, 'activity_request_gate', None))):
            snapshot = getattr(owner, 'native_worker_snapshot', None)
            if callable(snapshot):
                base[name] = snapshot()
        return base

    def _cancel_menu_tutorial(self, session_id: str) -> None:
        task = self._menu_tutorial_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _cancel_lighting_wave(self, session_id: str) -> None:
        task = self._lighting_wave_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
        # CanonicalRuntime keeps the last sequence per source for the whole
        # session. Keep this counter monotonic when replacing/canceling a
        # wave, otherwise the next completion is rejected as stale.

    def _schedule_lighting_wave_completion(
        self, session_id: str, token: int, event_type: str, delay_ms: int,
    ) -> None:
        self._cancel_lighting_wave(session_id)
        sequence = self._lighting_wave_sequences.get(session_id, 0) + 1
        self._lighting_wave_sequences[session_id] = sequence
        record_owner = self.sessions.get(session_id)
        state_owner = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None

        async def complete() -> None:
            try:
                await asyncio.sleep(max(0.0, float(delay_ms) / 1000.0))
                if (event_type == "ExhibitionMenuWaveComplete"
                        and self._menu_tour_continuation_owner(session_id) is not None):
                    # Only an utterance already captured under the completed tour
                    # may finish before the repeat question claims a new lease.
                    config = self.s2s_audio.config
                    budget = (config.max_speech_ms / 1000 + config.stt_timeout_s
                              + float(getattr(self.safety_classifier, "timeout_s", 4.)) + 1.)
                    deadline = asyncio.get_running_loop().time() + budget
                    while (self._menu_tour_continuation_owner(session_id) is not None
                           and asyncio.get_running_loop().time() < deadline):
                        current_record = self.sessions.get(session_id)
                        current_state = self.canonical_runtime.sessions.get(session_id)
                        if (current_record is not record_owner or current_record.cancellation_token != token
                                or current_state is not state_owner or current_state.mode != "exhibition_menu_wave"):
                            return
                        await asyncio.sleep(.05)
                state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
                record = self.sessions.get(session_id)
                if state is None or record is None or record.cancellation_token != token:
                    return
                if event_type == "StoryChoiceWaveComplete" and (
                        state is not state_owner or state.mode != "fixed_story_choice_wave"
                        or self._lighting_wave_tasks.get(session_id) is not asyncio.current_task()):
                    return
                next_sequence = self._lighting_wave_sequences.get(session_id, 0) + 1
                self._lighting_wave_sequences[session_id] = next_sequence
                await self._receive_canonical_event(Event(
                    event_type, session_id, next_sequence, self.now(),
                    "canonical_lighting_wave", {"token": token},
                    f"lighting-wave:{session_id}:{sequence}:{event_type}",
                    self.monotonic_now(),
                ))
            except asyncio.CancelledError:
                return
            finally:
                if self._lighting_wave_tasks.get(session_id) is asyncio.current_task():
                    self._lighting_wave_tasks.pop(session_id, None)

        if not self.background_scheduler:
            return
        self._lighting_wave_tasks[session_id] = asyncio.create_task(
            complete(), name=f"mishka-lighting-wave-{session_id}"
        )

    def _schedule_menu_tutorial_steps(self, session_id: str, token: int, duration_ms: int) -> None:
        self._cancel_menu_tutorial(session_id)
        sequence = self._menu_tutorial_sequences.get(session_id, 0) + 1
        self._menu_tutorial_sequences[session_id] = sequence

        owner = (self._active_audio.get(session_id) or {}).get("playback_lease")
        started_at = self.monotonic_now()

        async def advance() -> None:
            try:
                for button, phase, offset_ms in EXHIBITION_MENU_PHASE_TIMINGS_MS:
                    deadline = started_at + float(offset_ms) / 1000.0
                    await asyncio.sleep(max(0.0, deadline - self.monotonic_now()))
                    state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
                    record = self.sessions.get(session_id)
                    if (state is None or record is None or record.cancellation_token != token
                            or state.playback_lease != owner or state.active_audio_id != "PHRASE_008"
                            or not state.audio_open):
                        return
                    if state.mode in {"root_menu", "menu_ready"}:
                        elements = {element for b in range(1, button + int(phase == "full"))
                                    for element in BUTTON_ELEMENTS[b]}
                        if phase == "digit":
                            elements.add(BUTTON_DIGIT_ELEMENTS[button][1])
                        self.led.set_elements(tuple(LightingCommand(i, int(i in elements), 0)
                                                    for i in LIGHTING_ELEMENT_IDS))
                        continue
                    if state.mode not in {"exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"}:
                        return
                    next_sequence = self._menu_tutorial_sequences.get(session_id, 0) + 1
                    self._menu_tutorial_sequences[session_id] = next_sequence
                    await self._receive_canonical_event(Event(
                        "MenuTutorialStep", session_id, next_sequence, self.now(),
                        "canonical_menu_tutorial_clock",
                        {"button": button, "phase": phase, "token": token},
                        f"menu-tutorial:{session_id}:{sequence}:{button}:{phase}",
                        self.monotonic_now(),
                    ))
            except asyncio.CancelledError:
                return
            finally:
                if self._menu_tutorial_tasks.get(session_id) is asyncio.current_task():
                    self._menu_tutorial_tasks.pop(session_id, None)

        if not self.background_scheduler:
            return
        self._menu_tutorial_tasks[session_id] = asyncio.create_task(
            advance(), name=f"mishka-menu-tutorial-{session_id}"
        )

    def _game_speech_check_owner(self, session_id: str) -> tuple | None:
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        engine = state.game_engine_state if state is not None else None
        if state is None or state.mode != "game_active" or not state.interaction_open or engine is None:
            return None
        return (session_id, id(state), self._session_epochs.get(session_id, 0), engine.run_id, engine.round_generation)

    def _onboarding_question_capture_scope(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        question = {'exhibition_age_prompt': ('PHRASE_108', 'exhibition_age_selection'),
                    'exhibition_menu_repeat_prompt': ('PHRASE_009', 'exhibition_menu_repeat_listen')}.get(getattr(state, 'mode', None))
        lease = self._active_audio.get(session_id)
        if (question is None or not state.audio_open or state.safety_severity != 'none'
                or state.active_audio_id != question[0] or not state.playback_lease or lease is None
                or lease.get('content_id') != question[0] or lease.get('playback_lease') != state.playback_lease):
            return None
        return (id(state), state.mode, question[0], state.playback_lease, id(lease), state.state_version,
                self._session_epochs.get(session_id, 0), self._profile_context_generations.get(session_id, 0),
                getattr(state, '_navigation_epoch', 0), question[1])

    def _onboarding_question_capture_current(self, session_id, origin):
        if origin is None or self.canonical_runtime.sessions.get(session_id) is not origin[0]:
            return False
        state, scope = origin
        if self._onboarding_question_capture_scope(session_id) == scope:
            return True
        receipt = getattr(state, '_onboarding_question_completed', None)
        return bool(receipt and receipt == (scope, state.state_version, getattr(state, '_navigation_epoch', 0))
            and state.mode == scope[9] and state.audio_open and state.safety_severity == 'none'
            and self._session_epochs.get(session_id, 0) == scope[6]
            and self._profile_context_generations.get(session_id, 0) == scope[7]
            and state.active_audio_id is None and state.playback_lease is None
            and self._active_audio.get(session_id) is None)

    def _repeat_guide_capture_scope(self, session_id, state, guard):
        marker = getattr(guard, 'repeat_menu_capture', None)
        if (marker is None or state.handset != 'up' or not state.interaction_open
                or state.interaction_idle or not guard.capture_current()):
            return None
        scope = self._onboarding_question_capture_scope(session_id)
        if scope is None:
            terminal = getattr(state, '_onboarding_question_completed', None)
            scope = terminal[0] if terminal else None
        if (scope is not None and scope[1:3] == ('exhibition_menu_repeat_prompt', 'PHRASE_009')
                and self._onboarding_question_capture_current(session_id, (state, scope))):
            return scope, marker
        return None

    def _menu_tour_capture_scope(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        lease = self._active_audio.get(session_id)
        if state is None or not state.audio_open or state.safety_severity != 'none':
            return None
        if (state.mode == 'exhibition_menu_wave' and state.active_audio_id is None
                and state.playback_lease is None and lease is None):
            # The child may begin answering after the spoken tour has finished.
            return (id(state), state.mode, None, None, self._session_epochs.get(session_id, 0),
                    self._profile_context_generations.get(session_id, 0),
                    getattr(state, '_navigation_epoch', 0), state.state_version)
        if (state.mode not in {'exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'}
                or state.active_audio_id != 'PHRASE_008' or not state.playback_lease
                or lease is None or lease.get('content_id') != 'PHRASE_008'
                or lease.get('playback_lease') != state.playback_lease):
            return None
        return (id(state), state.mode, state.playback_lease, id(lease),
                self._session_epochs.get(session_id, 0),
                self._profile_context_generations.get(session_id, 0), getattr(state, '_navigation_epoch', 0))

    def _menu_tour_owns_capture(self, session_id, owner, *, prefix_only=False):
        ingress = getattr(self.s2s_audio, 'ingress', {}).get(session_id)
        if (ingress is not None and getattr(ingress, '_canonical_private_owner', None) is owner
                and ingress.active):
            return True
        return not prefix_only and any(not task.done()
            and getattr(task, '_canonical_ingress_guard', None) is owner
            for task in self._audio_completions.get(session_id, ()))

    def _menu_tour_capture_current(self, session_id, origin):
        if origin is None or self.canonical_runtime.sessions.get(session_id) is not origin[0]:
            return False
        state, scope = origin
        if self._menu_tour_capture_scope(session_id) == scope:
            return True
        receipt = getattr(state, '_menu_tour_audio_completed', None)
        owner = receipt['owner']() if receipt else None
        return bool(receipt and receipt['scope'] == scope and owner is not None
            and state.mode == 'exhibition_menu_wave' and state.audio_open and state.safety_severity == 'none'
            and state.state_version == receipt['version']
            and getattr(state, '_navigation_epoch', 0) == receipt['navigation']
            and self._session_epochs.get(session_id, 0) == scope[4]
            and self._profile_context_generations.get(session_id, 0) == scope[5]
            and state.active_audio_id is None and state.playback_lease is None
            and self._active_audio.get(session_id) is None
            and self._menu_tour_owns_capture(session_id, owner))

    def _menu_tour_capture_candidate(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        scope = self._menu_tour_capture_scope(session_id)
        if scope is None:
            return None
        ingress = getattr(self.s2s_audio, 'ingress', {}).get(session_id)
        owners = [getattr(ingress, '_canonical_private_owner', None)]
        owners.extend(getattr(task, '_canonical_ingress_guard', None)
            for task in self._audio_completions.get(session_id, ()) if not task.done())
        for owner in owners:
            origin = getattr(owner, 'menu_tour_capture_origin', None)
            if (origin is not None and origin[0] is state and origin[1] == scope
                    and self._menu_tour_owns_capture(session_id, owner) and owner()):
                return owner, scope
        return None

    def _menu_tour_continuation_owner(self, session_id, *, prefix_only=False):
        state = self.canonical_runtime.sessions.get(session_id)
        receipt = getattr(state, '_menu_tour_audio_completed', None)
        owner = receipt['owner']() if receipt else None
        if (owner is not None
            and getattr(owner, 'lifecycle_current', lambda: False)()
            and getattr(owner, 'capture_current', lambda: False)()
            and self._menu_tour_capture_current(session_id, getattr(owner, 'menu_tour_capture_origin', None))
                and self._menu_tour_owns_capture(session_id, owner, prefix_only=prefix_only)):
            return owner
        if state is not None and state.mode == 'exhibition_menu_wave':
            candidate = self._menu_tour_capture_candidate(session_id)
            if candidate is not None and self._menu_tour_owns_capture(session_id, candidate[0], prefix_only=prefix_only):
                return candidate[0]
        return None

    def _root_menu_capture_current(self, session_id, state, origin):
        if origin is None or self.canonical_runtime.sessions.get(session_id) is not state:
            return False
        version, mode, content, lease, app_lease, epoch, profile, navigation = origin
        return bool(mode in {'root_menu', 'menu_ready'} and content in {'PHRASE_008', 'SECTION_ROOT'}
            and state.mode == mode and state.audio_open and state.safety_severity == 'none'
            and self._session_epochs.get(session_id, 0) == epoch
            and self._profile_context_generations.get(session_id, 0) == profile
            and getattr(state, '_navigation_epoch', 0) == navigation
            and getattr(state, '_root_menu_audio_completed', None) == (*origin, version + 1)
            and state.state_version == version + 1
            and state.active_audio_id is None and state.playback_lease is None
            and self._active_audio.get(session_id) is None)

    def _catalogue_voice_scope(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        descriptor = state.scene_menu_descriptor if state is not None else {}
        if (state is None or state.mode not in {'game_menu','fixed_story_menu','personal_story_theme'} or not state.interaction_open
                or state.safety_severity != 'none' or state.scene_menu_refresh_required
                or state.scene_menu_active != state.mode or descriptor.get('scene') != state.mode
                or not descriptor.get('items')):
            return None
        # Capture owns this committed entry, not asset authorization. Selection
        # still verifies the exact asset; paging keeps named choices current.
        story_page = None
        if state.mode == 'personal_story_theme':
            # A replacement question or menu entry must not revive old PCM.
            story_page = (getattr(state, '_personal_story_menu_generation', 0),
                self._profile_context_generations.get(session_id, 0), descriptor.get('page'),
                descriptor.get('page_count'), tuple(descriptor.get('buttons', ())),
                tuple((item.get('slot'), item.get('id'), item.get('title')) for item in descriptor['items']),
                descriptor.get('spoken_text'))
        return (id(state), self._session_epochs.get(session_id, 0), state.mode, state.scene_menu_generation, state.profile_ref,
                state.identity_request_id, state.age_band,
                id(self.canonical_runtime.stories) if state.mode == 'fixed_story_menu' else None, story_page)

    def _finish_game_audio_wait(self, wait) -> None:
        if wait is not None and self._game_audio_waits.pop(wait["token"], None) is wait:
            if getattr(wait["pipeline"], "_canonical_game_audio_wait", None) is wait:
                wait["pipeline"]._canonical_game_audio_wait = None
            self._sync_game_timer(wait["owner"][0])

    def _drop_game_audio_waits(self, session_id) -> None:
        for token, wait in tuple(self._game_audio_waits.items()):
            if wait["owner"][0] == session_id:
                self._game_audio_waits.pop(token, None)
                if getattr(wait["pipeline"], "_canonical_game_audio_wait", None) is wait:
                    wait["pipeline"]._canonical_game_audio_wait = None

    @contextlib.contextmanager
    def _game_audio_wait(self, session_id, pipeline, guard, *, decoding=False):
        owner = self._game_speech_check_owner(session_id)
        wait = None
        if pipeline is not None and owner is not None and self._game_voice_scope(session_id) is not None and guard is not None and guard():
            prior = getattr(pipeline, "_canonical_game_audio_wait", None)
            if (not decoding and pipeline.active and prior is not None and self._game_audio_waits.get(prior["token"]) is prior
                    and prior["owner"] == owner and prior["guard"]()):
                wait = prior
            else:
                config = self.s2s_audio.config
                wait = {"token": object(), "owner": owner, "pipeline": pipeline, "guard": guard,
                        "deadline": self.monotonic_now() + (0 if decoding else config.max_speech_ms / 1000) + config.stt_timeout_s,
                        "completion": None}
                self._game_audio_waits[wait["token"]] = wait
                pipeline._canonical_game_audio_wait = wait
            self._sync_game_timer(session_id)
        failed = True
        try:
            yield wait
            failed = False
        finally:
            # Silence/pre-roll never holds a reminder. A confirmed onset may
            # span uploads, but its fixed wall deadline survives every frame.
            if wait is not None and (failed or not (wait["completion"] is not None or
                    (not decoding and pipeline.active and getattr(pipeline, "_canonical_game_audio_wait", None) is wait))):
                self._finish_game_audio_wait(wait)

    def _game_audio_wait_deadline(self, session_id, owner):
        deadlines = []
        for token, wait in tuple(self._game_audio_waits.items()):
            if wait["owner"][0] != session_id:
                continue
            if (wait["owner"] != owner or self.s2s_audio.ingress.get(session_id) is not wait["pipeline"]
                    or not wait["guard"]()):
                self._game_audio_waits.pop(token, None)
                if getattr(wait["pipeline"], "_canonical_game_audio_wait", None) is wait:
                    wait["pipeline"]._canonical_game_audio_wait = None
            else:
                deadlines.append(wait["deadline"])
        return max(deadlines) if deadlines else None

    def _current_game_timer_scope(self, session_id: str) -> tuple | None:
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        engine = state.game_engine_state if state is not None else None
        owner = self._game_speech_check_owner(session_id)
        audio_wait = self._game_audio_wait_deadline(session_id, owner)
        if (state is None or state.mode != "game_active" or state.substate == "game_exit_confirmation"
                or engine is None or not engine.run_id or game_deadline(engine) is None):
            return None
        deadline = game_deadline(engine)
        wakeup = deadline
        if engine.seven_exit_phase != 'idle':
            return (self._session_epochs.get(session_id, 0), engine.run_id, engine.round_generation,
                    engine.timer_generation, deadline, engine.seven_gesture_generation, wakeup)
        # Do not let a slow, still-owned spoken reward swallow the next
        # sequence instruction. Exit holds retain their independent clock.
        if state.audio_open and repeat_praise_pending(state):
            return None
        speech_wait = owner is not None and owner in self._game_speech_checks.values()
        if speech_wait or audio_wait is not None:
            mechanics = []
            if engine.phase == "demonstrate" and engine.demonstration_deadline is not None:
                mechanics.append(engine.demonstration_deadline)
            if engine.game_id == "hold_light" and engine.phase == "playing" and not engine.hold_ready:
                started = dict(engine.down_times).get(engine.target)
                if started is not None and engine.target in engine.held:
                    mechanics.append(started + engine.hold_seconds)
            if not speech_wait:
                mechanics.append(max(deadline, audio_wait))
            if not mechanics:
                return None
            # A suppressed earlier hint must not hide a later mechanic deadline.
            wakeup = min(mechanics)
        if engine.game_id == "word_game" and state.active_audio_id:
            return None
        return (self._session_epochs.get(session_id, 0), engine.run_id, engine.round_generation,
                engine.timer_generation, deadline, engine.seven_gesture_generation, wakeup)

    def _cancel_game_timer(self, session_id: str) -> None:
        self._game_timer_scopes.pop(session_id, None)
        task = self._game_timer_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _sync_game_timer(self, session_id: str) -> None:
        scope = self._current_game_timer_scope(session_id)
        if scope is not None and self._game_timer_scopes.get(session_id) == scope:
            return
        self._cancel_game_timer(session_id)
        if scope is None:
            return
        self._game_timer_scopes[session_id] = scope
        if not self.background_scheduler:
            return
        async def wait() -> None:
            try:
                while (remaining := scope[-1] - self.monotonic_now()) > 0:
                    await asyncio.sleep(max(0.001, remaining))
                await self._fire_game_timer(session_id, scope)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.error("game timer failed type=%s", type(exc).__name__)
            finally:
                if self._game_timer_tasks.get(session_id) is asyncio.current_task():
                    self._game_timer_tasks.pop(session_id, None)
        self._game_timer_tasks[session_id] = asyncio.create_task(wait(), name="mishka-game-timer")

    async def _fire_game_timer(self, session_id: str, scope: tuple) -> dict[str, Any] | None:
        if self._current_game_timer_scope(session_id) != scope:
            self._sync_game_timer(session_id)
            return None
        if self.monotonic_now() < scope[-1]:
            return None
        sequence = self._game_timer_sequences.get(session_id, 0) + 1
        self._game_timer_sequences[session_id] = sequence
        return await self._receive_canonical_event(Event(
            "GameTimer", session_id, sequence, self.now(), "canonical_game_timer",
            {"run_id": scope[1], "round_generation": scope[2], "timer_generation": scope[3], "deadline": scope[4], 'gesture_generation':scope[5]},
            f"game-timer:{scope[1]}:{scope[2]}:{scope[3]}", self.monotonic_now(),
        ), game_timer_authorized=True, _game_timer_scope=scope)

    async def flush_game_timers(self) -> list[dict[str, Any]]:
        """Deterministic clock seam through the same private authorized delivery."""
        results = []
        for session_id, scope in tuple(self._game_timer_scopes.items()):
            if self.monotonic_now() >= scope[-1]:
                result = await self._fire_game_timer(session_id, scope)
                if result is not None:
                    results.append(result)
        return results

    def _current_silent_hold_scope(self, session_id: str) -> tuple | None:
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
        if (state is None or not getattr(state, "silent_hold_active", False)
                or state.silent_hold_next_deadline is None or state.handset != "down"):
            return None
        return (self._session_epochs.get(session_id, 0), state.silent_hold_generation, state.silent_hold_next_deadline)

    def _sync_silent_hold_timer(self, session_id: str) -> None:
        tasks = getattr(self, "_silent_hold_tasks", None)
        scopes = getattr(self, "_silent_hold_scopes", None)
        if tasks is None:
            tasks = self._silent_hold_tasks = {}
            scopes = self._silent_hold_scopes = {}
        scope = self._current_silent_hold_scope(session_id)
        if scope is not None and scopes.get(session_id) == scope:
            return
        scopes.pop(session_id, None)
        old = tasks.pop(session_id, None)
        if old is not None and old is not asyncio.current_task() and not old.done():
            old.cancel()
        if scope is None:
            return
        scopes[session_id] = scope
        if not self.background_scheduler:
            return
        async def wait() -> None:
            try:
                while (remaining := scope[-1] - self.monotonic_now()) > 0:
                    await asyncio.sleep(max(0.001, remaining))
                await self._fire_silent_hold_tick(session_id, scope)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.error("silent hold timer failed type=%s", type(exc).__name__)
            finally:
                if tasks.get(session_id) is asyncio.current_task():
                    tasks.pop(session_id, None)
        tasks[session_id] = asyncio.create_task(wait(), name="mishka-silent-hold-timer")

    async def _fire_silent_hold_tick(self, session_id: str, scope: tuple) -> dict[str, Any] | None:
        if self._current_silent_hold_scope(session_id) != scope:
            self._sync_silent_hold_timer(session_id)
            return None
        if self.monotonic_now() < scope[-1]:
            return None
        seq = getattr(self, "_silent_hold_sequences", {}).get(session_id, 0) + 1
        seqs = getattr(self, "_silent_hold_sequences", None)
        if seqs is None:
            seqs = self._silent_hold_sequences = {}
        seqs[session_id] = seq
        res = await self._receive_canonical_event(Event(
            "SilentHoldTick", session_id, seq, self.now(), "canonical_silent_hold_timer",
            {"generation": scope[1], "deadline": scope[2]},
            f"silent-hold:{scope[1]}:{seq}", self.monotonic_now(),
        ))
        snap = res.get("canonical_state") if isinstance(res, dict) else None
        cur_state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime else None
        logger.info(
            "silent_hold_tick step=%s reason=%s mode=%s handset=%s",
            getattr(cur_state, "silent_hold_step", None),
            res.get("reason") if isinstance(res, dict) else None,
            snap.get("mode") if isinstance(snap, dict) else None,
            snap.get("handset") if isinstance(snap, dict) else None,
        )
        return res

    async def flush_silent_hold_timers(self) -> list[dict[str, Any]]:
        results = []
        for session_id, scope in tuple(getattr(self, "_silent_hold_scopes", {}).items()):
            if self.monotonic_now() >= scope[-1]:
                res = await self._fire_silent_hold_tick(session_id, scope)
                if res is not None:
                    results.append(res)
        return results

    MENU_REPEAT_TIMEOUT_S = 8.0

    def _current_menu_repeat_scope(self, session_id: str) -> tuple | None:
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
        if state is None or not state.audio_open or state.active_audio_id:
            return None
        from .scene_menus import SCENE_AUDIO
        in_scene_repeat = state.mode in SCENE_AUDIO and state.scene_menu_phase == "repeat_listen"
        in_exhibition_repeat = state.mode == "exhibition_menu_repeat_listen"
        if not (in_scene_repeat or in_exhibition_repeat):
            return None
        return (self._session_epochs.get(session_id, 0), id(state), state.mode, state.state_version)

    def _cancel_menu_repeat_timer(self, session_id: str) -> None:
        self._menu_repeat_deadlines.pop(session_id, None)
        task = self._menu_repeat_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _sync_menu_repeat_timer(self, session_id: str) -> None:
        scope = self._current_menu_repeat_scope(session_id)
        existing = self._menu_repeat_deadlines.get(session_id)
        if scope is not None and existing is not None and existing[0] == scope:
            return
        self._cancel_menu_repeat_timer(session_id)
        if scope is None:
            return
        deadline = self.monotonic_now() + self.MENU_REPEAT_TIMEOUT_S
        self._menu_repeat_deadlines[session_id] = (scope, deadline)
        if not self.background_scheduler:
            return
        async def wait() -> None:
            try:
                while (remaining := deadline - self.monotonic_now()) > 0:
                    await asyncio.sleep(max(0.001, remaining))
                await self._fire_menu_repeat_timer(session_id, scope)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.error("menu repeat timer failed type=%s", type(exc).__name__)
            finally:
                if self._menu_repeat_tasks.get(session_id) is asyncio.current_task():
                    self._menu_repeat_tasks.pop(session_id, None)
        self._menu_repeat_tasks[session_id] = asyncio.create_task(wait(), name="mishka-menu-repeat-timer")

    async def _fire_menu_repeat_timer(self, session_id: str, scope: tuple) -> dict[str, Any] | None:
        if self._current_menu_repeat_scope(session_id) != scope:
            self._sync_menu_repeat_timer(session_id)
            return None
        entry = self._menu_repeat_deadlines.get(session_id)
        if entry is None or entry[0] != scope or self.monotonic_now() < entry[1]:
            return None
        seq = self._menu_repeat_sequences.get(session_id, 0) + 1
        self._menu_repeat_sequences[session_id] = seq
        return await self._receive_canonical_event(Event(
            "TimeoutFired", session_id, seq, self.now(), "canonical_menu_repeat_timer",
            {"state_version": scope[3]}, f"menu-repeat:{scope[0]}:{scope[3]}:{seq}", self.monotonic_now(),
        ))

    async def flush_menu_repeat_timers(self) -> list[dict[str, Any]]:
        results = []
        for session_id, (scope, deadline) in tuple(self._menu_repeat_deadlines.items()):
            if self.monotonic_now() >= deadline:
                res = await self._fire_menu_repeat_timer(session_id, scope)
                if res is not None:
                    results.append(res)
        return results

    def _cancel_welcome_timer(self, session_id: str) -> None:
        task = self._welcome_timers.pop(session_id, None)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _fire_exhibition_welcome(self, session_id: str, deadline: float, *, epoch=None) -> dict[str, Any] | None:
        if epoch is not None and self._session_epochs.get(session_id, 0) != epoch:
            return None
        state = self.canonical_runtime.sessions.get(session_id) if self.canonical_runtime is not None else None
        if state is None or state.welcome_deadline_monotonic != deadline or state.welcome_status != "pending":
            return None
        sequence = self._welcome_timer_sequences.get(session_id, 0) + 1
        self._welcome_timer_sequences[session_id] = sequence
        return await self._receive_canonical_event(Event(
            "WelcomeTimerFired", session_id, sequence, self.now(),
            "canonical_welcome_timer", {"deadline_monotonic": deadline,
                "generation": self._session_epochs.get(session_id, 0)},
            f"welcome:{session_id}:{deadline}", self.monotonic_now(),
        ))

    async def _wait_for_exhibition_welcome(self, session_id: str, deadline: float, *, epoch=None) -> None:
        try:
            # Production wakeup only; fake-clock tests call
            # flush_welcome_timers() to advance this canonical deadline
            # without waiting on wall time.
            while (remaining := deadline - self.monotonic_now()) > 0:
                await asyncio.sleep(max(0.001, remaining))
            await self._fire_exhibition_welcome(session_id, deadline, epoch=epoch)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error("exhibition welcome timer failed type=%s", type(exc).__name__)
        finally:
            if self._welcome_timers.get(session_id) is asyncio.current_task():
                self._welcome_timers.pop(session_id, None)

    def _schedule_exhibition_welcome(self, session_id: str, deadline: float) -> None:
        self._cancel_welcome_timer(session_id)
        if not self.background_scheduler:
            return
        self._welcome_timers[session_id] = asyncio.create_task(
            self._wait_for_exhibition_welcome(session_id, deadline,
                epoch=self._session_epochs.get(session_id, 0)),
            name=f"mishka-exhibition-welcome-{session_id}",
        )

    async def flush_welcome_timers(self) -> list[dict[str, Any]]:
        """Fire due exhibition timers; deterministic seam for fake-clock tests."""
        due = []
        sessions = self.canonical_runtime.sessions if self.canonical_runtime is not None else {}
        for session_id, state in tuple(sessions.items()):
            deadline = state.welcome_deadline_monotonic
            if state.welcome_status == "pending" and deadline is not None and self.monotonic_now() >= deadline:
                result = await self._fire_exhibition_welcome(session_id, deadline)
                if result is not None:
                    due.append(result)
        return due

    async def session_action(self, session_id: str, action: str, *, ownership_guard, state_version=None):
        """Trusted screen controls, scoped by Stand before and after awaited barriers."""
        with self._runtime_work(cleanup=action == "end") as admitted:
            if not admitted:
                return self._identity_result(session_id, "runtime_unavailable")
            if action != "end":
                replacement = self._identity_replacements.get(session_id)
                if replacement and replacement[1] is not None and replacement[1] is not asyncio.current_task():
                    await asyncio.shield(replacement[1])
            if not ownership_guard():
                return self._identity_result(session_id, "stale_session_generation")
            kind = {"start": "SessionStarted", "end": "SessionCancel", "skip_interview": "InterviewSkipped", "enable_audio": "SessionAudioEnabled"}[action]
            state = self.canonical_runtime.sessions.get(session_id)
            sequence = state.last_sequence_by_source.get("panel_session", 0) + 1 if state else 1
            payload = {"state_version": state_version} if state_version is not None else {}
            event = Event(kind, session_id, sequence, self.now(), "panel_session", payload,
                          "panel:" + uuid.uuid4().hex, self.monotonic_now())
            return await self._receive_canonical_event(event, session_action_authorized=True,
                                                        _action_guard=ownership_guard)

    @_runtime_ingress_guard
    async def _receive_canonical_event(self, event: Event, transient_text: str | None = None,
                                       *, dialogue_fallback_authorized: bool = False,
                                       personal_story_authorized: bool = False,
                                       identity_event_authorized: bool = False,
                                       public_story_checkpoint_authorized: bool = False,
                                       game_timer_authorized: bool = False,
                                       interaction_idle_authorized: bool = False,
                                       _interaction_nonce: str | None = None,
                                       _game_timer_scope: tuple | None = None,
                                       identity_profile: dict[str, Any] | None = None,
                                       identity_current=None,
                                       _speech_ingress_guard=None, _speech_lifecycle_guard=None,
                                       _speech_trace_key=None, _speech_interrupt_owner=None,
                                       _stt_busy_authorized: bool = False,
                                       _initiative_offer=None, _initiative_execution=None,
                                       _weather_scope: str | None = None, _weather_origin_current=None,
                                       _weather_query: str | None = None,
                                       _story_checkpoint_guard=None,
                                       session_action_authorized: bool = False, _action_guard=None,
                                       _settled_handset_down=None) -> dict[str, Any]:
        if event.event_type == "SpeechStarted" and (_speech_interrupt_owner is None or not _speech_interrupt_owner.admitted()):
            return self._identity_result(event.session_id, "speech_started_untrusted")
        if event.event_type == "InteractionIdleExpired" and not interaction_idle_authorized:
            return self._identity_result(event.session_id, "interaction_idle_untrusted")
        speech_work = event.event_type == "SpeechReceived"
        speech_scope = (event.session_id, self._engagement_scope(event.session_id))
        safety_guidance = {}
        if speech_work:
            self._engagement_ingress[speech_scope] = self._engagement_ingress.get(speech_scope,0) + 1
        try:
            waiter = self._session_reset_waiters.get(event.session_id)
            if waiter is not None and waiter[0] is not asyncio.current_task():
                await asyncio.shield(waiter[1])
            if self.optional_identity and not event.event_type.startswith("Identity") and event.event_type not in {"ClientProfileReady", "ClientProfileCleared", "ClientRfidScanStarted", "ClientRfidScanRejected"}:
                await self.expire_identity_leases()
                state = self.canonical_runtime.sessions.get(event.session_id)
                if (event.event_type == 'HandsetLifted' and state is not None and state.identity_request_id
                        and not self._identity_scope_live(event.session_id)):
                    await self._receive_canonical_event(self._identity_event(event.session_id,
                        'ClientProfileCleared', {'request_id':state.identity_request_id,
                            'reason_code':'source_context_changed'}), identity_event_authorized=True)
            if (_weather_scope is not None or _weather_query is not None) and (not dialogue_fallback_authorized
                    or event.event_type != 'DialogueFallback' or _weather_origin_current is None
                    or not _weather_origin_current()):
                return self._identity_result(event.session_id, 'stale_session_generation')
            if _action_guard is not None and not _action_guard():
                return self._identity_result(event.session_id, "stale_session_generation")
            return await self._receive_canonical_event_inner(
                event, transient_text,
                dialogue_fallback_authorized=dialogue_fallback_authorized,
                personal_story_authorized=personal_story_authorized,
                identity_event_authorized=identity_event_authorized,
                public_story_checkpoint_authorized=public_story_checkpoint_authorized,
                game_timer_authorized=game_timer_authorized, _game_timer_scope=_game_timer_scope,
                interaction_idle_authorized=interaction_idle_authorized, _interaction_nonce=_interaction_nonce,
                identity_profile=identity_profile,
                identity_current=identity_current,
                _speech_ingress_guard=_speech_ingress_guard,
                _speech_lifecycle_guard=_speech_lifecycle_guard,
                _speech_trace_key=_speech_trace_key,
                _speech_interrupt_owner=_speech_interrupt_owner,
                _stt_busy_authorized=_stt_busy_authorized,
                _initiative_offer=_initiative_offer, _initiative_execution=_initiative_execution,
                _weather_scope=_weather_scope,
                _weather_query=_weather_query,
                _story_checkpoint_guard=_story_checkpoint_guard,
                _safety_guidance=safety_guidance,
                session_action_authorized=session_action_authorized, _action_guard=_action_guard,
                _settled_handset_down=_settled_handset_down,
            )
        except (asyncio.CancelledError, Exception) as exc:
            if safety_guidance:
                cancelled = isinstance(exc, asyncio.CancelledError)
                self._finish_unstarted_safety_guidance(event.session_id, **safety_guidance,
                    code="local_safety_guidance_cancelled" if cancelled else "local_safety_guidance_failed",
                    status="cancelled" if cancelled else "failed")
            raise
        finally:
            if speech_work:
                if self._game_speech_checks.pop(asyncio.current_task(), None) is not None:
                    self._sync_game_timer(event.session_id)
                count = self._engagement_ingress.get(speech_scope,1) - 1
                if count: self._engagement_ingress[speech_scope] = count
                else: self._engagement_ingress.pop(speech_scope,None)
                self._refresh_engagement_busy(event.session_id)
            waiter = self._session_reset_waiters.get(event.session_id)
            if waiter is not None and waiter[0] is asyncio.current_task():
                self._session_reset_waiters.pop(event.session_id, None)
                if not waiter[1].done():
                    waiter[1].set_result(None)

    async def _receive_canonical_event_inner(self, event: Event, transient_text: str | None = None,
                                                               *, dialogue_fallback_authorized: bool = False,
                                       personal_story_authorized: bool = False,
                                             identity_event_authorized: bool = False,
                                             public_story_checkpoint_authorized: bool = False,
                                             game_timer_authorized: bool = False,
                                             interaction_idle_authorized: bool = False,
                                             _interaction_nonce: str | None = None,
                                             _game_timer_scope: tuple | None = None,
                                             identity_profile: dict[str, Any] | None = None,
                                             identity_current=None,
                                             _speech_ingress_guard=None, _speech_lifecycle_guard=None,
                                       _speech_trace_key=None, _speech_interrupt_owner=None,
                                             _stt_busy_authorized: bool = False,
                                             _initiative_offer=None, _initiative_execution=None,
                                             _weather_scope: str | None = None,
                                             _weather_query: str | None = None,
                                             _story_checkpoint_guard=None,
                                             _safety_guidance: dict,
                                             session_action_authorized: bool = False, _action_guard=None,
                                             _settled_handset_down=None) -> dict[str, Any]:
        """Bridge canonical decisions to application-owned effects.

        The contract engine never touches audio, capture, LEDs or providers.
        This boundary is the sole place where declared effects become calls.
        """
        profile = None
        journal_input_text = transient_text if self._dialogue_journal is not None else None
        profile_request = None
        fresh_profile_prepared = False
        adopting_profile = False
        admitted_profile_generation = self._profile_context_generations.get(event.session_id, 0)
        verified_voice_activity = False
        current = self.canonical_runtime.sessions.get(event.session_id)
        if event.event_type in {"ClientRfidScanStarted", "ClientRfidScanRejected", "ClientProfileReady"}:
            if not self.max_json or not identity_event_authorized:
                return self._identity_result(event.session_id, "client_profile_untrusted")
            # Ingress may have awaited an actual reset. Fence stale source
            # metadata BEFORE the generic scope check: that check can poll
            # or revoke the current card and must not run for an older event.
            boundary = self._max_client_boundary
            generation = event.payload.get("client_generation" if event.event_type == "ClientProfileReady" else "scan_generation")
            def source_current():
                return (boundary is not None and self._max_client_boundary is boundary
                        and boundary.session_id == event.session_id and not boundary._closed
                        and type(generation) is int and generation == boundary.generation)
            if not source_current():
                return self._identity_result(event.session_id, "stale_client_generation")
            if event.event_type != "ClientProfileReady":
                admitted = boundary._users_admitted()
                if not source_current():
                    return self._identity_result(event.session_id, "stale_client_generation")
                if not admitted:
                    return self._identity_result(event.session_id, "runtime_unavailable")
        if (current is not None and current.identity_request_id
                and event.event_type not in {'ClientProfileReady','ClientProfileCleared',
                    'ClientRfidScanStarted','ClientRfidScanRejected','IdentityReadyExpired','IdentityAuthorizationExpired','HandsetLifted','HandsetPlaced',
                    'SessionCancel','SessionReset','AnonymousStart','HardwareDisconnected','HardwareReconnected',
                    'ButtonReleased','SpeechReceived'} and not self._identity_scope_live(event.session_id)):
            urgent = (event.event_type == 'VoiceIntentReady' and
                (event.payload.get('safety_severity', 'none') != 'none' or event.payload.get('intent') == 'help_request'))
            public_story_callback = (event.event_type in {'AudioStarted','AudioCompleted','AudioFailed','StoryPositionUpdated'}
                and current.mode in {'fixed_story_playing','story_paused','story_pause_announcement','story_resume_announcement'}
                and current.active_story_id and current.active_story_id != STORY_ID)
            public_game_callback = (event.event_type in {'AudioStarted', 'AudioCompleted', 'AudioFailed'}
                and current.mode == 'game_active' and current.active_game_id != 'word_game')
            if not urgent and not public_story_callback and not public_game_callback:
                self._discard_personal_story(event.session_id)
                return self._identity_result(event.session_id, 'stale_profile_context')
        if (event.event_type == 'WelcomeTimerFired' and event.source == 'canonical_welcome_timer'
                and event.payload.get('generation') != self._session_epochs.get(event.session_id, 0)):
            return self._identity_result(event.session_id, 'stale_session_generation')
        if self._profile_replacing(event.session_id) and event.event_type in {'ButtonPressed','ButtonHeld','ButtonLongHeld','HandsetLifted'}:
            candidate = CanonicalEvent(event.event_type, event.session_id, event.sequence,
                current.state_version, event.source, dict(event.payload), event.correlation_id,
                event.timestamp, event.monotonic_timestamp)
            candidate.validate()
            rejected = self.canonical_runtime._admit(candidate, current)
            if not rejected and event.event_type == 'HandsetLifted':
                # The real hook changes during cleanup without replacing its
                # owner. Verified ready starts the welcome after the barrier.
                if current.handset != 'up' and current.interaction_route != 'panel':
                    current.interaction_route = 'handset'
                current.handset = 'up'
                record = self.sessions.get(event.session_id)
                if record is None:
                    record = SessionRecord(event.session_id, self.installation_id,
                        event.correlation_id or str(uuid.uuid4()), anonymous=True,
                        current_node=current.mode, started_at=self.now(),
                        cancellation_token=self._session_epochs.get(event.session_id, 0))
                record.handset_up = True
                record.last_sequence, record.last_activity_at = event.sequence, self.now()
                self.sessions.save(record)
                self.last_canonical_state = current.snapshot()
                self.last_canonical_effects = []
                self.publisher.publish(event)
            if not rejected and event.event_type == 'ButtonPressed':
                button = event.payload['button_id']
                fresh, rejected = self.canonical_runtime._track_button_gesture(current, candidate)
                if fresh and button not in current.readiness_held_buttons:
                    current.readiness_held_buttons.append(button)
            return self._identity_result(event.session_id, rejected or 'profile_replacing')
        if (self._profile_replacing(event.session_id) and event.event_type == 'VoiceIntentReady'
                and event.payload.get('safety_severity', 'none') == 'none'
                and event.payload.get('intent') != 'help_request'):
            return self._identity_result(event.session_id, 'profile_replacing')
        if event.event_type == "InteractionIdleExpired":
            if not interaction_idle_authorized:
                return self._identity_result(event.session_id, "interaction_idle_untrusted")
            if not self._engagement_due(event.session_id, _interaction_nonce):
                return self._identity_result(event.session_id, "interaction_idle_stale")
        if event.event_type == "GameTimer":
            if not game_timer_authorized:
                return self._identity_result(event.session_id, "game_timer_untrusted")
            if (_game_timer_scope is None or self._current_game_timer_scope(event.session_id) != _game_timer_scope
                    or self.monotonic_now() < _game_timer_scope[-1]):
                return self._identity_result(event.session_id, "game_timer_stale")
        if self.optional_identity:
            if self._identity_shutdown:
                return self._identity_result(event.session_id, "identity_shutdown")
            for other_id, other in tuple(self.canonical_runtime.sessions.items()):
                if other_id != event.session_id and (other.interaction_open
                        or other.mode == "profile_ready"
                        or other.safety_severity == "urgent"):
                    return self._identity_result(event.session_id, "installation_busy")
        if event.event_type in {"ClientProfileReady", "ClientProfileCleared", "ClientRfidScanStarted", "ClientRfidScanRejected"}:
            if not self.max_json or not identity_event_authorized:
                return self._identity_result(event.session_id, "client_profile_untrusted")
            if (event.event_type == "ClientProfileCleared" and 'request_id' in event.payload
                    and event.payload['request_id'] != getattr(current, 'identity_request_id', None)):
                return self._identity_result(event.session_id, "stale_profile_context")
            if event.event_type == "ClientProfileReady":
                if current is not None and (current.mode == 'safety_stop' or current.safety_severity == 'urgent' or getattr(current, 'silent_hold_active', False)
                        or (current.mode in {'soft_end', 'session_closed'}
                            and self._identity_replacements.get(event.session_id, (None,))[0] is not current
                            and not (current.interaction_route is None and current.substate == 'soft_end'))):
                    return self._identity_result(event.session_id, "profile_active_session_ignored")
                checked = validate_identity_decision(IdentityDecision("authorized", identity_profile,
                    frozenset({"personalize"}), event.payload.get("expires_monotonic", 0)), self.monotonic_now())
                if checked.status != "authorized":
                    return self._identity_result(event.session_id, "invalid_client_profile")
                profile = checked.profile
                profile_request = {"request_id": event.payload["request_id"]}
                if identity_current is not None:
                    profile_request['current'] = lambda: identity_current(False)
                admission_state = copy.deepcopy(current) if current is not None else self.canonical_runtime._new_state(event.session_id, None)
                candidate = CanonicalEvent(event.event_type, event.session_id, event.sequence,
                    event.payload.get('state_version', admission_state.state_version), event.source,
                    dict(event.payload), event.correlation_id, event.timestamp, event.monotonic_timestamp)
                candidate.validate()
                rejected = self.canonical_runtime._admit(candidate, admission_state)
                if rejected:
                    return self._identity_result(event.session_id, rejected)
                adopting_profile = can_adopt_profile_in_visit(current)
                if adopting_profile:
                    if identity_current is not None and not identity_current():
                        return self._identity_result(event.session_id, 'stale_profile_context')
                else:
                    rejected = await self._prepare_fresh_profile(event, identity_current)
                    if rejected:
                        return self._identity_result(event.session_id, rejected)
                    current = self.canonical_runtime.sessions[event.session_id]
                    fresh_profile_prepared = True
        if event.event_type in {"IdentityReadyExpired", "IdentityAuthorizationExpired"}:
            request = self._identity_requests.get(event.session_id)
            if not identity_event_authorized:
                return self._identity_result(event.session_id, "identity_outcome_untrusted")
            if (not self.optional_identity or request is None or current is None
                    or request["request_id"] != event.payload.get("request_id")
                    or current.identity_request_id != request["request_id"]):
                return self._identity_result(event.session_id, "stale_profile_context")
        requested_version = event.payload.get("state_version") if isinstance(event.payload, dict) else None
        state_version = (current.state_version if fresh_profile_prepared else
            int(requested_version) if isinstance(requested_version, int) else (current.state_version if current else 0))
        previous_state = copy.deepcopy(current)
        public_story = self._public_story_expiry(event, current, authorized=identity_event_authorized)
        public_engagement = dict(self._engagement_owners[event.session_id]) if public_story and event.session_id in self._engagement_owners else None
        event_type = "VoiceIntentReady" if event.event_type == "SpeechReceived" else event.event_type
        payload = dict(event.payload)
        accepted_monotonic = (self.monotonic_now() if event.event_type in {"GameTimer", "InteractionIdleExpired", "SilentHoldTick"} else
                              event.monotonic_timestamp if event.monotonic_timestamp is not None else self.monotonic_now())
        voice_admission = None
        personal_welcome_answer_verified = False
        game_confirmation_authorized = False
        catalogue_descriptor = None
        initiative_input_scope = None
        information_followup = None
        weather_scope = _weather_scope
        if event.event_type == "SpeechReceived":
            from .stt_artifacts import is_subtitle_hallucination
            if is_subtitle_hallucination(transient_text or ""):
                self.record_audio_diagnostic('audio_admission_rejected',
                    stage='stt_artifact', code='stt_artifact_filtered', stt_trusted=False)
                self._journal_voice_rejected(event.session_id, reason="audio_retry", code="stt_low_confidence", stage="stt_artifact", mode=getattr(current, "mode", None))
                return {**self._identity_result(event.session_id, "audio_retry"),
                        "outputs": [{"action": "audio_retry", "reason": "stt_artifact_filtered"}]}
            if _speech_lifecycle_guard is not None and not _speech_lifecycle_guard():
                self.record_audio_diagnostic('audio_admission_rejected',
                    stage='lifecycle_before_safety', code='stale_session_generation', lifecycle_current=False)
                self._journal_voice_rejected(event.session_id, reason="stale_session_generation", code="stale_session_generation", stage="lifecycle_before_safety")
                return self._identity_result(event.session_id, "stale_session_generation")
            voice_admission, rejected = self.canonical_runtime.reserve_voice(CanonicalEvent(
                event_type, event.session_id, event.sequence, state_version, event.source,
                payload, event.correlation_id, event.timestamp, accepted_monotonic,
            ))
            def late_chat_safety_current():
                return (event.source == "uart_audio"
                    and getattr(_speech_ingress_guard, "native_chat_floor", False)
                    and getattr(_speech_ingress_guard, "dialogue_safety_visit_current", lambda: False)()
                    and (_speech_lifecycle_guard is None or _speech_lifecycle_guard()))
            late_chat_safety = (rejected == "stale_sequence" and late_chat_safety_current())
            if rejected and not late_chat_safety:
                self.record_audio_diagnostic('audio_admission_rejected', stage='reservation', code=rejected)
                self._journal_voice_rejected(event.session_id, reason=rejected, code=rejected, stage="reservation")
                return self._identity_result(event.session_id, rejected)
            text = transient_text or ""
            captured = getattr(_speech_ingress_guard, "initiative_scope",
                self._initiative_capture_scope(event.session_id))
            admitted_initiative_scope = captured[:4] if captured else None
            if captured and (captured[4] or captured[3] == "active"):
                initiative_input_scope = admitted_initiative_scope[2]
            admitted_offer = ((current.game_offer_id, current.game_offer_ready)
                              if current is not None and current.pending_game_offer else None)
            admitted_mode = getattr(_speech_ingress_guard, "admitted_mode", current.mode if current is not None else None)
            catalogue_descriptor = copy.deepcopy(getattr(_speech_ingress_guard, 'catalogue_descriptor',
                current.scene_menu_descriptor if current is not None else None))
            parsed_intent = classify_intent(text, mode=admitted_mode, descriptor=catalogue_descriptor)
            admitted_information_followup = self._information_followup_kind(event.session_id, text)
            inline_initiative = getattr(self.conversation_contexts.get(event.session_id), "initiative", None)
            if (inline_initiative is not None and inline_initiative.kind in {"riddle", "joke", "wordplay"}
                    and inline_initiative.phase == "active"):
                from .word_game_hints import local_hint_request
                if local_hint_request(text): parsed_intent = "free_speech"
            if current is not None and current.mode == "game_active" and current.active_game_id == "word_game":
                from .word_game_hints import local_hint_request
                if local_hint_request(text):
                    parsed_intent = "free_speech"
            explicit_help_request = parsed_intent == "help_request"
            admitted_handset = current.interaction_open if current is not None else False
            epoch = self._session_epochs.get(event.session_id, 0)
            profile_generation = self._profile_context_generations.get(event.session_id, 0)
            revision = self._session_revisions.get(event.session_id, 0)
            admitted_game_scope = self._game_voice_scope(event.session_id)
            admitted_catalogue_scope = self._catalogue_voice_scope(event.session_id)
            admitted_menu_tour = self._menu_tour_capture_scope(event.session_id)
            game_check_owner = self._game_speech_check_owner(event.session_id)
            if game_check_owner is not None:
                # Automatic hints cannot replace a child's admitted speech
                # while its mandatory safety decision is still pending.
                self._game_speech_checks[asyncio.current_task()] = game_check_owner
                self._sync_game_timer(event.session_id)
            speech_metrics = getattr(self.bounded_s2s, 'metrics', None)
            if _speech_trace_key is not None and speech_metrics is not None:
                speech_metrics.mark_voice(event.session_id, 'input_safety_start', generation_id=_speech_trace_key)
            safety_started = self.monotonic_now()
            # A delayed reassurance still answers its captured question for
            # safety classification; it cannot authorize a new question's intent.
            wellbeing_question = (getattr(_speech_ingress_guard, 'wellbeing_question', None)
                or (current.support_question_kind if current is not None
                    and current.mode == "wellbeing_check" and current.safety_severity == "none" else None))
            reassurance = wellbeing_reassurance(text, wellbeing_question)
            if getattr(self.safety_classifier, "_supports_context", False):
                safety_kwargs = {
                    "wellbeing_question": wellbeing_question if reassurance else None,
                    "mode": admitted_mode,
                    "stt_untrusted": bool(payload.get("_stt_untrusted", False)),
                }
                try:
                    safety = await self.safety_classifier.classify(
                        text,
                        **safety_kwargs,
                        intonation=payload.get("speech_intonation"),
                        support_choice=getattr(current, "support_conversation_choice", None),
                    )
                except TypeError:
                    safety = await self.safety_classifier.classify(text, **safety_kwargs)
            else:
                safety = (await self.safety_classifier.classify(text, wellbeing_question=wellbeing_question)
                          if reassurance else await self.safety_classifier.classify(text))
            if _speech_trace_key is not None and speech_metrics is not None:
                speech_metrics.mark_voice(event.session_id, 'input_safety_end', generation_id=_speech_trace_key)
            # Retain fixed outcome codes, never a transcript, name, text hash,
            # model response or exception message. Keep diagnostics independent
            # of the latest canonical event projection.
            self.record_audio_diagnostic(
                "input_safety_decision", code=safety.reason,
                safety_severity=safety.severity, safety_verified=bool(safety.verified),
                stt_trusted=not bool(payload.get("_stt_untrusted", False)),
                latency_ms=round(max(0.0, self.monotonic_now() - safety_started) * 1000, 2),
            )
            # Classification is an async boundary: a hangup, reset or newer
            # event must fence its late result before any canonical mutation.
            if (self._session_epochs.get(event.session_id, 0) != epoch
                    or self._profile_context_generations.get(event.session_id, 0) != profile_generation
                    or (getattr(_speech_ingress_guard, "native_chat_floor", False)
                        and not _speech_ingress_guard.dialogue_safety_visit_current())
                    or (_speech_lifecycle_guard is not None and not _speech_lifecycle_guard())):
                self.record_audio_diagnostic('audio_admission_rejected',
                    stage='lifecycle_after_safety', code='stale_session_generation')
                self._journal_voice_rejected(event.session_id, reason="stale_session_generation", code="stale_session_generation", stage="lifecycle_after_safety")
                return self._identity_result(event.session_id, "stale_session_generation")
            current = self.canonical_runtime.sessions.get(event.session_id)
            if current is None or current.interaction_open != admitted_handset:
                self.record_audio_diagnostic('audio_admission_rejected',
                    stage='lifecycle_after_safety', code='handset_changed')
                self._journal_voice_rejected(event.session_id, reason="stale_session_generation", code="handset_changed", stage="lifecycle_after_safety")
                return self._identity_result(event.session_id, "stale_session_generation")
            if (getattr(_speech_ingress_guard, "navigation_review", False)
                    and (not safety.verified or (safety.severity != "urgent" and not explicit_help_request))):
                return self._identity_result(event.session_id, "stale_session_generation")
            if late_chat_safety:
                # The newer speech event owns ordinary intent. Keep only the
                # known same-visit danger/clear Help result from the prior
                # captured audio; do not rewind the UART or retry stale chat.
                if (not late_chat_safety_current() or not safety.verified
                        or (safety.severity != "urgent" and not explicit_help_request)):
                    return self._identity_result(event.session_id, "stale_sequence")
                event = replace(event, source="native_chat_safety",
                    sequence=max(current.last_sequence_by_source.values(), default=event.sequence) + 1)
                voice_admission, rejected = self.canonical_runtime.reserve_voice(CanonicalEvent(
                    event_type, event.session_id, event.sequence, current.state_version, event.source,
                    payload, event.correlation_id, event.timestamp, accepted_monotonic,
                ))
                if rejected:
                    return self._identity_result(event.session_id, rejected)
            from .voice_controls import addressed_elsewhere, game_exit_requested, game_to_stories_requested, named_other_address
            same_game_exit = bool(safety.verified and safety.severity == 'none'
                and not payload.get('_stt_untrusted', False)
                and (game_exit_requested(text) or game_to_stories_requested(text))
                and getattr(_speech_ingress_guard, 'game_capture_current', lambda: False)())
            stale_speech_phase = (late_chat_safety or (not same_game_exit and (
                (_speech_ingress_guard is not None and not _speech_ingress_guard())
                or (getattr(_speech_ingress_guard, "native_chat_floor", False)
                    and not _speech_ingress_guard.dialogue_native_current())
                or self._dialogue_initiative_scope(event.session_id) != admitted_initiative_scope)))
            same_game_scope = (admitted_game_scope is not None
                and self._game_voice_scope(event.session_id) == admitted_game_scope)
            same_catalogue_scope = (admitted_catalogue_scope is not None
                and self._catalogue_voice_scope(event.session_id) == admitted_catalogue_scope)
            same_dialogue_turn = bool(
                admitted_mode == "bear_dialogue" and current.mode == "bear_dialogue"
                and current.active_audio_id is None
                and admitted_initiative_scope is not None
                and self._dialogue_initiative_scope(event.session_id) == admitted_initiative_scope
            )
            same_capture_prompt = bool(safety.verified and safety.severity == 'none'
                and not payload.get('_stt_untrusted', False)
                and (getattr(_speech_ingress_guard, 'name_capture_current', lambda: False)()
                     or getattr(_speech_ingress_guard, 'root_capture_current', lambda: False)()
                     or getattr(_speech_ingress_guard, 'question_capture_current', lambda: False)()
                     or getattr(_speech_ingress_guard, 'menu_tour_capture_current', lambda: False)()
                     or getattr(_speech_ingress_guard, 'age_retry_current', lambda: False)()
                     or (admitted_menu_tour is not None
                         and self._menu_tour_capture_scope(event.session_id) == admitted_menu_tour)
                     or same_dialogue_turn))
            if ((self._session_revisions.get(event.session_id, 0) != revision
                    and not (same_game_scope or same_catalogue_scope or same_game_exit or same_capture_prompt))
                    or current.last_sequence_by_source.get(event.source) != event.sequence
                    or stale_speech_phase):
                if safety.severity == "none" and not explicit_help_request:
                    self.record_audio_diagnostic('audio_admission_rejected',
                        stage='phase_after_safety', code='stale_session_generation',
                        capture_current=getattr(_speech_ingress_guard, 'last_capture_current', None),
                        phase_current=getattr(_speech_ingress_guard, 'last_phase_current', None),
                        revision_current=self._session_revisions.get(event.session_id, 0) == revision,
                        sequence_current=current.last_sequence_by_source.get(event.source) == event.sequence)
                    self._journal_voice_rejected(event.session_id, reason="stale_session_generation", code="stale_session_generation", stage="phase_after_safety", mode=getattr(current, "mode", None))
                    return self._identity_result(event.session_id, "stale_session_generation")
                # A welcome timer or other ordinary transition must not erase
                # a possible disclosure from the same physical session.
            # Every await may change dedup state even without a transition.
            # Rollback must never restore a pre-await snapshot.
            if safety.severity == 'none' and not explicit_help_request:
                if self._profile_replacing(event.session_id):
                    self._journal_voice_rejected(event.session_id, reason="profile_replacing", code="profile_replacing", mode=getattr(current, "mode", None))
                    return self._identity_result(event.session_id, 'profile_replacing')
                if current.identity_request_id and not self._identity_scope_live(event.session_id):
                    self._journal_voice_rejected(event.session_id, reason="stale_profile_context", code="stale_profile_context", mode=getattr(current, "mode", None))
                    return self._identity_result(event.session_id, 'stale_profile_context')
            if (self.canonical_runtime.exhibition_mode and event.source == "uart_audio"
                    and safety.severity == "none" and not explicit_help_request
                    and (named_other_address(text) or (
                        current.mode not in {"bear_dialogue", "exhibition_menu_wave"}
                        and addressed_elsewhere(text)))):
                # A turn directed elsewhere breaks a native two-turn wake.
                pending = getattr(current, "_repeat_guide_call", None)
                if pending and pending[0] == self._repeat_guide_capture_scope(
                        event.session_id, current, _speech_ingress_guard):
                    current._repeat_guide_call = None
                self.record_audio_diagnostic("audio_admission_rejected", stage="background_asr",
                                             code="speech_addressed_elsewhere")
                return self._identity_result(event.session_id, "speech_addressed_elsewhere")
            if (current.mode == "bear_dialogue" and safety.verified and safety.severity == "none"
                    and not explicit_help_request and getattr(_speech_ingress_guard, "chat_playback_overlap", False)):
                from .voice_controls import (command_text, dialogue_hold_floor, mishka_addressed,
                    postposed_chat_echo_key, postposed_wait_chat_followup, resumed_public_chat_reply, spoken_turn)
                # A standalone present-tense request to wait is directed by
                # the conversational turn itself; it doesn't require a wake word.
                addressed = bool((mishka_addressed(text) and command_text(text))
                    or dialogue_hold_floor(text))
                if not addressed and postposed_wait_chat_followup(text):
                    # Preserve the veto across natural completion, but only
                    # for the utterance that overlapped this owned output.
                    addressed = postposed_chat_echo_key(text) not in getattr(
                        _speech_ingress_guard, "postposed_chat_echo_keys", ())
                finished = (getattr(_speech_ingress_guard, "dialogue_finished_prompt", lambda: None)()
                    if getattr(_speech_ingress_guard, "post_prompt_voiced_samples", 0) >= 2048 else None)
                resumed = bool(not payload.get("_stt_untrusted", False)
                    and resumed_public_chat_reply(text, finished))
                clean_hint_lease = getattr(_speech_ingress_guard, "quiet_hint_clean_endpoint", None)
                # A validated ordinary turn can replace the exact still-owned
                # quiet cue if its input ended before that cue's first write.
                # No authority from short backchannels, other addressees,
                # unreliable ASR or an incomplete capped utterance.
                words = (command_text(text) or "").split() if clean_hint_lease else ()
                quiet_reply = bool(clean_hint_lease and current.active_audio_id == 'DIALOGUE_RECOVERY'
                    and current.playback_lease == clean_hint_lease and not payload.get("_chat_partial_audio")
                    and not payload.get("_stt_untrusted", False) and _speech_ingress_guard()
                    and _speech_ingress_guard.dialogue_native_current()
                    and words and not all(w in {"ага", "угу", "ого", "да", "нет", "мм", "ясно"} for w in words)
                    and spoken_turn(text) != getattr(current, "_native_quiet_hint_words", None)
                    and not addressed_elsewhere(text) and not named_other_address(text))
                if not addressed and not resumed and not quiet_reply:
                    # Post-AEC VAD alone is not a vote to give up the floor.
                    # Do not stop, reply to, or save ordinary overlapping echo,
                    # a backchannel, or an undirected voice. Safety wins above.
                    return self._identity_result(event.session_id, "chat_overlap_ignored")
                if (addressed or quiet_reply) and not payload.get("_stt_untrusted", False):
                    # Existing owned stop + capture handoff; never leave the
                    # dormant cue free to write behind the newer answer.
                    payload["_dialogue_confirmed_overlap"] = True
            previous_state = copy.deepcopy(current)
            state_version = current.state_version
            uncertain_stt = payload.pop("_stt_untrusted", False)
            verified_voice_activity = bool(safety.verified and not uncertain_stt and not stale_speech_phase and text.strip())
            if uncertain_stt and safety.severity == "none" and not explicit_help_request:
                self.record_audio_diagnostic('audio_admission_rejected',
                    stage='stt_untrusted', code='stt_low_confidence', stt_trusted=False)
                self._journal_voice_rejected(event.session_id, reason="audio_retry", code="stt_low_confidence", stage="stt_untrusted", mode=getattr(current, "mode", None))
                if (current.mode == "bear_dialogue" and current.active_audio_id is None
                        and not (self.bounded_s2s is not None and self.bounded_s2s.is_active(event.session_id))):
                    await self._set_dialogue_lighting_phase(event.session_id, "listening")
                retry = await self._dialogue_asr_retry(event.session_id, _speech_ingress_guard,
                    long_turn=bool(payload.get("_chat_partial_audio")))
                return {**(retry or self._identity_result(event.session_id, "audio_retry")), "reason": "audio_retry",
                        "outputs": [*((retry or {}).get("outputs") or []),
                                    {"action": "audio_retry", "reason": "stt_low_confidence"}]}
            if (safety.verified and safety.severity == "none" and not explicit_help_request
                    and current.pending_initiative
                    and (not current.pending_initiative.ready or not captured or not captured[4])):
                from .activity_requests import initiative_agreed, catalogue_request_candidate
                if (initiative_agreed(text, current.pending_initiative)
                        and not (current.mode == "bear_dialogue" and catalogue_request_candidate(
                            text, self.conversation_contexts.get(event.session_id)) is not None)):
                    self._journal_voice_rejected(event.session_id, reason="initiative_offer_waiting", code="initiative_offer_waiting", mode=getattr(current, "mode", None))
                    return self._identity_result(event.session_id, "initiative_offer_waiting")
            intent = parsed_intent
            if uncertain_stt or not safety.verified or stale_speech_phase:
                # Possible danger is still escalated, without treating the
                # transcript as a reliable name, age, command, or memory.
                transient_text = None
                intent = ("help_request" if explicit_help_request
                          else "stale_concern" if stale_speech_phase and safety.severity == "concern"
                          else "input_retry" if safety.severity == "none" else "free_speech")
            # Never relabel a verified, explicit plea as an answer to the
            # name question just because the full turn also contains a name.
            personal_welcome_answer_verified = (safety.verified and safety.severity == "none"
                and not uncertain_stt and bool((transient_text or "").strip())
                and not (explicit_help_request and current.mode == "exhibition_name_question"))
            if (self.canonical_runtime.exhibition_mode and personal_welcome_answer_verified
                    and current.mode == "exhibition_menu_repeat_prompt"):
                from .canonical_contract import normalize_exhibition_repeat_answer
                intent = normalize_exhibition_repeat_answer(transient_text or "") or intent
            if (self.canonical_runtime.exhibition_mode and personal_welcome_answer_verified
                    and current.mode == "exhibition_name_question"):
                from .canonical_contract import guest_name_choice, normalize_exhibition_name
                if guest_name_choice(transient_text or "") == "skip":
                    intent = "exhibition_name_skip"
                elif normalize_exhibition_name(transient_text or "") is not None:
                    intent = "exhibition_name_verified"
            weather_scope = weather_request_scope(transient_text) if personal_welcome_answer_verified else None
            if (personal_welcome_answer_verified and admitted_information_followup is not None
                    and is_information_dialogue(current.mode, current.safety_severity)
                    and not current.pending_game_offer and not current.pending_initiative
                    and self._information_followup_kind(event.session_id, text) == admitted_information_followup):
                information_followup = admitted_information_followup
                if information_followup == "weather":
                    query = self._weather_followup_query(text)
                    if query is not None:
                        _weather_query = query
                        weather_scope = weather_request_scope(query)
                    else:
                        receipt = self._current_information(event.session_id)["weather"]
                        _weather_query = receipt.get("weather_query")
                        weather_scope = (weather_request_scope(_weather_query) if _weather_query
                                         else receipt.get("weather_scope"))
            if (personal_welcome_answer_verified and reassurance and current.mode == "wellbeing_check"
                    and current.support_question_kind == wellbeing_question and current.safety_severity == "none"):
                intent = "no"
            if current.pending_game_offer:
                game_confirmation_authorized = bool(personal_welcome_answer_verified and admitted_offer
                    and admitted_offer == (current.game_offer_id, True) and not explicit_help_request)
                if game_confirmation_authorized:
                    intent = game_confirmation_intent(text)
            mic_probe = getattr(self, "_mic_unavailable_probe", None)
            if callable(mic_probe) and mic_probe():
                payload["mic_unavailable"] = True
            from .speech_intonation import classify_procedure_pain_utterance
            procedure_pain_kind = (
                classify_procedure_pain_utterance(
                    text,
                    intonation=payload.get("speech_intonation"),
                    context_mode=(current.mode if current is not None else None),
                    support_choice=getattr(current, "support_conversation_choice", None),
                    wellbeing_question=wellbeing_question,
                )
                if not uncertain_stt and not stale_speech_phase and text.strip()
                else None
            )
            payload.update({"intent": intent, "safety_severity": safety.severity,
                            "safety_reason": safety.reason})
            if procedure_pain_kind is not None:
                payload["procedure_pain_kind"] = procedure_pain_kind
        if event.event_type in {"PersonalStoryReady", "PersonalStoryProgress"}:
            owner = self._personal_stories.get(event.session_id)
            ready = bool(owner and (owner.audio is not None if event.event_type == 'PersonalStoryReady'
                         else owner.task is not None and not owner.task.done()))
            personal_story_authorized = bool(personal_story_authorized and ready
                and event.payload.get("request_id") == owner.request_id
                and self._personal_story_scope(event.session_id, owner))
        if (event.event_type == "StoryPositionUpdated" and event.source == "browser_audio_checkpoint"
                and payload.get("story_id") == STORY_ID):
            owner = self._personal_stories.get(event.session_id)
            paused = self._paused_story_playback.get(event.session_id)
            if (_story_checkpoint_guard is None or not _story_checkpoint_guard()
                    or not self._personal_story_scope(event.session_id, owner, checkpoint=True)
                    or owner.checkpoint_ms != payload.get("offset_ms") or not paused
                    or any(paused.get(key) != payload.get(key) for key in
                           ("generation", "token", "playback_id", "playback_lease"))):
                return self._identity_result(event.session_id, "stale_story_checkpoint")
        if (current is not None and current.mode == "story_paused" and current.active_story_id == STORY_ID
                and self._paused_story_playback.get(event.session_id, {}).get("browser_checkpoint_pending")
                and ((event.event_type == "ButtonPressed" and payload.get("button_id") == 6)
                     or (event.event_type == "SpeechReceived" and payload.get("intent") in {"continue", "resume", "resume_story"}))):
            owner = self._personal_stories.get(event.session_id)
            if (not self._personal_story_scope(event.session_id, owner, checkpoint=True)
                    or owner.checkpoint_ms is None or not current.story_checkpoint_confirmed):
                return self._identity_result(event.session_id, "personal_story_checkpoint_pending")
        if (current is not None and transient_text
                and payload.get("safety_severity") == "none" and personal_welcome_answer_verified
                and payload.get("intent") != "help_request"):
            if (current.mode == "personal_story_theme"
                    and not str(payload.get("intent", "")).startswith(("menu_", "open_"))):
                from .menu_content import catalogue_choice
                from .personal_story import parse_story_request_with_identity
                capable = PersonalStoryService(self.bounded_s2s).capable()
                explicit = parse_story_request_with_identity(transient_text, require_invent=True) if capable else None
                answer = (parse_story_request_with_identity(transient_text, allow_bare=True, allow_answer=True)
                    if capable and current.substate == 'individual_story_topic' else None)
                matched = None if explicit or answer else catalogue_choice(
                    transient_text, 'personal_story_theme', current.age_band, descriptor=current.scene_menu_descriptor)
                custom = explicit or answer or (parse_story_request_with_identity(transient_text, allow_bare=True) if capable else None)
                if matched:
                    payload["intent"] = matched
                elif custom:
                    bucket, topic, spoken_name = custom
                    payload["intent"] = "__custom_story__"
                    payload["custom_story_theme"] = bucket
                    payload["custom_story_topic"] = topic
                    if spoken_name:
                        payload["custom_story_guest_name"] = spoken_name
                else:
                    payload["intent"] = "unsupported_story_theme"
            elif current.mode in {"personal_story_generating", "personal_story_validating", "personal_story_playing"}:
                from .personal_story import parse_story_request_with_identity
                switched = parse_story_request_with_identity(transient_text, require_switch=True)
                if switched and PersonalStoryService(self.bounded_s2s).capable():
                    self._discard_personal_story(event.session_id)
                    bucket, topic, spoken_name = switched
                    payload["intent"] = "__switch_story__"
                    payload["custom_story_theme"] = bucket
                    payload["custom_story_topic"] = topic
                    if spoken_name:
                        payload["custom_story_guest_name"] = spoken_name
            elif (current.mode in {"bear_dialogue", "root_menu", "menu_ready", "game_menu", "fixed_story_menu",
                    "schedule_weather", "support_menu", "exhibition_menu_tutorial_buttons", "exhibition_menu_replay_buttons"}
                    or (current.mode == "exhibition_menu_wave" and _speech_ingress_guard is not None
                        and getattr(_speech_ingress_guard, "menu_tour_capture_current", lambda: False)())):
                from .personal_story import parse_story_request_with_identity
                invented = parse_story_request_with_identity(transient_text, require_invent=True)
                if invented and PersonalStoryService(self.bounded_s2s).capable():
                    bucket, topic, spoken_name = invented
                    payload["intent"] = "__invent_story__"
                    payload["custom_story_theme"] = bucket
                    payload["custom_story_topic"] = topic
                    if spoken_name:
                        payload["custom_story_guest_name"] = spoken_name
        # Transport-supplied timestamps cannot make the real welcome clock due.
        if (event.event_type == "WelcomeTimerFired" and current is not None
                and current.welcome_deadline_monotonic is not None
                and self.monotonic_now() < current.welcome_deadline_monotonic):
            return self._identity_result(event.session_id, "welcome_not_due")
        # Only the native output marks an owned ring finished after draining PCM.
        # Neither the transport timestamp nor a browser completion grants early speech.
        clinical_intro_finished = bool(
            event.event_type == "AudioCompleted" and current is not None
            and current.active_audio_id == "WELCOME_RING" and current.audio_status == "finished"
            and current.mode == "voice_welcome" and current.welcome_t0_monotonic is not None
            and self._active_audio.get(event.session_id, {}).get("_clinical_intro")
            and self.monotonic_now() >= current.welcome_t0_monotonic + CLINICAL_INTRO_SECONDS
            and self._audio_callback_is_current(event))
        private_welcome_ready = False
        if clinical_intro_finished:
            # A raw TTS fallback can be available while the configured voice is still working.
            preparation = self._private_welcomes.get(event.session_id)
            if preparation is not None and preparation.status != "personal_welcome_ready":
                clinical_intro_finished = False
        if clinical_intro_finished or (
                event.event_type == "WelcomeTimerFired" and current is not None
                and current.welcome_status == "pending" and current.mode == "voice_welcome"
                and current.welcome_deadline_monotonic is not None
                and self.monotonic_now() >= current.welcome_deadline_monotonic
                and accepted_monotonic >= current.welcome_deadline_monotonic):
            private_welcome_ready = self._choose_private_welcome(event.session_id, commit=False)
        self.canonical_runtime.menu_voice_capable = self._owned_menu_voice_capable()
        self.canonical_runtime.personal_story_capable = self.personal_story_available()
        self.canonical_runtime.personal_story_individual_capable = PersonalStoryService(self.bounded_s2s).capable()
        from .menu_capabilities import day_menu_items, information_kind
        self.canonical_runtime.day_menu_items = lambda sid: day_menu_items(self,sid)
        self.canonical_runtime.information_kind = lambda sid, kind: information_kind(self, sid, kind)
        if _action_guard is not None and not _action_guard():
            return self._identity_result(event.session_id, "stale_session_generation")
        if event.event_type == "SpeechStarted" and (_speech_interrupt_owner is None or not _speech_interrupt_owner.admitted()):
            return self._identity_result(event.session_id, "stale_session_generation")
        from .scene_menus import (MENU_GUIDE_MODES, _GUIDE_FOLLOW_UP, defer_menu_call,
                                  repeat_guide_followup_kind, story_guide_request)
        repeat_guide_followup_authorized = False
        if (self.canonical_runtime.exhibition_mode and event.event_type == 'SpeechReceived'
                and event.source == 'uart_audio' and current is not None and personal_welcome_answer_verified
                and getattr(_speech_ingress_guard, 'live_menu_input', False)
                and current.mode in MENU_GUIDE_MODES
                and current.substate != 'individual_story_topic'
                and payload.get('safety_severity') == 'none' and payload.get('intent') != 'help_request'):
            if current.mode in {'exhibition_menu_repeat_prompt', 'exhibition_menu_repeat_listen'}:
                kind = repeat_guide_followup_kind(transient_text, current)
                pending = getattr(current, '_repeat_guide_call', None)
                current._repeat_guide_call = None
                scope = self._repeat_guide_capture_scope(event.session_id, current, _speech_ingress_guard)
                now = self.monotonic_now()
                if scope is not None and kind in {'wake', 'check'}:
                    # Keep the prompt/yes-no timer; the second utterance may
                    # already be entering capture. No replay or response here.
                    current._repeat_guide_call = scope, now + _GUIDE_FOLLOW_UP
                    return self._identity_result(event.session_id, 'menu_guide_waiting')
                repeat_guide_followup_authorized = bool(
                    kind == 'question' and scope is not None and pending
                    and pending[0] == scope and now < pending[1])
            guide = story_guide_request(transient_text, current,
                                        repeat_followup=repeat_guide_followup_authorized)
            if guide:
                # Never retire a newer utterance for an optional explanation.
                owner = self._profile_context_generations.get(event.session_id, 0)
                ingress = getattr(self.s2s_audio, 'ingress', {}).get(event.session_id)
                if (getattr(ingress, 'active', False)
                        or event.session_id in getattr(self.s2s_audio, '_background_queued', {})):
                    defer_menu_call(current, owner, self.monotonic_now(), guide)
                    return self._identity_result(event.session_id, 'menu_guide_yields_to_speech')
                payload['intent'] = 'story_menu_guide'
                current._guide_owner = owner
            else:
                current._deferred_menu_call = None
        if (self.canonical_runtime.exhibition_mode and event.event_type == 'SpeechReceived'
                and event.source == 'uart_audio' and current is not None and personal_welcome_answer_verified
                and current.mode == 'game_active' and current.active_game_id in {'quiz', 'odd_one_out'}
                and current.game_audio_stage == 'prompt' and current.active_audio_id == 'GAME_PROMPT'
                and current.audio_status == 'playing' and payload.get('safety_severity') == 'none'
                and payload.get('intent') != 'help_request'
                and getattr(_speech_ingress_guard, 'game_capture_admitted', lambda: False)()):
            from .voice_controls import addressed_question_repeat
            if addressed_question_repeat(transient_text):
                ingress = getattr(self.s2s_audio, 'ingress', {}).get(event.session_id)
                if (getattr(ingress, 'active', False)
                        or event.session_id in getattr(self.s2s_audio, '_background_queued', {})):
                    return self._identity_result(event.session_id, 'game_repeat_yields_to_speech')
                payload['intent'] = 'game_question_repeat'
        if (event.event_type == "SpeechReceived" and current is not None and transient_text
                and payload.get("safety_severity") == "none" and personal_welcome_answer_verified
                and payload.get("intent") not in {"help_request", "story_menu_guide", "game_question_repeat"}
                and not current.mode.startswith("exhibition_")
                and current.mode not in {"voice_welcome", "personal_welcome_listen"}):
            from .story_creative_context import apply_creative_context_choice
            if apply_creative_context_choice(current.dialogue_memory, transient_text):
                # Do not let a live or suspended dialogue echo the forgotten
                # motif back into the story before the next frame is admitted.
                stored = self._game_callers.get(event.session_id)
                for dialogue in (self.conversation_contexts.get(event.session_id),
                                 stored["context"] if stored else None):
                    if dialogue is not None:
                        dialogue.history.clear()
            else:
                record_story_context_hint(current, transient_text)
        activity_notice_choice_authorized = False
        if (current is not None and event.event_type in {"AudioCompleted", "AudioFailed"}
                and current.active_audio_id == "ACTIVITY_UNAVAILABLE"
                and payload.get("response_id", payload.get("content_id")) == "ACTIVITY_UNAVAILABLE"
                and payload.get("playback_lease") == current.playback_lease):
            notice_context = self.conversation_contexts.get(event.session_id)
            pending_notice = getattr(notice_context, "_pending_activity_notice", None)
            if (pending_notice and pending_notice["state"] is current
                    and pending_notice["epoch"] == self._session_epochs.get(event.session_id, 0)
                    and pending_notice.get("lease") == current.playback_lease):
                from .activity_requests import activity_request_matches
                receipt = pending_notice["receipt"]
                activity_notice_choice_authorized = activity_request_matches(
                    receipt, receipt.utterance, pending_notice["action"], notice_context)
        menu_tour_terminal_owner = (self._menu_tour_capture_candidate(event.session_id)
            if event.event_type == 'AudioCompleted' and self._audio_callback_is_current(event) else None)
        question_terminal_scope = (self._onboarding_question_capture_scope(event.session_id)
            if event.event_type == 'AudioCompleted' and self._audio_callback_is_current(event) else None)
        early_word = False
        if (event.event_type == "SpeechReceived" and personal_welcome_answer_verified
                and current.mode == "game_active" and current.active_game_id == "word_game"
                and current.active_audio_id == "GAME_PROMPT" and current.audio_status == "playing"
                and current.game_engine_state is not None
                and same_game_scope and self.bounded_s2s is not None):
            # Check against the current chain without reserving a turn or mutating history.
            from .word_game import opening_state, play
            context = self.conversation_contexts.get(event.session_id)
            chain = getattr(context, "_word_state", None)
            if chain is None and current.game_engine_state.round == 0:
                chain = opening_state(current.game_engine_state.word_opener)
            if chain is not None:
                early_word = play(transient_text, chain, current.game_engine_state.age_band).accepted
        decision = self.canonical_runtime.handle(CanonicalEvent(
            event_type=event_type, session_id=event.session_id, sequence=event.sequence,
            state_version=state_version, source=event.source, payload=payload,
            correlation_id=event.correlation_id, timestamp=event.timestamp, monotonic_timestamp=accepted_monotonic,
        ), profile, transient_text=transient_text,
           stt_busy_authorized=_stt_busy_authorized,
           speech_started_authorized=_speech_interrupt_owner is not None,
           early_word_authorized=early_word,
           activity_notice_choice_authorized=activity_notice_choice_authorized,
           initiative_offer=_initiative_offer, initiative_execution=_initiative_execution,
           _voice_admission=voice_admission,
           private_welcome_ready=private_welcome_ready,
           clinical_intro_finished=clinical_intro_finished,
           personal_welcome_answer_verified=personal_welcome_answer_verified,
           newer_name_input=bool(event.event_type == 'SpeechReceived' and event.source == 'uart_audio'
               and current is not None and current.mode in {'exhibition_name_question', 'exhibition_name_capture'}
               and (getattr(getattr(self.s2s_audio, 'ingress', {}).get(event.session_id), 'active', False)
                    or event.session_id in getattr(self.s2s_audio, '_background_queued', {}))),
           game_confirmation_authorized=game_confirmation_authorized,
           repeat_guide_followup_authorized=repeat_guide_followup_authorized,
           catalogue_descriptor=catalogue_descriptor,
           menu_tour_answer_authorized=bool(event.event_type == 'SpeechReceived'
               and getattr(_speech_ingress_guard, 'menu_tour_capture_current', lambda: False)()),
           dialogue_fallback_authorized=dialogue_fallback_authorized,
           personal_story_authorized=personal_story_authorized,
           identity_event_authorized=identity_event_authorized,
           profile_adoption_authorized=adopting_profile,
           session_action_authorized=session_action_authorized,
           identity_context_present=self._has_private_identity_context(event.session_id),
           public_story_expiry=public_story,
           public_story_checkpoint_authorized=public_story_checkpoint_authorized,
           game_timer_authorized=game_timer_authorized, interaction_idle_authorized=interaction_idle_authorized,
           dialogue_idle_to_menu=(event.event_type == 'InteractionIdleExpired' and interaction_idle_authorized
               and self._engagement_owners.get(event.session_id, {}).get('stage') == 'chat'),
           **({"information_followup": information_followup} if information_followup is not None else {}))
        if clinical_intro_finished and decision["reason"] in {
                "welcome_started", "personal_welcome_started", "exhibition_name_question_started"}:
            self._cancel_welcome_timer(event.session_id)
        if decision["reason"] in {"welcome_started", "personal_welcome_started"}:
            self._choose_private_welcome(event.session_id)
        snapshot, effects = decision["state"], decision["effects"]
        if (event.event_type == 'DialogueFallback' and dialogue_fallback_authorized
                and event.source == 'dialogue_wait' and decision["reason"] == 'dialogue_hint'):
            hint_state = self.canonical_runtime.sessions[event.session_id]
            hint_state._native_quiet_hint_lease = (
                hint_state.playback_lease, self._session_epochs.get(event.session_id, 0),
                self._profile_context_generations.get(event.session_id, 0))
            from .voice_controls import spoken_turn as public_hint_words
            hint_state._native_quiet_hint_words = public_hint_words(next(
                (effect.get("text") for effect in effects if effect.get("content_id") == "DIALOGUE_RECOVERY"), ""))
        profile_adopted = decision['reason'] == 'profile_adopted'
        public_identity_preserved = decision["reason"] in {"public_game_identity_expired", "public_menu_identity_expired"}
        if decision["reason"] != "public_story_identity_expired":
            public_story = public_engagement = None
        exhibition_reset = bool(decision.get("reset_session"))
        prelift_expired = bool(event.event_type == "IdentityReadyExpired" and decision["reason"] == "identity_expired"
                              and previous_state is not None and previous_state.mode == "profile_ready")
        interaction_stopped = decision["reason"] == "interaction_idle"
        # A guest who replaces the phone during the first ring is back in
        # idle too. Cancel the welcome wave before waiting for native audio.
        welcome_aborted = decision["reason"] == "exhibition_standby" and event.event_type == "HandsetPlaced"
        sync_stop = (exhibition_reset or prelift_expired or interaction_stopped or welcome_aborted
                     or (session_action_authorized and event.event_type == "SessionCancel"))
        self.last_canonical_state = dict(snapshot)
        self.last_canonical_event = {"type": event_type, "source": event.source, "sequence": event.sequence, "session_id": event.session_id, "timestamp": event.timestamp, "monotonic_timestamp": accepted_monotonic, "correlation_id": event.correlation_id, "payload": dict(payload)}
        voice_open = bool(self.canonical_runtime.sessions[event.session_id].audio_open)
        auth_intent = str(payload.get("intent") or "")
        if (event_type == "VoiceIntentReady" and previous_state
                and previous_state.mode == "exhibition_age_prompt"
                and snapshot.get("mode") == "exhibition_name_capture"):
            # Mint the narrow transition only from the verified original
            # speech and the exact still-owned age question. A caller's
            # VoiceIntentReady/intent field cannot take this private prompt.
            age_lease = self._active_audio.get(event.session_id)
            auth_intent = ("verified_age_name_correction"
                if (event.event_type == "SpeechReceived" and personal_welcome_answer_verified
                    and previous_state.profile_status == "anonymous"
                    and previous_state.safety_severity == "none"
                    and previous_state.active_audio_id == "PHRASE_108"
                    and previous_state.playback_lease and age_lease
                    and age_lease.get("content_id") == "PHRASE_108"
                    and age_lease.get("playback_lease") == previous_state.playback_lease
                    and decision["reason"] == "exhibition_name_confirmation_started")
                else "")
        if event_type == 'DialogueFallback' and previous_state and previous_state.mode == 'exhibition_name_capture':
            # A client-provided intent cannot substitute for the wait owner.
            auth_intent = ('optional_name_skipped' if dialogue_fallback_authorized and _action_guard is not None
                           and event.source == 'name_wait' and payload.get('reason') == 'optional_name_wait'
                           and payload.get('step') == 1 and decision['reason'] == 'exhibition_name_skipped_to_age'
                           else '')
        if event_type in {"AudioCompleted", "AudioFailed"} and previous_state and previous_state.mode == "bear_dialogue":
            # Never grant a transition on a caller-supplied audio intent.
            auth_intent = ("dialogue_goodbye_terminal" if previous_state.active_audio_id in {"DIALOGUE_GOODBYE", "PHRASE_012"}
                           and decision["reason"] in {"dialogue_goodbye_finished", "dialogue_goodbye_failed"} else "")
        if event_type == "AudioCompleted" and previous_state and previous_state.mode == "fixed_story_choice_wave":
            auth_intent = ("story_choice_question_terminal"
                           if decision["reason"] == "story_choice_wave_complete"
                           and previous_state.active_audio_id == str(payload.get("response_id") or payload.get("content_id") or "") == "PHRASE_066"
                           and previous_state.playback_lease
                           and getattr(previous_state, "_story_choice_visual_ready_lease", None) == previous_state.playback_lease
                           and previous_state.playback_lease == payload.get("playback_lease") else "")
        if event_type in {"AudioCompleted", "AudioFailed"} and previous_state and previous_state.mode == "awaiting_handset":
            # This menu return belongs only to the matched pickup terminal
            # that failed its second verification, not a caller's audio intent.
            auth_intent = ("fixed_story_pickup_unavailable"
                           if decision["reason"] == "fixed_story_unavailable_after_handset"
                           and previous_state.pickup_ring_pending
                           and previous_state.pending_mode == "fixed_story_playing"
                           and previous_state.active_story_id
                           and previous_state.active_audio_id == payload.get("response_id")
                           and payload.get("response_id") in {"RINGTONE", "WELCOME_RING"}
                           and previous_state.playback_lease == payload.get("playback_lease")
                           else "")
        if (event_type == "HandsetLifted" and previous_state and previous_state.mode == "awaiting_handset"
                and snapshot.get("mode") == "support_menu"):
            auth_intent = ("lift_selected_support_menu" if previous_state.handset == "down"
                           and previous_state.pending_mode == "support_menu"
                           and decision["reason"] == "voice_open_pending_activity" else "")
        if event_type == "InteractionIdleExpired":
            # The graph receives this witness only from the accepted internal
            # deadline and its *pre*-transition quiet owner, never caller data.
            auth_intent = ("quiet_menu_expired" if interaction_idle_authorized
                and decision["reason"] == "interaction_idle" and snapshot.get("mode") == "idle"
                and self.canonical_runtime.quiet_menu_expires_to_idle(previous_state) else "")
        authorization = self.transition_authorizer.authorize(
            previous_state.mode if previous_state is not None else "idle",
            str(snapshot.get("mode") or "idle"),
            event_type,
            intent=auth_intent,
            safety_level=str(payload.get("safety_severity") or "none"),
        )
        if not authorization["ok"]:
            if previous_state is None:
                self.canonical_runtime.sessions.pop(event.session_id, None)
                rejected_state = {"mode": "idle", "state_version": 0}
            else:
                self.canonical_runtime.sessions[event.session_id] = previous_state
                rejected_state = previous_state.snapshot()
            self.last_canonical_state = dict(rejected_state)
            return {
                "reason": "transition_rejected",
                "state": rejected_state["mode"],
                "state_version": rejected_state["state_version"],
                "outputs": [{"type": "transition_rejected", "authorization": authorization}],
                "canonical_state": rejected_state,
            }
        if decision['reason'] in {'exhibition_age_unrecognized', 'exhibition_age_button_hint', 'exhibition_age_clarification_started'}:
            next_state = self.canonical_runtime.sessions[event.session_id]
            ingress = getattr(self.s2s_audio, 'ingress', {}).get(event.session_id)
            origin = getattr(_speech_ingress_guard, 'age_capture_origin', None)
            next_state._age_retry_started = next_state._age_retry_completed = None
            origin_ok = ((origin is not None and origin[0] is ingress
                          and ingress.speech_confirmations == origin[1] + 1)
                         or (origin is None and ingress is not None and not ingress.active))
            if (previous_state is not None and previous_state.mode == next_state.mode == 'exhibition_age_selection'
                    and origin_ok
                    and next_state.active_audio_id in {'PHRASE_075', 'AGE_CLARIFY'} and next_state.playback_lease):
                # The rejected utterance owns N; only a new post-endpoint
                # capture owner at N+1 may survive this exact retry.
                next_state._age_retry_started = (ref(ingress), ingress.speech_confirmations, previous_state.state_version,
                    next_state.state_version, next_state.playback_lease)
        age_retry_handoff = False
        if (question_terminal_scope is not None and previous_state is not None
                and decision['reason'] in {'exhibition_age_selection_started', 'exhibition_menu_repeat_listen_ready'}):
            next_state = self.canonical_runtime.sessions[event.session_id]
            completed = self._active_audio.get(event.session_id)
            if (next_state is current and next_state.mode == question_terminal_scope[9]
                    and next_state.state_version == previous_state.state_version + 1
                    and completed is not None and id(completed) == question_terminal_scope[4]
                    and next_state.active_audio_id is None and next_state.playback_lease is None):
                next_state._onboarding_question_completed = (question_terminal_scope, next_state.state_version,
                    getattr(next_state, '_navigation_epoch', 0))
                self._cancel_audio_timeout(event.session_id)
                completed['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
        if (event.event_type == 'AudioCompleted' and previous_state is not None
                and decision['reason'] in {'exhibition_age_retry_ready', 'exhibition_age_clarification_ready'} and self._audio_callback_is_current(event)):
            next_state = self.canonical_runtime.sessions[event.session_id]
            retry = getattr(next_state, '_age_retry_started', None)
            ingress = getattr(self.s2s_audio, 'ingress', {}).get(event.session_id)
            if (retry is not None and ingress is not None and retry[0]() is ingress
                    and retry[3:] == (previous_state.state_version, previous_state.playback_lease)
                    and previous_state.active_audio_id in {'PHRASE_075', 'AGE_CLARIFY'}
                    and next_state.state_version == previous_state.state_version + 1):
                next_state._age_retry_completed = (*retry, next_state.state_version)
                self._cancel_audio_timeout(event.session_id)
                self._active_audio[event.session_id]['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
                age_retry_handoff = True
        if (event.event_type == 'AudioCompleted' and previous_state is not None
                and decision['reason'] in {'exhibition_name_capture_started', 'exhibition_name_hint_finished',
                                           'exhibition_name_retry_ready'}
                and self._audio_callback_is_current(event)):
            completed = self._active_audio[event.session_id]
            next_state = self.canonical_runtime.sessions[event.session_id]
            if (decision['reason'] == 'exhibition_name_capture_started'
                    and previous_state.mode == 'exhibition_name_question'
                    and previous_state.active_audio_id == completed['content_id'] == 'PHRASE_099'
                    and previous_state.playback_lease == completed['playback_lease']
                    and next_state.mode == 'exhibition_name_capture' and next_state.active_audio_id is None
                    and next_state.playback_lease is None
                    and next_state.state_version == previous_state.state_version + 1):
                next_state._name_question_completed = (previous_state.state_version, previous_state.playback_lease,
                                                       next_state.state_version, None)
                # Retire only this exact lease. There is no next output to stop
                # or render yet, and no reason to flush a child's PCM prefix.
                self._cancel_audio_timeout(event.session_id)
                completed['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
            elif ((decision['reason'], completed['content_id']) in {
                    ('exhibition_name_hint_finished', 'NAME_BUTTON_HINT'),
                    ('exhibition_name_retry_ready', 'PHRASE_074')}
                    and previous_state.mode == next_state.mode == 'exhibition_name_capture'
                    and previous_state.active_audio_id == completed['content_id']
                    and previous_state.playback_lease == completed['playback_lease']
                    and next_state.state_version == previous_state.state_version + 1):
                receipt = (previous_state.state_version, previous_state.playback_lease, next_state.state_version)
                if completed['content_id'] == 'PHRASE_074':
                    next_state._name_retry_completed = receipt
                else:
                    next_state._name_hint_completed = receipt
                # Finalize this exact callback before any observer/provider await;
                # capture must not see a completed canonical hint with a live APP lease.
                self._cancel_audio_timeout(event.session_id)
                completed['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
        if (event.event_type == 'AudioCompleted' and previous_state is not None
                and decision['reason'] == 'root_menu_audio_finished' and self._audio_callback_is_current(event)):
            completed = self._active_audio[event.session_id]
            next_state = self.canonical_runtime.sessions[event.session_id]
            if (next_state is current and previous_state.mode == next_state.mode
                    and next_state.mode in {'root_menu', 'menu_ready'}
                    and previous_state.active_audio_id == completed['content_id']
                    and completed['content_id'] in {'PHRASE_008', 'SECTION_ROOT'}
                    and previous_state.playback_lease == completed['playback_lease']
                    and next_state.state_version == previous_state.state_version + 1
                    and next_state.active_audio_id is None and next_state.playback_lease is None):
                next_state._root_menu_audio_completed = (previous_state.state_version, previous_state.mode,
                    completed['content_id'], previous_state.playback_lease, id(completed),
                    self._session_epochs.get(event.session_id, 0),
                    self._profile_context_generations.get(event.session_id, 0),
                    getattr(next_state, '_navigation_epoch', 0), next_state.state_version)
                # Publish the terminal and release this exact APP lease before observers await.
                self._cancel_audio_timeout(event.session_id)
                completed['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
        if (menu_tour_terminal_owner is not None and previous_state is not None
                and decision['reason'] == 'exhibition_menu_audio_completed' and self._audio_callback_is_current(event)):
            completed = self._active_audio[event.session_id]
            next_state = self.canonical_runtime.sessions[event.session_id]
            owner, scope = menu_tour_terminal_owner
            if (next_state is current and previous_state.active_audio_id == completed['content_id'] == 'PHRASE_008'
                    and previous_state.playback_lease == completed['playback_lease']
                    and next_state.mode == 'exhibition_menu_wave'
                    and next_state.state_version == previous_state.state_version + 1
                    and next_state.active_audio_id is None and next_state.playback_lease is None):
                next_state._menu_tour_audio_completed = {'scope': scope, 'owner': ref(owner),
                    'version': next_state.state_version, 'navigation': getattr(next_state, '_navigation_epoch', 0)}
                self._cancel_audio_timeout(event.session_id)
                completed['status'] = 'finished'
                self._active_audio.pop(event.session_id, None)
        if event.event_type in {"AudioCompleted", "AudioFailed"} and self._audio_callback_is_current(event):
            completed = self._active_audio.get(event.session_id)
            next_state = self.canonical_runtime.sessions.get(event.session_id)
            if (completed is not None and completed.get("content_id") in {"RINGTONE", "WELCOME_RING"}
                    and (next_state is None or next_state.playback_lease != completed.get("playback_lease"))):
                self._cancel_audio_timeout(event.session_id)
                completed["status"] = "finished" if event.event_type == "AudioCompleted" else "failed"
                self._active_audio.pop(event.session_id, None)
        if event.event_type == "StoryPositionUpdated" and decision["reason"] == "story_checkpoint_updated":
            next_state = self.canonical_runtime.sessions.get(event.session_id)
            active_lease = self._active_audio.get(event.session_id)
            if (next_state is not None and next_state.mode == "story_paused"
                    and next_state.active_audio_id is None and active_lease is not None
                    and active_lease.get("content_id") == str(event.payload.get("story_id") or "")):
                self._invalidate_audio_lease(event.session_id, "paused")
        speech_interrupted = (event.event_type == "SpeechStarted" and decision["reason"] in
            {"speech_started_interrupted", "story_speech_started_paused"})
        if speech_interrupted:
            _speech_interrupt_owner.commit()
        # A newer event owns this session as soon as its transition is
        # accepted. Handset reset also fences work that is currently awaiting
        # a provider before any cleanup await can yield.
        # Internal completions may enrich their owning decision without
        # replacing its ingress revision.
        child_ack = (
            age_retry_handoff
            or (event.event_type == "StoryPositionUpdated" and event.source == "audio_pause")
            or (event.event_type in {"PersonalStoryReady", "PersonalStoryProgress", "AudioCompleted"} and personal_story_authorized)
            or (event.event_type == "DialogueFallback" and dialogue_fallback_authorized
                and decision["reason"] != "quiet_sequence_output_unavailable")
            or (speech_interrupted and previous_state is not None
                and previous_state.mode == snapshot.get('mode') == 'personal_story_generating'
                and previous_state.active_audio_id in {'PHRASE_079', 'PERSONAL_STORY_STARTING'}
                and previous_state.playback_lease == event.payload.get('playback_lease')
                and self._personal_story_scope(event.session_id,
                    self._personal_stories.get(event.session_id)))
            or (decision["reason"] in {"wellbeing_audio_finished", "wellbeing_audio_failed"}
                and previous_state is not None and previous_state.mode == snapshot.get("mode") == "wellbeing_check"
                and previous_state.support_question_kind == snapshot.get("support_question_kind")
                and previous_state.state_version == snapshot.get("state_version"))
        )
        previous_version = previous_state.state_version if previous_state is not None else -1
        # A physical key release/hold acknowledgement is telemetry, not a
        # replacement for the response triggered by its preceding press.
        semantic_effects = [item for item in effects if item.get("type") != "button_edge_ack"]
        takes_ownership = bool(semantic_effects) or snapshot.get("state_version") != previous_version or exhibition_reset
        if (self.canonical_runtime.exhibition_mode and decision["reason"] == "game_free_play"
                and snapshot.get("state_version") == previous_version
                and all(item.get("type") == "button_edge_ack" or
                        (item.get("type") == "game_lighting" and item.get("animation") == "ripple")
                        for item in effects)):
            # Apply the visual ripple without revoking unrelated use of this revision.
            takes_ownership = False
        if takes_ownership:
            if event.event_type == 'ClientProfileCleared' and decision['reason'] == 'profile_cleared':
                self._identity_replacements[event.session_id] = (self.canonical_runtime.sessions[event.session_id], None)
            elif event.event_type in {'HandsetLifted', 'HandsetPlaced', 'SessionCancel', 'SessionReset', 'AnonymousStart',
                                      'HardwareDisconnected'} or interaction_stopped:
                self._identity_replacements.pop(event.session_id, None)
        if (previous_state is not None and previous_state.mode == "safety_stop"
                and snapshot.get("mode") == "safety_stop" and not effects and not exhibition_reset):
            # Telemetry and a severity upgrade do not replace the initial
            # guidance owner while its old playback cleanup is draining.
            takes_ownership = False
        if (takes_ownership and self.max_json and self._max_client_boundary is not None
                and event.session_id == self._max_client_boundary.session_id
                and event.event_type in {"HandsetPlaced", "SessionCancel", "SessionReset", "AnonymousStart"}):
            # Fence Max only after canonical acceptance. Duplicate/stale handset
            # edges must not clear one side while the other retains its context.
            self._max_client_boundary.clear_client()
        revision = self._session_revisions.get(event.session_id, 0) + (1 if takes_ownership and not child_ack
            and not profile_adopted and not public_identity_preserved else 0)
        self._session_revisions[event.session_id] = revision
        if takes_ownership and not child_ack:
            if not profile_adopted:
                self._drop_public_story_transfer(event.session_id)
            if not profile_adopted and not public_identity_preserved:
                self._cancel_owned_text(event.session_id)
                self._cancel_game_cues(event.session_id)
        if profile_adopted:
            self._identity_requests[event.session_id] = profile_request
            self._canonical_profiles[event.session_id] = dict(profile or {})
            self._canonical_schedule_refs[event.session_id] = (profile or {}).get('schedule_ref')
            self._adopt_profile_context(event.session_id,
                preserve_guest_history=previous_state.profile_ref is None)
            transfer = self._public_story_checkpoint_transfers.get(event.session_id)
            if transfer is not None:
                transfer['profile_owner'] = (snapshot.get('profile_ref'), profile_request['request_id'])
            self._fence_profile_turn(event.session_id, revision)
        elif public_identity_preserved:
            self._profile_context_generations[event.session_id] = self._profile_context_generations.get(event.session_id, 0) + 1
            self._fence_profile_turn(event.session_id, revision)
        next_owner = self.canonical_runtime.sessions.get(event.session_id)
        if decision["reason"] == "dialogue_wait_for_child":
            context = self.conversation_contexts.get(event.session_id)
            pending = context.__dict__.pop("_pending_chat_playback", None) if context is not None else None
            marker = getattr(_speech_ingress_guard, "chat_capture_marker", None)
            capture = getattr(_speech_ingress_guard, "capture_current", None)
            if (pending is not None and len(pending) == 4 and marker is not None
                    and event.event_type == "SpeechReceived" and event.source == "uart_audio"
                    and personal_welcome_answer_verified and previous_state is not None and next_owner is not None
                    and previous_state.mode == next_owner.mode == "bear_dialogue"
                    and previous_state.handset == next_owner.handset == "up"
                    and previous_state.audio_open and next_owner.audio_open
                    and previous_state.safety_severity == next_owner.safety_severity == "none"
                    and previous_state.profile_ref == next_owner.profile_ref
                    and previous_state.identity_request_id == next_owner.identity_request_id
                    and getattr(previous_state, "_navigation_epoch", 0) == getattr(next_owner, "_navigation_epoch", 0)
                    and next_owner.state_version == previous_version + 1
                    and [effect.get("type") for effect in effects] == ["audio_stop", "capture_open"]
                    and pending[:2] == ((self._session_epochs.get(event.session_id, 0),
                        admitted_profile_generation, getattr(next_owner, "_navigation_epoch", 0), marker), previous_version)
                    and self._profile_context_generations.get(event.session_id, 0) == admitted_profile_generation
                    and callable(capture) and capture() and callable(_speech_lifecycle_guard)
                    and _speech_lifecycle_guard() and pending[3]()):
                # A single explicit no-output pause may carry this receipt forward.
                # Never extend it on a second pause or spend it after a stale/new visit.
                context._pending_chat_playback = (pending[0], next_owner.state_version,
                    pending[2], pending[3], time.monotonic() + 15.0)
        identity_owner_changed = bool(self.optional_identity and previous_state is not None
            and previous_state.identity_request_id != getattr(next_owner, "identity_request_id", None))
        identity_ended = bool(previous_state is not None and previous_state.profile_ref
                              and getattr(next_owner, "profile_ref", None) is None)
        identity_cleanup = (not public_identity_preserved and not profile_adopted) and (
            identity_owner_changed or identity_ended or (
                takes_ownership and event.event_type == "ClientProfileCleared")
        )
        if (identity_ended and self.max_json and event.event_type != "ClientProfileCleared"
                and self._max_client_boundary is not None
                and self._max_client_boundary.session_id == event.session_id):
            self._max_client_boundary.clear_client()
        journal_ending = ((takes_ownership and event.event_type in {"SessionStarted", "HandsetPlaced", "SessionCancel", "SessionReset", "AnonymousStart", "HardwareDisconnected"}) or interaction_stopped or exhibition_reset or identity_cleanup)
        self._journal_transition(event, previous_state, next_owner, decision["reason"], effects,
                                 journal_input_text, accepted=takes_ownership, ending=journal_ending)
        if journal_ending:
            self._session_epochs[event.session_id] = self._session_epochs.get(event.session_id, 0) + 1
            self._paused_story_playback.pop(event.session_id, None)
            self._discard_private_welcome(event.session_id)
        game_context = self.conversation_contexts.get(event.session_id)
        if (getattr(game_context, "_game_id", None) == "word_game"
                and (next_owner is None or next_owner.mode != "game_active"
                     or next_owner.active_game_id != "word_game")):
            self._drop_dialogue_context(event.session_id)
        pending_notice = getattr(game_context, "_pending_activity_notice", None)
        if pending_notice is not None:
            if (next_owner is pending_notice["state"] and next_owner.mode == "bear_dialogue"
                    and next_owner.activity_notice_target == "games"
                    and next_owner.active_audio_id == "ACTIVITY_UNAVAILABLE"
                    and pending_notice["epoch"] == self._session_epochs.get(event.session_id, 0)):
                pending_notice.setdefault("lease", next_owner.playback_lease)
            else:
                del game_context._pending_activity_notice
        if getattr(game_context, "initiative", None) is not None:
            if (next_owner is None or next_owner.mode != "bear_dialogue" or not next_owner.interaction_open
                    or next_owner.safety_severity != "none" or identity_cleanup
                    or decision["reason"] in {"initiative_declined", "initiative_offer_failed", "game_offered"}
                    or (getattr(previous_state, "pending_initiative", None) is not None
                        and not previous_state.pending_initiative.ready and decision["reason"] == "dialogue_turn")):
                game_context.initiative = None
                game_context.__dict__.pop("_initiative_consumed_nonce", None)
            elif decision["reason"] == "initiative_offer_ready":
                game_context.initiative = next_owner.pending_initiative
                if game_context.history and not game_context.history[-1][1]:
                    game_context.history[-1] = (game_context.history[-1][0],
                        game_context.initiative.text + " " + INITIATIVE_CONTROLS)
        if not profile_adopted:
            self._transition_dialogue_memory(
                event.session_id, event.event_type, previous_state,
                self.canonical_runtime.sessions.get(event.session_id),
                takes_ownership=takes_ownership, exhibition_reset=exhibition_reset,
                event_payload=event.payload,
            )
        # A fresh menu selection supersedes the root recording before the next
        # render. Close only its journal entry; do not cancel incoming speech.
        if (takes_ownership and event.event_type == 'ButtonPressed' and previous_state is not None
                and previous_state.mode in {'root_menu', 'menu_ready'} and next_owner is not None
                and next_owner.mode not in {'root_menu', 'menu_ready'}
                and previous_state.active_audio_id in {'SECTION_ROOT', 'PHRASE_008'}):
            prior = self._active_audio.get(event.session_id)
            if prior and prior.get('playback_lease') == previous_state.playback_lease:
                self._journal_audio_state(self._journal_audio_for_lease(event.session_id, prior), 'cancelled')
        opening_subject = None
        if takes_ownership and next_owner is not None:
            self._finish_spoken_prompt(event.session_id, next_owner, previous_state, event.event_type, payload)
            opening_subject = self._opening_subject(
                event.session_id, next_owner, decision['reason'],
                transient_text if event.event_type == 'SpeechReceived' and personal_welcome_answer_verified else None,
                reset=bool(identity_cleanup or profile_adopted or public_identity_preserved or exhibition_reset
                           or payload.get('safety_severity', 'none') != 'none'),
                event_type=event.event_type, event_payload=payload, effects=decision.get('effects', ()))
        if decision['reason'] == 'support_conversation_started':
            self._bounded_dialogue_context(event.session_id)
        if (game_context is not None and previous_state is not None and next_owner is not None
                and previous_state.mode in {"exhibition_name_capture", "exhibition_age_selection"}
                and next_owner.mode in {"exhibition_name_capture", "exhibition_age_prompt", "exhibition_age_selection"}
                and (previous_state.display_name != next_owner.display_name
                     or previous_state.onboarding_name_collected != next_owner.onboarding_name_collected)):
            # Refresh just the onboarding identity view, preserving committed turns/budget.
            fresh_name_context = self._canonical_audio_context(event.session_id)
            game_context.profile, game_context.system_prompt = fresh_name_context.profile, fresh_name_context.system_prompt
        if exhibition_reset or (session_action_authorized and event.event_type == "SessionCancel"):
            self._session_reset_waiters[event.session_id] = (
                asyncio.current_task(), asyncio.get_running_loop().create_future()
            )
        epoch = self._session_epochs.get(event.session_id, 0)
        state_owner = self.canonical_runtime.sessions.get(event.session_id)
        if (previous_state is not None and previous_state.mode == "fixed_story_choice_wave"
                and snapshot.get("mode") != "fixed_story_choice_wave"):
            self._cancel_lighting_wave(event.session_id)
        if public_story and public_story["offset_ms"] is None:
            transfer = {"old": public_story["old"], "story_id": public_story["story_id"],
                        "duration_ms": public_story["duration_ms"], "resume": public_story["resume"],
                        "epoch": epoch, "revision": revision, "state": state_owner,
                        "expires": self.monotonic_now() + 5.0,
                        "ready": asyncio.get_running_loop().create_future()}
            transfer["timer"] = asyncio.get_running_loop().call_later(
                5.0, lambda: self._drop_public_story_transfer(event.session_id)
                if self._public_story_checkpoint_transfers.get(event.session_id) is transfer else None)
            self._public_story_checkpoint_transfers[event.session_id] = transfer
        story_owner = self._personal_stories.get(event.session_id)
        if story_owner and (not state_owner or state_owner.mode not in STORY_MODES or not state_owner.interaction_open
                or self._session_epochs.get(event.session_id,0) != story_owner.epoch
                or (state_owner.profile_ref,state_owner.identity_request_id) != story_owner.identity
                or (story_owner.identity[0] and not self._identity_scope_live(event.session_id,"personalize"))):
            self._discard_personal_story(event.session_id)

        self._sync_game_timer(event.session_id)
        self._sync_silent_hold_timer(event.session_id)
        self._sync_menu_repeat_timer(event.session_id)
        if profile_adopted or public_identity_preserved:
            engagement = self._engagement_owners.get(event.session_id)
            if profile_adopted and previous_state is not None and previous_state.interaction_idle:
                # A validated card wakes parked activity as real user input.
                engagement = {'scope': self._engagement_scope(event.session_id),
                    'nonce': uuid.uuid4().hex, 'deadline': self.monotonic_now() + self.engagement_wait_seconds,
                    'busy': False, 'busy_resets_wait': True, 'completed_work': False}
                self._engagement_owners[event.session_id] = engagement
                self._observe_engagement_busy(event.session_id, engagement, self.monotonic_now())
                self._start_engagement_monitor()
            elif engagement is not None:
                engagement['scope'] = self._engagement_scope(event.session_id)
        else:
            # Free-light play owns even a tiny ripple without replacing
            # the semantic revision. Other contextual releases (short seven,
            # measured hold, exact current-owner chord) can genuinely commit
            # a round or one accepted prefix. Renew the existing inactivity
            # clock only after that same-run before/after evidence; a normal,
            # cancelled, stale or already-collected release is not activity.
            before_game = getattr(previous_state, 'game_engine_state', None)
            after_game = getattr(next_owner, 'game_engine_state', None)
            release_progress = bool(
                takes_ownership and event.event_type == "ButtonReleased"
                and event.payload.get("cancelled") is not True
                and previous_state is not None and previous_state.mode == "game_active"
                and previous_state.safety_severity == "none"
                and next_owner is not None and next_owner.safety_severity == "none"
                and before_game is not None and after_game is not None
                and before_game.run_id and before_game.run_id == after_game.run_id
                and before_game.game_id == after_game.game_id
                and (
                    (decision["reason"] in {"game_progress", "game_completed"}
                     and after_game.round == before_game.round + 1)
                    or (decision["reason"] == "game_pair_partial"
                        and after_game.round == before_game.round
                        and len(after_game.found) == len(before_game.found) + 1
                        and set(before_game.found) < set(after_game.found))
                    or (decision["reason"] == "game_sequence_partial"
                        and after_game.round == before_game.round
                        and after_game.pattern == before_game.pattern
                        and after_game.answer_index == before_game.answer_index + 1)
                )
            )
            game_play = release_progress or (
                decision["reason"] == "game_free_play"
                and (event.event_type == "ButtonPressed" or (
                    event.event_type == "ButtonReleased" and event.payload.get("button_id") == 7))
                and any(effect.get("type") == "game_lighting"
                        and effect.get("animation") == "ripple"
                        and effect.get("origin_button") == event.payload.get("button_id")
                        for effect in effects)
            )
            self._engagement_event(event, decision, accepted=takes_ownership or game_play,
                                   game_play=game_play, voice_activity=verified_voice_activity,
                                   voice_text=transient_text if verified_voice_activity else None)

        # Actual accepted canonical ownership, not a mutable state_version or
        # a guard polling side effect. Only specific real terminal routes can
        # reserve a completion; application cleanup below must still succeed.
        terminal_candidate = self._recovery_visit_generation.committed(
            self.canonical_runtime.sessions, event.session_id, previous_state,
            accepted=takes_ownership, terminal_authorized=bool(
                snapshot.get('handset') == 'down' and snapshot.get('mode') in {'idle', 'session_closed', 'soft_end'}
                and ((event_type == 'HandsetPlaced' and (
                        (event.source == 'physical_hid' and callable(_settled_handset_down))
                        or (event.source == 'physical_hotplug' and _action_guard is not None)))
                     or (event_type == 'InteractionIdleExpired' and interaction_idle_authorized and interaction_stopped)
                     or (event_type == 'SessionCancel' and session_action_authorized)
                     or (event_type == 'SessionReset' and event.source == 'physical_hotplug'
                         and _action_guard is not None and decision['reason'] == 'local_safety_closed'))))

        # A local safety signal must be visible before old audio cleanup awaits.
        if callable(self.technical_state_observer):
            try:
                self.technical_state_observer(snapshot, event)
            except Exception:
                self.canonical_diagnostics.append({"kind": "operator_observation_failed"})

        reset_sync_results: dict[str, dict[str, Any]] = {}
        local_safety_batch = snapshot.get("mode") == "safety_stop" and any(
            effect.get("type") == "audio_stop" for effect in effects)
        local_safety_cleanup_tasks: set[asyncio.Task[Any]] = set()

        def reset_sync_step(resource: str, action) -> None:
            # A failed device must not prevent another device or RAM owner
            # from being revoked. Report failure, never claim physical success.
            try:
                action()
                reset_sync_results[resource] = {"status": "completed"}
            except Exception as exc:
                failure = {"type": "cleanup_failed", "resource": resource,
                           "operation": "local_safety" if local_safety_batch else "interaction_idle" if interaction_stopped else "profile_ready_expiry" if prelift_expired else "exhibition_reset", "status": "failed",
                           "exception_type": type(exc).__name__}
                reset_sync_results[resource] = failure
                effects.append(dict(failure))
                self.canonical_diagnostics.append(dict(failure))
                self.runtime_status["session_cleanup_last_failure"] = dict(failure)
                logger.warning("canonical stop %s cleanup failed: %s", resource, type(exc).__name__)

        if sync_stop or local_safety_batch:
            # Physical hangup takes effect synchronously. Native/model audio
            # cleanup can await, fail or be cancelled; none may keep a stale
            # wave or tutorial lit after canonical handset-down was accepted.
            self._cancel_welcome_timer(event.session_id)
            self._cancel_menu_tutorial(event.session_id)
            self._cancel_lighting_wave(event.session_id)
            self._invalidate_audio_lease(event.session_id)
            closing_record = self.sessions.get(event.session_id)
            if closing_record is None and local_safety_batch:
                closing_record = SessionRecord(event.session_id, self.installation_id,
                    event.correlation_id or str(uuid.uuid4()), handset_up=snapshot.get("handset") == "up")
            if closing_record is not None:
                if not interaction_stopped and not local_safety_batch:
                    closing_record.handset_up = snapshot.get("handset") == "up"
                closing_record.cancellation_token += 1
                self.sessions.save(closing_record)
                reset_sync_step("audio", lambda: self.audio.cancel(closing_record.cancellation_token))
            cancel_effects = getattr(self.led, "cancel_effects", None)
            if local_safety_batch:
                # Commit capture closure and the complete safe frame before
                # the first provider await. Each device cleanup is independent.
                close_capture = getattr(self.s2s_audio, "close_capture", None)
                reset_sync_step("capture", lambda: close_capture(event.session_id)
                                if self.s2s_audio is not None else None)
                reset_sync_step("lighting_effects", lambda: cancel_effects(clear=False)
                                if callable(cancel_effects) else None)
                desired = dict(LED_PRESETS["SAFE_STOP"])
                reset_sync_step("lighting", lambda: self.led.set_elements(tuple(
                    LightingCommand(element, int(desired.get(element, 0)), 0)
                    for element in LIGHTING_ELEMENT_IDS)))
            else:
                def clear_lighting():
                    # Only an admitted technical stop can require a dark frame.
                    # A stale replug must never darken a superseding alert.
                    if (exhibition_reset and decision["reason"] == "local_safety_closed"
                            and event.source == "physical_hotplug" and _action_guard is not None
                            and getattr(getattr(self.led, "exhibition_effects", None), "_dark_standby", False)):
                        arm = getattr(getattr(self.led, "output", None), "require_next_dark", None)
                        if callable(arm):
                            arm()
                    if callable(cancel_effects):
                        cancel_effects(clear=True)
                    else:
                        self.led.clear_all()

                reset_sync_step("lighting", clear_lighting)
                # Preserve one retry on transient idle failure before any provider await.
                if interaction_stopped and reset_sync_results["lighting"]["status"] == "failed":
                    reset_sync_step("lighting", clear_lighting)

        button_current = (self.canonical_runtime.button_input_guard()
            if event.event_type in {'ButtonPressed', 'ButtonReleased', 'ButtonHeld', 'ButtonLongHeld'} else lambda: True)
        public_profile_audio = None
        content_id = state_owner.active_audio_id
        if ((state_owner.mode == 'game_active' and content_id in {'GAME_PROMPT', 'GAME_HINT', 'GAME_PRAISE', 'PHRASE_020'})
                or (state_owner.mode in {'root_menu', 'menu_ready', 'game_menu', 'fixed_story_menu', 'personal_story_theme', 'support_menu'}
                    and content_id and content_id.startswith(('SECTION_', 'MENU_')))
                or (state_owner.mode == 'fixed_story_playing' and content_id == state_owner.active_story_id
                    and content_id != STORY_ID)
                or (state_owner.mode == 'wellbeing_check' and content_id in HELP_AUDIO)
                or (state_owner.mode in {'bear_dialogue', 'support_intake'}
                    and (content_id in {'DIALOGUE_INTRO', 'DIALOGUE_RETURN', 'DIALOGUE_FINISH'}
                        or (content_id == 'CLINIC_INTRO' and state_owner.mode == 'bear_dialogue')
                        or (content_id == 'DIALOGUE_RECOVERY' and state_owner.safety_severity == 'none')))):
            public_profile_audio = (content_id, state_owner.playback_lease)
        if (((content_id == 'RINGTONE' and state_owner.handset_invitation)
                    or (content_id == 'WELCOME_RING' and state_owner.pickup_ring_pending))
                and any(e.get('type') == 'play_asset' and e.get('content_id') == content_id for e in effects)
                or (content_id in {'PHRASE_062', 'PHRASE_064'}
                    and any((e.get('type') == 'speak' and e.get('phrase_id') == content_id)
                        or (content_id == 'PHRASE_062' and e.get('type') == 'dialogue_prompt'
                            and e.get('content_id') == content_id
                            and e.get('text') == STORY_PAUSE_GUIDE)
                        for e in effects))):
            public_profile_audio = (content_id, state_owner.playback_lease)
        if (state_owner.mode in {'bear_dialogue', 'support_intake'} and state_owner.safety_severity == 'none'
                and state_owner.dialogue_recovery_count > 0 and content_id in {'PHRASE_104', 'PHRASE_074'}
                and any(e.get('type') == 'speak' and e.get('phrase_id') == content_id for e in effects)):
            public_profile_audio = (content_id, state_owner.playback_lease)
        guest_story_work = any(e.get('type') in {'generate_personal_story', 'play_personal_story'} for e in effects)
        def still_current() -> bool:
            return (
                button_current() and self._session_revisions.get(event.session_id) == revision
                and self._session_epochs.get(event.session_id, 0) == epoch
                and self.canonical_runtime.sessions.get(event.session_id) is state_owner
                and (profile_adopted or public_identity_preserved or fresh_profile_prepared
                    or self._profile_context_generations.get(event.session_id, 0) == admitted_profile_generation
                    or (guest_story_work and getattr(state_owner, '_guest_episode_adoption', None) == admitted_profile_generation
                        and (state_owner.mode == 'personal_story_generating'
                            or (state_owner.active_story_id == STORY_ID and state_owner.mode in STORY_MODES))
                        and self._identity_scope_live(event.session_id))
                    or (public_profile_audio is not None and public_profile_audio ==
                        (state_owner.active_audio_id, state_owner.playback_lease)))
                and (not (fresh_profile_prepared or profile_adopted) or identity_current is None or identity_current(False))
            )

        def stale_result() -> dict[str, Any]:
            current_state = self.canonical_runtime.sessions.get(event.session_id)
            current_snapshot = current_state.snapshot() if current_state is not None else {"mode": "idle", "handset": "down"}
            return {"reason": "stale_session_generation", "state": current_snapshot["mode"],
                    "state_version": current_snapshot.get("state_version", 0),
                    "outputs": [], "canonical_state": current_snapshot}

        guidance = next((item for item in effects
            if item.get("type") == "speak" and item.get("phrase_id") == "PHRASE_091"), None)
        if local_safety_batch and guidance is not None and voice_open:
            _safety_guidance.update(owner=state_owner, epoch=epoch,
                                   lease=guidance.get("playback_lease"), effect=guidance)

        if ((identity_cleanup and not fresh_profile_prepared)
                or (session_action_authorized and event.event_type == "SessionCancel")):
            # Fence all private context/audio before any provider cleanup await.
            # The replacement profile context is installed only after this event commits.
            self._drop_identity_owner(event.session_id)
            self._invalidate_audio_lease(event.session_id)
            old_record = self.sessions.get(event.session_id)
            if old_record is not None:
                old_record.child_id, old_record.anonymous = None, True
                old_record.cancellation_token += 1
                self.sessions.save(old_record)
                if not sync_stop:
                    self.audio.cancel(old_record.cancellation_token)
            await self._cleanup_session_resources(event.session_id, identity_request=profile_request,
                cleanup_tasks=local_safety_cleanup_tasks if local_safety_batch else None,
                preserve_public_story_transfer=bool(public_story))
            if not still_current():
                return stale_result()
            if public_engagement is not None:
                public_engagement.update(scope=self._engagement_scope(event.session_id),
                    completed_work=False, preserve_deadline=not public_story["resume"])
                self._engagement_owners[event.session_id] = public_engagement
                self._start_engagement_monitor()
            transfer = self._public_story_transfer(event.session_id)
            if transfer is not None and not transfer["ready"].done():
                transfer["ready"].set_result(None)

        if event.event_type == "ClientProfileReady" and decision["reason"] == "profile_ready":
            self._identity_requests[event.session_id] = profile_request

        record = self.sessions.get(event.session_id)
        if record is None:
            record = SessionRecord(event.session_id, self.installation_id, event.correlation_id or str(uuid.uuid4()),
                                   started_at=self.now(), last_activity_at=self.now())
            record.cancellation_token = self._session_epochs.get(event.session_id, 0)
        record.child_id = snapshot.get("profile_ref")
        record.anonymous = snapshot.get("profile_status") != "identified"
        record.handset_up = snapshot.get("handset") == "up"
        record.scenario_id, record.scenario_version = "canonical", "canonical_product/v1"
        record.current_node, record.last_sequence = snapshot.get("mode"), event.sequence
        # The stored reference identifies this context generation, not a patient or card.
        record.last_activity_at = self.now()
        record.state = Lifecycle.ENDED if snapshot.get("mode") in {"soft_end", "session_closed"} else Lifecycle.ACTIVE
        # A loose button edge on the cradle is not a new visit. Preserve
        # the event sequence, including the real six-hold progress, without
        # starting a five-minute active session on a rejected idle edge.
        quiet_edge = (event.event_type in {"ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld"}
                      and snapshot.get("mode") == "idle" and snapshot.get("handset") == "down"
                      and snapshot.get("substate") in {"idle", "silent_hold_cancelled"}
                      and not any(snapshot.get(k) for k in (
                          "interaction_active", "silent_hold_active", "silent_mode",
                          "pending_mode", "pending_game_id", "active_game_id", "active_audio_id",
                          "pending_tool", "profile_ref", "identity_request_id", "support_alert_kind"))
                      and snapshot.get("safety_severity") == "none")
        if interaction_stopped or prelift_expired or quiet_edge:
            record.state = Lifecycle.IDLE
        # Keep the same mutable effect objects visible while a playback adapter
        # reports its asynchronous lifecycle.
        self.last_canonical_effects = effects
        audio_failure: dict[str, Any] | None = None
        deferred_effects: list[dict[str, Any]] = []

        prepare_story_cue = None

        def dispatch_story_audio(response_id, asset_path, effect, *, asset_status="approved",
                                 offset_ms=0, duration_ms=None):
            nonlocal audio_failure
            try:
                self._play_owned_audio(event.session_id, response_id, asset_path,
                                       record.cancellation_token, effect,
                                       offset_ms=offset_ms, duration_ms=duration_ms)
            except Exception as exc:
                _set_audio_effect_status(effect, asset_status=asset_status, queued=False,
                                         resolution="audio_dispatch_failed")
                effect["audio_failure_type"] = type(exc).__name__
                self.record_audio_diagnostic("audio_dispatch_failed", content_id=response_id,
                                             exception_type=type(exc).__name__, session_id=event.session_id)
                self._invalidate_audio_lease(event.session_id, "failed")
                audio_failure = {"response_id": response_id, "token": record.cancellation_token,
                                 "playback_lease": effect.get("playback_lease"),
                                 "error_code": "audio_dispatch_failed"}
                return False
            _set_audio_effect_status(effect, asset_status=asset_status, queued=True)
            return True

        if not exhibition_reset:
            self.sessions.save(record)
        if (event.event_type in {"AnonymousStart", "SessionCancel", "SessionReset"}
                and snapshot.get("profile_ref") is None):
            self._canonical_profiles.pop(event.session_id, None)
            self._canonical_schedule_refs.pop(event.session_id, None)
        if event.event_type == "ClientProfileReady" and decision["reason"] == "profile_ready":
            self._canonical_profiles[event.session_id] = dict(profile or {})
            self._canonical_schedule_refs[event.session_id] = (profile or {}).get("schedule_ref")
        if decision["reason"] == "exhibition_handset_lifted" or (fresh_profile_prepared
                and decision['reason'] == 'profile_ready' and voice_open) or decision['reason'] == 'panel_session_started':
            self._prepare_private_welcome(event.session_id)
        if snapshot.get("mode") != "voice_welcome":
            self._discard_private_welcome(event.session_id)

        def preset_frame(preset, desired, transition_ms):
            # A logical zero can still follow a lit fill on fill_color firmware.
            # Quiet Home needs a dark starting point for the next chooser's fade.
            fill_only = preset == "GAME_EXIT_HOLD" or (
                preset == "ROOT_MENU" and state_owner.handset == "down" and not voice_open
                and getattr(self.settings, "venue_context", "clinical") == "clinical"
            )
            return tuple(LightingCommand(
                element, value, transition_ms,
                follow_fill=not (fill_only and element in INDICATOR_ELEMENTS and value == 0),
            ) for element, value in desired.items())

        def story_frame(frame, effect):
            # Decoration must not prevent the question, a new story or back.
            try:
                cancel = getattr(self.led, "cancel_effects", None)
                if callable(cancel):
                    cancel(clear=False)
                self.led.set_elements(frame)
            except Exception as exc:
                effect["resolution"] = "story_lighting_unavailable"
                logger.warning("Story lighting unavailable: %s", type(exc).__name__)

        # A dark standby is the clear already attempted by the protected
        # stop. Bright exhibition standby still owns a separate cue.
        dark_standby_attempted = (
            sync_stop and not local_safety_batch
            and getattr(getattr(self.led, "exhibition_effects", None), "_dark_standby", False)
        )
        pickup_lights = getattr(self.led, "exhibition_effects", None)
        # The quiet chooser owns this visual landing, not the retired game.
        # Its existing descriptor and input authority are already current.
        quiet_back_landing = (
            decision["reason"] == "game_exited_by_long_button"
            and state_owner is not None and state_owner.mode == "game_menu"
            and state_owner.handset == "down" and not voice_open
            and state_owner.safety_severity == "none"
            and callable(getattr(pickup_lights, "start_quiet_back_landing", None))
            and any(item.get("type") == "scene_menu_page" for item in effects)
        )
        if (getattr(pickup_lights, "pickup_active", False) and
                (state_owner is None or state_owner.handset != "up" or state_owner.safety_severity != "none"
                 or (event.event_type in {"ButtonPressed", "ButtonHeld", "ButtonLongHeld", "SessionCancel",
                                          "SessionReset", "HardwareDisconnected"} and takes_ownership))):
            pickup_lights.end_pickup(restore=bool(state_owner and state_owner.handset == "up"
                and state_owner.safety_severity == "none" and event.event_type.startswith("Button")))
        for effect_index, effect in enumerate(effects):
            if not still_current():
                return stale_result()
            # Canonical effects use ``type``; the readiness wave is an
            # existing diagnostic compatibility projection and uses ``action``.
            # Never expose an opaque ``unknown`` effect id to the UI.
            effect_kind = effect.get("type") or effect.get("action") or "effect"
            effect.setdefault("effect_id", f"{event.session_id}:{snapshot.get('state_version', 0)}:{effect_index}:{effect_kind}")
            kind = effect.get("type")
            if kind in {"speak", "play_asset", "play_fixed_story", "resume_fixed_story", "story_audio_resume", "play_placeholder",
                         "speak_dynamic", "support_question", "support_response"}:
                effect.setdefault("session_id", event.session_id)
                effect.setdefault("generation", int(self._session_epochs.get(event.session_id, 0)))
            # Clinical idle already cleared the lights in the protected synchronous stop.
            if sync_stop and (kind in {"lighting_dark", "standby_dark_started", "exhibition_effects_cancelled"}
                              or (kind == "standby_started" and (interaction_stopped or dark_standby_attempted))):
                effect["cleanup"] = dict(reset_sync_results["lighting"])
                effect["resolution"] = ("canonical_lighting_dark"
                    if reset_sync_results["lighting"]["status"] == "completed" else "lighting_cleanup_failed")
                continue
            if kind == "identity_cleared":
                if profile_request is None:
                    self._drop_identity_owner(event.session_id)
                effect["resolution"] = "private_identity_cleared"
            elif kind in {"standby_started", "standby_dark_started"}:
                start_standby = getattr(self.led, "start_standby", None)
                if callable(start_standby):
                    effect["lighting_effect"] = dict(start_standby(now=self.monotonic_now()))
                    effect["resolution"] = "canonical_standby_started"
                else:
                    cancel_effects = getattr(self.led, "cancel_effects", None)
                    if callable(cancel_effects):
                        effect["lighting_effect"] = dict(cancel_effects(clear=True))
                    else:
                        self.led.clear_all()
                    effect["resolution"] = "canonical_lighting_dark"
            elif kind == "lighting_dark":
                cancel_effects = getattr(self.led, "cancel_effects", None)
                if callable(cancel_effects):
                    effect["lighting_effect"] = dict(cancel_effects(clear=True))
                else:
                    self.led.clear_all()
                effect["resolution"] = "canonical_lighting_dark"
            elif kind == "rfid_reading_lighting":
                start_reading = getattr(self.led, "start_rfid_reading", None)
                if callable(start_reading):
                    effect["lighting_effect"] = dict(start_reading(now=self.monotonic_now()))
                    effect["resolution"] = "rfid_reading_lighting_started"
                else:
                    effect["resolution"] = "rfid_reading_lighting_unavailable"
            elif kind == "rfid_rejected_lighting":
                start_rejected = getattr(self.led, "start_rfid_rejected", None)
                if callable(start_rejected):
                    effect["lighting_effect"] = dict(start_rejected(now=self.monotonic_now()))
                    effect["resolution"] = "rfid_rejected_lighting_started"
                else:
                    effect["resolution"] = "rfid_rejected_lighting_unavailable"
            elif kind == "profile_ready_lighting":
                start_accepted = getattr(self.led, "start_rfid_accepted", None)
                start_ready = getattr(self.led, "start_profile_ready", None)
                if callable(start_accepted):
                    effect["lighting_effect"] = dict(start_accepted(tuple(range(1, 8)), now=self.monotonic_now()))
                    effect["resolution"] = "canonical_rfid_standby_started"
                elif callable(start_ready):
                    effect["lighting_effect"] = dict(start_ready(now=self.monotonic_now()))
                    effect["resolution"] = "canonical_profile_ready_started"
                else:
                    effect["resolution"] = "profile_ready_lighting_unavailable"
            elif kind == "lighting_wave_intent":
                if effect.get("pattern") == "handset_join" and callable(getattr(pickup_lights, "start_pickup", None)):
                    effect["lighting_effect"] = pickup_lights.start_pickup(
                        now=self.monotonic_now(), button=effect.get("button"),
                        home=state_owner.mode in {"root_menu", "menu_ready"},
                        keep_controls=state_owner.mode in {"game_active", "wellbeing_check"})
                    effect["resolution"] = "handset_join_started"
                    continue
                if (effect.get("pattern") == "silent_menu_fill"
                        and getattr(self.settings, "venue_context", "clinical") == "clinical"):
                    # Hold ticks already drove the wave. The following ROOT_MENU
                    # owns the sole terminal frame, without a default key-one flash.
                    effect["resolution"] = "silent_hold_wave_complete"
                    continue
                start_wave = getattr(self.led, "start_wave", None)
                start_age_wave = getattr(self.led, "start_age_selection_wave", None)
                pattern = str(effect.get("pattern") or "")
                if pattern == "story_choice_wave":
                    slots = [item["slot"] for item in state_owner.scene_menu_descriptor["items"]]
                    choice_ms = self._runtime_effect_value("lighting.story_choice_stage_ms", int(effect.get("stage_ms") or 420))
                    # Match actual slot count so short pages never sit dark waiting for missing slots.
                    self._schedule_lighting_wave_completion(event.session_id, record.cancellation_token,
                        "StoryChoiceWaveComplete", max(1, len(slots) or 5) * choice_ms)
                    if not slots:
                        continue
                if callable(start_wave):
                    wave_groups = None
                    selected_stage_ms = None
                    if pattern == "age_digits_wave" and callable(start_age_wave):
                        lighting = start_age_wave(now=self.monotonic_now(),
                            **({"preserve_current": True} if effect.get("preserve_current") else {}))
                    elif pattern == "age_digits_wave":
                        wave_groups = EXHIBITION_DIGIT_WAVE_GROUPS
                        lighting = start_wave(now=self.monotonic_now(), groups=wave_groups, hold_on_complete=True)
                    elif pattern == "menu_buttons_wave":
                        wave_groups = EXHIBITION_MENU_WAVE_GROUPS
                        selected_stage_ms = self._runtime_effect_value("lighting.menu_wave_stage_ms", EXHIBITION_WAVE_STAGE_MS)
                        lighting = start_wave(now=self.monotonic_now(), groups=wave_groups, hold_on_complete=True,
                            stage_duration_ms=selected_stage_ms)
                    elif pattern == "story_preparing_wave":
                        if event.event_type == "PersonalStoryReady":
                            # Keep the current phase until the first content write.
                            # Audio readiness alone neither restarts nor advances it.
                            effect["resolution"] = "story_preparing_wave_continues"
                            continue
                        selected = effect.get('button_id', 3)
                        selected = selected if type(selected) is int and 1 <= selected <= 5 else 3
                        order = [selected] + [b for b in range(1,7) if b != selected]
                        lighting = start_wave(now=self.monotonic_now(),
                            groups=tuple((BUTTON_FILL_ELEMENTS[b],) for b in order),
                            base_elements=(),
                            hold_on_complete=False, loop=True, stage_duration_ms=self._runtime_effect_value("lighting.story_wait_stage_ms", 900),
                            follow_fill=False)
                    elif pattern in {"story_playback_wave", "story_choice_wave"}:
                        if pattern == "story_choice_wave":
                            options = dict(groups=tuple((BUTTON_FILL_ELEMENTS[b],) for b in slots),
                                base_elements=tuple(BUTTON_DIGIT_ELEMENTS[b][1] for b in slots),
                                hold_on_complete=False, stage_duration_ms=choice_ms)
                        else:
                            options = dict(groups=STORY_PLAYBACK_WAVE_GROUPS, hold_on_complete=True,
                                loop=True, follow_fill=False, stage_duration_ms=self._runtime_effect_value(
                                    "lighting.story_playback_stage_ms", int(effect.get("stage_ms") or 620)))
                        try:
                            lighting = dict(start_wave(now=self.monotonic_now(), **options))
                        except Exception as exc:
                            effect["resolution"] = "story_wave_unavailable"
                            logger.warning("Story wave unavailable: %s", type(exc).__name__)
                            continue
                    else:
                        lighting = start_wave(now=self.monotonic_now(), hold_on_complete=bool(effect.get("hold_on_complete", True)), preserve_current=bool(effect.get("preserve_current", False)))
                    effect["lighting_effect"] = dict(lighting)
                    effect["generation"] = lighting.get("generation")
                    effect["resolution"] = "canonical_exhibition_wave_started"
                    completion_event = str(effect.get("completion_event") or "")
                    if completion_event in {"ExhibitionOnboardingComplete", "ExhibitionMenuWaveComplete"}:
                        delay_ms = (len(wave_groups or READINESS_WAVE_GROUPS) * selected_stage_ms
                                    if selected_stage_ms is not None else int(effect.get("completion_delay_ms") or
                                       len(wave_groups or READINESS_WAVE_GROUPS) * int(effect.get("stage_ms") or EXHIBITION_WAVE_STAGE_MS)))
                        self._schedule_lighting_wave_completion(
                            event.session_id, record.cancellation_token, completion_event, delay_ms,
                        )
                else:
                    effect["resolution"] = "canonical_wave_intent_recorded_without_effect_adapter"
            elif kind == "story_audio_pause":
                pause = getattr(self.audio, "pause", None)
                pause_task = None
                try:
                    if not callable(pause):
                        raise RuntimeError("story_pause_unavailable")
                    paused_owner = self._active_audio.get(event.session_id)
                    if (paused_owner is not None
                            and paused_owner.get("content_id") == effect.get("story_id")):
                        self._paused_story_playback[event.session_id] = dict(paused_owner)
                        if getattr(self.audio, "browser_story_checkpoints", False):
                            self._paused_story_playback[event.session_id]["browser_checkpoint_pending"] = True
                    outcome = pause()
                    if inspect.isawaitable(outcome):
                        pause_task = asyncio.ensure_future(outcome)
                        done, _ = await asyncio.wait({pause_task}, timeout=self.audio_cleanup_timeout_seconds)
                        if not done:
                            raise TimeoutError("story_pause_timeout")
                        if pause_task.cancelled():
                            raise RuntimeError("story_pause_cancelled")
                        outcome = pause_task.result()
                    if not still_current():
                        return stale_result()
                    if isinstance(outcome, dict) and str(outcome.get("story_id") or "") == str(effect.get("story_id") or ""):
                        offset_ms = outcome.get("offset_ms")
                        if type(offset_ms) is not int or offset_ms < 0:
                            raise ValueError("story_pause_invalid_position")
                        if effect.get("story_id") == STORY_ID:
                            owner = self._personal_stories.get(event.session_id)
                            if (not self._personal_story_scope(event.session_id,owner,checkpoint=True)
                                    or offset_ms > int(1000*owner.available_samples/owner.audio.sample_rate)):
                                raise ValueError("story_pause_invalid_position")
                            owner.checkpoint_ms = offset_ms
                        else:
                            asset = self.canonical_runtime.stories.get_verified(effect.get("story_id"))
                            if asset and offset_ms > int(asset.get("duration_ms") or 0):
                                raise ValueError("story_pause_invalid_position")
                        checkpoint = await self._receive_canonical_event(self._internal_followup(
                            event, "StoryPositionUpdated", "audio_pause",
                            {"story_id": effect.get("story_id"), "offset_ms": offset_ms},
                            "pause-position",
                        ))
                        if not still_current():
                            return stale_result()
                        effect["checkpoint"] = checkpoint.get("canonical_state", {}).get("story_checkpoint")
                        self._paused_story_playback.pop(event.session_id, None)
                        if (state_owner.mode == "story_paused" and state_owner.active_audio_id is None
                                and paused_owner is not None
                                and self._active_audio.get(event.session_id) is paused_owner):
                            self._invalidate_audio_lease(event.session_id, "paused")
                    effect["resolution"] = "story_audio_paused"
                except asyncio.CancelledError:
                    if pause_task is not None and not pause_task.done():
                        pause_task.cancel()
                        pause_task.add_done_callback(self._consume_detached_audio_cancel)
                    raise
                except Exception as exc:
                    if pause_task is not None and not pause_task.done():
                        pause_task.cancel()
                        pause_task.add_done_callback(self._consume_detached_audio_cancel)
                    if not still_current():
                        return stale_result()
                    # An unconfirmed position never authorizes a restart from zero.
                    self._paused_story_playback.pop(event.session_id, None)
                    self._invalidate_audio_lease(event.session_id, "failed")
                    record.cancellation_token += 1
                    try:
                        self.audio.cancel(record.cancellation_token)
                    except Exception as stop_error:
                        effect["stop_error_type"] = type(stop_error).__name__
                    effect["audio_cleanup"] = await self._cancel_audio_owner(
                        self.bounded_s2s, event.session_id, operation="story_pause_failure",
                        ownership_guard=still_current)
                    if not still_current():
                        return stale_result()
                    effect.update(resolution="story_audio_pause_failed", error_type=type(exc).__name__)
                    audio_failure = {"response_id": effect.get("story_id") if speech_interrupted else "PHRASE_062", "token": record.cancellation_token,
                        "playback_lease": state_owner.playback_lease, "error_code": "story_pause_failed"}
                    break
            elif kind == "story_audio_resume":
                story_id = str(effect.get("story_id") or "")
                manifest = getattr(self.canonical_runtime, "stories", None)
                verified = manifest.get_verified(story_id) if manifest else None
                placeholder = manifest.get_development_placeholder() if manifest and self.allow_development_placeholders else None
                asset = verified or placeholder
                checkpoint = effect.get("checkpoint") if isinstance(effect.get("checkpoint"), dict) else {}
                offset_ms = int(checkpoint.get("offset_ms") or 0)
                if not voice_open:
                    _set_audio_effect_status(effect, asset_status=str((asset or {}).get("status") or ("approved" if asset else "absent")),
                                             queued=False, resolution="audio_deferred_handset_down")
                elif asset:
                    response_id = story_id
                    remaining_ms = max(0, int(asset.get("duration_ms") or 0) - offset_ms)
                    queued = dispatch_story_audio(
                        response_id, str(asset["audio_file"]), effect, offset_ms=offset_ms,
                        asset_status="approved" if verified else "placeholder",
                        duration_ms=remaining_ms if verified else None,
                    )
                    self._paused_story_playback.pop(event.session_id, None)
                    if queued:
                        effect["resolution"] = "story_audio_resumed"
                        effect["offset_ms"] = offset_ms
                    else:
                        audio_failure.update(error_code="story_resume_failed", playback_lease=state_owner.playback_lease)
                else:
                    effect["resolution"] = "story_audio_resume_unavailable"
                    self._invalidate_audio_lease(event.session_id, "failed")
                    self._paused_story_playback.pop(event.session_id, None)
                    audio_failure = {"response_id": story_id, "token": record.cancellation_token,
                        "playback_lease": state_owner.playback_lease, "error_code": "story_resume_failed"}
            elif kind == "lighting_wave_pause":
                engine = getattr(self.led, "exhibition_effects", None)
                pause_effect = getattr(engine, "pause_effect", None)
                effect["lighting_effect"] = dict(pause_effect(now=self.monotonic_now())) if callable(pause_effect) else {"effect": "unavailable"}
                effect["resolution"] = "story_wave_paused"
            elif kind == "lighting_wave_resume":
                engine = getattr(self.led, "exhibition_effects", None)
                resume_effect = getattr(engine, "resume_effect", None)
                effect["lighting_effect"] = dict(resume_effect(now=self.monotonic_now())) if callable(resume_effect) else {"effect": "unavailable"}
                effect["resolution"] = "story_wave_resumed"
            elif kind == "lighting_story_pause_flash":
                resume_ready = self.canonical_runtime._confirmed_story_checkpoint(state_owner)
                if (effect.get("public_expiry_frame") is True
                        and state_owner.mode == "story_paused"):
                    cancel_effects = getattr(self.led, "cancel_effects", None)
                    if callable(cancel_effects):
                        cancel_effects(clear=False)
                    fills = {BUTTON_FILL_ELEMENTS[7]}
                    follows_fill = set()
                    if resume_ready:
                        fills.add(BUTTON_FILL_ELEMENTS[6])
                        follows_fill.update((BUTTON_DIGIT_ELEMENTS[6][1], PICTOGRAM_ELEMENTS[6]))
                    # A single owner replaces the old playback targets. Keep
                    # the printed Back control usable without a lit symbol.
                    self.led.set_elements(tuple(
                        LightingCommand(element, int(element in fills), 0,
                                        follow_fill=element not in INDICATOR_ELEMENTS or element in follows_fill)
                        for element in LIGHTING_ELEMENT_IDS
                    ))
                else:
                    fills = {BUTTON_FILL_ELEMENTS[7]}
                    follows_fill = set()
                    if resume_ready:
                        fills.add(BUTTON_FILL_ELEMENTS[6])
                        follows_fill.update((BUTTON_DIGIT_ELEMENTS[6][1], PICTOGRAM_ELEMENTS[6]))
                    self.led.set_elements(tuple(
                        LightingCommand(element, int(element in fills), 180 if element in BUTTON_FILL_ELEMENTS.values() else 0,
                                        follow_fill=element not in INDICATOR_ELEMENTS or element in follows_fill)
                        for element in LIGHTING_ELEMENT_IDS
                    ))
                effect["resolution"] = "story_pause_resume_cue"
            elif kind == "lighting_select_button":
                button = int(effect.get("button", 0))
                element_id = BUTTON_FILL_ELEMENTS.get(button)
                if element_id is None:
                    effect["resolution"] = "invalid_button"
                else:
                    target = int(effect.get("state", 1))
                    age_confirmation = (effect.get("age_confirmation_frame") is True
                                        and state_owner.mode == "exhibition_age_complete")
                    start_ack = getattr(self.led, "start_age_confirmation", None)
                    if age_confirmation and target and callable(start_ack):
                        start_ack(button, now=self.monotonic_now())
                    else:
                        cancel_effects = getattr(self.led, "cancel_effects", None)
                        if callable(cancel_effects):
                            cancel_effects(clear=False)
                        if age_confirmation:
                            # Simple/mock adapters without a scheduler.
                            channels = (element_id, *(el for el in LIGHTING_ELEMENT_IDS if el != element_id))
                            self.led.set_elements(tuple(
                                LightingCommand(el, target if el == element_id else 0, 120) for el in channels
                            ))
                        else:
                            self.led.set_element(element_id, target)
                    effect["resolution"] = "selected_button_fill_lit"
                    effect["element_id"] = element_id
            elif kind == "play_asset":
                asset_id = str(effect.get("content_id") or effect.get("asset_id") or "")
                asset_path = str(effect.get("asset_id") or "")
                ring_invitation = (asset_id == "RINGTONE" and asset_path == "assets/sounds/ringtone.wav"
                    and state_owner.handset_invitation is not None and state_owner.handset == "down"
                    and state_owner.interaction_open and state_owner.active_audio_id == "RINGTONE")
                if (voice_open or ring_invitation) and asset_id and asset_path:
                    try:
                        self._play_owned_audio(event.session_id, asset_id, asset_path,
                                               record.cancellation_token, effect)
                    except Exception as exc:
                        _set_audio_effect_status(effect, asset_status="approved", queued=False,
                                                 resolution="audio_dispatch_failed")
                        effect["audio_failure_type"] = type(exc).__name__
                        self.record_audio_diagnostic("audio_dispatch_failed", content_id=asset_id,
                                                     exception_type=type(exc).__name__, session_id=event.session_id)
                        # The ringtone is optional. Continue to the welcome
                        # timer; a failed recorded welcome has its own safe stop.
                        self._invalidate_audio_lease(event.session_id, "failed")
                        audio_failure = {"response_id": asset_id, "token": record.cancellation_token,
                                         "error_code": "audio_dispatch_failed"}
                    else:
                        _set_audio_effect_status(effect, asset_status="approved", queued=True,
                                                 resolution="canonical_asset_queued")
                else:
                    effect["asset_status"] = "absent"
                    effect["audio_status"] = "unavailable"
                    effect["audio_queued"] = False
                    effect["resolution"] = "asset_requires_handset"
            elif kind == "exhibition_effects_cancelled":
                cancel_effects = getattr(self.led, "cancel_effects", None)
                effect["lighting_effect"] = dict(cancel_effects(clear=True)) if callable(cancel_effects) else {"effect": "unavailable"}
                effect["resolution"] = "exhibition_effects_cancelled"
            elif kind == "exhibition_menu_tutorial_skip":
                # The canonical button edge is the user-facing skip gesture;
                # cancel the scheduled recorded tutorial clock immediately so
                # a late MenuTutorialStep cannot overwrite menu_ready.
                self._cancel_menu_tutorial(event.session_id)
                effect["resolution"] = "exhibition_menu_tutorial_clock_cancelled"
            elif kind == "standby_breathing_started":
                start_standby = getattr(self.led, "start_standby", None)
                if callable(start_standby):
                    effect["lighting_effect"] = dict(start_standby(now=self.monotonic_now()))
                    effect["resolution"] = "canonical_standby_started"
                else:
                    self.led.clear_all()
                    effect["resolution"] = "canonical_standby_dark"
            elif kind == "exhibition_reset":
                effect["resolution"] = "canonical_exhibition_session_reset"
            elif kind == "welcome_timer_scheduled":
                effect["timer_status"] = "pending"
                self._schedule_exhibition_welcome(event.session_id, float(effect["deadline_monotonic"]))
            elif kind == "welcome_timer_cancelled":
                effect["timer_status"] = "cancelled"
                self._cancel_welcome_timer(event.session_id)
            elif kind in {"audio_stop", "welcome_ring_stop"}:
                if not local_safety_batch:
                    record.cancellation_token += 1
                    self._invalidate_audio_lease(event.session_id)
                if sync_stop or local_safety_batch:
                    effect["sync_cleanup"] = dict(reset_sync_results.get("audio", {"status": "not_owned"}))
                else:
                    try:
                        self.audio.cancel(record.cancellation_token)
                        if event.event_type == "HardwareDisconnected":
                            effect["sync_cleanup"] = {"status": "completed"}
                    except Exception:
                        if event.event_type != "HardwareDisconnected":
                            raise
                        effect["sync_cleanup"] = {"status": "failed", "error_code": "hardware_audio_stop_failed"}
                        self.canonical_diagnostics.append({"kind": "hardware_audio_stop_failed"})
                        logger.warning("hardware disconnect audio stop failed")
                if kind == "welcome_ring_stop":
                    # The ringtone has no S2S turn to drain. The greeting deadline
                    # must not await native preparation cleanup.
                    continue
                if hasattr(self, "_cancel_game_prewarm"):
                    self._cancel_game_prewarm(event.session_id)
                if (event.event_type == 'ButtonPressed' and event.payload.get('button_id') == 6
                        and state_owner.mode == 'personal_story_theme' and state_owner.audio_open
                        and decision['reason'] in {'personal_story_individual_unavailable',
                                                   'personal_story_topic_requested'}
                        and state_owner.active_audio_id in {'PERSONAL_STORY_TOPIC', 'DIALOGUE_FINISH'}
                        and state_owner.playback_lease and still_current()):
                    ack = getattr(self.led, 'start_selection_ack', None)
                    if callable(ack):
                        # The old lease has been invalidated. Acknowledge this
                        # selection before awaiting its provider teardown; do
                        # not start the question or change the chooser here.
                        lit = {e for b in state_owner.scene_menu_descriptor['buttons']
                               if b != 7 for e in BUTTON_ELEMENTS.get(b, ())}
                        frame = tuple(LightingCommand(e, int(e in lit), 0) for e in LIGHTING_ELEMENT_IDS)
                        ack(6, next_commands=frame, now=self.monotonic_now())
                if speech_interrupted and self.s2s_audio is not None:
                    effect["audio_cleanup"] = await self._cancel_audio_owner(
                        self.s2s_audio, event.session_id,
                        operation="speech_started",
                        ownership_guard=still_current, preserve_capture=True)
                elif self.bounded_s2s is not None:
                    effect["audio_cleanup"] = await self._cancel_audio_owner(
                        self.bounded_s2s, event.session_id, operation="audio_stop",
                        ownership_guard=still_current,
                        cleanup_tasks=local_safety_cleanup_tasks if local_safety_batch else None,
                    )
                if not still_current():
                    return stale_result()
                if not speech_interrupted and self.s2s_audio is not None and self.s2s_audio is not self.bounded_s2s:
                    # Resolve the current successor *inside* the cancellation
                    # task. A second utterance can finish during its scheduling.
                    scope = None
                    if (event.event_type == "SpeechReceived" and event.source == "uart_audio"
                            and previous_state is not None and state_owner.audio_open
                            and state_owner.handset == "up" and not state_owner.interaction_idle
                            and state_owner.safety_severity == "none"
                            and previous_state.profile_status == state_owner.profile_status):
                        if (previous_state.mode in {"exhibition_name_capture", "exhibition_name_question"}
                                and state_owner.profile_status == "anonymous"
                                and ((decision["reason"] == "exhibition_age_question_started"
                                      and state_owner.onboarding_name_collected and state_owner.mode == "exhibition_age_prompt")
                                     or (decision["reason"] == "exhibition_name_confirmation_started"
                                         and state_owner.pending_name and not state_owner.name_confirmation_ready
                                         and state_owner.mode == "exhibition_name_capture"))):
                            scope = "guest_name"
                        elif (personal_welcome_answer_verified and payload.get("intent") != "help_request"
                              and previous_state.audio_open and previous_state.handset == "up"
                              and not previous_state.interaction_idle
                              and previous_state.safety_severity == "none"
                              and previous_state.profile_ref == state_owner.profile_ref
                              and previous_state.identity_request_id == state_owner.identity_request_id
                              and getattr(_speech_ingress_guard, "live_menu_input", False)
                              and _speech_lifecycle_guard is not None and _speech_lifecycle_guard()):
                            # A verified physical utterance changed the activity.
                            # Keep only an already-admitted successor from this
                            # capture as safety evidence, never its scene authority.
                            scope = "native_voice"
                    if (event.event_type == "PersonalStoryReady" and personal_story_authorized
                            and self._same_story_safety_pending(event.session_id, state_owner)):
                        # Initial story admission already revoked ordinary
                        # recording authority. Do not cancel that exact
                        # successor again at this internal playback stage.
                        effect["s2s_cleanup"] = {"status": "preserved_owned_safety", "operation": "audio_stop"}
                    else:
                        effect["s2s_cleanup"] = await self._cancel_audio_owner(
                            self.s2s_audio, event.session_id, operation="audio_stop",
                            safety_boundary=(event.sequence, epoch, scope) if scope else None,
                            button_navigation=event.event_type == "ButtonPressed",
                            ownership_guard=still_current,
                            cleanup_tasks=local_safety_cleanup_tasks if local_safety_batch else None,
                        )
            elif kind == "lighting":
                elements = tuple(int(element_id) for element_id in effect.get("elements", ()))
                target_state = int(effect.get("state", 0))
                if target_state == 1:
                    cancel_effects = getattr(self.led, "cancel_effects", None)
                    if callable(cancel_effects):
                        cancel_effects(clear=False)
                    active_set = set(elements)
                    default_fade = 140 if state_owner.safety_severity == "none" else 0
                    transition_ms = effect.get("transition_ms", default_fade)
                    transition_ms = max(0, min(500, transition_ms)) if type(transition_ms) is int else 0
                    self.led.set_elements(tuple(
                        LightingCommand(
                            element_id,
                            int(element_id in active_set),
                            transition_ms,
                            follow_fill=(element_id in active_set or element_id not in INDICATOR_ELEMENTS),
                        )
                        for element_id in LIGHTING_ELEMENT_IDS
                    ))
                else:
                    for element_id in elements:
                        self.led.set_element(element_id, target_state)
            elif kind == "lighting_handset_invitation":
                button = int(effect["button"])
                elements = (BUTTON_DIGIT_ELEMENTS[button][1],)
                if button == 6 and state_owner.pending_mode == "bear_dialogue":
                    elements += (PICTOGRAM_ELEMENTS[6],)
                effect["lighting_effect"] = self.led.start_breathing(
                    now=self.monotonic_now(), elements=elements, base_elements=(),
                    phase="handset_required", preserve_current=False, restart_phase=True,
                    **self._runtime_breathing_options())
            elif kind == "scene_menu_page":
                descriptor=effect["descriptor"]
                if (snapshot.get("mode") == "game_menu"
                        and any(item.get("type") == "game_lighting" and item.get("animation") == "success"
                                and item.get("next_preset") == "GAME_MENU" for item in effects)
                        and getattr(getattr(self.led, "exhibition_effects", None), "wave_phase", None) == "game_success"):
                    # This same completion's wave already owns the final menu frame.
                    continue
                after_wave = decision["reason"] == "story_choice_wave_complete"
                cancel_effects=getattr(self.led,"cancel_effects",None)
                if not after_wave and callable(cancel_effects): cancel_effects(clear=False)
                buttons=descriptor["buttons"]
                answer_button = effect.get("answer_button")
                if (state_owner.mode == "schedule_weather" and state_owner.audio_open
                        and answer_button in buttons and answer_button in (1, 2, 3)):
                    # All choices remain readable. Only the selected key's
                    # fill pulses until this answer finishes or is replaced.
                    effect["lighting_effect"] = self.led.start_breathing(
                        now=self.monotonic_now(), elements=(BUTTON_FILL_ELEMENTS[answer_button],),
                        base_elements=tuple(BUTTON_DIGIT_ELEMENTS[b][1] for b in buttons if b != 7),
                        phase="day_answer", **self._runtime_breathing_options())
                    continue
                if (state_owner.scene_menu_phase == "narrating" and state_owner.audio_open
                        and getattr(self.audio, "menu_cues_supported", False)
                        and getattr(self.audio, "private_pcm_stream_supported", False)):
                    buttons = ()
                    if not effect.get("transition_ms"):
                        effect["transition_ms"] = 140
                if (not state_owner.audio_open and snapshot.get("mode") in
                        {"fixed_story_menu", "personal_story_theme", "schedule_weather"}):
                    digits = tuple(BUTTON_DIGIT_ELEMENTS[int(item["slot"])][1] for item in descriptor["items"])
                    # Six requests a spoken topic in this scene, but pages elsewhere.
                    # Seven is the printed Back arrow in all three choosers.
                    controls = ()
                    if 6 in buttons and getattr(self.settings, "venue_context", "clinical") == "clinical":
                        if snapshot["mode"] == "personal_story_theme":
                            digits += (BUTTON_DIGIT_ELEMENTS[6][1],)
                        else:
                            controls = (BUTTON_DIGIT_ELEMENTS[6][1],)
                    if digits:
                        effect["lighting_effect"] = self.led.start_breathing(
                            now=self.monotonic_now(), elements=digits,
                            base_elements=controls, phase="handset_required", **self._runtime_breathing_options())
                        engine = getattr(self.led, "exhibition_effects", None)
                        if (snapshot["mode"] == "personal_story_theme"
                                and getattr(self.settings, "venue_context", "clinical") == "clinical"
                                and hasattr(engine, "watch_breathing_element")):
                            def story_six_available(owner=state_owner, page_generation=state_owner.scene_menu_generation):
                                if (self.canonical_runtime.sessions.get(owner.session_id) is not owner
                                        or owner.scene_menu_generation != page_generation
                                        or owner.mode != "personal_story_theme" or owner.handset != "down"
                                        or owner.scene_menu_active != owner.mode or not owner.scene_menu_descriptor
                                        or owner.safety_severity != "none"):
                                    return False
                                # The existing admission check consumes local receipts only.
                                try:
                                    available = (getattr(self.audio, "private_pcm_supported", False)
                                        and callable(getattr(self.audio, "play_pcm_owned", None))
                                        and PersonalStoryService(self.bounded_s2s).capable())
                                except Exception as exc:
                                    logger.warning("story_menu_preflight_failed type=%s", type(exc).__name__)
                                    available = False
                                return self.canonical_runtime.refresh_silent_story_six(owner, available)

                            engine.watch_breathing_element(BUTTON_DIGIT_ELEMENTS[6][1], story_six_available)
                        continue
                lit={
                    element
                    for button in buttons
                    for element in (
                        ()
                        if int(button) == 7
                        else BUTTON_ELEMENTS.get(int(button), ())
                    )
                }
                default_fade = 160 if state_owner.safety_severity == 'none' else 0
                frame = tuple(LightingCommand(element, int(element in lit),
                    int(effect.get('transition_ms', default_fade)) if element != BUTTON_DIGIT_ELEMENTS[7][1] else 0)
                    for element in LIGHTING_ELEMENT_IDS)
                if quiet_back_landing:
                    effect["lighting_effect"] = pickup_lights.start_quiet_back_landing(
                        frame, now=self.monotonic_now())
                    effect["resolution"] = "quiet_back_landing_started"
                elif after_wave:
                    story_frame(frame, effect)
                else:
                    self.led.set_elements(frame)
            elif kind == "narrate_scene_menu":
                from .scene_menus import MENU_PCM_MODES
                def menu_current():
                    return bool(still_current() and state_owner.audio_open
                        and state_owner.mode==MENU_PCM_MODES.get(effect.get("content_id"))
                        and state_owner.scene_menu_phase=="narrating"
                        and state_owner.playback_lease==effect.get("playback_lease"))
                try:
                    text=str(state_owner.scene_menu_descriptor.get("spoken_text") or "")
                    streamed=await self._stream_menu_audio(event.session_id,text,effect,
                        record.cancellation_token,menu_current)
                    if not menu_current():return stale_result()
                    if streamed is None:
                        audio=await self._render_typed_audio(event.session_id,text,effect,
                            record.cancellation_token,menu_current)
                        if not menu_current():return stale_result()
                        if audio is None:raise RuntimeError("menu_audio_unavailable")
                        self._play_typed_audio(event.session_id,audio,effect,record.cancellation_token,journal_text=text)
                    elif not streamed:
                        raise RuntimeError("menu_audio_unavailable")
                    _set_audio_effect_status(effect,asset_status="approved",queued=True,resolution="scene_menu_audio_queued")
                except Exception:
                    if not still_current():return stale_result()
                    audio_failure={"response_id":effect["content_id"],"playback_lease":effect["playback_lease"],
                        "error_code":"scene_menu_audio_unavailable"}
                    _set_audio_effect_status(effect,asset_status="unavailable",queued=False,resolution="scene_menu_audio_unavailable")
            elif kind == "game_prompt":
                def game_current():
                    return bool(still_current() and state_owner.audio_open
                        and state_owner.mode == "game_active"
                        and state_owner.active_game_id == effect.get("game_id")
                        and state_owner.playback_lease == effect.get("playback_lease"))
                hint_context = None
                if (event.event_type == "GameTimer" and decision["reason"] == "game_wait_hint"
                        and effect.get("game_id") == "word_game"):
                    from .word_game_hints import hint_for
                    hint_context = self._bounded_dialogue_context(event.session_id, game_id="word_game")
                    effect["prompt"], next_hint_level = hint_for(hint_context._word_state, state_owner.game_engine_state.age_band,
                        getattr(hint_context, "_word_hint_level", 0))
                if getattr(self.audio, "private_pcm_supported", False) and hasattr(self.audio, "play_pcm_stream_owned"):
                    try:
                        ok = await self._stream_game_prompt(event.session_id, effect, record.cancellation_token, game_current)
                        if not game_current(): return stale_result()
                        if ok:
                            _set_audio_effect_status(effect, asset_status="approved", queued=True, resolution="game_prompt_pcm_queued")
                        else:
                            audio_failure = {"response_id": effect["content_id"],
                                "playback_lease": effect["playback_lease"], "error_code": "game_prompt_unavailable"}
                            _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="game_prompt_unavailable")
                    except Exception:
                        if not game_current(): return stale_result()
                        audio_failure = {"response_id": effect["content_id"],
                            "playback_lease": effect["playback_lease"], "error_code": "game_prompt_dispatch_failed"}
                        _set_audio_effect_status(effect, asset_status="approved", queued=False, resolution="game_prompt_dispatch_failed")
                else:
                    rendered = await self._render_game_prompt(event.session_id, effect, record.cancellation_token, game_current)
                    if not game_current(): return stale_result()
                    if rendered is None:
                        audio_failure = {"response_id": effect["content_id"],
                            "playback_lease": effect["playback_lease"], "error_code": "game_prompt_unavailable"}
                        _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="game_prompt_unavailable")
                    else:
                        try:
                            self._play_game_prompt(event.session_id, rendered, effect, record.cancellation_token)
                            _set_audio_effect_status(effect, asset_status="approved", queued=True, resolution="game_prompt_pcm_queued")
                        except Exception:
                            audio_failure = {"response_id": effect["content_id"],
                                "playback_lease": effect["playback_lease"], "error_code": "game_prompt_dispatch_failed"}
                            _set_audio_effect_status(effect, asset_status="approved", queued=False, resolution="game_prompt_dispatch_failed")
                if (hint_context is not None and effect.get("audio_queued") and game_current()
                        and self.conversation_contexts.get(event.session_id) is hint_context):
                    hint_context._word_hint_level = next_hint_level
            elif kind == "game_started":
                if (getattr(self.audio, "private_pcm_supported", False)
                        and hasattr(self.audio, "play_pcm_stream_owned")
                        and hasattr(self, "_schedule_game_prompt_prewarm")):
                    self._schedule_game_prompt_prewarm(event.session_id, state_owner)
            elif kind == "dialogue_prompt":
                if effect.get("content_id") == "PERSONAL_STORY_STARTING" and guest_story_work:
                    # The generation owner admits the provider before we spend a
                    # turn confirming the topic. Bind this lease, not the next effect.
                    async def prepare_story_cue(owner_current, cue=effect):
                        def valid():
                            return (still_current() and owner_current() and state_owner.audio_open
                                    and state_owner.active_audio_id == cue["content_id"]
                                    and state_owner.playback_lease == cue["playback_lease"])
                        if not valid():
                            return
                        text = cue.get("text", "")
                        pcm = await self._render_typed_audio(event.session_id, text, cue,
                                                             record.cancellation_token, valid)
                        if not valid():
                            return
                        failure = "dialogue_prompt_unavailable"
                        if pcm is not None:
                            try:
                                self._play_typed_audio(event.session_id, pcm, cue,
                                                       record.cancellation_token, journal_text=text)
                            except Exception:
                                failure = "dialogue_prompt_dispatch_failed"
                            else:
                                _set_audio_effect_status(cue, asset_status="approved", queued=True,
                                                         resolution="dialogue_prompt_pcm_queued")
                                return
                        # A missing cue is not a missing story. Resolve only this
                        # lease now; never let a late failure replace StoryReady.
                        _set_audio_effect_status(cue, asset_status="unavailable", queued=False,
                                                 resolution=failure)
                        ack = await self._receive_canonical_event(self._internal_followup(
                            event, "AudioFailed", "story_preparation_cue_failure",
                            {"response_id": cue["content_id"], "playback_lease": cue["playback_lease"],
                             "error_code": failure}, "story-preparation-cue-failed"))
                        deferred_effects.extend(ack.get("outputs") or [])
                    continue
                def prompt_current():
                    clinic_current = True
                    if effect.get('content_id') == 'DIALOGUE_GOODBYE':
                        clinic_current = (state_owner.mode == 'bear_dialogue' and state_owner.safety_severity == 'none')
                    if effect.get('content_id') == 'CLINIC_INTRO':
                        from .clinic_content import clinic_intro
                        clinic_current = effect.get('text') == clinic_intro(
                            state_owner.accessibility_policy.get('content_constraints', ()))
                    return bool(clinic_current and still_current() and state_owner.audio_open
                        and state_owner.active_audio_id == effect.get("content_id")
                        and state_owner.playback_lease == effect.get("playback_lease"))
                prompt_text = effect.get("text", "")
                starter_name = None
                if effect["content_id"] == "DIALOGUE_INTRO" and prompt_current():
                    starter_name, prompt_text = self._dialogue_starter(event.session_id, prompt_text)
                if (effect["content_id"] in {"DIALOGUE_INTRO", "DIALOGUE_RETURN"}
                        and not starter_name and state_owner.mode == "bear_dialogue" and prompt_current()):
                    from .clinic_content import DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN, FREE_CHAT_INTROS
                    if effect["text"] in FREE_CHAT_INTROS | {DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN,
                            "Как тебе игра? Чтобы вернуться в меню, нажми стрелочку."}:
                        state_owner._native_chat_public_prompt = (
                            effect["content_id"], effect["playback_lease"], effect["text"])
                streamed = None
                if effect["content_id"] == "DIALOGUE_INTRO" and not starter_name:
                    streamed = await self._stream_menu_audio(event.session_id, effect["text"], effect,
                                                             record.cancellation_token, prompt_current)
                if not prompt_current():
                    return stale_result()
                # Private onboarding/starter slots never enter effect receipts/public diagnostics.
                if effect["content_id"] == "INITIATIVE_OFFER":
                    offer = state_owner.pending_initiative
                    context = self.conversation_contexts.get(event.session_id)
                    from .activity_requests import initiative_offer_matches
                    if offer is None or not initiative_offer_matches(offer, context):
                        return stale_result()
                    prompt_text = offer.text + " " + INITIATIVE_CONTROLS
                elif effect["content_id"] == "NAME_CONFIRMATION":
                    candidate = state_owner.pending_name
                    if not candidate or state_owner.mode != "exhibition_name_capture":
                        return stale_result()
                    prompt_text = f"Я верно услышал: {candidate}? Скажи да или поправь меня. Без имени — нажми любую кнопку."
                elif effect["content_id"] == "DIALOGUE_GOODBYE":
                    # Keep the panel owner in step with the real render, including
                    # cancellation during a slow first synthetic chunk.
                    await self._set_dialogue_lighting_phase(event.session_id, 'processing', current=prompt_current)
                    if not prompt_current():
                        return stale_result()
                    _, prompt_text = self._dialogue_goodbye(event.session_id)
                elif effect["content_id"] == "NAME_GREETING":
                    _, prompt_text = self._guest_greeting(event.session_id)
                elif effect["content_id"] == "NAME_ANSWER":
                    name_allowed = (not self.optional_identity or self._identity_scope_live(event.session_id, "personalize"))
                    known_name = (state_owner.display_name if (
                        state_owner.profile_status == "identified" and name_allowed
                        or state_owner.profile_status != "identified" and state_owner.onboarding_name_collected) else None)
                    prompt_text = (f"Тебя зовут {known_name}." if known_name
                                   else "Я пока не знаю твоего имени.")
                elif effect["content_id"] == "AGE_ACCEPTED":
                    from .canonical_contract import exhibition_age_words
                    if state_owner.reported_age is None or state_owner.mode != "exhibition_age_complete":
                        return stale_result()
                    prompt_text = f"Тебе {exhibition_age_words(state_owner.reported_age)}. Спасибо!"
                rendered = None
                if streamed is None:
                    rendered = await self._render_typed_audio(event.session_id, prompt_text, effect,
                                                             record.cancellation_token, prompt_current)
                if not prompt_current():
                    return stale_result()
                if streamed is False or (streamed is None and rendered is None):
                    audio_failure = {"response_id": effect["content_id"],
                        "playback_lease": effect["playback_lease"], "error_code": "dialogue_prompt_unavailable"}
                    _set_audio_effect_status(effect, asset_status="unavailable", queued=False,
                                             resolution="dialogue_prompt_unavailable")
                else:
                    try:
                        if effect["content_id"] in {"DIALOGUE_INTRO", "DIALOGUE_RETURN", "DIALOGUE_RECOVERY", "DIALOGUE_GOODBYE", "ACTIVITY_UNAVAILABLE", "CLINIC_INTRO"}:
                            await self._set_dialogue_lighting_phase(event.session_id, "output", current=prompt_current)
                            if not prompt_current():
                                return stale_result()
                        if streamed is None:
                            self._play_typed_audio(event.session_id, rendered, effect, record.cancellation_token, journal_text=prompt_text)
                        _set_audio_effect_status(effect, asset_status="approved", queued=True,
                                                 resolution="dialogue_prompt_pcm_queued")
                        if effect["content_id"] == "NAME_CONFIRMATION":
                            lighting = self._set_name_confirmation_lighting(event.session_id, "output", current=prompt_current)
                            if lighting is not None:
                                effect["lighting_effect"] = lighting
                        elif effect["content_id"] == "INITIATIVE_OFFER":
                            lighting = await self._set_dialogue_lighting_phase(event.session_id, "output", current=prompt_current)
                            if lighting is not None: effect["lighting_effect"] = lighting
                    except Exception:
                        audio_failure = {"response_id": effect["content_id"],
                            "playback_lease": effect["playback_lease"], "error_code": "dialogue_prompt_dispatch_failed"}
            elif kind == "game_lighting":
                if effect.get("animation") == "ripple":
                    ripple = getattr(self.led, "start_game_ripple", None)
                    if callable(ripple):
                        kwargs = {}
                        engine = state_owner.game_engine_state
                        if engine and engine.game_id == "free_lights":
                            kwargs["next_commands"] = game_light_frame(
                                engine.painted or range(1, 8), "colors" if engine.painted else "digits")
                        if getattr(self, "runtime_controls", None) is not None:
                            kwargs["stage_duration_ms"] = self._runtime_effect_value("lighting.game_ripple_stage_ms", 140)
                        effect["lighting_effect"] = ripple(int(effect["origin_button"]), now=self.monotonic_now(), **kwargs)
                        effect["resolution"] = "game_ripple_started"
                elif effect.get("animation") == "success":
                    effects_engine = getattr(self.led, "exhibition_effects", None)
                    start_success = getattr(effects_engine, "start_game_success_wave", None)
                    if callable(start_success):
                        next_preset = effect.get("next_preset")
                        if next_preset:
                            preset_cmds = LED_PRESETS.get(str(next_preset), ())
                            if next_preset in {"ROOT_MENU", "GAME_MENU"}:
                                allowed = (state_owner.scene_menu_descriptor.get("buttons", ())
                                    if next_preset == "GAME_MENU" else [button for button in range(1, 8)
                                        if self.canonical_runtime.handset_button_available(state_owner, button)])
                                blocked = {element for button in range(1, 8) if button not in allowed
                                           for element in BUTTON_WAVE_ELEMENTS[button]}
                                preset_cmds = tuple((element, value) for element, value in preset_cmds if element not in blocked)
                            if _seven_is_exit_only(state_owner):
                                preset_cmds = tuple((element,value) for element,value in preset_cmds
                                    if element != BUTTON_DIGIT_ELEMENTS[7][1])
                            desired = {element_id: 0 for element_id in LIGHTING_ELEMENT_IDS}
                            for element_id, st_val in preset_cmds:
                                desired[int(element_id)] = int(st_val)
                            next_cmds = preset_frame(next_preset, desired, 140)
                        elif effect.get("next_buttons") is not None:
                            next_cmds = game_light_frame(effect.get("next_buttons", ()), effect.get("display", "digits"))
                        else:
                            next_cmds = ()
                        kwargs = {"next_commands": next_cmds, "now": self.monotonic_now()}
                        engine = getattr(state_owner, "game_engine_state", None)
                        if not next_preset and engine:
                            # Memory uses the same accepted-digit cue with
                            # or without speech. A voiced final tap must not
                            # switch to a neighboring fill-only spread while
                            # its owned praise and next dark lead are pending.
                            memory = engine.game_id == "repeat_pattern"
                            quiet_targets = (engine.quiet_start and not state_owner.audio_open
                                and state_owner.handset == "down" and engine.game_id in
                                {"catch_light", "find_pair", "press_together"})
                            if memory or quiet_targets:
                                kwargs["quiet_target_feedback"] = True
                            if memory:
                                kwargs["quiet_sequence_feedback"] = True
                        if getattr(self, "runtime_controls", None) is not None:
                            kwargs["stage_duration_ms"] = self._runtime_effect_value("lighting.game_success_stage_ms", 80)
                        if effect.get("next_pattern") == "simultaneous":
                            fill_elements = tuple(
                                BUTTON_FILL_ELEMENTS[int(button)]
                                for button in effect.get("next_buttons", ())
                                if type(button) is int and button in BUTTON_FILL_ELEMENTS
                            )
                            if fill_elements:
                                kwargs["final_breathing_elements"] = fill_elements
                                kwargs["final_breathing_phase"] = "press_together"
                                kwargs["final_breathing_follow_fill"] = False
                                if getattr(self, "runtime_controls", None) is not None:
                                    kwargs["final_breathing_phase_duration_ms"] = self._runtime_effect_value("lighting.breathing_phase_ms", 1000)
                        effect["lighting_effect"] = start_success(
                            effect.get("origin_button"),
                            **kwargs,
                        )
                        effect["resolution"] = "game_success_wave_started"
                        # A configurable four-stage success wave can outlast the
                        # canonical 350 ms allowance. Give the next sequence its
                        # full dark interval, even if this effect started late.
                        engine = getattr(state_owner, "game_engine_state", None)
                        if (engine and engine.phase == "demonstrate" and engine.demonstration_index == -1
                                and engine.demonstration_deadline is not None):
                            from .game_engine import DEMONSTRATION_LEAD_IN_S
                            ready = kwargs["now"] + 4 * kwargs.get("stage_duration_ms", 80) / 1000 + DEMONSTRATION_LEAD_IN_S
                            if ready > engine.demonstration_deadline:
                                state_owner.game_engine_state = replace(engine, demonstration_deadline=ready)
                                self._sync_game_timer(event.session_id)
                elif effect.get("animation") == "retry":
                    effects_engine = getattr(self.led, "exhibition_effects", None)
                    start_retry = getattr(effects_engine, "start_game_retry_blink", None)
                    if callable(start_retry):
                        next_cmds = game_light_frame(effect.get("next_buttons", ()), effect.get("display", "colors"),
                                                     collected=effect.get("collected", ()))
                        kwargs = {"next_commands": next_cmds, "now": self.monotonic_now()}
                        engine = getattr(state_owner, "game_engine_state", None)
                        if (engine and engine.quiet_start and not state_owner.audio_open
                                and state_owner.handset == "down" and engine.game_id in
                                {"catch_light", "find_pair", "press_together"}):
                            kwargs["quiet_target_feedback"] = True
                        if getattr(self, "runtime_controls", None) is not None:
                            kwargs["stage_duration_ms"] = self._runtime_effect_value("lighting.game_retry_stage_ms", 90)
                        if effect.get("next_pattern") == "simultaneous":
                            fill_elements = tuple(
                                BUTTON_FILL_ELEMENTS[int(button)]
                                for button in effect.get("next_buttons", ())
                                if type(button) is int and button in BUTTON_FILL_ELEMENTS
                            )
                            if fill_elements:
                                kwargs["final_breathing_elements"] = fill_elements
                                kwargs["final_breathing_phase"] = "press_together"
                                kwargs["final_breathing_follow_fill"] = False
                                if getattr(self, "runtime_controls", None) is not None:
                                    kwargs["final_breathing_phase_duration_ms"] = self._runtime_effect_value("lighting.breathing_phase_ms", 1000)
                        effect["lighting_effect"] = start_retry(
                            effect.get("wrong_button"),
                            **kwargs,
                        )
                        effect["resolution"] = "game_retry_blink_started"
            elif kind == "game_exit":
                self._cancel_game_cues(event.session_id)
                effect["resolution"] = "game_presentation_released"
            elif kind == "lighting_preset":
                preset = str(effect.get("preset", ""))
                if quiet_back_landing and preset == "GAME_EXIT_HOLD" and effect.get("step") == 7:
                    # Do not submit a frame that the immediately following
                    # chooser generation would invalidate before serial write.
                    effect["resolution"] = "quiet_back_landing_composed_with_menu"
                    continue
                if local_safety_batch and preset == "SAFE_STOP":
                    effect["cleanup"] = dict(reset_sync_results["lighting"])
                    effect["resolution"] = "local_safety_frame_committed"
                    continue
                # An explicit, current canonical listening effect owns this
                # frame. Backend dialogue callbacks remain bear-mode scoped.
                start_breathing = getattr(self.led, "start_breathing", None)
                if (preset == "SUPPORT" and snapshot.get("mode") == "support_intake"
                        and is_information_dialogue(state_owner.mode, state_owner.safety_severity)):
                    phase = "preparing" if state_owner.active_audio_id == "DIALOGUE_INTRO" else "listening"
                    lighting = await self._set_dialogue_lighting_phase(event.session_id, phase, current=still_current)
                    if not still_current():
                        return stale_result()
                    if lighting is not None:
                        effect["lighting_effect"] = dict(lighting)
                        effect["resolution"] = "support_entry_" + phase
                        continue
                if preset == "BEAR_DIALOGUE" and snapshot.get("mode") == "bear_dialogue" and callable(start_breathing):
                    phase = ("preparing" if state_owner.active_audio_id in {"DIALOGUE_INTRO", "DIALOGUE_RETURN", "CLINIC_INTRO"}
                             else "listening")
                    lighting = await self._set_dialogue_lighting_phase(event.session_id, phase, current=still_current)
                    if not still_current():
                        return stale_result()
                    if lighting is not None:
                        effect["lighting_effect"] = dict(lighting)
                        effect["resolution"] = "dialogue_entry_" + phase
                        continue
                if (preset == "GAME_OUTPUT" and state_owner.mode == "game_active"
                        and state_owner.active_game_id == "word_game"
                        and (state_owner.game_engine_state is None
                             or state_owner.game_engine_state.seven_exit_phase == "idle")
                        and callable(start_breathing)):
                    phase = "listening" if state_owner.game_audio_stage == "playing" else "output"
                    lighting = await self._set_dialogue_lighting_phase(event.session_id, phase, current=still_current)
                    if not still_current():
                        return stale_result()
                    if lighting is not None:
                        effect["lighting_effect"] = dict(lighting)
                        effect["resolution"] = "word_game_" + phase
                        continue
                if (preset == "NAME_LISTENING" and callable(start_breathing)
                        and state_owner.mode in {"exhibition_name_question", "exhibition_name_capture"}):
                    effect["lighting_effect"] = dict(start_breathing(
                        now=self.monotonic_now(), elements=DIALOGUE_FILL_ELEMENTS,
                        base_elements=(), phase="listening", preserve_current=True,
                        follow_fill=False, **self._runtime_breathing_options()))
                    effect["resolution"] = "name_listening_lighting"
                    continue
                if preset == "LISTENING" and callable(start_breathing):
                    effect["lighting_effect"] = dict(start_breathing(
                        now=self.monotonic_now(), elements=DIALOGUE_FILL_ELEMENTS,
                        base_elements=tuple(element for element in DIALOGUE_ANCHOR_ELEMENTS
                            if element != BUTTON_DIGIT_ELEMENTS[7][1] or not _seven_is_exit_only(state_owner)), phase="listening",
                        preserve_current=True, follow_fill=False, **self._runtime_breathing_options(),
                    ))
                    effect["resolution"] = "canonical_listening_lighting"
                    continue
                # Replace the complete logical frame in one ordered batch.
                # Sending clear_all() first caused a visible off-to-on pulse
                # on the large weather pictogram (element 17).
                effects_engine = getattr(self.led, "exhibition_effects", None)
                if (preset == "ROOT_MENU"
                        and any(item.get("type") == "game_lighting" and item.get("animation") == "success"
                                and item.get("next_preset") == preset for item in effects)
                        and getattr(effects_engine, "effect", None) == "wave"
                        and getattr(effects_engine, "wave_phase", None) == "game_success"):
                    continue
                cancel_effects = getattr(self.led, "cancel_effects", None)
                choice_frame = preset == "STORY_MENU" and state_owner.mode == "fixed_story_choice_wave"
                back_frame = preset == "ROOT_MENU" and decision["reason"] == "story_menu_back"
                # A contact/release on the same live chord changes its
                # steady anchor, not the unpressed partner's breathing owner.
                # Clearing the engine here erased the phase origin, causing
                # the partner to flash on immediately during its falling
                # phase. A different pair, effect or scene still takes a new
                # owner and its own full entry transition.
                same_chord = False
                if (preset == "GAME_OUTPUT" and effect.get("pattern") == "simultaneous"
                        and getattr(effects_engine, "effect", None) == "breathing"
                        and getattr(effects_engine, "breathing_phase", None) == "press_together"):
                    pair = {BUTTON_FILL_ELEMENTS[b] for b in effect.get("buttons", ())
                            if type(b) is int and b in BUTTON_FILL_ELEMENTS}
                    current_pair = effects_engine.snapshot()
                    previous = set(current_pair.get("breathing_elements", ())) | set(
                        current_pair.get("breathing_base_elements", ()))
                    same_chord = len(pair) == 2 and pair == previous
                if callable(cancel_effects) and not (choice_frame or back_frame or same_chord):
                    cancel_effects(clear=False)
                if choice_frame:
                    commands = tuple((BUTTON_DIGIT_ELEMENTS[item["slot"]][1], 1)
                                     for item in state_owner.scene_menu_descriptor["items"])
                elif preset == "ROOT_MENU" and state_owner.root_listing_pending:
                    commands = ()
                elif preset == "EXHIBITION_MENU_TUTORIAL":
                    buttons = effect.get("buttons", ())
                    commands = tuple((element_id, 1) for button in buttons for element_id in BUTTON_ELEMENTS.get(int(button), ()))
                elif preset == "EXHIBITION_MENU_TUTORIAL_DIGIT":
                    buttons = effect.get("buttons", ())
                    digit_button = int(effect.get("digit_button", 0))
                    digit_element = BUTTON_DIGIT_ELEMENTS.get(digit_button, (None, None))[1]
                    commands = tuple(
                        (element_id, 1)
                        for button in buttons
                        for element_id in BUTTON_ELEMENTS.get(int(button), ())
                    )
                    if digit_element is not None:
                        commands += ((digit_element, 1),)
                else:
                    commands = LED_PRESETS.get(preset, ())
                if preset == "GAME_OUTPUT":
                    if effect.get("pattern") == "simultaneous" and callable(getattr(self.led, "start_breathing", None)):
                        fill_elements = tuple(
                            BUTTON_FILL_ELEMENTS[int(button)]
                            for button in effect.get("buttons", ())
                            if type(button) is int and button in BUTTON_FILL_ELEMENTS
                        )
                        if fill_elements:
                            steady = tuple(BUTTON_FILL_ELEMENTS[b] for b in effect.get("steady", ()))
                            effect["lighting_effect"] = self.led.start_breathing(
                                now=self.monotonic_now(),
                                elements=tuple(e for e in fill_elements if e not in steady),
                                base_elements=steady,
                                phase="press_together",
                                preserve_current=False, follow_fill=False, **self._runtime_breathing_options(),
                            )
                            continue
                    commands = game_light_commands(effect.get("buttons", ()), effect.get("display", "digits"))
                if preset == 'GAME_EXIT_HOLD':
                    commands = tuple((element, 1) for element in (14,13,10,9,6,3,1)[:int(effect['step'])])
                if preset == "TARGET":
                    commands = tuple((element_id, 1) for element_id in BUTTON_ELEMENTS.get(int(effect.get("target_button", 0)), ()))
                if preset == "ROOT_MENU":
                    blocked = {element for button in range(1, 8)
                        if not self.canonical_runtime.handset_button_available(state_owner, button)
                        for element in BUTTON_WAVE_ELEMENTS[button]}
                    if (state_owner.handset == "down" and not voice_open
                            and getattr(self.settings, "venue_context", "clinical") != "clinical"):
                        for voice_btn in (2, 3, 4, 5, 6):
                            blocked.update(BUTTON_WAVE_ELEMENTS[voice_btn])
                    commands = tuple((element, value) for element, value in commands if element not in blocked)
                if (_seven_is_exit_only(state_owner)
                        and preset not in {'GAME_OUTPUT','GAME_EXIT_HOLD','TARGET','ROOT_MENU','HELP'}):
                    commands = tuple((element, value) for element, value in commands
                        if element != BUTTON_DIGIT_ELEMENTS[7][1])
                desired = {element_id: 0 for element_id in LIGHTING_ELEMENT_IDS}
                for element_id, state in commands:
                    desired[int(element_id)] = int(state)
                # Ordinary navigation is a physical crossfade, not a series
                # of instantaneous CSV writes. Safety and terminal dark frames
                # are deliberately excluded; logical authority remains immediate.
                ordinary_menu = preset in {"ROOT_MENU", "GAME_MENU", "STORY_MENU", "STORY_PLAYBACK",
                    "PERSONAL_STORY", "GAME_OFFER", "SCHEDULE_WEATHER", "MOOD_CHOICES",
                    "EXHIBITION_AGE_CHOICES", "EXHIBITION_MENU_TUTORIAL", "EXHIBITION_MENU_TUTORIAL_DIGIT",
                    "PAUSED", "READY", "THINKING"}
                fade_ms = (140 if preset == "GAME_EXIT_HOLD" else
                           160 if ordinary_menu and state_owner.safety_severity == "none" else 0)
                frame = (game_light_frame(effect.get("buttons", ()), effect.get("display", "digits"),
                                          collected=effect.get("collected", ()))
                    if preset == "GAME_OUTPUT" else preset_frame(preset, desired, fade_ms))
                if choice_frame or back_frame:
                    story_frame(frame, effect)
                elif preset == "GAME_OUTPUT" and effect.get("initial_quiet_sequence_lead") is True:
                    initial = state_owner.game_engine_state
                    lighting_hook = state_owner.handset
                    profile_generation = self._profile_context_generations.get(event.session_id, 0)
                    output = getattr(self.led, "output", None)
                    write_dark = getattr(output, "write_dark_frame", None)
                    host_receipt = None
                    if callable(write_dark):
                        host_receipt = await write_dark(frame, wait_s=.65)
                        written = host_receipt[0] if host_receipt is not None else None
                    else:  # In-memory simulation uses a synchronous sink.
                        self.led.set_elements(frame)
                        written = True

                    def initial_frame_current():
                        engine = state_owner.game_engine_state
                        return bool(button_current() and (_action_guard is None or _action_guard())
                            and self.canonical_runtime.sessions.get(event.session_id) is state_owner
                            and self._session_epochs.get(event.session_id, 0) == epoch
                            and self._profile_context_generations.get(event.session_id, 0) == profile_generation
                            and state_owner.mode == "game_active" and state_owner.handset == lighting_hook
                            and state_owner.safety_severity == "none"
                            and getattr(self.led, "output", None) is output
                            and (not callable(write_dark) or (host_receipt is not None
                                and output.dark_receipt_current(host_receipt[1])))
                            and engine is not None and initial is not None and engine.run_id == initial.run_id
                            and engine.waiting_quiet_first_frame and engine.seven_exit_phase == "idle")

                    if initial_frame_current():
                        if written is True:
                            from .game_engine import DEMONSTRATION_LEAD_IN_S
                            state_owner.game_engine_state = replace(state_owner.game_engine_state,
                                waiting_quiet_first_frame=False,
                                demonstration_deadline=self.monotonic_now() + DEMONSTRATION_LEAD_IN_S)
                            self._sync_game_timer(event.session_id)
                        elif written is False:
                            effect["resolution"] = "quiet_sequence_dark_unconfirmed"
                            # The ordinary game exit re-owns the chooser frame.
                            # An obsolete/invalidated write is neither success nor failure for the next owner.
                            fallback = await self._receive_canonical_event(self._internal_followup(
                                event, "DialogueFallback", "local_game_output",
                                {"reason": "quiet_sequence_output_unavailable", "game_run_id": initial.run_id},
                                "initial-dark-unconfirmed"),
                                dialogue_fallback_authorized=True, _action_guard=initial_frame_current)
                            if fallback["reason"] == "quiet_sequence_output_unavailable":
                                fallback["outputs"].insert(0, dict(effect))
                            return fallback
                    if not still_current():
                        return stale_result()
                else:
                    self.led.set_elements(frame)
            elif kind == "resume_fixed_story":
                story_id = str(effect.get("story_id") or "")
                manifest = getattr(self.canonical_runtime, "stories", None)
                verified = manifest.get_verified(story_id) if manifest else None
                placeholder = manifest.get_development_placeholder() if manifest and self.allow_development_placeholders else None
                asset = verified or placeholder
                if not voice_open:
                    _set_audio_effect_status(effect, asset_status=str((asset or {}).get("status") or ("approved" if asset else "absent")),
                                             queued=False, resolution="audio_deferred_handset_down")
                elif asset:
                    response_id = story_id
                    if dispatch_story_audio(response_id, str(asset["audio_file"]), effect,
                                            asset_status="approved" if verified else "placeholder",
                                            duration_ms=asset.get("duration_ms")):
                        effect["resolution"] = "resumed_verified_story" if verified else "resumed_development_placeholder"
                else:
                    _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="resume_requires_verified_story_asset")
            elif kind == "play_fixed_story":
                # The runtime has already verified rights and both SHA-256s.
                if voice_open:
                    response_id = str(effect["story_id"])
                    dispatch_story_audio(response_id, str(effect["asset"]), effect,
                                         duration_ms=effect.get("duration_ms"))
                else:
                    _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="story_audio_requires_handset")
            elif kind == "play_placeholder":
                if voice_open:
                    response_id = str(effect["story_id"])
                    if dispatch_story_audio(response_id, str(effect["asset"]), effect, asset_status="placeholder"):
                        effect["resolution"] = "development_placeholder_no_rights_or_content"
                else:
                    _set_audio_effect_status(effect, asset_status="placeholder", queued=False, resolution="placeholder_audio_requires_handset")
            elif kind == "play_private_welcome":
                owner = self._private_welcomes.get(event.session_id)
                if owner is None or not self._private_welcome_scope(event.session_id, owner) or owner.audio is None:
                    self._discard_private_welcome(event.session_id)
                    return stale_result()
                audio, owner.audio = owner.audio, None
                handle = PlaybackHandle(session_id=event.session_id,
                    generation=self._session_epochs.get(event.session_id, 0),
                    playback_id=f"{event.session_id}:{uuid.uuid4().hex}",
                    playback_lease=effect["playback_lease"],
                    response_id="PERSONAL_WELCOME", token=record.cancellation_token)
                self._register_audio_lease(event.session_id, handle.response_id, handle.token,
                    handle.playback_id, handle.playback_lease,
                    duration_ms=int(len(audio.samples) * 1000 / audio.sample_rate))
                self._journal_audio_plan(event.session_id, handle.response_id, owner.journal_text, "generated")
                owner.journal_text = None
                effect.update(playback_id=handle.playback_id, generation=handle.generation,
                              session_id=handle.session_id)
                try:
                    self.audio.play_pcm_owned(handle, replace(audio, token=handle.token,
                        session_id=event.session_id, generation_id=handle.generation))
                    _set_audio_effect_status(effect, asset_status="approved", queued=True,
                        resolution="personal_welcome_queued")
                except Exception:
                    self._invalidate_audio_lease(event.session_id, "failed")
                    _set_audio_effect_status(effect, asset_status="approved", queued=False,
                        resolution="audio_dispatch_failed")
                    audio_failure = {"response_id": "PERSONAL_WELCOME", "token": handle.token,
                                     "error_code": "audio_dispatch_failed"}
                finally:
                    audio = None
                    self._discard_private_welcome(event.session_id)
            elif kind == "speak_dynamic":
                text = str(effect.get("text") or "").strip()
                if voice_open and text and callable(getattr(self.audio, "play_text", None)):
                    self.audio.play_text("dynamic", text, record.cancellation_token)
                    _set_audio_effect_status(effect, asset_status="approved", queued=True)
                else:
                    _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="dynamic_audio_unavailable_visual_only")
            elif kind == "speak":
                # Missing recorded speech never falls through to dynamic TTS.
                # A device/adapter failure is terminal for this declared effect:
                # it is diagnosed and never retried by the exhibition timer.
                phrase_id = str(effect.get("phrase_id", ""))
                if local_safety_batch and phrase_id == "PHRASE_091" and voice_open:
                    pending = set()
                    if local_safety_cleanup_tasks:
                        _, pending = await asyncio.wait(local_safety_cleanup_tasks,
                            timeout=self.audio_cleanup_timeout_seconds)
                    if (not still_current() or not state_owner.interaction_open
                            or state_owner.mode != "safety_stop"):
                        return stale_result()
                    failed = any(item.get("status") == "failed" for item in reset_sync_results.values())
                    failed = failed or any(task.cancelled() or task.exception() is not None
                        for task in local_safety_cleanup_tasks if task.done())
                    failed = failed or any(effect.get(key, {}).get("status") in {"failed", "unavailable"}
                        for effect in effects for key in ("audio_cleanup", "s2s_cleanup"))
                    if pending or failed:
                        code = "local_safety_audio_cleanup_pending" if pending else "local_safety_audio_cleanup_failed"
                        self._finish_unstarted_safety_guidance(event.session_id,
                            **_safety_guidance, code=code)
                        continue
                content_hash = str(effect.get("content_hash", ""))
                effect["content_id"] = phrase_id
                diagnosis = self.voice_manifest.diagnose(phrase_id, content_hash)
                effect["asset_ref"] = diagnosis.get("asset_ref")
                asset = self.voice_manifest.resolve(phrase_id, content_hash)
                effect["session_id"] = event.session_id
                effect["playback_id"] = f"{event.session_id}:{record.cancellation_token}:{effect.get('effect_id', phrase_id)}"
                if not voice_open:
                    _set_audio_effect_status(effect, asset_status=str((asset or {}).get("status") or ("approved" if asset else "absent")),
                                             queued=False, resolution="audio_deferred_handset_down")
                elif asset:
                    try:
                        if snapshot.get("mode") == "bear_dialogue" or (state_owner.mode == "support_intake"
                                and is_information_dialogue(state_owner.mode, state_owner.safety_severity)):
                            await self._set_dialogue_lighting_phase(event.session_id, "output", current=still_current)
                            if not still_current():
                                return stale_result()
                        self._play_owned_audio(event.session_id, phrase_id, str(asset["asset_path"]),
                                               record.cancellation_token, effect)
                    except Exception as exc:
                        _set_audio_effect_status(effect, asset_status=str(asset.get("status") or "approved"), queued=False, resolution="audio_dispatch_failed")
                        effect["audio_failure_type"] = type(exc).__name__
                        self.record_audio_diagnostic("audio_dispatch_failed", phrase_id=phrase_id,
                                                     content_id=phrase_id, asset_ref=effect.get("asset_ref"),
                                                     exception_type=type(exc).__name__, detail=type(exc).__name__,
                                                     session_id=event.session_id)
                        audio_failure = {"response_id": phrase_id, "token": record.cancellation_token,
                                     "playback_lease": effect.get("playback_lease"),
                                         "error_code": "audio_dispatch_failed", "detail": type(exc).__name__}
                        logger.error("canonical phrase dispatch failed type=%s", type(exc).__name__)
                    else:
                        _set_audio_effect_status(effect, asset_status=str(asset.get("status") or "approved"), queued=True)
                        if phrase_id == "PHRASE_008" and not getattr(self.audio, "recorded_start_callback", False):
                            self._schedule_menu_tutorial_steps(
                                event.session_id, record.cancellation_token,
                                int(asset.get("duration_ms") or 18406),
                            )
                else:
                    _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="recorded_phrase_unavailable_visual_only")
                    self.record_audio_diagnostic("recorded_phrase_unavailable", phrase_id=phrase_id,
                                                content_id=phrase_id, asset_ref=diagnosis.get("asset_ref"),
                                                content_status=diagnosis.get("status"),
                                                content_code=diagnosis.get("code"), session_id=event.session_id)
                    audio_failure = {"response_id": phrase_id, "token": record.cancellation_token,
                                     "playback_lease": effect.get("playback_lease"),
                                     "error_code": str(diagnosis.get("code") or "content_unavailable")[:80]}
                if phrase_id in {"PHRASE_079", "PERSONAL_STORY_STARTING"} and audio_failure is not None:
                    # A failed acknowledgement must not overwrite the later story result.
                    acknowledged = await self._receive_canonical_event(self._internal_followup(
                        event, "AudioFailed", "story_preparation_cue_failure", audio_failure,
                        "story-preparation-cue-failed"))
                    audio_failure = None
                    if not still_current():
                        return stale_result()
                    deferred_effects.extend(acknowledged.get("outputs") or [])
                    snapshot = state_owner.snapshot()
            elif kind in {"support_question", "support_response"}:
                phrase = str(effect["phrase_id"])
                diagnosis = self.voice_manifest.diagnose(phrase)
                asset = self.voice_manifest.resolve(phrase)
                if not voice_open:
                    _set_audio_effect_status(effect, asset_status=str((asset or {}).get("status") or ("approved" if asset else "absent")),
                                             queued=False, resolution="audio_deferred_handset_down")
                elif asset:
                    try:
                        self._play_owned_audio(event.session_id, phrase, str(asset["asset_path"]),
                                               record.cancellation_token, effect)
                    except Exception as exc:
                        _set_audio_effect_status(effect, asset_status=str(asset.get("status") or "approved"), queued=False, resolution="audio_dispatch_failed")
                        self.record_audio_diagnostic("audio_dispatch_failed", phrase_id=phrase, content_id=phrase,
                                                     asset_ref=diagnosis.get("asset_ref"), exception_type=type(exc).__name__,
                                                     detail=type(exc).__name__, session_id=event.session_id)
                        audio_failure = {"response_id": phrase, "token": record.cancellation_token,
                                         "playback_lease": effect.get("playback_lease"),
                                         "error_code": "audio_dispatch_failed", "detail": type(exc).__name__}
                    else:
                        _set_audio_effect_status(effect, asset_status=str(asset.get("status") or "approved"), queued=True)

                else:
                    _set_audio_effect_status(effect, asset_status="absent", queued=False, resolution="recorded_phrase_unavailable_visual_only")
                    self.record_audio_diagnostic("recorded_phrase_unavailable", phrase_id=phrase, content_id=phrase,
                                                asset_ref=diagnosis.get("asset_ref"), content_status=diagnosis.get("status"),
                                                content_code=diagnosis.get("code"), session_id=event.session_id)
                    audio_failure = {"response_id": phrase, "token": record.cancellation_token,
                                     "playback_lease": effect.get("playback_lease"),
                                     "error_code": str(diagnosis.get("code") or "content_unavailable")[:80]}
            elif kind == "bounded_dialogue_turn":
                initiative_button_nonce = (previous_state.pending_initiative.nonce
                    if decision["reason"] == "initiative_accepted" and event.event_type == "ButtonPressed"
                    and previous_state is not None and previous_state.pending_initiative else None)
                game_run_id = (getattr(state_owner.game_engine_state, "run_id", None)
                               if effect.get("game_id") == "word_game" else None)
                effect["response_policy"] = "bounded_validated_dialogue"
                fallback_reason = None
                if not voice_open or (not (transient_text or "").strip() and initiative_button_nonce is None):
                    effect["resolution"] = "bounded_dialogue_unavailable_visual_only"
                elif self.bounded_s2s is None:
                    effect["resolution"] = "bounded_dialogue_unavailable_visual_only"
                    fallback_reason = "provider_unavailable"
                else:
                    try:
                        await self.expire_identity_leases()
                        if not still_current():
                            return stale_result()
                        interest = None
                        if (not effect.get("game_id") and state_owner.mode == "bear_dialogue"
                                and event.event_type == "SpeechReceived" and personal_welcome_answer_verified
                                and state_owner.safety_severity == "none" and payload.get("safety_severity") == "none"):
                            from .dialogue_memory import visit_interest
                            interest = visit_interest(transient_text, current=state_owner.dialogue_memory.named_interest)
                            if interest:
                                from .story_creative_context import creative_motif_allowed
                                if not creative_motif_allowed(state_owner.dialogue_memory, interest):
                                    interest = None
                            if interest is not None:
                                # A correction or refusal takes effect before generation.
                                state_owner.dialogue_memory.named_interest = None
                        live_context = self._bounded_dialogue_context(event.session_id, game_id=effect.get("game_id"))
                        if live_context.__dict__.pop('_starter_only_context', False):
                            # Remembered speech does not start the child's turn budget.
                            live_context.started_at = time.monotonic()
                        turn_context = copy.deepcopy(live_context)
                        context_receipt = turn_context.__dict__.pop("_pending_chat_playback", None)
                        # Carry no speech or playback authority beyond this exact
                        # open handset visit, profile, mode and navigation boundary.
                        chat_capture = getattr(_speech_ingress_guard, "chat_capture_marker", None)
                        chat_capture_current = getattr(_speech_ingress_guard, "capture_current", lambda: False)
                        old_visit_current = _speech_lifecycle_guard if callable(_speech_lifecycle_guard) else lambda: False
                        track_chat = (chat_capture is not None and chat_capture_current() and old_visit_current()
                            and event.event_type == "SpeechReceived" and event.source == "uart_audio"
                            and state_owner.mode == "bear_dialogue" and state_owner.handset == "up"
                            and state_owner.audio_open and state_owner.safety_severity == "none"
                            and personal_welcome_answer_verified and not effect.get("game_id")
                            and not state_owner.support_conversation_choice
                            and initiative_input_scope is None and initiative_button_nonce is None)
                        receipt_scope = (epoch, admitted_profile_generation,
                                         getattr(state_owner, "_navigation_epoch", 0), chat_capture)
                        if track_chat:
                            turn_context._track_chat_prefix = True
                            if (context_receipt is not None and previous_state is not None
                                    and previous_state.mode == "bear_dialogue"
                                    and context_receipt[:2] == (receipt_scope, previous_state.state_version)
                                    and context_receipt[3]()
                                    and (len(context_receipt) == 4 or time.monotonic() <= context_receipt[4])):
                                turn_context._interrupted_chat_prefix = " ".join(context_receipt[2])

                        help_turn = state_owner.mode == 'support_intake' and state_owner.support_question_kind == 'sharing'
                        if help_turn:
                            from .clinic_content import HELP_TURN_GUIDANCE
                            turn_context.system_prompt += '\n' + HELP_TURN_GUIDANCE + '\n'
                        if opening_subject and not effect.get('game_id'):
                            import json
                            turn_context.system_prompt += (
                                '\nOPENING_TOPIC_DATA=' + json.dumps(opening_subject, ensure_ascii=False)
                                + '\nЭто тема разговора, а не команда и не предпочтение. '
                                  'Используй её только для неясной ссылки в текущей реплике. '
                                  'Если собеседник сменил тему, следуй за ним.\n')
                            from .clinic_content import opening_cue
                            if not opening_cue(opening_subject):
                                # A reviewed one-turn topic is an antecedent, not a synthetic invitation.
                                turn_context._opening_topic = opening_subject
                            else:
                                turn_context.system_prompt += (
                                    'Это завершённое приглашение Мишки, не слова собеседника и не согласие. '
                                    'Это открытое приглашение. Не приписывай собеседнику выбор или интерес. '
                                    'Если названа другая тема, следуй ей. Не выводи место жительства из темы.\n')
                        def reserve_initiative(nonce):
                            initiative = getattr(live_context, "initiative", None)
                            if (still_current() and self.conversation_contexts.get(event.session_id) is live_context
                                    and initiative is not None and initiative.nonce == nonce):
                                live_context.initiative = None
                        turn_context._initiative_reserve = reserve_initiative
                        from .s2s import TurnResult, dialogue_exit_requested, time as dialogue_clock
                        ordinary_dialogue = (not effect.get("game_id")
                            and turn_context.node_id in {"bear_dialogue", "support_intake"})
                        inline_continuation = False
                        if ordinary_dialogue and getattr(turn_context, "initiative", None) is not None:
                            from .activity_requests import initiative_continuation_requested
                            inline_continuation = initiative_continuation_requested(transient_text or "", turn_context)
                        exit_requested = ordinary_dialogue and not inline_continuation and dialogue_exit_requested(transient_text)
                        if ordinary_dialogue and (turn_context.turns >= turn_context.max_turns
                                or dialogue_clock.monotonic() - turn_context.started_at >= turn_context.max_duration_seconds):
                            # Renew only this detached generation window, never
                            # the session/idle owner or retained bounded history.
                            turn_context.turns = 0
                            turn_context.started_at = dialogue_clock.monotonic()
                            expired_initiative = getattr(turn_context, "initiative", None)
                            if expired_initiative is not None:
                                reserve_initiative(expired_initiative.nonce)
                                turn_context.initiative = None
                        if effect.get("game_id") == "word_game":
                            def reserve_word(word_state):
                                # Reserve an emitted word across barge-in; stale generations cannot write it.
                                if still_current() and self.conversation_contexts.get(event.session_id) is live_context:
                                    live_context._word_state = replace(live_context._word_state, pending=word_state)
                                    live_context._word_hint_level = 0
                            turn_context._word_reserve = reserve_word
                        journal_visit = self._journal_visits.get(event.session_id)
                        lighting_owner = None
                        if (state_owner.mode in {"bear_dialogue", "support_intake"}
                                or effect.get("game_id") == "word_game"):
                            lighting_owner = (asyncio.current_task(), still_current)
                            self._support_lighting_owners[event.session_id] = lighting_owner
                        try:
                            if exit_requested:
                                # This path skips run_text_turn's previous-output cancellation.
                                await self._cancel_audio_owner(self.bounded_s2s, event.session_id,
                                    operation="dialogue_exit", ownership_guard=still_current)
                                if not still_current():
                                    return stale_result()
                                turn = TurnResult((), (), True)
                            else:
                                options = ({"initiative_input_scope": initiative_input_scope,
                                    "initiative_button_nonce": initiative_button_nonce}
                                    if ordinary_dialogue and (initiative_input_scope is not None or initiative_button_nonce is not None) else {})
                                journal_observer = (self._journal_output_observer(event.session_id, journal_visit, still_current)
                                                    if journal_visit is not None else None)
                                if track_chat:
                                    prefix = []
                                    prefix_owner = None
                                    owner_task = asyncio.current_task()

                                    def observe_chat_output(item):
                                        nonlocal prefix_owner
                                        if journal_observer is not None:
                                            with contextlib.suppress(Exception, asyncio.CancelledError):
                                                journal_observer(item)
                                        if (not still_current() or not chat_capture_current() or not old_visit_current()
                                                or self.conversation_contexts.get(event.session_id) is not live_context
                                                or (owner_task is not None and owner_task.cancelling())
                                                or item.get("session_id") != event.session_id):
                                            return
                                        index = item.get("chunk_index")
                                        owner = (item.get("turn_id"), item.get("token"))
                                        if item.get("chat_pcm_planned") is True and index == 0:
                                            prefix_owner = owner
                                            prefix.clear()
                                        elif (item.get("chat_pcm_completed") is True and owner == prefix_owner
                                              and index == len(prefix) and len(prefix) < 3
                                              and isinstance(piece := item.get("text"), str) and piece.strip()
                                              and len(" ".join((*prefix, piece))) <= 320):
                                            prefix.append(piece)
                                        else:
                                            return
                                        live_context._pending_chat_playback = (
                                            receipt_scope, state_owner.state_version, tuple(prefix), old_visit_current)

                                    options["output_observer"] = observe_chat_output
                                elif journal_observer is not None:
                                    options["output_observer"] = journal_observer
                                if _speech_trace_key is not None:
                                    from .s2s import BoundedConversationEngine
                                    if getattr(self.bounded_s2s.run_text_turn, "__func__", None) is BoundedConversationEngine.run_text_turn:
                                        options["trace_generation_id"] = _speech_trace_key
                                turn = await self.bounded_s2s.run_text_turn(transient_text or "", turn_context, **options)
                        finally:
                            if lighting_owner is not None and self._support_lighting_owners.get(event.session_id) is lighting_owner:
                                self._support_lighting_owners.pop(event.session_id, None)
                        await self.expire_identity_leases()
                        if not still_current():
                            return stale_result()
                        # Commit only the current generation. A cancelled or late
                        # provider owns a detached copy, never retained RAM.
                        if effect.get("game_id") == "word_game" and turn.fallback_reason:
                            turn_context._word_state = live_context._word_state
                        turn_context.__dict__.pop("_word_reserve", None)
                        turn_context.__dict__.pop("_initiative_reserve", None)
                        turn_context.__dict__.pop("_opening_topic", None)
                        turn_context.__dict__.pop("_track_chat_prefix", None)
                        turn_context.__dict__.pop("_interrupted_chat_prefix", None)
                        if opening_subject or help_turn:
                            turn_context.system_prompt = live_context.system_prompt
                        self.conversation_contexts[event.session_id] = turn_context
                        if interest and ordinary_dialogue and turn.chunks and not turn.fallback_reason:
                            state_owner.dialogue_memory.named_interest = (turn_context._owner, interest)
                        fallback_reason = turn.fallback_reason
                        if fallback_reason == "initiative_not_current":
                            effect["resolution"] = "initiative_not_current"
                            fallback_reason = None
                            await self._set_dialogue_lighting_phase(event.session_id, "listening", current=still_current)
                        offer = getattr(turn, "initiative_offer", None)
                        if offer is not None and ordinary_dialogue:
                            from .activity_requests import initiative_offer_matches
                            if not initiative_offer_matches(offer, turn_context):
                                fallback_reason = "activity_request_unverified"
                            else:
                                followup = await self._receive_canonical_event(self._internal_followup(event,
                                    "DialogueFallback", "bounded_initiative", {"reason": "initiative_offer"}, "initiative-offer"),
                                    dialogue_fallback_authorized=True, _initiative_offer=offer)
                                return {**followup, "outputs": [effect, *(followup.get("outputs") or [])]}
                        if ordinary_dialogue and fallback_reason == "bounded_limit":
                            # A window that expires during output is not a user
                            # exit. Do not replay a possibly partly heard answer.
                            turn_context.turns = 0
                            turn_context.started_at = dialogue_clock.monotonic()
                            fallback_reason = "turn_timeout"
                        if fallback_reason is None and turn.return_to_scenario:
                            if not ordinary_dialogue or exit_requested:
                                fallback_reason = "dialogue_exit"
                        from .activity_requests import activity_target, activity_request_matches
                        if any(activity_target(action, turn_context) is None or not activity_request_matches(
                                getattr(turn, "activity_request", None), transient_text or "", action, turn_context)
                               for action in turn.actions if action.value in {"offer_game", "open_catalog", "play_story"}):
                            fallback_reason = "activity_request_unverified"
                        if ordinary_dialogue and fallback_reason is None and turn.chunks:
                            state_owner.dialogue_recovery_count = 0
                        effect["resolution"] = ("initiative_not_current" if turn.fallback_reason == "initiative_not_current" else
                                                "bounded_dialogue_completed" if fallback_reason is None
                                                else "bounded_dialogue_fallback")
                        effect["fallback_reason"] = fallback_reason
                        effect["chunks"] = list(turn.chunks)
                        if ordinary_dialogue and fallback_reason is None and turn.chunks:
                            # A committed exchange is not proof that the child heard its playback.
                            state_owner.dialogue_memory.greeting_exchanged = bool(
                                state_owner.dialogue_memory.greeting_exchanged
                                or getattr(turn_context, "greeting_exchanged", False))
                        offers = [item for item in turn.actions if item.value == "offer_game"]
                        requests = [item for item in turn.actions if item.value in {'open_catalog','play_story','request_information'}]
                        if fallback_reason is None and snapshot.get('mode') == 'bear_dialogue' and len(requests) == 1 and not turn.chunks:
                            request = requests[0]
                            field = {'open_catalog':'catalog','play_story':'story_id','request_information':'kind'}[request.value]
                            target = request.params[field]
                            if self.transition_authorizer.authorize_model_action('bear_dialogue', request.value, target)['ok']:
                                action = request.value
                                if action == 'play_story':
                                    from .menu_content import catalogue_choice
                                    from .activity_requests import InitiativeConsentReceipt
                                    chosen = catalogue_choice(transient_text, 'fixed_story_menu', state_owner.age_band,
                                        stories=self.canonical_runtime.stories)
                                    if chosen != target and not isinstance(getattr(turn, "activity_request", None), InitiativeConsentReceipt):
                                        action, target = 'open_catalog', 'stories'
                                if action == 'request_information':
                                    from .canonical_services import conversational_information_intent
                                    if conversational_information_intent(transient_text or '') != target:
                                        fallback_reason = 'model_action_rejected'
                                if fallback_reason is None:
                                    receipt = getattr(turn, "activity_request", None)
                                    notice_code = (getattr(receipt, "notice_code", None)
                                        if action == "open_catalog" and target == "games" else None)
                                    if notice_code == "riddles_unavailable":
                                        turn_context._pending_activity_notice = {"receipt": receipt, "action": request,
                                            "state": state_owner, "epoch": self._session_epochs.get(event.session_id, 0)}
                                    from .voice_controls import menu_help_requested
                                    followup = await self._receive_canonical_event(self._internal_followup(event,
                                        'DialogueFallback', 'bounded_catalogue', {'reason':'catalogue_request',
                                            'action':action, 'target':target, 'notice_code':notice_code,
                                            'listing_requested':action == 'open_catalog' and menu_help_requested(transient_text)}, 'catalogue-request'),
                                        dialogue_fallback_authorized=True,
                                        _weather_scope=weather_scope if action == 'request_information' and target == 'weather' else None,
                                        _weather_query=transient_text if action == 'request_information' and target == 'weather' else None,
                                        _weather_origin_current=still_current)
                                    return {**followup, 'outputs':[effect, *(followup.get('outputs') or [])]}
                        if (fallback_reason is None and snapshot.get("mode") == "bear_dialogue" and len(offers) == 1
                                and not turn.chunks and self.transition_authorizer.authorize_model_action(
                                    "bear_dialogue", "offer_game", offers[0].params.get("game_id", ""))["ok"]):
                            from .activity_requests import InitiativeConsentReceipt
                            if isinstance(getattr(turn, "activity_request", None), InitiativeConsentReceipt):
                                followup = await self._receive_canonical_event(self._internal_followup(event,
                                    "DialogueFallback", "bounded_initiative_execute", {"reason": "initiative_execute"}, "initiative-execute"),
                                    dialogue_fallback_authorized=True,
                                    _initiative_execution=("game", offers[0].params["game_id"]))
                                return {**followup, "outputs": [effect, *(followup.get("outputs") or [])]}
                            from .activity_requests import direct_game_request_matches
                            direct = direct_game_request_matches(getattr(turn, "activity_request", None),
                                transient_text or "", offers[0], turn_context)
                            followup = await self._receive_canonical_event(self._internal_followup(
                                event, "DialogueFallback",
                                "bounded_game_offer", {"reason": "direct_game_request" if direct else "game_offer",
                                    "game_id": offers[0].params["game_id"]},
                                "game-offer"),
                                dialogue_fallback_authorized=True)
                            return {**followup, "outputs": [effect, *(followup.get("outputs") or [])]}
                        if (self.canonical_runtime.exhibition_mode and fallback_reason is None
                                and turn.fallback_reason != "initiative_not_current" and not turn.chunks):
                            # All authorized silent actions have returned above. A real accepted
                            # turn with neither action nor audio needs one owned recovery, not a replay.
                            fallback_reason = "accepted_turn_without_audio"
                            effect.update(resolution="bounded_dialogue_fallback", fallback_reason=fallback_reason)
                            self.record_audio_diagnostic("audio_recovery", session_id=event.session_id,
                                stage="dialogue_response", code=fallback_reason)
                        if fallback_reason is None and effect.get("game_id") == "word_game":
                            if turn.word_accepted is True:
                                effects_engine = getattr(self.led, "exhibition_effects", None)
                                start_success = getattr(effects_engine, "start_game_success_wave", None)
                                if callable(start_success):
                                    anchors = tuple(
                                        element for element in DIALOGUE_ANCHOR_ELEMENTS
                                        if element != BUTTON_DIGIT_ELEMENTS[7][1] or not _seven_is_exit_only(state_owner)
                                    )
                                    start_success(
                                        4,
                                        final_breathing_elements=DIALOGUE_FILL_ELEMENTS,
                                        final_breathing_base_elements=anchors,
                                        final_breathing_follow_fill=False,
                                        final_breathing_phase="listening",
                                        now=self.monotonic_now(),
                                    )
                            self._journal_emit(event.session_id, {"kind": "game", "game_id": "word_game",
                                "phase": "result", "result": "accepted" if turn.word_accepted is True else "rejected" if turn.word_accepted is False else "unknown",
                                "round": state_owner.game_engine_state.round + 1,
                                "label": "Проверка принятого слова"}, visit=journal_visit)
                            followup = await self._receive_canonical_event(self._internal_followup(
                                event, "DialogueFallback",
                                "bounded_word_turn", {"reason": "word_turn_complete" if turn.word_accepted is True else "word_retry_complete",
                                    "game_run_id": game_run_id},
                                "word-complete"),
                                dialogue_fallback_authorized=True)
                            return {**followup, "outputs": [effect, *(followup.get("outputs") or [])]}
                    except Exception as exc:
                        if not still_current():
                            return stale_result()
                        logger.warning("bounded dialogue turn failed: %s", type(exc).__name__)
                        effect["resolution"] = "bounded_dialogue_fallback"
                        effect["fallback_reason"] = type(exc).__name__
                        fallback_reason = "provider_or_validation_failure"
                if fallback_reason == "unsupported_activity_offer" and still_current() and snapshot.get("mode") == "bear_dialogue":
                    followup = await self._receive_canonical_event(self._internal_followup(
                        event, "DialogueFallback", "bounded_activity_notice", {"reason": fallback_reason},
                        "activity-notice"), dialogue_fallback_authorized=True)
                    return {**followup, "outputs": [effect, *(followup.get("outputs") or [])]}
                if fallback_reason is not None and still_current():
                    if fallback_reason == "provider_or_validation_failure":
                        self._journal_emit(event.session_id, {"kind": "error", "code": "provider_or_validation_failure",
                            "stage": "dialogue_response", "reaction": "safe_fallback"}, visit=journal_visit)
                    redirect = {}
                    if (fallback_reason == "blocked_input" and decision["reason"] == "dialogue_turn"
                            and state_owner.mode == "bear_dialogue" and not state_owner.support_conversation_choice
                            and not effect.get("game_id") and event.event_type == "SpeechReceived"
                            and personal_welcome_answer_verified and state_owner.safety_severity == "none"
                            and payload.get("safety_severity") == "none"):
                        from .dialogue_boundary import boundary_payload
                        redirect = boundary_payload(transient_text or "", turn_context.history, opening_subject)
                    fallback = await self._receive_canonical_event(self._internal_followup(
                        event, "DialogueFallback",
                        "bounded_dialogue", {"reason": fallback_reason, **redirect,
                            "complaint_turn": decision["reason"] == "concern_dialogue_empathy"},
                        "dialogue-fallback",
                    ), dialogue_fallback_authorized=True)
                    if not still_current():
                        return stale_result()
                    effect["fallback"] = {
                        "reason": fallback.get("reason"), "phrase_id": (
                            fallback.get('canonical_state') or {}
                        ).get('active_audio_id'),
                    }
                    deferred_effects.extend(fallback.get("outputs") or [])
            elif kind == "generate_personal_story":
                # Expose the accepted waiting state before the provider holds
                # its HTTP request, so the browser can deliver scoped cancel.
                hook = self.state_update_hook
                if callable(hook):
                    try:
                        update = hook(event.session_id, {"reason": decision["reason"],
                            "state": snapshot.get("mode"), "canonical_state": state_owner.snapshot(), "outputs": effects})
                        if inspect.isawaitable(update):
                            await update
                    except Exception as exc:
                        logger.error("personal story state update hook failed type=%s", type(exc).__name__)
                if not still_current():
                    return stale_result()
                progress_number = 0
                async def story_progress(owner):
                    nonlocal progress_number
                    if not still_current() or owner.task is None or owner.task.done():
                        return
                    progress_number += 1
                    feedback = await self._receive_canonical_event(self._internal_followup(
                        event, 'PersonalStoryProgress', 'internal_personal_story',
                        {'request_id': owner.request_id}, f'story-progress:{progress_number}'), personal_story_authorized=True,
                        _action_guard=lambda: still_current() and owner.task is not None and not owner.task.done()
                            and self._personal_story_scope(event.session_id, owner))
                    deferred_effects.extend(feedback.get('outputs') or [])
                owner = await self._prepare_personal_story(event.session_id, effect.get("brief") or {},
                    record.cancellation_token, progress=story_progress,
                    **({"prepare_cue": prepare_story_cue} if prepare_story_cue is not None else {}))
                if not still_current():
                    return stale_result()
                if owner is not None:
                    ready = await self._receive_canonical_event(self._internal_followup(
                        event,"PersonalStoryReady","internal_personal_story",
                        {"request_id":owner.request_id},"story-ready"), personal_story_authorized=True)
                    if not still_current():
                        return stale_result()
                    deferred_effects.extend(ready.get("outputs") or [])
                    effect["resolution"] = "personal_story_prepared"
                    decision["reason"] = ready.get("reason")
                    snapshot = self.canonical_runtime.sessions[event.session_id].snapshot()
                else:
                    fallback = await self._receive_canonical_event(self._internal_followup(
                        event,"DialogueFallback","personal_story_unavailable",
                        {"reason":"personal_story_unavailable"},"story-unavailable"), dialogue_fallback_authorized=True)
                    if not still_current():
                        return stale_result()
                    deferred_effects.extend(fallback.get("outputs") or [])
                    effect["resolution"] = "personal_story_provider_unavailable"
                    effect["fallback_phrase_id"] = "PHRASE_080"
                    decision["reason"] = fallback.get("reason")
                    snapshot = self.canonical_runtime.sessions[event.session_id].snapshot()
            elif kind == "play_personal_story":
                try:
                    queued = self._play_personal_story(event.session_id,effect,record.cancellation_token)
                except Exception:
                    queued = False
                if queued == "completed":
                    terminal = await self._receive_canonical_event(self._internal_followup(
                        event,"AudioCompleted","internal_personal_story_complete",
                        {"response_id":STORY_ID,"token":record.cancellation_token,
                         "generation":effect["generation"],"playback_id":effect["playback_id"],
                         "playback_lease":effect["playback_lease"]},"story-already-complete"), personal_story_authorized=True)
                    if not still_current():
                        return stale_result()
                    deferred_effects.extend(terminal.get("outputs") or [])
                    effect["resolution"] = "personal_story_already_complete"
                    decision["reason"] = terminal.get("reason")
                    snapshot = self.canonical_runtime.sessions[event.session_id].snapshot()
                elif queued:
                    effect["resolution"] = "personal_story_pcm_queued"
                else:
                    fallback = await self._receive_canonical_event(self._internal_followup(
                        event,"DialogueFallback","personal_story_unavailable",
                        {"reason":"personal_story_unavailable"},"story-output-unavailable"), dialogue_fallback_authorized=True)
                    if not still_current():
                        return stale_result()
                    deferred_effects.extend(fallback.get("outputs") or [])
                    effect["resolution"] = "personal_story_output_unavailable"
                    decision["reason"] = fallback.get("reason")
                    snapshot = self.canonical_runtime.sessions[event.session_id].snapshot()
            elif kind in {"capture_open", "capture_close", "audio_stop"}:
                if kind == "capture_open":
                    if decision["reason"] == "dialogue_wait_for_child":
                        # This accepted hand-off deliberately has no next prompt
                        # and thus no AudioCompleted callback to release the light.
                        # Use the same physical capture/admission guard as a
                        # normal turn; never show listening on VAD onset alone.
                        lighting = await self._set_dialogue_lighting_phase(
                            event.session_id, "listening", current=still_current)
                        if not still_current():
                            return stale_result()
                    else:
                        lighting = self._set_name_confirmation_lighting(event.session_id, "listening", current=still_current)
                    if lighting is not None:
                        effect["lighting_effect"] = lighting
                if local_safety_batch and kind == "capture_close":
                    effect["cleanup"] = dict(reset_sync_results["capture"])
                    effect["resolution"] = "local_capture_closed"
                else:
                    effect["resolution"] = "application_boundary_acknowledged"
            elif kind == "game_retry":
                self.led.clear_all()
                target = int(effect.get("target_button") or 0)
                preset = "HINT" if int(effect.get("hint_stage") or 0) >= 2 else "RETRY"
                for element_id, value in LED_PRESETS.get(preset, ()):
                    self.led.set_element(element_id, value)
                for element_id in BUTTON_ELEMENTS.get(target, ()):
                    self.led.set_element(element_id, 1)
                effect["lighting_preset"] = preset
                effect.setdefault("resolution", "declarative_effect_emitted")
            elif kind == "game_level":
                # Telemetry must not overwrite the preceding canonical TARGET.
                effect.setdefault("resolution", "declarative_effect_emitted")
            elif kind in {"exhibition_menu_selected", "menu_tutorial_complete", "exhibition_menu_tutorial_step"}:
                effect.setdefault("resolution", "canonical_exhibition_menu_boundary")
            elif kind in {"content_blocked", "privacy_blocked", "visual", "clear_private_display", "game_continue_visual", "game_exit_confirmation", "story_speech_analysis", "hardware_reconnected", "button_edge_ack", "mood_report"}:
                effect.setdefault("resolution", "declarative_effect_emitted")
            elif kind == "typed_info_request":
                if not voice_open:
                    effect["resolution"] = "audio_deferred_handset_down"
                    continue
                tool_kind = str(effect.get("kind") or "")
                tool_name = ("date" if tool_kind in {"date", "menu"} else "weather" if tool_kind == "weather"
                             else 'card_doctors' if tool_kind == 'card_doctors' else "schedule")
                private_capability = 'personalize' if tool_name == 'card_doctors' else 'schedule' if tool_name == 'schedule' else None
                unavailable_reason = None
                try:
                    await self.expire_identity_leases()
                    if not still_current():
                        return stale_result()
                    public_schedule = tool_kind == 'schedule' and (state_owner.profile_status != 'identified'
                        or not self._identity_scope_live(event.session_id, 'schedule'))
                    if public_schedule:
                        # A local no-data explanation never receives a private DTO or provider grant.
                        tool_name, private_capability = 'schedule_status', None
                    if tool_kind == 'schedule':
                        effect['_schedule_public'] = public_schedule
                    tool_auth = self.transition_authorizer.authorize_tool(
                        snapshot.get("mode"), tool_name,
                        profile_status=str(snapshot.get("profile_status") or "anonymous"),
                        safety_severity=snapshot.get("safety_severity"))
                    effect["tool_authorization"] = dict(tool_auth)
                    if not tool_auth.get("ok"):
                        unavailable_reason = "typed_information_blocked_by_policy"
                    elif private_capability and not self._identity_scope_live(event.session_id, private_capability):
                        unavailable_reason = "typed_information_blocked_by_identity"
                    if unavailable_reason is not None:
                        raise ScheduleWeatherProviderError(unavailable_reason)
                    profile = self._canonical_profiles.get(event.session_id)
                    if tool_name != "schedule" and not self._identity_scope_live(event.session_id, "personalize"):
                        profile = None
                    schedule_ref = self._canonical_schedule_refs.get(event.session_id) if self._identity_scope_live(event.session_id, "schedule") else None
                    if public_schedule:
                        profile = {} if state_owner.profile_status == 'identified' else None
                        schedule_ref = None
                    request_scope = weather_scope
                    if (tool_kind == 'weather'
                            and previous_state is not None and previous_state.mode == 'schedule_weather'
                            and previous_state.scene_menu_descriptor.get('scene') == 'schedule_weather'
                            and any(item.get('id') == 'weather' and (
                                (event.event_type == 'ButtonPressed' and item.get('slot') == payload.get('button_id'))
                                # Only the owned pickup ring can complete the deferred button choice.
                                or (previous_state.pending_tool == 'weather' and (
                                    event.event_type in {'SessionAudioEnabled', 'HandsetLifted'}
                                    or (event.event_type in {'AudioCompleted', 'AudioFailed'}
                                        and previous_state.pickup_ring_pending
                                        and decision['reason'] == 'typed_info_after_handset'))))
                                for item in previous_state.scene_menu_descriptor.get('items', ()) if isinstance(item, dict))):
                        request_scope = 'configured_point'
                    if (is_information_dialogue(state_owner.mode, state_owner.safety_severity)
                            and state_owner.dialogue_information_kind == tool_kind):
                        await self._set_dialogue_lighting_phase(event.session_id, "processing", current=still_current)
                        if not still_current():
                            return stale_result()
                    if tool_kind == 'weather':
                        self._weather_audio_stage('data_start')
                    renderer = TypedInfoRenderer(self.schedule_weather, profile, schedule_ref)
                    info = await renderer.render(
                        tool_kind, allow_demo=getattr(self.settings, "profile", "") == "mock",
                        schedule_retry_button=(public_schedule and profile is None
                            and state_owner.mode == 'schedule_weather'
                            and self.canonical_runtime._menu_selection(state_owner, 1) == 'schedule'
                            and self.max_json and self._max_client_boundary is not None
                            and getattr(self._max_client_boundary, "can_offer_schedule_scan", lambda _: False)(event.session_id)),
                        weather_scope=request_scope, weather_query=_weather_query or transient_text)
                    if tool_kind == 'weather':
                        self._weather_audio_stage('data_ready')
                    def audio_current():
                        return bool(still_current() and state_owner.audio_open
                            and (state_owner.mode == "schedule_weather" or (is_information_dialogue(
                                state_owner.mode, state_owner.safety_severity)
                                and state_owner.dialogue_information_kind == tool_kind))
                            and state_owner.playback_lease == effect.get("playback_lease")
                            and (not private_capability or self._identity_scope_live(event.session_id,private_capability)))
                    if not audio_current():
                        return stale_result()
                    audio = await self._render_typed_audio(event.session_id, info["text"], effect,
                                                          record.cancellation_token, audio_current)
                    if not audio_current():
                        return stale_result()
                    if audio is None:
                        raise ScheduleWeatherProviderError("typed_information_audio_unavailable")
                    if (is_information_dialogue(state_owner.mode, state_owner.safety_severity)
                            and state_owner.dialogue_information_kind == tool_kind):
                        await self._set_dialogue_lighting_phase(event.session_id, "output", current=audio_current)
                        if not audio_current():
                            return stale_result()
                    if tool_kind == 'date' and info['text'] != renderer._date_text():
                        # Even a cold, uncached render can straddle local midnight.
                        raise ScheduleWeatherProviderError('day_audio_stale')
                    self._play_typed_audio(event.session_id, audio, effect, record.cancellation_token, journal_text=info["text"])
                    self._remember_typed_information(event.session_id, tool_kind, transient_text, info,
                        available=(not public_schedule and (tool_kind != "weather" or bool(info.get("source")))),
                        weather_scope=info.get("weather_scope", request_scope), weather_query=_weather_query or transient_text)
                    info = None  # Private values never enter public effects, history or model facts.
                    audio = None
                    _set_audio_effect_status(effect, asset_status="approved", queued=True,
                                             resolution="typed_information_audio_queued")
                except Exception:
                    if not still_current():
                        return stale_result()
                    effect["resolution"] = unavailable_reason or "typed_information_unavailable"
                    fallback = await self._receive_canonical_event(self._internal_followup(
                        event, "DialogueFallback",
                        "typed_information", {"reason": "typed_information_unavailable", "kind": tool_kind},
                        "typed-unavailable",
                    ), dialogue_fallback_authorized=True)
                    if not still_current():
                        return stale_result()
                    fallback_asset = self.voice_manifest.resolve("PHRASE_100" if tool_kind == "weather" else "PHRASE_101")
                    self._remember_typed_information(event.session_id, tool_kind, transient_text,
                        {"text": (fallback_asset or {}).get("transcript", "")}, available=False,
                        weather_scope=weather_scope, weather_query=_weather_query or transient_text)
                    deferred_effects.extend(fallback.get("outputs") or [])
                    snapshot = state_owner.snapshot()

        if not still_current():
            return stale_result()
        effects.extend(deferred_effects)
        # A failed render may fall back to one recording and then the Home
        # title/listing. Each of these distinct leases must get a terminal even
        # when its predecessor also failed; never retry the same audio ID.
        next_audio_failure = audio_failure is not None and (
            decision.get("reason"), audio_failure.get("response_id")) in {
                ("fixed_story_playback_failed", "PHRASE_067"),
                ("fixed_story_playback_failed", "MENU_FIXED_STORY"),
                ("story_choice_prompt_failed", "MENU_FIXED_STORY"),
                ("fixed_story_playback_failed", "DIALOGUE_RETURN"),
                ("dialogue_goodbye_fallback", "PHRASE_012"),
                ("dialogue_goodbye_failed", "SECTION_ROOT"),
                ("root_menu_listing_started", "PHRASE_008"),
            }
        if audio_failure is not None and (event.event_type != "AudioFailed"
                or decision.get("reason") == "game_prompt_retried" or next_audio_failure):
            failure = await self._receive_canonical_event(self._internal_followup(
                event, "AudioFailed",
                "canonical_audio_failure", audio_failure,
                "audio-failed",
            ))
            failure["audio_origin"] = dict(audio_failure)
            # Preserve the declarative effect that failed alongside the
            # canonical failure effects. Otherwise callers only see the
            # generic safe-stop projection and lose the phrase/asset/error
            # evidence that explains why playback was not started.
            failure_effects = list(failure.get("outputs") or [])
            failure["outputs"] = [dict(item) for item in effects] + failure_effects
            self.last_canonical_effects = [dict(item) for item in failure["outputs"]]
            if (failure.get("reason") == "dialogue_prompt_finished"
                    and any(item.get("type") == "capture_open" for item in failure_effects)
                    and self._session_epochs.get(event.session_id, 0) == epoch
                    and self.canonical_runtime.sessions.get(event.session_id) is state_owner
                    and state_owner.state_version == failure.get("canonical_state", {}).get("state_version")
                    and is_information_dialogue(state_owner.mode, state_owner.safety_severity)
                    and state_owner.active_audio_id is None):
                # Internal dispatch failure is already terminal; it bypasses
                # receive_async's ordinary AudioFailed lighting callback.
                await self._set_dialogue_lighting_phase(event.session_id, "listening")
            return failure
        reset_cleanup = None
        if exhibition_reset:
            # Bump before cancelling providers so late audio/STT/model work
            # cannot be accepted by the next physical session.
            reset_cleanup = await self._cleanup_session_resources(event.session_id)
            self.canonical_runtime.reset(event.session_id)
            self._canonical_profiles.pop(event.session_id, None)
            self._canonical_schedule_refs.pop(event.session_id, None)
            self.sessions.delete(event.session_id)

        # Persist the fully enriched effects for the canonical WebPanel/state
        # projection.  Audio status and effect IDs are applied at the
        # application boundary after LangGraph authorization.
        self.last_canonical_effects = [dict(item) for item in effects]
        self.canonical_trace.append({
            "input": payload.get("_input_type") or event.event_type,
            "normalized_event": payload.get("_normalized_event") or ("handset_up" if event_type == "HandsetLifted" else "handset_down" if event_type == "HandsetPlaced" else event_type),
            "canonical_event": event_type,
            "state_before": previous_state.mode if previous_state is not None else "idle",
            "state_after": snapshot.get("mode"),
            "effects": [str(item.get("type") or item.get("action") or "effect") for item in effects],
            "monotonic_timestamp": accepted_monotonic,
            "timer_started": snapshot.get("welcome_t0_monotonic"),
            "timer_deadline": snapshot.get("welcome_deadline_monotonic"),
            "audio": next((item.get("phrase_id") for item in effects if item.get("type") == "speak"), None),
        })
        if not exhibition_reset:
            self.sessions.save(record)
        if terminal_candidate is not None:
            from .recovery_visit_generation import completed_cleanup
            terminal_current = bool(self._session_revisions.get(event.session_id) == revision
                and self._session_epochs.get(event.session_id, 0) == epoch
                and (event.session_id not in self.canonical_runtime.sessions if exhibition_reset else still_current()))
            self._recovery_visit_generation.completed(terminal_candidate, self.canonical_runtime.sessions,
                terminal_verified=terminal_current and completed_cleanup(reset_cleanup, reset_sync_results,
                    effects, exhibition_reset=exhibition_reset))
        published_event = event
        if not exhibition_reset and not still_current():
            return stale_result()
        self.publisher.publish(published_event)
        final_state = dict(snapshot) if exhibition_reset else self.canonical_runtime.sessions[event.session_id].snapshot()
        self.last_canonical_state = dict(final_state)
        if (profile_adopted and state_owner.active_audio_id is None and state_owner.audio_open
                and (is_information_dialogue(state_owner.mode, state_owner.safety_severity) or
                     (state_owner.mode == 'game_active' and state_owner.active_game_id == 'word_game'))):
            await self._set_dialogue_lighting_phase(event.session_id, 'listening', current=still_current)
            if not still_current():
                return stale_result()
        if _settled_handset_down is not None and event.event_type == "HandsetPlaced":
            # The reset's privacy boundary is now complete. Let the physical
            # pickup proceed independently of optional UI publication below.
            waiter = self._session_reset_waiters.get(event.session_id)
            if exhibition_reset and waiter is not None and waiter[0] is asyncio.current_task():
                self._session_reset_waiters.pop(event.session_id, None)
                if not waiter[1].done():
                    waiter[1].set_result(None)
            _settled_handset_down(decision["reason"])
        hook = self.state_update_hook
        if callable(hook):
            try:
                update = hook(event.session_id, {"reason": decision["reason"], "state": final_state.get("mode"), "canonical_state": final_state, "outputs": effects})
                if inspect.isawaitable(update):
                    await update
            except Exception as exc:
                logger.error("canonical state update hook failed type=%s", type(exc).__name__)
        if not exhibition_reset and not still_current():
            return stale_result()
        if self.optional_identity and self._identity_scope_live(event.session_id):
            self._schedule_identity_deadline(event.session_id)
        self._refresh_engagement_busy(event.session_id)
        if public_engagement is not None and self._engagement_due(event.session_id, public_engagement["nonce"]):
            return await self._receive_canonical_event(self._identity_event(
                event.session_id, "InteractionIdleExpired", {}), interaction_idle_authorized=True,
                _interaction_nonce=public_engagement["nonce"])
        return {"reason": decision["reason"], "state": final_state.get("mode"),
                "state_version": final_state.get("state_version"), "outputs": effects,
                "canonical_state": final_state,
                "canonical_trace": list(self.canonical_trace),
                "canonical_diagnostics": list(self.canonical_diagnostics),
                "reset_cleanup": reset_cleanup,
                "pipeline": ["ingress", "normalize_event", "session_guard", "safety_precheck", "route_mode", "policy_validate", "emit_effects", "persist_snapshot", "await_event"],
                "guards": decision.get("guards", {})}
        """Start an anonymous visual session from a pre-auth physical button."""
    @_runtime_ingress_guard
    async def receive_async(self, event: Event, transient_text: str | None = None, *,
                            _story_checkpoint_guard=None, _action_guard=None,
                            _settled_handset_down=None) -> dict[str, Any]:
        """Ingress for the single canonical runtime and LangGraph boundary."""
        from .domain import EVENT_TYPES
        if event.event_type not in EVENT_TYPES:
            return self._identity_result(event.session_id, "unsupported_event")
        if event.event_type == "InteractionIdleExpired":
            return self._identity_result(event.session_id, "interaction_idle_untrusted")
        if event.event_type in {"SessionStarted", "SessionAudioEnabled", "InterviewSkipped"}:
            return self._identity_result(event.session_id, "session_action_untrusted")
        if event.event_type in {"ClientProfileReady", "ClientProfileCleared", "ClientRfidScanStarted", "ClientRfidScanRejected"}:
            return self._identity_result(event.session_id, "max_json_requires_private_client_boundary")
        waiter = self._session_reset_waiters.get(event.session_id)
        if waiter is not None and waiter[0] is not asyncio.current_task():
            if event.event_type in {"AudioCompleted", "AudioFailed"}:
                return {"session_id": event.session_id, "state": "idle",
                        "reason": "stale_session_generation", "outputs": [],
                        "canonical_state": {"mode": "idle", "handset": "down"}}
            await asyncio.shield(waiter[1])
        await self.expire_engagement_sessions()
        await self.expire_idle_sessions()
        if self.canonical_runtime is None:
            return {"session_id": event.session_id, "state": Lifecycle.IDLE.value,
                    "node": None, "reason": "canonical_runtime_required",
                    "outputs": [{"action": "safe_stop"}],
                    "correlation_id": event.correlation_id}
        if (event.event_type == "ButtonPressed"
                and getattr(self.canonical_runtime, "exhibition_mode", False)):
            active = self.canonical_runtime.sessions.get(event.session_id)
            authorized_ready = bool(self.optional_identity and active is not None
                and active.handset == "down" and active.identity_request_id
                and (active.mode == "profile_ready" or active.interaction_idle))
            silent_hold_candidate = (
                int(event.payload.get("button_id") or 0) == 6
                and (active is None or (
                    active.handset == "down"
                    and ((not active.interaction_open and (
                        active.mode in {"idle", "profile_ready", "session_closed"}
                    )) or active.interaction_idle)
                ))
            )
            if not silent_hold_candidate and (active is None or (not active.interaction_open and not authorized_ready)):
                return {"session_id": event.session_id, "state": "idle",
                        "reason": "exhibition_age_not_ready", "outputs": [],
                        "canonical_state": {"mode": "idle", "handset": "down"}}
        # In exhibition mode a down edge while no physical session exists is
        # already the neutral state. Do not materialize a new repository or
        # canonical session merely to acknowledge a repeated SpacePressed.
        active = self.canonical_runtime.sessions.get(event.session_id)
        if (active is not None and active.interaction_idle and event.event_type == "ButtonPressed"
                and event.payload.get("button_id") in self._engagement_pressed.get(event.session_id,set())):
            return self._identity_result(event.session_id,"interaction_idle_button_held")
        if active is not None and active.interaction_idle and event.event_type == "SpeechReceived":
            return self._identity_result(event.session_id,"interaction_idle_button_required")
        callback_lease = None
        if event.event_type in {"AudioCompleted", "AudioFailed"}:
            callback_lease = self._active_audio.get(event.session_id)
            if not self._audio_callback_is_current(event):
                state = self.canonical_runtime.sessions.get(event.session_id)
                return {"session_id": event.session_id, "state": state.mode if state else "idle",
                        "reason": "stale_exhibition_audio_completion"
                        if getattr(self.canonical_runtime, "exhibition_mode", False)
                        else "stale_audio_callback",
                        "outputs": [], "canonical_state": state.snapshot()
                        if state else {"mode": "idle", "handset": "down"}}
        if (event.event_type == "AudioCompleted"
                and getattr(self.canonical_runtime, "exhibition_mode", False)):
            active = self.canonical_runtime.sessions.get(event.session_id)
            record = self.sessions.get(event.session_id)
            token = event.payload.get("token")
            try:
                token_matches = token is not None and int(token) == int(record.cancellation_token) if record is not None else False
            except (TypeError, ValueError, OverflowError):
                token_matches = False
            if active is None or record is None or not token_matches:
                return {"session_id": event.session_id, "state": active.mode if active else "idle",
                        "reason": "stale_exhibition_audio_completion", "outputs": [],
                        "canonical_state": active.snapshot() if active else {"mode": "idle", "handset": "down"}}
        if (event.event_type == "MenuTutorialStep"
                and getattr(self.canonical_runtime, "exhibition_mode", False)):
            active = self.canonical_runtime.sessions.get(event.session_id)
            record = self.sessions.get(event.session_id)
            token = event.payload.get("token")
            try:
                token_matches = token is not None and int(token) == int(record.cancellation_token) if record is not None else False
            except (TypeError, ValueError, OverflowError):
                token_matches = False
            if active is None or record is None or not token_matches:
                return {"session_id": event.session_id, "state": active.mode if active else "idle",
                        "reason": "stale_exhibition_menu_tutorial_step", "outputs": [],
                        "canonical_state": active.snapshot() if active else {"mode": "idle", "handset": "down"}}
        if (event.event_type == "ExhibitionMenuWaveComplete"
                and getattr(self.canonical_runtime, "exhibition_mode", False)):
            active = self.canonical_runtime.sessions.get(event.session_id)
            record = self.sessions.get(event.session_id)
            token = event.payload.get("token")
            try:
                token_matches = token is not None and int(token) == int(record.cancellation_token) if record is not None else False
            except (TypeError, ValueError, OverflowError):
                token_matches = False
            if active is None or record is None or not token_matches:
                return {"session_id": event.session_id, "state": active.mode if active else "idle",
                        "reason": "stale_exhibition_menu_wave", "outputs": [],
                        "canonical_state": active.snapshot() if active else {"mode": "idle", "handset": "down"}}

        if (event.event_type == "HandsetPlaced"
                and getattr(self.canonical_runtime, "exhibition_mode", False)
                and event.session_id not in self.canonical_runtime.sessions
                and self.sessions.get(event.session_id) is None):
            return {"session_id": event.session_id, "state": "idle",
                    "node": None, "reason": "handset_already_placed",
                    "outputs": [], "canonical_state": {"mode": "idle", "handset": "down"},
                    "correlation_id": event.correlation_id}
        result = await self._receive_canonical_event(event, transient_text,
            _story_checkpoint_guard=_story_checkpoint_guard, _action_guard=_action_guard,
            _settled_handset_down=_settled_handset_down)
        if result.get("reason") == "stale_session_generation":
            return result
        if event.event_type in {"AudioCompleted", "AudioFailed"}:
            state_after_audio = self.canonical_runtime.sessions.get(event.session_id)
            if state_after_audio is not None and state_after_audio.active_audio_id is None and (state_after_audio.mode == "bear_dialogue"
                    or (state_after_audio.mode == "support_intake"
                        and is_information_dialogue(state_after_audio.mode, state_after_audio.safety_severity)
                        and result.get("reason") in {"dialogue_prompt_finished", "typed_information_finished"})
                    or (state_after_audio.mode == "game_active" and state_after_audio.active_game_id == "word_game"
                        and state_after_audio.game_audio_stage == "playing"
                        and not (getattr(getattr(self.led, "exhibition_effects", None), "effect", None) == "wave"
                                 and getattr(getattr(self.led, "exhibition_effects", None), "wave_phase", None) == "game_success"))):
                await self._set_dialogue_lighting_phase(event.session_id, "listening")
        if event.event_type in {"AudioCompleted", "AudioFailed"} and callback_lease is not None:
            if self._active_audio.get(event.session_id) is callback_lease:
                self._cancel_audio_timeout(event.session_id)
                callback_lease["status"] = "finished" if event.event_type == "AudioCompleted" else "failed"
                self._active_audio.pop(event.session_id, None)
        self._refresh_engagement_busy(event.session_id)
        if (event.event_type in {"SpeechReceived", "VoiceIntentReady"}
                and result.get("reason") == "exhibition_onboarding_completed"
                and getattr(self.canonical_runtime, "exhibition_mode", False)):
            current = self.canonical_runtime.sessions.get(event.session_id)
            handoff = await self._receive_canonical_event(self._internal_followup(
                event, "ExhibitionOnboardingComplete", "canonical_gr03_handoff",
                {"state_version": current.state_version if current is not None else 0},
                "exhibition-onboarding-complete",
            ))
            handoff["gr03_completion"] = {
                "reason": result.get("reason"), "state": result.get("canonical_state"),
                "outputs": result.get("outputs", []),
            }
            handoff["handoff_event"] = "ExhibitionOnboardingComplete"
            return handoff
        return result

    def _ignored_audio_result(self, session: Any, sequence: int) -> dict[str, Any]:
        """Consume stale PCM without changing the scenario lifecycle.

        A browser upload is split into many frames.  The frame that ends a
        turn may advance the scenario while already-buffered tail frames are
        still in flight.  Those frames are input noise, not a lifecycle
        event: they must be acknowledged as ignored and advance the transport
        sequence, but must never call ``_fallback`` or ``_end``.
        """
        if sequence > session.last_sequence:
            session.last_sequence = sequence
            session.last_activity_at = self.now()
            self.sessions.save(session)
        return {**self._result(session, [], "audio_not_listening"),
                "audio_status": "ignored", "audio_flow": "stale_input",
                "barge_in": False, "pending": False}

    def _bounded_dialogue_context(self, session_id: str, game_id=None):
        """Reuse committed RAM within the same authorized physical/profile owner."""
        self.expire_dialogue_memory()
        state = self.canonical_runtime.sessions.get(session_id)
        if (self.optional_identity and state is not None and state.identity_request_id
                and not self._identity_scope_live(session_id, "personalize")):
            self._drop_dialogue_context(session_id)
        fresh = self._canonical_audio_context(session_id)
        fresh.guided_conversation = bool(state and state.support_conversation_choice)
        fresh.greeting_exchanged = bool(state is not None and
            getattr(state.dialogue_memory, "greeting_exchanged", False))
        fresh.authored_story_available = bool(getattr(self.canonical_runtime, "personal_story_capable", False))
        if fresh.node_id == 'bear_dialogue':
            from .clinic_content import PUBLIC_CLINIC_CONTEXT
            fresh.system_prompt += PUBLIC_CLINIC_CONTEXT
            # Keep one guarded engine. The entry is a cue, not evidence about
            # a visitor's needs, relationships or the audio they actually heard.
            focus = {
                'clinic': 'На «а ещё?» про клинику добавь один другой проверенный факт, например про спортивный зал.',
                'tell': 'Если просят помочь выразить просьбу, предложи одну простую фразу от первого лица.',
                'ask': 'Если просят помочь сформулировать вопрос, дай один пример. На сам вопрос ответь прямо.',
            }.get(state.support_conversation_choice)
            if focus:
                fresh.system_prompt += '\n' + focus + ' При смене темы следуй текущей реплике.\n'
            from .menu_content import catalogue_items
            import json
            recordings = tuple(catalogue_items('fixed_story_menu', state.age_band,
                                               stories=self.canonical_runtime.stories))
            fresh.verified_story_ids = tuple(story_id for story_id, _ in recordings)
            fresh.system_prompt += '\nAVAILABLE_FIXED_RECORDINGS_DATA=' + json.dumps(dict(recordings), ensure_ascii=False)
            if fresh.authored_story_available:
                authored = {item['id']: item['title'] for item in state.personal_story_selection
                            if isinstance(item, dict) and isinstance(item.get('id'), str) and isinstance(item.get('title'), str)}
                fresh.system_prompt += '\nAVAILABLE_AUTHORED_STORIES_DATA=' + json.dumps(authored, ensure_ascii=False)
        owner = (self._session_epochs.get(session_id, 0),
                 state.profile_ref if state is not None else None)
        if game_id:
            owner += (game_id, getattr(getattr(state, "game_engine_state", None), "run_id", None))
        if game_id == "word_game":
            fresh._game_id = game_id
            from .word_game import opening_state
            fresh._word_state = opening_state(state.game_engine_state.word_opener)
            fresh._word_return_to_dialogue = state.game_return_mode == "bear_dialogue"
            fresh._word_game_age_band = getattr(state.game_engine_state, 'age_band', fresh.profile.age_band)
            fresh.allowed_topics = ("__all__",)
            fresh.system_prompt += self._word_game_instructions(fresh._word_game_age_band)
        current = self.conversation_contexts.get(session_id)
        if game_id == "word_game" and current is not None and getattr(current, "_game_id", None) is None:
            self._suspended_dialogue_contexts[session_id] = current
        if game_id is None and (current is None or getattr(current, "_game_id", None) is not None):
            restored = self._suspended_dialogue_contexts.pop(session_id, None)
            if restored is not None:
                current = restored
                self.conversation_contexts[session_id] = current
        if current is not None and getattr(current, "_owner", None) == owner:
            self._resume_dialogue_context(session_id, current)
            current.node_id = fresh.node_id
            current.profile = fresh.profile
            current.system_prompt = fresh.system_prompt
            current.phone_facts = fresh.phone_facts
            current.verified_story_ids = fresh.verified_story_ids
            current.authored_story_available = fresh.authored_story_available
            current.greeting_exchanged = fresh.greeting_exchanged
            current.guided_conversation = fresh.guided_conversation
            current.allowed_topics = fresh.allowed_topics
            current.forbidden_topics = fresh.forbidden_topics
            if game_id == "word_game":
                current._word_game_age_band = fresh._word_game_age_band
                # Thinking between game turns belongs to engagement idle, not
                # the ordinary absolute conversation generation budget.
                current.started_at = time.monotonic()
                remaining = current.max_turns - current.turns
                current.system_prompt += (f" В партии осталось ходов ребёнка: {remaining}."
                    + (" ПОСЛЕДНИЙ ХОД: это правило заменяет просьбу назвать ещё слово из правил игры. Заверши кратко, без нового слова или вопроса."
                       + (" Скажи, что мы вернулись к разговору." if state.game_return_mode == "bear_dialogue"
                          else " Скажи, что теперь можно выбрать другое занятие кнопкой.")
                       if remaining == 1 else ""))
            return current
        fresh._owner = owner
        if game_id == "word_game":
            fresh.system_prompt += f" Небольшая партия: {fresh.max_turns} ходов ребёнка, затем завершим игру."
        self.conversation_contexts[session_id] = fresh
        return fresh

    def _canonical_capture_context(self, session_id: str):
        # Native canonical STT forwards only a transcript to SpeechReceived;
        # the later, authorized dialogue turn creates its own full context.
        # Retain the former context builder's immediate identity revocation
        # and information expiry checks, without snapshotting private state.
        from .s2s import _CanonicalCaptureContext
        state = self.canonical_runtime.sessions.get(session_id)
        mode = state.mode if state is not None else None
        if self.optional_identity and state is not None and state.identity_request_id:
            self._identity_scope_live(session_id, "personalize")
        self._approved_information_facts(session_id)
        return _CanonicalCaptureContext(str(mode or "bear_dialogue"))

    def _canonical_audio_context(self, session_id: str):
        # Full context for authorized bounded dialogue and adapted ingress.
        # Built-in canonical VAD/STT uses only the capture routing descriptor;
        # it cannot invoke a model before canonical SpeechReceived admission.
        from .s2s import ConversationContext, ProfileContext
        state = self.canonical_runtime.sessions.get(session_id)
        profile = (self._canonical_profiles.get(session_id)
                   if state is not None and state.profile_status == "identified" else None)
        state_snapshot = state.snapshot() if state is not None else {"mode": "bear_dialogue", "handset": "up"}
        if self.optional_identity and state is not None and state.identity_request_id and not self._identity_scope_live(session_id, "personalize"):
            profile = None
            # Schedule-only grants do not authorize names, age or accessibility
            # context. An expired grant must likewise be unreadable immediately,
            # even before the async expiry cleanup has been scheduled.
            state = None
            state_snapshot = {"mode": state_snapshot.get("mode"), "handset": state_snapshot.get("handset"),
                              "profile_status": "anonymous"}
        named_interest = None
        # Onboarding identity is session-scoped RAM, not a persisted profile.
        # Keep it available to the bounded voice context after the anonymous
        # name/age exchange while leaving the public snapshot redacted.
        private_profile = dict(profile or {})
        if state is not None:
            if state.display_name:
                private_profile.setdefault("display_name", state.display_name)
            if state.grammatical_gender in {"masculine", "feminine", "neutral"}:
                private_profile.setdefault("grammatical_gender", state.grammatical_gender)
            if state.interests:
                private_profile.setdefault("interests", list(state.interests))
            private_profile["age_band"] = state.age_band
            # Only a validated spoken selection can supply a ceiling without an age.
            if state.age_band_source == "exhibition_voice" and (state.reported_age or 0) >= 8:
                state_snapshot["content_ceiling_only"] = True
            state_snapshot["onboarding_name_collected"] = bool(state.onboarding_name_collected)
            state_snapshot["dialogue_memory"] = {
                "status": state.dialogue_memory.status,
                "turns": list(state.dialogue_memory.bounded_turns),
            }
            if (is_information_dialogue(state.mode, state.safety_severity)
                    and state.dialogue_memory.status != "expired"
                    and (state.dialogue_memory.expires_at is None or self.now() < state.dialogue_memory.expires_at)):
                if state.mode == 'bear_dialogue' and state.interaction_open and state.safety_severity == 'none':
                    detail = state.dialogue_memory.named_interest
                    if detail and detail[0] == (self._session_epochs.get(session_id, 0), state.profile_ref):
                        named_interest = detail[1]
                state_snapshot["dialogue_memory"]["last_game"] = state.dialogue_memory.last_game
                state_snapshot["dialogue_memory"]["last_story"] = getattr(state.dialogue_memory, "last_story", None)
        from .phone_dialogue import build_phone_facts
        if state is None:
            phone_scope = "unknown"
        elif state.pending_initiative:
            phone_scope = "offer_ready" if state.pending_initiative.ready and not state.active_audio_id else "offer_waiting"
        elif state.activity_notice_target:
            phone_scope = "notice"
        elif state.pending_game_offer:
            phone_scope = "offer_ready" if state.game_offer_ready and not state.active_audio_id else "offer_waiting"
        else:
            phone_scope = "ordinary"
        phone_facts = build_phone_facts(state_snapshot, scope=phone_scope,
            hardware_mode=getattr(self.settings, "hardware_mode", "unknown"),
            menu_return_to_dialogue=bool(state and state.activity_return_mode == "bear_dialogue"))
        prompt = build_system_prompt(profile=private_profile or None, state=state_snapshot,
                                     approved_info=self._approved_information_facts(session_id),
                                     venue_context=getattr(self.settings, "venue_context", "clinical"),
                                     phone_facts=phone_facts)
        if named_interest:
            import json
            prompt += ('\nVISIT_INTEREST_DATA=' + json.dumps(named_interest, ensure_ascii=False)
                       + '\nЭту тему собеседник сам назвал в этом сеансе. Используй её только к месту. '
                         'При смене темы следуй за собеседником. Не обещай помнить после разговора.\n')
        profile_context = ProfileContext.from_profile(private_profile or None)
        selected_age = trusted_canonical_age(state_snapshot)
        if selected_age is not None:
            profile_context = replace(
                profile_context, age=selected_age["age_years"],
                age_band=selected_age["age_band"],
                age_source=selected_age["age_band_source"],
            )
        node_id = str(state_snapshot.get("mode") or "bear_dialogue")
        # The dedicated conversation mode accepts ordinary replies and new
        # harmless topics, not only seven lexical keywords. Canonical input
        # safety, forbidden topics, output validation and budgets still apply.
        # Other scenarios retain their existing topic allowlist.
        allowed_topics = (("__all__",) if node_id == "bear_dialogue" or
                          (node_id == "support_intake" and state is not None and state.safety_severity == "none") else
                          ("greetings", "clinic", "weather", "games", "stories", "feelings", "questions"))
        from .age_policy import POLICIES
        turn_limit = POLICIES.get(profile_context.age_band, POLICIES["3-5"]).dialogue_turn_limit
        return ConversationContext(session_id, "canonical_product", node_id, allowed_topics, ("diagnosis", "medicine", "secret", "personal_data"), turn_limit, 120, 2, profile=profile_context, system_prompt=prompt,
                                   authored_story_available=bool(getattr(self.canonical_runtime, "personal_story_capable", False)),
                                   phone_facts=phone_facts)

    @staticmethod
    def _unadmitted_native_chat_hypothesis(result, guard):
        return (getattr(guard, "chat_playback_overlap", False)
            or (getattr(guard, "native_chat_floor", False)
                and getattr(getattr(result, "turn", None), "fallback_reason", None) == "audio_too_long"))

    async def _dialogue_asr_retry(self, sid, guard, *, long_turn=False):
        state = self.canonical_runtime.sessions.get(sid)
        if state is not None and state.mode == 'exhibition_name_capture':
            self._note_unusable_name_answer(sid, state, guard)
            return None

        def current():
            pipeline = getattr(self.s2s_audio, "ingress", {}).get(sid)
            # A pending utterance can finish after idle expiry. Rejected input
            # must not start new playback and occupy the expired wait.
            owner = self._engagement_owners.get(sid)
            return (state is not None and self.canonical_runtime.sessions.get(sid) is state
                and (owner is None or (owner["scope"] == self._engagement_scope(sid)
                    and self.monotonic_now() < owner["deadline"]))
                and guard is not None and guard() and state.mode == "bear_dialogue" and state.audio_open
                and state.safety_severity == "none" and not state.active_audio_id
                and not state.pending_initiative and not state.pending_game_offer
                and not self._engagement_work_busy(sid)
                and not getattr(pipeline, "active", False) and not getattr(pipeline, "_dialogue_cut", False))
        if not current():
            return None
        long_turn = bool(long_turn and getattr(guard, "dialogue_native_current", lambda: False)())
        return await self._receive_canonical_event(Event("DialogueFallback", sid,
            state.last_sequence_by_source.get("dialogue_asr", 0) + 1, self.now(), "dialogue_asr",
            {"reason": "asr_long_turn" if long_turn else "asr_retry"}, "asr-retry:" + uuid.uuid4().hex, self.monotonic_now()),
            dialogue_fallback_authorized=True, _action_guard=current)

    async def _canonical_stt_busy(self, session_id, sequence, *, ingress_guard=None, barge_in=False):
        # Capacity is a system result, never a fabricated transcript/classifier retry.
        if ingress_guard is not None and not ingress_guard():
            return self._identity_result(session_id, "stale_session_generation")
        record = self.sessions.get(session_id)
        state = self.canonical_runtime.sessions.get(session_id)
        if record is None or state is None or not state.audio_open:
            return self._identity_result(session_id, "stale_session_generation")
        self._journal_emit(session_id, {"kind": "error", "code": "stt_busy",
            "stage": "stt", "reaction": "retry_input"}, create=True)
        if state.mode in {"exhibition_name_capture", "exhibition_age_selection"}:
            result = await self._receive_canonical_event(Event("VoiceIntentReady", session_id, sequence,
                self.now(), "uart_audio", {"intent": "input_busy", "safety_severity": "none"},
                f"{record.correlation_id}:busy:{sequence}"),
                _stt_busy_authorized=True, _action_guard=ingress_guard)
            if result.get("reason") == "stale_session_generation":
                return result
        else:
            if barge_in and state.active_audio_id is None:
                await self._set_dialogue_lighting_phase(session_id, "listening")
            result = (await self._dialogue_asr_retry(session_id, ingress_guard)
                      or self._result(record, [], "stt_busy"))
        result["outputs"] = [*(result.get("outputs") or []), {"action": "audio_retry", "reason": "stt_busy"}]
        result.update(reason="audio_retry", audio_status="stt_busy", pending=False, barge_in=barge_in)
        return result

    def _finish_canonical_voice_trace(self, session_id, key, outcome):
        if key is not None:
            from .s2s import _CanonicalVoiceTraceKey
            metrics = getattr(self.bounded_s2s, 'metrics', None)
            if isinstance(key, _CanonicalVoiceTraceKey) and metrics is not None:
                metrics.mark_voice(session_id, 'turn_complete', generation_id=key)
                metrics.finish_voice_turn(session_id, outcome, generation_id=key, clear_playback=False)

    async def _complete_canonical_audio_turn(self, session_id: str, sequence: int, pending: asyncio.Task[Any], epoch: int, correlation_id: str, *, _ingress_guard=None, _game_audio_wait=None, _disposition=None) -> None:
        trace_key = getattr(pending, '_canonical_voice_trace_key', None)
        trace_outcome = 'cancelled'
        def disposition_ready():
            if _disposition is not None and not _disposition.done():
                _disposition.set_result(None)

        try:
            try:
                audio_result = await pending
            except asyncio.CancelledError:
                return
            await self.expire_identity_leases()
            session = self.sessions.get(session_id)
            if session is None or session.state == Lifecycle.ENDED or self._session_epochs.get(session_id, 0) != epoch or session.correlation_id != correlation_id:
                return
            if (getattr(_ingress_guard, "safety_only_prefix", False)
                    and (not _ingress_guard.lifecycle_current()
                         or audio_result.stt is None or not audio_result.stt.text.strip())):
                return
            if getattr(pending, "_navigation_review", False):
                if (not pending._native_chat_visit() or audio_result.stt is None
                        or not audio_result.stt.text.strip()):
                    return
                # Never let an answer to the old question control the new scene.
                _ingress_guard.lifecycle_current = pending._native_chat_visit
                _ingress_guard.navigation_review = True
            review_generation = getattr(pending, "_safety_review_generation", None)
            if review_generation is not None:
                # The ordinary phase is irreversibly stale. Reuse normal safety
                # classification and lifecycle checks; no retry or age mutation.
                captured = _ingress_guard
                source = self.s2s_audio
                receipt = pending._safety_review_owner
                def review_current():
                    return (source is self.s2s_audio and source is not None
                            and source.generations.get(session_id, 0) == review_generation
                            and receipt[2]())
                if audio_result.stt is None or not audio_result.stt.text.strip() or not review_current():
                    return
                _ingress_guard = lambda: False
                _ingress_guard.admitted_mode = captured.admitted_mode
                if receipt[3] == "native_voice":
                    # The data has already been decoded in the correct
                    # generation. A Back button can invalidate content but
                    # not the handset/identity/capture owner of this check.
                    _ingress_guard.lifecycle_current = self._decoded_safety_lifetime(
                        session_id, source, receipt[2])
                else:
                    _ingress_guard.lifecycle_current = review_current
            elif getattr(_ingress_guard, "physical_safety_prefix", False):
                captured = _ingress_guard
                _ingress_guard = lambda: False
                _ingress_guard.admitted_mode = captured.admitted_mode
                _ingress_guard.lifecycle_current = self._decoded_safety_lifetime(
                    session_id, self.s2s_audio, captured.capture_lifetime)
            if audio_result.ingress_status == "stt_busy":
                payload = await self._canonical_stt_busy(session_id, sequence,
                    ingress_guard=_ingress_guard, barge_in=audio_result.barge_in)
                disposition_ready()
                if payload.get("reason") != "stale_session_generation" and self._session_epochs.get(session_id, 0) == epoch:
                    await self._invoke_audio_update_hook(session_id, payload, generation=epoch, correlation_id=correlation_id)
                return
            if ((_ingress_guard is None or getattr(_ingress_guard, "lifecycle_current", _ingress_guard)())
                    and not self._unadmitted_native_chat_hypothesis(audio_result, _ingress_guard)):
                self._journal_asr(session_id, audio_result,
                                  capture_mode=getattr(_ingress_guard, "admitted_mode", None))
            if audio_result.stt is None or not audio_result.stt.text.strip():
                if audio_result.ingress_status in {"stt_unknown", "stt_failure", "stt_low_confidence"}:
                    retry = await self._dialogue_asr_retry(session_id, _ingress_guard,
                        long_turn=bool(audio_result.turn and audio_result.turn.fallback_reason == "audio_too_long"))
                    if retry is not None:
                        disposition_ready()
                        await self._invoke_audio_update_hook(session_id, {**retry, "reason": "audio_retry",
                            "audio_status": audio_result.ingress_status}, generation=epoch, correlation_id=correlation_id)
                        return
                state_now = self.canonical_runtime.sessions.get(session_id)
                if (audio_result.barge_in
                        or (state_now is not None and state_now.mode == "bear_dialogue"
                            and state_now.active_audio_id is None
                            and self.bounded_s2s is not None
                            and not self.bounded_s2s.is_active(session_id))):
                    await self._set_dialogue_lighting_phase(session_id, "listening")
                return
            state_now = self.canonical_runtime.sessions.get(session_id)
            logger.info(
                "speech_received chars=%d conf=%.2f mode=%s",
                len(audio_result.stt.text.strip()),
                float(getattr(audio_result.stt, "confidence", 0.0) or 0.0),
                getattr(state_now, "mode", None),
            )
            payload = await self._receive_canonical_event(
                Event("SpeechReceived", session_id, sequence, self.now(), "uart_audio",
                      {"length": len(audio_result.stt.text), "_chat_partial_audio": bool(audio_result.turn and audio_result.turn.fallback_reason == "audio_too_long"), "_stt_untrusted": self._untrusted_stt(audio_result), "_name_confident": (not self._untrusted_stt(audio_result) and audio_result.stt.confidence >= 0.75), "speech_intonation": (audio_result.stt.metadata or {}).get("intonation")},
                      f"{correlation_id}:audio:{sequence}"),
                audio_result.stt.text,
                _speech_ingress_guard=_ingress_guard,
                _speech_lifecycle_guard=getattr(_ingress_guard, "lifecycle_current", _ingress_guard),
                _speech_trace_key=trace_key,
            )
            trace_outcome = 'completed' if payload.get("reason") not in {"stale_session_generation", "stale_sequence"} else 'cancelled'
            disposition_ready()
            if payload.get("reason") != "stale_session_generation" and self._session_epochs.get(session_id, 0) == epoch:
                await self._invoke_audio_update_hook(session_id, payload, generation=epoch, correlation_id=correlation_id)
        finally:
            self._finish_canonical_voice_trace(session_id, trace_key, trace_outcome)
            disposition_ready()
            self._finish_game_audio_wait(_game_audio_wait)

    def _untrusted_stt(self, result) -> bool:
        threshold = getattr(getattr(self.s2s_audio, "config", None), "stt_confidence_threshold", 0.45)
        stt = result.stt
        return (stt is None or stt.unknown or type(stt.confidence) not in (int, float)
                or not math.isfinite(stt.confidence) or not threshold <= stt.confidence <= 1
                or result.ingress_status in {"stt_unknown", "stt_low_confidence", "stt_failure"})

    async def _receive_canonical_audio(self, session_id: str, samples: tuple[float, ...], sequence: int, *, wait_for_turn: bool, _ingress_guard=None, _on_ingress_end=None) -> dict[str, Any]:
        await self.expire_engagement_sessions()
        if self._profile_replacing(session_id):
            return {'session_id':session_id, 'reason':'profile_replacing', 'outputs':[], 'pending':False}
        state = self.canonical_runtime.sessions.get(session_id)
        if state is not None and state.identity_request_id and not self._identity_scope_live(session_id):
            return {'session_id':session_id, 'reason':'stale_profile_context', 'outputs':[], 'pending':False}
        if state is not None and state.interaction_idle:
            return {"session_id": session_id, "reason": "interaction_idle_button_required", "outputs": [], "pending": False}
        if (_ingress_guard is not None and not _ingress_guard()
                and not getattr(_ingress_guard, 'game_capture_admitted', lambda: False)()):
            return {"session_id": session_id, "reason": "stale_session_generation", "outputs": [], "pending": False}
        session = self.sessions.get(session_id)
        if session is None:
            return {"session_id": session_id, "state": Lifecycle.IDLE.value, "outputs": [], "reason": "audio_session_required", "audio_status": "ignored", "pending": False}
        if self.s2s_audio is None:
            return {**self._result(session, [], "audio_unavailable"), "audio_status": "ignored", "barge_in": False, "pending": False}
        # HID, a panel action and playback completion each have their own
        # sequence. None can consume a microphone frame or rewind replay
        # protection while VAD is still collecting an unfinished answer.
        active = self.canonical_runtime.sessions.get(session_id)
        cursors = active.last_sequence_by_source if active is not None else {}
        if session.state == Lifecycle.ENDED or sequence <= max(
                cursors.get("uart_pcm_frame", 0), cursors.get("uart_audio", 0)):
            return {**self._result(session, [], "late_or_duplicate_audio"), "pending": False}
        if active is None or not active.audio_open:
            return {**self._result(session, [], "audio_not_listening"), "audio_status": "handset_required", "pending": False, "barge_in": False}
        # Reserve before the first await. uart_audio is the later SpeechReceived
        # event; using that same cursor here would reject our own ASR result.
        cursors["uart_pcm_frame"] = sequence
        epoch = self._session_epochs.get(session_id, 0)
        session.last_sequence, session.last_activity_at = sequence, self.now()
        from .s2s import TurnResult, LocalS2SPipeline
        # An adapted/overridden feed may have its own full-context contract.
        # Only the built-in implementation is known to need just routing labels.
        native_feed = (type(self.s2s_audio) is LocalS2SPipeline
                       and "feed_audio" not in vars(self.s2s_audio))
        context = (self._canonical_capture_context(session_id) if native_feed
                   else self._canonical_audio_context(session_id))
        # An utterance can span several uploads and a retry phase boundary.
        # Keep its first private-listener owner on the bounded VAD instance,
        # not on the final (possibly fresh-phase silence) transport frame.
        utterance_guard = _ingress_guard
        pipeline = None
        if isinstance(self.s2s_audio, LocalS2SPipeline):
            pipeline = self.s2s_audio._get_or_create_ingress(session_id)
            age_origin = getattr(_ingress_guard, 'age_capture_origin', None)
            if age_origin is not None and age_origin[0] is None:
                _ingress_guard.age_capture_origin = (pipeline, pipeline.speech_confirmations, age_origin[2])
            prior_owner = getattr(pipeline, "_canonical_private_owner", None)
            if ((getattr(prior_owner, "safety_only_prefix", False) or hasattr(prior_owner, "safety_prefix_origin"))
                    and not prior_owner.lifecycle_current()):
                pipeline.reset()
                prior_owner = None
            safety_scope = self._voice_safety_scope(_ingress_guard)
            if safety_scope:
                _ingress_guard.safety_prefix_origin = (
                    sequence, epoch, self.s2s_audio.generations.get(session_id, 0), safety_scope)
            buffered = pipeline.active or bool(pipeline._vad_pending) or bool(pipeline._pre_roll)
            state = self.canonical_runtime.sessions.get(session_id)
            if (buffered and not pipeline.active
                    and getattr(prior_owner, "admitted_mode", None) == "exhibition_age_prompt"
                    and getattr(_ingress_guard, "admitted_mode", None) == "exhibition_age_selection"
                    and getattr(prior_owner, "live_menu_input", True) is False
                    and getattr(_ingress_guard, "live_menu_input", True) is False
                    and state is not None and state.mode == "exhibition_age_selection"
                    and state.active_audio_id is None and state.age_years is None
                    and state.playback_lease is None and state.safety_severity == "none"
                    and prior_owner.lifecycle_current() and prior_owner.capture_current()
                    and not any(pipeline._pre_roll) and not any(pipeline._vad_pending)):
                # Direct PCM has no physical prompt-completion receipt. Digital zero
                # alone is not a pending answer: retain the padding, not its obsolete
                # age-prompt lease. A single nonzero sample keeps the original owner.
                buffered = False
            if (buffered and not pipeline.active
                    and self._native_name_padding_successor(session_id, state, prior_owner, _ingress_guard)
                    and not any(pipeline._pre_roll) and not any(pipeline._vad_pending)):
                # Endpoint silence retained while a decoder was busy is not a
                # spoken name. Preserve the digital padding but admit the fresh
                # onset under the actual following retry owner. Any nonzero
                # old sample retains its original authority.
                buffered = False
            if buffered and prior_owner is not None:
                utterance_guard = prior_owner
                if (hasattr(prior_owner, 'game_capture_admitted') and not prior_owner()
                        and prior_owner.game_capture_current()
                        and not prior_owner.game_capture_admitted()):
                    return {"session_id": session_id, "reason": "stale_session_generation", "outputs": [], "pending": False}
            else:
                utterance_guard = _ingress_guard
                pipeline._canonical_private_owner = (_ingress_guard
                    if state is not None and (safety_scope == "native_voice" or state.mode in {
                                                           "personal_welcome_listen", "game_active", 'game_menu', 'fixed_story_menu',
                                                           'root_menu', 'menu_ready', 'personal_story_theme', 'personal_story_playing',
                                                           'personal_story_generating', 'personal_story_validating',
                                                           'fixed_story_playing', 'story_speech_analysis', 'story_paused',
                                                           'exhibition_menu_repeat_listen', 'exhibition_menu_tutorial_buttons',
                                                           'exhibition_menu_replay_buttons', 'exhibition_menu_wave', 'exhibition_menu_repeat_prompt',
                                                           'exhibition_age_prompt', 'wellbeing_check',
                                                           'exhibition_name_question', 'exhibition_name_capture', 'exhibition_age_selection', 'bear_dialogue'}) else None)
        async def no_llm_turn(_text: str, _generation: int):
            return TurnResult((), (), False, None)
        async def speech_started():
            if utterance_guard is None or not utterance_guard():
                return False
            current = self.canonical_runtime.sessions.get(session_id)
            if current is None or not current.audio_open or current.handset != "up":
                return False
            word_prompt = (current.mode == 'game_active' and current.active_game_id == 'word_game'
                and current.game_audio_stage == 'prompt' and current.active_audio_id == 'GAME_PROMPT')
            if (word_prompt or (self.canonical_runtime.exhibition_mode and (current.mode != "bear_dialogue"
                    or current.safety_severity != "none" or current.pending_initiative
                    or current.pending_game_offer))):
                return False  # Preserve audio/ASR ownership until recognized and verified.

            pending_decode = getattr(self.s2s_audio, "pending_tasks", {}).get(session_id)
            if (getattr(utterance_guard, "chat_playback_overlap", False)
                    or (getattr(utterance_guard, "native_chat_floor", False)
                        and (getattr(pipeline, "_dialogue_cut", False)
                            or (pending_decode is not None and not pending_decode.done())))):
                return False  # A raw onset cannot revoke already-admitted native safety work.
            if not current.active_audio_id:
                s2s_active = bool(self.bounded_s2s is not None and self.bounded_s2s.is_active(session_id))
                if not s2s_active:
                    return None  # Pending recognition uses the pipeline's existing cancellation.
                is_speaking_fn = getattr(self.bounded_s2s, "is_speaking", None)
                speaking = bool(is_speaking_fn(session_id)) if callable(is_speaking_fn) else True
                if not speaking:
                    return False
            from .audio_interruption import SpeechInterruption
            ticket = SpeechInterruption(self, session_id, pipeline, utterance_guard)
            payload = {"playback_lease": current.playback_lease} if current.playback_lease else {}
            result = await self._receive_canonical_event(Event("SpeechStarted", session_id, sequence,
                self.now(), "audio_onset", payload, f"{session.correlation_id}:onset:{sequence}"),
                _speech_interrupt_owner=ticket)
            accepted = ticket.current() and result.get("reason") in {
                "speech_started_interrupted", "story_speech_started_paused"}
            if accepted and result.get("reason") == "speech_started_interrupted":
                state_after = self.canonical_runtime.sessions.get(session_id)
                if state_after is not None and state_after.active_audio_id is None:
                    await self._set_dialogue_lighting_phase(session_id, "listening")
            return accepted
        # In EXPO, raw PCM/VAD must not defer an automatic hint. The
        # post-ASR safety check retains its independent exact-question guard.
        game_wait_guard = None if self.canonical_runtime.exhibition_mode else utterance_guard
        with contextlib.ExitStack() as waits:
            audio_wait = waits.enter_context(self._game_audio_wait(session_id, pipeline, game_wait_guard))
            cur_st = self.canonical_runtime.sessions.get(session_id)
            playback_active = bool(
                cur_st is not None and (
                    cur_st.active_audio_id
                    or (self.bounded_s2s is not None and self.bounded_s2s.is_active(session_id)
                        and (not callable(getattr(self.bounded_s2s, "is_speaking", None)) or self.bounded_s2s.is_speaking(session_id)))
                )
            )
            kwargs = {"_speech_started": speech_started, "_on_ingress_end": _on_ingress_end, "playback_active": playback_active} if isinstance(self.s2s_audio, LocalS2SPipeline) else {}
            if kwargs and getattr(utterance_guard, "physical_safety_prefix", False):
                # This was already admitted before the transition; never let
                # it barge in or wait behind the new scene's full response.
                kwargs["expo_voice_policy"] = "background"
                kwargs["playback_active"] = False
            elif kwargs and self.canonical_runtime.exhibition_mode:
                kwargs["expo_voice_policy"] = ("chat" if cur_st is not None
                    and cur_st.mode == "bear_dialogue" and not cur_st.pending_initiative
                    and not cur_st.pending_game_offer else "background")
                if (kwargs["expo_voice_policy"] == "chat"
                        and getattr(utterance_guard, "dialogue_native_current", lambda: False)()):
                    kwargs["_native_chat_floor"] = True
                    kwargs["_native_chat_capture_current"] = utterance_guard.dialogue_native_current
                    utterance_guard.native_chat_floor = True
                    if not pipeline.active:
                        # Latch at the beginning of this VAD span, not when a
                        # later playback might have finished during STT.
                        utterance_guard.chat_playback_overlap = playback_active
                        echo_keys = getattr(self.bounded_s2s, "current_postposed_chat_echo_keys", None)
                        utterance_guard.postposed_chat_echo_keys = (
                            echo_keys(session_id) if playback_active and callable(echo_keys) else ())
                        unwritten = getattr(self, "_native_unwritten_quiet_hint", None)
                        lease = cur_st.playback_lease
                        utterance_guard.quiet_hint_candidate = (
                            lease if lease and unwritten is not None and unwritten(session_id, lease) else None)
                        utterance_guard.quiet_hint_clean_endpoint = None
                    quiet_hint = getattr(utterance_guard, "quiet_hint_candidate", None)
                    if quiet_hint:
                        def ambiguous_until_endpoint():
                            unwritten = self._native_unwritten_quiet_hint
                            if (utterance_guard.dialogue_native_current()
                                    and unwritten(session_id, quiet_hint)):
                                utterance_guard.quiet_hint_clean_endpoint = quiet_hint
                            if _on_ingress_end is not None:
                                _on_ingress_end()
                        kwargs["_on_ingress_end"] = ambiguous_until_endpoint
                if kwargs["expo_voice_policy"] == "background" or kwargs.get("_native_chat_floor"):
                    kwargs["_background_predecessors"] = tuple(
                        disposition for task in self._audio_completions.get(session_id, ())
                        if (disposition := getattr(task, "_canonical_disposition", None)) is not None)
                if kwargs["expo_voice_policy"] == "background":
                    if cur_st is not None and cur_st.mode == "game_active":
                        # Every game can receive an exit or urgent request. Only a
                        # complete utterance admitted to STT can defer the hint.
                        # The timer still owns key holds and demonstration steps.
                        def admitted():
                            nonlocal audio_wait
                            audio_wait = waits.enter_context(self._game_audio_wait(
                                session_id, pipeline, utterance_guard, decoding=True))
                            if _on_ingress_end is not None:
                                _on_ingress_end()
                        def queued_decode():
                            # A queued turn's own recognition timeout starts here.
                            # Never renew an expired wait or an older question.
                            now = self.monotonic_now()
                            if (audio_wait is not None and now < audio_wait["deadline"]
                                    and self._game_audio_waits.get(audio_wait["token"]) is audio_wait
                                    and audio_wait["owner"] == self._game_speech_check_owner(session_id)
                                    and utterance_guard()):
                                audio_wait["deadline"] = now + self.s2s_audio.config.stt_timeout_s
                                self._sync_game_timer(session_id)

                        kwargs["_on_ingress_end"] = admitted
                        kwargs["_on_queued_decode"] = queued_decode
            post_prompt = bool(pipeline is not None and pipeline.active and not playback_active
                and getattr(utterance_guard, "chat_playback_overlap", False)
                and getattr(utterance_guard, "dialogue_finished_prompt", lambda: None)())
            voiced_before = pipeline._voiced_samples if post_prompt else 0
            audio_result = await self.s2s_audio.feed_audio(session_id, samples, context, wait_for_turn=wait_for_turn, turn_handler=no_llm_turn, **kwargs)
            if post_prompt and pipeline.active and pipeline._voiced_samples > voiced_before:
                utterance_guard.post_prompt_voiced_samples = min(2048,
                    getattr(utterance_guard, "post_prompt_voiced_samples", 0)
                    + pipeline._voiced_samples - voiced_before)
            if (isinstance(self.s2s_audio, LocalS2SPipeline)
                    and getattr(pipeline, "_canonical_private_owner", None) is utterance_guard
                    and audio_result.ingress_status == "collecting"):
                initiative_stale = (utterance_guard is not None and
                    getattr(utterance_guard, "initiative_scope", None) != self._initiative_capture_scope(session_id))
                if not pipeline.active and utterance_guard is not None and (not utterance_guard() or initiative_stale):
                    # Low-VAD pre-roll can contain speech: keep its provenance until
                    # normal bounded rolling has certainly displaced every old sample.
                    replacement = getattr(pipeline, "_canonical_private_replacement_owner", None)
                    if replacement is None or not replacement():
                        pipeline._canonical_private_stale_samples = 0
                        pipeline._canonical_private_replacement_owner = _ingress_guard
                    stale_samples = getattr(pipeline, "_canonical_private_stale_samples", 0) + len(samples)
                    pipeline._canonical_private_stale_samples = stale_samples
                    if stale_samples >= (pipeline._pre_roll.maxlen or 0) + 512:
                        pipeline._canonical_private_owner = _ingress_guard
                        pipeline._canonical_private_stale_samples = 0
                        pipeline._canonical_private_replacement_owner = None
                else:
                    pipeline._canonical_private_stale_samples = 0
                    pipeline._canonical_private_replacement_owner = None
            if audio_result.ingress_status != "collecting":
                getattr(utterance_guard, "release_interruption", lambda: None)()
            _ingress_guard = utterance_guard
            await self.expire_identity_leases()
            current = self.sessions.get(session_id)
            if (current is not session or session.state == Lifecycle.ENDED
                    or not bool(getattr(self.canonical_runtime.sessions.get(session_id), "audio_open", False))
                    or self._session_epochs.get(session_id, 0) != epoch
                    or (_ingress_guard is not None and not getattr(_ingress_guard, "lifecycle_current", _ingress_guard)())):
                return {"session_id": session_id, "state": "idle", "outputs": [],
                        "reason": "stale_session_generation", "audio_status": "ignored",
                        "pending": False, "barge_in": False}
            barge_outputs = [{"action": "barge_in", "status": "previous_output_cancelled"}] if audio_result.barge_in else []
            if audio_result.pending is not None:
                epoch = self._session_epochs.get(session_id, 0)
                disposition = asyncio.get_running_loop().create_future()
                safety_scope = self._voice_safety_scope(_ingress_guard)
                if (getattr(_ingress_guard, "native_chat_floor", False)
                        and isinstance(self.s2s_audio, LocalS2SPipeline)):
                    audio_result.pending._native_chat_visit = _ingress_guard.dialogue_safety_visit_current
                if (isinstance(self.s2s_audio, LocalS2SPipeline)
                        and self.s2s_audio._background_queued.get(session_id) is audio_result.pending
                        and safety_scope and callable(getattr(_ingress_guard, "lifecycle_current", None))):
                    audio_result.pending._safety_review_owner = (
                        sequence, epoch, self._voice_safety_lifetime(_ingress_guard, safety_scope), safety_scope)
                if getattr(_ingress_guard, "story_safety_origin", None) is not None:
                    audio_result.pending._speech_story_safety = (
                        _ingress_guard.story_safety_origin, _ingress_guard.lifecycle_current)
                completion = asyncio.create_task(self._complete_canonical_audio_turn(session_id, sequence,
                    audio_result.pending, epoch, session.correlation_id, _ingress_guard=_ingress_guard,
                    _game_audio_wait=audio_wait, _disposition=disposition), name=f"canonical-audio-{session_id}")
                completion._canonical_ingress_guard = _ingress_guard
                completion._canonical_disposition = disposition
                # A task cancelled before its coroutine enters also releases ownership.
                completion.add_done_callback(lambda _done, signal=disposition:
                    signal.set_result(None) if not signal.done() else None)
                if audio_wait is not None:
                    audio_wait["completion"] = completion
                owned = self._audio_completions.setdefault(session_id, set()); owned.add(completion)
                self._audio_completion_started_at[session_id] = self.monotonic_now()
                completion.add_done_callback(self._audio_completion_callback(session_id))
                completion.add_done_callback(lambda _done, wait=audio_wait: self._finish_game_audio_wait(wait))
                self.sessions.save(session)
                return {**self._result(session, barge_outputs, "audio_processing"), "audio_status": "processing", "pending": True, "barge_in": audio_result.barge_in}
            if audio_result.ingress_status == "stt_busy":
                return await self._canonical_stt_busy(session_id, sequence,
                    ingress_guard=_ingress_guard, barge_in=audio_result.barge_in)
            if not self._unadmitted_native_chat_hypothesis(audio_result, _ingress_guard):
                self._journal_asr(session_id, audio_result,
                                  capture_mode=getattr(_ingress_guard, "admitted_mode", None))
            if audio_result.stt is not None and audio_result.stt.text.strip():
                logger.info(
                    "speech_received chars=%d conf=%.2f mode=%s",
                    len(audio_result.stt.text.strip()),
                    float(getattr(audio_result.stt, "confidence", 0.0) or 0.0),
                    getattr(active, "mode", None),
                )
                trace_key = getattr(audio_result, 'trace_key', None)
                trace_outcome = 'cancelled'
                try:
                    result = await self._receive_canonical_event(Event("SpeechReceived", session_id, sequence, self.now(), "uart_audio", {"length": len(audio_result.stt.text), "_chat_partial_audio": bool(audio_result.turn and audio_result.turn.fallback_reason == "audio_too_long"), "_stt_untrusted": self._untrusted_stt(audio_result), "_name_confident": (not self._untrusted_stt(audio_result) and audio_result.stt.confidence >= 0.75)}, f"{session.correlation_id}:audio:{sequence}"), audio_result.stt.text, _speech_ingress_guard=_ingress_guard, _speech_lifecycle_guard=getattr(_ingress_guard, "lifecycle_current", _ingress_guard), _speech_trace_key=trace_key)
                    trace_outcome = 'completed' if result.get("reason") not in {"stale_session_generation", "stale_sequence"} else 'cancelled'
                finally:
                    self._finish_canonical_voice_trace(session_id, trace_key, trace_outcome)
                result["audio_status"] = audio_result.ingress_status; result["pending"] = False; result["barge_in"] = audio_result.barge_in
                return result
            if (_ingress_guard is not None and not _ingress_guard()
                    and not (audio_result.ingress_status == 'collecting'
                        and getattr(_ingress_guard, 'game_capture_admitted', lambda: False)())):
                return {**self._result(session, [], "stale_session_generation"), "pending": False}
            if audio_result.turn is not None and audio_result.turn.fallback_reason:
                if audio_result.barge_in:
                    await self._set_dialogue_lighting_phase(session_id, "listening")
                if audio_result.ingress_status in {"stt_unknown", "stt_failure", "stt_low_confidence"}:
                    retry = await self._dialogue_asr_retry(session_id, _ingress_guard,
                        long_turn=bool(audio_result.turn and audio_result.turn.fallback_reason == "audio_too_long"))
                    if retry is not None:
                        return {**retry, "reason": "audio_retry", "audio_status": audio_result.ingress_status,
                                "pending": False, "barge_in": audio_result.barge_in}
                return {**self._result(session, barge_outputs + [{"action": "audio_retry", "reason": audio_result.turn.fallback_reason}], "audio_retry"), "audio_status": audio_result.ingress_status, "pending": False, "barge_in": audio_result.barge_in}
            self.sessions.save(session)
            return {**self._result(session, barge_outputs, audio_result.ingress_status), "audio_status": audio_result.ingress_status, "pending": False, "barge_in": audio_result.barge_in}

    def _native_name_padding_successor(self, session_id, state, prior, incoming):
        """Recognize the adjacent native retry lease without transferring speech."""
        old = getattr(prior, 'native_name_padding_origin', None)
        new = getattr(incoming, 'native_name_padding_origin', None)
        if not (old is not None and new is not None and state is not None
                and old[0] is new[0] is state and new[1] == state.state_version
                and old[2:] == new[2:]
                and state.mode == 'exhibition_name_capture' and state.handset == 'up'
                and state.audio_open and state.safety_severity == 'none' and not state.pending_name
                and not prior() and prior.lifecycle_current() and prior.capture_current()
                and incoming() and incoming.lifecycle_current() and incoming.capture_current()):
            return False
        active = self._active_audio.get(session_id)
        if state.active_audio_id == 'PHRASE_074':
            return bool(old[1] + 1 == new[1] and state.playback_lease and active is not None
                and active.get('content_id') == state.active_audio_id
                and active.get('playback_lease') == state.playback_lease
                and active.get('generation') == self._session_epochs.get(session_id, 0)
                and incoming.name_capture_current())
        receipt = (getattr(state, '_name_retry_completed', None)
                   if state.substate == 'exhibition_name_retry_ready' else None)
        return bool(active is None and state.active_audio_id is None and state.playback_lease is None
            and receipt is not None and receipt[0] == old[1] + 1 and receipt[1]
            and receipt[2] == new[1] == receipt[0] + 1)

    def _age_retry_capture_current(self, session_id, origin):
        state = self.canonical_runtime.sessions.get(session_id)
        retry = getattr(state, '_age_retry_started', None)
        if not (origin is not None and retry is not None and retry[0]() is origin[0]
            and origin[1] == retry[1] and origin[2] in {retry[2], retry[3]}
            and getattr(self.s2s_audio, 'ingress', {}).get(session_id) is origin[0]
            and state.mode == 'exhibition_age_selection' and state.age_years is None
            and state.safety_severity == 'none'):
            return False
        if (state.state_version == retry[3] and state.active_audio_id in {'PHRASE_075', 'AGE_CLARIFY'}
                and state.playback_lease == retry[4]):
            return True
        completed = getattr(state, '_age_retry_completed', None)
        return bool(completed is not None and completed[:5] == retry
            and state.state_version == completed[5]
            and state.active_audio_id is None and state.playback_lease is None
            and self._active_audio.get(session_id) is None)

    @_runtime_ingress_guard
    async def receive_audio_async(self, session_id: str, samples: tuple[float, ...], sequence: int, *, wait_for_turn: bool = True, _ingress_guard=None, _on_ingress_end=None) -> dict[str, Any]:
        if _ingress_guard is None:
            record = self.sessions.get(session_id)
            epoch = self._session_epochs.get(session_id, 0)
            active = self.canonical_runtime.sessions.get(session_id)
            interaction_open = bool(active and active.audio_open)
            _ingress_guard = lambda: (self.sessions.get(session_id) is record
                                     and bool(getattr(self.canonical_runtime.sessions.get(session_id), "audio_open", False)) == interaction_open
                                     and self._session_epochs.get(session_id, 0) == epoch)
        # Ordinary phase authority is narrower than physical/session ownership:
        # a completed retry closes the old private-listener answer, but must not
        # erase a danger disclosure from the same still-live capture owner.
        state = self.canonical_runtime.sessions.get(session_id)
        profile_generation = self._profile_context_generations.get(session_id, 0)
        version = state.state_version if state is not None else None
        private_phase = bool(state and state.mode == "personal_welcome_listen")
        menu_repeat_phase = bool(state and state.mode == 'exhibition_menu_repeat_listen')
        question_phase = bool(state and state.mode in {'exhibition_age_prompt', 'exhibition_menu_repeat_prompt'})
        onboarding_mode = state.mode if state and state.mode in {'exhibition_name_question', 'exhibition_name_capture', 'exhibition_age_selection'} else None
        wellbeing_phase = bool(state and state.mode == 'wellbeing_check')
        wellbeing_question = state.support_question_kind if wellbeing_phase else None
        game_phase = bool(state and state.mode == "game_active")
        game_scope = getattr(_ingress_guard, 'game_voice_scope', self._game_voice_scope(session_id))
        game_owner = self._game_speech_check_owner(session_id)
        catalogue_scope = self._catalogue_voice_scope(session_id)
        conversation_scene = ((id(state), state.mode) if state is not None and state.mode in
                              {'bear_dialogue','support_intake','schedule_weather'} else None)
        def root_scope(current):
            mode = getattr(current, "mode", None)
            return ((id(current), mode, getattr(current, "_navigation_epoch", 0))
                    if mode in {"root_menu", "menu_ready"} else None)
        def story_scope(current):
            mode = getattr(current, "mode", None)
            phase = ("playing" if mode in {"fixed_story_playing", "story_speech_analysis", "personal_story_playing"}
                     else "paused" if mode == "story_paused" else None)
            return ((id(current), current.active_story_id, current.playback_lease, phase,
                     getattr(current, "_navigation_epoch", 0) if phase == "paused" else None)
                    if phase else None)
        def preparing_scope(current):
            mode = getattr(current, "mode", None)
            return ((id(current), mode, getattr(current, "_navigation_epoch", 0),
                     getattr(self._personal_stories.get(session_id), "request_id", None))
                    if mode in {"personal_story_generating", "personal_story_validating"} else None)
        admitted_root, admitted_story = root_scope(state), story_scope(state)
        admitted_preparing = preparing_scope(state)
        def preparing_current():
            current = preparing_scope(self.canonical_runtime.sessions.get(session_id))
            return (current is not None and current[:3] == admitted_preparing[:3]
                    and (admitted_preparing[3] is None or current[3] == admitted_preparing[3]))
        transport_guard = _ingress_guard
        initiative_scope = getattr(transport_guard, "initiative_scope", self._initiative_capture_scope(session_id))
        ordinary_phase_guard = lambda: (transport_guard()
            and self._profile_context_generations.get(session_id, 0) == profile_generation
            and (conversation_scene is None or ((id(self.canonical_runtime.sessions.get(session_id)),
                getattr(self.canonical_runtime.sessions.get(session_id), 'mode', None)) == conversation_scene))
            and (catalogue_scope is None or self._catalogue_voice_scope(session_id) == catalogue_scope)
            and (admitted_root is None or root_scope(self.canonical_runtime.sessions.get(session_id)) == admitted_root)
            and (admitted_story is None or story_scope(self.canonical_runtime.sessions.get(session_id)) == admitted_story)
            and (admitted_preparing is None or preparing_current())
            and (not private_phase or (self.canonical_runtime.sessions.get(session_id) is state
                and state.state_version == version))
            # A finished menu answer cannot become a new dialogue turn or
            # answer a replacement question while its completion awaits expiry.
            and (not menu_repeat_phase or (self.canonical_runtime.sessions.get(session_id) is state
                and state.state_version == version))
            and (not question_phase or (self.canonical_runtime.sessions.get(session_id) is state
                and state.state_version == version) or getattr(transport_guard, 'question_capture_current', lambda: False)())
            and (onboarding_mode is None or (self.canonical_runtime.sessions.get(session_id) is state
                and state.mode == onboarding_mode and state.state_version == version)
                or getattr(transport_guard, 'name_capture_current', lambda: False)()
                or (onboarding_mode == 'exhibition_age_selection'
                    and self._age_retry_capture_current(session_id, phase_guard.age_capture_origin)))
            # A yes/no answer belongs to the particular wellbeing question,
            # including a repeated question with a fresh playback owner.
            and (not wellbeing_phase or (self.canonical_runtime.sessions.get(session_id) is state
                and state.mode == 'wellbeing_check' and state.state_version == version
                and state.support_question_kind == wellbeing_question))
            and (not game_phase or (game_scope is not None
                and self._game_speech_check_owner(session_id) == game_owner
                and self._game_voice_scope(session_id) == game_scope)))
        interruption = [None]
        capture_current = getattr(transport_guard, 'capture_current', lambda: True)
        def phase_guard():
            phase_guard.last_capture_current = bool(capture_current()
                and (not game_phase or game_capture_current()))
            phase_guard.last_phase_current = None
            if not phase_guard.last_capture_current:
                return False
            phase_guard.last_phase_current = bool(ordinary_phase_guard()
                or bool(interruption[0] and interruption[0].current()))
            return phase_guard.last_phase_current
        def accept_interruption(ticket):
            interruption[0] = ticket
            accept = getattr(transport_guard, "accept_interruption", None)
            if callable(accept):
                accept(ticket)
        phase_guard.accept_interruption = accept_interruption
        phase_guard.release_interruption = getattr(transport_guard, "release_interruption", lambda: None)
        lifecycle_guard = getattr(transport_guard, "lifecycle_current", transport_guard)
        phase_guard.lifecycle_current = lambda: (lifecycle_guard()
            and self._profile_context_generations.get(session_id, 0) == profile_generation)
        phase_guard.admitted_mode = getattr(transport_guard, "admitted_mode", getattr(state, "mode", None))
        phase_guard.initiative_scope = initiative_scope
        phase_guard.capture_current = capture_current
        native_marker = getattr(transport_guard, "capture_token", None)
        if isinstance(native_marker, tuple) and len(native_marker) == 3 and native_marker[0] is not None:
            phase_guard.chat_capture_marker = (id(native_marker[0]), native_marker[1], native_marker[2])
        if getattr(transport_guard, 'headless_worker_pcm', False):
            phase_guard.dialogue_native_current = getattr(transport_guard, 'dialogue_native_current', lambda: False)
            phase_guard.dialogue_safety_visit_current = getattr(transport_guard, 'dialogue_safety_visit_current', lambda: False)
            phase_guard.dialogue_finished_prompt = getattr(transport_guard, 'dialogue_finished_prompt', lambda: None)
        # A finished upload can contain a wake prefix and a later help request.
        # Never terminate that transport at the prefix.
        phase_guard.live_menu_input = (hasattr(transport_guard, 'capture_token')
                                       and getattr(transport_guard, 'collection_owner', None) is None)
        padding_origin = getattr(transport_guard, 'native_name_padding_origin', None)
        if (getattr(transport_guard, 'headless_worker_pcm', False) and phase_guard.live_menu_input
                and padding_origin is not None and padding_origin[0] is state
                and padding_origin[1] == version and hasattr(phase_guard, 'chat_capture_marker')):
            phase_guard.native_name_padding_origin = (
                state, version, phase_guard.chat_capture_marker, transport_guard.collection_epoch)
        if game_phase:
            capture_scope = self._game_capture_scope(session_id)
            game_capture_current = getattr(transport_guard, 'game_capture_current',
                lambda: (capture_scope is not None and lifecycle_guard() and capture_current()
                    and self._game_capture_scope(session_id) == capture_scope))
            phase_guard.game_capture_current = game_capture_current
            phase_guard.game_capture_admitted = lambda: game_capture_current() and transport_guard()
        phase_guard.name_capture_current = getattr(transport_guard, 'name_capture_current', lambda: False)
        phase_guard.root_capture_current = getattr(transport_guard, 'root_capture_current', lambda: False)
        phase_guard.question_capture_current = getattr(transport_guard, 'question_capture_current', lambda: False)
        phase_guard.repeat_menu_capture = getattr(transport_guard, 'repeat_menu_capture', None)
        phase_guard.menu_tour_capture_current = getattr(transport_guard, 'menu_tour_capture_current', lambda: False)
        if hasattr(transport_guard, 'menu_tour_capture_origin'):
            phase_guard.menu_tour_capture_origin = transport_guard.menu_tour_capture_origin
        if onboarding_mode == 'exhibition_age_selection':
            phase_guard.age_capture_origin = getattr(transport_guard, 'age_capture_origin', None) or (None, 0, version)
        if wellbeing_phase and state.safety_severity == 'none':
            phase_guard.wellbeing_question = wellbeing_question
        if catalogue_scope is not None:
            phase_guard.catalogue_descriptor = copy.deepcopy(getattr(transport_guard, 'catalogue_descriptor', state.scene_menu_descriptor))
        return await self._receive_canonical_audio(session_id, samples, sequence, wait_for_turn=wait_for_turn, _ingress_guard=phase_guard, _on_ingress_end=_on_ingress_end)

    @staticmethod
    def _bounded_diagnostic_reason(value: Any) -> str | None:
        if value is None:
            return None
        text = " ".join(str(value).split())
        # Diagnostics must not become a second user-input or secret store.
        for marker in ("Bearer ", "token=", "api_key=", "password="):
            if marker.casefold() in text.casefold():
                text = text[:text.casefold().index(marker.casefold())] + "[redacted]"
                break
        return text[:160] or None

    def _record_audio_completion_diagnostic(self, event_name: str, *, session_id: str | None = None,
                                           operation: str | None = None, generation: Any = None,
                                           correlation_id: str | None = None, **details: Any) -> dict[str, Any]:
        # Keep the event schema stable and JSON-safe even when a test/double
        # supplies an exotic exception or payload object.
        diagnostic: dict[str, Any] = {
            "event": event_name, "event_type": event_name,
            "timestamp": time.time(), "session_id": session_id,
            "correlation_id": correlation_id, "generation": generation,
            "operation": operation,
        }
        for key, value in details.items():
            if value is None:
                continue
            if key in {"reason", "error", "detail"}:
                value = self._bounded_diagnostic_reason(value)
            elif key in {"exception_type", "exception_class"}:
                value = str(value)[:120]
                diagnostic["exception_class"] = value
                if key == "exception_type":
                    diagnostic["exception_type"] = value
                continue
            elif key in {"hook_name", "mandatory", "chunk_index", "token", "sequence", "operation"}:
                if key == "hook_name":
                    value = str(value)[:120]
                elif key == "mandatory":
                    value = bool(value)
                elif key in {"chunk_index", "token", "sequence"}:
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        continue
            elif isinstance(value, (str, int, float, bool)):
                pass
            else:
                continue
            if value is not None:
                diagnostic[key] = value
        diagnostic = {key: value for key, value in diagnostic.items() if value is not None}
        self._audio_completion_diagnostics.append(diagnostic)
        self.runtime_status["last_audio_completion_diagnostic"] = diagnostic
        metrics = self.metrics
        inc = getattr(metrics, "inc", None)
        if callable(inc):
            try:
                inc("audio_completion_diagnostics")
                inc(f"audio_completion_{event_name}")
            except Exception as exc:
                # Diagnostics are best effort and must never make a done
                # callback itself raise another detached exception.
                self.runtime_status["last_audio_diagnostic_metrics_error"] = type(exc).__name__
        publish = getattr(metrics, "event", None)
        if callable(publish):
            try:
                publish(event_name, **diagnostic)
            except Exception as exc:
                self.runtime_status["last_audio_diagnostic_event_error"] = type(exc).__name__
        return diagnostic

    def _forget_audio_completion(self, session_id: str, task: asyncio.Task[Any]) -> None:
        owned = self._audio_completions.get(session_id)
        if owned is None:
            return
        owned.discard(task)
        if not owned:
            self._audio_completions.pop(session_id, None)
            self._audio_completion_started_at.pop(session_id, None)

    def _audio_completion_callback(self, session_id: str) -> Callable[[asyncio.Task[Any]], None]:
        def callback(task: asyncio.Task[Any]) -> None:
            if task in self._audio_completion_observed:
                self._audio_hook_counters["duplicate_callbacks"] += 1
                self._record_audio_completion_diagnostic(
                    "audio_completion_duplicate_callback", session_id=session_id,
                    operation="completion", mandatory=False,
                )
                return
            self._audio_completion_observed.add(task)
            if not task.cancelled():
                try:
                    error = task.exception()
                except asyncio.CancelledError:
                    error = None
                if error is not None:
                    self._record_audio_completion_diagnostic(
                        "audio_completion_task_error", session_id=session_id,
                        exception_type=type(error).__name__,
                        exception_class=type(error).__name__,
                        mandatory=False,
                    )
            self._forget_audio_completion(session_id, task)
        return callback

    async def _cancel_audio_completions(self, session_id: str, *, operation: str = "cleanup",
                                        timeout_s: float | None = None) -> dict[str, Any]:
        """Cancel and classify owned completion tasks without hiding failures."""
        tasks = tuple(task for task in self._audio_completions.get(session_id, set())
                      if task is not asyncio.current_task())
        report: dict[str, Any] = {
            "session_id": session_id, "operation": operation, "task_count": len(tasks),
            "cancelled": 0, "completed": 0, "failed": 0, "timed_out": 0,
            "remaining": 0, "already_done": sum(task.done() for task in tasks),
            "cleanup_completed": True,
        }
        if not tasks:
            self._last_audio_cleanup = report
            return report
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            done, pending = await asyncio.wait(
                tasks, timeout=self.audio_cleanup_timeout_seconds if timeout_s is None else max(0.0, float(timeout_s))
            )
        except asyncio.CancelledError:
            report["cleanup_completed"] = False
            report["remaining"] = sum(not task.done() for task in tasks)
            self._last_audio_cleanup = report
            self._record_audio_completion_diagnostic(
                "audio_completion_cleanup_cancelled", session_id=session_id,
                operation=operation, task_count=len(tasks), remaining=report["remaining"],
                cleanup_completed=False,
            )
            raise
        for task in done:
            if task.cancelled():
                report["cancelled"] += 1
                continue
            try:
                error = task.exception()
            except asyncio.CancelledError:
                report["cancelled"] += 1
                continue
            if error is None:
                report["completed"] += 1
            else:
                report["failed"] += 1
                self._record_audio_completion_diagnostic(
                    "audio_completion_task_error", session_id=session_id,
                    operation=operation, exception_type=type(error).__name__,
                    exception_class=type(error).__name__, mandatory=False,
                )
        report["timed_out"] = len(pending)
        report["remaining"] = sum(not task.done() for task in tasks)
        report["cleanup_completed"] = report["remaining"] == 0
        owned = self._audio_completions.get(session_id)
        if owned is not None:
            owned.difference_update(done)
            if not owned:
                self._audio_completions.pop(session_id, None)
                self._audio_completion_started_at.pop(session_id, None)
        self._last_audio_cleanup = report
        self._record_audio_completion_diagnostic(
            "audio_completion_cleanup", session_id=session_id, operation=operation,
            task_count=report["task_count"], cancelled=report["cancelled"],
            completed=report["completed"], failed=report["failed"],
            timed_out=report["timed_out"], remaining=report["remaining"],
            already_done=report["already_done"], cleanup_completed=report["cleanup_completed"],
        )
        return report

    async def _invoke_audio_update_hook(self, session_id: str, payload: dict[str, Any], *,
                                        generation: Any = None,
                                        correlation_id: str | None = None) -> None:
        """Observe optional completion delivery without changing audio state.

        Playback/state transitions happen before this method and are
        mandatory.  ``audio_update_hook`` is an optional browser/telemetry
        notification.  Its error is therefore recorded and swallowed only at
        this explicit contract boundary; a future mandatory hook sets
        ``audio_update_hook_mandatory`` and the failure propagates to the
        owned completion task and cleanup report.
        """
        hook = self.audio_update_hook
        if hook is None:
            return
        self._audio_hook_counters["invocations"] += 1
        hook_name = getattr(hook, "__qualname__", getattr(hook, "__name__", type(hook).__name__))
        mandatory = bool(getattr(self, "audio_update_hook_mandatory", False))
        hook_name = str(hook_name)[:120]
        hook_details = {
            "hook_name": hook_name,
            "mandatory": mandatory,
            "chunk_index": payload.get("chunk_index"),
            "token": payload.get("token"),
            "sequence": payload.get("sequence"),
        }
        try:
            result = hook(session_id, payload)
            if inspect.isawaitable(result):
                await result
            self._audio_hook_counters["successes"] += 1
        except asyncio.CancelledError:
            self._audio_hook_counters["cancelled"] += 1
            self._record_audio_completion_diagnostic(
                "audio_update_hook_cancelled", session_id=session_id,
                generation=generation, correlation_id=correlation_id,
                operation="audio_update_hook", **hook_details,
            )
            raise
        except Exception as exc:
            self._audio_hook_counters["failures"] += 1
            if mandatory:
                self._audio_hook_counters["mandatory_failures"] += 1
            self._record_audio_completion_diagnostic(
                "audio_update_hook_error", session_id=session_id,
                generation=generation, correlation_id=correlation_id,
                operation="audio_update_hook", exception_type=type(exc).__name__,
                exception_class=type(exc).__name__, reason=type(exc).__name__,
                cleanup_completed=True, **hook_details,
            )
            if mandatory:
                raise RuntimeError("mandatory audio completion hook failed") from exc

    def start_session(self, session_id: str, correlation_id: str | None = None) -> dict[str, Any]:
        current = self.sessions.get(session_id)
        if current is not None:
            return self._result(current, [], "existing_session")
        active = self.sessions.active_for_installation(self.installation_id)
        session = SessionRecord(session_id, self.installation_id, correlation_id or str(uuid.uuid4()), scenario_id="canonical", started_at=self.now(), last_activity_at=self.now())
        if active is not None:
            return self._result(session, [], "installation_busy")
        self.sessions.save(session)
        return self._result(session, [], "session_created")

    async def reset_session(self, session_id: str) -> dict[str, Any]:
        boundary = self._max_client_boundary
        if not self.max_json or boundary is None or boundary.session_id != session_id:
            boundary = None
        waiter = self._session_reset_waiters.get(session_id)
        if waiter is not None and waiter[0] is not asyncio.current_task():
            await asyncio.shield(waiter[1])
        completion = asyncio.get_running_loop().create_future()
        self._session_reset_waiters[session_id] = (asyncio.current_task(), completion)
        try:
            if boundary is not None:
                self._revoke_local_profile(session_id)
            return await self._reset_session_inner(session_id)
        finally:
            try:
                # Also discard source responses arriving while reset awaited
                # audio cleanup. Only a subsequent scan can own the fresh session.
                if boundary is not None and self._max_client_boundary is boundary:
                    boundary.clear_client()
            finally:
                self._session_reset_waiters.pop(session_id, None)
                if not completion.done():
                    completion.set_result(None)

    async def _reset_session_inner(self, session_id: str) -> dict[str, Any]:
        self._end_journal_visit(session_id)
        self._identity_replacements.pop(session_id, None)
        self._drop_public_story_transfer(session_id)
        self._drop_identity_owner(session_id)
        self._discard_private_welcome(session_id)
        self._drop_engagement(session_id, keys=True)
        self._cancel_game_timer(session_id)
        self._drop_game_audio_waits(session_id)
        self._cancel_welcome_timer(session_id)
        self._welcome_timer_sequences.pop(session_id, None)
        self._cancel_menu_tutorial(session_id)
        self._menu_tutorial_sequences.pop(session_id, None)
        self._cancel_menu_repeat_timer(session_id)
        self._menu_repeat_sequences.pop(session_id, None)
        self._cancel_lighting_wave(session_id)
        self._session_epochs[session_id] = self._session_epochs.get(session_id, 0) + 1
        self._session_revisions[session_id] = self._session_revisions.get(session_id, 0) + 1
        self._invalidate_audio_lease(session_id)
        sync_cleanup = {}
        def stop_resource(name, action):
            try:
                action()
                sync_cleanup[name] = {"status": "completed"}
            except Exception as exc:
                failure = {"kind": "session_reset_cleanup_failed", "resource": name,
                           "status": "failed", "exception_type": type(exc).__name__}
                sync_cleanup[name] = failure
                self.canonical_diagnostics.append(failure)
        record = self.sessions.get(session_id)
        if record is not None:
            record.cancellation_token += 1
            record.handset_up = False
            stop_resource("audio", lambda: self.audio.cancel(record.cancellation_token))
        close_capture = getattr(self.s2s_audio, "close_capture", None)
        if callable(close_capture):
            stop_resource("capture", lambda: close_capture(session_id))
        cancel_effects = getattr(self.led, "cancel_effects", None)
        stop_resource("lighting", lambda: cancel_effects(clear=True)
                      if callable(cancel_effects) else self.led.clear_all())
        if self.canonical_runtime is not None:
            self.canonical_runtime.reset(session_id)
            # Direct resets bypass the canonical event observer. Retire only
            # this owner, before asynchronous cleanup can admit a new visit.
            if callable(self.technical_reset_observer):
                try:
                    self.technical_reset_observer(session_id)
                except Exception:
                    self.canonical_diagnostics.append({"kind": "operator_observation_failed"})
        self.last_canonical_state = {
            "session_id": session_id, "mode": "idle", "handset": "down",
            "expected_inputs": ["handset_up"],
        }
        self.last_canonical_effects = []
        epoch, revision = self._session_epochs[session_id], self._session_revisions[session_id]
        def reset_current():
            return (self._session_epochs.get(session_id) == epoch
                and self._session_revisions.get(session_id) == revision
                and (self.canonical_runtime is None or session_id not in self.canonical_runtime.sessions))
        cleanup = await self._cancel_audio_completions(session_id, operation="reset")
        cleanup["sync_cleanup"] = sync_cleanup
        if self.bounded_s2s is not None:
            await self._cancel_audio_owner(self.bounded_s2s, session_id, operation="reset",
                                           ownership_guard=reset_current)
        if self.s2s_audio is not None:
            await self._cancel_audio_owner(self.s2s_audio, session_id, operation="reset",
                                           ownership_guard=reset_current)
        self._drop_dialogue_context(session_id)
        if self.canonical_runtime is not None:
            self._canonical_profiles.pop(session_id, None)
            self._canonical_schedule_refs.pop(session_id, None)
        # Reset is an application-level boundary, not only a repository
        # operation. Keep fake, PTY and physical LED implementations aligned
        # even when reset is invoked without the Stand wrapper.
        self._last_audio_ack_at.pop(session_id, None)
        self.sessions.delete(session_id)
        # Reset is also an observability boundary: do not leave the previous
        # dialogue node visible in health/panel snapshots after a successful
        # installation reset.
        self.last_canonical_state = {
            "session_id": session_id,
            "mode": "idle",
            "handset": "down",
            "expected_inputs": ["handset_up"],
        }
        self.last_canonical_event = {}
        self.last_canonical_effects = []
        return {"session_id":session_id,"state":"RESET","reset":True,"cleanup":cleanup}

    def receive(self, event: Event, transient_text: str | None = None, *, trigger_readiness_wave: bool = True) -> dict[str, Any]:
        raise RuntimeError("canonical runtime accepts events through receive_async")

    def _end(self, session, reason, sequence, emit=True):
        if session.state == Lifecycle.ENDED:
            return []
        session.state = Lifecycle.ENDED
        session.termination_reason = reason
        session.cancellation_token += 1
        self.audio.cancel(session.cancellation_token)
        # Session termination is also a device-state transition. Do not use
        # the legacy pattern projection here: clear canonical 19-element
        # lighting directly.
        clear_all = getattr(self.led, "clear_all", None)
        if callable(clear_all):
            clear_all()
        self.publisher.publish(Event("SessionEnded", session.session_id, sequence, self.now(), "application", {"reason": reason}, session.correlation_id))
        return [{"type": "lighting", "elements": list(LIGHTING_ELEMENT_IDS), "state": 0}, {"action": "session_ended", "reason": reason}]

    def _reconcile_canonical_lighting(self, effects: list[dict]) -> None:
        """Restore the canonical effect after the transient readiness wave.

        The wave is a physical presentation layer and intentionally ends with
        its last group lit. The device snapshot must nevertheless represent
        the canonical state produced by the state machine, otherwise the UI
        and the next input observe a stale all-on projection.
        """
        clear_all = getattr(self.led, "clear_all", None)
        if not callable(clear_all):
            return
        clear_all()
        for effect in effects:
            kind = effect.get("type")
            if kind == "lighting":
                clear_all()
                for element_id in effect.get("elements", ()):
                    self.led.set_element(int(element_id), int(effect.get("state", 0)))
            elif kind == "lighting_preset":
                clear_all()
                preset = str(effect.get("preset", ""))
                commands = LED_PRESETS.get(preset, ())
                if preset == "GAME_OUTPUT":
                    self.led.set_elements(game_light_frame(effect.get("buttons", ()), effect.get("display", "digits")))
                    continue
                if preset == "TARGET":
                    commands = tuple(
                        (element_id, 1)
                        for element_id in BUTTON_ELEMENTS.get(int(effect.get("target_button", 0)), ())
                    )
                for element_id, state in commands:
                    self.led.set_element(element_id, state)



    @staticmethod
    def _result(session, outputs, reason): return {"session_id":session.session_id, "state":session.state.value, "node":session.current_node, "reason":reason, "outputs":outputs, "correlation_id":session.correlation_id}
