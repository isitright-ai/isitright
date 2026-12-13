# Proposed fixture: pending owner review
"""NaN and the infinities as evidence: written without loss, told apart from SQL NULL, stable when
the reference returns them twice, and replayed. Ordinary comparison is not changed by any of it."""

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from isitright import CheckConfig, check
from isitright.cli import app
from isitright.core.evidence import AuditReport, CaseReport, DivergenceStatus
from isitright.packs.sql.audit import _stability_policy
from isitright.packs.sql.comparison import as_observed, compare_results
from isitright.packs.sql.hosts import SqliteHost
from isitright.packs.sql.mapping import decode
from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ComparisonPolicy,
    QueryResult,
    ResultColumn,
    from_portable,
    portable,
)
from isitright.packs.sql.replaying import export_eval_cases, replay_report, rerun_eval_case
from isitright.packs.sql.reports import ReportFormat, write_case_report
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
    assert math.isnan(decode(written["v"], column))  # type: ignore[arg-type]
    assert decode(written["w"], column) == [INF]
    assert decode(written["x"], column) is None
    assert from_portable({"$float": "large"}) == {"$float": "large"}  # not a tag


# --- stability is not equivalence ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second", "stable"),
    [
        (NAN, NAN, True),
        (NAN, None, False),
        (NAN, 0.0, False),
        (INF, INF, True),
        (INF, -INF, False),
        (INF, 1e308, False),
    ],
)
def test_two_runs_of_a_reference_are_the_same_observation_or_not(
    first: float, second: float | None, stable: bool
) -> None:
    policy = _stability_policy(ComparisonPolicy())
    outcome = compare_results(
        as_observed(_result(first)), as_observed(_result(second)), policy=policy
    )
    assert outcome.matches is stable


def test_a_nested_non_finite_value_is_the_same_observation_twice() -> None:
    def nested(number: float) -> QueryResult:
        cell = CanonicalValue(kind=CanonicalValueKind.JSON, value=[number, 1.0])
        return QueryResult(columns=[ResultColumn(name="x")], rows=[[cell]])

    policy = _stability_policy(ComparisonPolicy())
    assert compare_results(
        as_observed(nested(NAN)), as_observed(nested(NAN)), policy=policy
    ).matches
    assert not compare_results(
        as_observed(nested(NAN)), as_observed(nested(INF)), policy=policy
    ).matches


def test_ordinary_comparison_still_does_not_equate_nan_with_nan() -> None:
    assert not compare_results(_result(NAN), _result(NAN), policy=ComparisonPolicy()).matches
    assert compare_results(_result(INF), _result(INF), policy=ComparisonPolicy()).matches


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


def test_a_persisted_report_with_a_nan_keeps_it_and_replays(tmp_path: Path) -> None:
    """The DuckDB engine refuses a NaN as a whole cell and returns one inside an array."""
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
    assert "--nan-as-zero" in result.output


@pytest.mark.parametrize("command", ["check", "suite"])
def test_the_help_names_nan_as_zero(command: str) -> None:
    result = CliRunner().invoke(app, ["sql", command, "--help"], env={"COLUMNS": "200"})
    assert "nan-as-zero" in result.output
