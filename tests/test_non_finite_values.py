# Proposed fixture: pending owner review
"""NaN and the infinities: written without loss, told apart from SQL NULL and from data that looks
like the writing, equal to themselves when two results are compared, and replayed."""

import importlib.util
import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from isitright import CheckConfig, check
from isitright.cli import app
from isitright.core.evidence import AuditReport, CaseReport, DivergenceStatus
from isitright.core.world import State, diff_states
from isitright.packs.sql.audit import _portable_diff, _stability_policy
from isitright.packs.sql.comparison import compare_results
from isitright.packs.sql.duckdb_exec import _may_compute_non_finite
from isitright.packs.sql.hosts import SqliteHost
from isitright.packs.sql.mapping import decode
from isitright.packs.sql.models import (
    SERIALIZED,
    CanonicalValue,
    CanonicalValueKind,
    ComparisonPolicy,
    QueryResult,
    ResultColumn,
    comparison_policy,
    from_portable,
    portable,
)
from isitright.packs.sql.replaying import export_eval_cases, replay_report, rerun_eval_case
from isitright.packs.sql.reports import ReportFormat, write_case_report
from isitright.packs.sql.results import nested_value
from isitright.packs.sql.schema import ColumnSchema

NAN, INF = float("nan"), float("inf")
NAMED = [(NAN, "NaN"), (INF, "Infinity"), (-INF, "-Infinity")]


def _cell(value: float | None) -> CanonicalValue:
    if value is None:
        return CanonicalValue(kind=CanonicalValueKind.NULL, value=None)
    return CanonicalValue(kind=CanonicalValueKind.FLOAT, value=value)


def _result(*values: float | None) -> QueryResult:
    return QueryResult(columns=[ResultColumn(name="x")], rows=[[_cell(v)] for v in values])


def _strict_json(value: Any) -> str:
    return json.dumps(value, allow_nan=False, sort_keys=True)


def _same(left: float, right: float) -> bool:
    return (math.isnan(left) and math.isnan(right)) or left == right


# --- JSON ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("number", "name"), NAMED, ids=[n for _, n in NAMED])
def test_a_non_finite_float_survives_a_json_round_trip(number: float, name: str) -> None:
    cell = _cell(number)
    assert cell.model_dump(mode="json") == {"kind": "float", "value": name, "engine_type": None}
    assert math.isnan(cell.model_dump()["value"]) or cell.model_dump()["value"] == number
    for text in (cell.model_dump_json(), _strict_json(cell.model_dump(mode="json"))):
        loaded = CanonicalValue.model_validate_json(text)
        assert loaded.kind is CanonicalValueKind.FLOAT
        assert isinstance(loaded.value, float) and _same(loaded.value, number)


def test_the_three_values_and_null_stay_apart() -> None:
    cells = [_cell(v) for v in (NAN, INF, -INF, None)]
    written = [c.model_dump_json() for c in cells]
    assert len(set(written)) == 4
    loaded = [CanonicalValue.model_validate_json(t) for t in written]
    assert [c.kind.value for c in loaded] == ["float", "float", "float", "null"]
    for number in (NAN, INF, -INF):
        assert not compare_results(
            _result(number), _result(None), policy=ComparisonPolicy()
        ).matches


def test_text_that_spells_a_non_finite_value_stays_text() -> None:
    text = CanonicalValue(kind=CanonicalValueKind.TEXT, value="NaN")
    loaded = CanonicalValue.model_validate_json(text.model_dump_json())
    assert loaded.kind is CanonicalValueKind.TEXT and loaded.value == "NaN"


def test_a_nested_value_keeps_non_finite_elements() -> None:
    nested = CanonicalValue(
        kind=CanonicalValueKind.JSON, value={"a": [NAN, INF, -INF, None, "NaN"]}
    )
    written = nested.model_dump(mode="json")
    assert written["value"] == {
        "a": [{"$float": "NaN"}, {"$float": "Infinity"}, {"$float": "-Infinity"}, None, "NaN"]
    }
    loaded = CanonicalValue.model_validate_json(_strict_json(written))
    values = loaded.value["a"]  # type: ignore[index,call-overload]
    assert math.isnan(values[0]) and values[1:] == [INF, -INF, None, "NaN"]


