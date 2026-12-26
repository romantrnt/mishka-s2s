"""Pure, non-clinical visual games. Input time is accepted monotonic time.

No transport, speech, user profile, diagnostic norms or inferred abilities.
A round is an explicit game parameter, not a developmental assessment.
"""
from dataclasses import dataclass, replace
import math
import random

from .game_content import GameChallenge, build_deck, normalize_band

BUTTONS = (1, 2, 3, 4)
EXIT_RECOGNITION_S = .50
EXIT_READY_S = 1.50
# Separate the previous frame from the first cue once per demonstration.
DEMONSTRATION_LEAD_IN_S = 0.45


def _exit_recognition_s(state: 'GameState') -> float:
    # Every hold-exit game uses the same 0.50 s hold recognition threshold so a
    # brief stray tap on 7 never interrupts audio or aborts an active round.
    return EXIT_RECOGNITION_S

@dataclass(frozen=True)
class GameSpec:
    game_id: str
    display_title: str
    instruction_phrase_id: str
    mechanic: str
    available: bool = True
    playable_buttons: tuple[int, ...] = BUTTONS

AVAILABLE_GAME_SPECS = (
    GameSpec('catch_light', 'Поймай огонёк', 'PHRASE_030', 'target'),
    GameSpec('visual_free_play', 'Свободный свет', 'PHRASE_037', 'free_play'),
    GameSpec('find_pair', 'Два огонька', 'PHRASE_031', 'pair'),
    GameSpec('press_together', 'Нажми вместе', 'PHRASE_032', 'simultaneous'),
    GameSpec('hold_light', 'Удержи огонёк', 'PHRASE_035', 'hold'),
    GameSpec('repeat_pattern', 'Повтори огоньки', 'PHRASE_040', 'sequence'),
)

# The legacy catalog remains a compatibility seam for existing visual callers.
# The direct chooser uses this explicit five-game order.
IMMERSIVE_GAME_SPECS = (
    GameSpec('free_lights', 'Живой свет', 'PHRASE_037', 'free_play', playable_buttons=tuple(range(1, 8))),
    GameSpec('quiz', 'Вопросы Мишки', 'PHRASE_020', 'quiz', playable_buttons=tuple(range(1, 8))),
    GameSpec('repeat_pattern', 'Повтори огоньки', 'PHRASE_040', 'sequence'),
    GameSpec('odd_one_out', 'Выбери лишнее', 'PHRASE_020', 'odd_one_out', playable_buttons=(1, 2, 3, 4, 5)),
    GameSpec('word_game', 'Игра в слова', 'PHRASE_020', 'voice', playable_buttons=()),
)

# Silent chooser slots reuse visual mechanics; handset UP keeps its catalogue.
ONHOOK_GAME_SPECS = (
    IMMERSIVE_GAME_SPECS[0],
    AVAILABLE_GAME_SPECS[0],
    IMMERSIVE_GAME_SPECS[2],
    AVAILABLE_GAME_SPECS[2],
    AVAILABLE_GAME_SPECS[3],
)
ALL_GAME_SPECS = (*IMMERSIVE_GAME_SPECS, *ONHOOK_GAME_SPECS)

@dataclass(frozen=True)
class GameState:
    game_id: str
    phase: str = 'playing'
    target: int = 1
    firefly_seen: tuple[int, ...] = ()
    held: tuple[int, ...] = ()
    round: int = 0
    rounds: int = 8
    last_sequence: int = -1
    last_time: float = 0.0
    round_generation: int = 0
    found: tuple[int, ...] = ()
    down_times: tuple[tuple[int, float], ...] = ()
    hold_ready: bool = False
    # Explicit engineering game duration, not an age/medical norm.
    hold_seconds: float = 1.0
    run_id: str = ""
    response_window_s: float = 18.0
    first_hint_s: float = 18.0
    hint_limit: int = 2
    hints_emitted: int = 0
    response_deadline: float | None = None
    hint_deadline: float | None = None
    timer_generation: int = 0
    pattern: tuple[int, ...] = (1, 2)
    demonstration_index: int = 0
    demonstration_on: bool = True
    demonstration_deadline: float | None = None
    # A passive reminder can show only the uncompleted suffix of a pattern.
    demonstration_resume_index: int = 0
    answer_index: int = 0
    age_band: str = '3-5'
    level: int = 0
    seed: int = 0
    word_opener: str = "кот"
    immersive: bool = False
    deck: tuple[GameChallenge, ...] = ()
    challenge_index: int = 0
    # Shared ordered-hint cursor; hints_emitted separately bounds timer repeats.
    challenge_attempts: int = 0
    wrong_attempts: int = 0
    narrowed_options: tuple[int, ...] = ()
    single_option_misses: int = 0
    seven_answer_generation: int | None = None
    seven_exit_down_at: float | None = None
    seven_exit_phase: str = 'idle'
    seven_exit_step: int = 0
    seven_gesture_generation: int = 0
    seven_overlap_paint_at: float | None = None
    # A legitimate next target seven can arrive before the preceding correct
    # key releases. This is a short-answer receipt, never a Back gesture.
    seven_overlap_answer: tuple[int, int, float] | None = None
    last_progress_button: int | None = None
    # Legacy serialized field; no active game may use short Back.
    short_back_to_menu: bool = False
    waiting_quiet_first_frame: bool = False
    # Set once at entry. Raising the handset must not replace the current puzzle.
    quiet_start: bool = False
    painted: tuple[int, ...] = ()
    hop_at: float | None = None
    previous_target: int | None = None
    previous_until: float = 0.0

