"""Search: propose worlds from mutators, validate, run, and stop at the budget.

One search serves deterministic and live subjects. Hints prioritize: hinted mutations are visited
first, and unhinted ones run on the budget that remains. Composition goes to depth two: for each
parent that did not itself disagree, proposals are regenerated from the parent's state, so a
second mutation can act on what the first created. The first valid disagreement is returned (or
all of them, when asked), with an account of what was spent and skipped.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from isitright.core.constraints import Validity, ValidityStatus
from isitright.core.hints import Hints
from isitright.core.mutations import (
    AddEntity,
    Candidate,
    EditError,
    Mutation,
    Mutator,
    World,
    stop_generation_when,
)
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import Budget

FIRST_LEVEL_SHARE = 0.5


class Verdict(StrEnum):
    AGREE = "AGREE"
    DISAGREE = "DISAGREE"
    ERROR = "ERROR"
    INCONCLUSIVE = "INCONCLUSIVE"
    """The comparison policy could not decide (never a counterexample)."""
    REJECTED = "REJECTED"
    """The host or the pack refused the world (a rule the core does not know)."""


@dataclass
class Evaluation:
    verdict: Verdict
    validity: Validity | None = None
    detail: Any = None
    reason: str = ""
    """Why a world was rejected or errored, for the accounting."""


@dataclass
class Finding:
    candidate: Candidate
    validity: Validity
    evaluation: Evaluation


@dataclass
class GroupAccount:
    candidates: int = 0
    executed: int = 0


class SkipReason(StrEnum):
    """Why a family has no admitted world in a search."""

    NOT_APPLICABLE = "not applicable"
    """It made no world although the hints it reads exist (nothing in the world or schema for it to
    act on), or every world it made was visited and refused."""
    NO_HINT = "no hint"
    """It made no world, and no hint of a kind it reads was given or harvested."""
    NOT_REACHED = "not reached"
    """It made worlds the search never visited, or the search stopped before asking it (a finding
    on the base world, or the budget spent while worlds were being built): the budget, the share
    kept for composed worlds or the first finding ended the search first."""
    ERROR = "error"
    """It raised on every world it was asked about and made nothing."""


@dataclass
class FamilyAccount:
    """What one family contributed. A world counts for the family of its last mutation."""

    proposals: int = 0
    """Worlds the family made (a mutation whose edits applied)."""
    attempted: int = 0
    """Of those, the worlds the search visited (duplicates of earlier worlds included)."""
    valid: int = 0
    executed: int = 0
    errors: int = 0
    """Times the family raised instead of proposing; the first message is ``first_error``."""
    first_error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "proposals": self.proposals,
            "attempted": self.attempted,
            "valid": self.valid,
            "executed": self.executed,
            "errors": self.errors,
            "first_error": self.first_error,
        }


@dataclass
class SearchResult:
    seed: int
    attempts: int = 0
    valid: int = 0
    executed: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    families_run: list[str] = field(default_factory=list)
    families_skipped: dict[str, str] = field(default_factory=dict)
    """Families with no admitted world, each with a ``SkipReason`` value."""
    family_coverage: dict[str, FamilyAccount] = field(default_factory=dict)
    parents_dropped: int = 0
    """Worlds that could have been composed from but were cut by ``max_parents``."""
    hint_overrides: list[dict[str, str]] = field(default_factory=list)
    groups: dict[str, GroupAccount] = field(
        default_factory=lambda: {"hinted": GroupAccount(), "unhinted": GroupAccount()}
    )
    hints_used: list[str] = field(default_factory=list)
    depth_reached: int = 0
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    strongest: Validity | None = None
    budget: Budget = field(default_factory=Budget)

    def reject(self, reason: str) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1

    def accounting(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "attempts": self.attempts,
            "valid_candidates": self.valid,
            "executed": self.executed,
            "rejected": dict(sorted(self.rejected.items())),
            "families_run": self.families_run,
            "families_skipped": self.families_skipped,
            "family_coverage": {
                name: account.to_json() for name, account in self.family_coverage.items()
            },
            "parents_dropped": self.parents_dropped,
            "hint_overrides": self.hint_overrides,
            "budget_by_group": {
                name: {"candidates": g.candidates, "executed": g.executed}
                for name, g in self.groups.items()
            },
            "hints_used": self.hints_used,
            "depth_reached": self.depth_reached,
            "notes": self.notes,
            "budget": self.budget.to_json(),
        }


Progress = Callable[[str], None]


def _created_atoms(parent: World) -> set[tuple[str, Any]]:
    """Atoms that the parent's own (last) mutation added to its state."""
    if not parent.path:
        return set()
    return {
        (edit.collection, edit.entity[parent.state.keys[edit.collection]])
        for edit in parent.path[-1].edits
        if isinstance(edit, AddEntity)
    }


