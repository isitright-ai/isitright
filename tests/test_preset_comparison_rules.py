# Proposed fixture: pending owner review
"""The comparison rules a benchmark preset turns on. Each is shown under its preset and as off in
a regular comparison, then recorded in a report and reproduced by replay and eval-case export."""

import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from isitright import CheckConfig, check
from isitright.core.evidence import DivergenceStatus
from isitright.core.replay import ReplayArtifact
from isitright.packs.sql.comparison import compare_results
from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ComparisonPolicy,
    QueryResult,
    ResultColumn,
    VectorSort,
    VectorTolerance,
    comparison_policy,
)
from isitright.packs.sql.presets import preset_fields
from isitright.packs.sql.replaying import (
    artifact_from_report,
    export_eval_cases,
    replay_artifact,
    replay_report,
    rerun_eval_case,
)

RULES = (
    "nan_as_zero",
    "booleans_as_numbers",
    "vector_tolerance",
    "vector_sort",
    "empty_results_ignore_columns",
)


def _cell(value: Any) -> CanonicalValue:
    kind = CanonicalValueKind
    if value is None:
        return CanonicalValue(kind=kind.NULL, value=None)
    if isinstance(value, bool):
        return CanonicalValue(kind=kind.BOOLEAN, value=value)
    if isinstance(value, int):
        return CanonicalValue(kind=kind.INTEGER, value=value)
    if isinstance(value, float):
        return CanonicalValue(kind=kind.FLOAT, value=value)
    if isinstance(value, Decimal):
        return CanonicalValue(kind=kind.DECIMAL, value=str(value))
    return CanonicalValue(kind=kind.TEXT, value=value)


def _result(values: list[Any], columns: tuple[str, ...] = ("x",)) -> QueryResult:
    rows = [list(v) if isinstance(v, tuple) else [v] for v in values]
    return QueryResult(
        columns=[ResultColumn(name=n) for n in columns],
        rows=[[_cell(v) for v in row] for row in rows],
    )


def _preset(name: str, **updates: Any) -> ComparisonPolicy:
    return comparison_policy(CheckConfig.model_validate({**preset_fields(name), **updates}))


def _regular(**updates: Any) -> ComparisonPolicy:
    """A regular comparison that asks for the same vector rule, so only the new rules differ."""
    return comparison_policy(CheckConfig.model_validate(updates))


VECTORS: dict[str, Any] = {
    "column_vectors": True,
    "ordering_policy": "unordered",
    "float_absolute_tolerance": 1e-2,
}


def _matches(policy: ComparisonPolicy, reference: list[Any], candidate: list[Any]) -> bool:
    return compare_results(_result(reference), _result(candidate), policy=policy).matches


def test_every_rule_is_off_by_default() -> None:
    for policy in (ComparisonPolicy(), _regular()):
        assert policy.nan_as_zero is False
        assert policy.booleans_as_numbers is False
        assert policy.vector_tolerance is VectorTolerance.ABSOLUTE
        assert policy.vector_sort is VectorSort.NUMERIC
        assert policy.empty_results_ignore_columns is False


def test_every_configured_rule_reaches_the_policy() -> None:
    changed = {
        "nan_as_zero": True,
        "booleans_as_numbers": True,
        "vector_tolerance": VectorTolerance.ISCLOSE,
        "vector_sort": VectorSort.TEXT,
        "empty_results_ignore_columns": True,
    }
    assert set(changed) == set(RULES)
    policy = comparison_policy(CheckConfig(**changed))
    assert {name: getattr(policy, name) for name in RULES} == changed


# --- relative tolerance --------------------------------------------------------------------------


def test_the_spider2_preset_applies_and_records_both_tolerances() -> None:
    policy = _preset("spider2")
    assert policy.float_relative_tolerance == 1e-9
    assert policy.float_absolute_tolerance == 1e-2
    assert policy.vector_tolerance is VectorTolerance.ISCLOSE
    assert _matches(policy, [1000000000000.0], [1000000000500.0])
    assert not _matches(policy, [1000000000000.0], [1000000002000.0])
    assert _matches(policy, [1.0], [1.005])  # the absolute part
    # ordered vectors take the same tolerance
    ordered = _preset("spider2", ordering_policy="ordered")
    assert _matches(ordered, [1000000000000.0], [1000000000500.0])


