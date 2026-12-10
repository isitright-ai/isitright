# Proposed fixture: pending owner review
"""N3: DOMAIN_VALIDATED is granted only when a declared rule covers what the mutation changed.

Expected tiers are written from the task description (an empty rules file grants nothing; a rule
on one column does not cover a mutation of another; an added row needs every field it carries
covered; a removed row needs a declared rule over its table; a check-only Python rule covers only
what it declares it reads; a proposed rule never counts), not from the implementation.
"""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from isitright import CheckConfig, check
from isitright.core.constraints import (
    OneOf,
    PythonConstraint,
    Range,
    RowCount,
    ValidityStatus,
    ValidityTier,
    constraints_from_json,
    constraints_to_json,
)
from isitright.core.entities import CollectionSpec, EntitySchema, FieldSpec
from isitright.core.mutations import AddEntity, Mutation, RemoveEntity, SetField, World
from isitright.core.spec import WorldSpec
from isitright.core.world import State

EXAMPLES = Path(__file__).parents[1] / "examples" / "sqlite"
DOMAIN = ValidityTier.DOMAIN_VALIDATED


def _schema(*collections: str) -> EntitySchema:
    return EntitySchema(
        collections=[
            CollectionSpec(
                name=name,
                key="id",
                fields=[
                    FieldSpec(name="id"),
                    FieldSpec(name="a", type="float"),
                    FieldSpec(name="b", type="float"),
                ],
            )
            for name in collections
        ]
    )


def _state() -> State:
    row = {"id": "r1", "a": 1.0, "b": 2.0}
    return State({"t": (row,), "u": ({**row},)}, {"t": "id", "u": "id"})


def _mutation(*edits: SetField | AddEntity | RemoveEntity) -> Mutation:
    return Mutation(family="x", description="d", edits=list(edits))


SET_A = _mutation(SetField(collection="t", key="r1", path=["a"], value=5.0))
SET_B = _mutation(SetField(collection="t", key="r1", path=["b"], value=5.0))
ADD_ROW = _mutation(AddEntity(collection="t", entity={"id": "r2", "a": 1.0, "b": 1.0}))
REMOVE_ROW = _mutation(RemoveEntity(collection="t", key="r1"))


def _tiers(spec: WorldSpec, mutation: Mutation | None = None) -> tuple[ValidityTier, ...]:
    world = World(_state())
    if mutation is not None:
        world = world.apply(mutation)
    verdict = spec.validate_world(world.state, world.path)
    assert verdict.status is ValidityStatus.VALID
    return verdict.tiers


def _notes(spec: WorldSpec, mutation: Mutation) -> tuple[str, ...]:
    world = World(_state()).apply(mutation)
    return spec.validate_world(world.state, world.path).notes


def _spec(*rules: object, python: tuple[PythonConstraint, ...] = ()) -> WorldSpec:
    return WorldSpec(
        id="s",
        schema=_schema("t", "u"),
        constraints=list(rules),  # type: ignore[arg-type]
        python_constraints=list(python),
    )


def _nothing(_: State) -> list[str]:
    return []


@pytest.mark.parametrize("mutation", [None, SET_A, SET_B, ADD_ROW, REMOVE_ROW])
def test_no_rules_grants_structural_only(mutation: Mutation | None) -> None:
    assert DOMAIN not in _tiers(_spec(), mutation)


@pytest.mark.parametrize("mutation", [None, SET_A, SET_B, ADD_ROW, REMOVE_ROW])
def test_a_check_only_rule_that_declares_nothing_grants_and_covers_nothing(
    mutation: Mutation | None,
) -> None:
    spec = _spec(python=(PythonConstraint("p", _nothing),))
    assert DOMAIN not in _tiers(spec, mutation)


def test_a_rule_on_one_column_covers_a_change_to_that_column_only() -> None:
    spec = _spec(Range(path="t.a", min=0))
    assert DOMAIN in _tiers(spec, SET_A)
    assert DOMAIN not in _tiers(spec, SET_B)
    (note,) = _notes(spec, SET_B)
    assert "t.b" in note and "t.a" not in note
    assert "STRUCTURAL" in note


def test_the_unmutated_world_gets_the_tier_from_a_declared_rule() -> None:
    assert DOMAIN in _tiers(_spec(Range(path="t.a", min=0)))


def test_a_structural_rule_is_not_domain_coverage() -> None:
    spec = _spec(Range(path="t.a", min=0, tier="STRUCTURAL"))
    assert DOMAIN not in _tiers(spec)
    assert DOMAIN not in _tiers(spec, SET_A)


