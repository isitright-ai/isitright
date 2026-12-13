# Proposed fixture: pending owner review
"""N8 review round 1: the comparison stays sound where engines, keys and policies disagree.

Expected values are the owner's review requirements (cut ties read on the engine whose results
are compared, conservative sort-key resolution, exact tie keys, unordered row selection, exact
``by_value``, a reference-stability policy, categories under the effective policy, replay that
rechecks the cut, ordered vectors over ties, policy combinations). They were written by the same
model that wrote the implementation, after the owner's review text.
"""

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from pydantic import ValidationError
from sqlglot import exp

from isitright import CheckConfig, check
from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import ConnectionHost
from isitright.packs.sql.comparison import (
    UNDERDETERMINED,
    ComparisonError,
    CutTies,
    compare_results,
    cut_ties_of,
    difference_kind,
)
from isitright.packs.sql.hosts import SqliteHost
from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ColumnComparisonPolicy,
    ComparisonPolicy,
    FloatComparisonMode,
    NumericPolicy,
    OrderingPolicy,
    QueryResult,
    ResultColumn,
)
from isitright.packs.sql.ordering import (
    is_limited,
    literal_offset,
    order_keys,
    query_collates,
)
from isitright.packs.sql.presets import preset_fields
from isitright.packs.sql.replaying import _replay_comparison, replay_report
from isitright.packs.sql.sqlite_sandbox import QueryTimeoutError
from isitright.packs.sql.volatile import volatile_functions


def _cell(value: Any) -> CanonicalValue:
    if value is None:
        return CanonicalValue(kind=CanonicalValueKind.NULL, value=None)
    if isinstance(value, bool):
        return CanonicalValue(kind=CanonicalValueKind.BOOLEAN, value=value)
    if isinstance(value, int):
        return CanonicalValue(kind=CanonicalValueKind.INTEGER, value=value)
    if isinstance(value, float):
        return CanonicalValue(kind=CanonicalValueKind.FLOAT, value=value)
    if isinstance(value, Decimal):
        return CanonicalValue(kind=CanonicalValueKind.DECIMAL, value=str(value))
    return CanonicalValue(kind=CanonicalValueKind.TEXT, value=value)


def _result(columns: list[str], rows: list[tuple[Any, ...]]) -> QueryResult:
    return QueryResult(
        columns=[ResultColumn(name=name) for name in columns],
        rows=[[_cell(v) for v in row] for row in rows],
    )


def _policy(sql: str, dialect: str = "sqlite", **updates: Any) -> ComparisonPolicy:
    tree = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(tree, exp.Query)
    return ComparisonPolicy(
        order_keys=order_keys(tree, dialect),
        order_limited=is_limited(tree),
        order_offset=literal_offset(tree),
        **updates,
    )


COLUMNS = ["name", "score"]
NO_CUT = lambda: CutTies(False, False)  # noqa: E731


# --- 2. sort keys resolve only when they are certainly the same thing ---------------------------


def _keys(sql: str, dialect: str = "sqlite") -> list[tuple[int | None, str | None]]:
    tree = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(tree, exp.Query)
    found = order_keys(tree, dialect)
    assert found is not None
    return [(k.ordinal, k.name) for k in found]


def test_sort_expressions_that_differ_only_in_a_string_literal_stay_unresolved() -> None:
    sql = (
        "SELECT CASE WHEN name = 'A' THEN 0 ELSE 1 END AS k, id FROM t "
        "ORDER BY CASE WHEN name = 'a' THEN 0 ELSE 1 END"
    )
    assert _keys(sql) == [(None, None)]
    same = sql.replace("'a' THEN", "'A' THEN")
    assert _keys(same) == [(1, None)]


def test_a_quoted_identifier_keeps_its_case_and_an_unquoted_one_does_not() -> None:
    assert _keys('SELECT "Name", id FROM t ORDER BY name', "postgres") == [(None, None)]
    assert _keys('SELECT "Name", id FROM t ORDER BY "Name"', "postgres") == [(1, None)]
    assert _keys("SELECT Name, id FROM t ORDER BY NAME", "postgres") == [(1, None)]


def test_a_qualified_and_an_unqualified_column_are_one_only_with_a_single_source() -> None:
    assert _keys("SELECT t.a, b FROM t ORDER BY a") == [(1, None)]
    joined = "SELECT t.a, u.a FROM t JOIN u ON t.id = u.id ORDER BY a"
    assert _keys(joined) == [(None, None)]  # which a? not established
    assert _keys("SELECT t.a, u.a FROM t JOIN u ON t.id = u.id ORDER BY t.a") == [(1, None)]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a, a FROM t ORDER BY a",  # two returned columns of that name
        "SELECT -x AS x, x AS y FROM t ORDER BY x",  # the alias hides a column it reads
        "SELECT x * 2 AS x FROM t ORDER BY x",
        "SELECT x AS a, y AS a FROM t ORDER BY a",  # one alias twice
    ],
)
def test_an_ambiguous_alias_or_source_column_is_not_resolved(sql: str) -> None:
    assert _keys(sql) == [(None, None)]


# --- 3. tie groups use exact key equality -------------------------------------------------------


def test_distinct_float_keys_within_the_output_tolerance_are_separate_groups() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score")
    reference = _result(COLUMNS, [("a", 1.0), ("b", 1.0 + 1e-10)])  # within isclose, not equal
    swapped = _result(COLUMNS, [("b", 1.0 + 1e-10), ("a", 1.0)])
    outcome = compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False  # two groups: their order matters


def test_text_keys_tie_only_when_exactly_equal() -> None:
    """The default collations of the supported engines compare text exactly: differently cased
    keys are different keys, so an order error among them is found."""
    policy = _policy("SELECT name, n FROM results ORDER BY name")
    reference = _result(["name", "n"], [("A", 2), ("a", 1), ("b", 3)])
    swapped = _result(["name", "n"], [("a", 1), ("A", 2), ("b", 3)])
    outcome = compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False


