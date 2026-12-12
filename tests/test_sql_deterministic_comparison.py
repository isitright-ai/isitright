# Proposed fixture: pending owner review
"""N8: deterministic SQL comparison.

Expected values come from a separate drafting pass that worked from the task description only
(ties under ORDER BY compared by group, a LIMIT through a tie or unresolvable keys inconclusive,
volatile functions unsupported, the reference run twice, a named numeric policy, benchmark
presets, and the category of a native confirmation).
"""

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from sqlglot import exp
from typer.testing import CliRunner

from isitright import CheckConfig, check
from isitright.cli import app
from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql.comparison import (
    UNDERDETERMINED,
    ComparisonError,
    CutTies,
    compare_results,
    cut_ties_of,
)
from isitright.packs.sql.errors import SqlInputError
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
from isitright.packs.sql.ordering import is_limited, literal_offset, order_keys
from isitright.packs.sql.presets import PRESETS, preset_fields
from isitright.packs.sql.volatile import volatile_functions

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
BOX_DRAWING_RE = re.compile(r"[\u2500-\u257f]")


def _cell(value: Any) -> CanonicalValue:
    if value is None:
        return CanonicalValue(kind=CanonicalValueKind.NULL, value=None)
    if isinstance(value, bool):
        return CanonicalValue(kind=CanonicalValueKind.BOOLEAN, value=value)
    if isinstance(value, int):
        return CanonicalValue(kind=CanonicalValueKind.INTEGER, value=value)
    if isinstance(value, float):
        return CanonicalValue(kind=CanonicalValueKind.FLOAT, value=value)
    return CanonicalValue(kind=CanonicalValueKind.TEXT, value=value)


def _result(columns: list[str], rows: list[tuple[Any, ...]]) -> QueryResult:
    return QueryResult(
        columns=[ResultColumn(name=name) for name in columns],
        rows=[[_cell(v) for v in row] for row in rows],
    )


