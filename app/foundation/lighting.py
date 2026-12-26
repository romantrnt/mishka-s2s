"""Canonical lighting contract: element id + binary state + transition."""

from __future__ import annotations

import asyncio
from collections import deque
import inspect
import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
import time
from dataclasses import dataclass, field
from typing import Mapping, Protocol, Sequence


LIGHTING_ELEMENT_IDS: tuple[int, ...] = tuple(range(18))

# Physical channel names are flat: 18 LED channels, IDs 0..17.
BUTTON_FILL_ELEMENTS: Mapping[int, int] = {
    1: 14, 2: 13, 3: 10, 4: 9, 5: 6, 6: 3, 7: 1,
}
BUTTON_DIGIT_ELEMENTS: Mapping[int, tuple[int, int]] = {
    1: (14, 15), 2: (13, 12), 3: (10, 11), 4: (9, 8),
    5: (6, 7), 6: (3, 2), 7: (1, 0),
}
PICTOGRAM_ELEMENTS: Mapping[int, int] = {6: 4, 7: 17}
COMPENSATION_ELEMENTS: Mapping[int, int] = {6: 5, 7: 16}

BUTTON_OUTPUT_ELEMENTS: Mapping[int, tuple[int, ...]] = {
    button_id: BUTTON_DIGIT_ELEMENTS[button_id]
    + ((PICTOGRAM_ELEMENTS[button_id],) if button_id in PICTOGRAM_ELEMENTS else ())
    for button_id in BUTTON_FILL_ELEMENTS
}
BUTTON_WAVE_ELEMENTS: Mapping[int, tuple[int, ...]] = {
    button_id: BUTTON_OUTPUT_ELEMENTS[button_id]
    + ((COMPENSATION_ELEMENTS[button_id],) if button_id in COMPENSATION_ELEMENTS else ())
    for button_id in BUTTON_FILL_ELEMENTS
}

ELEMENT_TO_BUTTON: Mapping[int, int] = {
    element_id: button_id
    for button_id, element_ids in BUTTON_OUTPUT_ELEMENTS.items()
    for element_id in element_ids
}
ELEMENT_TO_BUTTON = {
    **ELEMENT_TO_BUTTON,
    **{element_id: button_id for button_id, element_id in COMPENSATION_ELEMENTS.items()},
}

READINESS_WAVE_GROUPS: tuple[tuple[int, ...], ...] = (
    BUTTON_WAVE_ELEMENTS[1], BUTTON_WAVE_ELEMENTS[2], BUTTON_WAVE_ELEMENTS[3],
    BUTTON_WAVE_ELEMENTS[4], BUTTON_WAVE_ELEMENTS[5], BUTTON_WAVE_ELEMENTS[6],
    BUTTON_WAVE_ELEMENTS[7],
)
READINESS_WAVE_DURATION_MS = 1200

EXHIBITION_FILL_ELEMENTS: tuple[int, ...] = tuple(BUTTON_FILL_ELEMENTS[b] for b in range(1, 8))
INDICATOR_ELEMENTS: frozenset[int] = frozenset(
    {pair[1] for pair in BUTTON_DIGIT_ELEMENTS.values()} | set(PICTOGRAM_ELEMENTS.values())
)