@dataclass(frozen=True)
class GameTransition:
    state: GameState
    desired_buttons: tuple[int, ...]
    status: str
    feedback_id: str | None = None
    completed: bool = False
    speech_text: str | None = None
    wave_origin: int | None = None


def current_challenge(state: GameState) -> GameChallenge | None:
    if state.game_id not in {'quiz', 'odd_one_out'} or not state.deck:
        return None
    return state.deck[state.challenge_index % len(state.deck)]


def game_answer_buttons(state: GameState, *, include_narrowed: bool = True) -> tuple[int, ...]:
    """Answers stay contextual during their prompt, including physical 5 and 7."""
    challenge = current_challenge(state)
    if challenge is not None:
        if include_narrowed and state.narrowed_options:
            return state.narrowed_options
        return tuple(button for button, _ in challenge.options)
    if state.game_id == 'free_lights':
        return next((spec.playable_buttons for spec in IMMERSIVE_GAME_SPECS if spec.game_id == 'free_lights'), BUTTONS)
    if state.game_id == 'word_game' or state.phase == 'completed':
        return ()
    if state.quiet_start and state.game_id in {'catch_light', 'find_pair', 'press_together'}:
        return BUTTONS if state.age_band == '1-3' else tuple(range(1, 8))
    if state.game_id == 'repeat_pattern' and state.immersive:
        return BUTTONS if state.age_band == '1-3' else tuple(range(1, 8))
    return BUTTONS


def _light_pair(state: GameState) -> tuple[int, int]:
    if not state.quiet_start:
        return state.target, BUTTONS[(BUTTONS.index(state.target) + 1) % len(BUTTONS)]
    # Prior successful rounds survive navigation in this visit. A returned
    # player should not have to repeat the teaching sequence every time.
    step = max(state.round, state.level)
    if state.age_band != '1-3' and step >= 6:
        # Start with six reaches that introduce keys 5–7. Then include every
        # unordered alternative: 21 pairs, not the same six forever.
        from itertools import combinations
        cycle, index = divmod(step - 6, 21)
        adjacent = [(5, 7), (6, 7)]  # neighbours on the paw, not numeric order
        other = [(2, 5), (3, 6), (4, 7), (1, 7)]
        rng = random.Random(state.seed + 101 * cycle)
        rng.shuffle(adjacent)
        rng.shuffle(other)
        entry = (adjacent[0], other[0], other[1], adjacent[1], other[2], other[3])
        remaining = [pair for pair in combinations(range(1, 8), 2) if pair not in entry]
        rng.shuffle(remaining)
        # Disjoint groups also prevent an exact repeat across the cycle seam.
        return (*entry, *remaining)[index]
    if state.game_id == 'press_together':
        # Start with neighbouring pairs (two fingers, no speed limit), then
        # introduce wider two-hand reaches. The youngest path stays adjacent.
        adjacent = ((1, 2), (3, 4), (2, 3))
        if state.age_band == '1-3':
            # All three familiar neighbouring reaches stay exactly the same;
            # the first teaching cycle is fixed. Subsequent cycles shuffle
            # their order, never their distance, duration or overlap rule.
            cycle, index = divmod(step, len(adjacent))
            def order(number):
                pairs = list(adjacent)
                if number:
                    random.Random(state.seed + 101 * number).shuffle(pairs)
                return pairs
            pairs = order(cycle)
            # Swapping the first two preserves the raw last pair, so the
            # previous seam is computable without replaying older cycles.
            if cycle and pairs[0] == order(cycle - 1)[-1]:
                pairs[0], pairs[1] = pairs[1], pairs[0]
            return pairs[index]
        distant = ((1, 3), (2, 4), (1, 4))
        chords = adjacent + distant
        cycle, index = divmod(step, len(chords))
        if not cycle:
            return chords[index]
        # The child has learned the six two-key reaches. Give them each once
        # in a varied later cycle, with an adjacent opening and a separated
        # final pair so the same challenge cannot repeat across a seam.
        first = adjacent[cycle % len(adjacent)]
        rng = random.Random(state.seed + 101 * cycle)
        last = rng.choice(distant)
        middle = [pair for pair in chords if pair not in {first, last}]
        rng.shuffle(middle)
        return (first, *middle, last)[index]
    # Two separated islands first. Then cover every pair once per set.
    pairs = [(1, 3), (2, 4), (1, 4), (2, 3), (3, 4), (1, 2)]
    cycle, index = divmod(step, len(pairs))
    if cycle:
        rng = random.Random(state.seed + 101 * cycle)
        rng.shuffle(pairs)
        # Alternate the kind of pair at the seam so it never repeats.
        first = next(i for i, (a, b) in enumerate(pairs) if b - a > 1)
        pairs[0], pairs[first] = pairs[first], pairs[0]
        last = next(i for i, (a, b) in enumerate(pairs) if b - a == 1)
        pairs[-1], pairs[last] = pairs[last], pairs[-1]
    return pairs[index]


def _firefly_choices(state: GameState) -> tuple[tuple[int, ...], tuple[int, ...]]:
    keys = game_answer_buttons(state)
    seen = tuple(b for b in state.firefly_seen if b in keys)
    remaining = tuple(b for b in keys if b not in seen and b not in (state.target, state.previous_target))
    if not remaining:
        seen = ()
        remaining = tuple(b for b in keys if b not in (state.target, state.previous_target))
    return remaining, seen