def test_a_regular_vector_comparison_applies_the_absolute_tolerance_only() -> None:
    # the default relative tolerance of 1e-9 is on the policy and vectors do not apply it
    policy = _regular(**VECTORS)
    assert policy.float_relative_tolerance == 1e-9
    assert not _matches(policy, [1000000000000.0], [1000000000500.0])


# --- text sort -----------------------------------------------------------------------------------

LEFT, RIGHT = [5, 9.999], [5, 10.001]


def test_the_spider2_preset_sorts_vectors_as_text() -> None:
    assert not _matches(_preset("spider2"), LEFT, RIGHT)  # 5 pairs with 10.001
    assert _matches(_preset("spider2", vector_sort="numeric"), LEFT, RIGHT)
    assert _matches(_preset("spider2"), [2, 10], [10, 2])  # any one order pairs equal values
    # a comparison in order does not sort at all
    assert _matches(_preset("spider2", ordering_policy="ordered"), LEFT, RIGHT)


def test_a_regular_vector_comparison_sorts_numbers_by_value() -> None:
    assert _matches(_regular(**VECTORS), LEFT, RIGHT)


@pytest.mark.parametrize(
    ("reference", "candidate", "same"),
    [
        # an int column is read as ints and a column with a float as floats: 5 is "5" or "5.0",
        # and both come before "50" and "50.0"
        ([5, 50], [50.0, 5.0], True),
        # "007" is read as the integer 7 and sorts after 10
        (["007", 10], [10, 7], True),
        # a NULL counted as 0 sorts as 0, before 10.0
        ([None, 10], [10, 0], True),
        # 1e16 is written with an exponent in a float column, so it sorts before 5.0
        ([10000000000000000.0, 5.0], [5.0, 10000000000000000.0], True),
        # floats that differ only after the point are sorted by all their digits
        ([1.5, 1.2], [1.2, 1.5], True),
        # an int column and a float column write 1e16 differently ("10000000000000000" sorts
        # before "12", "1e+16" after it), and the evaluator pairs unlike values then
        ([10000000000000000.0, 12.0], [12, 10000000000000000], False),
        # other text keeps numbers as written
        (["b", "10", "9"], ["9", "b", "10"], True),
    ],
)
def test_the_text_sort_pairs_equal_values(
    reference: list[Any], candidate: list[Any], same: bool
) -> None:
    assert _matches(_preset("spider2"), reference, candidate) is same


def test_the_text_sort_reads_the_column_as_returned_and_compares_the_normalized_one() -> None:
    # decimals are read back from CSV as floats ("1.5", not "1.50")
    assert _matches(
        _preset("spider2"), [Decimal("1.50"), Decimal("12.00")], [Decimal("12"), Decimal("1.5")]
    )
    # a column that holds only text that reads as numbers is a number column
    assert _matches(_preset("spider2"), ["9.999", "5"], [5, 9.999])


# --- NaN -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("nan", [float("nan"), Decimal("NaN")])
def test_the_spider2_preset_reads_a_numeric_nan_as_zero(nan: Any) -> None:
    assert _matches(_preset("spider2"), [nan], [0])
    assert _matches(_preset("spider2", ordering_policy="ordered"), [nan], [0])


@pytest.mark.parametrize("nan", [float("nan"), Decimal("NaN")])
def test_a_regular_comparison_keeps_nan_apart_from_zero(nan: Any) -> None:
    assert not _matches(_regular(**VECTORS), [nan], [0])
    assert not _matches(_regular(), [nan], [0])
    assert not _matches(_regular(null_as_zero=True), [nan], [0])


def test_text_is_never_read_as_nan() -> None:
    assert not _matches(_preset("spider2"), ["NaN"], [0])
    assert not _matches(_preset("spider2"), ["nan"], [0])


# --- booleans ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("flag", "number", "other"), [(True, 1, 0), (False, 0, 1)])
def test_the_spider2_preset_counts_a_boolean_as_a_number(
    flag: bool, number: int, other: int
) -> None:
    assert _matches(_preset("spider2"), [flag], [number])
    assert _matches(_preset("spider2"), [number], [flag])
    assert not _matches(_preset("spider2"), [flag], [other])
    assert not _matches(_regular(**VECTORS), [flag], [number])
    assert not _matches(_regular(numeric_policy="by_value"), [flag], [number])