def test_an_unknown_collation_leaves_the_order_of_text_keys_undecided() -> None:
    policy = _policy("SELECT name, n FROM results ORDER BY name", collation_unknown=True)
    reference = _result(["name", "n"], [("A", 2), ("a", 1), ("b", 3)])
    swapped = _result(["name", "n"], [("a", 1), ("A", 2), ("b", 3)])
    with pytest.raises(ComparisonError, match="collation not known"):
        compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    # identical rows still match, and rows that differ whatever the order are a difference
    assert compare_results(reference, reference, policy=policy, reference_has_order_by=True).matches
    other = _result(["name", "n"], [("a", 1), ("A", 2), ("c", 9)])
    outcome = compare_results(reference, other, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False


def test_an_unknown_collation_does_not_matter_for_numeric_keys() -> None:
    policy = _policy("SELECT name, n FROM results ORDER BY n", collation_unknown=True)
    reference = _result(["name", "n"], [("a", 1), ("b", 2)])
    reversed_ = _result(["name", "n"], [("b", 2), ("a", 1)])
    assert not compare_results(
        reference, reversed_, policy=policy, reference_has_order_by=True
    ).matches


def test_a_collation_inherited_through_a_returned_expression_is_detected(tmp_path: Path) -> None:
    named = sqlglot.parse_one(
        "SELECT name COLLATE NOCASE AS k, id FROM t ORDER BY k", read="sqlite"
    )
    assert isinstance(named, exp.Query) and query_collates(named)
    with sqlite3.connect(tmp_path / "i.sqlite") as connection:
        connection.execute("CREATE TABLE results (player_id INTEGER PRIMARY KEY, name TEXT)")
        connection.executemany("INSERT INTO results VALUES (?, ?)", [(1, "A"), (2, "a"), (3, "B")])
    result = check(
        database=tmp_path / "i.sqlite",
        reference_sql="SELECT name COLLATE NOCASE AS k, player_id FROM results ORDER BY k",
        candidate_sql=(
            "SELECT name COLLATE NOCASE AS k, player_id FROM results ORDER BY k, player_id DESC"
        ),
        config=FAST,
    )
    assert result.comparison_policy["collation_unknown"] is True
    assert result.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND


def test_a_case_insensitive_tie_across_a_limit_boundary_is_undecided() -> None:
    """All three rows tie under the real collation; the reference keeps the first two, the
    candidate the last two, and both are permitted. The exact keys A, a, A would have localized
    a difference in the first group."""
    policy = _policy("SELECT name, id FROM t ORDER BY name LIMIT 2", collation_unknown=True)
    reference = _result(["name", "id"], [("A", 1), ("a", 2)])
    candidate = _result(["name", "id"], [("a", 2), ("A", 3)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(
            reference,
            candidate,
            policy=policy,
            reference_has_order_by=True,
            cut_ties=lambda: CutTies(False, False),
        )
    full = _result(["name", "id"], [("A", 1), ("a", 2), ("A", 3)])
    assert cut_ties_of(policy, reference, full).unknown


def test_ordered_vectors_under_an_unknown_text_collation_have_no_false_counterexample() -> None:
    policy = _vector_policy("SELECT name FROM results ORDER BY name", collation_unknown=True)
    reference = _result(["name"], [("a",), ("b",)])
    swapped = _result(["name"], [("b",), ("a",)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, swapped, policy=policy, reference_has_order_by=True)


def test_the_collation_of_a_query_or_a_schema_is_detected(tmp_path: Path) -> None:
    tree = sqlglot.parse_one("SELECT name FROM t ORDER BY name COLLATE NOCASE", read="sqlite")
    assert isinstance(tree, exp.Query) and query_collates(tree)
    plain = sqlglot.parse_one("SELECT name FROM t ORDER BY name", read="sqlite")
    assert isinstance(plain, exp.Query) and not query_collates(plain)
    with sqlite3.connect(tmp_path / "c.sqlite") as connection:
        connection.execute(
            "CREATE TABLE results (player_id INTEGER PRIMARY KEY, name TEXT COLLATE NOCASE, "
            "score INTEGER)"
        )
        connection.executemany(
            "INSERT INTO results VALUES (?, ?, ?)", [(1, "a", 1), (2, "A", 2), (3, "b", 3)]
        )
    result = check(
        database=tmp_path / "c.sqlite",
        reference_sql="SELECT name, score FROM results ORDER BY name",
        candidate_sql="SELECT name, score FROM results ORDER BY name, score DESC",
        config=FAST,
    )
    assert result.comparison_policy["collation_unknown"] is True


def test_numeric_keys_tie_by_exact_value_across_kinds() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score")
    reference = _result(COLUMNS, [("a", 1), ("b", 1.0), ("c", 2)])
    candidate = _result(COLUMNS, [("b", 1.0), ("a", 1), ("c", 2)])
    outcome = compare_results(reference, candidate, policy=policy, reference_has_order_by=True)
    assert outcome.matches


# --- 4. a LIMIT with no ORDER BY does not decide the rows ----------------------------------------


def test_cut_of_an_unordered_limit_leaves_rows_out() -> None:
    policy = _policy("SELECT name FROM results LIMIT 1")
    assert policy.order_limited and policy.order_keys is None
    reference = _result(["name"], [("a",)])
    three = _result(["name"], [("a",), ("b",), ("c",)])
    one = _result(["name"], [("a",)])
    assert cut_ties_of(policy, reference, three) == CutTies(True, True)
    assert cut_ties_of(policy, reference, one) == CutTies(False, False)


def test_a_different_row_from_an_unordered_limit_is_not_a_counterexample() -> None:
    policy = _policy("SELECT name FROM results LIMIT 1")
    reference = _result(["name"], [("a",)])
    candidate = _result(["name"], [("c",)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, candidate, policy=policy, cut_ties=lambda: CutTies(True, True))
    # the limit leaves no rows out: the choice is forced, so the difference counts
    outcome = compare_results(reference, candidate, policy=policy, cut_ties=NO_CUT)
    assert outcome.matches is False
    # and a certain count difference is a difference whatever the cut
    two = _result(["name"], [("a",), ("c",)])
    outcome = compare_results(reference, two, policy=policy, cut_ties=lambda: CutTies(True, True))
    assert outcome.difference == "row count differs: reference=1, candidate=2"


def test_a_limited_reference_with_no_cut_reader_is_undecided_not_clean() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score LIMIT 1")
    reference = _result(COLUMNS, [("a", 1)])
    candidate = _result(COLUMNS, [("b", 1)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, candidate, policy=policy, reference_has_order_by=True)


def _database(path: Path, rows: list[tuple[int, str, int]]) -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE results (player_id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
            "score INTEGER NOT NULL)"
        )
        connection.executemany("INSERT INTO results VALUES (?, ?, ?)", rows)
    return path


FAST = CheckConfig(max_attempts=40, minimization_max_attempts=20)


def test_an_unordered_limit_that_selects_other_rows_is_inconclusive(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80), (3, "c", 70)])
    result = check(
        database=database,
        reference_sql="SELECT name FROM results LIMIT 1",
        candidate_sql="SELECT name FROM results ORDER BY name DESC LIMIT 1",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert UNDERDETERMINED in result.errors[0]["message"]


def test_an_unordered_limit_that_leaves_nothing_out_is_compared(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    result = check(
        database=database,
        reference_sql="SELECT name FROM results LIMIT 5",
        candidate_sql="SELECT 'z' AS name FROM results LIMIT 5",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND


# --- 5. by_value keeps integers and decimals exact ----------------------------------------------


def _by_value(**extra: Any) -> ComparisonPolicy:
    return ComparisonPolicy(
        numeric_policy=NumericPolicy.BY_VALUE, ordering=OrderingPolicy.UNORDERED, **extra
    )


def _same(left: Any, right: Any, policy: ComparisonPolicy) -> bool:
    return compare_results(
        _result(["x"], [(left,)]), _result(["x"], [(right,)]), policy=policy
    ).matches


@pytest.mark.parametrize("mode", [FloatComparisonMode.EXACT, FloatComparisonMode.ISCLOSE])
def test_large_adjacent_integers_differ_under_by_value(mode: FloatComparisonMode) -> None:
    policy = _by_value(float_mode=mode)
    assert not _same(9007199254740992, 9007199254740993, policy)
    assert _same(9007199254740993, 9007199254740993, policy)


@pytest.mark.parametrize("mode", [FloatComparisonMode.EXACT, FloatComparisonMode.ISCLOSE])
def test_high_precision_decimals_differ_under_by_value(mode: FloatComparisonMode) -> None:
    policy = _by_value(float_mode=mode)
    assert not _same(Decimal("1.000000000000000001"), Decimal("1.0"), policy)
    assert _same(Decimal("1.00"), Decimal("1"), policy)
    assert _same(Decimal("1.00"), 1, policy)


def test_by_value_equates_kinds_of_one_number_and_keeps_booleans_apart() -> None:
    policy = _by_value(float_mode=FloatComparisonMode.EXACT)
    assert _same(1, 1.0, policy)
    assert not _same(True, 1, policy)
    assert not _same("1", 1, policy)
    assert not _same(0.1, Decimal("0.1"), policy)  # exact: the float is not one tenth


def test_by_value_applies_the_tolerance_to_floats_among_floats() -> None:
    policy = _by_value(float_mode=FloatComparisonMode.ISCLOSE, float_absolute_tolerance=1e-2)
    assert _same(1.0, 1.004, policy)
    assert not _same(1, 2, policy)


def test_a_column_of_floats_and_exact_numbers_is_never_a_match_through_lost_precision() -> None:
    tolerant = _by_value(float_mode=FloatComparisonMode.ISCLOSE, float_absolute_tolerance=1e-2)
    # equal only if the integer were read as a float: undecided, not a match and not a difference
    with pytest.raises(ComparisonError, match="mixed exact and floating-point"):
        _same(1, 1.004, tolerant)
    with pytest.raises(ComparisonError, match="mixed exact and floating-point"):
        _same(9007199254740993, 9007199254740992.0, tolerant)
    # equal exactly: a match
    assert _same(1, 1.0, tolerant)
    # exact numbers that differ stay different
    assert not _same(1, 2.0, tolerant)


def test_zero_tolerance_gives_no_precision_induced_match() -> None:
    zero = _by_value(
        float_mode=FloatComparisonMode.ISCLOSE,
        float_relative_tolerance=0.0,
        float_absolute_tolerance=0.0,
    )
    assert not _same(9007199254740993, 9007199254740992.0, zero)  # the float is exactly ...992
    assert _same(9007199254740992, 9007199254740992.0, zero)


def test_an_unrelated_float_does_not_blur_integer_identifiers() -> None:
    """Non-positional columns: the float column is not the identifier column."""
    policy = ComparisonPolicy(
        numeric_policy=NumericPolicy.BY_VALUE,
        ordering=OrderingPolicy.UNORDERED,
        columns=ColumnComparisonPolicy.BY_NAME,
    )
    reference = _result(["id", "amount"], [(9007199254740992, 1.5)])
    candidate = _result(["id", "amount"], [(9007199254740993, 1.5)])
    assert not compare_results(reference, candidate, policy=policy).matches
    same = _result(["id", "amount"], [(9007199254740992, 1.5)])
    assert compare_results(reference, same, policy=policy).matches


# --- 6. the reference is compared with its own second run ---------------------------------------


def _patch_second_run(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    original = SqliteHost.run_each

    def run_each(self: SqliteHost, state: Any, queries: list[str], **kw: Any) -> Any:
        outputs = original(self, state, queries, **kw)
        if len(queries) == 3:
            outputs[2] = change(outputs[2])
        return outputs

    monkeypatch.setattr(SqliteHost, "run_each", run_each)


def test_a_failed_second_run_of_the_reference_is_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    _patch_second_run(monkeypatch, lambda _: QueryTimeoutError("second run timed out"))
    result = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert result.errors[0]["code"] == "QUERY_TIMEOUT"
    assert result.errors[0]["phase"] == "reference (second run)"


def test_a_reference_that_changes_row_associations_is_unstable_under_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 1), (2, "b", 2)])

    def swap(result: QueryResult) -> QueryResult:
        names = [row[0] for row in result.rows]
        names.reverse()  # the same column values, other rows
        return result.model_copy(
            update={"rows": [[n, r[1]] for n, r in zip(names, result.rows, strict=True)]}
        )

    _patch_second_run(monkeypatch, swap)
    result = check(
        database=database,
        reference_sql="SELECT name, score FROM results",
        candidate_sql="SELECT name, score FROM results",
        config=CheckConfig(
            max_attempts=10,
            ordering_policy=OrderingPolicy.UNORDERED,
            column_vectors=True,
        ),
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "two runs" in result.errors[0]["message"]


def test_a_reference_that_changes_multiplicity_is_unstable_under_set_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 1), (2, "a", 1), (3, "b", 2)])

    def other_multiplicity(result: QueryResult) -> QueryResult:
        return result.model_copy(update={"rows": [result.rows[0], result.rows[2], result.rows[2]]})

    _patch_second_run(monkeypatch, other_multiplicity)
    result = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results",
        config=CheckConfig(max_attempts=10, **preset_fields("bird")),
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "two runs" in result.errors[0]["message"]


# --- 7. the category follows the effective comparison -------------------------------------------


def test_the_category_counts_the_rows_the_policy_compares() -> None:
    bird = ComparisonPolicy(
        **{
            k: v
            for k, v in {
                "columns": ColumnComparisonPolicy.POSITIONAL,
                "ordering": OrderingPolicy.UNORDERED,
                "numeric_policy": NumericPolicy.BY_VALUE,
                "float_mode": FloatComparisonMode.EXACT,
                "rows_as_set": True,
            }.items()
        }
    )
    reference = _result(["x"], [(1,), (1,), (2,)])
    candidate = _result(["x"], [(1,), (3,)])
    assert difference_kind(reference, candidate) == "row_count"  # the raw counts
    assert difference_kind(reference, candidate, bird) == "row_values"  # two rows against two
    assert bird.unordered_rows_are_multiset is False


def test_the_report_policy_says_rows_are_a_set_exactly_when_they_are() -> None:
    assert ComparisonPolicy().unordered_rows_are_multiset is True
    policy = ComparisonPolicy(ordering=OrderingPolicy.UNORDERED, rows_as_set=True)
    assert policy.unordered_rows_are_multiset is False


# --- 13. policy combinations ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        {"rows_as_set": True},  # ordering auto
        {"rows_as_set": True, "ordering_policy": OrderingPolicy.ORDERED},
        {
            "rows_as_set": True,
            "ordering_policy": OrderingPolicy.UNORDERED,
            "column_policy": ColumnComparisonPolicy.CONTAINED,
        },
        {"rows_as_set": True, "ordering_policy": OrderingPolicy.UNORDERED, "column_vectors": True},
        {
            "rows_as_set": True,
            "ordering_policy": OrderingPolicy.UNORDERED,
            "reference_columns": [0],
        },
    ],
)
def test_set_semantics_needs_an_unordered_comparison_of_whole_rows(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="rows_as_set needs"):
        CheckConfig(**options)
    CheckConfig(rows_as_set=True, ordering_policy=OrderingPolicy.UNORDERED)


# --- 10. volatile detection ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "dialect, sql, volatile",
    [
        ("sqlite", "SELECT datetime('n' || 'ow')", True),
        ("sqlite", "SELECT strftime('%Y', 2020 || '-05-01')", True),
        ("sqlite", "SELECT datetime(CASE WHEN a THEN 'now' ELSE b END) FROM t", True),
        ("sqlite", "SELECT date(created_at), datetime(created_at, '+1 day') FROM t", False),
        ("sqlite", "SELECT date(substr(x, 1, 10)) FROM t", False),
        ("sqlite", "SELECT date('2020-01-01', '+1 day')", False),
        ("duckdb", "SELECT today()", True),
        ("duckdb", "SELECT get_current_timestamp()", True),
        ("duckdb", "SELECT uuid()", True),
        ("duckdb", "SELECT random()", True),
        ("duckdb", "SELECT now()", True),
        ("duckdb", "SELECT current_date", True),
        ("duckdb", "SELECT * FROM t USING SAMPLE 10%", True),
        ("duckdb", "SELECT make_date(2020, 1, 15), DATE '2020-01-01'", False),
        ("postgres", "SELECT * FROM t TABLESAMPLE BERNOULLI (50)", True),
        ("postgres", "SELECT * FROM t TABLESAMPLE BERNOULLI (50) REPEATABLE (1)", False),
    ],
)
def test_volatile_matrix(dialect: str, sql: str, volatile: bool) -> None:
    found = volatile_functions(sqlglot.parse_one(sql, read=dialect), dialect)
    assert bool(found) is volatile, found