def _next_firefly(state: GameState, count: int) -> tuple[int, tuple[int, ...]]:
    choices, seen = _firefly_choices(state)
    # First-time teaching retains a simple walk across the introductory keys.
    level = max(state.level + 1, count)
    keys = game_answer_buttons(state)
    target = keys[level] if level < len(keys) and keys[level] in choices else None
    if target is None:
        target = random.Random(state.seed + level * 101).choice(choices)
    return target, (*seen, target)


def desired_buttons(state: GameState) -> tuple[int, ...]:
    challenge = current_challenge(state)
    if challenge is not None and state.phase in {'awaiting_prompt', 'playing'}:
        return game_answer_buttons(state)
    if state.game_id in {'free_lights', 'word_game'}:
        # The free-light ripple owns its frames; key releases must not clear it.
        return ()
    if state.phase == 'demonstrate':
        return (state.pattern[state.demonstration_index],) if state.demonstration_on else ()
    if state.phase != 'playing':
        return ()
    if state.game_id == 'repeat_pattern':
        return game_answer_buttons(state)
    if state.game_id == 'visual_free_play':
        return tuple(button for button in state.held if button in BUTTONS)
    if state.game_id in {'find_pair', 'press_together'}:
        pair = _light_pair(state)
        return tuple(button for button in pair if button not in state.found)
    return (state.target,)


def start(game_id: str, *, sequence: int, now: float, selection_button: int, held_buttons: tuple[int, ...] = (), run_id: str = "",
          response_window_s: float = 18., first_hint_s: float = 18., hint_limit: int = 2,
          age_band: str = '3-5', level: int = 0, seed: int = 0, immersive: bool = False,
          quiet_start: bool = False) -> GameState:
    if game_id not in {spec.game_id for spec in (*AVAILABLE_GAME_SPECS, *IMMERSIVE_GAME_SPECS)}:
        raise ValueError('unavailable game')
    if not math.isfinite(now):
        raise ValueError('invalid game clock')
    # Entry preserves actual held keys, but never invents gameplay down times.
    # Each inherited key must be released and freshly pressed in this game.
    immersive = immersive or game_id in {'free_lights', 'quiz', 'odd_one_out', 'word_game'}
    # Even reserved physical keys must be tracked for an actually solo exit.
    allowed = tuple(range(1, 8))
    held = tuple(sorted({button for button in (*held_buttons, selection_button)
                         if type(button) is int and button in allowed}))
    state = GameState(game_id, held=held, last_sequence=sequence, last_time=now,
                      run_id=run_id, response_window_s=response_window_s, first_hint_s=first_hint_s,
                      hint_limit=hint_limit, age_band=normalize_band(age_band),
                      level=max(0, int(level)), seed=int(seed), immersive=immersive,
                      quiet_start=quiet_start and immersive)
    if game_id in {'quiz', 'odd_one_out'}:
        deck = build_deck(game_id, state.age_band, seed=state.seed)
        if not deck:
            raise ValueError('game has no challenges')
        return replace(state, phase='awaiting_prompt', deck=deck, challenge_index=state.level % len(deck))
    if game_id == 'catch_light' and state.quiet_start:
        # Returning players start on a seeded target instead of always firing
        # the same initial key. First-time teaching still starts with one.
        target = (random.Random(state.seed + state.level * 101).choice(game_answer_buttons(state))
                  if state.level else state.target)
        state = replace(state, target=target, firefly_seen=(target,))
    if game_id == 'repeat_pattern':
        return replace(state, phase='instruction', rounds=3)
    if game_id == 'word_game':
        return replace(state, phase='awaiting_prompt')
    return arm_wait(state, now)


def _progress(state: GameState) -> GameTransition:
    count = state.round + 1
    complete = count >= state.rounds and not state.immersive
    firefly = state.quiet_start and state.game_id == 'catch_light'
    target, seen = (_next_firefly(state, count) if firefly
                    else (BUTTONS[count % len(BUTTONS)], state.firefly_seen))
    # Show the first-time player that the game continues after their first catch.
    # Each moved light waits indefinitely. There is no speed requirement.
    delay = {'1-3': 4.5, '4-5': 3.5}.get(state.age_band, 2.8)
    hop_at = state.last_time + delay if firefly and (count == 1 or count >= len(BUTTONS)) else None
    state = replace(state, round=count, round_generation=state.round_generation + 1,
                    target=target, firefly_seen=seen, hop_at=hop_at, previous_target=None, previous_until=0.,
                    phase='completed' if complete else 'playing',
                    found=(), down_times=(), hold_ready=False, hints_emitted=0,
                    level=state.level + int(state.immersive))
    state = (begin_demonstration(state, state.last_time)
             if state.game_id == 'repeat_pattern' and not complete else arm_wait(state, state.last_time))
    return GameTransition(state, desired_buttons(state), 'completed' if complete else 'progress',
                          'PHRASE_028' if complete else None, complete)


def _narrow_challenge_options(state: GameState, challenge: GameChallenge, wrong_button: int) -> tuple[int, ...]:
    """Narrow >3 challenge options to 3 on 1st miss; highlight answer after >=3 real misses."""
    options = tuple(b for b, _ in challenge.options)
    if state.game_id not in {'quiz', 'odd_one_out'}:
        return state.narrowed_options
    if state.wrong_attempts >= 2:
        return (challenge.answer,)
    if state.narrowed_options or len(options) <= 3:
        return state.narrowed_options
    wrong_candidates = tuple(b for b in options if b != challenge.answer and b != wrong_button)
    if len(wrong_candidates) < 2:
        wrong_candidates = tuple(b for b in options if b != challenge.answer)
    offset = (state.seed + state.challenge_index + wrong_button) % len(wrong_candidates)
    picked = (wrong_candidates[offset], wrong_candidates[(offset + 1) % len(wrong_candidates)])
    return tuple(sorted({challenge.answer, *picked}))