def test_a_recorded_state_row_keeps_non_finite_values() -> None:
    row = {"v": NAN, "w": [INF], "x": None}
    written = json.loads(_strict_json(portable(row)))
    column = ColumnSchema(0, "v", "REAL", False, None, 0, 0)
    assert math.isnan(decode(from_portable(written["v"]), column))  # type: ignore[arg-type]
    assert decode(from_portable(written["w"]), column) == [INF]
    assert decode(written["x"], column) is None
    # decode alone reads no tags: it is applied to engine values too
    assert decode(written["v"], column) == {"$float": "NaN"}
    assert from_portable({"$float": "large"}) == {"$float": "large"}  # not a tag


# --- two observed results ------------------------------------------------------------------------

DUCKDB_DDL = "CREATE TABLE d.t (id INT64 NOT NULL, v FLOAT64)"


def _value(value: Any, kind: str = "float") -> CanonicalValue:
    return CanonicalValue.model_validate({"kind": kind, "value": value})


def _rows(*cells: CanonicalValue, width: int = 1) -> QueryResult:
    rows = [list(cells[i : i + width]) for i in range(0, len(cells), width)]
    return QueryResult(columns=[ResultColumn(name=f"c{i}") for i in range(width)], rows=rows)


def _match(left: QueryResult, right: QueryResult, **policy: Any) -> bool:
    built = comparison_policy(CheckConfig.model_validate(policy))
    return compare_results(left, right, policy=built).matches


MODES: dict[str, dict[str, Any]] = {
    "ordered": {"ordering_policy": "ordered"},
    "unordered": {"ordering_policy": "unordered"},
    "unordered exact floats": {"ordering_policy": "unordered", "float_mode": "exact"},
    "set": {"ordering_policy": "unordered", "rows_as_set": True},
    "vectors": {"ordering_policy": "unordered", "column_vectors": True},
    "ordered vectors": {"ordering_policy": "ordered", "column_vectors": True},
    "text-sorted vectors": {
        "ordering_policy": "unordered",
        "column_vectors": True,
        "vector_sort": "text",
    },
    "by value": {"ordering_policy": "unordered", "numeric_policy": "by_value"},
}


@pytest.mark.parametrize("mode", list(MODES))
def test_matching_non_finite_values_match_in_every_comparison(mode: str) -> None:
    values = [NAN, 1.0, INF, -INF, 2.0]
    left = _result(*values)
    ordered = MODES[mode]["ordering_policy"] == "ordered"
    right = _result(*(values if ordered else reversed(values)))
    assert _match(left, right, **MODES[mode])


@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize(
    ("reference", "candidate"),
    [(NAN, 0.0), (NAN, None), (NAN, 42.0), (NAN, INF), (INF, -INF), (INF, 1e308), (-INF, 0.0)],
)
def test_a_non_finite_value_differs_from_everything_else(
    mode: str, reference: float, candidate: float | None
) -> None:
    assert not _match(_result(reference), _result(candidate), **MODES[mode])


@pytest.mark.parametrize("mode", list(MODES))
def test_nan_as_zero_is_a_separate_rule(mode: str) -> None:
    assert _match(_result(NAN), _result(NAN), **MODES[mode], nan_as_zero=True)
    assert _match(_result(NAN), _result(0.0), **MODES[mode], nan_as_zero=True)
    assert not _match(_result(NAN), _result(0.0), **MODES[mode])
    assert not _match(_result(NAN), _result(None), **MODES[mode], nan_as_zero=True)


@pytest.mark.parametrize("mode", ["unordered", "unordered exact floats", "vectors"])
def test_the_number_of_nans_counts_in_a_multiset(mode: str) -> None:
    assert not _match(_result(NAN, NAN, 1.0), _result(NAN, 1.0, 1.0), **MODES[mode])
    assert _match(_result(NAN, 1.0, NAN), _result(1.0, NAN, NAN), **MODES[mode])


def test_a_set_counts_nan_once() -> None:
    assert _match(_result(NAN, NAN, 1.0), _result(NAN, 1.0), **MODES["set"])