def _element_id(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("element_id must be an integer")
    if value not in LIGHTING_ELEMENT_IDS:
        raise ValueError(f"unknown lighting element {value}")
    return value


def _state(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in (0, 1):
        raise ValueError("lighting state must be 0 or 1")
    return value


def _transition(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("transition_ms must be a non-negative integer")
    return value


@dataclass(frozen=True)
class LightingCommand:
    element_id: int
    state: int
    transition_ms: int = 0
    follow_fill: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "element_id", _element_id(self.element_id))
        object.__setattr__(self, "state", _state(self.state))
        object.__setattr__(self, "transition_ms", _transition(self.transition_ms))
        if type(self.follow_fill) is not bool:
            raise ValueError("follow_fill must be boolean")

    def to_wire(self) -> bytes:
        return f"{self.element_id},{self.state},{self.transition_ms}\n".encode("ascii")

    def as_dict(self) -> dict[str, int]:
        return {"element_id": self.element_id, "state": self.state, "transition_ms": self.transition_ms}


@dataclass
class LightingState:
    elements: dict[int, int] = field(default_factory=lambda: {
        element_id: 0 for element_id in LIGHTING_ELEMENT_IDS
    })

    def __post_init__(self) -> None:
        values = dict(self.elements)
        unknown = set(values) - set(LIGHTING_ELEMENT_IDS)
        missing = set(LIGHTING_ELEMENT_IDS) - set(values)
        if unknown:
            raise ValueError(f"unknown lighting elements: {sorted(unknown)}")
        if missing:
            raise ValueError(f"missing lighting elements: {sorted(missing)}")
        self.elements = {element_id: _state(values[element_id]) for element_id in LIGHTING_ELEMENT_IDS}

    @classmethod
    def from_mapping(cls, values: Mapping[int | str, int]) -> "LightingState":
        normalized: dict[int, int] = {}
        for raw_id, state in values.items():
            if isinstance(raw_id, bool):
                raise ValueError("lighting element ids must be integers")
            try:
                element_id = int(raw_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("lighting element ids must be integers") from exc
            if not isinstance(raw_id, int) and str(raw_id) != str(element_id):
                raise ValueError("lighting element ids must be integers")
            normalized[element_id] = state
        return cls(normalized)

    def apply(self, command: LightingCommand) -> None:
        if not isinstance(command, LightingCommand):
            raise TypeError("expected LightingCommand")
        self.elements[command.element_id] = command.state

    def snapshot(self) -> dict[str, int]:
        return {str(element_id): self.elements[element_id] for element_id in LIGHTING_ELEMENT_IDS}


class LightingOutput(Protocol):
    def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None: ...
    def set_elements(self, commands: Sequence[LightingCommand]) -> None: ...
    def clear_all(self, transition_ms: int = 0) -> None: ...


class FakeLightingOutput:
    def __init__(self) -> None:
        self.state = LightingState()
        self.commands: list[LightingCommand] = []
        self.batches: list[tuple[LightingCommand, ...]] = []
        self._desired_commands = {i: LightingCommand(i, 0) for i in LIGHTING_ELEMENT_IDS}

    def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None:
        self.set_elements((LightingCommand(element_id, state, transition_ms),))

    def set_elements(self, commands: Sequence[LightingCommand]) -> None:
        validated = tuple(command if isinstance(command, LightingCommand) else LightingCommand(**command) for command in commands)
        for command in validated:
            self.state.apply(command)
            self._desired_commands[command.element_id] = command
        self.batches.append(validated)
        self.commands.extend(validated)

    def clear_all(self, transition_ms: int = 0) -> None:
        self.set_elements(tuple(LightingCommand(element_id, 0, transition_ms) for element_id in LIGHTING_ELEMENT_IDS))

    def snapshot(self) -> dict[str, int]:
        return self.state.snapshot()

    def desired_frame(self) -> tuple[LightingCommand, ...]:
        return tuple(self._desired_commands.values())


class LightingController:
    def __init__(self, output: LightingOutput):
        self.output = output

    def show_digit(self, button_id: int, state: int, transition_ms: int = 0) -> tuple[LightingCommand, ...]:
        """Compatibility helper: explicitly expand a button's fill and digit."""
        if button_id not in BUTTON_DIGIT_ELEMENTS:
            raise ValueError(f"unknown button {button_id}")
        commands = tuple(LightingCommand(element_id, state, transition_ms) for element_id in BUTTON_DIGIT_ELEMENTS[button_id])
        self.output.set_elements(commands)
        return commands

    def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> LightingCommand:
        """Set exactly one canonical element; never expand to a button."""
        command = LightingCommand(element_id, state, transition_ms)
        self.output.set_element(command.element_id, command.state, command.transition_ms)
        return command

    def set_elements(self, commands: Sequence[LightingCommand]) -> tuple[LightingCommand, ...]:
        """Apply exactly the explicitly supplied canonical elements."""
        validated = tuple(command if isinstance(command, LightingCommand) else LightingCommand(**command) for command in commands)
        self.output.set_elements(validated)
        return validated

    def show_button(self, button_id: int, state: int, transition_ms: int = 0) -> tuple[LightingCommand, ...]:
        """Compatibility helper: explicitly expand one whole physical button."""
        if button_id not in BUTTON_OUTPUT_ELEMENTS:
            raise ValueError(f"unknown button {button_id}")
        commands = tuple(LightingCommand(element_id, state, transition_ms) for element_id in BUTTON_OUTPUT_ELEMENTS[button_id])
        self.output.set_elements(commands)
        return commands

    def _readiness_wave_batches(self, total_duration_ms: int) -> tuple[tuple[LightingCommand, ...], ...]:
        total_duration_ms = _transition(total_duration_ms)
        if total_duration_ms <= 0:
            raise ValueError("readiness wave duration must be positive")
        base, remainder = divmod(total_duration_ms, len(READINESS_WAVE_GROUPS))
        return tuple(
            tuple(
                LightingCommand(element_id, 1, base + (1 if index < remainder else 0))
                for element_id in group
            )
            for index, group in enumerate(READINESS_WAVE_GROUPS)
        )

    def readiness_wave(self, total_duration_ms: int = READINESS_WAVE_DURATION_MS) -> tuple[LightingCommand, ...]:
        emitted: list[LightingCommand] = []
        for commands in self._readiness_wave_batches(total_duration_ms):
            self.output.set_elements(commands)
            emitted.extend(commands)
        return tuple(emitted)

    async def readiness_wave_async(self, total_duration_ms: int = READINESS_WAVE_DURATION_MS, *, stage_hook=None, cancelled=None) -> tuple[LightingCommand, ...]:
        batches = self._readiness_wave_batches(total_duration_ms)
        emitted: list[LightingCommand] = []
        for index, commands in enumerate(batches):
            if callable(cancelled) and cancelled():
                break
            self.output.set_elements(commands)
            emitted.extend(commands)
            if stage_hook is not None:
                result = stage_hook(index, commands)
                if inspect.isawaitable(result):
                    await result
            if index + 1 < len(batches):
                await asyncio.sleep(commands[0].transition_ms / 1000)
        return tuple(emitted)

    def clear_all(self, transition_ms: int = 0) -> None:
        self.output.clear_all(transition_ms)


def show_digit(output: LightingOutput, button_id: int, state: int, transition_ms: int = 0) -> tuple[LightingCommand, ...]:
    return LightingController(output).show_digit(button_id, state, transition_ms)


EXHIBITION_BREATHING_MIN_PERCENT = 30
EXHIBITION_BREATHING_MAX_PERCENT = 80
EXHIBITION_BREATHING_PERIOD_MS = 2000
EXHIBITION_BREATHING_TICK_MS = 100
EXHIBITION_BREATHING_PHASE_MS = 1000
EXHIBITION_PWM_PERIOD_MS = 1000
EXHIBITION_PWM_SLOTS = 10
EXHIBITION_WAVE_STAGE_MS = 120
EXHIBITION_WAVE_GROUPS: tuple[tuple[int, ...], ...] = READINESS_WAVE_GROUPS
# Age prompt: only the seven digit LEDs remain lit; fill, pictogram, and compensation channels stay dark.
EXHIBITION_DIGIT_WAVE_GROUPS: tuple[tuple[int, ...], ...] = tuple((BUTTON_DIGIT_ELEMENTS[button_id][1],) for button_id in range(1, 8))
# Menu wave: all user-facing channels only. Compensation channels 5 and 16
# are intentionally excluded; they only fill the large pictogram footprint
# while a single button is lit and must not be part of the final menu state.
EXHIBITION_MENU_WAVE_GROUPS: tuple[tuple[int, ...], ...] = tuple(
    BUTTON_OUTPUT_ELEMENTS[button_id] for button_id in range(1, 8)
)


def quantize_brightness_percent(value: float, *, slots: int = EXHIBITION_PWM_SLOTS) -> tuple[float, int]:
    """Convert logical brightness to binary duty-cycle evidence."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("brightness must be numeric")
    if not 0.0 <= float(value) <= 100.0:
        raise ValueError("brightness must be within 0..100 percent")
    if isinstance(slots, bool) or not isinstance(slots, int) or slots <= 0:
        raise ValueError("brightness slots must be a positive integer")
    on_slots = max(0, min(slots, int(round(float(value) / 100.0 * slots))))
    return (round(on_slots * 100.0 / slots, 6), on_slots)


def _triangular_brightness(elapsed_ms: float) -> float:
    period = float(EXHIBITION_BREATHING_PERIOD_MS)
    phase = (max(0.0, float(elapsed_ms)) % period) / period
    triangle = phase * 2.0 if phase <= 0.5 else (1.0 - phase) * 2.0
    return EXHIBITION_BREATHING_MIN_PERCENT + (EXHIBITION_BREATHING_MAX_PERCENT - EXHIBITION_BREATHING_MIN_PERCENT) * triangle


def uses_dark_standby() -> bool:
    return os.getenv("MISHKA_VENUE_CONTEXT", "clinical").strip().lower() == "clinical"


class ExhibitionLightingEngine:
    """Single owner for exhibition breathing, wave and effect generations."""

    def __init__(
        self,
        output: LightingOutput,
        *,
        monotonic_now=time.monotonic,
        background_scheduler: bool = True,
        frame_hook=None,
    ) -> None:
        self.output = output
        self.monotonic_now = monotonic_now
        self.frame_hook = frame_hook
        self._dark_standby = uses_dark_standby()
        # Production uses a cancellable wakeup poll. Canonical effect timing
        # never comes from the sleep duration: advance() reads monotonic_now.
        # Deterministic simulator runs disable this poll and call advance()
        # directly from the fake clock owner.
        self.background_scheduler = bool(background_scheduler)
        self.generation = 0
        self.effect = "idle"
        self.started_at_monotonic: float | None = None
        self.last_emit_key: tuple | None = None
        self._pair_overrides: dict[int, int] = {}
        self._pair_held_digit: int | None = None
        self.wave_stage = -1
        self.frame_count = 0
        self.last_frame: dict[str, object] | None = None
        self.last_error: dict[str, object] | None = None
        self._task: asyncio.Task[object] | None = None
        self._pwm_phase_origin: float | None = None
        self._breathing_elements: frozenset[int] = frozenset(LIGHTING_ELEMENT_IDS)
        self._breathing_gate = None
        self._breathing_rise_until = None
        self._breathing_base_elements: frozenset[int] = frozenset()
        self._breathing_phase_ms = EXHIBITION_BREATHING_PHASE_MS
        self.breathing_phase = "breathing"
        self._breathing_follow_fill = True
        self._wave_groups: tuple[tuple[int, ...], ...] = EXHIBITION_WAVE_GROUPS
        self._follow_up_groups: tuple[tuple[int, ...], ...] | None = None
        self._wave_base_elements: frozenset[int] = frozenset()
        self._wave_loop = False
        self._wave_stage_ms = EXHIBITION_WAVE_STAGE_MS
        self._wave_fade_ms: int | None = None
        self._wave_base_transition_ms: int | None = None
        self.wave_phase = "idle"
        self._wave_hold_on_complete = True
        self._wave_follow_fill = True
        self._wave_final_commands: tuple[LightingCommand, ...] | None = None
        self._wave_final_breathing: tuple | None = None
        self._profile_ready = False
        self._profile_stage_at: float | None = None
        self._pickup_frames: tuple[tuple[int, ...], ...] = ()
        self._pickup_at = 0.0
        self._pickup_stage = -1
        self._pickup_target: dict[int, LightingCommand] = {}
        self._pickup_preserve = False

    @property
    def task_active(self) -> bool:
        return self._task is not None and not self._task.done()

    def _cancel_task(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _schedule(self, generation: int) -> None:
        if not self.background_scheduler:
            return
        if self.task_active:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = asyncio.create_task(self._run(generation), name=f"mishka-led-effect-{generation}")

    async def _run(self, generation: int) -> None:
        try:
            while generation == self.generation and (self.effect in {"breathing", "wave"} or self.pickup_active):
                self.advance()
                # Non-authoritative production wakeup only. The injected
                # monotonic clock remains the sole effect-time source.
                wakeup_s = EXHIBITION_BREATHING_TICK_MS / 1000.0
                if self.effect == "wave" and self.started_at_monotonic is not None and self._wave_stage_ms > 0:
                    next_stage = max(0, self.wave_stage + 1)
                    remaining = self.started_at_monotonic + next_stage * (self._wave_stage_ms / 1000.0) - self.monotonic_now()
                    wakeup_s = min(wakeup_s, max(0.001, remaining))
                if self.pickup_active:
                    remaining = self._pickup_at + (self._pickup_stage + 1) * .12 - self.monotonic_now()
                    wakeup_s = min(wakeup_s, max(.001, remaining))
                if self._profile_ready and self._profile_stage_at is not None:
                    # Wake at the owned stage boundary rather than rounding
                    # every 120 ms dwell up to two 100 ms polling intervals.
                    remaining = self._profile_stage_at + self._wave_stage_ms / 1000.0 - self.monotonic_now()
                    wakeup_s = min(wakeup_s, max(0.001, remaining))
                await asyncio.sleep(wakeup_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A physical serial failure must not become an unhandled asyncio
            # task exception. Keep the effect state visible in diagnostics;
            # the next canonical effect/reset can reconnect the adapter.
            self.last_error = {
                "exception_type": type(exc).__name__,
                "detail": str(exc)[:200],
                "generation": generation,
            }
            self.last_frame = {
                "effect": self.effect,
                "error": "lighting_output_failed",
                "error_detail": str(exc)[:200],
            }
            self._notify_frame(dict(self.last_frame))
        finally:
            if self._task is asyncio.current_task():
                self._task = None

    @staticmethod
    def _consume_frame_hook_task(task: asyncio.Task[object]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except Exception:
            pass

    def _notify_frame(self, frame: dict[str, object]) -> None:
        hook = self.frame_hook
        if not callable(hook):
            return
        try:
            result = hook(dict(frame))
        except Exception:
            return
        if not inspect.isawaitable(result):
            return
        try:
            task = asyncio.create_task(result)
        except RuntimeError:
            close = getattr(result, "close", None)
            if callable(close):
                close()
            return
        task.add_done_callback(self._consume_frame_hook_task)

    @property
    def pickup_active(self) -> bool:
        return bool(self._pickup_frames)

    def start_pickup(self, *, now: float, button=None, home=False, keep_controls=False):
        """Visual pickup transition wave landing directly on the new mode's lighting.

        Do not sleep or replay a scene to restore it. All subsequent writers
        update the live destination during the sweep. A game keeps its actual
        targets; only the handset pictogram pulses over those targets.
        """
        saved_breathing = None
        last_frame = {}
        replacing_pickup = self.pickup_active
        if keep_controls:
            # Keep the complete current target, including the independent
            # indicator policy and its fade. Recreating it from binary state
            # made fill_color indicators disappear and reset active fades.
            desired_frame = getattr(self.output, "desired_frame", None)
            if replacing_pickup:
                # A second pickup request must not capture the first pickup's
                # temporary white bear as its permanent destination.
                last_frame = dict(self._pickup_target)
                saved_breathing = getattr(self, "_pickup_saved_breathing", None)
            elif self.effect == "wave" and self._wave_final_commands:
                # A success or paint ripple has a different terminal frame
                # from its travelling decoration. Preserve that actual target.
                last_frame = {c.element_id: c for c in self._wave_final_commands}
                if self._wave_final_breathing is not None:
                    elems, phase, duration, *options = self._wave_final_breathing
                    follow = options[0] if options else True
                    base = options[1] if len(options) > 1 else ()
                    saved_breathing = (elems, base, phase, duration, follow, now)
            elif callable(desired_frame):
                last_frame = {c.element_id: c for c in desired_frame()}
            else:
                last = self.output.snapshot()
                last_frame = {e: LightingCommand(e, int(last[str(e)]), 140, follow_fill=False)
                              for e in LIGHTING_ELEMENT_IDS}
            if self.effect == "breathing" and self._breathing_elements:
                saved_breathing = (
                    self._breathing_elements,
                    self._breathing_base_elements,
                    self.breathing_phase,
                    self._breathing_phase_ms,
                    self._breathing_follow_fill,
                    self.started_at_monotonic,
                )
        self.cancel_effects(clear=False)
        if replacing_pickup:
            invalidate = getattr(self.output, "invalidate_pending", None)
            if callable(invalidate):
                invalidate()
        self._pickup_at = now
        self._pickup_stage = -1
        self._pickup_preserve = keep_controls
        self._pickup_saved_breathing = saved_breathing
        self._pickup_frames = ((PICTOGRAM_ELEMENTS[6],), (), (PICTOGRAM_ELEMENTS[6],)) if keep_controls else (
            (14, 13), (10, 9), (6, 3, 4, 5) + ((1, 16) if home else ()))
        if keep_controls:
            fallback = ()
        else:
            anchor = (BUTTON_FILL_ELEMENTS[button] if button in range(1, 7) else PICTOGRAM_ELEMENTS[6])
            fallback = (anchor,)
        self._pickup_target = {e: last_frame.get(e, LightingCommand(e, int(e in fallback),
                                                   140, follow_fill=False)) for e in LIGHTING_ELEMENT_IDS}
        self._advance_pickup(now)
        self._schedule(self.generation)
        return self.snapshot()

    def end_pickup(self, *, restore=True):
        if not self.pickup_active:
            return
        self._pickup_frames = ()
        target, self._pickup_target = self._pickup_target, {}
        saved_breathing = getattr(self, "_pickup_saved_breathing", None)
        self._pickup_saved_breathing = None
        if restore:
            if saved_breathing is not None:
                elems, base, phase, phase_ms, follow_fill, phase_origin = saved_breathing
                self.start_breathing(
                    now=self.monotonic_now(),
                    elements=elems,
                    base_elements=base,
                    phase=phase,
                    phase_duration_ms=phase_ms,
                    follow_fill=follow_fill,
                    _phase_origin=phase_origin,
                )
            else:
                self.output.set_elements(tuple(target.values()))
            self._notify_frame({"effect": "handset_join_finished"})

    def _advance_pickup(self, now):
        stage = int(((now - self._pickup_at) * 1000 + 1e-6) // 120)
        if stage >= len(self._pickup_frames):
            self.end_pickup()
        elif stage > self._pickup_stage:
            self._pickup_stage = stage
            self._show_pickup()

    def _show_pickup(self):
        overlay = self._pickup_frames[self._pickup_stage]
        self.output.set_elements(tuple(
            c if self._pickup_preserve and c.element_id not in overlay else
            LightingCommand(c.element_id, int(c.element_id in overlay), 60, follow_fill=False)
            for c in self._pickup_target.values()))
        self._notify_frame({"effect": "handset_join", "stage": self._pickup_stage})

    def set_targets(self, commands, *, from_effect: bool = False):
        if not self.pickup_active:
            self.output.set_elements(commands)
            return
        if not from_effect:
            commands = tuple(commands)
            if commands:
                # A direct command is also a destination change during pickup.
                self._pickup_saved_breathing = None
        self._pickup_target.update((c.element_id, c) for c in commands)
        if self._pickup_preserve:
            self._show_pickup()

    def _emit(self, commands: tuple[LightingCommand, ...], frame: dict[str, object]) -> dict[str, object]:
        self.set_targets(commands, from_effect=True)
        self.frame_count += 1
        if frame.get("phase") != "press_together":
            self._pair_held_digit, self._pair_overrides = None, {}
        self.last_frame = {**frame, "frame_index": self.frame_count, "commands": len(commands)}
        result = dict(self.last_frame)
        self._notify_frame(result)
        return result

    def _all_binary_commands(self, state: int, transition_ms: int = 0) -> tuple[LightingCommand, ...]:
        return tuple(LightingCommand(element_id, state, transition_ms) for element_id in LIGHTING_ELEMENT_IDS)

    def _pair_transitions(self, key: tuple) -> tuple[int | None, dict[int, int]]:
        """Keep the breathing clock, but separate hand-off and contact from a pulse."""
        if self.breathing_phase != "press_together":
            return None, {}
        steady, pulse = self._breathing_base_elements, self._breathing_elements
        pair = steady | pulse
        if (len(pair) != 2 or not pulse or not steady.isdisjoint(pulse)
                or not pair.issubset(BUTTON_FILL_ELEMENTS.values())):
            return None, {}
        channels = {e for fill in pair for e in BUTTON_DIGIT_ELEMENTS[ELEMENT_TO_BUTTON[fill]]}
        # Old chooser lights and the win wave must not linger for a full breath.
        overrides = {e: 60 for e in LIGHTING_ELEMENT_IDS if e not in channels}
        if steady:
            # During a rise the fill is already targeted on. Give short taps
            # a visible edge even when identical wire targets are coalesced.
            fill = next(iter(steady))
            digit = BUTTON_DIGIT_ELEMENTS[ELEMENT_TO_BUTTON[fill]][1]
            overrides.update({fill: 40, digit: 40})
            return digit, overrides
        # The simulator and transport recovery may re-emit the very same
        # target. Do not retime a 120 ms arrival to a full second mid-rise.
        if self.last_emit_key == key:
            return None, self._pair_overrides
        if self.last_emit_key is None:
            previous = self._pair_held_digit
            if previous in channels:
                overrides[previous] = 40  # Release into the existing pulse.
            else:
                overrides.update({e: 120 for e in channels})
        return None, overrides

    def _binary_commands(
        self, elements: frozenset[int], base_elements: frozenset[int], state: int, transition_ms: int,
        *, follow_fill: bool = True, held_digit: int | None = None, overrides: Mapping[int, int] | None = None,
        entry: bool = False,
    ) -> tuple[LightingCommand, ...]:
        active = base_elements if state == 0 else elements | base_elements
        if held_digit is not None:
            active = active | {held_digit}

        previous = {}
        if entry and self.breathing_phase == "handset_required":
            snapshot = getattr(self.output, "snapshot", None)
            if callable(snapshot):
                observed = snapshot()
                if isinstance(observed, Mapping):
                    previous = observed
            # LightingOutput only guarantees writes; without an observed
            # previous frame preserve the original steady fallback, do not
            # invent a lit channel or require a new adapter capability.
        previous_follow = {}
        desired_frame = getattr(self.output, "desired_frame", None)
        if previous and callable(desired_frame):
            previous_follow = {c.element_id: c.follow_fill for c in desired_frame()}

        def duration(element_id: int) -> int:
            if overrides and element_id in overrides:
                return overrides[element_id]
            if self.breathing_phase == "handset_required" and element_id not in elements:
                # At the chooser-to-invitation seam only, fade away the old
                # valid controls instead of instant blanking. The existing
                # optional-channel gate still removes unavailable controls
                # immediately at later phase boundaries.
                # A wire-colour indicator is logically zero but may have
                # followed a lit fill. Fade that same derived output too.
                followed = (element_id in INDICATOR_ELEMENTS and previous_follow.get(element_id, False)
                            and previous.get(str(BUTTON_FILL_ELEMENTS[ELEMENT_TO_BUTTON[element_id]]), 0))
                if previous and (previous.get(str(element_id), 0) or element_id in active or followed):
                    return 180
                return 0
            return transition_ms

        return tuple(
            LightingCommand(
                element_id,
                1 if element_id in active else 0,
                duration(element_id),
                follow_fill=(follow_fill or element_id in active or element_id not in INDICATOR_ELEMENTS),
            )
            for element_id in LIGHTING_ELEMENT_IDS
        )

    def _start_generation(self, effect: str, now: float) -> int:
        self._cancel_task()
        self._breathing_gate = None
        self._breathing_rise_until = None
        invalidate = getattr(self.output, "invalidate_pending", None)
        if callable(invalidate) and not self.pickup_active:
            invalidate()
        self.generation += 1
        self.effect = effect
        self.started_at_monotonic = float(now)
        self._pwm_phase_origin = float(now)
        self.last_emit_key = None
        self.wave_stage = -1
        self._wave_groups = EXHIBITION_WAVE_GROUPS
        self._follow_up_groups = None
        self.wave_phase = "idle"
        self._wave_hold_on_complete = True
        self._wave_final_commands = None
        self._wave_final_breathing = None
        self._wave_base_elements = frozenset()
        self._wave_loop = False
        self._wave_stage_ms = EXHIBITION_WAVE_STAGE_MS
        self._wave_fade_ms = None
        self._wave_base_transition_ms = None
        self._breathing_elements = frozenset(LIGHTING_ELEMENT_IDS)
        self._breathing_base_elements = frozenset()
        self._breathing_phase_ms = EXHIBITION_BREATHING_PHASE_MS
        self.breathing_phase = "breathing"
        self._profile_ready = False
        self._profile_stage_at = None
        if self.pickup_active:
            # The overlay may finish after a game has advanced or speech has
            # taken over. Restore the live destination, not the pre-lift pair.
            # Static destinations do not otherwise schedule their own ticks.
            self._pickup_saved_breathing = None
            self._schedule(self.generation)
        return self.generation

    def watch_breathing_element(self, element_id: int, available) -> None:
        """Recheck one optional channel on phase boundaries of this effect only."""
        if self.effect == "breathing":
            self._breathing_gate = (_element_id(element_id), available)

    def set_steady(
        self,
        *,
        now: float | None = None,
        elements: Sequence[int] = (),
        base_elements: Sequence[int] = (),
        phase: str = "output",
        transition_ms: int = 180,
        follow_fill: bool = False,
    ) -> dict[str, object]:
        """Hold a calm, non-breathing steady frame (e.g. while Mishka is speaking)."""
        now = self.monotonic_now() if now is None else float(now)
        phase = str(phase or "output")
        normalized_elements = frozenset(_element_id(int(eid)) for eid in elements)
        normalized_base = frozenset(_element_id(int(eid)) for eid in base_elements)
        active = normalized_elements | normalized_base
        follow_fill = bool(follow_fill)
        self._breathing_gate = None
        self._start_generation("steady", now)
        self._breathing_elements = normalized_elements
        self._breathing_base_elements = normalized_base
        self.breathing_phase = phase
        self._breathing_follow_fill = follow_fill
        commands = tuple(
            LightingCommand(
                element_id,
                1 if element_id in active else 0,
                max(0, int(transition_ms)),
                follow_fill=(follow_fill or element_id in active or element_id not in INDICATOR_ELEMENTS),
            )
            for element_id in LIGHTING_ELEMENT_IDS
        )
        self._emit(
            commands,
            {
                "effect": "steady",
                "phase": phase,
                "protocol": "binary_transition",
                "at_monotonic": now,
                "state": 1 if active else 0,
                "transition_ms": max(0, int(transition_ms)),
                "active_elements": sorted(active),
                "brightness_percent": 100 if active else 0,
            },
        )
        return self.snapshot()

    def start_breathing(
        self, *, now: float | None = None, elements: Sequence[int] | None = None,
        base_elements: Sequence[int] | None = None, phase: str = "breathing",
        preserve_current: bool = False,
        phase_duration_ms: int = EXHIBITION_BREATHING_PHASE_MS,
        follow_fill: bool = True, entry_rise_ms: int | None = None,
        _phase_origin: float | None = None,
        restart_phase: bool = False,
    ) -> dict[str, object]:
        if entry_rise_ms is not None and (type(entry_rise_ms) is not int or not 1 <= entry_rise_ms <= 500):
            raise ValueError("breathing entry rise must be an integer in [1, 500]")
        if type(phase_duration_ms) is not int or not 500 <= phase_duration_ms <= 3000:
            raise ValueError("breathing phase must be an integer in [500, 3000]")
        phase = str(phase or "breathing")
        if phase in {"handset_required", "profile_ready"}:
            phase_duration_ms = EXHIBITION_BREATHING_PHASE_MS
        now = self.monotonic_now() if now is None else float(now)
        normalized_elements = frozenset(_element_id(int(element_id)) for element_id in (elements or LIGHTING_ELEMENT_IDS))
        normalized_base = frozenset(_element_id(int(element_id)) for element_id in (base_elements or ()))
        follow_fill = bool(follow_fill)
        self._breathing_gate = None
        if self.effect == "breathing" and self.started_at_monotonic is not None:
            duration_changed = phase_duration_ms != self._breathing_phase_ms
            changed = (restart_phase or normalized_elements != self._breathing_elements
                       or normalized_base != self._breathing_base_elements
                       or duration_changed
                       or follow_fill != self._breathing_follow_fill
                       or phase != self.breathing_phase)
            if changed:
                new_pair = phase == "press_together" and self.breathing_phase != phase
                self._start_generation("breathing", now if restart_phase or duration_changed or new_pair else self.started_at_monotonic)
            self._breathing_elements = normalized_elements
            self._breathing_base_elements = normalized_base
            self._breathing_phase_ms = phase_duration_ms
            self.breathing_phase = phase
            self._breathing_follow_fill = follow_fill
            if changed:
                if entry_rise_ms is not None:
                    self._breathing_rise_until = now + entry_rise_ms / 1000
                self.advance(now, force=True)
            self._schedule(self.generation)
            return self.snapshot()
        generation = self._start_generation("breathing", now if _phase_origin is None else _phase_origin)
        self._breathing_elements = normalized_elements
        self._breathing_base_elements = normalized_base
        self._breathing_phase_ms = phase_duration_ms
        self.breathing_phase = phase
        self._breathing_follow_fill = follow_fill
        if entry_rise_ms is not None:
            self._breathing_rise_until = now + entry_rise_ms / 1000
        # advance(force=True) emits all 18 channels in one batch; avoid clear_all() first-frame flash.
        self.advance(now, force=True)
        self._schedule(generation)
        return self.snapshot()

    def start_wave(
        self,
        *,
        now: float | None = None,
        groups: Sequence[Sequence[int]] | None = None,
        follow_up_groups: Sequence[Sequence[int]] | None = None,
        hold_on_complete: bool = True,
        loop: bool = False,
        base_elements: Sequence[int] | None = None,
        stage_duration_ms: int | None = None,
        preserve_current: bool = False,
        follow_fill: bool = True,
        _phase: str = "primary",
        _final_commands: Sequence[LightingCommand] | None = None,
        _final_breathing: tuple | None = None,
        _fade_ms: int | None = None,
        _base_transition_ms: int | None = None,
    ) -> dict[str, object]:
        now = self.monotonic_now() if now is None else float(now)
        normalized = tuple(tuple(_element_id(int(element_id)) for element_id in group) for group in (groups or EXHIBITION_WAVE_GROUPS))
        if not normalized:
            raise ValueError("wave groups must not be empty")
        generation = self._start_generation("wave", now)
        self._wave_groups = normalized
        self._follow_up_groups = (
            tuple(tuple(_element_id(int(element_id)) for element_id in group) for group in follow_up_groups)
            if follow_up_groups is not None else None
        )
        self._wave_base_elements = frozenset(_element_id(int(element_id)) for element_id in (base_elements or ()))
        self._wave_loop = bool(loop)
        self._wave_stage_ms = max(20, int(stage_duration_ms or EXHIBITION_WAVE_STAGE_MS))
        self._wave_follow_fill = bool(follow_fill)
        self.wave_phase = _phase
        self._wave_hold_on_complete = bool(hold_on_complete)
        self._wave_final_commands = tuple(_final_commands) if _final_commands is not None else None
        self._wave_final_breathing = _final_breathing
        self._wave_fade_ms = _fade_ms
        self._wave_base_transition_ms = _base_transition_ms
        self.advance(now, force=True)
        self._schedule(generation)
        return self.snapshot()

    def start_quiet_back_landing(self, next_commands: Sequence[LightingCommand], *,
                                 now: float | None = None) -> dict[str, object]:
        """Reveal the final held fill without delaying the new menu's inputs.

        The seventh fill and its immediate replacement used to be queued in
        separate generations at the same clock instant; the former never
        reached the writer. Compose the real chooser and final fill into one
        owned frame, then hand off to the exact chooser after a single beat.
        No numeral for a non-choice and no stale timer from the old game.
        """
        final = tuple(next_commands)
        anchors = tuple(c.element_id for c in final if c.state)
        return self.start_wave(now=now, groups=(EXHIBITION_FILL_ELEMENTS,),
            base_elements=anchors, hold_on_complete=False, stage_duration_ms=180,
            follow_fill=False, _phase="quiet_back_landing", _final_commands=final,
            _fade_ms=140, _base_transition_ms=160)

    def start_game_ripple(self, origin_button: int, *, now: float | None = None,
                          stage_duration_ms: int = 140, next_commands: tuple[LightingCommand, ...] = ()) -> dict[str, object]:
        """A bounded two-front ripple in logical button order, never PWM."""
        if type(stage_duration_ms) is not int or not 80 <= stage_duration_ms <= 400:
            raise ValueError("ripple stage must be an integer in [80, 400]")
        if type(origin_button) is not int or origin_button not in BUTTON_FILL_ELEMENTS:
            raise ValueError("invalid ripple origin")
        rings = tuple(tuple(BUTTON_FILL_ELEMENTS[button] for button in range(1, 8)
                            if abs(button - origin_button) == distance)
                      for distance in range(max(origin_button - 1, 7 - origin_button) + 1))
        # The previous ring remains as a tail while the new front fades in.
        groups = tuple(tuple(dict.fromkeys(ring + (rings[index - 1] if index else ())))
                       for index, ring in enumerate(rings)) + (rings[-1], ())
        # Retain the child's drawing underneath the moving front. A new game,
        # standby or another press owns a new generation and cancels this return.
        painted = tuple(c.element_id for c in next_commands if c.state and c.element_id in EXHIBITION_FILL_ELEMENTS)
        return self.start_wave(now=now, groups=groups, hold_on_complete=False, base_elements=painted,
                        stage_duration_ms=stage_duration_ms, preserve_current=True, follow_fill=False,
                        _phase="game_ripple", _final_commands=tuple(next_commands) or None)

    def start_game_success_wave(
        self,
        origin_button: int | None = None,
        *,
        next_commands: tuple[LightingCommand, ...] = (),
        final_breathing_elements: Sequence[int] = (),
        final_breathing_base_elements: Sequence[int] = (),
        final_breathing_follow_fill: bool = True,
        final_breathing_phase: str = "press_together",
        now: float | None = None,
        stage_duration_ms: int = 80,
        final_breathing_phase_duration_ms: int = EXHIBITION_BREATHING_PHASE_MS,
        quiet_target_feedback: bool = False,
        quiet_sequence_feedback: bool = False,
    ) -> dict[str, object]:
        """Acknowledge the answer locally, then land on the next owned frame.

        In silent light games the reducer has already advanced. Show those
        exact colour targets immediately, acknowledging the past answer with
        its own white numeral rather than inventing neighbouring targets.
        An overlapping next target remains purely its actual colour.
        """
        if type(stage_duration_ms) is not int or not 40 <= stage_duration_ms <= 240:
            raise ValueError("success stage must be an integer in [40, 240]")
        if type(final_breathing_phase_duration_ms) is not int or not 500 <= final_breathing_phase_duration_ms <= 3000:
            raise ValueError("final breathing phase must be an integer in [500, 3000]")
        origin = int(origin_button) if origin_button in BUTTON_WAVE_ELEMENTS else 4
        local = (BUTTON_FILL_ELEMENTS[origin],)
        spread = tuple(BUTTON_FILL_ELEMENTS[button] for button in range(max(1, origin - 1), min(7, origin + 1) + 1))
        groups = (local, spread, spread, local)
        anchors = ()
        fade_ms = None
        if quiet_target_feedback and next_commands:
            anchors = tuple(c.element_id for c in next_commands if c.state)
            mark = () if local[0] in anchors else (BUTTON_DIGIT_ELEMENTS[origin][1],)
            if quiet_sequence_feedback and not anchors:
                # The last accepted memory input precedes a dark demonstration
                # lead: keep its own color AND its white numeral, like the
                # previous accepted input. Do not light invented neighbors.
                mark = (*local, *mark)
            groups = (mark, mark, mark, ())
            fade_ms = max(140, stage_duration_ms)
        elems = tuple(_element_id(int(eid)) for eid in final_breathing_elements)
        base = tuple(_element_id(int(eid)) for eid in final_breathing_base_elements)
        final_breathing = (
            (elems, str(final_breathing_phase or "breathing"), final_breathing_phase_duration_ms, bool(final_breathing_follow_fill), base)
            if elems else None
        )
        return self.start_wave(
            now=now, groups=groups, base_elements=anchors,
            hold_on_complete=False, stage_duration_ms=stage_duration_ms,
            preserve_current=True, follow_fill=False,
            _phase="game_success", _final_commands=tuple(next_commands) or None,
            _final_breathing=final_breathing, _fade_ms=fade_ms,
            _base_transition_ms=140 if quiet_target_feedback and next_commands else None,
        )

    def start_game_retry_blink(
        self,
        wrong_button: int | None = None,
        *,
        next_commands: tuple[LightingCommand, ...] = (),
        final_breathing_elements: Sequence[int] = (),
        final_breathing_phase: str = "press_together",
        now: float | None = None,
        stage_duration_ms: int = 90,
        final_breathing_phase_duration_ms: int = EXHIBITION_BREATHING_PHASE_MS,
        final_breathing_follow_fill: bool = True,
        quiet_target_feedback: bool = False,
    ) -> dict[str, object]:
        """Show one retry cue, then restore the active target buttons.

        Silent games gently reaffirm actual target fills: one short reversal
        inside a substantially longer fade, leaving found numerals steady.
        Never present the wrong press as a new coloured (or found) answer.
        """
        if type(stage_duration_ms) is not int or not 40 <= stage_duration_ms <= 270:
            raise ValueError("retry stage must be an integer in [40, 270]")
        if type(final_breathing_phase_duration_ms) is not int or not 500 <= final_breathing_phase_duration_ms <= 3000:
            raise ValueError("final breathing phase must be an integer in [500, 3000]")
        origin = int(wrong_button) if wrong_button in BUTTON_FILL_ELEMENTS else 4
        elements = (BUTTON_FILL_ELEMENTS[origin],)
        groups = (elements, elements, elements, ())
        anchors = ()
        fade_ms = None
        if quiet_target_feedback and next_commands:
            targets = tuple(c.element_id for c in next_commands if c.state and c.element_id in EXHIBITION_FILL_ELEMENTS)
            anchors = tuple(c.element_id for c in next_commands if c.state and c.element_id not in EXHIBITION_FILL_ELEMENTS)
            groups = (targets, (), targets, targets)
            fade_ms = max(240, stage_duration_ms * 3)
        elems = tuple(_element_id(int(eid)) for eid in final_breathing_elements)
        final_breathing = (elems, str(final_breathing_phase or "breathing"), final_breathing_phase_duration_ms, bool(final_breathing_follow_fill)) if elems else None
        return self.start_wave(
            now=now, groups=groups, base_elements=anchors,
            hold_on_complete=False, stage_duration_ms=stage_duration_ms,
            preserve_current=True, follow_fill=False,
            _phase="game_retry", _final_commands=tuple(next_commands) or None,
            _final_breathing=final_breathing, _fade_ms=fade_ms,
            _base_transition_ms=140 if quiet_target_feedback and next_commands else None,
        )

    def start_profile_ready(self, *, now: float | None = None) -> dict[str, object]:
        """Own the acknowledgement wave and continuous breathing as one effect.

        Each profile-ready stage gets its full dwell even after a delayed wakeup. The
        ordinary wave keeps its existing elapsed-clock semantics.
        """
        now = self.monotonic_now() if now is None else float(now)
        generation = self._start_generation("wave", now)
        self._profile_ready = True
        self.wave_phase = "profile_ready"
        self.output.clear_all()
        self.advance(now, force=True)
        self._schedule(generation)
        return self.snapshot()

    def cancel_effects(self, *, clear: bool = True) -> dict[str, object]:
        if clear:
            self._pair_held_digit, self._pair_overrides = None, {}
            self.end_pickup(restore=False)
        self._cancel_task()
        self._breathing_gate = None
        self._breathing_rise_until = None
        invalidate = getattr(self.output, "invalidate_pending", None)
        if callable(invalidate) and not self.pickup_active:
            invalidate()
        self.generation += 1
        self.effect = "idle"
        self.started_at_monotonic = None
        self._pwm_phase_origin = None
        self.last_emit_key = None
        self.wave_stage = -1
        self._wave_groups = EXHIBITION_WAVE_GROUPS
        self._follow_up_groups = None
        self._wave_base_elements = frozenset()
        self._wave_loop = False
        self._wave_stage_ms = EXHIBITION_WAVE_STAGE_MS
        self._wave_fade_ms = None
        self._wave_base_transition_ms = None
        self._breathing_elements = frozenset(LIGHTING_ELEMENT_IDS)
        self._breathing_base_elements = frozenset()
        self._breathing_phase_ms = EXHIBITION_BREATHING_PHASE_MS
        self.breathing_phase = "breathing"
        self._breathing_follow_fill = True
        self._wave_follow_fill = True
        self.wave_phase = "idle"
        self._wave_hold_on_complete = True
        self._wave_final_commands = None
        self._wave_final_breathing = None
        self._profile_ready = False
        self._profile_stage_at = None
        if self.pickup_active:
            self._pickup_saved_breathing = None
            self._schedule(self.generation)
        if clear:
            self.output.clear_all()
            self.frame_count += 1
            self.last_frame = {
                "effect": "idle", "phase": "dark_idle", "state": 0,
                "transition_ms": 0, "protocol": "binary_transition",
                "frame_index": self.frame_count, "commands": len(LIGHTING_ELEMENT_IDS),
            }
            self._notify_frame(dict(self.last_frame))
        return self.snapshot()

    def start_standby(self, *, now: float | None = None) -> dict[str, object]:
        """Ordinary idle only. RFID and active effects keep their own indications."""
        if self._dark_standby:
            return self.cancel_effects(clear=True)
        return self.start_breathing(
            now=now,
            elements=EXHIBITION_FILL_ELEMENTS,
            base_elements=(),
            phase="standby",
            preserve_current=True,
            phase_duration_ms=1600,
            follow_fill=False,
        )

    def start_rfid_reading(self, *, now: float | None = None) -> dict[str, object]:
        """Immediate short feedback when a wristband is tapped, before lookup completes."""
        groups = (
            (BUTTON_FILL_ELEMENTS[1], BUTTON_FILL_ELEMENTS[7]),
            (BUTTON_FILL_ELEMENTS[2], BUTTON_FILL_ELEMENTS[6]),
            (BUTTON_FILL_ELEMENTS[3], BUTTON_FILL_ELEMENTS[5]),
            (BUTTON_FILL_ELEMENTS[4],),
            (BUTTON_FILL_ELEMENTS[3], BUTTON_FILL_ELEMENTS[5]),
            (BUTTON_FILL_ELEMENTS[2], BUTTON_FILL_ELEMENTS[6]),
        )
        snap = self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=True,
            stage_duration_ms=70,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "rfid_reading"
        return snap

    def start_rfid_accepted(
        self,
        available_buttons: Sequence[int] = tuple(range(1, 8)),
        *,
        now: float | None = None,
    ) -> dict[str, object]:
        """Smooth transition into rfid_standby where only available actions show digits."""
        avail = tuple(sorted({int(b) for b in available_buttons if int(b) in BUTTON_OUTPUT_ELEMENTS})) or (6,)
        avail_elements = tuple(el for b in avail for el in BUTTON_OUTPUT_ELEMENTS[b])
        avail_indicators = tuple(el for el in avail_elements if el in INDICATOR_ELEMENTS)
        other_fills = tuple(BUTTON_FILL_ELEMENTS[b] for b in range(1, 8) if b not in avail)
        if len(avail) == 7:
            breathing_elements = EXHIBITION_FILL_ELEMENTS
            base_elements = avail_indicators
        else:
            breathing_elements = other_fills or EXHIBITION_FILL_ELEMENTS
            base_elements = avail_elements
        groups = tuple((BUTTON_FILL_ELEMENTS[b],) for b in range(1, 8)) + (avail_elements,)
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=55,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "rfid_accepted"
        self._wave_final_breathing = (
            breathing_elements,
            "rfid_standby",
            1600,
            False,
            base_elements,
        )
        return self.snapshot()

    def start_rfid_rejected(self, *, now: float | None = None) -> dict[str, object]:
        """Clear retry cue on fills without digits, then return to ordinary standby."""
        all_fills = EXHIBITION_FILL_ELEMENTS
        groups = (all_fills, (), all_fills, ())
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=110,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "rfid_rejected"
        self._wave_final_breathing = (EXHIBITION_FILL_ELEMENTS, "standby", 1600, False, ())
        return self.snapshot()

    def start_menu_transition(
        self,
        next_commands: Sequence[LightingCommand],
        *,
        direction: str = "enter",
        follow_fill: bool = True,
        stage_duration_ms: int = 50,
        now: float | None = None,
    ) -> dict[str, object]:
        """Smooth enter/exit sweep ending on the exact owned menu frame."""
        order = range(1, 8) if direction != "exit" else range(7, 0, -1)
        groups = tuple((BUTTON_FILL_ELEMENTS[b],) for b in order)
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=stage_duration_ms,
            preserve_current=True,
            follow_fill=follow_fill,
        )
        self.wave_phase = f"menu_{direction}"
        self._wave_final_commands = tuple(next_commands)
        return self.snapshot()

    def start_age_confirmation(self, button_id: int, *, now: float | None = None) -> dict[str, object]:
        """Acknowledge the answer once; cold rendering cannot latch the age key.

        A normal wave's stage duration doubles as its hardware fade. Here the
        press must be acknowledged promptly, yet remain legible for a beat.
        Greeting playback and its closing wave own their original timing.
        """
        selected = BUTTON_FILL_ELEMENTS[button_id]
        now = self.monotonic_now() if now is None else float(now)
        generation = self._start_generation("wave", now)
        self._wave_groups = ((selected,),)
        self._wave_stage_ms = 480
        self.wave_stage = 0
        self.wave_phase = "age_confirmation"
        self._wave_hold_on_complete = False
        # The child has already answered: keep a steady speech frame rather
        # than inviting another keypress or blinking all the digits.
        self._wave_final_commands = tuple(
            LightingCommand(ch, int(ch in EXHIBITION_FILL_ELEMENTS), 240, follow_fill=False)
            for ch in LIGHTING_ELEMENT_IDS
        )
        ordered = (selected, *(ch for ch in LIGHTING_ELEMENT_IDS if ch != selected))
        self._emit(tuple(LightingCommand(ch, int(ch == selected), 120) for ch in ordered), {
            "effect": "age_confirmation", "at_monotonic": now, "active_elements": [selected],
        })
        self._schedule(generation)
        return self.snapshot()

    def start_selection_ack(
        self,
        button_id: int,
        *,
        next_commands: Sequence[LightingCommand] = (),
        now: float | None = None,
    ) -> dict[str, object]:
        """Short immediate acknowledgement on the pressed button before result."""
        btn = int(button_id) if int(button_id) in BUTTON_FILL_ELEMENTS else 4
        groups = ((BUTTON_FILL_ELEMENTS[btn],),)
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=90,
            preserve_current=True,
            follow_fill=True,
        )
        self.wave_phase = "selection_ack"
        self._wave_final_commands = tuple(next_commands) if next_commands else None
        return self.snapshot()

    def start_thinking_wave(
        self,
        *,
        anchor_elements: Sequence[int] = (),
        now: float | None = None,
    ) -> dict[str, object]:
        """Visible progress animation while waiting for LLM or story generation."""
        groups = tuple((BUTTON_FILL_ELEMENTS[b],) for b in range(1, 8))
        snap = self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=True,
            base_elements=anchor_elements,
            stage_duration_ms=120,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "thinking"
        return snap

    def start_cancel_fade(
        self,
        *,
        next_commands: Sequence[LightingCommand] = (),
        to_standby: bool = False,
        now: float | None = None,
    ) -> dict[str, object]:
        groups = ((BUTTON_FILL_ELEMENTS[7], BUTTON_FILL_ELEMENTS[1]), (BUTTON_FILL_ELEMENTS[4],), ())
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=70,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "cancel"
        if to_standby:
            self._wave_final_breathing = (EXHIBITION_FILL_ELEMENTS, "standby", 1600, False, ())
        elif next_commands:
            self._wave_final_commands = tuple(next_commands)
        return self.snapshot()

    def start_error_return(
        self,
        *,
        next_commands: Sequence[LightingCommand] = (),
        to_standby: bool = False,
        now: float | None = None,
    ) -> dict[str, object]:
        groups = (EXHIBITION_FILL_ELEMENTS, (), (BUTTON_FILL_ELEMENTS[4],))
        self.start_wave(
            now=now,
            groups=groups,
            hold_on_complete=False,
            loop=False,
            stage_duration_ms=90,
            preserve_current=True,
            follow_fill=False,
        )
        self.wave_phase = "error_return"
        if to_standby:
            self._wave_final_breathing = (EXHIBITION_FILL_ELEMENTS, "standby", 1600, False, ())
        elif next_commands:
            self._wave_final_commands = tuple(next_commands)
        return self.snapshot()

    def reset_to_standby(self, *, now: float | None = None) -> dict[str, object]:
        return self.start_standby(now=now)

    def advance(self, now: float | None = None, *, force: bool = False) -> dict[str, object] | None:
        now = self.monotonic_now() if now is None else float(now)
        if self.pickup_active:
            self._advance_pickup(now)
        if self.effect in {"idle", "steady", "wave_paused", "wave_hold"} or self.started_at_monotonic is None:
            return None
        elapsed_ms = max(0.0, (now - self.started_at_monotonic) * 1000.0)
        if self.effect == "breathing":
            # The physical board has no brightness/PWM field. Its third CSV
            # field is the transition duration, so standby breathing is a
            # pair of binary target states with a selected fade per phase.
            if self.breathing_phase == "handset_required":
                # Only binary target + fade duration exist on this board.
                # Reverse the slow rise early, then allow a full gentle fade out.
                cycle, offset = divmod(elapsed_ms, 2100)
                phase = int(cycle) * 2 + int(offset >= 650)
                state = int(offset < 650)
                transition_ms = 5000 if state else 1250
            else:
                phase = int(elapsed_ms // self._breathing_phase_ms)
                state = 1 if phase % 2 == 0 else 0
                transition_ms = self._breathing_phase_ms
                # Give an admitted turn a full, short rise even if it began at
                # the end of a pulse. Retain the shared clock for later fades.
                if self._breathing_rise_until is not None and now < self._breathing_rise_until:
                    if not force:
                        return None
                    state = 1
                    transition_ms = max(1, round((self._breathing_rise_until - now) * 1000))
            key = (phase, state)
            if not force and key == self.last_emit_key:
                return None
            if self._breathing_gate is not None and key != self.last_emit_key:
                element, available = self._breathing_gate
                try:
                    enabled = available()
                except Exception as exc:
                    # Never lose a full breathing cycle to one optional element.
                    self.last_error = {"exception_type": type(exc).__name__,
                                       "detail": "breathing_gate", "generation": self.generation}
                    enabled = False
                if enabled:
                    self._breathing_elements |= {element}
                else:
                    self._breathing_elements -= {element}
            entry = self.last_emit_key is None
            held_digit, overrides = self._pair_transitions(key)
            self._pair_held_digit, self._pair_overrides = held_digit, overrides
            self.last_emit_key = key
            return self._emit(
                self._binary_commands(
                    self._breathing_elements, self._breathing_base_elements, state, transition_ms,
                    follow_fill=self._breathing_follow_fill, held_digit=held_digit, overrides=overrides, entry=entry,
                ),
                {
                    **({"held_digit": held_digit} if held_digit is not None else {}),
                    **({"transition_overrides_ms": {str(e): ms for e, ms in overrides.items()}} if overrides else {}),
                    "effect": "breathing",
                    "phase": self.breathing_phase,
                    "protocol": "binary_transition",
                    "at_monotonic": now,
                    "state": state,
                    "transition_ms": transition_ms,
                    # These fields are retained as presentation-compatible
                    # metadata, but now describe the binary target rather
                    # than an invented PWM brightness value.
                    "brightness_percent": 100 if state else 0,
                    "requested_brightness_percent": 100 if state else 0,
                    "on_slots": EXHIBITION_PWM_SLOTS if state else 0,
                    "pwm_slots": None,
                },
            )


        groups = self._wave_groups
        stage = int((elapsed_ms + 1e-6) // self._wave_stage_ms)
        if self._profile_ready:
            # Do not skip required stages when the event loop wakes late, or
            # finish the sequence while the final stage is still fading.
            if self._profile_stage_at is not None and (
                (now - self._profile_stage_at) * 1000.0 + 1e-6 < self._wave_stage_ms
            ):
                return None
            stage = self.wave_stage + 1
            self._profile_stage_at = now
        if stage >= len(groups):
            if self._profile_ready:
                generation = self.generation
                self.wave_stage = len(groups)
                self._emit(self._all_binary_commands(1, self._wave_stage_ms), {
                    "effect": "wave_complete", "phase": "profile_ready",
                    "at_monotonic": now, "wave_stage": self.wave_stage,
                    "active_elements": list(LIGHTING_ELEMENT_IDS), "held": True,
                })
                # A synchronous frame hook may replace/cancel this owner.
                if generation != self.generation or not self._profile_ready:
                    return None
                self._profile_ready = False
                self.effect = "breathing"
                self.breathing_phase = "profile_ready"
                self.started_at_monotonic = now
                self.last_emit_key = None
                return self.advance(now, force=True)
            if self._wave_loop:
                self.started_at_monotonic = now
                self.wave_stage = -1
                self.last_emit_key = None
                return self.advance(now, force=True)
            if self._follow_up_groups is not None and self.wave_phase == "primary":
                self._wave_groups = self._follow_up_groups
                self._follow_up_groups = None
                self.wave_phase = "follow_up"
                self.started_at_monotonic = now
                self.wave_stage = -1
                self.last_emit_key = None
                return self.advance(now, force=True)
            if self.wave_stage != len(groups):
                self.wave_stage = len(groups)
                active = {element_id for group in groups for element_id in group}
                if self._wave_hold_on_complete:
                    self.effect = "wave_hold"
                    commands = tuple(
                        LightingCommand(element_id, 1 if element_id in active or element_id in self._wave_base_elements else 0,
                                        self._wave_stage_ms, follow_fill=self._wave_follow_fill)
                        for element_id in LIGHTING_ELEMENT_IDS
                    )
                    return self._emit(commands, {
                        "effect": "wave_complete",
                        "at_monotonic": now,
                        "wave_stage": self.wave_stage,
                        "wave_total_stages": len(groups),
                        "active_elements": sorted(active),
                        "held": True,
                        "brightness_percent": 100,
                    })
                final_cmds = self._wave_final_commands
                self._wave_final_commands = None
                final_breathing = self._wave_final_breathing
                self._wave_final_breathing = None
                if final_breathing is not None and final_breathing[1] == "standby" and self._dark_standby:
                    return self.cancel_effects(clear=True)
                if final_breathing is not None:
                    if len(final_breathing) == 5:
                        elements, phase, phase_duration_ms, fb_follow, fb_base = final_breathing
                    elif len(final_breathing) == 4:
                        elements, phase, phase_duration_ms, fb_follow = final_breathing
                        fb_base = ()
                    else:
                        elements, phase, phase_duration_ms = final_breathing
                        fb_follow, fb_base = True, ()
                    self.effect = "breathing"
                    self.breathing_phase = phase
                    self._breathing_phase_ms = (EXHIBITION_BREATHING_PHASE_MS
                        if phase in {"handset_required", "profile_ready"} else phase_duration_ms)
                    self._breathing_elements = frozenset(_element_id(int(eid)) for eid in elements)
                    self._breathing_base_elements = frozenset(_element_id(int(eid)) for eid in fb_base)
                    self._breathing_follow_fill = bool(fb_follow)
                    self.started_at_monotonic = now
                    self.last_emit_key = None
                    self._schedule(self.generation)
                    return self.advance(now, force=True)
                self.effect = "idle"
                if final_cmds is None and self._wave_base_elements:
                    # Base channels belong to the still-visible menu, not to
                    # the travelling pulse. Preserve their targets until the
                    # next canonical owner deliberately replaces the frame.
                    # In particular, a story-menu handoff can be delayed by
                    # narration or event-loop scheduling without a black flash.
                    final_cmds = tuple(
                        LightingCommand(ch, int(ch in self._wave_base_elements),
                                        min(240, self._wave_stage_ms), follow_fill=False)
                        for ch in LIGHTING_ELEMENT_IDS
                    )
                return self._emit(
                    final_cmds if final_cmds is not None else self._all_binary_commands(0),
                    {"effect": "wave_complete", "at_monotonic": now, "wave_stage": self.wave_stage},
                )
            return None
        if not force and stage == self.wave_stage:
            return None
        self.wave_stage = stage
        active = set(groups[stage])
        animated = {ch for group in groups for ch in group} if self._wave_base_transition_ms is not None else set()
        commands = tuple(
            LightingCommand(
                element_id,
                1 if element_id in active or element_id in self._wave_base_elements else 0,
                (self._wave_base_transition_ms if self._wave_base_transition_ms is not None
                 and (element_id in self._wave_base_elements or element_id not in animated)
                 else self._wave_fade_ms or self._wave_stage_ms),
                follow_fill=(self._wave_follow_fill or element_id in active or element_id in self._wave_base_elements or element_id not in INDICATOR_ELEMENTS),
            )
            for element_id in LIGHTING_ELEMENT_IDS
        )
        return self._emit(commands, {"effect": "wave", "at_monotonic": now, "wave_stage": stage + 1, "wave_total_stages": len(groups), "active_elements": sorted(active), "brightness_percent": 100})

    def pause_effect(self, *, now: float | None = None) -> dict[str, object]:
        if self.effect != "wave":
            return self.snapshot()
        self._cancel_task()
        self.effect = "wave_paused"
        return self.snapshot()

    def resume_effect(self, *, now: float | None = None) -> dict[str, object]:
        if self.effect != "wave_paused":
            return self.snapshot()
        now = self.monotonic_now() if now is None else float(now)
        self.effect = "wave"
        self.started_at_monotonic = now - max(0, self.wave_stage) * self._wave_stage_ms / 1000.0
        self.last_emit_key = None
        self.advance(now, force=True)
        self._schedule(self.generation)
        return self.snapshot()

    def snapshot(self) -> dict[str, object]:
        frame = dict(self.last_frame or {})
        return {"active": self.effect != "idle" or self.pickup_active,
                "pickup_stage": self._pickup_stage if self.pickup_active else None,
                "pickup_started_ms": round(self._pickup_at * 1000) if self.pickup_active else None,
                "effect": self.effect, "generation": self.generation, "clock": "monotonic_injected", "task_active": self.task_active, "scheduler": "background_wakeup" if self.background_scheduler else "manual_fake_clock", "phase": self.breathing_phase if self.effect in {"breathing", "steady"} else self.wave_phase, "breathing_elements": sorted(self._breathing_elements), "breathing_base_elements": sorted(self._breathing_base_elements), "active_elements": sorted(self._breathing_elements | self._breathing_base_elements) if self.effect in {"breathing", "steady"} else list(frame.get("active_elements") or ()), "breathing_phase_ms": self._breathing_phase_ms, "wave_stage": self.wave_stage, "wave_phase": self.wave_phase, "wave_loop": self._wave_loop, "wave_stage_ms": self._wave_stage_ms, "frame_count": self.frame_count, "state": frame.get("state"), "transition_ms": frame.get("transition_ms"), "protocol": frame.get("protocol"), "brightness_percent": frame.get("brightness_percent"), "requested_brightness_percent": frame.get("requested_brightness_percent"), "on_slots": frame.get("on_slots"), "pwm_slots": frame.get("pwm_slots"), "elements": list(LIGHTING_ELEMENT_IDS), "last_frame": frame, "last_error": dict(self.last_error) if self.last_error else None}



def _lighting_failure_evidence(exc: BaseException, *, stage: str) -> dict[str, object]:
    """Fixed-shape transport evidence, never arbitrary exception messages."""
    cause = exc
    for _ in range(4):
        nested = cause.__cause__
        if nested is None or nested is cause:
            break
        cause = nested
    number = getattr(cause, "errno", None)
    known = {"OSError", "TimeoutError", "ConnectionError", "BufferError", "RuntimeError",
             "ValueError", "TypeError", "InterruptedError", "BlockingIOError",
             "FileNotFoundError", "PermissionError", "BrokenPipeError",
             "_IncompleteLightingLineError"}
    code = lambda error: type(error).__name__ if type(error).__name__ in known else "OtherError"
    return {"exception_type": code(exc), "cause_type": code(cause),
            "errno": number if type(number) is int else None,
            "stage": stage, "at_monotonic": time.monotonic()}


class _IncompleteLightingLineError(ConnectionError):
    """A partial or unconfirmed CSV line cannot safely be replayed."""


class SerialLightingAdapter:
    """Physical lighting wire adapter.

    This is separate from the legacy JSONL/CRC32 simulator transport. The
    only bytes written here are canonical CSV/LF lighting lines:
    <element_id>,<state>,<transition_ms>\n. Logical state is always binary;
    only explicit fill_color mode projects digits and emblems to wire state 0/1/2.
    """

    def __init__(self, path: str, *, baudrate: int = 115200,
                 timeout_s: float = 1.0, transport=None,
                 inter_command_delay_s: float | None = None,
                 digit_mode: str = "legacy", resume_incomplete_line: bool = False) -> None:
        if not path:
            raise ValueError("lighting serial path is required")
        if type(digit_mode) is not str or digit_mode not in {"legacy", "fill_color"}:
            raise ValueError("lighting digit mode must be legacy or fill_color")
        self.digit_mode = digit_mode
        self._logical_targets = dict.fromkeys(LIGHTING_ELEMENT_IDS, 0)
        self._logical_follow_fill = dict.fromkeys(LIGHTING_ELEMENT_IDS, True)
        self.path = str(path)
        self.baudrate = int(baudrate)
        self.timeout_s = max(0.01, float(timeout_s))
        self.transport = transport
        self.inter_command_delay_s = (
            max(0.0, float(inter_command_delay_s))
            if inter_command_delay_s is not None
            else (0.002 if transport is None else 0.0)
        )
        self._lock = threading.Lock()
        # RX fault observation must never wait behind a blocking TX syscall.
        self._reader_state_lock = threading.Lock()
        self._written_targets: dict[int, tuple[int, int]] = {}
        self._written_targets_epoch = 0
        self._wire_targets: dict[int, tuple[int, int, int]] = {}
        self._wire_batch_seq = 0
        self._recent_batches: deque[dict[str, object]] = deque(maxlen=16)
        self._ready = False
        self._closed = False
        self._sent = 0
        self._failed = 0
        self._last_error: dict | None = None
        self._last_open_at: float | None = None
        self._last_write_failure: dict | None = None
        self._drain_stop = threading.Event()
        self._drain_thread: threading.Thread | None = None
        self._drained_bytes = 0
        self._read_failures = 0
        self._last_read_failure: dict | None = None
        self._on_read_fault = None
        self._line_boundary_pending = resume_incomplete_line
        self._line_boundary_recoveries = 0

    def _make_transport(self):
        if self.transport is not None:
            return self.transport
        from .hardware import PosixSerialTransport
        transport = PosixSerialTransport(self.path, baud=self.baudrate)
        transport.verify_fd = getattr(self, "verify_fd", None)
        return transport

    def strict_native_retirement(self) -> bool:
        from .hardware import PosixSerialTransport
        return isinstance(self.transport, PosixSerialTransport) and callable(getattr(self, "verify_fd", None))

    def native_release_verified(self) -> bool:
        if not self.strict_native_retirement():
            return False
        with self._reader_state_lock:
            return (self._closed and not self._ready
                    and (self._drain_thread is None or not self._drain_thread.is_alive())
                    and self.transport.native_close_verified)

    def _retire_native_locked(self) -> None:
        """Same retained RX owner, then one authoritative actual OS close."""
        with self._reader_state_lock:
            self._ready = False
            self._closed = True
            self._written_targets.clear()
            self._wire_targets.clear()
            self._written_targets_epoch += 1
            self._drain_stop.set()
            thread = self._drain_thread
        if thread is not None:
            if thread is threading.current_thread():
                raise RuntimeError("cannot retire current serial RX owner")
            if thread.is_alive():
                thread.join(timeout=0.25)
            if thread.is_alive():
                # Keep the old exact FD and thread. No detach/reopen while
                # native RX may still access it. Later ordinary cleanup can
                # observe actual terminal RX; it never creates another reader.
                raise TimeoutError("serial RX retirement pending")
            with self._reader_state_lock:
                if self._drain_thread is thread:
                    self._drain_thread = None
        self.transport.close()
        if not self.transport.native_close_verified:
            raise ConnectionError("serial native close unverified")

    def open(self) -> None:
        with self._lock:
            if self._ready:
                return
            if self.transport is None:
                self.transport = self._make_transport()
            strict = self.strict_native_retirement()
            if strict:
                self.transport.strict_close = True
                if (not self.transport.native_close_verified or
                        (self._drain_thread is not None and self._drain_thread.is_alive())):
                    raise ConnectionError("previous serial native owner not retired")
            self._invalidate_written_targets()
            self.transport.open()
            self._ready = True
            self._closed = False
            self._last_error = None
            self._last_open_at = time.time()
            try:
                self._start_reader_locked()
            except Exception:
                # Native open completed but starting the RX owner failed. An
                # unstarted thread cannot be joined, and a later generation
                # must never reuse this descriptor or its ready bit.
                with self._reader_state_lock:
                    self._ready = False
                    self._closed = True
                    self._drain_stop.set()
                    if not strict:
                        self._drain_thread = None
                if strict:
                    self._retire_native_locked()
                else:
                    self.transport.close()
                raise

    def _start_reader_locked(self) -> None:
        # A timed-out old reader owns its old stop token forever. Reopening
        # must never revive that reader against the replacement descriptor.
        with self._reader_state_lock:
            self._written_targets.clear()
            self._wire_targets.clear()
            self._written_targets_epoch += 1
            self._drain_stop.set()
            stop = self._drain_stop = threading.Event()
            self._ready = True
            self._closed = False
            self._last_error = None
            self._drain_thread = threading.Thread(
                target=self._drain_loop, args=(stop, self.transport),
                name="mishka-lighting-rx-drain", daemon=True,
            )
            self._drain_thread.start()

    def set_read_fault_handler(self, callback) -> None:
        with self._reader_state_lock:
            self._on_read_fault = callback
            # open() starts RX before the output owner may be constructed.
            # Replay only the currently active fault, never a recovered one.
            error = (dict(self._last_error) if not self._ready and self._last_error
                     and self._last_error.get("stage") == "serial_read" else None)
        if error is not None and callable(callback):
            callback(error)

    def _drain_loop(self, stop, transport) -> None:
        while not stop.is_set():
            try:
                read_available = getattr(transport, "read_available", None)
                if callable(read_available):
                    # A continuously chatty legacy MCU must not trap this
                    # retained native reader inside one unbounded drain.
                    received = (read_available(max_bytes=16384)
                                if self.strict_native_retirement() else read_available()) or b""
                    if stop.is_set():
                        return
                    self._drained_bytes += len(received)
                    if not received:
                        stop.wait(0.02)
                else:
                    stop.wait(0.02)
            except Exception as exc:
                with self._reader_state_lock:
                    if stop.is_set() or self._drain_stop is not stop:
                        return
                    error = _lighting_failure_evidence(exc, stage="serial_read")
                    self._ready = False
                    self._written_targets.clear()
                    self._wire_targets.clear()
                    self._written_targets_epoch += 1
                    self._read_failures += 1
                    self._last_read_failure = dict(error)
                    self._last_error = dict(error)
                    callback = self._on_read_fault
                # Never invoke owner cleanup while holding the serial lock,
                # and never reconnect from the reader being joined by close.
                if callable(callback):
                    callback(dict(error))
                return

    def close(self) -> None:
        with self._lock:
            if self.strict_native_retirement():
                self._retire_native_locked()
                return
            with self._reader_state_lock:
                self._ready = False
                self._closed = True
                self._written_targets.clear()
                self._wire_targets.clear()
                self._written_targets_epoch += 1
                self._drain_stop.set()
                thread, self._drain_thread = self._drain_thread, None
            if self.transport is not None:
                try:
                    self.transport.close()
                except Exception:
                    pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.25)

    def is_ready(self) -> bool:
        return self._ready and not self._closed

    def send(self, command: LightingCommand) -> None:
        if not isinstance(command, LightingCommand):
            command = LightingCommand(**command)
        self.send_batch((command,))

    def _invalidate_written_targets(self) -> None:
        with self._reader_state_lock:
            self._written_targets.clear()
            self._wire_targets.clear()
            self._written_targets_epoch += 1

    def _write_command(self, command: LightingCommand, wire_state: int | None = None, *, batch_seq: int = 0) -> bool:
        # The desired-output snapshot may include lines not yet sent or cancelled
        # midway through a frame. Only this sole writer knows completed lines.
        state = command.state if wire_state is None else wire_state
        target = (state, command.transition_ms)
        with self._reader_state_lock:
            epoch = self._written_targets_epoch
            if command.transition_ms > 0 and self._written_targets.get(command.element_id) == target:
                return False
        self._write_line(f"{command.element_id},{state},{command.transition_ms}\n".encode("ascii"))
        self._sent += 1
        with self._reader_state_lock:
            # RX can revoke this owner while its native TX call is blocked.
            # Never repopulate the cache from that old in-flight line.
            if epoch == self._written_targets_epoch and self._ready and not self._closed:
                self._written_targets[command.element_id] = target
                self._wire_targets[command.element_id] = (state, command.transition_ms, batch_seq)
        return True

    def _write_validated_batch(self, validated: tuple[LightingCommand, ...], is_current) -> bool:
        logical = None
        follow_fill = None
        projected = tuple((command, None) for command in validated)
        if self.digit_mode == "fill_color":
            logical = dict(self._logical_targets)
            follow_fill = dict(self._logical_follow_fill)
            latest = {command.element_id: command for command in validated}
            logical.update({channel: command.state for channel, command in latest.items()})
            follow_fill.update({channel: command.follow_fill for channel, command in latest.items()})
            indicators = {pair[1] for pair in BUTTON_DIGIT_ELEMENTS.values()} | set(PICTOGRAM_ELEMENTS.values())
            # Project digits and emblems from the final shared fill state.
            projected = [(latest[i], None) for i in sorted(latest) if i not in indicators]
            for button, fill in BUTTON_FILL_ELEMENTS.items():
                elements = (BUTTON_DIGIT_ELEMENTS[button][1],)
                if button in PICTOGRAM_ELEMENTS:
                    elements += (PICTOGRAM_ELEMENTS[button],)
                if fill not in latest and not any(element in latest for element in elements):
                    continue
                trigger = latest[fill] if fill in latest else next(latest[element] for element in elements if element in latest)
                if fill not in latest:
                    # Restore the whole shared-fill group after a superseded frame.
                    projected.append((LightingCommand(fill, logical[fill], trigger.transition_ms), None))
                for element in elements:
                    transition = latest.get(element, trigger).transition_ms
                    command = LightingCommand(element, logical[element], transition)
                    projected.append((command, 1 if logical[element] else
                                      2 if logical[fill] and follow_fill[element] else 0))
        self._wire_batch_seq += 1
        batch_seq = self._wire_batch_seq
        written_map: dict[str, int] = {}
        last_index = len(projected) - 1
        completed = True
        for index, (command, wire_state) in enumerate(projected):
            if callable(is_current) and not is_current():
                completed = False
                break
            wrote = self._write_command(command, wire_state, batch_seq=batch_seq)
            if wrote:
                actual_state = command.state if wire_state is None else wire_state
                written_map[str(command.element_id)] = actual_state
            if wrote and self.inter_command_delay_s > 0 and index < last_index:
                time.sleep(self.inter_command_delay_s)
        if completed and logical is not None:
            if not self.is_ready() or (callable(is_current) and not is_current()):
                completed = False
            else:
                # A superseded or failed partial frame cannot become the next
                # generation's logical pair state. Reconnect retains this baseline.
                self._logical_targets = logical
                self._logical_follow_fill = follow_fill
        if written_map:
            lit_written = {ch: st for ch, st in written_map.items() if st > 0}
            with self._reader_state_lock:
                self._recent_batches.append({
                    "seq": batch_seq,
                    "at_monotonic": round(time.monotonic(), 3),
                    "lines_written": len(written_map),
                    "completed": completed,
                    "lit_wire": lit_written,
                    "cleared_count": sum(1 for st in written_map.values() if st == 0),
                })
        return completed

    def _write_line(self, payload: bytes) -> None:
        # PosixSerialTransport already completes partial os.write calls. Also
        # support transports that return byte counts: complete this one line
        # before checking generation again, so a reset cannot splice CSV lines.
        offset = 0
        deadline = time.monotonic() + self.timeout_s
        try:
            while offset < len(payload):
                if offset and time.monotonic() >= deadline:
                    raise TimeoutError("lighting serial line write timed out")
                remaining = payload[offset:]
                written = self.transport.write(remaining)
                if written is None:
                    written = len(remaining)
                if isinstance(written, bool) or not isinstance(written, int) or not 0 < written <= len(remaining):
                    raise IOError("invalid lighting serial write count")
                offset += written
        except Exception as exc:
            self._invalidate_written_targets()
            # The production transport completes os.write calls internally,
            # but an exception does not expose how many bytes reached the
            # device. Treat that outcome as potentially partial as well.
            from .hardware import PosixSerialTransport
            if offset or isinstance(self.transport, PosixSerialTransport):
                raise _IncompleteLightingLineError("lighting serial line interrupted after partial or unconfirmed write") from exc
            raise

    def send_batch(self, commands: Sequence[LightingCommand], *, is_current=None) -> bool:
        validated = tuple(
            command if isinstance(command, LightingCommand) else LightingCommand(**command)
            for command in commands
        )
        with self._lock:
            if callable(is_current) and not is_current():
                return False
            if not self.is_ready():
                raise ConnectionError("lighting serial adapter is not ready")
            try:
                if self._line_boundary_pending:
                    # A host reopen does not clear the MCU's partial CSV buffer.
                    # Complete/discard that old line before writing new targets.
                    try:
                        self._write_line(b"\n")
                    except Exception as exc:
                        raise _IncompleteLightingLineError("lighting serial boundary recovery failed") from exc
                    self._line_boundary_pending = False
                    self._line_boundary_recoveries += 1
                return self._write_validated_batch(validated, is_current)
            except Exception as exc:
                first_error = _lighting_failure_evidence(exc, stage="serial_batch_write")
                self._last_write_failure = dict(first_error)
                self._failed += 1
                self._ready = False
                self._last_error = {**first_error, "attempt": 1}
                if isinstance(exc, _IncompleteLightingLineError):
                    self._line_boundary_pending = True
                    raise ConnectionError("lighting serial write failed after incomplete line") from exc
                if callable(is_current) and not is_current():
                    return False
                # USB-serial CDC devices can transiently stop accepting a
                # burst while the firmware is consuming the previous line.
                # LED writes are idempotent, so reconnect and retry the full
                # batch once.  This keeps a single transient write failure
                # from killing the canonical breathing/wave task.
                try:
                    if self.strict_native_retirement():
                        self._retire_native_locked()
                    else:
                        self._drain_stop.set()
                        self.transport.close()
                    if callable(is_current) and not is_current():
                        return False
                    self.transport.open()
                    self._ready = True
                    self._start_reader_locked()
                    if not self._write_validated_batch(validated, is_current):
                        return False
                    self._last_error = None
                    return True
                except Exception as retry_exc:
                    if isinstance(retry_exc, _IncompleteLightingLineError):
                        self._line_boundary_pending = True
                    self._ready = False
                    self._last_error = {
                        **_lighting_failure_evidence(retry_exc, stage="serial_batch_retry"),
                        "attempt": 2, "first_error": first_error,
                    }
                    self._last_write_failure = dict(self._last_error)
                    raise ConnectionError("lighting serial write failed") from retry_exc

    def reconnect(self) -> None:
        self.close()
        self.open()

    def known_wire_targets(self) -> tuple[int | None, ...]:
        with self._reader_state_lock:
            return tuple(self._wire_targets[i][0] if i in self._wire_targets else None
                         for i in LIGHTING_ELEMENT_IDS)

    def diagnostics(self) -> dict:
        with self._reader_state_lock:
            wire_state = {
                str(ch): self._wire_targets[ch][0] if ch in self._wire_targets else 0
                for ch in LIGHTING_ELEMENT_IDS
            }
            wire_targets_known = len(self._wire_targets)
            recent_batches = [dict(batch) for batch in self._recent_batches]
        return {
            "ready": self.is_ready(),
            "backend": "serial",
            "digit_mode": self.digit_mode,
            "path": self.path,
            "baudrate": self.baudrate,
            "timeout_s": self.timeout_s,
            "sent_commands": self._sent,
            "failed_commands": self._failed,
            "last_error": self._last_error,
            "last_write_failure": dict(self._last_write_failure) if self._last_write_failure else None,
            "last_open_at": self._last_open_at,
            "drained_bytes": self._drained_bytes,
            "read_failures": self._read_failures,
            "last_read_failure": dict(self._last_read_failure) if self._last_read_failure else None,
            "framing_recovery_pending": self._line_boundary_pending,
            "framing_recoveries": self._line_boundary_recoveries,
            "drain_alive": bool(self._drain_thread and self._drain_thread.is_alive()),
            "native_retirement": ({
                "rx_terminal": not bool(self._drain_thread and self._drain_thread.is_alive()),
                "fd_close_verified": self.native_release_verified(),
                "close_uncertain": bool(self.transport.native_close_uncertain),
            } if self.strict_native_retirement() else None),
            "dtr_rts_asserted": bool(getattr(self.transport, "modem_lines_asserted", False)),
            "wire_state": wire_state,
            "wire_targets_known": wire_targets_known,
            "recent_batches": recent_batches,
        }


class LightingFaultLatchedError(ConnectionError):
    """A scenario producer cannot revive a failed physical device owner."""


class PhysicalLightingOutput:
    """Desired lighting targets with one bounded, ordered serial writer.

    Generation checks fence every pending line and retry. One CSV line already
    being written can finish after invalidation; terminal dark follows
    it. Flush means host writes completed, never firmware acknowledgement.
    """

    def __init__(self, adapter: SerialLightingAdapter, *, max_pending_batches: int = 32,
                 auto_dark_recovery: bool = False, on_fault=None, require_initial_dark: bool = False,
                 write_permitted=None) -> None:
        if isinstance(max_pending_batches, bool) or not isinstance(max_pending_batches, int) or max_pending_batches < 2:
            raise ValueError("max_pending_batches must be an integer of at least two")
        self.adapter = adapter
        self.state = LightingState()
        self._desired_commands = {i: LightingCommand(i, 0) for i in LIGHTING_ELEMENT_IDS}
        self._generation = 0
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mishka-lighting-io")
        self._pending: deque[tuple[int, tuple[LightingCommand, ...], Future[bool] | None]] = deque()
        self._max_pending_batches = max_pending_batches
        self._draining = False
        self._in_flight = False
        self._closing = False
        self._closed = False
        self._last_async_error: dict[str, object] | None = None
        self._first_failure: dict[str, object] | None = None
        self._generation_error: dict[str, object] | None = None
        self._submitted_batches = 0
        self._written_batches = 0
        self._dropped_batches = 0
        self._failed_batches = 0
        self._overflow_batches = 0
        self._auto_dark_recovery = bool(auto_dark_recovery)
        self._required_dark_generation = 0 if require_initial_dark else None
        # Sole-writer host-drain receipt for an exact fresh full18 frame.
        # Never a firmware acknowledgment; invalidate on any later submit,
        # generation change, failure or remaining work.
        self._full_dark_drain_receipt = None
        self._on_fault = on_fault
        self._write_permitted = write_permitted
        self._fault_latched = False
        self._dark_recovery_attempts = 0
        self._dark_recovery: dict[str, object] | None = None
        self._pending_recovery: int | None = None
        set_handler = getattr(adapter, "set_read_fault_handler", None)
        if callable(set_handler):
            set_handler(self._external_fault)

    def _external_fault(self, evidence: dict) -> None:
        """Fence a producer/RX failure before scheduling sole-writer cleanup."""
        with self._condition:
            if self._closed or self._closing or self._fault_latched:
                return
            error = {**evidence, "generation": self._generation}
            self._last_async_error = error
            if self._first_failure is None:
                self._first_failure = dict(error)
            self._failed_batches += 1
            self._invalidate_locked()
            self._generation_error = error
            self._fault_latched = True
            if self._auto_dark_recovery and not self._dark_recovery_attempts:
                self._pending_recovery = self._generation
                if not self._draining:
                    self._draining = True
                    self._writer.submit(self._drain_pending)
            self._condition.notify_all()
        if callable(self._on_fault):
            try:
                self._on_fault(self, dict(error))
            except Exception:
                pass  # owner remains fenced even when notification fails

    def retry_missing_dark(self) -> None:
        """A revoked startup frame can leave the same healthy owner with no work."""
        with self._lock:
            if (self._required_dark_generation is None or self._pending or self._in_flight
                    or self._draining or self._closed or self._closing or self._fault_latched
                    or self._generation_error is not None):
                return
            self._invalidate_locked()
            self._enqueue_locked(tuple(LightingCommand(i, 0) for i in LIGHTING_ELEMENT_IDS))

    def current_full_dark_drain_generation(self) -> int | None:
        """Exact latest full18 host-drain, no intervening native output."""
        with self._lock:
            if (self._full_dark_drain_receipt == (self._generation, self._submitted_batches, self._written_batches)
                    and self._required_dark_generation is None and not self._pending and not self._in_flight
                    and not self._draining and not self._closed and not self._closing
                    and not self._fault_latched and self._generation_error is None
                    and self._guardian_write_allowed(())):
                return self._generation
            return None

    def require_next_dark(self) -> None:
        """Only a fresh clear_all generation may finish the automatic recovery."""
        with self._lock:
            self._required_dark_generation = self._generation + 1

    def _is_current(self, generation: int) -> bool:
        with self._lock:
            return generation == self._generation

    def _guardian_write_allowed(self, commands) -> bool:
        guard = self._write_permitted
        if guard is None:
            return True
        try:
            return guard(all(command.state == 0 for command in commands)) is True
        except Exception:
            return False

    def _write_batch(self, generation: int, commands: tuple[LightingCommand, ...], *, deadline=None) -> bool:
        def current():
            return (self._is_current(generation) and self._guardian_write_allowed(commands)
                    and (deadline is None or time.monotonic() < deadline))
        if not current():
            return False
        if hasattr(self.adapter, "is_ready") and not self.adapter.is_ready():
            reconnect = getattr(self.adapter, "reconnect", None)
            if not callable(reconnect):
                raise ConnectionError("lighting serial adapter is not ready")
            reconnect()
        return self.adapter.send_batch(commands, is_current=current)

    def _recover_dark_once(self, generation: int) -> None:
        # Run on the same sole writer, not another executor or periodic task.
        # Never replay failed lit targets and never clear the failed-owner latch.
        with self._condition:
            if (not self._auto_dark_recovery or generation != self._generation
                    or self._closed or self._closing or self._dark_recovery_attempts):
                return
            self._dark_recovery_attempts += 1
            recovery = {"generation": generation, "stage": "terminal_dark_recovery",
                        "at_monotonic": time.monotonic(), "status": "pending",
                        "host_write_completed": False, "firmware_acknowledged": False}
            self._dark_recovery = recovery
            commands = tuple(LightingCommand(i, 0) for i in LIGHTING_ELEMENT_IDS)
            for command in commands:
                self.state.apply(command)
                self._desired_commands[command.element_id] = command
        # One native POSIX line may finish after this budget, but no further
        # line is admitted. No retry loop and no extra queued batch is created.
        deadline = time.monotonic() + 1.0
        try:
            written = self._write_batch(generation, commands, deadline=deadline)
            result = {"status": "host_dark_written" if written else "superseded_or_timed_out",
                      "host_write_completed": bool(written)}
        except Exception as exc:
            result = {"status": "failed", "host_write_completed": False,
                      "failure": _lighting_failure_evidence(exc, stage="terminal_dark_recovery")}
        with self._condition:
            recovery.update(result)
            recovery["completed_at_monotonic"] = time.monotonic()
            # output_ready remains false until an explicit new generation.

    def _drain_pending(self) -> None:
        while True:
            with self._condition:
                recovery = self._pending_recovery
                if recovery is not None:
                    self._pending_recovery = None
                    generation, commands, receipt = recovery, (), None
                elif self._pending:
                    generation, commands, receipt = self._pending.popleft()
                else:
                    self._draining = False
                    self._condition.notify_all()
                    return
                self._in_flight = True
            try:
                if recovery is not None:
                    self._recover_dark_once(generation)
                    continue
                written = self._write_batch(generation, commands)
                # The first frame on a light controller can fill a stalled USB CDC
                # queue even though every os.write succeeds. Keep the wait on
                # this writer and out of the event loop and later animations.
                with self._lock:
                    needed = self._required_dark_generation
                initial = (needed is not None and generation >= needed and written
                           and len(commands) == len(LIGHTING_ELEMENT_IDS)
                           and {c.element_id for c in commands if c.state == 0} == set(LIGHTING_ELEMENT_IDS))
                if initial and not self._closing and self._is_current(generation):
                    written = self.adapter.transport.wait_output_empty(
                        current=lambda: (self._is_current(generation)
                                         and self._guardian_write_allowed(commands)), timeout_s=.5)
                written = written and self._guardian_write_allowed(commands)
                with self._condition:
                    if written:
                        if (initial and generation == self._generation and not self._closing
                                and self._required_dark_generation == needed
                                and not self._fault_latched and self.adapter.is_ready()):
                            self._required_dark_generation = None
                            self._full_dark_drain_receipt = (generation, self._submitted_batches,
                                                             self._written_batches + 1)
                        self._written_batches += 1
                    else:
                        self._dropped_batches += 1
                    if receipt is not None:
                        receipt.set_result(written and generation == self._generation)
            except Exception as exc:
                notify_fault = False
                with self._condition:
                    error = {**_lighting_failure_evidence(exc, stage="output_batch_write"),
                             "generation": generation}
                    self._last_async_error = error
                    if self._first_failure is None:
                        self._first_failure = dict(error)
                    self._failed_batches += 1
                    if receipt is not None:
                        receipt.set_result(False)
                    if generation == self._generation:
                        self._generation_error = error
                        notify_fault = not self._fault_latched
                        self._fault_latched = self._fault_latched or self._auto_dark_recovery or callable(self._on_fault)
                        # Stop the failed producer's queued backlog. A new
                        # generation/reset may explicitly reconcile output.
                        self._drop_pending_locked()
                if notify_fault and callable(self._on_fault):
                    try:
                        self._on_fault(self, dict(error))
                    except Exception:
                        # The output fence is already latched. Never reopen it
                        # because an owner-loop notification could not be sent.
                        pass
                self._recover_dark_once(generation)
            finally:
                with self._condition:
                    self._in_flight = False
                    self._condition.notify_all()

    def _enqueue_locked(self, commands: tuple[LightingCommand, ...], receipt: Future[bool] | None = None) -> None:
        if not self._guardian_write_allowed(commands):
            # A revoked owner may still need closing. Its desired dark can
            # be recorded, but never claim a physical write or wait on it.
            if any(command.state for command in commands):
                raise LightingFaultLatchedError("guardian output fenced")
            for command in commands:
                self.state.apply(command)
                self._desired_commands[command.element_id] = command
            self._dropped_batches += 1
            if receipt is not None:
                receipt.set_result(False)
            return
        if len(self._pending) + int(self._in_flight) >= self._max_pending_batches:
            self._overflow_batches += 1
            raise BufferError("lighting output queue is full")
        if self._fault_latched and any(command.state for command in commands):
            raise LightingFaultLatchedError("lighting fault requires a new hardware lifecycle")
        if self._generation_error is not None:
            raise ConnectionError("lighting output requires a new generation after failure")
        self._pending.append((self._generation, commands, receipt))
        self._submitted_batches += 1
        for command in commands:
            self.state.apply(command)
            self._desired_commands[command.element_id] = command
        if not self._draining:
            self._draining = True
            self._writer.submit(self._drain_pending)

    def _drop_pending_locked(self) -> None:
        self._dropped_batches += len(self._pending)
        while self._pending:
            _, _, receipt = self._pending.popleft()
            if receipt is not None:
                receipt.set_result(False)

    def _invalidate_locked(self) -> None:
        self._generation += 1
        self._drop_pending_locked()
        self._generation_error = None

    def set_element(self, element_id: int, state: int, transition_ms: int = 0) -> None:
        self.set_elements((LightingCommand(element_id, state, transition_ms),))

    def set_elements(self, commands: Sequence[LightingCommand]) -> None:
        validated = tuple(
            command if isinstance(command, LightingCommand) else LightingCommand(**command)
            for command in commands
        )
        if len(validated) > len(LIGHTING_ELEMENT_IDS):
            raise ValueError("a lighting batch must contain at most eighteen commands")
        try:
            with self._lock:
                if self._closed or self._closing:
                    raise ConnectionError("lighting output is closed")
                self._enqueue_locked(validated)
        except BufferError as exc:
            self._external_fault(_lighting_failure_evidence(exc, stage="output_queue_overflow"))
            raise

    def submit_operator_batch(self, commands: Sequence[LightingCommand]) -> tuple[Future[bool], int]:
        """Bounded acceptance receipt; never blocks the event loop or asserts optical output."""
        frame = tuple(commands)
        if (not frame or len(frame) > len(LIGHTING_ELEMENT_IDS)
                or not all(isinstance(c, LightingCommand) for c in frame)
                or len({c.element_id for c in frame}) != len(frame)):
            raise ValueError("invalid operator lighting batch")
        receipt: Future[bool] = Future()
        with self._lock:
            if self._closed or self._closing or self._fault_latched or self._generation_error is not None:
                raise ConnectionError("lighting output unavailable")
            # Operator commands cannot saturate the shared canonical writer.
            # Refuse before enqueue rather than turn backpressure into a fault.
            if len(self._pending) + int(self._in_flight) >= max(2, min(6, self._max_pending_batches - 1)):
                raise BufferError("lighting output busy")
            generation = self._generation
            self._enqueue_locked(frame, receipt)
        return receipt, generation

    def owner_generation(self) -> int:
        with self._lock:
            return self._generation

    def desired_frame(self) -> tuple[LightingCommand, ...]:
        with self._lock:
            return tuple(self._desired_commands.values())

    async def write_dark_frame(self, commands: Sequence[LightingCommand], *, wait_s: float) -> tuple[bool, int] | None:
        """Host-only receipt: (written, owner generation) or None if revoked."""
        frame = tuple(commands)
        if ({command.element_id for command in frame} != set(LIGHTING_ELEMENT_IDS)
                or len(frame) != len(LIGHTING_ELEMENT_IDS) or any(command.state for command in frame)):
            raise ValueError("expected a full dark frame")
        receipt: Future[bool] = Future()
        try:
            with self._lock:
                if self._closed or self._closing or self._fault_latched:
                    return None
                generation = self._generation
                self._enqueue_locked(frame, receipt)
        except BufferError as exc:
            self._external_fault(_lighting_failure_evidence(exc, stage="output_queue_overflow"))
            return None
        except ConnectionError:
            return (False, generation) if self.dark_receipt_current(generation) else None
        try:
            # A native write can still complete after timeout or cancellation;
            # don't cancel the writer's own receipt or arm a later cue.
            written = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(receipt)), wait_s)
        except TimeoutError:
            written = False
        return (written, generation) if self.dark_receipt_current(generation) else None

    def dark_receipt_current(self, generation: int) -> bool:
        with self._lock:
            return (generation == self._generation and self._guardian_write_allowed(())
                    and not (self._closed or self._closing or self._fault_latched))

    def clear_all(self, transition_ms: int = 0) -> None:
        commands = tuple(
            LightingCommand(element_id, 0, transition_ms)
            for element_id in LIGHTING_ELEMENT_IDS
        )
        with self._lock:
            if self._closed or self._closing:
                raise ConnectionError("lighting output is closed")
            self._invalidate_locked()
            self._enqueue_locked(commands)

    def invalidate_pending(self) -> None:
        with self._lock:
            if self._closing or self._closed or self._fault_latched:
                return
            self._invalidate_locked()

    def flush(self, timeout_s: float = 2.0) -> None:
        """Wait a bounded time for host writes; expose timeout or write failure."""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._condition:
            while self._pending or self._in_flight or self._draining:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("lighting output drain timed out")
                self._condition.wait(remaining)
            if self._generation_error is not None:
                raise ConnectionError("lighting serial write failed during drain")

    def reset_dark(self, timeout_s: float = 2.0) -> None:
        self.clear_all()
        self.flush(timeout_s)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return self.state.snapshot()

    def close(self, timeout_s: float = 2.0) -> None:
        with self._lock:
            if self._closed:
                # A timed-out close can be checked again after the blocked
                # transport write has returned.
                already_closed = True
            else:
                already_closed = False
                self._closing = True
                # The sole bounded terminal dark already attempted this failed
                # owner. An extra close-time write is not a new recovery and
                # starves durable release on a present-but-stalled CDC.
                from .lighting_role_recovery import terminal_settled
                terminal_done = (self._fault_latched and self._pending_recovery is None and not self._draining
                    and terminal_settled({"dark_recovery_attempts":self._dark_recovery_attempts,
                         "dark_recovery":self._dark_recovery,"pending_batches":len(self._pending),"in_flight":self._in_flight}))
                self._invalidate_locked()
                if not terminal_done:
                    self._enqueue_locked(tuple(LightingCommand(element_id, 0) for element_id in LIGHTING_ELEMENT_IDS))
        try:
            self.flush(timeout_s)
        finally:
            if not already_closed:
                with self._lock:
                    self._closed = True
                self._writer.shutdown(wait=False)

    def diagnostics(self) -> dict:
        with self._lock:
            output = {
                "state": self.state.snapshot(), "state_kind": "desired_targets",
                "generation": self._generation, "closed": self._closed,
                "pending_batches": len(self._pending), "in_flight": self._in_flight,
                "writer_draining": self._draining,
                "max_pending_batches": self._max_pending_batches,
                "submitted_batches": self._submitted_batches,
                "written_batches": self._written_batches,
                "dropped_batches": self._dropped_batches,
                "failed_batches": self._failed_batches,
                "overflow_batches": self._overflow_batches,
                "async_error": dict(self._last_async_error) if self._last_async_error else None,
                "last_failure": dict(self._last_async_error) if self._last_async_error else None,
                "first_failure": dict(self._first_failure) if self._first_failure else None,
                "dark_recovery_attempts": self._dark_recovery_attempts,
                "dark_recovery": dict(self._dark_recovery) if self._dark_recovery else None,
                "initial_dark_pending": self._required_dark_generation is not None,
                "output_ready": (self._guardian_write_allowed(())
                                 and not (self._closed or self._closing or self._fault_latched or self._generation_error is not None)),
                "generation_failed": self._fault_latched or self._generation_error is not None,
                "fault_latched": self._fault_latched,
                "firmware_acknowledged": False,
            }
        return {"backend": "serial", **self.adapter.diagnostics(), **output}
