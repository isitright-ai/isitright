# Proposed fixture: pending owner review
"""Search diagnostics: hint name collisions, deliberate overrides, parent truncation, family
errors, and the PostgreSQL tests under root. Each behavior is tested on its own."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from isitright.core.families import default_mutators
from isitright.core.hints import DuplicateHintName, Hint, Hints, Provenance, hints_from_json
from isitright.core.mutations import Mutation, World
from isitright.core.search import Evaluation, Verdict, search
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import Budget
from isitright.packs.sql.postgres_server import PostgresAsRootError, _postgres_server
from tests.conftest import ROOT_SKIP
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


# Both identities are set, so the host's own (root in a container) does not decide the result.
_IDENTITY_PLUGINS = {
    "root_plugin": "import os\n\nos.geteuid = lambda: 0\n",
    "user_plugin": "import os\n\nos.geteuid = lambda: 1000\n",
}

_ROOT_TESTS = """
import pytest

from isitright.packs.sql.postgres_server import PostgresAsRootError


@pytest.mark.bundled_postgres
def test_needs_the_server():
    assert False, "ran although it needs the bundled server"


def test_a_caught_refusal_and_an_unrelated_failure():
    try:
        raise PostgresAsRootError("the bundled PostgreSQL server must not run as root")
    except PostgresAsRootError:
        pass  # caught inside the code under test, as native verification does
    assert False, "an unrelated assertion"


def test_ordinary():
    assert True
"""


def _run_suite(folder: Path, as_root: bool) -> str:
    environment = {**os.environ, "PYTHONPATH": str(folder)}
    command = [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]
    command += ["-p", "root_plugin" if as_root else "user_plugin"]
    run = subprocess.run(
        [*command, str(folder / "test_root_rule.py")],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return run.stdout


def test_as_root_only_marked_tests_are_skipped_and_every_failure_stays(tmp_path: Path) -> None:
    shutil.copy(Path(__file__).parent / "conftest.py", tmp_path / "conftest.py")
    for name, text in _IDENTITY_PLUGINS.items():
        (tmp_path / f"{name}.py").write_text(text, encoding="utf-8")
    (tmp_path / "test_root_rule.py").write_text(_ROOT_TESTS, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    bundled_postgres: needs the bundled server\n", encoding="utf-8"
    )
    as_root = _run_suite(tmp_path, as_root=True)
    assert "1 failed, 1 passed, 1 skipped" in as_root, as_root
    assert "test_a_caught_refusal_and_an_unrelated_failure" in as_root  # the failure is reported
    assert ROOT_SKIP in as_root
    not_root = _run_suite(tmp_path, as_root=False)
    assert "2 failed, 1 passed" in not_root, not_root  # the marked test runs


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


def test_in_the_data_pack_a_harvested_hint_wins_a_name_collision_and_is_reported(
    tmp_path: Path,
) -> None:
    import yaml

    from isitright.packs.data.audit import AuditConfig, DataAudit
    from isitright.packs.data.task import load_task
    from tests.data_factories import CORRECT, make_task, program

    directory = make_task(tmp_path / "task")
    declared = {"kind": "scope", "name": "scope:orders", "args": {"collection": "orders"}}
    (directory / "hints.yaml").write_text(yaml.safe_dump([declared]), encoding="utf-8")
    config = AuditConfig(attempts=10, trust_code=True, reuse=5, timeout_seconds=120.0)
    with DataAudit(load_task(directory), config) as audit:
        case = audit.check_frozen(program(CORRECT, "correct"))
    assert [o.model_dump() for o in case.search.hint_overrides] == [
        {"name": "scope:orders", "kind": "scope", "replaced": "declared", "by": "harvested:program"}
    ]


def test_the_dropped_parents_are_counted_exactly() -> None:
    from isitright.core.mutations import SetField

    class Five:
        """Five agreeing worlds at depth one: five parents for depth two."""

        family, target, consumes = "five", "state", frozenset[str]()

        def propose(self, spec: Any, world: World, hints: Hints) -> Iterator[Mutation]:
            for i in range(5):
                yield Mutation(
                    family=self.family,
                    description=f"zip {i}",
                    edits=[SetField(collection="customers", key="c1", path=["zip"], value=f"9{i}")],
                    hints=[],
                    atoms=[("customers", "c1")],
                    touches=["customers.zip"],
                )

    result = search(
        spec(), world(), hints(), [Five()], _agree, budget=Budget(attempts=1000), max_parents=2
    )
    assert result.parents_dropped == 3
    assert "composed from 2 of 5 worlds at depth 2; 3 dropped by max_parents" in result.notes
    full = search(
        spec(), world(), hints(), [Five()], _agree, budget=Budget(attempts=1000), max_parents=5
    )
    assert full.parents_dropped == 0