def test_nan_beside_a_tolerance_in_the_same_rows() -> None:
    left = _rows(_value(NAN), _value(1.0), _value(2.0), _value(NAN), width=2)
    right = _rows(_value(2.0 + 1e-12), _value(NAN), _value(NAN), _value(1.0 + 1e-12), width=2)
    assert _match(left, right, ordering_policy="unordered")
    assert not _match(left, right, ordering_policy="unordered", float_mode="exact")


@pytest.mark.parametrize("name", ["NaN", "Infinity", "-Infinity"])
def test_decimal_non_finite_values_compare_like_numbers(name: str) -> None:
    decimal = _rows(_value(name, "decimal"))
    other = _rows(_value("Infinity" if name != "Infinity" else "-Infinity", "decimal"))
    same_float = _rows(_value(name))
    for mode in ("ordered", "unordered", "set", "vectors", "by value"):
        assert _match(decimal, decimal, **MODES[mode]), mode
        assert not _match(decimal, other, **MODES[mode]), mode
    # the numeric policy still decides whether a decimal equals a float
    for mode in ("ordered", "unordered"):
        assert not _match(decimal, same_float, **MODES[mode]), mode
        assert _match(decimal, same_float, **MODES[mode], numeric_policy="by_value"), mode


def test_nested_nan_matches_in_every_comparison_and_ordinary_nesting_is_unchanged() -> None:
    nan = _rows(_value([NAN, {"a": NAN}], "json"))
    again = _rows(_value([float("nan"), {"a": float("nan")}], "json"))
    for mode in (
        "ordered",
        "unordered",
        "set",
        "vectors",
        "ordered vectors",
        "text-sorted vectors",
    ):
        assert _match(nan, again, **MODES[mode]), mode
        assert _match(_rows(_value([1], "json")), _rows(_value([1.0], "json")), **MODES[mode])
        assert not _match(nan, _rows(_value([0.0, {"a": NAN}], "json")), **MODES[mode]), mode


@pytest.mark.parametrize("mode", ["vectors", "ordered vectors", "text-sorted vectors"])
def test_matching_nested_nans_in_a_column_of_several_match(mode: str) -> None:
    def column() -> QueryResult:
        return _rows(_value([float("nan"), 1.0], "json"), _value([2.0, float("nan")], "json"))

    assert _match(column(), column(), **MODES[mode])
    other = _rows(_value([float("nan"), 1.0], "json"), _value([2.0, 0.0], "json"))
    assert not _match(column(), other, **MODES[mode])


def test_two_runs_of_a_reference_are_compared_as_any_results() -> None:
    policy = _stability_policy(ComparisonPolicy())
    for first, second, stable in (
        (NAN, NAN, True),
        (NAN, None, False),
        (NAN, 0.0, False),
        (INF, INF, True),
        (INF, -INF, False),
    ):
        outcome = compare_results(_result(first), _result(second), policy=policy)
        assert outcome.matches is stable, (first, second)


# --- data that looks like the writing ------------------------------------------------------------


@pytest.mark.parametrize(
    "literal",
    [
        {"$float": "NaN"},
        {"$float": [1, 2]},
        {"$float": {"$float": "NaN"}},
        {"$literal": {"$float": "NaN"}},
        {"$literal": 1},
        {"$bytes": "AA=="},
        [{"a": {"$float": "Infinity"}}],
    ],
    ids=lambda v: json.dumps(v),
)
def test_data_that_looks_like_a_tag_comes_back_as_it_was(literal: Any) -> None:
    assert from_portable(json.loads(_strict_json(portable(literal)))) == literal
    cell = CanonicalValue(kind=CanonicalValueKind.JSON, value=literal)
    assert cell.value == literal  # building a value never decodes it
    text = cell.model_dump_json()
    assert CanonicalValue.model_validate_json(text).value == literal
    loaded = CanonicalValue.model_validate(json.loads(text), context=SERIALIZED)
    assert loaded.value == literal