def test_the_two_csv_inferences_are_not_reproduced() -> None:
    assert not _matches(_preset("spider2"), ["NA"], [0])
    assert not _matches(_preset("spider2"), ["true"], [1])


def test_what_a_preset_does_not_express() -> None:
    # bird has no boolean rule: SQLite returns integers, an engine with booleans does not
    assert not _matches(_preset("bird"), [True], [1])
    # Spider's per-task condition_cols is --reference-columns; without it every column counts
    reference = _result([(1, 7), (2, 8)], ("a", "b"))
    candidate = _result([(1, 0), (2, 0)], ("a", "b"))
    assert not compare_results(reference, candidate, policy=_preset("spider2")).matches
    first = _preset("spider2", reference_columns=[0])
    assert compare_results(reference, candidate, policy=first).matches


# --- empty results -------------------------------------------------------------------------------


def test_the_bird_preset_ignores_the_width_of_two_empty_results() -> None:
    two = _result([], ("a", "b"))
    one = _result([], ("x",))
    assert compare_results(two, one, policy=_preset("bird")).matches
    assert not compare_results(two, one, policy=_regular()).matches
    assert not compare_results(
        two, one, policy=_preset("spider2", column_policy="positional")
    ).matches
    # a result with rows still has to agree in width, and an empty one is not equal to it
    wide = _result([(1, 2)], ("a", "b"))
    narrow = _result([1], ("x",))
    assert not compare_results(wide, narrow, policy=_preset("bird")).matches
    assert not compare_results(two, narrow, policy=_preset("bird")).matches


def test_an_erroring_candidate_is_not_an_empty_result() -> None:
    error = QueryResult(
        columns=[ResultColumn(name="__error__")],
        rows=[[CanonicalValue(kind="text", value="boom", engine_type="__error__")]],
    )
    assert not compare_results(_result([]), error, policy=_preset("bird")).matches


# --- reports, replay, export ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("rules") / "d.sqlite"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v REAL NOT NULL)")
        connection.executemany("INSERT INTO t VALUES (?, ?)", [(1, 5.0), (2, 9.999)])
        connection.commit()
    return path


def test_a_text_sort_counterexample_is_recorded_and_reproduced(database: Path) -> None:
    """The finding exists only under the text sort, so replay reproduces it only if the rule is
    recorded and applied."""
    report = check(
        database=database,
        reference_sql="SELECT v FROM t",
        candidate_sql="SELECT CASE WHEN v = 9.999 THEN 10.001 ELSE v END AS v FROM t",
        config=CheckConfig(
            max_attempts=20, minimization_max_attempts=0, **preset_fields("spider2")
        ),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    recorded = report.comparison_policy
    assert recorded["vector_sort"] == "text"
    assert recorded["vector_tolerance"] == "isclose"
    assert recorded["float_relative_tolerance"] == 1e-9
    assert recorded["float_absolute_tolerance"] == 1e-2
    assert recorded["nan_as_zero"] is True
    assert recorded["booleans_as_numbers"] is True
    assert recorded["empty_results_ignore_columns"] is False

    assert replay_report(report)["reproduced"] is True
    (case,) = export_eval_cases(report)
    assert case.payload["comparison_policy"] == recorded
    assert rerun_eval_case(case)["reproduced"] is True

    artifact = artifact_from_report(report)
    numeric = {**artifact.inputs["comparison_policy"], "vector_sort": "numeric"}
    changed = ReplayArtifact.model_validate(
        {**artifact.model_dump(), "inputs": {**artifact.inputs, "comparison_policy": numeric}}
    )
    assert replay_artifact(changed)["reproduced"] is False


def test_the_bird_rule_is_recorded(database: Path) -> None:
    report = check(
        database=database,
        reference_sql="SELECT v FROM t",
        candidate_sql="SELECT v FROM t",
        config=CheckConfig(max_attempts=5, **preset_fields("bird")),
    )
    assert report.comparison_policy["empty_results_ignore_columns"] is True
    assert report.comparison_policy["vector_sort"] == "numeric"
    assert report.comparison_policy["booleans_as_numbers"] is False
