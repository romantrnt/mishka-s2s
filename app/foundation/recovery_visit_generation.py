"""Owner-loop evidence for the existing native prior-visit protection guard.

The native observer binds the authenticated process owner and host boot. This
counter belongs only to that application instance; it is not a state version,
visitor id, or cross-process migration credential. Reading it never starts or
settles a visit.
"""
from dataclasses import dataclass


def protected(state):
    return state is not None and bool(state.interaction_open or state.handset != "down"
        or state.safety_severity != "none" or state.support_alert_kind or state.non_critical_alert_kind)


def protected_owners(states):
    return {sid for sid, state in states.items() if protected(state)}


@dataclass(frozen=True, eq=False)
class _TerminalCandidate:
    generation: int
    session_id: str


class RecoveryVisitGeneration:
    def __init__(self):
        self.generation = 0
        self.owner = None
        self.pending = None
        self.terminal = None
        self.fenced = False

    def committed(self, states, sid, before, *, accepted, terminal_authorized):
        """Called on the actual owner loop after canonical authorization.

        Only an admitted transition can mint a generation. Repeated state
        changes, duplicate/stale deliveries and same-owner safety upgrades
        cannot allocate another marker. A different owner while unsettled
        is ambiguous, not authority to borrow the previous completion.
        """
        if self.fenced:
            return None
        owners = protected_owners(states)
        if owners:
            if self.pending is not None:
                # A protected successor before terminal completion cannot
                # inherit that pending receipt. An unrelated stale callback
                # with no committed state change must not manufacture a visit.
                self.fenced = True
            elif self.owner is not None:
                if (owners != {self.owner} or (sid == self.owner and accepted and not protected(before))):
                    # No new visit can inherit an unproved earlier terminal,
                    # including a new visit reusing the same session id.
                    self.fenced = True
            elif owners != {sid} or not accepted or protected(before):
                self.fenced = True
            else:
                self.generation += 1
                self.owner = sid
                self.terminal = None
            return None
        if (self.owner is not None and self.owner == sid and self.pending is None
                and accepted and terminal_authorized):
            # A real terminal boundary can settle a retained same-session
            # stop, even if an earlier fault made its canonical level idle.
            self.pending = _TerminalCandidate(self.generation, sid)
            return self.pending
        return None

    def completed(self, candidate, states, *, terminal_verified):
        """Consume only the exact pending accepted terminal and its real cleanup.

        A failed/uncertain terminal remains protected. A late completion cannot
        settle another visit, even one reusing the same canonical session id.
        """
        if (self.fenced or candidate is None or candidate is not self.pending
                or self.owner != candidate.session_id or self.generation != candidate.generation):
            return False
        self.pending = None
        if not terminal_verified or protected_owners(states):
            self.fenced = True
            return False
        self.terminal = candidate
        self.owner = None
        return True

    def readback(self, states):
        owners = protected_owners(states)
        exact = not self.fenced and self.pending is None and (
            (self.owner is not None and owners == {self.owner}) or
            (self.owner is None and not owners and (self.generation == 0 or
                self.terminal is not None and self.terminal.generation == self.generation)))
        return self.generation, exact


def completed_cleanup(reset_cleanup, sync_results, effects, *, exhibition_reset):
    """No fabricated terminal from a cancelled, stale or failed cleanup."""
    if any(x.get('status') != 'completed' for x in sync_results.values()):
        return False
    for effect in effects:
        if effect.get('type') == 'cleanup_failed':
            return False
        for key in ('cleanup', 'sync_cleanup', 'audio_cleanup', 's2s_cleanup', 's2s_audio_cleanup'):
            report = effect.get(key)
            if isinstance(report, dict) and report.get('status') not in ('completed', 'not_owned'):
                return False
    if not exhibition_reset:
        return True
    if not isinstance(reset_cleanup, dict) or reset_cleanup.get('cleanup_stale'):
        return False
    completion = reset_cleanup.get('audio_completion_cleanup', {})
    return (completion.get('cleanup_completed') is True
        and all(completion.get(k) == 0 for k in ('failed', 'timed_out', 'remaining'))
        and reset_cleanup.get('audio_owner_cleanup', {}).get('status') == 'completed')
