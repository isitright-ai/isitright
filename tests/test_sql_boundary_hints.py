# Proposed fixture: pending owner review
"""SQL boundary hints and search coverage, from the schema alone.

The pairs and their expected outcomes were drafted from the task description before the
implementation was written: date and timestamp boundaries on PostgreSQL and BigQuery, top-N ties
under the tie-group comparison, HAVING and LIMIT thresholds, neighbors at the column's scale, and
equivalent pairs that must stay clean. A witness is a property every world on which the pair differs
must have, checked on the world the finding shows.
"""

from __future__ import annotations

from typing import Any

import pytest

from isitright import check
from isitright.core.evidence import CaseReport, DivergenceStatus
from isitright.core.families import AGENT_ONLY_FAMILIES
from isitright.core.families._util import neighbors
from isitright.packs.sql.comparison import difference_kind
from isitright.packs.sql.hints import numeric_step
from isitright.packs.sql.models import QueryResult
from isitright.packs.sql.schema import ColumnSchema

EVENTS = "CREATE TABLE events (id INTEGER PRIMARY KEY, d DATE);"
LOGINS = "CREATE TABLE logins (id INTEGER PRIMARY KEY, ts TIMESTAMP);"
BIGQUERY = (
    "CREATE TABLE shop.events (id INT64 NOT NULL, d DATE, ts TIMESTAMP, "
    "PRIMARY KEY (id) NOT ENFORCED);"
)
PLAYERS = "CREATE TABLE players (id INTEGER PRIMARY KEY, name TEXT, score INTEGER NOT NULL);"
ORDERS = (
    "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, "
    "amount NUMERIC(10,2));"
)
FOUND = DivergenceStatus.COUNTEREXAMPLE_FOUND
CLEAN = DivergenceStatus.NOT_FOUND_WITHIN_BUDGET


def _check(dialect: str, ddl: str, reference: str, candidate: str, **kwargs: Any) -> CaseReport:
    """A schema-only check on DuckDB; the native confirmation (a PostgreSQL server per check) is
    left to one test below, since what is checked here is what the search finds."""
    return check(
        engine=kwargs.pop("engine", "duckdb"),
        dialect=dialect,
        ddl=ddl,
        reference_sql=reference,
        candidate_sql=candidate,
        verify_native=kwargs.pop("verify_native", False),
        **kwargs,
    )


def _rows(report: CaseReport, table: str) -> list[dict[str, Any]]:
    state: dict[str, list[dict[str, Any]]] = report.findings[0].divergence["candidate_state"]
    return state[table]


def _found(report: CaseReport, kind: str) -> None:
    """A counterexample whose difference is of the drafted kind on the world it shows."""
    assert report.divergence_status is FOUND, report.headline
    divergence = report.findings[0].divergence
    found = difference_kind(
        QueryResult.model_validate(divergence["reference_result"]),
        QueryResult.model_validate(divergence["candidate_result"]),
    )
    assert found == kind, divergence["difference"]


# --- dates and timestamps -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "candidate", "day"),
    [
        ("d >= '2024-01-01'", "d > '2024-01-01'", "2024-01-01"),
        ("d >= DATE '2024-01-01'", "d > DATE '2024-01-01'", "2024-01-01"),
        ("d >= CAST('2024-01-01' AS DATE)", "d > CAST('2024-01-01' AS DATE)", "2024-01-01"),
        ("d >= '2024-01-01'::date", "d > '2024-01-01'::date", "2024-01-01"),
        ("d >= '2024-01-01'", "d > DATE '2024-01-01'", "2024-01-01"),
        ("d < '2024-02-01'", "d <= '2024-02-01'", "2024-02-01"),
        ("d >= '2024-01-01' AND d < '2024-02-01'", "d BETWEEN '2024-01-01' AND '2024-02-01'",
         "2024-02-01"),
    ],
    ids=["string", "date-literal", "cast", "double-colon", "mixed", "upper-side", "between"],
)  # fmt: skip
def test_postgres_date_boundary_is_found_from_the_schema(
    reference: str, candidate: str, day: str
) -> None:
    report = _check(
        "postgres",
        EVENTS,
        f"SELECT id FROM events WHERE {reference}",
        f"SELECT id FROM events WHERE {candidate}",
    )
    _found(report, "row_count")
    assert any(row["d"] == day for row in _rows(report, "events"))
    assert any(name.startswith("literal:events.d=") for name in report.search.hints_used)


def test_a_postgres_date_boundary_found_from_the_schema_is_confirmed_natively() -> None:
    report = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d >= '2024-01-01'",
        "SELECT id FROM events WHERE d > '2024-01-01'",
        verify_native=True,
    )
    _found(report, "row_count")
    assert any(row["d"] == "2024-01-01" for row in _rows(report, "events"))
    assert report.execution_fidelity.verified_on == "NATIVE_ISOLATED"