def _answer_challenge(state: GameState, button: int) -> GameTransition:
    challenge = current_challenge(state)
    if button != challenge.answer:
        narrowed = _narrow_challenge_options(state, challenge, button)
        if state.game_id in {'quiz', 'odd_one_out'} and state.wrong_attempts >= 2:
            hint = 'Посмотри на огонёк — попробуй нажать эту кнопку!'
        elif (state.game_id == 'quiz' and challenge.display == 'digits'
              and len(narrowed) == 3 and state.challenge_attempts >= 1):
            hint = 'Осталось три огонька — выбери правильную цифру.'
        elif state.game_id == 'odd_one_out' and state.challenge_attempts >= 1:
            outsider = next((text for b, text in challenge.options if b == challenge.answer), '')
            if challenge.display == 'colors':
                from .game_content import COLORS
                color_name = dict(COLORS).get(challenge.answer, '')
                hint = (f'Лишний вариант — {outsider}, это {color_name} огонёк.'
                        if outsider and color_name else (challenge.hints[-1] if challenge.hints else challenge.prompt))
            else:
                hint = (f'Лишний вариант — {outsider}, нажми кнопку {challenge.answer}.'
                        if outsider else (challenge.hints[-1] if challenge.hints else challenge.prompt))
        else:
            hints = challenge.hints or ('Попробуем ещё раз. ' + challenge.prompt,)
            hint = hints[min(state.challenge_attempts, len(hints) - 1)]
        state = replace(state, phase='awaiting_prompt',
                        challenge_attempts=state.challenge_attempts + 1,
                        wrong_attempts=state.wrong_attempts + 1,
                        narrowed_options=narrowed,
                        single_option_misses=0,
                        response_deadline=None, hint_deadline=None,
                        timer_generation=state.timer_generation + 1)
        return GameTransition(state, desired_buttons(state), 'retry', speech_text=hint)
    count = state.round + 1
    complete = count >= state.rounds
    if complete:
        state = replace(state, round=count, level=state.level + 1,
                        round_generation=state.round_generation + 1,
                        challenge_attempts=0, hints_emitted=0,
                        wrong_attempts=0, narrowed_options=(), single_option_misses=0,
                        phase='completed', response_deadline=None, hint_deadline=None,
                        timer_generation=state.timer_generation + 1)
        return GameTransition(state, desired_buttons(state), 'completed',
                              feedback_id='PHRASE_028', completed=True)
    index = state.challenge_index + 1
    deck = state.deck
    if index >= len(deck):
        # Complete every question before repeating one. The stable order
        # also agrees with the cursor when re-entering mid-cycle.
        index = 0
    state = replace(state, round=count, level=state.level + 1,
                    round_generation=state.round_generation + 1, deck=deck,
                    challenge_index=index, challenge_attempts=0, hints_emitted=0,
                    wrong_attempts=0, narrowed_options=(), single_option_misses=0,
                    phase='awaiting_prompt', response_deadline=None, hint_deadline=None,
                    timer_generation=state.timer_generation + 1)
    return GameTransition(state, desired_buttons(state), 'progress',
                          feedback_id='PHRASE_022', speech_text=current_challenge(state).prompt)


def hold_exit_policy(state: GameState) -> bool:
    # Same gesture for every supported active game, even when seven is not
    # a possible gameplay answer (including legacy visual-engine callers).
    return True


def cancel_exit_gesture(state: GameState) -> GameState:
    return replace(state, seven_exit_down_at=None, seven_answer_generation=None,
        seven_exit_phase='idle', seven_exit_step=0, seven_overlap_paint_at=None,
        seven_overlap_answer=None,
        seven_gesture_generation=state.seven_gesture_generation + 1,
        timer_generation=state.timer_generation + 1)


def _apply_game_button(state: GameState, button: int, now: float,
                       held: set[int], down: dict[int, float], *,
                       contact_at: float | None = None) -> GameTransition:
    """Apply a validated in-game button press across all supported game mechanics."""
    if button not in game_answer_buttons(state):
        return GameTransition(state, desired_buttons(state), 'ignored')
    if state.game_id == 'free_lights':
        if state.quiet_start:
            state = replace(state, painted=tuple(sorted(set(state.painted) ^ {button})))
        return GameTransition(state, (), 'free_play', wave_origin=button)
    if state.game_id == 'visual_free_play':
        return GameTransition(state, desired_buttons(state), 'free_play')
    if state.game_id in {'quiz', 'odd_one_out'}:
        return _answer_challenge(state, button)
    if state.game_id == 'repeat_pattern':
        if button != state.pattern[state.answer_index]:
            state = begin_demonstration(state, now)
            return GameTransition(state, desired_buttons(state), 'sequence_retry')
        index = state.answer_index + 1
        if index == len(state.pattern):
            return _progress(state)
        # A correct step is genuine progress. The next step gets a full
        # age-policy wait window, not whatever remains of the previous one.
        state = arm_wait(replace(state, answer_index=index), now, reset_hints=False)
        return GameTransition(state, desired_buttons(state), 'sequence_partial')
    if state.game_id == 'find_pair':
        if state.quiet_start and button in state.found:
            # A white collected numeral is a marker, not another accepted answer.
            # Physical levels still belong to this same game; no progress or timer.
            return GameTransition(state, desired_buttons(state), 'pair_already_collected')
        if button not in desired_buttons(state):
            return GameTransition(state, desired_buttons(state), 'retry')
        state = replace(state, found=tuple(sorted(set(state.found) | {button})))
        if len(state.found) == 2:
            return _progress(state)
        state = arm_wait(state, now, reset_hints=False)
        return GameTransition(state, desired_buttons(state), 'pair_partial')
    if state.game_id == 'press_together':
        pair = set(desired_buttons(state))
        # Two observed down intervals must overlap; an extra wrong held key cannot score.
        if held == pair and pair <= down.keys():
            return _progress(state)
        return GameTransition(state, desired_buttons(state), 'waiting_overlap')
    if state.game_id == 'hold_light':
        return GameTransition(state, desired_buttons(state), 'holding' if button == state.target else 'retry')
    if button != state.target and not (state.quiet_start and state.game_id == 'catch_light'
                                       and button == state.previous_target
                                       and (now if contact_at is None else contact_at) <= state.previous_until):
        return GameTransition(replace(state, hop_at=None), desired_buttons(state), 'retry')
    return _progress(replace(state, last_progress_button=button)
                     if state.quiet_start and state.game_id == 'catch_light' else state)