def test_a_real_nan_differs_from_a_literal_that_looks_like_it() -> None:
    real = CanonicalValue(kind=CanonicalValueKind.JSON, value=[NAN])
    literal = CanonicalValue(kind=CanonicalValueKind.JSON, value=[{"$float": "NaN"}])
    assert real.model_dump_json() != literal.model_dump_json()
    assert not _match(_rows(real), _rows(literal))
    loaded = [CanonicalValue.model_validate_json(c.model_dump_json()) for c in (real, literal)]
    assert math.isnan(loaded[0].value[0])  # type: ignore[index,arg-type]
    assert loaded[1].value == [{"$float": "NaN"}]


def test_an_engine_mapping_that_looks_like_bytes_is_not_bytes() -> None:
    real = nested_value({"v": b"\x00"}, None)
    literal = nested_value({"v": {"$bytes": "AA=="}}, None)
    assert real.value == {"v": {"$bytes": "AA=="}}
    assert literal.value == {"v": {"$literal": {"$bytes": "AA=="}}}
    assert not _match(_rows(real), _rows(literal))


def test_a_nested_column_keeps_a_mapping_that_looks_like_bytes() -> None:
    marker = {"$bytes": "AA=="}
    blob = ColumnSchema(0, "v", "BLOB", False, None, 0, 0)
    document = ColumnSchema(0, "v", "JSONB", False, None, 0, 0)
    assert decode(marker, blob) == b"\x00"
    assert decode(marker, document) == marker


# --- engines -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["CAST('nan' AS FLOAT64)", "CAST('inf' AS FLOAT64)", "[CAST('nan' AS FLOAT64)]"]
)
def test_a_query_returning_a_non_finite_value_agrees_with_itself(value: str) -> None:
    sql = f"SELECT {value} AS v FROM t"
    report = check(
        ddl=DUCKDB_DDL,
        dialect="bigquery",
        reference_sql=sql,
        candidate_sql=sql,
        config=CheckConfig(max_attempts=10, minimization_max_attempts=10),
    )
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, report.errors


@pytest.mark.parametrize(
    ("literal", "written"),
    [("nan", "NaN"), ("inf", "Infinity"), ("-inf", "-Infinity")],
)
def test_a_scalar_duckdb_non_finite_value_is_recorded_and_replayed(
    tmp_path: Path, literal: str, written: str
) -> None:
    report = check(
        ddl=DUCKDB_DDL,
        dialect="bigquery",
        reference_sql=f"SELECT CAST('{literal}' AS FLOAT64) AS v FROM t",
        candidate_sql="SELECT CAST(0 AS FLOAT64) AS v FROM t",
        config=CheckConfig(max_attempts=10, minimization_max_attempts=10),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.errors
    loaded, _ = _round_trip(report, tmp_path / "out")
    cell = loaded.findings[0].divergence["reference_result"]["rows"][0][0]
    assert (cell["kind"], cell["value"]) == ("float", written)
    _replays(loaded)


@pytest.mark.parametrize(
    ("expression", "dialect"),
    [
        ("v / 0.0", "postgres"),
        ("(v + 1) * 1e308 * 10", "postgres"),
        ("EXP(v + 1000)", "bigquery"),
        ("EXP(1000)", "bigquery"),  # a function alone
        ("SUM(v * 1e308)", "bigquery"),
    ],
)
def test_an_infinity_from_an_operation_the_database_rejects_is_not_a_result(
    expression: str, dialect: str
) -> None:
    """DuckDB returns an infinity where PostgreSQL and BigQuery raise an error."""
    postgres = dialect == "postgres"
    ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY, v DOUBLE PRECISION NOT NULL)"
    report = check(
        ddl=ddl if postgres else "CREATE TABLE d.t (id INT64 NOT NULL, v FLOAT64 NOT NULL)",
        reference_sql=f"SELECT {expression} AS x FROM t",
        candidate_sql="SELECT v AS x FROM t"
        if "SUM" not in expression
        else "SELECT SUM(v) AS x FROM t",
        config=CheckConfig(max_attempts=5, minimization_max_attempts=0),
        **({"engine": "duckdb"} if postgres else {"dialect": dialect}),  # type: ignore[arg-type]
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "non-finite" in report.errors[0]["message"]


def _database(path: Path, values: list[float]) -> Path:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v REAL)")
        connection.executemany("INSERT INTO t VALUES (?, ?)", list(enumerate(values, 1)))
        connection.commit()
    return path