# --- 11. an ordered vector comparison over ties ---------------------------------------------------


def _vector_policy(sql: str, **updates: Any) -> ComparisonPolicy:
    return _policy(
        sql,
        columns=ColumnComparisonPolicy.CONTAINED,
        ordering=OrderingPolicy.ORDERED,
        **updates,
    )


def test_ordered_vectors_over_a_tie_are_not_a_false_counterexample() -> None:
    policy = _vector_policy("SELECT name, score FROM results ORDER BY score DESC")
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 80)])
    swapped = _result(COLUMNS, [("a", 90), ("c", 80), ("b", 80)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    assert compare_results(reference, reference, policy=policy, reference_has_order_by=True).matches


def test_ordered_vectors_with_distinct_keys_still_differ() -> None:
    policy = _vector_policy("SELECT name, score FROM results ORDER BY score DESC")
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 70)])
    wrong = _result(COLUMNS, [("c", 70), ("b", 80), ("a", 90)])
    outcome = compare_results(reference, wrong, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False


def test_ordered_vectors_with_keys_the_result_lacks_are_undecided() -> None:
    policy = _vector_policy("SELECT name FROM results ORDER BY score DESC")
    reference = _result(["name"], [("a",), ("b",)])
    other = _result(["name"], [("b",), ("a",)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, other, policy=policy, reference_has_order_by=True)


# --- 12. one query for the boundary, and the reason when it is not known --------------------------


def test_a_boundary_that_cannot_be_read_is_unknown_not_clean() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score LIMIT 1")
    reference = _result(COLUMNS, [("a", 1)])
    assert cut_ties_of(policy, reference, _result(["error"], [("boom",)])) == CutTies(
        False, False, unknown=True
    )
    keys_missing = _result(["name"], [("a",), ("b",)])
    assert cut_ties_of(policy, reference, keys_missing).unknown


def test_the_two_reasons_are_told_apart() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score LIMIT 1")
    reference = _result(COLUMNS, [("a", 1)])
    candidate = _result(COLUMNS, [("b", 1)])
    with pytest.raises(ComparisonError, match="cuts through a tie"):
        compare_results(
            reference,
            candidate,
            policy=policy,
            reference_has_order_by=True,
            cut_ties=lambda: CutTies(False, True),
        )
    with pytest.raises(ComparisonError, match="could not be read"):
        compare_results(
            reference,
            candidate,
            policy=policy,
            reference_has_order_by=True,
            cut_ties=lambda: CutTies(False, False, unknown=True),
        )


def test_the_sandbox_reads_the_boundary_with_one_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 90), (3, "c", 70)])
    calls: list[str] = []
    original = SqliteHost.run_one

    def run_one(self: SqliteHost, state: Any, sql: str, **kw: Any) -> Any:
        calls.append(sql)
        return original(self, state, sql, **kw)

    monkeypatch.setattr(SqliteHost, "run_one", run_one)
    check(
        database=database,
        reference_sql="SELECT name, score FROM results ORDER BY score DESC LIMIT 1",
        candidate_sql="SELECT name, score FROM results ORDER BY score DESC, name DESC LIMIT 1",
        config=FAST,
    )
    assert calls and all("LIMIT" not in sql.upper() for sql in calls)