def answer_by_voice(state: GameState, *, button: int, sequence: int, now: float) -> GameTransition:
    """A spoken answer has no physical down/up edge or seven-hold gesture."""
    if not math.isfinite(now) or now < state.last_time or sequence <= state.last_sequence:
        return GameTransition(state, desired_buttons(state), 'stale')
    if (state.game_id not in {'quiz', 'odd_one_out'} or state.phase != 'playing'
            or state.seven_exit_phase != 'idle' or type(button) is not int
            or button not in game_answer_buttons(state)):
        return GameTransition(state, desired_buttons(state), 'ignored')
    state = replace(state, last_sequence=sequence, last_time=now)
    return _apply_game_button(state, button, now, set(state.held), dict(state.down_times))


def _extra_chord_release(state: GameState, button: int, *, was_held: bool,
                         held: set[int], down: dict[int, float], paused: bool,
                         cancelled: bool, accepted_owner: bool) -> GameTransition | None:
    # The canonical ingress opts in only for an accepted same-owner release
    # and exactly the target pair physically remaining. The wrong key itself
    # never counts as a target. Preserve the actual fresh two down intervals.
    if (not accepted_owner or not was_held or paused or cancelled or
            not state.quiet_start or state.game_id != 'press_together' or
            state.phase != 'playing' or state.seven_exit_phase != 'idle'):
        return None
    pair = set(desired_buttons(state))
    if len(pair) == 2 and button not in pair and held == pair and pair <= down.keys():
        return _progress(state)
    return None


def _short_seven_successor(state: GameState, held: set[int]) -> bool:
    # Not a mixed sweep, an inherited chooser key, or a wrong seven.
    if not state.quiet_start or len(held) != 1 or 7 not in game_answer_buttons(state):
        return False
    if state.game_id == 'repeat_pattern':
        i = state.answer_index
        return (0 < i < len(state.pattern) and state.pattern[i] == 7
                and held == {state.pattern[i - 1]}
                # A reminder or prompt deliberately clears live down times.
                # A newly inherited hold is not the previous accepted answer.
                and held <= dict(state.down_times).keys())
    return (state.game_id == 'catch_light' and state.target == 7
            and state.round > 0 and state.last_progress_button is not None
            and held == {state.last_progress_button})