def search(
    spec: WorldSpec,
    base: World,
    hints: Hints,
    mutators: Sequence[Mutator],
    evaluate: Callable[[Candidate, Validity], Evaluation],
    *,
    budget: Budget,
    seed: int = 0,
    depth: int = 2,
    stop_on_first: bool = True,
    compose_from: str = "agreeing",
    max_parents: int = 200,
    include_base: bool = False,
    validate: Callable[[World], Validity] | None = None,
    progress: Progress | None = None,
) -> SearchResult:
    """Visit candidate worlds in priority order until a finding or the budget.

    ``compose_from`` is ``agreeing`` (only parents that did not disagree) or ``all``.
    """
    rng = random.Random(seed)
    result = SearchResult(seed=seed, budget=budget)
    result.hints_used = [h.name for h in hints]
    result.hint_overrides = [dict(o) for o in hints.overrides]
    result.notes.extend(f"unsupported for generation: {t}" for t in spec.unsupported_patterns())
    seen = set() if include_base else {base.fingerprint()}
    check = validate or (lambda w: spec.validate_world(w.state, w.path))
    order = {m.family: i for i, m in enumerate(mutators)}
    coverage = {m.family: FamilyAccount() for m in mutators}
    result.family_coverage = coverage
    produced: set[str] = set()
    asked: set[str] = set()
    interrupted: set[str] = set()
    parents: list[Candidate] = []
    for mutator in mutators:  # a family's notes are those of this search
        notes = getattr(mutator, "limits_hit", None)
        if isinstance(notes, list):
            notes.clear()

    def proposals(parent: World, level: int) -> list[tuple[tuple[int, int, int, int], Candidate]]:
        """Proposals from a parent world, each with its priority (smaller is visited first)."""
        out: list[tuple[tuple[int, int, int, int], Candidate]] = []
        used = {name for earlier in parent.path for name in earlier.hints}
        made = _created_atoms(parent)
        for mutator in mutators:
            if not budget.can_attempt():  # building worlds costs time too: stop when it is spent
                break
            account = coverage[mutator.family]
            asked.add(mutator.family)
            mutations: list[Mutation] = []
            try:
                with stop_generation_when(lambda: not budget.can_attempt()):
                    for mutation in mutator.propose(spec, parent, hints):
                        mutations.append(mutation)
                        if not budget.can_attempt():
                            break
            except Exception as error:  # a family that cannot read this world: counted, noted
                account.errors += 1
                if account.first_error is None:
                    account.first_error = str(error) or type(error).__name__
            if not budget.can_attempt():  # spent while the family was building
                interrupted.add(mutator.family)
            for mutation in mutations:
                if not budget.can_attempt():  # spent while building: the rest is not applied
                    interrupted.add(mutator.family)  # also before the first one is applied
                    break
                produced.add(mutator.family)
                try:
                    child = parent.apply(mutation)
                except EditError:
                    result.reject("edit_not_applicable")
                    continue
                account.proposals += 1
                hinted = 0 if mutation.hints else 1
                # A second mutation that acts on what the first created, or that brings a hint
                # the path has not used yet, covers a new aspect of the task instead of repeating
                # the parent's; those come first within their hint group.
                acts = int(any(tuple(a) in made for a in mutation.atoms)) if level > 1 else 0
                novel = len(set(mutation.hints) - used) if level > 1 else 0
                priority = (hinted, -acts, -novel, order[mutator.family])
                out.append(
                    (priority, Candidate(child, "hinted" if hinted == 0 else "unhinted", level))
                )
        rng.shuffle(out)
        out.sort(key=lambda item: item[0])
        return out

    def visit(candidate: Candidate) -> bool:
        """Returns True when the search should stop."""
        if not budget.can_attempt():
            return True
        budget.attempt()
        result.attempts += 1
        result.groups[candidate.group].candidates += 1
        family = candidate.world.path[-1].family if candidate.world.path else "baseline"
        account = coverage.get(family)
        if account is not None:
            account.attempted += 1
        fingerprint = candidate.world.fingerprint()
        if fingerprint in seen:
            result.reject("duplicate_state")
            return False
        seen.add(fingerprint)
        validity = check(candidate.world)
        if validity.status is not ValidityStatus.VALID:
            result.reject(
                "validation_indeterminate"
                if validity.status is ValidityStatus.INDETERMINATE
                else "domain_constraint"
            )
            if validity.problems and len(result.errors) < 20:
                result.errors.append(validity.problems[0])
            if progress:
                progress("rejected")
            return False
        result.valid += 1
        if account is not None:
            account.valid += 1
        if family not in result.families_run:
            result.families_run.append(family)
        result.depth_reached = max(result.depth_reached, candidate.depth)
        evaluation = evaluate(candidate, validity)
        if evaluation.verdict is Verdict.REJECTED:
            result.reject(evaluation.reason or "rejected_by_host")
            if progress:
                progress("rejected")
            return False
        result.executed += 1
        if account is not None:
            account.executed += 1
        result.groups[candidate.group].executed += 1
        if evaluation.validity is not None:
            validity = evaluation.validity
        if result.strongest is None or len(validity.tiers) >= len(result.strongest.tiers):
            result.strongest = validity
        if progress:
            progress(
                {"AGREE": "agreement", "DISAGREE": "counterexample"}.get(
                    evaluation.verdict.value, "error"
                )
            )
        if evaluation.verdict is Verdict.DISAGREE:
            result.findings.append(Finding(candidate, validity, evaluation))
            if compose_from == "all" and candidate.depth < depth:
                parents.append(candidate)
            return stop_on_first
        if evaluation.verdict in (Verdict.ERROR, Verdict.INCONCLUSIVE):
            result.reject(evaluation.reason or evaluation.verdict.value.lower())
            return False
        if candidate.depth < depth:
            parents.append(candidate)
        return False

    stopped = False
    if include_base and visit(Candidate(base, "hinted", 0)):
        stopped = True
    # With composition on, single mutations get at most half of a finite attempt budget; the rest
    # is kept for second mutations, which single mutations alone could never reach.
    first_level_limit = (
        math.ceil(budget.attempts * FIRST_LEVEL_SHARE)
        if budget.attempts is not None and depth > 1
        else None
    )
    for _, candidate in [] if stopped else proposals(base, 1):
        if first_level_limit is not None and budget.spent_attempts >= first_level_limit:
            result.notes.append(
                f"single mutations stopped at {first_level_limit} attempts to leave budget for "
                "composed ones"
            )
            break
        if visit(candidate):
            stopped = True
            break
    level = 1
    while not stopped and level < depth and parents:
        level += 1
        dropped = max(0, len(parents) - max_parents)
        current, parents[:] = parents[:max_parents], []
        if dropped:
            result.parents_dropped += dropped
            result.notes.append(
                f"composed from {len(current)} of {len(current) + dropped} worlds at depth "
                f"{level}; {dropped} dropped by max_parents"
            )
        pending = [item for p in current for item in proposals(p.world, level)]
        pending.sort(key=lambda item: item[0])
        for _, candidate in pending:
            if visit(candidate):
                stopped = True
                break
    available = {h.kind for h in hints}
    for mutator in mutators:
        for limit in dict.fromkeys(getattr(mutator, "limits_hit", ())):
            result.notes.append(f"{mutator.family}: {limit}")
        if mutator.family in result.families_run:
            continue
        account = coverage[mutator.family]
        # ``needs``: the kinds a family cannot propose without (one of them is enough); a family
        # that does not say needs one of the kinds it reads, if it reads any. A missing kind is
        # known whether or not the search got to ask the family.
        needs = getattr(mutator, "needs", mutator.consumes)
        if mutator.family not in produced and account.errors:
            reason = SkipReason.ERROR
        elif mutator.family not in produced and needs and not needs & available:
            reason = SkipReason.NO_HINT
        elif mutator.family in interrupted or mutator.family not in asked:
            # the budget ended its building, or the search stopped before asking (at the base)
            reason = SkipReason.NOT_REACHED
        elif mutator.family not in produced:
            reason = SkipReason.NOT_APPLICABLE
        elif account.attempted < account.proposals:
            reason = SkipReason.NOT_REACHED
        else:
            reason = SkipReason.NOT_APPLICABLE
        result.families_skipped[mutator.family] = reason.value
    if not budget.can_attempt() and budget.exhausted:
        result.notes.append(f"stopped at the {budget.exhausted} budget")
    elif stopped and result.findings:
        result.notes.append("stopped at the first valid disagreement")
    return result