def _patch_runs(monkeypatch: pytest.MonkeyPatch, first: float, second: float) -> None:
    """The reference's two runs on the original data return ``first`` and then ``second``. SQLite
    turns NaN into NULL, so a NaN has to be put in."""
    original = SqliteHost.run_each

    def run_each(self: SqliteHost, state: Any, queries: list[str], **kw: Any) -> Any:
        outputs = original(self, state, queries, **kw)
        if len(queries) == 3:
            outputs[0], outputs[2] = _result(first), _result(second)
        return outputs

    monkeypatch.setattr(SqliteHost, "run_each", run_each)


def _unstable(report: CaseReport) -> bool:
    return any("two runs" in error["message"] for error in report.errors)


@pytest.mark.parametrize(("second", "unstable"), [(NAN, False), (0.0, True)])
def test_an_audit_tells_a_repeated_nan_from_a_changed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: float, unstable: bool
) -> None:
    database = _database(tmp_path / "d.sqlite", [1.0])
    _patch_runs(monkeypatch, NAN, second)
    report = check(
        database=database,
        reference_sql="SELECT v FROM t",
        candidate_sql="SELECT v FROM t",
        config=CheckConfig(max_attempts=5, minimization_max_attempts=0),
    )
    assert _unstable(report) is unstable
    if unstable:
        assert report.divergence_status is DivergenceStatus.INCONCLUSIVE


# --- reports, replay, eval cases -----------------------------------------------------------------


def _round_trip(report: CaseReport, directory: Path) -> tuple[CaseReport, str]:
    written = write_case_report(report, directory, ReportFormat.JSON)
    names = {path.name for path in written if path.suffix == ".json"}
    assert names == {"case_report.json", "replay.json"}
    for name in names:  # every JSON file is standard JSON
        json.loads(
            (directory / name).read_text("utf-8"),
            parse_constant=lambda constant: pytest.fail(f"non-standard JSON: {constant}"),
        )
    text = (directory / "case_report.json").read_text("utf-8")
    return AuditReport.model_validate_json(text).cases[0], text


def _replays(report: CaseReport) -> None:
    assert replay_report(report)["reproduced"] is True
    (case,) = export_eval_cases(report)
    _strict_json(case.model_dump(mode="json"))
    assert rerun_eval_case(case)["reproduced"] is True