def advance(state: GameState, *, edge: str, button: int, sequence: int, now: float, paused: bool = False,
            cancelled: bool = False, allow_release_overlap: bool = False,
            allow_short_seven_overlap: bool = False) -> GameTransition:
    if (not math.isfinite(now) or now < state.last_time or sequence <= state.last_sequence
            or edge not in {'ButtonPressed', 'ButtonReleased', 'ButtonHeld', 'ButtonLongHeld'}):
        return GameTransition(state, desired_buttons(state), 'stale')
    state = replace(state, last_sequence=sequence, last_time=now)
    physical_buttons = tuple(range(1, 8))
    if state.phase == 'completed' or type(button) is not int or button not in physical_buttons:
        return GameTransition(state, desired_buttons(state), 'ignored')
    paused = paused or (state.phase != 'playing' and state.game_id != 'free_lights')
    held, down = set(state.held), dict(state.down_times)
    if state.seven_overlap_answer is not None and (paused or cancelled or
            (edge == 'ButtonPressed' and button != 7)):
        state = replace(state, seven_overlap_answer=None)
    if state.seven_exit_phase in {'pending', 'progress', 'ready'} and button != 7 and edge == 'ButtonPressed':
        # Any overlap permanently invalidates this particular seven gesture.
        # Keep seven physically held (cannot re-arm on duplicate presses), but
        # let the new gameplay edge follow the same path as an ordinary press.
        paint_at = state.seven_exit_down_at if state.game_id == 'free_lights' and state.seven_exit_phase == 'pending' else None
        state = replace(cancel_exit_gesture(state), seven_overlap_paint_at=paint_at)
    if button == 7 and hold_exit_policy(state):
        if edge == 'ButtonPressed':
            if button in held:
                return GameTransition(state, desired_buttons(state), 'held')
            # Track a fresh physical seven for an actual two-key chord; a
            # seven inherited from a menu or pressed during a prompt is not a move.
            pair_game = (not paused and state.quiet_start and state.game_id in {'find_pair', 'press_together'}
                         and 7 in desired_buttons(state))
            if pair_game:
                down[7] = now
            if held:
                # Seven was never solo. Releasing another key early does not
                # retroactively start an exit, nor may a held repeat re-arm it.
                short_answer = ((state.round_generation, state.answer_index, now)
                    if allow_short_seven_overlap and not paused and not cancelled
                    and _short_seven_successor(state, held) else None)
                held.add(button)
                state = replace(state, held=tuple(sorted(held)), down_times=tuple(sorted(down.items())),
                    seven_overlap_paint_at=now if state.game_id == 'free_lights' and not paused else None,
                    seven_overlap_answer=short_answer)
                if pair_game:
                    return _apply_game_button(state, 7, now, held, down)
                return GameTransition(state, desired_buttons(state), 'held')
            held.add(button)
            state = replace(state, held=tuple(sorted(held)), down_times=tuple(sorted(down.items())), seven_exit_down_at=now,
                seven_answer_generation=state.round_generation if not paused and 7 in game_answer_buttons(state) else None,
                seven_exit_phase='pending', seven_exit_step=0,
                seven_gesture_generation=state.seven_gesture_generation + 1,
                timer_generation=state.timer_generation + 1)
            return GameTransition(state, desired_buttons(state), 'exit_pending')
        if edge != 'ButtonReleased':
            return GameTransition(state, desired_buttons(state), 'held')
        started, answer_generation, phase = state.seven_exit_down_at, state.seven_answer_generation, state.seven_exit_phase
        was_held = button in held
        held.discard(button); actual_press = down.pop(button, None)
        paint_at = state.seven_overlap_paint_at
        short_answer = state.seven_overlap_answer
        state = replace(state, held=tuple(sorted(held)), down_times=tuple(sorted(down.items())),
                        seven_overlap_paint_at=None, seven_overlap_answer=None,
                        last_progress_button=None if state.last_progress_button == button else state.last_progress_button)
        if started is None:
            # Only a current, accepted sub-recognition contact. Seven did
            # not start solo, so no length of this hold can navigate Back.
            if (allow_short_seven_overlap and was_held and short_answer is not None
                    and not paused and not cancelled and state.seven_exit_phase == 'idle'
                    and short_answer[:2] == (state.round_generation, state.answer_index)
                    and now < short_answer[2] + _exit_recognition_s(state)
                    and (state.game_id == 'repeat_pattern' and 0 <= state.answer_index < len(state.pattern)
                         and state.pattern[state.answer_index] == 7
                         or state.game_id == 'catch_light' and
                         (state.target == 7 or state.previous_target == 7
                          and short_answer[2] <= state.previous_until))):
                return _apply_game_button(state, 7, now, held, down, contact_at=short_answer[2])
            chord = _extra_chord_release(state, button, was_held=was_held, held=held,
                                         down=down, paused=paused, cancelled=cancelled,
                                         accepted_owner=allow_release_overlap)
            if chord is not None:
                return chord
            # When seven was the first of two overlapping islands, the second
            # press cancelled exit. Still credit its fresh release in this round.
            if (not cancelled and not paused and actual_press is not None
                    and state.game_id == 'find_pair' and 7 in desired_buttons(state)):
                return _apply_game_button(state, 7, now, held, down)
            # Free paint has no scoring ambiguity: overlapping short taps may
            # still paint seven, but this timestamp can never authorize exit.
            if paint_at is not None and not cancelled and not paused and now < paint_at + _exit_recognition_s(state):
                return _apply_game_button(state, 7, now, held, down)
            return GameTransition(state, desired_buttons(state), 'released')
        state = cancel_exit_gesture(state)
        if phase == 'committed':
            return GameTransition(state, desired_buttons(state), 'released')
        if cancelled:
            return GameTransition(state, desired_buttons(state), 'exit_aborted')
        if not held and (phase == 'ready' or now >= started + EXIT_READY_S):
            return GameTransition(state, desired_buttons(state), 'exit_requested')
        if phase == 'pending' and now < started + _exit_recognition_s(state) and not paused and answer_generation == state.round_generation and 7 in game_answer_buttons(state):
            # Seven is recognized only on a short release, but a catch uses
            # the same admitted contact-time grace as the other six keys.
            # Keep scoring/next deadlines on the actual release boundary.
            return _apply_game_button(state, 7, now, held, down, contact_at=started)
        return GameTransition(state, desired_buttons(state), 'exit_aborted')
    if edge == 'ButtonReleased':
        was_held = button in held
        started = down.pop(button, None)
        held.discard(button)
        state = replace(state, held=tuple(sorted(held)), down_times=tuple(sorted(down.items())),
                        last_progress_button=None if state.last_progress_button == button else state.last_progress_button)
        if cancelled:
            return GameTransition(state, desired_buttons(state), 'released_cancelled')
        chord = _extra_chord_release(state, button, was_held=was_held, held=held,
                                     down=down, paused=paused, cancelled=cancelled,
                                     accepted_owner=allow_release_overlap)
        if chord is not None:
            return chord
        if not paused and state.game_id == 'hold_light' and button == state.target and started is not None:
            if now - started >= state.hold_seconds:
                return _progress(state)
            state = replace(state, hold_ready=False)
            return GameTransition(state, desired_buttons(state), 'early_release')
        return GameTransition(state, desired_buttons(state), 'released')
    if edge != 'ButtonPressed':
        started = down.get(button)
        if (not paused and state.game_id == 'hold_light' and button == state.target
                and started is not None and now - started >= state.hold_seconds and not state.hold_ready):
            state = replace(state, hold_ready=True)
            return GameTransition(state, desired_buttons(state), 'release_ready', 'PHRASE_036')
        return GameTransition(state, desired_buttons(state), 'held')
    if button in held:
        return GameTransition(state, desired_buttons(state), 'held')
    held.add(button)
    if not paused:
        down[button] = now
    state = replace(state, held=tuple(sorted(held)), down_times=tuple(sorted(down.items())))
    if paused:
        # Pause is not part of an active hold; no fabricated duration on resume.
        return GameTransition(replace(state, down_times=(), hold_ready=False), desired_buttons(state), 'paused')
    return _apply_game_button(state, button, now, held, down)


