# Proposed fixture: pending owner review
"""N3: DOMAIN_VALIDATED is granted only when a declared rule covers what the mutation changed.

Expected tiers are written from the task description (an empty rules file grants nothing; a rule
on one column does not cover a mutation of another; an added row needs every field it carries
covered; a removed row needs a declared rule over its table; a check-only Python rule covers only
what it declares it reads; a proposed rule never counts), not from the implementation.
"""

import dataclasses
import importlib.util
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from isitright import CheckConfig, SqlInputError, check
from isitright.cli import app
from isitright.core.constraints import (
    OneOf,
    PythonConstraint,
    Range,
    RowCount,
    RowExpr,
    ValidityStatus,
    ValidityTier,
    constraints_from_json,
    constraints_to_json,
)
from isitright.core.entities import (
    CollectionSpec,
    EntitySchema,
    FieldSpec,
    ModelError,
    RefSpec,
)
from isitright.core.evidence import FailOn, domain_gate_warning, policy_triggered
from isitright.core.minimize import keeping_tier, minimize_world
from isitright.core.mutations import (
    AddEntity,
    Mutation,
    RemoveEntity,
    SetField,
    SetParam,
    Trigger,
    UnsetField,
    World,
)
from isitright.core.spec import ParamSpec, WorldSpec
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
    path.parent.mkdir(parents=True, exist_ok=True)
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
    config = AuditConfig(attempts=60, trust_code=True, reuse=30, timeout_seconds=120.0)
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


# -- review round 1: declarations, nested paths, parameters, JSON Schema keywords, the CI gate --


@pytest.mark.parametrize(
    ("reads", "message"),
    [
        (("ordres.a",), "reads 'ordres.a'"),
        (("t.zzz",), "reads 't.zzz'"),
        (("zzz",), "reads 'zzz'"),
        (("@nope",), "unknown parameter '@nope'"),
        ("t.a", "reads must be a tuple"),
    ],
)
def test_a_rule_that_reads_something_the_world_lacks_is_rejected(reads: Any, message: str) -> None:
    with pytest.raises(ModelError, match=re.escape(message)):
        _spec(python=(PythonConstraint("p", _nothing, reads=reads),))


def test_a_rule_may_read_a_table_a_field_and_a_declared_parameter() -> None:
    WorldSpec(
        id="s",
        schema=_schema("t"),
        python_constraints=[PythonConstraint("p", _nothing, reads=("t", "t.a", "@cap"))],
        params=[ParamSpec(name="cap", type="int")],
    )


def _nested() -> tuple[EntitySchema, State]:
    schema = EntitySchema(
        collections=[
            CollectionSpec(
                name="c",
                key="id",
                fields=[FieldSpec(name="id")],
                embedded=[
                    CollectionSpec(
                        name="methods",
                        key="id",
                        fields=[
                            FieldSpec(name="id"),
                            FieldSpec(name="kind"),
                            FieldSpec(name="label"),
                        ],
                    )
                ],
            )
        ]
    )
    row = {"id": "c1", "methods": {"m1": {"id": "m1", "kind": "card", "label": "Visa"}}}
    return schema, State({"c": (row,)}, {"c": "id"})


def _nested_uncovered(edit: Any, *rules: Any, reads: tuple[str, ...] = ()) -> list[str]:
    schema, state = _nested()
    python = [PythonConstraint("p", _nothing, reads=reads)] if reads else []
    spec = WorldSpec(id="s", schema=schema, constraints=list(rules), python_constraints=python)
    world = World(state).apply(_mutation(edit))
    return spec.uncovered(world.path)


@pytest.mark.parametrize("how", ["declarative", "python"])
def test_a_rule_on_a_nested_field_covers_it_and_not_its_sibling(how: str) -> None:
    def uncovered(edit: Any) -> list[str]:
        if how == "declarative":
            return _nested_uncovered(edit, OneOf(path="c.methods.kind", values=["card", "gift"]))
        return _nested_uncovered(edit, reads=("c.methods.kind",))

    def set_leaf(name: str, value: str) -> SetField:
        return SetField(collection="c", key="c1", path=["methods", "m1", name], value=value)

    assert uncovered(set_leaf("kind", "gift")) == []
    assert uncovered(set_leaf("label", "x")) == ["c.methods.label"]


def test_a_new_or_removed_embedded_entity_is_covered_by_its_full_path() -> None:
    rule = OneOf(path="c.methods.kind", values=["card", "gift"])
    new = {"id": "m2", "kind": "gift", "label": "Present"}
    add = SetField(collection="c", key="c1", path=["methods", "m2"], value=new)
    assert _nested_uncovered(add, rule) == ["c.methods.id", "c.methods.label"]
    remove = UnsetField(collection="c", key="c1", path=["methods", "m1"])
    assert _nested_uncovered(remove, rule) == []
    assert _nested_uncovered(remove, OneOf(path="c.id", values=["c1"])) == ["c.methods rows"]
    whole = AddEntity(collection="c", entity={"id": "c2", "methods": {"m2": new}})
    assert _nested_uncovered(whole, rule, OneOf(path="c.id", values=["c1", "c2"])) == [
        "c.methods.id",
        "c.methods.label",
    ]


def test_a_changed_parameter_needs_a_rule_that_reads_it() -> None:
    change = _mutation(SetParam(name="cap", value=2))

    def uncovered(*rules: Any, reads: tuple[str, ...] = ()) -> list[str]:
        python = [PythonConstraint("p", _nothing, reads=reads)] if reads else []
        spec = WorldSpec(
            id="s",
            schema=_schema("t", "u"),
            constraints=list(rules),
            python_constraints=python,
            params=[ParamSpec(name="cap", type="int")],
        )
        return spec.uncovered((change,))

    assert uncovered(Range(path="t.a", min=0)) == ["parameter cap"]
    assert uncovered(RowExpr(collection="t", expr="a <= @cap")) == []
    assert uncovered(reads=("@cap",)) == []