# --- the audit: ambiguous worlds ------------------------------------------------------------------


def test_a_search_in_which_every_world_is_ambiguous_is_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from isitright.packs.sql import audit as audit_module

    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80)])
    real = audit_module.compare_results
    seen = {"calls": 0}

    def compare(*args: Any, **kwargs: Any) -> Any:
        seen["calls"] += 1
        if seen["calls"] <= 2:  # the reference twice, then the original data: both agree
            return real(*args, **kwargs)
        raise ComparisonError(UNDERDETERMINED + ": forced for this test")

    monkeypatch.setattr(audit_module, "compare_results", compare)
    result = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "No generated world could be evaluated" in result.headline


def test_an_ambiguous_world_does_not_hide_a_definite_disagreement(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    result = check(
        database=database,
        reference_sql="SELECT name FROM results ORDER BY score",
        candidate_sql="SELECT name FROM results WHERE score > 50 ORDER BY score DESC",
        config=CheckConfig(max_attempts=200, minimization_max_attempts=50),
    )
    assert result.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert result.findings[0].divergence["difference"].startswith("row count differs")


# --- 1. native evidence about the cut -------------------------------------------------------------

PRESTO_DDL = "CREATE TABLE web.items (id bigint, name varchar)"
LIMITED_ASC = "SELECT name, id FROM items ORDER BY id LIMIT 1"
LIMITED_DESC = "SELECT name, id FROM items ORDER BY id DESC LIMIT 1"


def _native(full_rows: list[list[Any]] | Exception) -> ConnectionHost:
    """A native engine: the limited queries differ; the unlimited reference is ``full_rows``."""

    def run(sql: str) -> tuple[list[str], list[list[Any]]]:
        upper = sql.upper()
        if "LIMIT" not in upper:
            if isinstance(full_rows, Exception):
                raise full_rows
            return ["name", "id"], full_rows
        if "DESC" in upper:
            return ["name", "id"], [["y", 2]]
        return ["name", "id"], [["x", 1]]

    return ConnectionHost(run=run)


def _verify(full_rows: list[list[Any]] | Exception) -> Any:
    report = check(
        reference_sql=LIMITED_ASC,
        candidate_sql=LIMITED_DESC,
        dialect="presto",
        ddl=PRESTO_DDL,
        confirm=_native(full_rows),
        config=CheckConfig(max_attempts=60),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    return report.findings[0]


def test_native_verification_follows_the_native_boundary() -> None:
    # clean on the native engine (distinct keys): the native disagreement is real
    clean = _verify([["x", 1], ["y", 2]])
    assert clean.fidelity.verification.status == "VERIFIED"
    assert clean.fidelity.verified_on == "NATIVE_INLINE"


def test_a_cut_tie_on_the_native_engine_leaves_the_finding_unverified() -> None:
    # the emulating engine's boundary was clean (the finding exists); natively the keys tie, so
    # the native reference does not decide its row and the disagreement is not confirmed
    tied = _verify([["x", 1], ["y", 1]])
    assert tied.fidelity.verification.status == "NOT_VERIFIED"
    assert tied.fidelity.verified_on is None
    assert "underdetermined" in tied.fidelity.verification.note


def test_a_boundary_the_native_engine_cannot_give_leaves_the_finding_unverified() -> None:
    unreadable = _verify(RuntimeError("the native engine refused the unlimited query"))
    assert unreadable.fidelity.verification.status == "NOT_VERIFIED"
    assert "could not be read" in unreadable.fidelity.verification.note


# --- 8. replay rechecks the cut -------------------------------------------------------------------


class _Host:
    def __init__(self, full: Any) -> None:
        self.full = full
        self.calls = 0

    def run_one(self, data: Any, sql: str, **kw: Any) -> QueryResult:
        self.calls += 1
        if isinstance(self.full, Exception):
            raise self.full
        return self.full


def _replay(
    full: Any, unlimited: str | None = "SELECT name, score FROM results ORDER BY score"
) -> Any:
    policy = _policy("SELECT name, score FROM results ORDER BY score LIMIT 1")
    left = _result(COLUMNS, [("a", 1)])
    right = _result(COLUMNS, [("b", 1)])
    host = _Host(full)
    out = _replay_comparison(
        left,
        right,
        policy,
        True,
        host=host,  # type: ignore[arg-type]
        data=None,  # type: ignore[arg-type]
        unlimited=unlimited,
        timeout_seconds=5,
        max_result_rows=100,
    )
    return out, host


def test_replay_of_a_clean_cut_still_disagrees() -> None:
    out, host = _replay(_result(COLUMNS, [("a", 1), ("b", 2)]))
    assert out == {"disagrees": True}
    assert host.calls == 1


def test_replay_of_a_cut_tie_is_inconclusive() -> None:
    out, _ = _replay(_result(COLUMNS, [("a", 1), ("b", 1)]))
    assert out["disagrees"] is None
    assert "cuts through a tie" in out["inconclusive"]


def test_replay_that_cannot_read_the_boundary_is_inconclusive() -> None:
    out, _ = _replay(RuntimeError("boom"))
    assert out["disagrees"] is None
    assert "could not be read" in out["inconclusive"]


def test_replay_of_a_real_finding_rechecks_the_cut(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 70), (2, "b", 80), (3, "c", 90)])
    report = check(
        database=database,
        reference_sql="SELECT name, score FROM results ORDER BY score LIMIT 1",
        candidate_sql="SELECT name, score FROM results ORDER BY score DESC, name DESC LIMIT 1",
        config=FAST,
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert replay_report(report)["reproduced"] is True
    # tamper with the recorded world so the cut falls inside a tie
    state = report.findings[0].divergence["candidate_state"]
    for row in state["results"]:
        row["score"] = 70
    tied = replay_report(report)
    assert tied["reproduced"] is False
    assert tied["inconclusive"] and "underdetermined" in tied["inconclusive"]


def test_an_unreadable_boundary_also_covers_the_last_group() -> None:
    """Two groups: the difference sits in the second, which an unknown cut leaves open."""
    policy = _policy("SELECT name, score FROM results ORDER BY score LIMIT 3")
    reference = _result(COLUMNS, [("a", 1), ("b", 2), ("c", 2)])
    candidate = _result(COLUMNS, [("a", 1), ("b", 2), ("d", 2)])
    unknown = lambda: CutTies(False, False, unknown=True)  # noqa: E731
    with pytest.raises(ComparisonError, match="could not be read"):
        compare_results(
            reference, candidate, policy=policy, reference_has_order_by=True, cut_ties=unknown
        )
    outcome = compare_results(
        reference, candidate, policy=policy, reference_has_order_by=True, cut_ties=NO_CUT
    )
    assert outcome.matches is False


# --- review round 2 ------------------------------------------------------------------------------


def _limited(sql: str, **updates: Any) -> ComparisonPolicy:
    return _policy(sql, **updates)


TIED = lambda: CutTies(False, True)  # noqa: E731
LIMIT_ONE = "SELECT name, score FROM results ORDER BY score DESC LIMIT 1"


def test_an_unordered_comparison_of_a_limited_reference_asks_about_the_cut() -> None:
    policy = _limited(LIMIT_ONE, ordering=OrderingPolicy.UNORDERED)
    reference = _result(COLUMNS, [("a", 90)])
    candidate = _result(COLUMNS, [("b", 90)])
    with pytest.raises(ComparisonError, match="cuts through a tie"):
        compare_results(reference, candidate, policy=policy, cut_ties=TIED)
    outcome = compare_results(reference, candidate, policy=policy, cut_ties=NO_CUT)
    assert outcome.matches is False


def test_an_explicitly_ordered_comparison_without_sort_keys_asks_about_the_cut() -> None:
    policy = _limited("SELECT name FROM results LIMIT 1", ordering=OrderingPolicy.ORDERED)
    assert policy.order_keys is None and policy.order_limited
    reference = _result(["name"], [("a",)])
    candidate = _result(["name"], [("b",)])
    with pytest.raises(ComparisonError, match="without an ORDER BY"):
        compare_results(
            reference,
            candidate,
            policy=policy,
            reference_has_order_by=True,
            cut_ties=lambda: CutTies(True, True),
        )
    outcome = compare_results(
        reference, candidate, policy=policy, reference_has_order_by=True, cut_ties=NO_CUT
    )
    assert outcome.difference == "ordered row 0 differs"  # positional, as asked for


@pytest.mark.parametrize("ordering", [OrderingPolicy.UNORDERED, OrderingPolicy.ORDERED])
def test_a_vector_comparison_of_a_limited_reference_asks_about_the_cut(
    ordering: OrderingPolicy,
) -> None:
    policy = _limited(
        "SELECT name FROM results LIMIT 1",
        columns=ColumnComparisonPolicy.CONTAINED,
        ordering=ordering,
    )
    reference = _result(["name"], [("a",)])
    candidate = _result(["name"], [("b",)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(
            reference,
            candidate,
            policy=policy,
            reference_has_order_by=True,
            cut_ties=lambda: CutTies(True, True),
        )


def test_a_cut_tie_leaves_the_number_of_distinct_rows_open() -> None:
    """BIRD semantics: [A, A] is one row, [A, B] is two, and both are valid answers when the cut
    falls inside a tie of three rows with the same score."""
    policy = _limited(
        "SELECT name, score FROM results ORDER BY score DESC LIMIT 2",
        ordering=OrderingPolicy.UNORDERED,
        rows_as_set=True,
    )
    reference = _result(COLUMNS, [("A", 10), ("A", 10)])
    candidate = _result(COLUMNS, [("A", 10), ("B", 10)])
    with pytest.raises(ComparisonError, match="cuts through a tie"):
        compare_results(reference, candidate, policy=policy, cut_ties=TIED)
    outcome = compare_results(reference, candidate, policy=policy, cut_ties=NO_CUT)
    assert outcome.difference == "row count differs: reference=1, candidate=2"
    # an ordinary multiset keeps its certain count difference at a cut tie
    plain = _limited(
        "SELECT name, score FROM results ORDER BY score DESC LIMIT 2",
        ordering=OrderingPolicy.UNORDERED,
    )
    three = _result(COLUMNS, [("A", 10), ("A", 10), ("B", 10)])
    assert compare_results(reference, three, policy=plain, cut_ties=TIED).difference == (
        "row count differs: reference=2, candidate=3"
    )


def test_a_quoted_alias_that_differs_in_case_is_not_the_sort_key() -> None:
    assert _keys('SELECT x AS "Name", id FROM t ORDER BY name', "postgres") == [(None, None)]
    assert _keys('SELECT x AS "Name", id FROM t ORDER BY "Name"', "postgres") == [(1, None)]


def test_a_qualified_key_that_a_joined_star_does_not_return_is_not_resolved() -> None:
    joined = "SELECT t.*, u.id AS uid FROM t JOIN u ON t.id = u.id ORDER BY u.score"
    assert _keys(joined) == [(None, None)]
    # one table: the qualifier names nothing else, so the bare name is the column
    assert _keys("SELECT t.* FROM t ORDER BY t.score") == [(None, "score")]
    # unqualified: found by name among the result's columns, and only if it occurs once
    assert _keys("SELECT * FROM t JOIN u ON t.id = u.id ORDER BY score") == [(None, "score")]


def test_null_and_zero_sort_keys_are_different_keys_whatever_null_as_zero_does() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score", null_as_zero=True)
    reference = _result(COLUMNS, [("a", None), ("b", 0)])
    swapped = _result(COLUMNS, [("b", 0), ("a", None)])
    outcome = compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False  # two groups; reading NULL as 0 would have made them one
    assert compare_results(reference, reference, policy=policy, reference_has_order_by=True).matches


def test_a_large_integer_sort_key_is_not_a_tie_with_its_neighbor() -> None:
    policy = _policy(
        "SELECT name, score FROM results ORDER BY score",
        numeric_policy=NumericPolicy.BY_VALUE,
        float_mode=FloatComparisonMode.ISCLOSE,
        float_absolute_tolerance=1e-2,
    )
    reference = _result(COLUMNS, [("a", 9007199254740992), ("b", 9007199254740993), ("c", 1.5)])
    swapped = _result(COLUMNS, [("b", 9007199254740993), ("a", 9007199254740992), ("c", 1.5)])
    outcome = compare_results(reference, swapped, policy=policy, reference_has_order_by=True)
    assert outcome.matches is False


def test_a_sqlite_date_function_given_now_by_a_column_is_a_documented_limit(
    tmp_path: Path,
) -> None:
    """The detector does not look at the data: ``date(col)`` is accepted, and a world that puts
    the text 'now' in the column makes it read the current date."""
    tree = sqlglot.parse_one("SELECT date(time_value) FROM events", read="sqlite")
    assert volatile_functions(tree, "sqlite") == []
    with sqlite3.connect(tmp_path / "e.sqlite") as connection:
        connection.execute("CREATE TABLE events (time_value TEXT)")
        connection.execute("INSERT INTO events VALUES ('now')")
        (value,) = connection.execute("SELECT date(time_value) FROM events").fetchone()
    assert value is not None  # SQLite read the current date from the text 'now'


# --- replay: versions, and the host that stays open --------------------------------------------


def test_a_report_written_before_0_9_is_refused() -> None:
    from isitright.core.evidence import CaseReport
    from isitright.packs.sql.errors import SqlInputError
    from isitright.packs.sql.replaying import artifact_from_report, export_eval_cases

    report = _real_report_with_finding()
    artifact = artifact_from_report(report)
    assert artifact.version == "0.9"
    old = report.model_copy(
        update={
            "extensions": {
                **report.extensions,
                "sql": {
                    k: v for k, v in report.extensions["sql"].items() if k != "evidence_version"
                },
            }
        }
    )
    assert isinstance(old, CaseReport)
    with pytest.raises(SqlInputError, match=r"before isitright 0\.9"):
        replay_report(old)
    with pytest.raises(SqlInputError, match=r"before isitright 0\.9"):
        export_eval_cases(old)


_FINDING: list[Any] = []


def _real_report_with_finding() -> Any:
    if not _FINDING:
        import tempfile

        database = _database(
            Path(tempfile.mkdtemp()) / "r.sqlite", [(1, "a", 70), (2, "b", 80), (3, "c", 90)]
        )
        _FINDING.append(
            check(
                database=database,
                reference_sql="SELECT name, score FROM results ORDER BY score",
                candidate_sql="SELECT name, score FROM results ORDER BY score DESC",
                config=FAST,
            )
        )
    return _FINDING[0]


def test_an_old_artifact_and_an_old_exported_case_are_refused() -> None:
    from isitright.core.replay import ReplayArtifact
    from isitright.packs.sql.errors import SqlInputError
    from isitright.packs.sql.replaying import export_eval_cases, replay_artifact, rerun_eval_case

    report = _real_report_with_finding()
    old = ReplayArtifact(pack="sql", case_id="x", world={"rows": {}})
    assert old.version == "0.8"
    with pytest.raises(SqlInputError, match=r"before isitright 0\.9"):
        replay_artifact(old)
    (case,) = export_eval_cases(report)
    assert case.payload["artifact_version"] == "0.9"
    assert rerun_eval_case(case)["reproduced"] is True
    without = case.model_copy(
        update={"payload": {k: v for k, v in case.payload.items() if k != "artifact_version"}}
    )
    with pytest.raises(SqlInputError, match=r"before isitright 0\.9"):
        rerun_eval_case(without)


def test_a_new_artifact_with_sort_keys_replays() -> None:
    report = _real_report_with_finding()
    # a reference with an ORDER BY: its sort keys are recorded, never "none"
    assert report.comparison_policy["order_keys"] is not None
    assert replay_report(report)["reproduced"] is True


def test_the_postgres_host_stays_open_for_the_boundary_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from isitright.core.replay import ReplayArtifact
    from isitright.packs.sql import replaying

    class Closed(RuntimeError):
        pass

    class FakePostgres:
        version = "fake"

        def __init__(self, schema: Any) -> None:
            self.closed = False
            self.boundary_reads = 0

        def __enter__(self) -> "FakePostgres":
            return self

        def __exit__(self, *exc: Any) -> None:
            self.closed = True

        def run_pair(self, data: Any, reference: str, candidate: str, **kw: Any) -> Any:
            return _result(COLUMNS, [("a", 10)]), _result(COLUMNS, [("b", 20)])

        def run_one(self, data: Any, sql: str, **kw: Any) -> QueryResult:
            if self.closed:
                raise Closed("the host was closed before the boundary was read")
            self.boundary_reads += 1
            assert "LIMIT" not in sql.upper()
            return _result(COLUMNS, [("a", 10), ("b", 20)])  # a clean cut

    monkeypatch.setattr(replaying, "PostgresHost", FakePostgres)
    policy = _policy("SELECT name, score FROM t ORDER BY score LIMIT 1", "postgres")
    artifact = ReplayArtifact(
        pack="sql",
        version="0.9",
        case_id="pg",
        world={
            "rows": {
                "t": [
                    {"id": 1, "name": "a", "score": 10},
                    {"id": 2, "name": "b", "score": 20},
                ]
            }
        },
        host={
            "engine": "postgres",
            "dialect": "postgres",
            "schema_ddl": ["CREATE TABLE t (id integer PRIMARY KEY, name text, score integer)"],
        },
        inputs={
            "reference_sql": "SELECT name, score FROM t ORDER BY score LIMIT 1",
            "candidate_sql": "SELECT name, score FROM t ORDER BY score DESC LIMIT 1",
            "comparison_policy": policy.model_dump(mode="json"),
            "validity_tiers": ["STRUCTURAL"],
        },
        expected={"disagrees": True},
    )
    observed = replaying._rerun(artifact)
    assert observed["disagrees"] is True  # not inconclusive: the boundary was read before closing


def test_the_spider2_preset_records_the_tolerance_the_vector_comparison_applies() -> None:
    fields = preset_fields("spider2")
    assert fields["float_absolute_tolerance"] == 1e-2
    assert fields["float_relative_tolerance"] == 0.0  # the vector comparison has no relative part


# --- review round 3 ------------------------------------------------------------------------------


def test_a_qualified_source_column_is_not_an_output_alias_of_the_same_name() -> None:
    # t.x is the source column x; `y AS x` is another thing that happens to be called x
    assert _keys("SELECT y AS x, id FROM t ORDER BY t.x") == [(None, None)]
    assert _keys("SELECT y AS x, id FROM t ORDER BY x") == [(1, None)]  # bare: the alias
    assert _keys("SELECT x, id FROM t ORDER BY t.x") == [(1, None)]  # the same source column


def test_a_partial_star_over_several_sources_resolves_nothing_it_cannot_place() -> None:
    sql = "SELECT t.*, u.id AS uid FROM t JOIN u ON t.id = u.id ORDER BY u.score"
    assert _keys(sql) == [(None, None)]
    # a name that two returned columns share is not found among the result's columns
    policy = _policy("SELECT * FROM t JOIN u ON t.id = u.id ORDER BY score")
    reference = _result(["id", "score", "id", "score"], [(1, 2, 1, 3), (2, 1, 2, 4)])
    other = _result(["id", "score", "id", "score"], [(2, 1, 2, 4), (1, 2, 1, 3)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, other, policy=policy, reference_has_order_by=True)


def test_runtime_name_matching_follows_the_dialect_for_quoted_identifiers() -> None:
    pg = _policy("SELECT * FROM t ORDER BY name", "postgres")
    reference = _result(["Name", "id"], [("a", 1), ("b", 2)])  # a quoted "Name" column
    other = _result(["Name", "id"], [("b", 2), ("a", 1)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):  # name is not "Name" there
        compare_results(reference, other, policy=pg, reference_has_order_by=True)
    lite = _policy("SELECT * FROM t ORDER BY name", "sqlite")
    assert _keys("SELECT * FROM t ORDER BY name") == [(None, "name")]
    outcome = compare_results(reference, other, policy=lite, reference_has_order_by=True)
    assert outcome.matches is False  # SQLite folds the case: Name is the key, and the order differs


def test_reordered_named_columns_with_integers_and_floats_in_separate_columns_match() -> None:
    policy = ComparisonPolicy(
        columns=ColumnComparisonPolicy.BY_NAME,
        ordering=OrderingPolicy.UNORDERED,
        numeric_policy=NumericPolicy.BY_VALUE,
        float_mode=FloatComparisonMode.ISCLOSE,
        float_relative_tolerance=1e-6,
    )
    reference = _result(["id", "amount"], [(1, 1.5)])
    candidate = _result(["amount", "id"], [(1.5000000001, 1)])
    assert compare_results(reference, candidate, policy=policy).matches
    # a column that really mixes the two is still undecided
    mixed = _result(["amount", "id"], [(1.5000000001, 9007199254740992.0)])
    with pytest.raises(ComparisonError, match="mixed exact and floating-point"):
        compare_results(_result(["id", "amount"], [(9007199254740993, 1.5)]), mixed, policy=policy)


def test_a_new_report_replays_and_carries_its_evidence_version() -> None:
    report = _real_report_with_finding()
    assert report.extensions["sql"]["evidence_version"] == "0.9"
    assert replay_report(report)["reproduced"] is True


def test_an_explicitly_ordered_comparison_without_order_by_replays_by_position(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "o.sqlite", [(1, "a", 1), (2, "b", 2)])
    report = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results ORDER BY name DESC",
        config=CheckConfig(
            max_attempts=10, ordering_policy=OrderingPolicy.ORDERED, minimization_max_attempts=10
        ),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert report.comparison_policy["order_keys"] is None  # the reference has no ORDER BY
    assert report.comparison_policy["effective_ordering"] == "ordered"
    assert replay_report(report)["reproduced"] is True


# --- review round 4 ------------------------------------------------------------------------------


def test_a_native_host_with_an_unknown_collation_confirms_nothing_that_depends_on_text_order() -> (
    None
):
    """The emulating engine compares text exactly, and that is no evidence about the user's engine
    (a dataset or table default collation is invisible to isitright): an order difference of text
    keys that the native engine shows is not a verified counterexample."""
    from isitright.packs.sql import ConnectionHost

    def run(sql: str) -> tuple[list[str], list[list[Any]]]:
        ascending = "DESC" not in sql.upper()
        rows = [["a", 1], ["b", 2]]
        return ["name", "id"], rows if ascending else rows[::-1]

    report = check(
        reference_sql="SELECT name, id FROM items ORDER BY id, name",
        candidate_sql="SELECT name, id FROM items ORDER BY id DESC, name",
        dialect="presto",
        ddl="CREATE TABLE web.items (id bigint, name varchar)",
        confirm=ConnectionHost(run=run),
        config=CheckConfig(max_attempts=60),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    finding = report.findings[0]
    assert report.comparison_policy["collation_unknown"] is False  # the emulating engine's reading
    assert finding.fidelity.verification.status == "NOT_VERIFIED"  # type: ignore[union-attr]
    assert finding.fidelity.verified_on is None
    assert "native run failed" in finding.fidelity.verification.note  # type: ignore[union-attr]
    assert UNDERDETERMINED in finding.fidelity.verification.note  # type: ignore[union-attr]


def test_a_native_disagreement_that_does_not_depend_on_text_order_is_still_verified() -> None:
    from isitright.packs.sql import ConnectionHost

    report = check(
        reference_sql="SELECT id FROM items ORDER BY id",
        candidate_sql="SELECT id FROM items WHERE id < 0",
        dialect="presto",
        ddl="CREATE TABLE web.items (id bigint, name varchar)",
        confirm=ConnectionHost(run=lambda sql: (["id"], [[1], [2]] if "<" not in sql else [])),
        config=CheckConfig(max_attempts=40),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert report.findings[0].fidelity.verification.status == "VERIFIED"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "dialect, sql",
    [
        ("bigquery", "SELECT * REPLACE (0 AS score) FROM t ORDER BY t.score"),
        ("bigquery", "SELECT * REPLACE (0 AS score) FROM t ORDER BY score"),
        ("bigquery", "SELECT * EXCEPT (score), score + 0 AS score FROM t ORDER BY t.score"),
        ("bigquery", "SELECT * EXCEPT (score) FROM t ORDER BY score"),
        ("bigquery", "SELECT * EXCEPT (score) FROM t ORDER BY 1"),
        ("duckdb", "SELECT * EXCLUDE (score), score + 0 AS score FROM t ORDER BY t.score"),
        ("duckdb", "SELECT * RENAME (score AS s) FROM t ORDER BY score"),
        ("duckdb", "SELECT * REPLACE (0 AS score) FROM t ORDER BY score"),
    ],
)
def test_a_modified_star_leaves_every_key_unresolved(dialect: str, sql: str) -> None:
    assert _keys(sql, dialect) == [(None, None)]
    # the same query with a plain star still resolves a bare key by name
    assert _keys("SELECT * FROM t ORDER BY score", dialect) == [(None, "score")]


def test_a_modified_star_that_replaces_the_key_value_is_no_tie_group() -> None:
    """The returned score is 0 for every row but the order is the source column's: the rows are
    not a tie, and the comparison must not read them as one."""
    tree = sqlglot.parse_one(
        "SELECT * REPLACE (0 AS score) FROM t ORDER BY t.score", read="bigquery"
    )
    assert isinstance(tree, exp.Query)
    policy = ComparisonPolicy(order_keys=order_keys(tree, "bigquery"))
    reference = _result(["id", "score"], [(1, 0), (2, 0), (3, 0)])
    other = _result(["id", "score"], [(3, 0), (2, 0), (1, 0)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        compare_results(reference, other, policy=policy, reference_has_order_by=True)


def test_sqlite_non_ascii_identifiers_that_differ_in_case_are_different_names() -> None:
    from isitright.packs.sql.models import OrderKey

    lower = "\u00e4"
    upper = "\u00c4"
    policy = ComparisonPolicy(order_keys=[OrderKey(name=lower, fold_case=True)])
    reference = _result([upper, "x"], [(1, 1), (2, 2)])
    other = _result([upper, "x"], [(2, 2), (1, 1)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):  # not the same name
        compare_results(reference, other, policy=policy, reference_has_order_by=True)
    ascii_policy = ComparisonPolicy(order_keys=[OrderKey(name="name", fold_case=True)])
    named = _result(["Name", "x"], [(1, 1), (2, 2)])
    swapped = _result(["Name", "x"], [(2, 2), (1, 1)])
    assert not compare_results(
        named, swapped, policy=ascii_policy, reference_has_order_by=True
    ).matches  # ASCII case is folded: found, and the order differs
    assert not compare_results(
        named, named.model_copy(update={"rows": []}), policy=ascii_policy
    ).matches


def test_the_duckdb_default_collation_is_established_not_assumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection whose default collation was changed is reset to BINARY before a query runs."""
    import duckdb

    from isitright.packs.sql.dialects import get_dialect
    from isitright.packs.sql.hosts import DuckdbHost
    from isitright.packs.sql.postgres_ddl import Schema
    from isitright.packs.sql.state import DatabaseState, TableState
    from isitright.packs.sql.warehouse_ddl import parse_warehouse_schema

    real = duckdb.connect

    def changed(*args: Any, **kwargs: Any) -> Any:
        connection = real(*args, **kwargs)
        connection.execute("SET default_collation = 'nocase'")
        return connection

    monkeypatch.setattr(duckdb, "connect", changed)
    dialect = get_dialect("bigquery")
    db = parse_warehouse_schema("CREATE TABLE d.t (g STRING)", dialect)
    host = DuckdbHost(Schema(db), dialect)
    sql = "SELECT 'a' = 'A' AS same, 'a' < 'B' AS before"
    state = DatabaseState((TableState("t", ("g",), ()),))
    left, _ = host.run_pair(state, sql, sql, timeout_seconds=10, max_result_rows=10)
    assert [[c.value for c in r] for r in left.rows] == [[False, False]]  # BINARY: not NOCASE