def pause(state: GameState) -> GameState:
    """Invalidate timing evidence while preserving actual down-edge guards."""
    return replace(state, down_times=(), hold_ready=False, response_deadline=None, hint_deadline=None, demonstration_deadline=None,
                   seven_overlap_paint_at=None, seven_overlap_answer=None, last_progress_button=None,
                   hop_at=None, previous_target=None, previous_until=0.,
                   timer_generation=state.timer_generation + 1)


def arm_wait(state: GameState, now: float, *, reset_hints: bool = True) -> GameState:
    if state.game_id == 'repeat_pattern' and state.phase in {'instruction','demonstrate'}:
        return begin_demonstration(state, now)
    count = 0 if reset_hints else state.hints_emitted
    timed = state.phase == 'playing' and state.game_id not in {'visual_free_play', 'free_lights'}
    return replace(state, hints_emitted=count,
        response_deadline=now + state.response_window_s if timed and state.game_id != 'word_game' else None,
        hint_deadline=now + state.first_hint_s if timed and count < state.hint_limit else None,
        timer_generation=state.timer_generation + 1)


def finish_prompt(state: GameState, now: float) -> GameTransition:
    """Only the owner of a terminal prompt should call this pure boundary."""
    if not math.isfinite(now) or now < state.last_time:
        return GameTransition(state, desired_buttons(state), 'stale')
    if state.phase == 'instruction' and state.game_id == 'repeat_pattern':
        state = begin_demonstration(replace(state, last_time=now), now)
        return GameTransition(state, desired_buttons(state), 'sequence_demonstration')
    if state.phase != 'awaiting_prompt':
        return GameTransition(state, desired_buttons(state), 'prompt_not_pending')
    state = arm_wait(replace(state, phase='playing', last_time=now), now, reset_hints=False)
    return GameTransition(state, desired_buttons(state), 'prompt_finished')


def next_deadline(state: GameState) -> float | None:
    if state.seven_exit_phase != 'idle':
        if state.seven_exit_phase in {'ready', 'committed'}:
            return None
        if state.seven_exit_step == 6:
            return state.seven_exit_down_at + EXIT_READY_S
        rec = _exit_recognition_s(state)
        return state.seven_exit_down_at + rec + state.seven_exit_step * (EXIT_READY_S - rec) / 6
    due = [x for x in (state.response_deadline, state.hint_deadline, state.demonstration_deadline, state.hop_at) if x is not None]
    if state.game_id == 'hold_light' and state.phase == 'playing' and not state.hold_ready:
        started = dict(state.down_times).get(state.target)
        if started is not None and state.target in state.held:
            due.append(started + state.hold_seconds)
    return min(due) if due else None


def timer_step(state: GameState, now: float) -> GameTransition:
    deadline = next_deadline(state)
    if deadline is None or now < deadline or now < state.last_time or not math.isfinite(now):
        return GameTransition(state, desired_buttons(state), 'timer_not_due')
    state = replace(state, last_time=max(state.last_time, now))
    if state.seven_exit_phase != 'idle':
        if state.held != (7,):
            state = cancel_exit_gesture(state)
            return GameTransition(state, desired_buttons(state), 'exit_aborted')
        elapsed = now - state.seven_exit_down_at
        ready = now >= state.seven_exit_down_at + EXIT_READY_S
        rec = _exit_recognition_s(state)
        step = 7 if ready else min(6, 1 + int(max(0.0, elapsed - rec) * 6 / (EXIT_READY_S - rec) + 1e-8))
        state = replace(state, seven_exit_phase='committed' if ready else 'progress', seven_exit_step=step,
                        timer_generation=state.timer_generation + 1)
        return GameTransition(state, (), 'exit_requested' if ready else 'exit_progress')
    if state.hop_at is not None and now >= state.hop_at:
        current = state.target
        state = replace(state, hop_at=None, timer_generation=state.timer_generation + 1)
        if not state.held:
            choices, seen = _firefly_choices(state)
            # A hop consumes a real visible target, including in the fairness bag.
            target = random.Random(state.seed + state.round * 997).choice(choices)
            state = replace(state, target=target, firefly_seen=(*seen, target),
                            previous_target=current, previous_until=now + .45)
        return GameTransition(state, desired_buttons(state), 'light_hop')
    if state.phase == 'demonstrate':
        if state.demonstration_on:
            state = replace(state, demonstration_on=False, demonstration_deadline=now + .3,
                            timer_generation=state.timer_generation + 1)
        elif state.demonstration_index + 1 < len(state.pattern):
            state = replace(state, demonstration_index=state.demonstration_index + 1,
                            demonstration_on=True, demonstration_deadline=now + .7,
                            timer_generation=state.timer_generation + 1)
        else:
            state = arm_wait(replace(state, phase='playing', demonstration_deadline=None,
                answer_index=state.demonstration_resume_index, demonstration_resume_index=0), now, reset_hints=False)
            return GameTransition(state, desired_buttons(state), 'sequence_input', 'PHRASE_042')
        return GameTransition(state, desired_buttons(state), 'sequence_demonstration')
    if state.game_id == 'hold_light' and not state.hold_ready:
        started = dict(state.down_times).get(state.target)
        if started is not None and state.target in state.held and now >= started + state.hold_seconds:
            state = replace(state, hold_ready=True, last_time=max(state.last_time, now),
                            timer_generation=state.timer_generation + 1)
            return GameTransition(state, desired_buttons(state), 'release_ready', 'PHRASE_036')
    # Expiring a response window never scores, lowers level or ends the game.
    expired = state.response_deadline is not None and now >= state.response_deadline
    hint = state.hint_deadline is not None and now >= state.hint_deadline
    count = state.hints_emitted + int(hint)
    state = replace(state, last_time=max(state.last_time, now),
        response_deadline=None if expired else state.response_deadline,
        hints_emitted=count,
        hint_deadline=(now + state.response_window_s if count < state.hint_limit else None)
                      if hint else state.hint_deadline,
        timer_generation=state.timer_generation + 1)
    if hint and state.game_id == 'word_game':
        state = replace(state, phase='awaiting_prompt', response_deadline=None, hint_deadline=None)
        return GameTransition(state, (), 'wait_hint', speech_text='Я рядом. Можно назвать слово. Чтобы закончить, удерживай стрелочку.')
    if hint and state.game_id in {'quiz', 'odd_one_out'}:
        challenge = current_challenge(state)
        hints = challenge.hints or ('Попробуем ещё раз. ' + challenge.prompt,)
        hint_text = hints[min(state.challenge_attempts, len(hints) - 1)]
        narrowed = state.narrowed_options
        if state.game_id == 'quiz' and not narrowed and hint_text.startswith('Осталось три огонька'):
            narrowed = _narrow_challenge_options(state, challenge, 0)
        state = replace(state, phase='awaiting_prompt', response_deadline=None, hint_deadline=None,
                        narrowed_options=narrowed,
                        challenge_attempts=state.challenge_attempts + 1)
        return GameTransition(state, desired_buttons(state), 'wait_hint', speech_text=hint_text)
    if hint and state.game_id == 'repeat_pattern':
        # Silence or slow movement is not a wrong answer. Demonstrate the
        # remaining lights, preserving every already-correct step. A genuine
        # wrong answer still takes the existing full-pattern retry path.
        state = begin_demonstration(state, now, resume_index=state.answer_index)
        return GameTransition(state, desired_buttons(state), 'sequence_demonstration', 'PHRASE_041')
    phrase = next(spec.instruction_phrase_id for spec in AVAILABLE_GAME_SPECS if spec.game_id == state.game_id) if hint else None
    return GameTransition(state, desired_buttons(state), 'wait_hint' if hint else 'response_window_elapsed', phrase)