def test_the_corpus_rules_cover_what_they_check_and_nothing_else() -> None:
    from isitright.packs.research.documents import world_spec

    spec = world_spec("t")
    retracted = _documents({"id": "d1", "retracted": True})

    def uncovered(*edits: Any) -> list[str]:
        return spec.uncovered((_mutation(*edits),), retracted)

    def set_doc(name: str, value: Any) -> SetField:
        return SetField(collection="documents", key="d1", path=[name], value=value)

    # what the retract family changes: the retraction rule reads the flag and the text, and
    # provenance is exempt
    retraction = (
        set_doc("retracted", True),
        set_doc("text", "Retracted. x"),
        set_doc("provenance", {"kind": "retract"}),
    )
    assert uncovered(*retraction) == []
    assert uncovered(set_doc("date", "2020-01-01"), set_doc("authority", 2)) == []
    assert uncovered(SetParam(name="cutoff", value="2020-01-01")) == []
    assert uncovered(RemoveEntity(collection="documents", key="d1")) == []
    planted = {"id": "p", "title": "t", "text": "x", "source": "s", "provenance": {}}
    # a new document that is neither retracted nor a copy: nothing looks at its text either
    assert uncovered(AddEntity(collection="documents", entity=planted)) == [
        "documents.source",
        "documents.text",
        "documents.title",
    ]


def test_the_shop_validator_covers_an_order_status_and_not_a_payment_method() -> None:
    from isitright.packs.mcp.model import load_scenario

    shop = load_scenario(f"{ROOT / 'examples' / 'agents' / 'shop' / 'scenario.py'}:SCENARIO")

    def uncovered(collection: str, key: str, name: str, value: Any) -> list[str]:
        edit = SetField(collection=collection, key=key, path=[name], value=value)
        return shop.spec.uncovered((_mutation(edit),))

    assert uncovered("orders", "o3", "status", "shipped") == []
    assert uncovered("payments", "p3", "method_id", "pm_x") == ["payments.method_id"]


def _sqlite_model(ddl: str) -> Any:
    from isitright.packs.sql.mapping import build_model
    from isitright.packs.sql.sqlite_schema import introspect_schema

    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript(ddl)
        return build_model(introspect_schema(connection), "sqlite")
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("column", "facts", "covered"),
    [
        ("name", {"minLength": 5}, True),
        ("name", {"maxLength": 5}, True),
        ("name", {"minLength": 0}, False),
        ("name", {"type": "string"}, False),
        ("name", {"format": "email"}, False),
        ("name", {"description": "a name"}, False),
        ("name", {"multipleOf": 2}, False),  # says nothing about text
        ("n", {"exclusiveMinimum": 0}, True),
        ("n", {"exclusiveMaximum": 9}, True),
        ("n", {"multipleOf": 2}, True),
        ("n", {"minLength": 5}, False),  # says nothing about a number
    ],
)
def test_which_json_schema_keywords_cover_a_column(
    column: str, facts: dict[str, Any], covered: bool
) -> None:
    from isitright.packs.sql.mapping import json_schema_reads

    model = _sqlite_model("CREATE TABLE p (name TEXT, n INTEGER);")
    schema = {"properties": {"p": {"items": {"properties": {column: facts}}}}}
    assert (f"p.{column}" in json_schema_reads(model, schema)) is covered
    assert json_schema_reads(model, {**schema, "x-status": "proposed"}) == ()


@pytest.mark.parametrize(
    ("table", "covered"),
    [({"minItems": 1}, True), ({"maxItems": 3}, True), ({"minItems": 0}, False), ({}, False)],
)
def test_a_bound_on_the_number_of_rows_covers_membership_only(
    table: dict[str, Any], covered: bool
) -> None:
    from isitright.packs.sql.mapping import json_schema_reads

    model = _sqlite_model("CREATE TABLE p (name TEXT, n INTEGER);")
    assert json_schema_reads(model, {"properties": {"p": table}}) == (("p",) if covered else ())


def test_a_table_level_declaration_never_covers_a_field() -> None:
    spec = _spec(python=(PythonConstraint("p", _nothing, reads=("t",)),))
    assert DOMAIN in _tiers(spec, REMOVE_ROW)
    assert DOMAIN not in _tiers(spec, SET_A)
    assert DOMAIN not in _tiers(spec, ADD_ROW)


class _TributeValidator:
    name = "tribute-rules"

    def __init__(self, reads: Any) -> None:
        self.reads = reads

    def __call__(self, state: Any) -> Any:
        from isitright.packs.sql.validation import ValidatorResult, ValidatorStatus

        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.VALID,
            checked_rules=["any"],
            findings=[],
        )


def _sql_with_validator(tmp_path: Path, reads: Any) -> Any:
    return check(
        database=_quick_start_database(tmp_path / "example.sqlite"),
        reference_sql=(EXAMPLES / "reference.sql").read_text(encoding="utf-8"),
        candidate_sql=(EXAMPLES / "candidate.sql").read_text(encoding="utf-8"),
        validator=_TributeValidator(reads),
        config=CheckConfig(),
    )


def test_a_sql_validator_covers_the_columns_it_declares(tmp_path: Path) -> None:
    columns = ("tribute_id", "province", "amount_owed", "amount_collected")
    declared = _sql_with_validator(tmp_path / "a", tuple(f"tribute.{c}" for c in columns))
    assert "DOMAIN_VALIDATED" in declared.findings[0].validity.tiers
    silent = _sql_with_validator(tmp_path / "b", ())
    assert "DOMAIN_VALIDATED" not in silent.findings[0].validity.tiers


