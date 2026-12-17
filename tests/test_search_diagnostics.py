# Proposed fixture: pending owner review
"""Search diagnostics: hint name collisions, deliberate overrides, parent truncation, family
errors, and the PostgreSQL tests under root. Each behavior is tested on its own."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

from isitright.core.families import default_mutators
from isitright.core.hints import DuplicateHintName, Hint, Hints, Provenance, hints_from_json
from isitright.core.mutations import Mutation, World
from isitright.core.search import Evaluation, Verdict, search
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import Budget
from isitright.packs.sql.postgres_server import PostgresAsRootError, _postgres_server
from tests.conftest import ROOT_SKIP, _refused_as_root, _skip_if_refused_as_root
from tests.test_core import hints, spec, world


def _agree(*_: Any) -> Evaluation:
    return Evaluation(Verdict.AGREE)


# --- duplicate names in one declaration -----------------------------------------------------------


def test_two_unnamed_hints_of_one_kind_are_refused_naming_both() -> None:
    first = Hint(kind="gate", args={"collection": "orders", "field": "status", "allows": ["a"]})
    second = Hint(kind="gate", args={"collection": "orders", "field": "status", "allows": ["b"]})
    with pytest.raises(DuplicateHintName) as raised:
        Hints([first, second])
    message = str(raised.value)
    assert "two hints are named 'gate'" in message
    assert "entry 1 (gate, declared)" in message and "entry 2 (gate, declared)" in message


def test_a_declared_list_with_a_repeated_name_is_refused() -> None:
    declared = hints_from_json(
        [
            {"kind": "threshold", "name": "t", "args": {"collection": "orders", "count": 2}},
            {"kind": "scope", "args": {"collection": "orders"}},
            {"kind": "threshold", "name": "t", "args": {"collection": "orders", "count": 9}},
        ]
    )
    with pytest.raises(DuplicateHintName, match=r"entry 1 \(threshold.*entry 3 \(threshold"):
        Hints(declared)
    with pytest.raises(DuplicateHintName):  # also when the list is a task's own, in a merge
        Hints().merged(declared)


def test_distinct_names_of_one_kind_are_kept() -> None:
    both = Hints(
        [
            Hint(kind="gate", name="cancel", args={"collection": "o", "field": "s", "allows": []}),
            Hint(kind="gate", name="refund", args={"collection": "o", "field": "s", "allows": []}),
        ]
    )
    assert [h.name for h in both.of("gate")] == ["cancel", "refund"]


# --- deliberate overrides -----------------------------------------------------------------------


def test_a_task_override_of_a_shared_hint_is_kept_and_recorded() -> None:
    shared = Hints(
        [
            Hint(
                kind="threshold",
                name="page",
                provenance=Provenance.HARVESTED_SCHEMA,
                args={"collection": "orders", "count": 10},
            ),
            Hint(kind="scope", name="mine", args={"collection": "orders"}),
        ]
    )
    task = Hint(kind="threshold", name="page", args={"collection": "orders", "count": 2})
    merged = shared.merged([task])
    page = merged.get("page")
    assert page is not None and page.args["count"] == 2  # the task's value wins
    assert [h.name for h in merged] == ["page", "mine"]  # in the shared hint's place
    assert merged.overrides == [
        {"name": "page", "kind": "threshold", "replaced": "harvested:schema", "by": "declared"}
    ]
    assert shared.merged([]).overrides == []  # nothing replaced, nothing recorded


def test_the_search_reports_the_overrides_of_its_hints() -> None:
    shared = hints()
    ordering = next(h for h in shared if h.kind == "ordering")
    task = ordering.model_copy(update={"args": {**ordering.args, "direction": "asc"}})
    result = search(
        spec(), world(), shared.merged([task]), default_mutators(), _agree,
        budget=Budget(attempts=20), seed=0,
    )  # fmt: skip
    assert result.accounting()["hint_overrides"] == [
        {"name": "ordering", "kind": "ordering", "replaced": "declared", "by": "declared"}
    ]
    plain = search(
        spec(), world(), shared, default_mutators(), _agree, budget=Budget(attempts=20), seed=0
    )
    assert plain.accounting()["hint_overrides"] == []


# --- truncation by max_parents ------------------------------------------------------------------


def test_parents_cut_by_max_parents_are_counted_and_noted() -> None:
    cut = search(
        spec(), world(), hints(), default_mutators(), _agree,
        budget=Budget(attempts=4000), seed=0, max_parents=1,
    )  # fmt: skip
    whole = search(
        spec(), world(), hints(), default_mutators(), _agree,
        budget=Budget(attempts=4000), seed=0, max_parents=100_000,
    )  # fmt: skip
    assert cut.parents_dropped > 0
    assert cut.accounting()["parents_dropped"] == cut.parents_dropped
    assert any(f"{cut.parents_dropped} dropped by max_parents" in n for n in cut.notes)
    assert whole.parents_dropped == 0
    assert not any("max_parents" in n for n in whole.notes)


# --- errors by family ---------------------------------------------------------------------------


class _Raising:
    """Raises on every world, or only on worlds that already carry a mutation."""

    target = "state"
    consumes: frozenset[str] = frozenset()

    def __init__(self, family: str, *, only_composed: bool = False) -> None:
        self.family = family
        self.only_composed = only_composed
        self.calls = 0

    def propose(self, spec: WorldSpec, world: World, hints: Hints) -> Iterator[Mutation]:
        self.calls += 1
        if not self.only_composed or world.path:
            raise ValueError(f"cannot read world {self.calls}")
        base = default_mutators()[3]  # duplicate: proposes on the base world
        for mutation in base.propose(spec, world, hints):
            yield mutation.model_copy(update={"family": self.family})


def test_every_error_of_a_family_is_counted_with_its_first_message() -> None:
    broken = _Raising("broken")
    result = search(
        spec(), world(), hints(), [*default_mutators(), broken], _agree,
        budget=Budget(attempts=4000), seed=0,
    )  # fmt: skip
    account = result.family_coverage["broken"]
    assert broken.calls > 1 and account.errors == broken.calls
    assert account.first_error == "cannot read world 1"
    assert account.proposals == 0
    assert result.families_skipped["broken"] == "error"


def test_errors_are_counted_when_the_family_also_made_worlds() -> None:
    partly = _Raising("partly", only_composed=True)
    result = search(
        spec(), world(), hints(), [*default_mutators(), partly], _agree,
        budget=Budget(attempts=4000), seed=0,
    )  # fmt: skip
    account = result.family_coverage["partly"]
    assert account.proposals > 0 and account.attempted == account.proposals
    assert account.errors == partly.calls - 1 and account.errors > 0
    assert account.first_error == "cannot read world 2"
    # its worlds repeat the duplicate family's, so none is admitted: refused, not an error
    assert result.families_skipped["partly"] == "not applicable"


# --- PostgreSQL tests as root -------------------------------------------------------------------


def test_the_bundled_server_refuses_root_with_its_own_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    with pytest.raises(PostgresAsRootError, match="must not run as root"), _postgres_server():
        pass  # pragma: no cover


def test_a_refusal_as_root_skips_the_test_and_other_errors_still_fail() -> None:
    def drive(error: BaseException, as_root: bool = True) -> None:
        step = _skip_if_refused_as_root(as_root)
        next(step)
        step.throw(error)

    with pytest.raises(pytest.skip.Exception, match=ROOT_SKIP):
        drive(PostgresAsRootError("the bundled PostgreSQL server must not run as root"))
    try:
        raise ValueError("audit failed") from PostgresAsRootError("root")
    except ValueError as chained:
        assert _refused_as_root(chained)
        with pytest.raises(pytest.skip.Exception):  # created before the step: only the chain
            drive(chained)
    with pytest.raises(RuntimeError, match="another failure"):
        drive(RuntimeError("another failure"))
    assert not _refused_as_root(ValueError("plain"))
    # a refusal caught inside the audit (native verification notes it) and a later assertion
    step = _skip_if_refused_as_root(as_root=True)
    next(step)
    PostgresAsRootError("the bundled PostgreSQL server must not run as root")
    with pytest.raises(pytest.skip.Exception):
        step.throw(AssertionError("expected a native verification"))
    # not root: nothing is skipped, whatever the test raised or created
    try:
        drive(PostgresAsRootError("made by the test itself"), as_root=False)
    except pytest.skip.Exception:
        pytest.fail("a test that is not run as root was skipped")
    except PostgresAsRootError:
        pass  # the test's own error reaches it
    else:
        pytest.fail("the error was swallowed")


def test_a_proposal_named_like_a_declared_hint_is_still_validated_as_before() -> None:
    from isitright.core.proposals import ProposalRequest, propose_hints

    declared = next(h for h in hints() if h.kind == "ordering")
    proposal = declared.model_copy(update={"args": {**declared.args, "direction": "asc"}})

    class Proposer:
        def propose(self, request: ProposalRequest) -> list[Hint]:
            return [proposal]

    request = ProposalRequest(
        task="", policy=None, tools=[], schema=spec().schema, existing=list(hints())
    )
    result = propose_hints(Proposer(), request)
    assert [h.name for h in result.hints] == ["ordering"] and not result.rejected