def test_postgres_date_count_differs_by_value() -> None:
    report = _check(
        "postgres",
        EVENTS,
        "SELECT COUNT(*) AS n FROM events WHERE d >= DATE '2024-01-01'",
        "SELECT COUNT(*) AS n FROM events WHERE d > DATE '2024-01-01'",
    )
    _found(report, "row_values")
    assert any(row["d"] == "2024-01-01" for row in _rows(report, "events"))


@pytest.mark.parametrize(
    ("reference", "candidate"),
    [
        ("ts >= '2024-01-01 00:00:00'", "ts > '2024-01-01 00:00:00'"),
        ("ts >= TIMESTAMP '2024-01-01 00:00:00'", "ts > TIMESTAMP '2024-01-01 00:00:00'"),
        ("ts >= '2024-01-01'", "ts > '2024-01-01'"),
    ],
    ids=["string", "timestamp-literal", "date-only-string"],
)
def test_postgres_timestamp_boundary_is_found_from_the_schema(
    reference: str, candidate: str
) -> None:
    report = _check(
        "postgres",
        LOGINS,
        f"SELECT id FROM logins WHERE {reference}",
        f"SELECT id FROM logins WHERE {candidate}",
    )
    _found(report, "row_count")
    assert any(str(row["ts"]).startswith("2024-01-01 00:00:00") for row in _rows(report, "logins"))


def test_postgres_inclusive_end_date_on_a_timestamp_is_found() -> None:
    report = _check(
        "postgres",
        LOGINS,
        "SELECT id FROM logins WHERE ts >= '2024-01-01' AND ts < '2024-02-01'",
        "SELECT id FROM logins WHERE ts BETWEEN '2024-01-01' AND '2024-01-31'",
    )
    _found(report, "row_count")
    assert any(
        "2024-01-31 00:00:00" < str(row["ts"]) < "2024-02-01 00:00:00"
        for row in _rows(report, "logins")
    )


@pytest.mark.parametrize(
    ("reference", "candidate", "column", "value"),
    [
        ("d >= '2024-01-01'", "d > '2024-01-01'", "d", "2024-01-01"),
        ("d >= DATE '2024-01-01'", "d > DATE '2024-01-01'", "d", "2024-01-01"),
        ("d < CAST('2024-02-01' AS DATE)", "d <= CAST('2024-02-01' AS DATE)", "d", "2024-02-01"),
        ("ts >= TIMESTAMP '2024-01-01 00:00:00+00'", "ts > TIMESTAMP '2024-01-01 00:00:00+00'",
         "ts", "2024-01-01 00:00:00"),
    ],
    ids=["string", "date-literal", "cast-upper-side", "timestamp-literal"],
)  # fmt: skip
def test_bigquery_date_boundary_is_found_from_the_schema(
    reference: str, candidate: str, column: str, value: str
) -> None:
    report = _check(
        "bigquery",
        BIGQUERY,
        f"SELECT id FROM shop.events WHERE {reference}",
        f"SELECT id FROM shop.events WHERE {candidate}",
    )
    _found(report, "row_count")
    assert report.execution_fidelity.found_on == "EMULATED"
    rows = next(iter(report.findings[0].divergence["candidate_state"].values()))
    assert any(str(row[column]).startswith(value) for row in rows)


def test_sqlite_date_text_is_stepped_as_a_date() -> None:
    report = check(
        ddl="CREATE TABLE events (id INTEGER PRIMARY KEY, d DATE);",
        reference_sql="SELECT id FROM events WHERE d > '2023-12-31'",
        candidate_sql="SELECT id FROM events WHERE d >= '2024-01-02'",
    )
    _found(report, "row_count")  # only 2024-01-01, a day from either literal, tells them apart
    assert any(row["d"] == "2024-01-01" for row in _rows(report, "events"))


# --- top-N ties under the tie-group comparison --------------------------------------------------


def test_top_one_against_every_row_with_the_maximum_differs_on_a_tie() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 1",
        "SELECT id, score FROM players WHERE score = (SELECT MAX(score) FROM players) "
        "ORDER BY score DESC",
    )
    _found(report, "row_count")
    scores = sorted((row["score"] for row in _rows(report, "players")), reverse=True)
    assert len(scores) >= 2 and scores[0] == scores[1]
    assert "ordering:players.score:desc" in report.search.hints_used