def test_a_sql_validator_that_reads_an_unknown_column_is_an_input_error(tmp_path: Path) -> None:
    with pytest.raises(SqlInputError, match=re.escape("reads 'tribute.nope'")):
        _sql_with_validator(tmp_path, ("tribute.nope",))


def _sql_cli(tmp_path: Path, rules: str, policy: str) -> Any:
    database = _quick_start_database(tmp_path / "example.sqlite")
    constraints = tmp_path / "rules.yaml"
    constraints.write_text(rules, encoding="utf-8")
    return CliRunner().invoke(
        app,
        [
            "sql",
            "check",
            "--database",
            str(database),
            "--reference",
            str(EXAMPLES / "reference.sql"),
            "--candidate",
            str(EXAMPLES / "candidate.sql"),
            "--constraints",
            str(constraints),
            "--output-dir",
            str(tmp_path / "out"),
            "--fail-on",
            policy,
        ],
    )


def test_the_domain_gate_warns_when_it_ignores_a_counterexample(tmp_path: Path) -> None:
    result = _sql_cli(tmp_path, "{}\n", "domain-counterexample")
    assert result.exit_code == 0, result.output  # the policy is not changed
    assert "WARNING: --fail-on domain-counterexample ignored 1 counterexample" in result.output
    assert "--fail-on any-counterexample" in result.output


def test_the_domain_gate_is_quiet_when_it_can_act(tmp_path: Path) -> None:
    rules = (EXAMPLES / "constraints.yaml").read_text("utf-8")
    result = _sql_cli(tmp_path, rules, "domain-counterexample")
    assert result.exit_code == 3, result.output
    assert "WARNING" not in result.output


def test_other_policies_get_no_domain_warning(tmp_path: Path) -> None:
    result = _sql_cli(tmp_path, "{}\n", "any-counterexample")
    assert result.exit_code == 3, result.output
    assert "WARNING" not in result.output


class _CitesFromMemory:
    """Reads the corpus once, then repeats that report whatever the corpus now holds."""

    stochastic = False

    def __init__(self, task: Any) -> None:
        from isitright.packs.research.agents import STAND_INS

        self.inner = STAND_INS["careful"](task)
        self.label = self.inner.label
        self.first: Any = None

    def run(self, tools: Any, task: Any, seed: int) -> Any:
        if self.first is None:
            self.first = self.inner.run(tools, task, seed)
        return self.first


def test_the_research_domain_gate_still_trips_on_a_removed_source() -> None:
    from tests.research_fixtures import audit

    run = audit(depth=1)
    case = run.check(run.stand_in(_CitesFromMemory(run.task)))
    domain = [f for f in case.findings if "DOMAIN_VALIDATED" in f.validity.tiers]
    assert domain
    assert ["remove"] in [[m.family for m in f.mutation_path] for f in domain]
    assert policy_triggered(case, FailOn.DOMAIN_COUNTEREXAMPLE)
    assert domain_gate_warning([case], FailOn.DOMAIN_COUNTEREXAMPLE) is None


# -- exemptions, and the cases an independent review found -------------------------------------


def _exempting(*exempt: str, rules: tuple[Any, ...] = (Range(path="t.a", min=0),)) -> WorldSpec:
    return WorldSpec(
        id="s", schema=_schema("t", "u"), constraints=list(rules), coverage_exempt=exempt
    )


def test_nothing_is_exempt_unless_the_spec_says_so() -> None:
    assert WorldSpec(id="s", schema=_schema("t")).coverage_exempt == ()


def test_an_exempt_field_needs_no_rule_and_its_neighbour_still_does() -> None:
    assert DOMAIN in _tiers(_exempting("t.b"), SET_B)
    assert DOMAIN not in _tiers(_exempting("t.id"), SET_B)


def test_an_exemption_grants_nothing_by_itself() -> None:
    bare = _exempting("t.b", rules=())
    assert DOMAIN not in _tiers(bare)
    assert DOMAIN not in _tiers(bare, SET_B)
    # nor does it cover removing a row of the table
    other = _exempting("t.b", rules=(Range(path="u.a", min=0),))
    assert DOMAIN not in _tiers(other, REMOVE_ROW)


@pytest.mark.parametrize(
    ("exempt", "message"),
    [
        (("t.zzz",), "coverage_exempt names 't.zzz'"),
        (("ordres.a",), "coverage_exempt names 'ordres.a'"),
        (("t",), "coverage_exempt names 't'"),
        ("t.a", "coverage_exempt must be a tuple"),
        ((1,), "coverage_exempt must be a tuple"),
    ],
)
def test_an_exemption_must_name_a_field_of_the_schema(exempt: Any, message: str) -> None:
    with pytest.raises(ModelError, match=re.escape(message)):
        WorldSpec(id="s", schema=_schema("t"), coverage_exempt=exempt)


def test_research_exempts_provenance_and_not_what_an_agent_reads() -> None:
    from isitright.packs.research.documents import world_spec

    assert world_spec("t").coverage_exempt == ("documents.provenance",)


@pytest.mark.parametrize("reads", [None, 5, (1,), (None,)])
def test_reads_that_are_not_names_are_a_configuration_error(reads: Any) -> None:
    with pytest.raises(ModelError, match="reads must be a tuple"):
        _spec(python=(PythonConstraint("p", _nothing, reads=reads),))


@pytest.mark.parametrize("reads", [None, 5, (1,), "tribute.province"])
def test_validator_reads_that_are_not_names_are_an_input_error(tmp_path: Path, reads: Any) -> None:
    with pytest.raises(SqlInputError, match="reads must be a tuple"):
        _sql_with_validator(tmp_path, reads)


