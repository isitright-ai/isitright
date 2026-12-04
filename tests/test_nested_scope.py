"""Per-path against per-column scoping on every nested fixture: no counterexample is lost.

0.9 scopes generation and the `nested_edit` family to the paths inside a nested column that the
queries read (``nested_scope="path"``, the default); ``"column"`` keeps the 0.7 behaviour (every
field of a column a query reads). On every constructed nested fixture of the test suite and the
BigQuery example, both scopes must reach the same status; where 0.7 found a counterexample, per-path
finds one too.

Proposed fixture: pending owner review (the wide-struct cases are written by Claude; the others
are the 0.7 fixtures they reuse).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import CheckConfig, check
from tests.test_warehouse_audit import (
    BQ_CROSS,
    BQ_DDL,
    BQ_LEFT,
    PRESTO_CROSS,
    PRESTO_DDL,
    PRESTO_LEFT,
)
from tests.test_warehouse_nested import STRUCT_DDL

EXAMPLE = Path(__file__).parents[1] / "examples" / "sql" / "bigquery"
WIDE_DDL = (
    "CREATE TABLE d.orders (id INT64 NOT NULL, "
    "items ARRAY<STRUCT<qty INT64, sku STRING, note STRING, price FLOAT64>>, "
    "meta STRUCT<channel STRING, region STRING, score FLOAT64>)"
)

FIXTURES: dict[str, dict[str, Any]] = {
    "unnest-bigquery": {"dialect": "bigquery", "ddl": BQ_DDL, "ref": BQ_LEFT, "cand": BQ_CROSS},
    "unnest-presto": {
        "dialect": "presto",
        "ddl": PRESTO_DDL,
        "ref": PRESTO_LEFT,
        "cand": PRESTO_CROSS,
    },
    "unnest-trino": {
        "dialect": "trino",
        "ddl": PRESTO_DDL,
        "ref": PRESTO_LEFT,
        "cand": PRESTO_CROSS,
    },
    "struct-null-field": {
        "dialect": "bigquery",
        "ddl": STRUCT_DDL,
        "ref": "SELECT COALESCE(s.a, 0) AS v FROM t",
        "cand": "SELECT s.a AS v FROM t",
    },
    "null-against-empty-presto": {
        "dialect": "presto",
        "ddl": "CREATE TABLE t (id bigint, arr array(bigint))",
        "ref": "SELECT id, cardinality(arr) AS n FROM t",
        "cand": "SELECT id, COALESCE(cardinality(arr), 0) AS n FROM t",
    },
    "array-length-bigquery": {
        "dialect": "bigquery",
        "ddl": "CREATE TABLE d.t (id INT64, arr ARRAY<INT64>)",
        "ref": "SELECT id, ARRAY_LENGTH(arr) AS n FROM t",
        "cand": "SELECT id, IFNULL(ARRAY_LENGTH(arr), 0) AS n FROM t",
        "attempts": 60,
    },
    "bigquery-example": {
        "dialect": "bigquery",
        "ddl": (EXAMPLE / "schema.sql").read_text(encoding="utf-8"),
        "ref": (EXAMPLE / "reference.sql").read_text(encoding="utf-8"),
        "cand": (EXAMPLE / "candidate.sql").read_text(encoding="utf-8"),
    },
    "wide-array-of-structs": {
        "dialect": "bigquery",
        "ddl": WIDE_DDL,
        "ref": "SELECT o.id, SUM(i.qty) AS n FROM d.orders AS o LEFT JOIN UNNEST(o.items) AS i "
        "GROUP BY o.id",
        "cand": "SELECT o.id, SUM(i.qty) AS n FROM d.orders AS o, UNNEST(o.items) AS i "
        "GROUP BY o.id",
    },
    "wide-struct-field": {
        "dialect": "bigquery",
        "ddl": WIDE_DDL,
        "ref": "SELECT id, COALESCE(meta.channel, 'web') AS c FROM d.orders",
        "cand": "SELECT id, meta.channel AS c FROM d.orders",
    },
    # DISTINCT in a CTE compares whole structs; the candidate compares one field. They differ only
    # when two rows share `a` and differ in another field, which per-path generation could not make
    # while it read `s.a` alone.
    "distinct-struct-in-a-cte": {
        "dialect": "bigquery",
        "ddl": "CREATE TABLE d.t (id INT64, s STRUCT<a INT64, b INT64, c STRING>)",
        "ref": "WITH x AS (SELECT DISTINCT s FROM d.t WHERE s.a IS NOT NULL) "
        "SELECT COUNT(*) AS n FROM x",
        "cand": "SELECT COUNT(DISTINCT s.a) AS n FROM d.t WHERE s.a IS NOT NULL",
    },
    "wide-element-field-null": {
        "dialect": "bigquery",
        "ddl": WIDE_DDL,
        "ref": "SELECT o.id, SUM(COALESCE(i.qty, 0)) AS n FROM d.orders AS o, UNNEST(o.items) AS i "
        "GROUP BY o.id",
        "cand": "SELECT o.id, COUNT(i.qty) AS n FROM d.orders AS o, UNNEST(o.items) AS i "
        "GROUP BY o.id",
    },
}


def audit(fixture: dict[str, Any], scope: str) -> Any:
    return check(
        reference_sql=fixture["ref"],
        candidate_sql=fixture["cand"],
        dialect=fixture["dialect"],
        ddl=fixture["ddl"],
        config=CheckConfig(max_attempts=fixture.get("attempts", 500), nested_scope=scope),
    )


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_per_path_finds_what_per_column_finds(name: str) -> None:
    fixture = FIXTURES[name]
    column, path = audit(fixture, "column"), audit(fixture, "path")
    assert path.divergence_status is column.divergence_status, (name, path.headline)
    if column.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND:
        assert path.findings and path.findings[0].replay is not None
    assert column.extensions["sql"]["nested_scope"]["mode"] == "column"
    assert path.extensions["sql"]["nested_scope"]["mode"] == "path"
    # The attempts to the first finding are not compared: the two scopes propose in a different
    # order (wide-array-of-structs: 8 per path, 4 per column on 2026-11-13). When nothing is found
    # the search is exhaustive and per-path tries no more (the test below).
    assert path.search is not None and column.search is not None
    if column.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND:
        assert path.search.attempts <= column.search.attempts


def _fields(state: dict[str, list[dict[str, Any]]], column: str) -> list[dict[str, Any]]:
    values = [row[column] for row in state["orders"] if row.get(column)]
    out: list[dict[str, Any]] = []
    for value in values:
        out.extend(value if isinstance(value, list) else [value])
    return out


def test_fields_no_query_reads_stay_null_per_path_and_are_filled_per_column() -> None:
    fixture = FIXTURES["wide-element-field-null"]
    path = audit(fixture, "path")
    assert path.extensions["sql"]["nested_scope"]["paths"]["orders.items"] == [
        "(column) (array only)",
        "[*].qty",
    ]
    assert "orders.meta" not in path.extensions["sql"]["nested_scope"]["paths"]  # not read
    finding = path.findings[0]
    elements = _fields(finding.divergence["candidate_state"], "items")
    assert elements and all(
        e["sku"] is None and e["note"] is None and e["price"] is None for e in elements
    )
    assert all(
        "sku" not in m.description and "note" not in m.description for m in finding.mutation_path
    )
    column = audit(fixture, "column")
    column_elements = _fields(column.findings[0].divergence["candidate_state"], "items")
    assert any(e["sku"] is not None for e in column_elements)  # 0.7 filled every field


def test_per_path_spends_fewer_attempts_on_a_wide_struct_than_per_column() -> None:
    """A query that reads one field of a wide struct: per-column proposes an edit for each field,
    per-path only for the one read."""
    fixture = {**FIXTURES["wide-struct-field"], "cand": FIXTURES["wide-struct-field"]["ref"]}
    column, path = audit(fixture, "column"), audit(fixture, "path")
    assert column.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert path.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert path.search is not None and column.search is not None
    assert path.search.attempts < column.search.attempts


def test_the_cli_takes_the_scope(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from isitright.cli import app

    fixture = FIXTURES["wide-struct-field"]
    files = {}
    for name, text in (
        ("schema", fixture["ddl"]),
        ("ref", fixture["ref"]),
        ("cand", fixture["cand"]),
    ):
        files[name] = tmp_path / f"{name}.sql"
        files[name].write_text(text, encoding="utf-8")
    out = tmp_path / "out"
    result = CliRunner().invoke(
        app,
        [
            "sql",
            "check",
            "--dialect",
            "bigquery",
            "--schema",
            str(files["schema"]),
            "--reference",
            str(files["ref"]),
            "--candidate",
            str(files["cand"]),
            "--nested-scope",
            "column",
            "--output-dir",
            str(out),
        ],
    )
    assert result.exit_code in (0, 1), result.output
    import json

    report = json.loads((out / "case_report.json").read_text(encoding="utf-8"))
    assert report["cases"][0]["extensions"]["sql"]["nested_scope"]["mode"] == "column"


# --- a declared constraint on a field no query reads (hardening review 2.5, 3.5) ------------------
#
# Per-path scope leaves a field NULL when no query reads it. If a declared rule needs that field,
# the NULL world is invalid, no valid world is generated, and the one defect the search could
# have shown is lost. So a column that a constraint names is scoped whole, as is every nested
# column when the constraint is a validator that cannot be read.

CONSTRAINED_DDL = (
    "CREATE TABLE d.orders (id INT64 NOT NULL, "
    "items ARRAY<STRUCT<qty INT64, sku STRING>>, "
    "meta STRUCT<channel STRING, region STRING>)"
)
META_REF = "SELECT id, COALESCE(meta.channel, 'web') AS c FROM d.orders"
META_CAND = "SELECT id, meta.channel AS c FROM d.orders"
ITEMS_REF = (
    "SELECT o.id, SUM(COALESCE(i.qty, 0)) AS n FROM d.orders AS o, UNNEST(o.items) AS i "
    "GROUP BY o.id"
)
ITEMS_CAND = "SELECT o.id, COUNT(i.qty) AS n FROM d.orders AS o, UNNEST(o.items) AS i GROUP BY o.id"


def _rule(*keys: str, **facts: Any) -> dict[str, Any]:
    """``orders[].<keys...>`` carries ``facts`` as a JSON Schema over ``{table: [rows]}``."""
    inner: dict[str, Any] = facts
    for key in reversed(keys):
        inner = {"properties": {key: inner}}
    return {"properties": {"orders": {"items": inner}}}


CONSTRAINTS: dict[str, dict[str, Any]] = {
    "struct-field-required": {
        "properties": {
            "orders": {
                "items": {
                    "properties": {
                        "meta": {
                            "required": ["region"],
                            "properties": {"region": {"type": "string"}},
                        }
                    }
                }
            }
        }
    },
    "struct-field-typed": {
        "properties": {
            "orders": {
                "items": {
                    "properties": {
                        "meta": {"type": "object", "properties": {"region": {"type": "string"}}}
                    }
                }
            }
        }
    },
}


def constrained(fixture: dict[str, Any], scope: str, constraints: Any = None) -> Any:
    return check(
        reference_sql=fixture["ref"],
        candidate_sql=fixture["cand"],
        dialect="bigquery",
        ddl=CONSTRAINED_DDL,
        constraints=constraints,
        config=CheckConfig(max_attempts=200, nested_scope=scope),
    )


def _outcome(report: Any) -> tuple[Any, ...]:
    """What the two scopes must agree on: the status and, for a finding, the validity status and
    the tiers it reached, the change that led to it, the difference it shows and whether its replay
    reproduces it. The mutation family is not compared: two routes to the same change are the same
    defect."""
    from isitright.packs.sql import replay_report

    if not report.findings:
        return (report.divergence_status, None, None, None, None, None)
    finding = report.findings[0]
    return (
        report.divergence_status,
        finding.validity.status if finding.validity else None,
        finding.validity.tiers if finding.validity else None,
        finding.divergence["original_injected_change"],
        finding.divergence["difference"],
        replay_report(report)["reproduced"],
    )


@pytest.mark.parametrize(
    ("name", "fixture"),
    [
        ("struct-field-required", {"ref": META_REF, "cand": META_CAND}),
        ("struct-field-typed", {"ref": META_REF, "cand": META_CAND}),
    ],
)
def test_a_constraint_on_a_field_no_query_reads_does_not_cost_a_counterexample(
    name: str, fixture: dict[str, Any]
) -> None:
    rule = CONSTRAINTS[name]
    column, path = constrained(fixture, "column", rule), constrained(fixture, "path", rule)
    assert column.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, column.headline
    assert path.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, path.headline
    assert _outcome(path) == _outcome(column)
    assert path.findings[0].validity is not None
    assert path.findings[0].validity.status == "VALID"


def test_the_report_says_that_a_constrained_column_is_scoped_whole() -> None:
    report = constrained(
        {"ref": META_REF, "cand": META_CAND}, "path", CONSTRAINTS["struct-field-typed"]
    )
    assert report.extensions["sql"]["nested_scope"]["paths"]["orders.meta"] == ["*"]
    unconstrained = constrained({"ref": META_REF, "cand": META_CAND}, "path")
    assert unconstrained.extensions["sql"]["nested_scope"]["paths"]["orders.meta"] == [".channel"]


def test_a_constraint_on_another_column_leaves_the_narrowing_alone() -> None:
    other = _rule("id", minimum=1)
    report = constrained({"ref": META_REF, "cand": META_CAND}, "path", other)
    assert report.extensions["sql"]["nested_scope"]["paths"]["orders.meta"] == [".channel"]


def test_a_constraint_that_names_the_column_through_a_reference_or_a_list_is_found() -> None:
    from isitright.packs.sql.nested_paths import constrained_columns

    columns = {("orders", "meta"), ("orders", "items")}
    by_defs = {
        "$defs": {"m": {"properties": {"meta": {"type": "object"}}}},
        "properties": {"orders": {"items": {"$ref": "#/$defs/m"}}},
    }
    assert constrained_columns(by_defs, columns) == {("orders", "meta")}
    by_required = {"properties": {"orders": {"items": {"required": ["items", "id"]}}}}
    assert constrained_columns(by_required, columns) == {("orders", "items")}
    by_dependent = {"properties": {"orders": {"items": {"dependentRequired": {"id": ["meta"]}}}}}
    assert constrained_columns(by_dependent, columns) == {("orders", "meta")}
    by_combinator = {
        "properties": {"orders": {"items": {"anyOf": [{"properties": {"items": {"minItems": 1}}}]}}}
    }
    assert constrained_columns(by_combinator, columns) == {("orders", "items")}
    assert constrained_columns({"properties": {"orders": {"items": {}}}}, columns) == set()
    assert constrained_columns(None, columns) == set()


def test_a_pattern_of_property_names_cannot_be_read_so_every_column_is_constrained() -> None:
    from isitright.packs.sql.nested_paths import constrained_columns

    columns = {("orders", "meta"), ("orders", "items")}
    for key in (
        "patternProperties",
        "propertyNames",
        "additionalProperties",
        "unevaluatedProperties",
    ):
        schema = {"properties": {"orders": {"items": {key: {"type": "string"}}}}}
        assert constrained_columns(schema, columns) == columns, key


class RegionValidator:
    """A trusted validator the search cannot read: a meta that is present needs a region."""

    @property
    def name(self) -> str:
        return "needs-a-region"

    def __call__(self, state: Any) -> Any:
        from isitright.packs.sql.validation import (
            ValidationFinding,
            ValidatorResult,
            ValidatorStatus,
        )

        bad = [
            row
            for row in state.rows("orders")
            if "'region': None" in str(row["meta"].value)  # a struct whose region is NULL
        ]
        findings = (
            [ValidationFinding(rule_id="region", message="meta.region is NULL")] if bad else []
        )
        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.INVALID if bad else ValidatorStatus.VALID,
            checked_rules=["region"],
            findings=findings,
        )


def test_a_validator_that_cannot_be_read_scopes_every_nested_column_whole() -> None:
    fixture = {"ref": META_REF, "cand": META_CAND}

    def run(scope: str) -> Any:
        return check(
            reference_sql=fixture["ref"],
            candidate_sql=fixture["cand"],
            dialect="bigquery",
            ddl=CONSTRAINED_DDL,
            validator=RegionValidator(),
            config=CheckConfig(max_attempts=200, nested_scope=scope),
        )

    column, path = run("column"), run("path")
    assert column.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, column.headline
    assert path.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, path.headline
    assert _outcome(path) == _outcome(column)
    assert path.extensions["sql"]["nested_scope"]["paths"]["orders.meta"] == ["*"]


# --- the same defect, the same validity tier and the same replay under both scopes -------------
#
# Two scopes that both return NOT_FOUND_WITHIN_BUDGET agree on nothing. On every fixture where the
# defect is known, both must find it, with the same validity tier and a replay that reproduces it.

KNOWN_DEFECT = [
    "unnest-bigquery",
    "unnest-presto",
    "unnest-trino",
    "struct-null-field",
    "null-against-empty-presto",
    "bigquery-example",
    "wide-array-of-structs",
    "wide-struct-field",
    "wide-element-field-null",
    "distinct-struct-in-a-cte",
]


@pytest.mark.parametrize("name", KNOWN_DEFECT)
def test_both_scopes_find_the_known_defect_with_the_same_tier_and_a_reproducing_replay(
    name: str,
) -> None:
    fixture = FIXTURES[name]
    column, path = audit(fixture, "column"), audit(fixture, "path")
    assert column.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, (
        name,
        column.headline,
    )
    assert path.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, (name, path.headline)
    assert _outcome(path) == _outcome(column)
    assert path.findings[0].validity is not None
    assert path.findings[0].validity.status == "VALID"
    assert _outcome(path)[5] is True


def test_the_two_scopes_agree_that_equal_queries_have_no_counterexample_and_search_it() -> None:
    """The other half: with nothing to find, both exhaust the same space and neither is empty-handed
    for want of trying (the search ran, and per-path ran no more attempts). The wide fixtures run
    the reference against itself; ``array-length-bigquery`` keeps its own pair, because the
    equivalence of ``ARRAY_LENGTH(x)`` and ``IFNULL(ARRAY_LENGTH(x), 0)`` is what it asserts (a
    BigQuery array is never NULL)."""
    fixtures = {
        "wide-struct-field": {
            **FIXTURES["wide-struct-field"],
            "cand": FIXTURES["wide-struct-field"]["ref"],
        },
        "wide-array-of-structs": {
            **FIXTURES["wide-array-of-structs"],
            "cand": FIXTURES["wide-array-of-structs"]["ref"],
        },
        "array-length-bigquery": FIXTURES["array-length-bigquery"],
    }
    assert fixtures["array-length-bigquery"]["cand"] != fixtures["array-length-bigquery"]["ref"]
    for name, fixture in fixtures.items():
        column, path = audit(fixture, "column"), audit(fixture, "path")
        assert column.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, name
        assert path.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, name
        assert path.search is not None and column.search is not None
        assert 0 < path.search.attempts <= column.search.attempts


# --- a documented limitation: a constraint on a nested column no query reads ----------------------


def test_a_constraint_on_a_nested_column_no_query_reads_is_still_not_generated() -> None:
    """Documented limitation, the same in both scopes: a column that no query reads is NULL where
    the type allows it, so a constraint that needs a value there leaves no valid world. This test
    records the behavior; it is not a goal. See docs/sql/warehouses.md."""
    needs_meta = {"properties": {"orders": {"items": {"properties": {"meta": {"type": "object"}}}}}}
    fixture = {"ref": "SELECT id FROM d.orders", "cand": "SELECT id + 0 FROM d.orders"}
    column = constrained(fixture, "column", needs_meta)
    path = constrained(fixture, "path", needs_meta)
    for report in (column, path):
        assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
        assert "No generated state satisfied" in report.headline


# --- the default changed: older reports still replay on their recorded world ---------------------


def test_a_report_recorded_before_the_scope_field_replays_on_its_recorded_world(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay reruns the stored states; it never regenerates a world, so the default scope cannot
    change what an older artifact reproduces. Here the scope is removed from the report, and the
    generator and the path resolver are made to fail if replay called them."""
    from isitright.core.evidence import CaseReport
    from isitright.packs.sql import audit as audit_module
    from isitright.packs.sql import replay_report, warehouse_state

    fixture = FIXTURES["wide-element-field-null"]
    report = audit(fixture, "column")
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    data = report.model_dump(mode="json")
    del data["extensions"]["sql"]["nested_scope"]
    older = CaseReport.model_validate(data)

    def refuse(*_: Any, **__: Any) -> Any:
        raise AssertionError("replay must not regenerate a world")

    monkeypatch.setattr(audit_module, "nested_paths", refuse)
    monkeypatch.setattr(warehouse_state, "warehouse_base_state", refuse)
    replayed = replay_report(older)
    assert replayed["reproduced"] is True


def test_column_stays_available_as_an_explicit_option_and_path_is_the_default() -> None:
    from isitright.packs.sql.models import CheckConfig as Config

    assert Config().nested_scope == "path"
    assert Config(nested_scope="column").nested_scope == "column"