@pytest.mark.parametrize(
    ("values", "candidate", "expected"),
    [
        ([1.0], "SELECT 9e999 AS v FROM t", "Infinity"),
        ([1.0], "SELECT -9e999 AS v FROM t", "-Infinity"),
        ([INF, 1.0], "SELECT v FROM t WHERE v < 10", None),
    ],
    ids=["result", "negative result", "database row"],
)
def test_a_persisted_report_with_infinities_loads_replays_and_exports(
    tmp_path: Path, values: list[float], candidate: str, expected: str | None
) -> None:
    database = _database(tmp_path / "d.sqlite", values)
    report = check(
        database=database,
        reference_sql="SELECT v FROM t",
        candidate_sql=candidate,
        config=CheckConfig(max_attempts=20, minimization_max_attempts=10),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    loaded, _ = _round_trip(report, tmp_path / "out")
    divergence = loaded.findings[0].divergence
    if expected is None:  # the row that made the difference is still an infinity, not NULL
        assert {"$float": "Infinity"} in [row["v"] for row in divergence["candidate_state"]["t"]]
        assert divergence["reference_result"]["rows"][0][0]["value"] == "Infinity"
    else:
        assert divergence["candidate_result"]["rows"][0][0]["value"] == expected
    _replays(loaded)


def test_a_row_removed_by_minimization_keeps_its_value(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [INF, 1.0])
    report = check(
        database=database,
        reference_sql="SELECT v FROM t",
        candidate_sql="SELECT v + 9e999 AS v FROM t",
        config=CheckConfig(max_attempts=20, minimization_max_attempts=20),
    )
    loaded, _ = _round_trip(report, tmp_path / "out")
    removed = loaded.findings[0].world_diff["removed"]
    assert [atom["entity"]["v"] for atom in removed] == [{"$float": "Infinity"}]


@pytest.mark.parametrize("column", ["$float", "$literal"])
def test_a_changed_column_named_like_a_tag_keeps_its_name_and_values(column: str) -> None:
    def state(value: Any) -> State:
        return State({"t": ({"id": 1, column: value},)}, {"t": "id"}, {})

    for before, after, written in (
        ("a", "b", "b"),
        (1.0, INF, {"$float": "Infinity"}),
        ("a", {"$float": "NaN"}, {"$literal": {"$float": "NaN"}}),
    ):
        diff = json.loads(_strict_json(_portable_diff(diff_states(state(before), state(after)))))
        (changed,) = diff["changed"]
        assert set(changed["fields"]) == {column}
        fields = changed["fields"][column]
        assert (fields["before"], fields["after"]) == (before, written)
        assert from_portable(fields["after"]) == after


def test_a_persisted_report_with_a_nan_keeps_it_and_replays(tmp_path: Path) -> None:
    """A NaN the query was given, inside an array, on the DuckDB engine."""
    report = check(
        ddl="CREATE TABLE d.t (id INT64 NOT NULL, v FLOAT64)",
        dialect="bigquery",
        reference_sql="SELECT [CAST('nan' AS FLOAT64), CAST(1 AS FLOAT64)] AS v FROM t",
        candidate_sql="SELECT [CAST(0 AS FLOAT64), CAST(1 AS FLOAT64)] AS v FROM t",
        config=CheckConfig(max_attempts=10, minimization_max_attempts=10),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    loaded, _ = _round_trip(report, tmp_path / "out")
    cell = loaded.findings[0].divergence["reference_result"]["rows"][0][0]
    assert cell["value"] == [{"$float": "NaN"}, 1.0]
    _replays(loaded)


PG_DDL = "CREATE TABLE t (id INTEGER PRIMARY KEY, v DOUBLE PRECISION NOT NULL)"
HAS_POSTGRES = all(
    importlib.util.find_spec(name) is not None for name in ("embedded_postgres", "psycopg")
)


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_a_postgresql_server_returns_non_finite_values_as_results(tmp_path: Path) -> None:
    """PostgreSQL raises its own errors, so a NaN or infinity it returns is a result."""
    for value in ("NaN", "Infinity"):
        sql = f"SELECT CAST('{value}' AS DOUBLE PRECISION) AS v FROM t"
        same, different = (
            check(
                engine="postgres",
                ddl=PG_DDL,
                reference_sql=sql,
                candidate_sql=candidate,
                config=CheckConfig(max_attempts=5, minimization_max_attempts=5),
            )
            for candidate in (sql, "SELECT CAST(0 AS DOUBLE PRECISION) AS v FROM t")
        )
        assert same.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, same.errors
        assert different.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
        loaded, _ = _round_trip(different, tmp_path / value)
        assert loaded.findings[0].divergence["reference_result"]["rows"][0][0]["value"] == value
        _replays(loaded)


# --- emulated non-finite values: inside containers, and from conversions -------------------------


def _emulated(dialect: str, expression: str) -> CaseReport:
    """``expression`` as the reference against a finite candidate, on the DuckDB emulation."""
    if dialect == "postgres":
        ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY, v DOUBLE PRECISION NOT NULL)"
        engine: dict[str, str] = {"engine": "duckdb"}
    else:
        integer, real = ("INT64", "FLOAT64") if dialect == "bigquery" else ("BIGINT", "DOUBLE")
        ddl = f"CREATE TABLE d.t (id {integer} NOT NULL, v {real} NOT NULL)"
        engine = {"dialect": dialect}
    return check(
        ddl=ddl,
        reference_sql=f"SELECT {expression} AS x FROM t",
        candidate_sql="SELECT v AS x FROM t",
        config=CheckConfig(max_attempts=5, minimization_max_attempts=0),
        **engine,  # type: ignore[arg-type]
    )


def _refused(report: CaseReport) -> None:
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.findings
    assert "non-finite" in report.errors[0]["message"]


@pytest.mark.parametrize(
    "expression",
    [
        "[EXP(1000)]",
        "[[EXP(v + 1000)]]",
        "STRUCT(EXP(1000) AS a)",
        "STRUCT([EXP(1000)] AS a)",
    ],
)
def test_a_computed_infinity_inside_a_container_is_not_a_result(expression: str) -> None:
    _refused(_emulated("bigquery", expression))


@pytest.mark.parametrize(
    ("dialect", "expression"),
    [
        ("bigquery", "CAST('1e400' AS FLOAT64)"),
        ("bigquery", "[CAST('1e400' AS FLOAT64)]"),
        ("bigquery", "SAFE_CAST('1e400' AS FLOAT64)"),
        ("bigquery", "1e400"),
        ("postgres", "CAST('1e400' AS DOUBLE PRECISION)"),
        ("trino", "CAST('1e400' AS DOUBLE)"),
        # converted implicitly, without a CAST
        ("bigquery", "COALESCE(CAST(NULL AS FLOAT64), '1e400')"),
        ("postgres", "COALESCE(CAST(NULL AS REAL), '1e39')"),
        ("postgres", "COALESCE(CAST(NULL AS DOUBLE PRECISION), '+infinity')"),
        ("trino", "COALESCE(CAST(NULL AS DOUBLE), 'inf')"),
        ("trino", "COALESCE(CAST(NULL AS DOUBLE), 'nan')"),
        ("presto", "COALESCE(CAST(NULL AS DOUBLE), 'infinity')"),
        # DuckDB reads these words and the emulated database does not
        ("trino", "CAST('inf' AS DOUBLE)"),
        ("trino", "CAST('nan' AS DOUBLE)"),
        ("presto", "CAST('infinity' AS DOUBLE)"),
        ("postgres", "CAST('+infinity' AS DOUBLE PRECISION)"),
    ],
)
def test_an_unverified_non_finite_conversion_is_not_accepted_as_evidence(
    dialect: str, expression: str
) -> None:
    _refused(_emulated(dialect, expression))


@pytest.mark.parametrize(
    ("dialect", "expression"),
    [
        ("bigquery", "CAST('inf' AS FLOAT64)"),
        ("bigquery", "CAST('-Infinity' AS FLOAT64)"),
        ("bigquery", "CAST('NaN' AS FLOAT64)"),
        ("bigquery", "STRUCT(CAST(NULL AS FLOAT64) AS a, CAST('nan' AS FLOAT64) AS b)"),
        ("bigquery", "STRUCT(CAST('nan' AS FLOAT64) AS a, [CAST('+inf' AS FLOAT64)] AS b)"),
        ("postgres", "CAST('Infinity' AS DOUBLE PRECISION)"),
        ("postgres", "CAST('nan' AS DOUBLE PRECISION)"),
        ("postgres", "COALESCE(CAST(NULL AS DOUBLE PRECISION), 'Infinity')"),
        ("trino", "CAST('Infinity' AS DOUBLE)"),
        ("trino", "CAST('NaN' AS DOUBLE)"),
        ("presto", "CAST('-Infinity' AS DOUBLE)"),
    ],
)
def test_a_non_finite_value_the_database_accepts_is_a_result(dialect: str, expression: str) -> None:
    report = _emulated(dialect, expression)
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.errors


@pytest.mark.parametrize("dialect", ["bigquery", "trino", "presto"])
def test_text_that_stays_text_is_not_affected(dialect: str) -> None:
    ddl = (
        "CREATE TABLE d.t (id INT64 NOT NULL)"
        if dialect == "bigquery"
        else ("CREATE TABLE d.t (id BIGINT NOT NULL)")
    )
    report = check(
        ddl=ddl,
        dialect=dialect,
        reference_sql="SELECT 'nan' AS a, '1e39' AS b FROM t",
        candidate_sql="SELECT 'nan' AS a, 'inf' AS b FROM t",
        config=CheckConfig(max_attempts=5, minimization_max_attempts=0),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.errors


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        # a column may hold '1e400', which no literal in the query shows
        ("SELECT CAST(s AS DOUBLE) FROM t", True),
        ("SELECT TRY_CAST(s AS DOUBLE) FROM t", True),
        ("SELECT CAST(v AS REAL) FROM t", True),
        ("SELECT CAST([s] AS DOUBLE[]) FROM t", True),
        ("SELECT s, v FROM t", False),
        ("SELECT CAST(v AS BIGINT), CAST(v AS VARCHAR) FROM t", False),
    ],
)
def test_converting_a_column_to_a_float_type_is_an_operation(sql: str, refused: bool) -> None:
    for target in (None, "bigquery", "trino"):
        assert _may_compute_non_finite(sql, target) is refused, target