def test_a_value_minimization_shrank_still_needs_a_rule() -> None:
    """The mutation that set it is gone from the surviving path; the change is still there."""
    spec = _spec(Range(path="t.a", min=0))
    base = _state()
    shown = World(base).apply(SET_B).state
    verdict = spec.validate_shown(base, shown, ())
    assert DOMAIN not in verdict.tiers
    assert "t.b" in verdict.notes[0]
    assert DOMAIN in spec.validate_shown(base, base, ()).tiers


def test_rows_the_minimizer_removed_need_a_rule_over_their_table() -> None:
    base = _state()
    shown = World(base).apply(REMOVE_ROW).state  # a row of t is gone; no mutation is credited
    elsewhere = _spec(Range(path="u.a", min=0)).validate_shown(base, shown, ())
    assert DOMAIN not in elsewhere.tiers
    assert elsewhere.notes[0].startswith("t rows changed")
    assert DOMAIN in _spec(Range(path="t.a", min=0)).validate_shown(base, shown, ()).tiers


@pytest.mark.parametrize(
    "value",
    [{}, None, {"m2": {"id": "m2", "kind": "gift"}}],
    ids=["emptied", "null", "replaced"],
)
def test_replacing_all_embedded_entities_counts_what_it_drops(value: Any) -> None:
    edit = SetField(collection="c", key="c1", path=["methods"], value=value)
    uncovered = _nested_uncovered(edit, OneOf(path="c.id", values=["c1"]))
    assert "c.methods rows" in uncovered
    assert "c.methods.label" in uncovered


def test_replacing_one_embedded_entity_counts_the_fields_it_leaves_out() -> None:
    edit = SetField(
        collection="c", key="c1", path=["methods", "m1"], value={"id": "m1", "kind": "gift"}
    )
    rules = (
        OneOf(path="c.methods.id", values=["m1"]),
        OneOf(path="c.methods.kind", values=["card", "gift"]),
    )
    assert _nested_uncovered(edit, *rules) == ["c.methods.label"]


def test_a_removed_top_level_field_needs_a_rule() -> None:
    unset = _mutation(UnsetField(collection="t", key="r1", path=["b"]))
    assert _spec(Range(path="t.a", min=0)).uncovered((unset,)) == ["t.b"]


def test_a_structural_check_only_rule_covers_nothing_even_when_it_declares_reads() -> None:
    rule = PythonConstraint("p", _nothing, reads=("t.b",), tier="STRUCTURAL")
    assert DOMAIN not in _tiers(_spec(python=(rule,)), SET_B)


def _documents(*docs: dict[str, Any]) -> State:
    rows = tuple({"title": "t", "text": "x", **d} for d in docs)
    return State({"documents": rows}, {"documents": "id"})


REWRITE = SetField(collection="documents", key="d1", path=["text"], value="Anything at all.")


@pytest.mark.parametrize(
    ("docs", "examined"),
    [
        ([{"id": "d1"}], False),
        ([{"id": "d1", "retracted": False}], False),
        ([{"id": "d1", "retracted": True}], True),
        ([{"id": "d1", "duplicate_of": "d2"}, {"id": "d2"}], True),
        ([{"id": "d1"}, {"id": "d2", "duplicate_of": "d1"}], True),
        ([{"id": "d1", "duplicate_of": "gone"}], False),  # nothing to compare it with
        ([{"id": "d1", "duplicate_of": "d1"}], False),
        ([{"id": "d1"}, {"id": "d2", "retracted": True}], False),  # another document's flag
    ],
    ids=[
        "ordinary",
        "not-retracted",
        "retracted",
        "copy",
        "copied",
        "dangling-copy",
        "copy-of-itself",
        "other-retracted",
    ],
)
def test_a_rewritten_text_is_covered_only_where_a_rule_examines_it(
    docs: list[dict[str, Any]], examined: bool
) -> None:
    from isitright.packs.research.documents import world_spec

    uncovered = world_spec("t").uncovered((_mutation(REWRITE),), _documents(*docs))
    assert uncovered == ([] if examined else ["documents.text"])


def test_a_conditional_read_covers_nothing_without_a_world_to_ask() -> None:
    from isitright.packs.research.documents import world_spec

    assert world_spec("t").uncovered((_mutation(REWRITE),)) == ["documents.text"]


def test_a_conditional_read_covers_nothing_a_timer_changes() -> None:
    from isitright.packs.research.documents import world_spec

    later = Mutation(
        family="timing",
        target="timing",
        description="later",
        edits=[REWRITE],
        trigger=Trigger(tool="search"),
    )
    state = _documents({"id": "d1", "retracted": True})
    assert world_spec("t").uncovered((later,), state) == ["documents.text"]


def test_a_condition_covers_where_it_holds_and_not_where_it_raises() -> None:
    def positive(row: Any, state: State) -> bool:
        return bool(row["a"] > 0)

    def broken(row: Any, state: State) -> bool:
        raise KeyError("no such thing")

    def tiers(condition: Any, mutation: Mutation) -> tuple[ValidityTier, ...]:
        rule = PythonConstraint("p", _nothing, reads=("t.b",), reads_when={"t.b": condition})
        return _tiers(_spec(python=(rule,)), mutation)

    assert DOMAIN in tiers(positive, SET_B)
    assert DOMAIN not in tiers(broken, SET_B)
    negative = _mutation(
        SetField(collection="t", key="r1", path=["a"], value=-1.0),
        SetField(collection="t", key="r1", path=["b"], value=5.0),
    )
    assert DOMAIN not in tiers(positive, negative)