def _quiet_pattern_prefix(pool: tuple[int, ...], seed: int, index: int) -> tuple[int, int]:
    # All ordered, distinct starter pairs; a fixed authored-size deck, seeded
    # per visit. Keep the original first draw and use every other pair before
    # returning to it. Each later cycle reshuffles the remaining pairs; its
    # first pair differs from the preceding cycle's last by construction.
    rng = random.Random(seed)
    first = rng.choice(pool)
    opening = (first, rng.choice(tuple(b for b in pool if b != first)))
    others = [(a, b) for a in pool for b in pool if a != b and (a, b) != opening]
    cycle, slot = divmod(index, len(others) + 1)
    random.Random(seed + 65537 * cycle).shuffle(others)
    return (opening, *others)[slot]


def begin_demonstration(state: GameState, now: float, *, resume_index: int | None = None) -> GameState:
    """Bounded demonstrations. The timings are UI choices, not age norms."""
    # The voice route may first own PHRASE_041 before showing the reminder.
    # That terminal restarts the pending demonstration via this same function.
    resume = (state.demonstration_resume_index if resume_index is None else resume_index)
    resume = resume if 0 < resume < len(state.pattern) else 0
    if resume:
        pattern = state.pattern
    elif state.immersive:
        pool = game_answer_buttons(state)
        cap = 3 if state.age_band == '1-3' else 5 if state.age_band == '4-5' else 7
        if state.quiet_start:
            # Grow the same tune by one light. After the age-specific cap,
            # begin a fresh two-light phrase. Mistakes replay the exact phrase.
            group, offset = divmod(state.round, cap - 1)
            length = 2 + offset
            # level-round is the number of genuinely completed rounds at
            # entry. It stays constant throughout this run, including retries
            # and partial reminders. A learned visit gets a fresh starter on
            # re-entry but still starts with two cues, not a difficult test.
            phrase_index = max(0, state.level - state.round) + group
            rng = random.Random(state.seed + phrase_index * 104729)
            pattern = list(_quiet_pattern_prefix(pool, state.seed, phrase_index))
            if phrase_index == 0:
                # Preserve the established initial seed stream for extension.
                rng.choice(pool)
                rng.choice(tuple(b for b in pool if b != pattern[0]))
        else:
            length = min(cap, 2 + state.level // 2)
            rng = random.Random(state.seed + state.level * 104729)
            pattern = []
        for _ in range(length - len(pattern)):
            choices = tuple(b for b in pool if not pattern or b != pattern[-1])
            pattern.append(rng.choice(choices))
        pattern = tuple(pattern)
    else:
        pattern = BUTTONS[:min(4, state.round + 2)]
    return replace(state, phase='demonstrate', pattern=pattern,
        demonstration_index=resume - 1, demonstration_on=False, demonstration_deadline=now + DEMONSTRATION_LEAD_IN_S,
        demonstration_resume_index=resume, answer_index=resume,
        response_deadline=None, hint_deadline=None, waiting_quiet_first_frame=False,
        timer_generation=state.timer_generation + 1, down_times=(), hold_ready=False)