def test_a_refused_candidate_is_not_reported_as_a_candidate_error() -> None:
    """Not knowing what the database would return is not knowing that it fails."""
    report = check(
        ddl="CREATE TABLE d.t (id INT64 NOT NULL, v FLOAT64 NOT NULL)",
        dialect="bigquery",
        reference_sql="SELECT v AS x FROM t",
        candidate_sql="SELECT EXP(v + 1000) AS x FROM t",
        config=CheckConfig(max_attempts=5, minimization_max_attempts=0),
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert not report.findings


# --- names are structure, not data ---------------------------------------------------------------


@pytest.mark.parametrize("column", ["$float", "$literal", "$bytes"])
def test_a_row_with_a_column_named_like_a_tag_replays_without_loss(
    tmp_path: Path, column: str
) -> None:
    database = tmp_path / "d.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        # the column is the key, so a row and a diff entry hold that one name and nothing else
        connection.execute(f'CREATE TABLE t ("{column}" TEXT PRIMARY KEY)')
        connection.executemany("INSERT INTO t VALUES (?)", [("NaN",), ("kept",)])
        connection.commit()
    report = check(
        database=database,
        reference_sql=f'SELECT "{column}" FROM t',
        candidate_sql=f"""SELECT "{column}" FROM t WHERE "{column}" <> 'NaN'""",
        config=CheckConfig(max_attempts=20, minimization_max_attempts=20),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.errors
    loaded, _ = _round_trip(report, tmp_path / "out")
    finding = loaded.findings[0]
    rows = finding.divergence["candidate_state"]["t"]
    assert rows and all(set(row) == {column} for row in rows)
    changed = [*finding.world_diff["added"], *finding.world_diff["removed"]]
    assert changed and all(set(atom["entity"]) == {column} for atom in changed)
    _replays(loaded)


# --- --nan-as-zero -------------------------------------------------------------------------------


def _cli(tmp_path: Path, *extra: str) -> Any:
    database = _database(tmp_path / "d.sqlite", [1.0])
    query = tmp_path / "q.sql"
    query.write_text("SELECT v FROM t", encoding="utf-8")
    return CliRunner().invoke(
        app,
        ["sql", "check", "--database", str(database), "--reference", str(query),
         "--candidate", str(query), "--max-attempts", "5",
         "--output-dir", str(tmp_path / "out"), *extra],
    )  # fmt: skip


@pytest.mark.parametrize(("flags", "recorded"), [((), False), (("--nan-as-zero",), True)])
def test_nan_as_zero_is_off_unless_asked_for(
    tmp_path: Path, flags: tuple[str, ...], recorded: bool
) -> None:
    result = _cli(tmp_path, *flags)
    assert result.exit_code == 0, result.output
    text = (tmp_path / "out" / "case_report.json").read_text("utf-8")
    assert json.loads(text)["cases"][0]["comparison_policy"]["nan_as_zero"] is recorded


def test_nan_as_zero_cannot_be_combined_with_a_preset(tmp_path: Path) -> None:
    result = _cli(tmp_path, "--preset", "spider2", "--nan-as-zero")
    assert result.exit_code != 0
    # CI forces colour, which splits an option name with escape codes
    assert "--nan-as-zero" in re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", result.output)


@pytest.mark.parametrize("command", ["check", "suite"])
def test_the_help_names_nan_as_zero(command: str) -> None:
    result = CliRunner().invoke(app, ["sql", command, "--help"], env={"COLUMNS": "200"})
    assert "nan-as-zero" in result.output