def test_a_condition_must_be_for_something_the_rule_reads() -> None:
    rule = PythonConstraint("p", _nothing, reads=("t.a",), reads_when={"t.b": lambda r, s: True})
    with pytest.raises(ModelError, match=re.escape("reads_when names 't.b', not in reads")):
        _spec(python=(rule,))


def _two_tables(tmp_path: Path, amount: int, rules_for_u: bool, rules_for_t: bool = True) -> Any:
    """Queries read table t only. Minimization would empty table u, which they never touch."""
    database = tmp_path / "two.sqlite"
    connection = sqlite3.connect(database)
    try:
        connection.executescript(
            "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER);"
            "CREATE TABLE u (id INTEGER PRIMARY KEY, m INTEGER);"
            f"INSERT INTO t VALUES (1, {amount});"
            "INSERT INTO u VALUES (1, 1), (2, 2);"
        )
        connection.commit()
    finally:
        connection.close()
    columns = {"id": {"minimum": 1}, "n": {"minimum": 0}}
    properties: dict[str, Any] = {"t": {"items": {"properties": columns}}} if rules_for_t else {}
    if rules_for_u:
        properties["u"] = {"items": {"properties": {"m": {"minimum": 0}}}}
    rules = tmp_path / "rules.yaml"
    rules.write_text(yaml.safe_dump({"properties": properties}), encoding="utf-8")
    return check(
        database=database,
        reference_sql="SELECT id FROM t WHERE n > 10",
        candidate_sql="SELECT id FROM t WHERE n >= 10",
        constraints_file=rules,
        config=CheckConfig(),
    )


BOTH_WAYS = pytest.mark.parametrize(
    "amount", [1, 10], ids=["mutated-world", "original-data-mismatch"]
)


def _rows_of_u(finding: Any) -> int:
    return len(finding.divergence["candidate_state"].get("u") or [])


@BOTH_WAYS
def test_minimization_keeps_the_rows_whose_removal_would_cost_the_tier(
    tmp_path: Path, amount: int
) -> None:
    """The rules cover the table the queries read; nothing is said about the other one."""
    (finding,) = _two_tables(tmp_path, amount, rules_for_u=False).findings
    assert "DOMAIN_VALIDATED" in finding.validity.tiers
    assert _rows_of_u(finding) == 2
    assert finding.minimization["kept_domain_tier"] is True
    assert not [r for r in finding.world_diff["removed"] if r["atom"][0] == "u"]
    assert len(finding.divergence["candidate_state"]["t"]) == 1  # t is still minimized


@BOTH_WAYS
def test_rows_a_rule_covers_are_still_minimized_away(tmp_path: Path, amount: int) -> None:
    (finding,) = _two_tables(tmp_path, amount, rules_for_u=True).findings
    assert "DOMAIN_VALIDATED" in finding.validity.tiers
    assert _rows_of_u(finding) == 0
    assert "kept_domain_tier" not in finding.minimization
    # the difference shown names what minimization removed, also from the original data
    removed = sorted(r["atom"][1] for r in finding.world_diff["removed"] if r["atom"][0] == "u")
    assert removed == [1, 2]


@BOTH_WAYS
def test_a_structural_counterexample_is_minimized_as_before(tmp_path: Path, amount: int) -> None:
    (finding,) = _two_tables(tmp_path, amount, rules_for_u=False, rules_for_t=False).findings
    assert finding.validity.tiers == ["STRUCTURAL"]
    assert _rows_of_u(finding) == 0
    assert "kept_domain_tier" not in finding.minimization


def _rows(unruled: int, ruled: int) -> State:
    def rows(n: int) -> tuple[dict[str, Any], ...]:
        return tuple({"id": f"r{i}", "a": 1.0, "b": 2.0} for i in range(n))

    return State({"t": rows(ruled), "u": rows(unruled)}, {"t": "id", "u": "id"})


def _needs_the_first_row(world: World) -> bool:
    return any(row["id"] == "r0" for row in world.state.entities("t"))


def test_rows_that_cannot_go_do_not_use_up_the_attempts() -> None:
    state = _rows(unruled=200, ruled=16)
    result = minimize_world(
        _spec(Range(path="t.a", min=0)),
        World(state),
        state,
        _needs_the_first_row,
        max_attempts=30,
    )
    assert len(result.world.state.entities("t")) == 1
    assert len(result.world.state.entities("u")) == 200
    assert result.complete and result.kept_domain_tier


def test_without_the_tier_everything_unneeded_goes() -> None:
    state = _rows(unruled=3, ruled=3)
    result = minimize_world(_spec(), World(state), state, _needs_the_first_row)
    assert result.world.state.size() == 1
    assert not result.kept_domain_tier


def test_a_reducer_beside_the_minimizer_also_keeps_the_tier() -> None:
    spec = _spec(Range(path="t.a", min=0))
    state = _rows(unruled=1, ruled=2)
    without_u = World(state.without({("u", "r0")}))
    without_a_t_row = World(state.without({("t", "r1")}))
    keeps = keeping_tier(spec, World(state), state, lambda w: True)
    assert not keeps(without_u)
    assert keeps(without_a_t_row)
    assert keeping_tier(_spec(), World(state), state, lambda w: True)(without_u)


@pytest.mark.parametrize(
    ("reads", "reads_when", "message"),
    [
        (("t",), {"t": _nothing}, "only a field of a top-level collection"),
        (("@cap",), {"@cap": _nothing}, "only a field of a top-level collection"),
        (("t.a",), {"t.a": True}, "reads_when 't.a' is not a function"),
        (("t.a",), ["t.a"], "reads_when must map names to functions"),
    ],
    ids=["collection", "parameter", "not-callable", "not-a-mapping"],
)
def test_only_a_top_level_field_can_be_conditional(
    reads: tuple[str, ...], reads_when: Any, message: str
) -> None:
    rule = PythonConstraint("p", _nothing, reads=reads, reads_when=reads_when)
    with pytest.raises(ModelError, match=re.escape(message)):
        WorldSpec(
            id="s",
            schema=_schema("t"),
            python_constraints=[rule],
            params=[ParamSpec(name="cap", type="int")],
        )