def _policy(sql: str, **updates: Any) -> ComparisonPolicy:
    """The policy an audit builds for this reference query."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    assert isinstance(tree, exp.Query)
    return ComparisonPolicy(
        order_keys=order_keys(tree, "sqlite"),
        order_limited=is_limited(tree),
        order_offset=literal_offset(tree),
        **updates,
    )


def _compare(reference: QueryResult, candidate: QueryResult, policy: ComparisonPolicy, **kw: Any):
    return compare_results(reference, candidate, policy=policy, reference_has_order_by=True, **kw)


COLUMNS = ["name", "score"]
BY_SCORE = _policy("SELECT name, score FROM results ORDER BY score DESC")


# --- tie groups (decision 3, finding Q1) ----------------------------------------------------------


def test_tied_rows_in_another_order_match() -> None:
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 80), ("d", 70)])
    candidate = _result(COLUMNS, [("a", 90), ("c", 80), ("b", 80), ("d", 70)])
    outcome = _compare(reference, candidate, BY_SCORE)
    assert outcome.matches is True
    assert outcome.ordered is True


def test_groups_out_of_order_across_distinct_keys_differ() -> None:
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 80), ("d", 70)])
    candidate = _result(COLUMNS, [("b", 80), ("a", 90), ("c", 80), ("d", 70)])
    outcome = _compare(reference, candidate, BY_SCORE)
    assert outcome.matches is False
    assert outcome.difference == "ordered row 0 differs"


def test_asc_against_desc_still_differs() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score ASC")
    reference = _result(COLUMNS, [("c", 70), ("b", 80), ("a", 90)])
    candidate = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 70)])
    outcome = _compare(reference, candidate, policy)
    assert outcome.matches is False
    assert outcome.difference is not None and outcome.difference.startswith("ordered row 0")


def test_a_different_multiset_inside_a_tie_group_differs() -> None:
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 80), ("d", 70)])
    candidate = _result(COLUMNS, [("a", 90), ("b", 80), ("b", 80), ("d", 70)])
    outcome = _compare(reference, candidate, BY_SCORE)
    assert outcome.matches is False
    assert outcome.difference == "ordered row 1 differs (a group of 2 rows with equal sort keys)"


def test_null_sort_keys_form_one_tie_group() -> None:
    policy = _policy("SELECT id, k FROM t ORDER BY k")
    reference = _result(["id", "k"], [(1, None), (2, None), (3, 5)])
    assert _compare(reference, _result(["id", "k"], [(2, None), (1, None), (3, 5)]), policy).matches
    assert not _compare(
        reference, _result(["id", "k"], [(3, 5), (1, None), (2, None)]), policy
    ).matches


def test_without_sort_keys_the_comparison_stays_positional() -> None:
    """Ordered was asked for and the reference has no ORDER BY: rows are compared by position."""
    policy = ComparisonPolicy()
    reference = _result(COLUMNS, [("b", 80), ("c", 80)])
    candidate = _result(COLUMNS, [("c", 80), ("b", 80)])
    outcome = _compare(reference, candidate, policy)
    assert outcome.matches is False
    assert outcome.difference == "ordered row 0 differs"


def test_unresolvable_sort_keys_are_inconclusive_when_rows_differ() -> None:
    policy = _policy("SELECT name FROM results ORDER BY score DESC")
    reference = _result(["name"], [("a",), ("b",), ("c",)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        _compare(reference, _result(["name"], [("a",), ("c",), ("b",)]), policy)
    # identical rows: nothing to decide
    assert _compare(reference, reference, policy).matches


@pytest.mark.parametrize(
    "sql, columns",
    [
        ("SELECT name, score FROM results ORDER BY score DESC", COLUMNS),
        ("SELECT name, score FROM results ORDER BY 2 DESC", COLUMNS),
        ("SELECT name AS n, score AS s FROM results ORDER BY s DESC", ["n", "s"]),
        ("SELECT name, score FROM results ORDER BY results.score DESC", COLUMNS),
        ("SELECT * FROM results ORDER BY score DESC", COLUMNS),
    ],
)
def test_sort_keys_that_resolve(sql: str, columns: list[str]) -> None:
    policy = _policy(sql)
    reference = _result(columns, [("a", 90), ("b", 80), ("c", 80)])
    candidate = _result(columns, [("a", 90), ("c", 80), ("b", 80)])
    assert _compare(reference, candidate, policy).matches


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name, score FROM results ORDER BY score * -1",
        "SELECT name, score FROM results ORDER BY lower(name)",
    ],
)
def test_sort_keys_that_do_not_resolve(sql: str) -> None:
    policy = _policy(sql)
    reference = _result(COLUMNS, [("a", 90), ("b", 80), ("c", 80)])
    candidate = _result(COLUMNS, [("a", 90), ("c", 80), ("b", 80)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        _compare(reference, candidate, policy)


# --- a LIMIT through a tie (decision 3) ----------------------------------------------------------

LIMIT_2 = _policy("SELECT name, score FROM results ORDER BY score DESC LIMIT 2")


def _full(scores: list[int]) -> QueryResult:
    return _result(COLUMNS, [(name, score) for name, score in zip("abcd", scores, strict=False)])


@pytest.mark.parametrize(
    "scores, start, end",
    [
        ([90, 80, 70, 60], False, False),
        ([90, 80, 80, 70], False, True),  # the tie straddles the cut
        ([90, 90, 70, 60], False, False),  # the tie is inside the rows returned
        ([90, 80, 70, 70], False, False),  # the tie is beyond the cut
        ([90, 90, 90, 60], False, True),
    ],
)
def test_cut_ties_of_reads_the_rows_beyond_the_cut(
    scores: list[int], start: bool, end: bool
) -> None:
    full = _full(scores)
    reference = _result(COLUMNS, [(r[0].value, r[1].value) for r in full.rows[:2]])
    assert cut_ties_of(LIMIT_2, reference, full) == CutTies(start, end)


def test_a_difference_in_a_group_the_limit_cuts_is_inconclusive() -> None:
    reference = _result(COLUMNS, [("a", 90), ("b", 80)])
    candidate = _result(COLUMNS, [("a", 90), ("c", 80)])
    cut = lambda: CutTies(False, True)  # noqa: E731
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        _compare(reference, candidate, LIMIT_2, cut_ties=cut)
    # no tie at the cut: the same rows are a counterexample
    outcome = _compare(reference, candidate, LIMIT_2, cut_ties=lambda: CutTies(False, False))
    assert outcome.matches is False


def test_a_difference_before_the_cut_tie_is_still_a_counterexample() -> None:
    reference = _result(COLUMNS, [("a", 90), ("b", 80)])
    candidate = _result(COLUMNS, [("z", 95), ("c", 80)])
    outcome = _compare(reference, candidate, LIMIT_2, cut_ties=lambda: CutTies(False, True))
    assert outcome.matches is False
    assert outcome.difference == "ordered row 0 differs"


def test_a_different_row_count_is_a_counterexample_even_at_a_cut_tie() -> None:
    reference = _result(COLUMNS, [("a", 90)])
    candidate = _result(COLUMNS, [("a", 90), ("b", 90)])
    policy = _policy("SELECT name, score FROM results ORDER BY score DESC LIMIT 1")
    outcome = _compare(reference, candidate, policy, cut_ties=lambda: CutTies(False, True))
    assert outcome.matches is False
    assert outcome.difference == "row count differs: reference=1, candidate=2"


def test_offset_ties_are_read_at_the_start_of_the_slice() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score DESC LIMIT 1 OFFSET 1")
    assert policy.order_offset == 1
    full = _full([90, 80, 80, 70])
    reference = _result(COLUMNS, [("b", 80)])
    assert cut_ties_of(policy, reference, full) == CutTies(False, True)
    full = _full([90, 90, 80, 70])
    assert cut_ties_of(policy, reference, full) == CutTies(True, False)


# --- the audit, end to end ------------------------------------------------------------------------


def _database(path: Path, rows: list[tuple[int, str, int]]) -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE results (player_id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
            "score INTEGER NOT NULL)"
        )
        connection.executemany("INSERT INTO results VALUES (?, ?, ?)", rows)
    return path


FAST = CheckConfig(max_attempts=40, minimization_max_attempts=20)


def test_a_candidate_that_breaks_ties_differently_is_no_counterexample(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80), (3, "c", 80)])
    result = check(
        database=database,
        reference_sql="SELECT name, score FROM results ORDER BY score DESC",
        candidate_sql="SELECT name, score FROM results ORDER BY score DESC, name DESC",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert result.original_state["outputs_match"] is True
    assert result.comparison_policy["order_keys"] == [
        {"ordinal": None, "name": "score", "fold_case": True, "descending": True}
    ] or result.comparison_policy["order_keys"] == [
        {"ordinal": 2, "name": None, "fold_case": False, "descending": True}
    ]


def test_ascending_against_descending_is_a_counterexample(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80), (3, "c", 70)])
    result = check(
        database=database,
        reference_sql="SELECT name, score FROM results ORDER BY score ASC",
        candidate_sql="SELECT name, score FROM results ORDER BY score DESC",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND


def test_limit_one_over_a_tie_is_inconclusive(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 90), (3, "c", 70)])
    with sqlite3.connect(database) as connection:
        (first,) = connection.execute(
            "SELECT name FROM results ORDER BY score DESC LIMIT 1"
        ).fetchone()
    # the candidate that breaks the tie the other way than the engine did
    direction = "DESC" if first == "a" else "ASC"
    result = check(
        database=database,
        reference_sql="SELECT name, score FROM results ORDER BY score DESC LIMIT 1",
        candidate_sql=(
            f"SELECT name, score FROM results ORDER BY score DESC, name {direction} LIMIT 1"
        ),
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert result.errors[0]["code"] == "AMBIGUOUS_COMPARISON"
    assert UNDERDETERMINED in result.errors[0]["message"]


def test_the_quick_start_tie_is_no_false_counterexample(tmp_path: Path) -> None:
    """Q1: reference ORDER BY amount_owed against ORDER BY amount_owed, province DESC."""
    database = tmp_path / "tribute.sqlite"
    root = Path(__file__).parent.parent / "examples" / "sqlite"
    with sqlite3.connect(database) as connection:
        connection.executescript((root / "schema.sql").read_text(encoding="utf-8"))
        connection.executescript((root / "seed.sql").read_text(encoding="utf-8"))
    result = check(
        database=database,
        reference_sql="SELECT province, amount_owed FROM tribute ORDER BY amount_owed",
        candidate_sql=(
            "SELECT province, amount_owed FROM tribute ORDER BY amount_owed, province DESC"
        ),
    )
    assert result.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET


# --- volatile queries (Q2) ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql, name",
    [
        ("SELECT name, random() FROM results", "random"),
        ("SELECT name FROM results ORDER BY random()", "random"),
        ("SELECT hex(randomblob(16)) FROM results", "randomblob"),
        ("SELECT datetime('now') FROM results", "now"),
        ("SELECT strftime('%s', 'now') FROM results", "now"),
        ("SELECT date() FROM results", "date"),
        ("SELECT CURRENT_TIMESTAMP", "current_timestamp"),
    ],
)
def test_sqlite_volatile_query_is_unsupported_and_named(
    tmp_path: Path, sql: str, name: str
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    for reference, candidate in ((sql, sql), (sql, "SELECT 1"), ("SELECT 1", sql)):
        result = check(database=database, reference_sql=reference, candidate_sql=candidate)
        assert result.divergence_status is DivergenceStatus.UNSUPPORTED
        assert result.errors[0]["code"] == "UNSUPPORTED_SQL"
        assert name in result.errors[0]["message"].lower()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT name, score FROM results WHERE name = 'now()'",
        "SELECT name FROM results WHERE name = 'random()'",
        "SELECT name AS current_timestamp_label FROM results",
        "SELECT date('2020-01-01'), datetime('2020-01-01 10:00', '+1 day') FROM results",
        "SELECT strftime('%Y', '2020-05-05') FROM results",
        "SELECT name FROM results -- uses random() in a comment",
    ],
)
def test_sqlite_lookalikes_are_not_volatile(sql: str) -> None:
    tree = sqlglot.parse_one(sql, read="sqlite")
    assert volatile_functions(tree, "sqlite") == []


@pytest.mark.parametrize(
    "dialect, sql, name",
    [
        ("postgres", "SELECT random()", "random"),
        ("postgres", "SELECT now()", "current_timestamp"),
        ("postgres", "SELECT current_timestamp", "current_timestamp"),
        ("postgres", "SELECT gen_random_uuid()", "gen_random_uuid"),
        ("postgres", "SELECT uuid_generate_v4()", "uuid_generate_v4"),
        ("postgres", "SELECT clock_timestamp()", "clock_timestamp"),
        ("postgres", "SELECT nextval('s')", "nextval"),
        ("postgres", "SELECT 'now'::timestamptz", "now"),
        ("bigquery", "SELECT RAND()", "rand"),
        ("bigquery", "SELECT CURRENT_TIMESTAMP()", "current_timestamp"),
        ("bigquery", "SELECT CURRENT_DATE()", "current_date"),
        ("bigquery", "SELECT GENERATE_UUID()", "generate_uuid"),
        ("trino", "SELECT random()", "rand"),
        ("trino", "SELECT rand()", "rand"),
        ("trino", "SELECT now()", "current_timestamp"),
        ("trino", "SELECT uuid()", "uuid"),
        ("trino", "SELECT localtimestamp", "localtimestamp"),
        ("presto", "SELECT shuffle(a) FROM t", "shuffle"),
    ],
)
def test_other_dialects_name_the_volatile_function(dialect: str, sql: str, name: str) -> None:
    found = volatile_functions(sqlglot.parse_one(sql, read=dialect), dialect)
    assert found and name in found[0].lower()


def test_non_volatile_lookalikes_in_other_dialects() -> None:
    for dialect, sql in (
        ("postgres", "SELECT '2020-01-01'::date"),
        ("postgres", "SELECT random_seed FROM items"),
        ("bigquery", "SELECT label FROM items WHERE label = 'GENERATE_UUID()'"),
    ):
        assert volatile_functions(sqlglot.parse_one(sql, read=dialect), dialect) == []


def test_a_volatile_query_on_another_dialect_is_an_input_error() -> None:
    from isitright.packs.sql.audit import SqlAudit

    ddl = "CREATE TABLE results (player_id BIGINT PRIMARY KEY, name TEXT, score BIGINT);"
    with SqlAudit(engine="duckdb", dialect="postgres", ddl=ddl, verify_native=False) as audit:
        from isitright.packs.sql.audit import SqlCase

        with pytest.raises(SqlInputError, match=r"(?i)random"):
            audit.check(
                SqlCase("SELECT random() FROM results", "SELECT random() FROM results"), FAST
            )


# --- the reference twice on the original state (Q2) -----------------------------------------------


def test_a_reference_that_differs_from_itself_is_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80)])
    original = SqliteHost.run_each

    def run_each(self: SqliteHost, state: Any, queries: list[str], **kw: Any) -> Any:
        outputs = original(self, state, queries, **kw)
        if len(queries) == 3:  # the third text is the reference again
            again = outputs[2]
            assert isinstance(again, QueryResult)
            outputs[2] = again.model_copy(update={"rows": again.rows[:1]})
        return outputs

    monkeypatch.setattr(SqliteHost, "run_each", run_each)
    result = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "two runs" in result.errors[0]["message"]


def test_a_stable_reference_is_run_twice_and_agrees(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90), (2, "b", 80)])
    result = check(
        database=database,
        reference_sql="SELECT name FROM results",
        candidate_sql="SELECT name FROM results",
        config=FAST,
    )
    assert result.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET


# --- the numeric policy (Q5) ----------------------------------------------------------------------

NUMBERS = [
    # left, right, strict, by_value
    (1, 1.0, False, True),
    (0.1 + 0.2, 0.3, True, True),  # equal under the default float tolerance, both policies
    (2.5, 2.50, True, True),
    ("1", 1, False, False),
    (None, None, True, True),
    (None, 0, False, False),
    (True, 1, False, False),
    (1.0000001, 1.0, False, False),  # 1e-7 apart, outside the default 1e-9 tolerance
    (1.001, 1.0, False, False),
]


@pytest.mark.parametrize("left, right, strict, by_value", NUMBERS)
def test_numeric_policy_table(left: Any, right: Any, strict: bool, by_value: bool) -> None:
    expected = {NumericPolicy.STRICT: strict, NumericPolicy.BY_VALUE: by_value}
    for numeric, want in expected.items():
        policy = ComparisonPolicy(numeric_policy=numeric, ordering=OrderingPolicy.UNORDERED)
        outcome = compare_results(
            _result(["x"], [(left,)]), _result(["x"], [(right,)]), policy=policy
        )
        assert outcome.matches is want, (left, right, numeric)


def test_by_value_compares_decimals_and_integers() -> None:
    decimal = QueryResult(
        columns=[ResultColumn(name="x")],
        rows=[[CanonicalValue(kind=CanonicalValueKind.DECIMAL, value="1.00")]],
    )
    policy = ComparisonPolicy(numeric_policy=NumericPolicy.BY_VALUE)
    assert compare_results(decimal, _result(["x"], [(1,)]), policy=policy).matches
    assert not compare_results(decimal, _result(["x"], [(1,)]), policy=ComparisonPolicy()).matches


def test_by_value_works_in_unordered_multisets() -> None:
    policy = ComparisonPolicy(
        numeric_policy=NumericPolicy.BY_VALUE, ordering=OrderingPolicy.UNORDERED
    )
    reference = _result(["x", "y"], [(1, "a"), (2, "b")])
    candidate = _result(["x", "y"], [(2.0, "b"), (1.0, "a")])
    assert compare_results(reference, candidate, policy=policy).matches


def test_the_cli_accepts_only_the_named_numeric_policies(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["sql", "check", "--help"], env={"COLUMNS": "200"})
    output = " ".join(BOX_DRAWING_RE.sub(" ", ANSI_ESCAPE_RE.sub("", result.output)).split())
    assert "--numeric-policy" in output
    assert "--preset" in output
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    ref = tmp_path / "r.sql"
    ref.write_text("SELECT score FROM results", encoding="utf-8")
    bad = runner.invoke(
        app,
        ["sql", "check", "--database", str(database), "--reference", str(ref),
         "--candidate", str(ref), "--numeric-policy", "rounded"],
    )  # fmt: skip
    assert bad.exit_code != 0
    assert "strict" in bad.output and "by_value" in bad.output


# --- presets --------------------------------------------------------------------------------------


def test_presets_are_the_documented_ones() -> None:
    assert set(PRESETS) == {"bird", "spider2"}
    assert preset_fields("spider2")["float_absolute_tolerance"] == 1e-2
    assert preset_fields("spider2")["null_as_zero"] is True
    assert preset_fields("bird")["rows_as_set"] is True
    assert preset_fields("bird")["float_mode"] is FloatComparisonMode.EXACT
    with pytest.raises(SqlInputError, match="bird, spider2"):
        preset_fields("spider")


def _preset_policy(name: str) -> ComparisonPolicy:
    fields = preset_fields(name)
    return ComparisonPolicy(
        columns=fields["column_policy"],
        ordering=fields["ordering_policy"],
        numeric_policy=fields["numeric_policy"],
        float_mode=fields["float_mode"],
        float_relative_tolerance=fields["float_relative_tolerance"],
        float_absolute_tolerance=fields["float_absolute_tolerance"],
        null_as_zero=fields["null_as_zero"],
        column_vectors=fields["column_vectors"],
        rows_as_set=fields["rows_as_set"],
    )


def test_bird_preset_compares_rows_as_a_set_with_python_equality() -> None:
    """Evaluator: set(predicted) == set(gold) on fetchall() tuples (read in the evaluator code)."""
    policy = _preset_policy("bird")
    reference = _result(["x", "y"], [(1, "a"), (2, "b")])
    # order ignored, duplicates collapsed, 1 equals 1.0
    assert compare_results(
        reference, _result(["x", "y"], [(2.0, "b"), (1.0, "a"), (1, "a")]), policy=policy
    ).matches
    # no tolerance
    assert not compare_results(
        _result(["x"], [(1.0,)]), _result(["x"], [(1.0000001,)]), policy=policy
    ).matches
    # NULL equals NULL, not 0
    assert compare_results(
        _result(["x"], [(None,)]), _result(["x"], [(None,)]), policy=policy
    ).matches
    assert not compare_results(
        _result(["x"], [(None,)]), _result(["x"], [(0,)]), policy=policy
    ).matches
    # width must agree
    assert not compare_results(
        reference, _result(["x", "y", "z"], [(1, "a", 0), (2, "b", 0)]), policy=policy
    ).matches


def test_the_default_comparison_keeps_duplicates() -> None:
    policy = ComparisonPolicy(ordering=OrderingPolicy.UNORDERED)
    assert not compare_results(
        _result(["x"], [(1,), (2,)]), _result(["x"], [(1,), (2,), (1,)]), policy=policy
    ).matches


def test_spider2_preset_ignores_names_and_extra_columns_and_reads_null_as_zero() -> None:
    """Evaluator: every gold column must match some prediction column; abs_tol 1e-2; NaN -> 0."""
    policy = _preset_policy("spider2")
    assert policy.columns is ColumnComparisonPolicy.CONTAINED
    reference = _result(["total"], [(10.0,), (None,)])
    candidate = _result(["extra", "t"], [("k", 10.004), ("m", 0)])
    assert compare_results(reference, candidate, policy=policy).matches
    assert not compare_results(reference, _result(["t"], [(10.5,), (0,)]), policy=policy).matches


def test_a_preset_cannot_be_combined_with_the_option_it_sets(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    ref = tmp_path / "r.sql"
    ref.write_text("SELECT score FROM results", encoding="utf-8")
    runner = CliRunner()
    base = ["sql", "check", "--database", str(database), "--reference", str(ref),
            "--candidate", str(ref), "--max-attempts", "5",
            "--output-dir", str(tmp_path / "o")]  # fmt: skip
    clash = runner.invoke(app, [*base, "--preset", "bird", "--ordering", "ordered"])
    assert clash.exit_code != 0
    assert "--ordering" in clash.output
    unknown = runner.invoke(app, [*base, "--preset", "nope"])
    assert unknown.exit_code != 0
    ok = runner.invoke(app, [*base, "--preset", "bird"])
    assert ok.exit_code == 0, ok.output


def test_a_preset_reaches_the_report_policy(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite", [(1, "a", 90)])
    fields = preset_fields("spider2")
    config = CheckConfig(max_attempts=5, **fields)
    result = check(
        database=database,
        reference_sql="SELECT score FROM results",
        candidate_sql="SELECT score FROM results",
        config=config,
    )
    assert result.comparison_policy["numeric_policy"] == "by_value"
    assert result.comparison_policy["null_as_zero"] is True


# --- native verification keeps the category of the disagreement (owner requirement 2026-11-27) ----

PRESTO_DDL = "CREATE TABLE web.items (id bigint, tags array(bigint), name varchar)"
PRESTO_LEFT = "SELECT t.id, tag FROM items AS t LEFT JOIN UNNEST(t.tags) AS u(tag) ON TRUE"
PRESTO_CROSS = "SELECT t.id, tag FROM items AS t CROSS JOIN UNNEST(t.tags) AS u(tag)"


def _native(left_rows: list[list[Any]], cross_rows: list[list[Any]]) -> Any:
    from isitright.packs.sql import ConnectionHost

    def run(sql: str) -> tuple[list[str], list[list[Any]]]:
        return ["id", "tag"], (left_rows if "LEFT JOIN" in sql else cross_rows)

    return ConnectionHost(run=run)


def test_a_native_disagreement_of_the_same_kind_is_confirmed() -> None:
    # emulated: the LEFT JOIN keeps a row, the CROSS JOIN has none (row counts differ);
    # native: the same
    report = check(
        reference_sql=PRESTO_LEFT,
        candidate_sql=PRESTO_CROSS,
        dialect="presto",
        ddl=PRESTO_DDL,
        confirm=_native([[10, None]], []),
    )
    finding = report.findings[0]
    verification = finding.fidelity.verification
    assert verification is not None
    assert verification.status == "VERIFIED"
    assert verification.found_category == "row_count"
    assert verification.native_category == "row_count"
    assert finding.fidelity.verified_on == "NATIVE_INLINE"


def test_a_native_disagreement_of_another_kind_is_kept_and_not_confirmed() -> None:
    # native: both queries return one row, with different values (not the row-count difference
    # that was found on the emulating engine)
    report = check(
        reference_sql=PRESTO_LEFT,
        candidate_sql=PRESTO_CROSS,
        dialect="presto",
        ddl=PRESTO_DDL,
        confirm=_native([[10, None]], [[10, 5]]),
    )
    finding = report.findings[0]
    verification = finding.fidelity.verification
    assert verification is not None
    assert verification.status == "DIFFERENT_CATEGORY"
    assert verification.found_category == "row_count"
    assert verification.native_category == "row_values"
    assert "not confirmed" in verification.note
    # not presented as verified, and both observations are in the finding
    assert finding.fidelity.verified_on is None
    assert report.extensions["sql"]["native_verification"] == "NATIVE_UNVERIFIED"
    assert finding.divergence["difference"].startswith("row count differs")
    native = finding.divergence["native_results"]
    assert len(native["reference_result"]["rows"]) == len(native["candidate_result"]["rows"]) == 1


def test_a_difference_in_the_group_an_offset_cuts_is_inconclusive() -> None:
    policy = _policy("SELECT name, score FROM results ORDER BY score DESC LIMIT 2 OFFSET 1")
    reference = _result(COLUMNS, [("b", 80), ("c", 70)])
    candidate = _result(COLUMNS, [("x", 80), ("c", 70)])
    with pytest.raises(ComparisonError, match=UNDERDETERMINED):
        _compare(reference, candidate, policy, cut_ties=lambda: CutTies(True, False))
    outcome = _compare(reference, candidate, policy, cut_ties=lambda: CutTies(False, False))
    assert outcome.matches is False