def test_top_three_against_rank_differs_when_a_tie_straddles_the_cut() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 3",
        "SELECT id, score FROM (SELECT id, score, RANK() OVER (ORDER BY score DESC) AS r "
        "FROM players) AS ranked WHERE r <= 3 ORDER BY score DESC",
    )
    _found(report, "row_count")
    scores = sorted((row["score"] for row in _rows(report, "players")), reverse=True)
    assert len(scores) >= 4 and scores[2] == scores[3]
    assert "threshold:players:limit=3" in report.search.hints_used


def test_a_candidate_that_only_breaks_the_tie_is_never_a_counterexample() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 1",
        "SELECT id, score FROM players ORDER BY score DESC, id LIMIT 1",
    )
    assert report.divergence_status is CLEAN, report.headline
    assert report.search.family_coverage["tie"].executed > 0


def test_ascending_against_descending_with_a_limit_is_still_found() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 1",
        "SELECT id, score FROM players ORDER BY score ASC LIMIT 1",
    )
    _found(report, "row_values")
    assert len({row["score"] for row in _rows(report, "players")}) >= 2


# --- HAVING and LIMIT thresholds -----------------------------------------------------------------


@pytest.mark.parametrize("threshold", [3, 5])
def test_having_count_threshold_is_found_with_a_group_of_exactly_that_size(threshold: int) -> None:
    report = _check(
        "postgres",
        ORDERS,
        f"SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= {threshold}",
        f"SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) > {threshold}",
    )
    _found(report, "row_count")
    groups: dict[Any, int] = {}
    for row in _rows(report, "orders"):
        groups[row["customer_id"]] = groups.get(row["customer_id"], 0) + 1
    assert threshold in groups.values()
    assert f"threshold:orders:having={threshold}" in report.search.hints_used
    assert report.search.family_coverage["cardinality_boundary"].executed > 0


def test_limit_ten_against_limit_nine_is_found() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id FROM players ORDER BY id LIMIT 10",
        "SELECT id FROM players ORDER BY id LIMIT 9",
    )
    _found(report, "row_count")
    assert len(_rows(report, "players")) >= 10
    assert report.findings[0].mutation_path[0].family == "cardinality_boundary"


def test_a_limit_is_a_row_count_not_a_column_value() -> None:
    report = _check(
        "postgres",
        PLAYERS,
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 2",
        "SELECT id, score FROM players ORDER BY score DESC LIMIT 2",
    )
    assert report.divergence_status is CLEAN
    assert not [n for n in report.search.hints_used if n.startswith("literal:")]
    assert "threshold:players:limit=2" in report.search.hints_used


# --- neighbors at the column's scale -------------------------------------------------------------


@pytest.mark.parametrize(
    ("ddl", "reference", "candidate", "low", "high"),
    [
        ("CREATE TABLE readings (id INTEGER PRIMARY KEY, x NUMERIC(12,7));",
         "x > 0.000123", "x >= 0.000124", 0.000123, 0.000124),
        ("CREATE TABLE readings (id INTEGER PRIMARY KEY, x DOUBLE PRECISION);",
         "x > 0.000123", "x >= 0.00013", 0.000123, 0.00013),
        ("CREATE TABLE readings (id INTEGER PRIMARY KEY, x DOUBLE PRECISION);",
         "x > 1e17", "x >= 1.5e17", 1e17, 1.5e17),
    ],
    ids=["declared-scale", "tiny-double", "huge-double"],
)  # fmt: skip
def test_a_boundary_finer_than_the_old_fixed_step_is_crossed(
    ddl: str, reference: str, candidate: str, low: float, high: float
) -> None:
    report = _check(
        "postgres",
        ddl,
        f"SELECT id FROM readings WHERE {reference}",
        f"SELECT id FROM readings WHERE {candidate}",
    )
    _found(report, "row_count")
    assert any(low < float(row["x"]) < high for row in _rows(report, "readings"))


def _numeric(declared: str, *parameters: int) -> ColumnSchema:
    return ColumnSchema(
        cid=0,
        name="x",
        declared_type=declared,
        not_null=False,
        default_sql=None,
        primary_key_position=0,
        hidden=0,
        type_parameters=parameters,
    )


def test_numeric_steps_follow_the_declared_scale_then_the_literal() -> None:
    assert numeric_step(_numeric("DECIMAL", 12, 7), 0.000123) == pytest.approx(1e-7)
    assert numeric_step(_numeric("DECIMAL", 10, 2), 5) == pytest.approx(0.01)
    assert numeric_step(_numeric("DOUBLE"), 0.000123) == pytest.approx(1e-7)
    assert numeric_step(_numeric("DOUBLE"), 12345.678) == pytest.approx(1e-4)
    assert numeric_step(_numeric("DOUBLE"), 1e17) == 100
    assert numeric_step(_numeric("DOUBLE"), 42) is None  # the step of 1 stays
    assert neighbors("float", 0.000123, 1e-7) == [0.000123, 0.0001229, 0.0001231]
    assert neighbors("float", 1e17, 100) == [1e17, 1e17 - 100, 1e17 + 100]
    assert neighbors("float", 0.3, 0.1) == [0.3, 0.2, 0.4]  # decimal, not 0.19999999999999998
    assert neighbors("float", 0.5) == [0.5, 0.49, 0.51]  # without a step: the old default