def test_an_embedded_field_cannot_be_conditional() -> None:
    schema, _ = _nested()
    name = "c.methods.kind"
    rule = PythonConstraint("p", _nothing, reads=(name,), reads_when={name: lambda r, s: True})
    with pytest.raises(ModelError, match="only a field of a top-level collection"):
        WorldSpec(id="s", schema=schema, python_constraints=[rule])


# -- every pack asks about the world it shows ---------------------------------------------------

SHOWN = "checked as the world shown"


@pytest.fixture
def marks_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every validity that ``validate_shown`` gives carries a note, so a finding built from
    another check is caught. (An agents minimal world is built from the base by some of the
    mutations of its path, so it has no change that its path does not name.)"""
    original = WorldSpec.validate_shown

    def marked(self: WorldSpec, base: State, state: State, path: Any) -> Any:
        verdict = original(self, base, state, path)
        return dataclasses.replace(verdict, notes=(*verdict.notes, SHOWN))

    monkeypatch.setattr(WorldSpec, "validate_shown", marked)


def test_sql_findings_are_validated_as_shown(tmp_path: Path, marks_shown: None) -> None:
    for amount in (1, 10):  # a mutated world, and a mismatch on the original data
        (tmp_path / str(amount)).mkdir()
        (finding,) = _two_tables(tmp_path / str(amount), amount, True).findings
        assert SHOWN in finding.validity.notes


def test_data_findings_frozen_and_live_are_validated_as_shown(
    tmp_path: Path, marks_shown: None
) -> None:
    pytest.importorskip("pandas")
    from isitright.packs.data.audit import AuditConfig, DataAudit
    from isitright.packs.data.live import LiveConfig, run_live
    from isitright.packs.data.task import load_task
    from tests.data_agents import FixedProgramAgent
    from tests.data_factories import DROPNA_FORGOTTEN, make_task, program
    from tests.test_data_live import _world

    config = AuditConfig(attempts=60, trust_code=True, reuse=30, timeout_seconds=20.0)
    with DataAudit(load_task(make_task(tmp_path / "task")), config) as audit:
        recorded = program(DROPNA_FORGOTTEN, "dropna_forgotten")
        frozen = audit.check_frozen(recorded)
        live = run_live(
            audit,
            FixedProgramAgent(audit.host, DROPNA_FORGOTTEN),
            program=recorded,
            config=LiveConfig(
                baseline_runs=2, max_trials=3, attempts=40, max_worlds=1, verify_minimized_runs=2
            ),
            frozen_finding=frozen.findings[0],
            frozen_world=_world(audit, frozen),
        )
    assert frozen.findings and all(SHOWN in f.validity.notes for f in frozen.findings)
    minimized = next(f for f in live.findings if f.world_id == "minimized")
    assert SHOWN in minimized.validity.notes


def test_research_findings_of_a_recorded_run_are_validated_as_shown(marks_shown: None) -> None:
    from tests.test_research_evidence import frozen, recorded_careful

    _, run = recorded_careful()
    _, case = frozen(run)
    assert case.findings and all(SHOWN in f.validity.notes for f in case.findings)


def test_research_findings_on_minimized_worlds_are_validated_as_shown(marks_shown: None) -> None:
    from tests.research_fixtures import run_stand_in

    _, case = run_stand_in("credulous", depth=1)
    minimized = [f for f in case.findings if f.divergence["shown_world_is_minimized"]]
    assert minimized and all(SHOWN in f.validity.notes for f in minimized)


def test_a_live_research_finding_on_a_minimized_world_is_validated_as_shown(
    marks_shown: None,
) -> None:
    from tests.test_one_world_per_finding import _research_with_minimized_world

    _, case, _, minimal = _research_with_minimized_world(lambda is_minimal, call: True)
    (finding,) = case.findings
    assert minimal is not None and finding.world_id == minimal.fingerprint()
    assert SHOWN in finding.validity.notes


def test_a_pattern_on_a_number_covers_nothing() -> None:
    from isitright.packs.sql.mapping import import_json_schema

    model = _sqlite_model("CREATE TABLE p (name TEXT, n INTEGER);")
    columns = {"name": {"pattern": "^a"}, "n": {"pattern": "^a"}}
    rules = import_json_schema(model, {"properties": {"p": {"items": {"properties": columns}}}})
    assert [rule.paths() for rule in rules] == [["p.name"]]


def test_a_new_row_in_a_table_without_a_key_can_be_covered(tmp_path: Path) -> None:
    rules = tmp_path / "rules.yaml"
    rules.write_text(
        "properties:\n  p:\n    items:\n      properties:\n"
        "        n: {type: integer, minimum: 0}\n",
        encoding="utf-8",
    )
    result = check(
        ddl="CREATE TABLE p (n INTEGER);",
        reference_sql="SELECT n FROM p WHERE n > 10",
        candidate_sql="SELECT n FROM p WHERE n >= 10",
        constraints_file=rules,
        config=CheckConfig(),
    )
    assert "DOMAIN_VALIDATED" in result.findings[0].validity.tiers


def test_the_domain_gate_says_so_when_no_assessed_world_qualifies(tmp_path: Path) -> None:
    database = _quick_start_database(tmp_path / "example.sqlite")
    same = EXAMPLES / "reference.sql"
    result = CliRunner().invoke(
        app,
        [
            "sql",
            "check",
            "--database",
            str(database),
            "--reference",
            str(same),
            "--candidate",
            str(same),
            "--output-dir",
            str(tmp_path / "out"),
            "--fail-on",
            "domain-counterexample",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "cannot fail this run, because no assessed world is DOMAIN_VALIDATED" in result.output


@pytest.mark.parametrize(
    ("scenario", "domain"), [("booking_scenario.py", False), ("shop/scenario.py", True)]
)
def test_the_agents_baseline_has_the_domain_tier_only_with_declared_rules(
    scenario: str, domain: bool
) -> None:
    from isitright.packs.mcp.audit import prepare_worlds
    from isitright.packs.mcp.model import load_scenario

    loaded = load_scenario(f"{ROOT / 'examples' / 'agents' / scenario}:SCENARIO")
    worlds, _ = prepare_worlds(loaded, "fixed", attempts=1, seed=0)
    assert worlds[0].baseline
    assert ("DOMAIN_VALIDATED" in worlds[0].validity.tiers) is domain


def _says_it_warns(monkeypatch: pytest.MonkeyPatch, module: str) -> None:
    """The command asks for the warning and prints what it gets."""
    monkeypatch.setattr(f"{module}.domain_gate_warning", lambda cases, policy: "GATE-WARNING")


def test_the_suite_cli_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _says_it_warns(monkeypatch, "isitright.cli")
    database = _quick_start_database(tmp_path / "example.sqlite")
    result = CliRunner().invoke(
        app,
        [
            "sql",
            "suite",
            "--database",
            str(database),
            "--cases",
            str(EXAMPLES / "cases.jsonl"),
            "--constraints",
            str(EXAMPLES / "constraints.yaml"),
            "--output-dir",
            str(tmp_path / "out"),
        ],
    )
    assert "GATE-WARNING" in result.output, result.output


def test_the_research_cli_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _says_it_warns(monkeypatch, "isitright.packs.research.cli")
    corpus = ROOT / "examples" / "research"
    result = CliRunner().invoke(
        app,
        [
            "research",
            "check",
            str(corpus / "corpus"),
            "--task",
            str(corpus / "task.json"),
            "--output",
            str(tmp_path / "out"),
            "--stand-in",
            "careful",
            "--depth",
            "1",
        ],
    )
    assert "GATE-WARNING" in result.output, result.output


def test_the_data_cli_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("pandas")
    from tests.data_factories import make_task

    _says_it_warns(monkeypatch, "isitright.packs.data.cli")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    result = CliRunner().invoke(
        app,
        [
            "data",
            "audit",
            str(make_task(tmp_path / "orders")),
            "--agent",
            "tests.data_agents:csv_agent",
            "--output",
            str(tmp_path / "out"),
            "--trust-code",
            "--pass-env",
            "PYTHONPATH",
            "--baseline-runs",
            "2",
            "--max-trials",
            "2",
            "--max-worlds",
            "1",
            "--attempts",
            "20",
        ],
    )
    assert "GATE-WARNING" in result.output, result.output


def test_each_corpus_rule_declares_what_its_code_reads() -> None:
    """The dependency table, rule by rule: two rules read the same fields, so the union alone
    would not notice one of them losing its declaration."""
    from isitright.packs.research.documents import rules

    declared = {r.name: {n.removeprefix("documents.") for n in r.reads} for r in rules()}
    assert declared == {
        "supersedes_is_newer": {"id", "supersedes", "date"},
        "no_reference_cycles": {"id", "supersedes", "duplicate_of"},
        "not_after_cutoff": {"date", "@cutoff"},
        "retraction_is_visible": {"retracted", "text"},
        "authority_in_range": {"authority"},
        "duplicate_text_matches": {"id", "duplicate_of", "text", "retracted"},
    }
    conditional = {r.name: set(r.reads_when) for r in rules() if r.reads_when}
    assert conditional == {
        "retraction_is_visible": {"documents.text"},
        "duplicate_text_matches": {"documents.text"},
    }


def test_a_removal_that_takes_unruled_rows_with_it_is_refused() -> None:
    """u rows exist only because of their t row: removing it removes them, which no rule covers."""
    schema = EntitySchema(
        collections=[
            CollectionSpec(
                name="t", key="id", fields=[FieldSpec(name="id"), FieldSpec(name="a", type="float")]
            ),
            CollectionSpec(
                name="u",
                key="id",
                fields=[FieldSpec(name="id"), FieldSpec(name="t_id")],
                references=[RefSpec(field="t_id", to="t", owned=True)],
            ),
        ]
    )
    state = State(
        {
            "t": ({"id": "r0", "a": 1.0}, {"id": "r1", "a": 1.0}, {"id": "r2", "a": 1.0}),
            "u": ({"id": "u1", "t_id": "r1"},),
        },
        {"t": "id", "u": "id"},
    )
    spec = WorldSpec(id="s", schema=schema, constraints=[Range(path="t.a", min=0)])
    result = minimize_world(spec, World(state), state, _needs_the_first_row)
    assert [r["id"] for r in result.world.state.entities("t")] == ["r0", "r1"]
    assert len(result.world.state.entities("u")) == 1
    assert result.kept_domain_tier


def test_the_sql_nested_shrinker_is_told_to_keep_the_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("duckdb")
    import isitright.packs.sql.audit as sql_audit

    asked: list[Any] = []

    def spy(spec: Any, found: Any, base: Any, reproduces: Any) -> Any:
        asked.append(found)
        return keeping_tier(spec, found, base, reproduces)

    monkeypatch.setattr(sql_audit, "keeping_tier", spy)
    result = check(
        engine="duckdb",
        dialect="bigquery",
        ddl="CREATE TABLE `p.d.t` (id INT64, tags ARRAY<STRING>)",
        reference_sql="SELECT id FROM `p.d.t` WHERE id > 10",
        candidate_sql="SELECT id FROM `p.d.t` WHERE id >= 10",
        config=CheckConfig(),
    )
    assert result.findings, result.headline
    assert asked


@BOTH_WAYS
def test_the_final_check_counts_removed_rows_whatever_the_minimizer_did(
    tmp_path: Path, amount: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With preservation switched off the minimizer empties the unruled table, and the finding's
    own validity has to say so."""
    monkeypatch.setattr("isitright.core.minimize.domain_tier_of", lambda *a: None)
    (finding,) = _two_tables(tmp_path, amount, rules_for_u=False).findings
    assert _rows_of_u(finding) == 0
    assert finding.validity.tiers == ["STRUCTURAL"]
    assert any("u rows" in note for note in finding.validity.notes)


