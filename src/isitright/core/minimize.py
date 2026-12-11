"""Minimization: delta debugging over atoms, relative to the base world, re-validating each step.

Deterministic subjects shrink the whole world: first restrict to the collections that matter, then
ddmin the remaining atoms (dependent clusters leave together), then move changed values back toward
the base world. Live agents shrink the *mutation path* instead, since an agent only sees what it
queries (`minimize_path`). The shrinker spike (decision D2 in the 0.4 notes) found no gain from
Hypothesis's shrinker over this, so there is no optional Hypothesis pass.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, TypeVar

from isitright.core.constraints import ValidityStatus, ValidityTier
from isitright.core.entities import ModelError
from isitright.core.mutations import EditError, Mutation, World
from isitright.core.sequential import RateDecision, RateSprt, RateSprtConfig
from isitright.core.shown import surviving_path
from isitright.core.spec import WorldSpec
from isitright.core.world import Atom, State

Entry = TypeVar("Entry", bound=Hashable)


@dataclass(frozen=True)
class Reduction(Generic[Entry]):
    kept: list[Entry]
    attempts: int
    complete: bool


def ddmin(
    entries: Sequence[Entry], *, max_attempts: int, accepts: Callable[[list[Entry]], bool]
) -> Reduction[Entry]:
    """Remove chunks while the caller confirms the smaller list still reproduces."""
    kept = list(entries)
    attempts = 0
    granularity = 2
    exhausted = False
    while kept:
        if attempts >= max_attempts:
            exhausted = True
            break
        chunk_size = math.ceil(len(kept) / granularity)
        removed = False
        for start in range(0, len(kept), chunk_size):
            if attempts >= max_attempts:
                exhausted = True
                break
            removal = set(kept[start : start + chunk_size])
            trial = [entry for entry in kept if entry not in removal]
            attempts += 1
            if accepts(trial):
                kept = trial
                removed = True
                granularity = max(2, granularity - 1)
                break
        if exhausted:
            break
        if removed:
            continue
        if granularity >= len(kept):
            break
        granularity = min(len(kept), granularity * 2)
    return Reduction(kept, attempts, not exhausted)


LOST_TIER = "the minimal world is not DOMAIN_VALIDATED, and the world found is"
"""Why a live finding stays on the searched world rather than a smaller, weaker one."""


@dataclass(frozen=True)
class MinimizeResult:
    world: World
    atoms_before: int
    """Atoms of the whole world found; ``atoms_after`` counts the whole minimized one."""
    atoms_after: int
    attempts: int
    complete: bool
    changed_atoms: int
    """Atoms of the minimized world that differ from the base world."""
    kept_domain_tier: bool = False
    """The world found is domain-validated, and something was left in it to keep it so."""


def domain_tier_of(
    spec: WorldSpec, found: World, base: State | None
) -> Callable[[World], bool] | None:
    """None when the world found is not domain-validated; else whether a reduction of it still is.

    A reduction removes and reverts things, and each of those is a difference a rule has to cover
    too, so a smaller world can be weaker evidence than the one found. ``base`` is None when the
    world found is the original data, which the reductions are then compared with."""
    original = found.state if base is None else base

    def validated(world: World) -> bool:
        path = surviving_path(found.path, world, base)
        tiers = spec.validate_shown(original, world.state, path).tiers
        return ValidityTier.DOMAIN_VALIDATED in tiers

    return validated if validated(found) else None


def keeping_tier(
    spec: WorldSpec, found: World, base: State | None, reproduces: Callable[[World], bool]
) -> Callable[[World], bool]:
    """``reproduces`` for a reducer that works beside `minimize_world`: when the world found is
    domain-validated, a smaller world also has to stay so."""
    validated = domain_tier_of(spec, found, base)
    if validated is None:
        return reproduces
    return lambda world: validated(world) and reproduces(world)


def minimize_world(
    spec: WorldSpec,
    world: World,
    base: State | None,
    reproduces: Callable[[World], bool],
    *,
    referenced: Iterable[str] | None = None,
    max_attempts: int = 500,
) -> MinimizeResult:
    """Shrink a disagreeing world. ``reproduces`` must re-run both sides and re-compare.

    Every trial is re-validated with the spec before ``reproduces`` is called. ``referenced`` names
    the collections the programs read; others are removed first if the disagreement survives.

    A domain-validated world stays domain-validated: rows no rule covers the removal of are not
    offered for removal, and a trial that would lose the tier is refused. Stronger evidence is
    preferred to a smaller reproducer. Other worlds are minimized without that condition.
    """
    attempts = 0

    undetermined = False
    keeps_tier = domain_tier_of(spec, world, base)
    held = False

    def valid_and_reproduces(state: State) -> bool:
        nonlocal undetermined, held
        trial = World(state, world.response_edits, world.timers, world.path)
        status = spec.validate_world(state, world.path).status
        if status is not ValidityStatus.VALID:
            undetermined = undetermined or status is ValidityStatus.INDETERMINATE
            return False
        if keeps_tier is not None and not keeps_tier(trial):
            held = True
            return False
        return reproduces(trial)

    fixed: set[str] = set()  # collections whose rows must stay
    if keeps_tier is not None:
        fixed = {c for c in world.state.collections if not spec.covers_removal(c)}
        held = any(world.state.entities(c) for c in fixed)

    state = world.state
    names = None if referenced is None else set(referenced)
    atoms_before = state.size()  # the whole world, as ``atoms_after`` counts it
    complete = True
    if names is not None:
        drop = [a for a in state.atoms() if a[0] not in names and a[0] not in fixed]
        if drop:
            attempts += 1
            trial = state.without(_closure(spec, state, drop))
            if valid_and_reproduces(trial):
                state = trial
    units = [a for a in state.atoms() if a[0] not in fixed]

    def accepts(kept: list[Atom]) -> bool:
        nonlocal attempts
        attempts += 1
        dropped = [a for a in units if a not in set(kept)]
        return valid_and_reproduces(state.without(_closure(spec, state, dropped)))

    reduction = ddmin(units, max_attempts=max_attempts, accepts=accepts)
    complete = reduction.complete
    dropped = [a for a in units if a not in set(reduction.kept)]
    state = state.without(_closure(spec, state, dropped))
    if base is not None:
        state, extra = _revert_toward_base(
            state, base, valid_and_reproduces, max_attempts - attempts
        )
        attempts += extra
    final = World(state, world.response_edits, world.timers, world.path)
    return MinimizeResult(
        final,
        atoms_before,
        state.size(),
        attempts + reduction.attempts,
        complete and not undetermined,  # a world not shown invalid may have been a smaller answer
        changed_atoms(state, base),
        held,
    )


def _closure(spec: WorldSpec, state: State, atoms: Iterable[Atom]) -> set[Atom]:
    out: set[Atom] = set()
    for atom in atoms:
        try:
            out |= spec.schema.cluster(state, atom)
        except ModelError:  # pragma: no cover - unknown collection, remove only the atom
            out.add(atom)
    return out


def changed_atoms(state: State, base: State | None) -> int:
    """Atoms of ``state`` that differ from ``base`` (all of them when there is no base)."""
    if base is None:
        return state.size()
    return sum(
        1
        for collection, rows in state.collections.items()
        for entity in rows
        if entity not in base.entities(collection)
    )


def _revert_toward_base(
    state: State,
    base: State,
    accepts: Callable[[State], bool],
    budget: int,
) -> tuple[State, int]:
    """Put changed entities, then changed fields, back to their base values where it still holds."""
    tried = 0
    for collection in list(state.collections):
        key = state.keys[collection]
        originals = {e[key]: e for e in base.entities(collection)}
        for entity in list(state.entities(collection)):
            original = originals.get(entity[key])
            if original is None or original == entity or tried >= budget:
                continue
            for name in sorted(set(entity) | set(original)):
                if entity.get(name) == original.get(name) or tried >= budget:
                    continue
                reverted = dict(entity)
                if name in original:
                    reverted[name] = original[name]
                else:
                    reverted.pop(name, None)
                rows = [reverted if e is entity else e for e in state.entities(collection)]
                trial = state.evolve({collection: rows})
                tried += 1
                if accepts(trial):
                    state, entity = trial, reverted
    return state, tried


def minimize_path(
    base: World,
    path: Sequence[Mutation],
    reproduces: Callable[[World], bool],
) -> tuple[World, bool, int]:
    """Drop mutations that the divergence does not need (for live agents). Returns the world,
    whether the path is minimal, and the number of trials."""
    kept = list(path)
    trials = 0
    changed = True
    while changed and len(kept) > 1:
        changed = False
        for i in range(len(kept)):
            candidate = kept[:i] + kept[i + 1 :]
            try:
                world = _replay_path(base, candidate)
            except EditError:
                continue
            trials += 1
            if reproduces(world):
                kept, changed = candidate, True
                break
    return _replay_path(base, kept), True, trials


def _replay_path(base: World, path: Sequence[Mutation]) -> World:
    world = World(base.state, base.response_edits, base.timers, ())
    for mutation in path:
        world = world.apply(mutation)
    return world


# --- noise-tolerant minimization of a mutation path -----------------------------------------


class NoisyStatus(StrEnum):
    MINIMIZED = "MINIMIZED"
    NOT_REPRODUCED = "NOT_REPRODUCED"
    """The full path did not show a failure rate above the reference: nothing to minimize."""
    INCONSISTENT = "INCONSISTENT"
    """Some step stayed between the boundaries, or the full path could not be run at all: the
    path is returned unminimized."""
    OUT_OF_RUNS = "OUT_OF_RUNS"


_NOT_RUN = {
    "INDETERMINATE_WORLD": "the validity of the full path could not be established",
    "INVALID_WORLD": "the full path is not a valid world",
    "NOT_APPLICABLE": "the edits of the full path do not apply",
}
"""Why the full path was not run: nothing was executed, so nothing is said of its failure rate."""

MAX_UNJUDGED_IN_A_ROW = 5
"""Runs of one subset in a row that give no judgment before the subset is given up."""


@dataclass(frozen=True)
class NoisyStep:
    kept: tuple[int, ...]
    decision: str
    runs: int
    """Judged runs: the observations of the test."""
    bad: int
    unjudged: int = 0
    """Runs that used the budget and were not observations."""


@dataclass(frozen=True)
class NoisyMinimization:
    """A path minimized through noise. ``minimal`` is claimed only with the evidence behind it."""

    path: tuple[Mutation, ...]
    minimal: bool
    status: NoisyStatus
    runs: int
    steps: tuple[NoisyStep, ...]
    confidence: dict[str, object]
    note: str


class _OutOfRuns(Exception):
    pass


class _Inconsistent(Exception):
    pass


def minimize_path_noisy(
    base: World,
    path: Sequence[Mutation],
    run: Callable[[World], bool | None],
    *,
    config: RateSprtConfig | None = None,
    max_runs: int = 400,
    valid: Callable[[World], ValidityStatus] | None = None,
    spent: Callable[[], bool] | None = None,
) -> NoisyMinimization:
    """Delta debugging over the mutations of a path, each step judged by repeated runs.

    ``run(world)`` runs the subject once and returns whether it failed, or None when the run
    could not be judged. An unjudged run counts toward ``max_runs`` and is no observation of the
    test; a subset with too few judged runs is undecided, so nothing is said about it. ``spent``
    says that the budget refused the run just asked for: it did not happen. A subset whose world
    ``valid`` does not call VALID is not run: it is not a candidate, like one whose edits no
    longer apply. An INDETERMINATE one was not shown invalid, so minimality is not claimed.
    A subset of the path
    *reproduces* when a Bernoulli SPRT finds its failure rate above the reference rate (the noise
    floor of the unperturbed world); it does *not* when the test accepts the reference rate. A
    subset that stays between the boundaries within the test's run cap makes the evidence
    inconsistent, and the unminimized path is returned. A smaller path is accepted only after such
    a test said so, so the result is never a path that was not seen to fail. Minimality is claimed
    only when every single removal from the result was tested and did not reproduce.

    The error bounds in ``confidence`` hold for the simple alternative the test states (the failure
    rate ``effect``) and are union bounds over the tests made: a subset wrongly judged to
    reproduce has probability at most ``alpha`` per test, and one wrongly judged not to reproduce at
    most ``beta`` per test.
    """
    cfg = config or RateSprtConfig()
    original = tuple(path)
    cache: dict[tuple[int, ...], RateDecision] = {}
    steps: list[NoisyStep] = []
    used = 0
    starved = False
    undetermined: set[tuple[int, ...]] = set()

    def judge(indexes: tuple[int, ...]) -> RateDecision:
        nonlocal used, starved
        if indexes in cache:
            return cache[indexes]
        try:
            world = _replay_path(base, [original[i] for i in indexes])
        except EditError:  # a later mutation needs what a dropped one made: not a candidate
            cache[indexes] = RateDecision.NOT_ABOVE
            steps.append(NoisyStep(indexes, "NOT_APPLICABLE", 0, 0))
            return RateDecision.NOT_ABOVE
        if valid is not None:
            status = valid(world)
            if status is not ValidityStatus.VALID:
                cache[indexes] = RateDecision.NOT_ABOVE
                if status is ValidityStatus.INDETERMINATE:
                    undetermined.add(indexes)
                    steps.append(NoisyStep(indexes, "INDETERMINATE_WORLD", 0, 0))
                else:
                    steps.append(NoisyStep(indexes, "INVALID_WORLD", 0, 0))
                return RateDecision.NOT_ABOVE
        test = RateSprt(cfg)
        decision: RateDecision | None = None
        unjudged = streak = 0
        label = ""
        try:
            while decision is None:
                if used >= max_runs:
                    raise _OutOfRuns
                observed = run(world)
                if spent is not None and spent():
                    raise _OutOfRuns
                used += 1
                if observed is None:
                    unjudged += 1
                    streak += 1
                else:
                    streak = 0
                    decision = test.add(observed)
                if decision is None and (
                    streak >= MAX_UNJUDGED_IN_A_ROW or test.runs + unjudged >= cfg.max_runs
                ):
                    decision = RateDecision.UNDECIDED
                    if unjudged:
                        starved = True
                        label = "INSUFFICIENT_JUDGED"
        except _OutOfRuns:  # what the step used stays in the record
            steps.append(NoisyStep(indexes, "OUT_OF_RUNS", test.runs, test.bad, unjudged))
            raise
        cache[indexes] = decision
        steps.append(NoisyStep(indexes, label or decision.value, test.runs, test.bad, unjudged))
        return decision

    def unminimized(status: NoisyStatus, note: str) -> NoisyMinimization:
        return NoisyMinimization(
            original, False, status, used, tuple(steps), _confidence(cfg, steps), note
        )

    full = tuple(range(len(original)))
    try:
        first = judge(full)
        not_run = next(
            (s.decision for s in steps if s.kept == full and s.decision in _NOT_RUN), None
        )
        if not_run is not None:
            return unminimized(
                NoisyStatus.INCONSISTENT,
                f"{_NOT_RUN[not_run]}, so nothing was run: returned unminimized",
            )
        if first is not RateDecision.ABOVE:
            return unminimized(
                NoisyStatus.NOT_REPRODUCED
                if first is RateDecision.NOT_ABOVE
                else NoisyStatus.INCONSISTENT,
                "too few runs of the full path could be judged: returned unminimized"
                if starved
                else "the full path did not show a failure rate above the reference with adequate "
                "evidence: returned unminimized",
            )

        def accepts(kept: list[int]) -> bool:
            decision = judge(tuple(sorted(kept)))
            if decision is RateDecision.UNDECIDED:
                raise _Inconsistent
            return decision is RateDecision.ABOVE

        reduction = ddmin(list(full), max_attempts=10 * len(full) ** 2 + 10, accepts=accepts)
    except _OutOfRuns:
        return unminimized(
            NoisyStatus.OUT_OF_RUNS, f"the run budget ({max_runs}) ended: returned unminimized"
        )
    except _Inconsistent:
        return unminimized(
            NoisyStatus.INCONSISTENT,
            "too few runs of a smaller path could be judged to say whether it reproduces: "
            "returned unminimized"
            if starved
            else "the evidence for a smaller path stayed between the boundaries: returned "
            "unminimized",
        )
    kept = tuple(sorted(reduction.kept))
    singles_tested = reduction.complete and all(
        tuple(i for i in kept if i != j) in cache for j in kept
    )
    minimal = (
        singles_tested
        and not undetermined
        and all(cache[tuple(i for i in kept if i != j)] is RateDecision.NOT_ABOVE for j in kept)
    )
    return NoisyMinimization(
        tuple(original[i] for i in kept),
        minimal,
        NoisyStatus.MINIMIZED,
        used,
        tuple(steps),
        _confidence(cfg, steps),
        "every single removal was considered and none gives a world that can be built, is valid "
        "and shows a failure rate above the reference"
        if minimal
        else "the result reproduces, but a candidate whose validity could not be established was "
        "skipped: minimality is not claimed"
        if undetermined
        else "the result reproduces, but not every single removal was tested: minimality is not "
        "claimed",
    )


def _confidence(cfg: RateSprtConfig, steps: Sequence[NoisyStep]) -> dict[str, object]:
    accepted = sum(s.decision == RateDecision.ABOVE.value for s in steps)
    rejected = sum(s.decision == RateDecision.NOT_ABOVE.value for s in steps)
    return {
        "test": "Bernoulli sequential probability ratio test per subset",
        "reference_failure_rate": cfg.reference,
        "alternative_failure_rate": cfg.effect,
        "alpha_per_test": cfg.alpha,
        "beta_per_test": cfg.beta,
        "tests_judged_to_reproduce": accepted,
        "tests_judged_not_to_reproduce": rejected,
        "bound_a_needed_mutation_was_dropped": round(min(1.0, accepted * cfg.alpha), 6),
        "bound_an_unneeded_mutation_was_kept": round(min(1.0, rejected * cfg.beta), 6),
        "bounds_hold_for": "the stated alternative failure rate; union bounds over the tests made",
    }
