"""Private, utterance-scoped authority for stopping an owned audio reply."""
from __future__ import annotations


def speech_phase(app, session_id):
    state = app.canonical_runtime.sessions.get(session_id)
    if state is None:
        return None
    engine = getattr(state, "game_engine_state", None)
    common = (id(state), state.mode, state.handset, state.audio_open,
              state.interaction_idle, state.safety_severity,
              state.active_audio_id, state.playback_lease)
    if state.mode == "game_active":
        return common + (state.active_game_id, state.game_audio_stage,
                         getattr(engine, "run_id", None), getattr(engine, "round_generation", None),
                         getattr(engine, "seven_exit_phase", None))
    if state.mode == "story_paused":
        # The exact pause ACK can add a checkpoint without replacing the
        # child's utterance. Resume/navigation still replaces this phase.
        return common + (state.active_story_id, getattr(state, "_navigation_epoch", 0))
    return common + (state.state_version, state.support_question_kind)


class SpeechInterruption:
    """Never serialized or accepted from an event source/payload."""
    def __init__(self, app, session_id, ingress, guard):
        self.app, self.session_id, self.ingress, self.guard = app, session_id, ingress, guard
        self.state = app.canonical_runtime.sessions.get(session_id)
        self.record = app.sessions.get(session_id)
        self.epoch = app._session_epochs.get(session_id, 0)
        self.profile = app._profile_context_generations.get(session_id, 0)
        self.origin = speech_phase(app, session_id)
        self.successor = None

    def lifecycle_current(self):
        guard = getattr(self.guard, "lifecycle_current", self.guard)
        return (guard is not None and guard()
                and self.app.sessions.get(self.session_id) is self.record
                and self.app.canonical_runtime.sessions.get(self.session_id) is self.state
                and self.app._session_epochs.get(self.session_id, 0) == self.epoch
                and self.app._profile_context_generations.get(self.session_id, 0) == self.profile
                and getattr(self.app.s2s_audio, "ingress", {}).get(self.session_id) is self.ingress
                and self.state.handset == "up" and self.state.audio_open
                and not self.state.interaction_idle and self.state.safety_severity == "none")

    def admitted(self):
        return (self.successor is None and self.lifecycle_current() and self.guard()
                and speech_phase(self.app, self.session_id) == self.origin)

    def commit(self):
        self.successor = speech_phase(self.app, self.session_id)
        accept = getattr(self.guard, "accept_interruption", None)
        if callable(accept):
            accept(self)

    def current(self):
        if self.successor is None or not self.lifecycle_current():
            return False
        phase = speech_phase(self.app, self.session_id)
        if self.successor[1] == "story_paused":
            return (phase[6:8] in (self.successor[6:8], (None, None))
                    and phase[:6] + phase[8:] == self.successor[:6] + self.successor[8:])
        return phase == self.successor


def retired_audio_scope(original, observed):
    """The same generation may lose a retired queue/task, never gain one."""
    return bool(original is not None and observed[2] == original[2]
                and all(new is None or new is old
                        for old, new in zip(original[:2], observed[:2])))