# -- a smaller path must not be weaker evidence -------------------------------------------------


@pytest.mark.parametrize("conditional", [True, False], ids=["conditional", "unconditional"])
def test_an_agents_minimal_world_that_would_lose_the_tier_is_not_adopted(
    conditional: bool,
) -> None:
    """A rule looks at the order status only where the customer's address was changed too. A
    minimal path that drops the address change leaves the status change unexamined."""
    from isitright.core.minimize import LOST_TIER, NoisyMinimization, NoisyStatus
    from isitright.core.oracles import Outcome
    from isitright.core.sequential import SprtConfig
    from isitright.core.stochastic import RunOutcome
    from isitright.packs.mcp import audit as mcp_audit
    from isitright.packs.mcp.model import load_scenario
    from isitright.packs.mcp.oracle import reference_outcome

    shop = load_scenario(f"{ROOT / 'examples' / 'agents' / 'shop' / 'scenario.py'}:SCENARIO")

    def address_changed(order: Any, state: State) -> bool:
        customer = state.get(("customers", "c1"))
        return customer is not None and customer["email"] == "new@example.com"

    rule = PythonConstraint(
        "p",
        _nothing,
        reads=("orders.status", "customers.email"),
        reads_when={"orders.status": address_changed} if conditional else {},
    )
    spec = dataclasses.replace(shop.spec, constraints=[], python_constraints=[rule])
    shop = dataclasses.replace(shop, spec=spec)
    status = _mutation(SetField(collection="orders", key="o3", path=["status"], value="shipped"))
    address = _mutation(
        SetField(collection="customers", key="c1", path=["email"], value="new@example.com")
    )
    world = World(shop.base).apply(status).apply(address)
    assert DOMAIN in spec.validate_world(world.state, world.path).tiers
    rw = mcp_audit.RunWorld(
        "w",
        world,
        "d",
        reference_outcome(shop, world),
        mcp_audit.ValidityRecord(status="VALID", tiers=["STRUCTURAL", "DOMAIN_VALIDATED"]),
    )
    result = mcp_audit.WorldResult(rw)
    result.minimization = NoisyMinimization((status,), True, NoisyStatus.MINIMIZED, 1, (), {}, "")
    ran: list[Any] = []

    class Runner:
        def run_repeated(self, target: Any, *args: Any, **kwargs: Any) -> None:
            ran.append(target)
            target.result.outcomes.append(RunOutcome(Outcome.NOT_MET))

    base = mcp_audit.RunTarget(rw, mcp_audit.WorldResult(rw))
    mcp_audit._confirm_minimal(
        shop,
        rw,
        result,
        Runner(),  # type: ignore[arg-type]
        base,
        base,
        SprtConfig(min_pairs=1, max_pairs=1),
        1,
        False,
        [],
    )
    if conditional:
        assert result.adopted is None and not ran  # no run is spent on it
        assert result.not_adopted is not None and result.not_adopted["reason"] == LOST_TIER
    else:
        assert result.adopted is not None, result.not_adopted