# --- equivalent pairs stay clean -----------------------------------------------------------------


def test_equivalent_date_bounds_stay_clean_after_crossing_the_boundary() -> None:
    report = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d >= '2024-01-01'",
        "SELECT id FROM events WHERE d > '2023-12-31'",
    )
    assert report.divergence_status is CLEAN
    assert report.search.family_coverage["boundary"].executed > 0


def test_equivalent_having_bounds_stay_clean_after_crossing_the_threshold() -> None:
    report = _check(
        "postgres",
        ORDERS,
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 3",
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) > 2",
    )
    assert report.divergence_status is CLEAN
    assert report.search.family_coverage["cardinality_boundary"].executed > 0


def test_a_reordered_tie_without_a_limit_stays_clean_after_the_tie_family_runs() -> None:
    report = _check(
        "postgres",
        "CREATE TABLE debts (id INTEGER PRIMARY KEY, province TEXT, amount_owed NUMERIC(10,2));",
        "SELECT id, province, amount_owed FROM debts ORDER BY amount_owed",
        "SELECT id, province, amount_owed FROM debts ORDER BY amount_owed, province DESC",
    )
    assert report.divergence_status is CLEAN
    assert "ordering:debts.amount_owed:asc" in report.search.hints_used
    assert "ordering:debts.province:desc" in report.search.hints_used
    assert report.search.family_coverage["tie"].executed > 0


# --- coverage per family -------------------------------------------------------------------------


def test_coverage_counts_every_family_and_explains_the_ones_that_did_not_run() -> None:
    report = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d >= '2024-01-01'",
        "SELECT id FROM events WHERE d > '2024-01-01'",
    )
    search = report.search
    assert not AGENT_ONLY_FAMILIES & {*search.families_run, *search.families_skipped}
    assert not AGENT_ONLY_FAMILIES & set(search.family_coverage)
    assert set(search.family_coverage) == {*search.families_run, *search.families_skipped} - {
        "baseline"
    }
    for account in search.family_coverage.values():
        assert account.executed <= account.valid <= account.attempted <= account.proposals
    assert search.families_skipped["tie"] == "no hint"  # no ORDER BY
    assert search.families_skipped["cardinality_boundary"] == "no hint"  # no LIMIT, no HAVING
    assert search.families_skipped["dangling"] == "not applicable"  # no foreign key
    assert search.families_skipped["missing"] == "not reached"  # the first finding came first
    assert set(search.families_skipped.values()) <= {
        "not applicable",
        "no hint",
        "not reached",
        "error",
    }
    assert sum(a.executed for a in search.family_coverage.values()) == search.executed - (
        1 if "baseline" in search.families_run else 0
    )


def test_the_markdown_report_shows_coverage_without_agent_families() -> None:
    from isitright.packs.sql.reports import render_case

    report = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d >= '2024-01-01'",
        "SELECT id FROM events WHERE d > '2024-01-01'",
    )
    text = render_case(report)
    assert "### Search coverage by family" in text
    assert "| `boundary` |" in text and "| `tie` |" in text and "no hint" in text
    for family in AGENT_ONLY_FAMILIES:
        assert family not in text


def test_ordering_keys_resolve_to_columns_and_row_counts_are_not_values() -> None:
    from isitright.packs.sql.analysis import harvest_query_guidance, validate_read_only_query

    ordered = harvest_query_guidance(
        validate_read_only_query(
            "SELECT p.score AS s, name, RANK() OVER (ORDER BY p.id DESC) AS r "
            "FROM players AS p ORDER BY s DESC, 2, lower(name)"
        )
    )
    assert set(ordered.orderings) == {
        ("players", "score", "desc"),  # an output alias
        (None, "name", "asc"),  # a position
        ("players", "id", "desc"),  # a window ordering
    }  # lower(name) is an expression: no ordering of one field
    counted = harvest_query_guidance(
        validate_read_only_query(
            "SELECT customer_id FROM orders GROUP BY customer_id "
            "HAVING COUNT(*) >= 4 AND SUM(amount) > 10 LIMIT 3 OFFSET 2"
        )
    )
    assert set(counted.counts) == {("having", 4), ("limit", 3)}
    assert counted.literals == (10,)