def test_an_added_row_needs_every_field_it_carries_covered() -> None:
    partly = _spec(Range(path="t.a", min=0))
    assert DOMAIN not in _tiers(partly, ADD_ROW)
    (note,) = _notes(partly, ADD_ROW)
    assert "t.b" in note and "t.id" in note
    fully = _spec(
        Range(path="t.a", min=0), Range(path="t.b", min=0), OneOf(path="t.id", values=["r1", "r2"])
    )
    assert DOMAIN in _tiers(fully, ADD_ROW)


def test_a_removed_row_needs_a_declared_rule_over_its_table() -> None:
    assert DOMAIN in _tiers(_spec(RowCount(collection="t", min=0)), REMOVE_ROW)
    assert DOMAIN in _tiers(_spec(Range(path="t.a", min=0)), REMOVE_ROW)
    elsewhere = _spec(RowCount(collection="u", min=0))
    assert DOMAIN not in _tiers(elsewhere, REMOVE_ROW)
    (note,) = _notes(elsewhere, REMOVE_ROW)
    assert "t" in note and "rows" in note


def test_a_row_count_rule_alone_does_not_cover_a_changed_value() -> None:
    assert DOMAIN not in _tiers(_spec(RowCount(collection="t", min=0)), SET_A)


def test_a_check_only_rule_covers_the_fields_it_declares() -> None:
    spec = _spec(python=(PythonConstraint("p", _nothing, reads=("t.b",)),))
    assert DOMAIN in _tiers(spec, SET_B)
    assert DOMAIN not in _tiers(spec, SET_A)


def test_a_proposed_rule_is_checked_but_never_grants_or_covers() -> None:
    spec = _spec(Range(path="t.a", min=0, status="proposed"))
    assert DOMAIN not in _tiers(spec)
    assert DOMAIN not in _tiers(spec, SET_A)
    rejecting = spec.validate(State({"t": ({"id": "r1", "a": -1.0, "b": 0.0},)}, {"t": "id"}))
    assert rejecting.status is ValidityStatus.INVALID
    mixed = _spec(Range(path="t.a", min=0, status="proposed"), Range(path="t.b", min=0))
    assert DOMAIN not in _tiers(mixed, SET_A)
    assert DOMAIN in _tiers(mixed, SET_B)


def test_proposed_is_kept_through_json() -> None:
    (rule,) = constraints_from_json(
        [{"kind": "range", "path": "t.a", "min": 0, "status": "proposed"}]
    )
    assert rule.status == "proposed"
    assert constraints_to_json([rule])[0]["status"] == "proposed"
    (plain,) = constraints_from_json([{"kind": "range", "path": "t.a", "min": 0}])
    assert plain.status == "declared"