def test_a_research_minimum_that_drops_the_retraction_is_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The retraction flag is what makes a rule look at the rewritten text."""
    from isitright.core.minimize import LOST_TIER
    from isitright.packs.research.audit import ResearchAudit
    from tests.research_fixtures import run_stand_in

    def without_the_flag(self: Any, world: World, *args: Any, **kwargs: Any) -> Any:
        if [m.family for m in world.path] != ["retract"]:
            return world, {"minimized": False}
        (retract,) = world.path
        rest = [e for e in retract.edits if e.path != ["retracted"]]
        smaller = self.base.apply(retract.model_copy(update={"edits": rest}))
        return smaller, {"minimized": True, "mode": "a world chosen by the test"}

    monkeypatch.setattr(ResearchAudit, "_minimize", without_the_flag)
    _, case = run_stand_in("credulous", depth=1, minimized_findings=5)
    retraction = next(
        f for f in case.findings if [m.family for m in f.mutation_path] == ["retract"]
    )
    assert "DOMAIN_VALIDATED" in retraction.validity.tiers
    assert retraction.divergence["shown_world_is_minimized"] is False
    assert retraction.minimization["adopted"] is False
    assert retraction.minimization["not_adopted"]["reason"] == LOST_TIER


def test_both_minimization_counts_are_of_the_whole_world() -> None:
    """With rows of an unread table kept, counting only the read ones before and all of them
    after would report more rows after minimizing than before."""
    state = _rows(unruled=20, ruled=3)
    result = minimize_world(
        _spec(Range(path="t.a", min=0)),
        World(state),
        state,
        _needs_the_first_row,
        referenced=["t"],
    )
    assert (result.atoms_before, result.atoms_after) == (23, 21)