def _quick_start_database(path: Path) -> Path:
    spec = importlib.util.spec_from_file_location(
        "create_database", EXAMPLES / "create_database.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original, sys.argv = sys.argv, ["create_database.py", str(path)]
    try:
        module.main()
    finally:
        sys.argv = original
    return path


def _sql(tmp_path: Path, rules: str | None) -> tuple[str, tuple[str, ...], list[str]]:
    database = _quick_start_database(tmp_path / "example.sqlite")
    constraints = None
    if rules is not None:
        constraints = tmp_path / "rules.yaml"
        constraints.write_text(rules, encoding="utf-8")
    result = check(
        database=database,
        reference_sql=(EXAMPLES / "reference.sql").read_text(encoding="utf-8"),
        candidate_sql=(EXAMPLES / "candidate.sql").read_text(encoding="utf-8"),
        constraints_file=constraints,
        config=CheckConfig(),
    )
    finding = result.findings[0]
    return (
        result.divergence_status.value,
        tuple(t for t in finding.validity.tiers),
        list(finding.validity.notes),
    )


def test_sql_an_empty_rules_file_grants_structural_only(tmp_path: Path) -> None:
    status, tiers, _ = _sql(tmp_path, "{}\n")
    assert status == "COUNTEREXAMPLE_FOUND"
    assert "DOMAIN_VALIDATED" not in tiers


def test_sql_a_rule_on_another_column_gives_structural_and_names_the_column(
    tmp_path: Path,
) -> None:
    rules = (
        "type: object\nproperties:\n  tribute:\n    type: array\n    items:\n"
        "      type: object\n      properties:\n"
        "        province: {type: string, enum: [north, south, east, west]}\n"
    )
    status, tiers, notes = _sql(tmp_path, rules)
    assert status == "COUNTEREXAMPLE_FOUND"
    assert "DOMAIN_VALIDATED" not in tiers
    assert any("tribute.amount_collected" in note for note in notes)


def test_sql_a_rule_set_with_no_declared_rule_over_a_column_grants_nothing(
    tmp_path: Path,
) -> None:
    rules = "type: object\nproperties:\n  tribute:\n    type: array\n    minItems: 2\n"
    _, tiers, _ = _sql(tmp_path, rules)
    assert "DOMAIN_VALIDATED" not in tiers


def test_sql_the_quick_start_keeps_the_tier(tmp_path: Path) -> None:
    status, tiers, notes = _sql(tmp_path, (EXAMPLES / "constraints.yaml").read_text("utf-8"))
    assert status == "COUNTEREXAMPLE_FOUND"
    assert "DOMAIN_VALIDATED" in tiers
    assert not notes


def test_sql_a_proposed_rules_file_grants_nothing(tmp_path: Path) -> None:
    text = "x-status: proposed\n" + (EXAMPLES / "constraints.yaml").read_text("utf-8")
    _, tiers, _ = _sql(tmp_path, text)
    assert "DOMAIN_VALIDATED" not in tiers


ROOT = Path(__file__).parents[1]


def test_every_mined_dabench_rule_loads_as_proposed() -> None:
    files = sorted(ROOT.glob("examples/data/dabench/tasks/*/constraints.yaml"))
    assert len(files) == 42
    rules = [
        rule
        for path in files
        for rule in constraints_from_json(yaml.safe_load(path.read_text("utf-8")) or [])
    ]
    assert rules and all(rule.status == "proposed" for rule in rules)
    assert not any(rule.is_domain_rule() for rule in rules)


def test_every_mined_spider_file_is_marked_proposed() -> None:
    files = sorted(ROOT.glob("examples/sql/spider2/constraints/*.yaml"))
    assert len(files) == 17
    assert all(yaml.safe_load(p.read_text("utf-8"))["x-status"] == "proposed" for p in files)


def test_data_findings_need_a_rule_over_what_the_shown_world_changes(tmp_path: Path) -> None:
    """The frozen finding and the agent's run on the minimized world: with a rule over the note
    column only, a world that changes anything else is STRUCTURAL only."""
    pytest.importorskip("pandas")
    from isitright.packs.data.audit import AuditConfig, DataAudit
    from isitright.packs.data.live import LiveConfig, run_live
    from isitright.packs.data.task import load_task
    from tests.data_agents import FixedProgramAgent
    from tests.data_factories import DROPNA_FORGOTTEN, make_task, program
    from tests.test_data_live import _world

    directory = make_task(tmp_path / "task", constraints=False)
    (directory / "constraints.yaml").write_text(
        yaml.safe_dump([{"kind": "one_of", "path": "orders.note", "values": list("abcdefgh")}]),
        encoding="utf-8",
    )
    config = AuditConfig(attempts=60, trust_code=True, reuse=30, timeout_seconds=20.0)
    with DataAudit(load_task(directory), config) as audit:
        recorded = program(DROPNA_FORGOTTEN, "dropna_forgotten")
        frozen = audit.check_frozen(recorded)
        (finding, *_) = frozen.findings
        assert "DOMAIN_VALIDATED" not in finding.validity.tiers
        (note,) = finding.validity.notes
        assert "no declared rule over its content" in note and "orders.note" not in note
        live = run_live(
            audit,
            FixedProgramAgent(audit.host, DROPNA_FORGOTTEN),
            program=recorded,
            config=LiveConfig(
                baseline_runs=2, max_trials=3, attempts=40, max_worlds=1, verify_minimized_runs=2
            ),
            frozen_finding=finding,
            frozen_world=_world(audit, frozen),
        )
    minimized = next(f for f in live.findings if f.world_id == "minimized")
    assert "DOMAIN_VALIDATED" not in minimized.validity.tiers


def test_the_dabench_generator_writes_proposed_rules(tmp_path: Path) -> None:
    pytest.importorskip("pandas")
    script = tmp_path / "make_constraints.py"  # the generator writes beside itself
    shutil.copy(ROOT / "examples" / "data" / "dabench" / "make_constraints.py", script)
    (tmp_path / "selection.json").write_text('{"ids": {"easy": [1]}}', "utf-8")
    data = tmp_path / "data"
    (data / "da-dev-tables").mkdir(parents=True)
    (data / "da-dev-questions.jsonl").write_text(
        '{"id": 1, "file_name": "insurance.csv"}\n', "utf-8"
    )
    (data / "da-dev-tables" / "insurance.csv").write_text("age\n30\n", "utf-8")
    subprocess.run([sys.executable, str(script), str(data)], check=True)
    written = (tmp_path / "tasks" / "1" / "constraints.yaml").read_text(encoding="utf-8")
    (rule,) = constraints_from_json(yaml.safe_load(written))
    assert rule.status == "proposed"
