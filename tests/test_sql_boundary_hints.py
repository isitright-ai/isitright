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


@pytest.mark.bundled_postgres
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
    assert "ordering:players.score:desc" in report.search.hints_used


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
    assert f"threshold:orders:having={threshold}:by=customer_id" in report.search.hints_used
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
    assert report.search.family_coverage["tie"].errors == 0  # the sort of mixed values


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
    # the first finding may come before `missing` gets a world
    assert "missing" in search.families_run or search.families_skipped["missing"] == "not reached"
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


# --- review round 1 ---------------------------------------------------------------------------


def test_a_search_that_stops_on_the_base_world_reached_none_of_its_families() -> None:
    from isitright.core.families import default_mutators
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.stochastic import Budget
    from tests.test_core import hints, spec, world

    result = search(
        spec(),
        world(),
        hints(),
        default_mutators(),
        lambda *_: Evaluation(Verdict.DISAGREE),
        budget=Budget(attempts=50),
        include_base=True,
    )
    assert result.attempts == 1 and result.findings  # the base world itself disagreed
    assert all(
        a.proposals == a.attempted == a.executed == 0 for a in result.family_coverage.values()
    )
    assert result.families_skipped["tie"] == "not reached"  # its ordering hint exists
    assert result.families_skipped["response_edit"] == "no hint"  # no trace: known regardless
    assert "not applicable" not in result.families_skipped.values()


@pytest.mark.parametrize(
    "clause",
    [
        "ORDER BY id LIMIT 1000000",
        "HAVING COUNT(*) >= 1000000",
        "ORDER BY id LIMIT 1000000000000",
        "HAVING COUNT(*) >= 1000000000000",
    ],
)
def test_a_threshold_beyond_the_generation_limit_is_named_and_not_built(clause: str) -> None:
    import time

    from isitright.packs.sql.models import CheckConfig

    query = (
        f"SELECT customer_id FROM orders GROUP BY customer_id {clause}"
        if clause.startswith("HAVING")
        else f"SELECT id FROM orders {clause}"
    )
    start = time.perf_counter()
    report = _check("postgres", ORDERS, query, query, config=CheckConfig(max_attempts=20))
    assert time.perf_counter() - start < 60
    assert report.divergence_status is CLEAN
    count = int(clause.rsplit(" ", 1)[1])
    assert any(
        f"needs {count - 1} more entities, over the generation limit of 500" in note
        for note in report.search.notes
    ), report.search.notes


def test_building_worlds_stops_when_the_time_budget_is_spent() -> None:
    import time
    from collections.abc import Iterator

    from isitright.core.families import default_mutators
    from isitright.core.hints import Hints
    from isitright.core.mutations import Mutation, World
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.spec import WorldSpec
    from isitright.core.stochastic import Budget
    from tests.test_core import hints, spec, world

    class Slow:
        family, target, consumes = "slow", "state", frozenset[str]()

        def __init__(self) -> None:
            self.made = 0

        def propose(self, spec: WorldSpec, world: World, hints: Hints) -> Iterator[Mutation]:
            for mutation in default_mutators()[3].propose(spec, world, hints):  # duplicate
                for _ in range(200):
                    time.sleep(0.01)
                    self.made += 1
                    yield mutation.model_copy(update={"family": self.family})

    slow = Slow()
    search(
        spec(),
        world(),
        hints(),
        [slow],
        lambda *_: Evaluation(Verdict.AGREE),
        budget=Budget(seconds=0.5),
    )
    assert 0 < slow.made < 100  # unbounded, it builds 200 for every entity it copies


def test_a_having_threshold_on_an_ordered_group_column_grows_one_group() -> None:
    ddl = "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL);"
    report = _check(
        "postgres",
        ddl,
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 5 "
        "ORDER BY customer_id",
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) > 5 "
        "ORDER BY customer_id",
    )
    _found(report, "row_count")
    groups: dict[Any, int] = {}
    for row in _rows(report, "orders"):
        groups[row["customer_id"]] = groups.get(row["customer_id"], 0) + 1
    assert 5 in groups.values()


def test_a_having_threshold_grows_one_of_several_seeded_groups(tmp_path: Any) -> None:
    import sqlite3

    path = tmp_path / "orders.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL)")
    connection.executemany("INSERT INTO orders VALUES (?, ?)", [(1, 10), (2, 20), (3, 30)])
    connection.commit()
    connection.close()
    report = check(
        database=path,
        reference_sql="SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 5",
        candidate_sql="SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) > 5",
    )
    _found(report, "row_count")
    groups: dict[Any, int] = {}
    for row in _rows(report, "orders"):
        groups[row["customer_id"]] = groups.get(row["customer_id"], 0) + 1
    assert 5 in groups.values()


@pytest.mark.parametrize(
    ("reference", "candidate", "witness"),
    [
        ("x > 1000000000000", "x >= 1000000000000.0000002", "1000000000000.0000001"),
        # as a float this literal is 1000000000000.0: only its written digits reach the witness
        ("x >= 1000000000000.0000003", "x > 1000000000000.0000003", "1000000000000.0000003"),
    ],
    ids=["whole-number-literal", "decimal-literal"],
)
def test_a_declared_decimal_keeps_every_digit_at_a_large_magnitude(
    reference: str, candidate: str, witness: str
) -> None:
    from decimal import Decimal

    report = _check(
        "postgres",
        "CREATE TABLE t (id INTEGER PRIMARY KEY, x NUMERIC(20,7));",
        f"SELECT id FROM t WHERE {reference}",
        f"SELECT id FROM t WHERE {candidate}",
    )
    _found(report, "row_count")
    assert any(Decimal(str(row["x"])) == Decimal(witness) for row in _rows(report, "t"))
    assert neighbors("decimal", "1000000000000.0000001", 1e-7) == [
        "1000000000000.0000001",
        "1000000000000.0000000",
        "1000000000000.0000002",
    ]


def test_date_endpoints_keep_the_literal_and_the_neighbor_that_exists() -> None:
    assert neighbors("date", "9999-12-31") == ["9999-12-31", "9999-12-30"]
    assert neighbors("date", "0001-01-01") == ["0001-01-01", "0001-01-02"]
    assert neighbors("datetime", "9999-12-31 23:59:59") == [
        "9999-12-31 23:59:59",
        "9999-12-31 23:59:58",
    ]


def test_an_endpoint_date_costs_no_other_boundary() -> None:
    report = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d >= '2024-01-01' AND d < '9999-12-31'",
        "SELECT id FROM events WHERE d > '2024-01-01' AND d < '9999-12-31'",
    )
    _found(report, "row_count")
    assert any(row["d"] == "2024-01-01" for row in _rows(report, "events"))
    sentinel = _check(
        "postgres",
        EVENTS,
        "SELECT id FROM events WHERE d < '9999-12-31'",
        "SELECT id FROM events WHERE d <= '9999-12-31'",
    )
    _found(sentinel, "row_count")
    assert any(row["d"] == "9999-12-31" for row in _rows(sentinel, "events"))


def test_ordering_keys_resolve_in_their_own_scope() -> None:
    from isitright.packs.sql.analysis import harvest_query_guidance, validate_read_only_query

    nested = harvest_query_guidance(
        validate_read_only_query(
            "SELECT t.id FROM (SELECT t.v AS id FROM a AS t ORDER BY t.v) AS s "
            "JOIN b AS t ON s.id = t.id ORDER BY t.id"
        )
    )
    assert set(nested.orderings) == {("a", "v", "asc"), ("b", "id", "asc")}
    window = harvest_query_guidance(
        validate_read_only_query("SELECT name, RANK() OVER (ORDER BY 1) AS r FROM players")
    )
    assert window.orderings == ()  # a constant orders nothing; it is not the first output


def _added(mutation: Any) -> int:
    from isitright.core.mutations import AddEntity

    return sum(isinstance(edit, AddEntity) for edit in mutation.edits)


def test_no_cardinality_world_adds_more_than_the_limit_with_dependents_counted() -> None:
    from isitright.core.families.state import MAX_CARDINALITY_ROWS, CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from tests.test_core import spec, world

    orders = len(world().state.entities("orders"))
    seen_built, seen_refused = False, False
    for extra in range(150, 520, 7):  # orders bring their payments with them
        family = CardinalityBoundary()
        threshold = Hint(
            kind="threshold", name="t", args={"collection": "orders", "count": orders + extra}
        )
        made = list(family.propose(spec(), world(), Hints([threshold])))
        assert all(_added(m) <= MAX_CARDINALITY_ROWS for m in made), [_added(m) for m in made]
        seen_built = seen_built or bool(made)
        if len(made) < 2:  # a target was refused: it is named, once
            seen_refused = True
            assert len(family.limits_hit) == 1
            assert "over the generation limit of 500" in family.limits_hit[0]
    assert seen_built and seen_refused


def test_a_single_cluster_over_the_limit_is_not_copied() -> None:
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from isitright.core.mutations import AddEntity, World, apply_edits
    from tests.test_core import spec, world

    state = world().state
    payment = dict(state.entities("payments")[0])
    payment["order_id"] = "o1"
    extra = [
        AddEntity(collection="payments", entity={**payment, "id": f"x{i}"}) for i in range(600)
    ]
    big = World(apply_edits(state, extra))
    family = CardinalityBoundary()
    threshold = Hint(
        kind="threshold", name="t", args={"collection": "orders", "count": 2, "where": "id == 'o1'"}
    )
    assert list(family.propose(spec(), big, Hints([threshold]))) == []
    assert len(family.limits_hit) == 1
    assert "needs 602 more entities" in family.limits_hit[0]  # the order, 601 payments


# --- review round 2 ---------------------------------------------------------------------------


def test_two_decimal_literals_that_are_one_float_stay_two() -> None:
    from decimal import Decimal

    report = _check(
        "postgres",
        "CREATE TABLE t (id INTEGER PRIMARY KEY, x NUMERIC(20,7));",
        "SELECT id FROM t WHERE x <> 1000000000000.0000003 AND x >= 1000000000000.0000008",
        "SELECT id FROM t WHERE x <> 1000000000000.0000003 AND x > 1000000000000.0000008",
    )
    _found(report, "row_count")  # only at the second literal
    assert any(
        Decimal(str(row["x"])) == Decimal("1000000000000.0000008") for row in _rows(report, "t")
    )
    names = [n for n in report.search.hints_used if n.startswith("literal:t.x=")]
    assert "literal:t.x='1000000000000.0000003'" in names
    assert "literal:t.x='1000000000000.0000008'" in names


def test_a_decimal_38_7_keeps_every_digit() -> None:
    from decimal import Decimal

    text = "1234567890123456789012345678901.0000003"
    assert neighbors("decimal", text, 1e-7) == [
        text,
        "1234567890123456789012345678901.0000002",
        "1234567890123456789012345678901.0000004",
    ]
    report = _check(
        "postgres",
        "CREATE TABLE t (id INTEGER PRIMARY KEY, x NUMERIC(38,7));",
        f"SELECT id FROM t WHERE x >= {text}",
        f"SELECT id FROM t WHERE x > {text}",
    )
    _found(report, "row_count")
    assert any(Decimal(str(row["x"])) == Decimal(text) for row in _rows(report, "t"))


def _hint_names(ddl: str, reference: str, candidate: str) -> list[str]:
    from isitright.packs.sql.models import CheckConfig

    report = _check("postgres", ddl, reference, candidate, config=CheckConfig(max_attempts=20))
    return report.search.hints_used


GROUPED = (
    "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, "
    "region_id INTEGER NOT NULL);"
)


def test_each_having_threshold_keeps_its_own_query_grouping() -> None:
    names = _hint_names(
        GROUPED,
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 5",
        "SELECT region_id FROM orders GROUP BY region_id HAVING COUNT(*) >= 3",
    )
    thresholds = sorted(n for n in names if n.startswith("threshold:"))
    assert thresholds == [
        "threshold:orders:having=3:by=region_id",
        "threshold:orders:having=5:by=customer_id",
    ]
    same_count = _hint_names(
        GROUPED,
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 4",
        "SELECT region_id FROM orders GROUP BY region_id HAVING COUNT(*) >= 4",
    )
    assert sorted(n for n in same_count if n.startswith("threshold:")) == [
        "threshold:orders:having=4:by=customer_id",
        "threshold:orders:having=4:by=region_id",
    ]


def test_nested_having_thresholds_keep_their_own_level_grouping() -> None:
    query = (
        "SELECT region_id FROM (SELECT customer_id, region_id FROM orders "
        "GROUP BY customer_id, region_id HAVING COUNT(*) >= 2) AS s "
        "GROUP BY region_id HAVING COUNT(*) >= 3"
    )
    names = _hint_names(GROUPED, query, query)
    assert sorted(n for n in names if n.startswith("threshold:")) == [
        "threshold:orders:having=2:by=customer_id,region_id",
        "threshold:orders:having=3:by=region_id",
    ]


def test_scoped_columns_reach_the_harvested_hints() -> None:
    from isitright.packs.sql.models import CheckConfig

    query = (
        "SELECT t.id FROM (SELECT t.v AS id FROM a AS t WHERE t.v > 7 ORDER BY t.v) AS s "
        "JOIN b AS t ON s.id = t.id WHERE t.w > 9 ORDER BY t.id"
    )
    report = check(
        ddl="CREATE TABLE a (id INTEGER PRIMARY KEY, v INTEGER); "
        "CREATE TABLE b (id INTEGER PRIMARY KEY, w INTEGER);",
        reference_sql=query,
        candidate_sql=query,
        config=CheckConfig(max_attempts=20),
    )
    names = set(report.search.hints_used)
    assert {"ordering:a.v:asc", "ordering:b.id:asc", "column:a.v", "column:b.id"} <= names
    assert {"literal:a.v=7", "literal:b.w=9"} <= names  # each literal bound in its own scope
    assert "literal:a.v=9" not in names and "literal:b.w=7" not in names
    assert "column:a.id" not in names


def test_cardinality_building_stops_at_the_deadline_before_its_first_world() -> None:
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from isitright.core.mutations import stop_generation_when
    from tests.test_core import spec, world

    asked = 0

    def spent() -> bool:
        nonlocal asked
        asked += 1
        return asked > 5  # the deadline passes after five copies

    threshold = Hint(kind="threshold", name="t", args={"collection": "orders", "count": 200})
    with stop_generation_when(spent):
        made = list(CardinalityBoundary().propose(spec(), world(), Hints([threshold])))
    assert made == [] and asked == 6  # no world, and no copy after the deadline


def test_proposals_collected_before_the_deadline_are_not_applied_after_it() -> None:
    from collections.abc import Iterator

    from isitright.core.families import default_mutators
    from isitright.core.hints import Hints
    from isitright.core.mutations import Mutation, World
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.spec import WorldSpec
    from isitright.core.stochastic import Budget
    from tests.test_core import hints, spec, world

    class Closing(Budget):
        open = True

        def can_attempt(self) -> bool:
            return self.open and super().can_attempt()

    budget = Closing(attempts=1000)

    class Burst:
        family, target, consumes = "burst", "state", frozenset[str]()

        def propose(self, spec: WorldSpec, world: World, hints: Hints) -> Iterator[Mutation]:
            for mutation in default_mutators()[3].propose(spec, world, hints):  # duplicate
                yield mutation.model_copy(update={"family": self.family})
            budget.open = False  # the deadline passes once everything is built

    result = search(
        spec(), world(), hints(), [Burst()], lambda *_: Evaluation(Verdict.AGREE), budget=budget
    )
    assert result.family_coverage["burst"].proposals == 0
    # the family built its worlds; the budget ended before they could be applied
    assert result.families_skipped["burst"] == "not reached"


def test_the_search_stops_a_large_cardinality_world_when_its_budget_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from isitright.core.families import state as families
    from isitright.core.hints import Hint, Hints
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.stochastic import Budget
    from tests.test_core import spec, world

    copies = 0
    clone = families.clone_cluster

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal copies
        copies += 1
        return clone(*args, **kwargs)

    monkeypatch.setattr(families, "clone_cluster", counted)

    class Closing(Budget):
        checks = 0

        def can_attempt(self) -> bool:  # the deadline passes during the first world's building
            self.checks += 1
            return self.checks <= 10 and super().can_attempt()

    # 150 orders with their payments stay under the 500-entity limit, so building starts
    threshold = Hint(kind="threshold", name="t", args={"collection": "orders", "count": 150})
    search(
        spec(),
        world(),
        Hints([threshold]),
        [families.CardinalityBoundary()],
        lambda *_: Evaluation(Verdict.AGREE),
        budget=Closing(attempts=1000),
    )
    assert 0 < copies < 20  # without the signal it makes about 150 copies before yielding


# --- review round 3 ---------------------------------------------------------------------------


def test_a_huge_count_is_refused_at_once_with_its_exact_total() -> None:
    import time

    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from tests.test_core import spec, world

    state = world().state
    members = len(state.entities("orders"))
    sizes = [
        len(spec().schema.cluster(state, ("orders", o["id"]))) for o in state.entities("orders")
    ]
    count = 10**12 + 1
    needed = count - members
    cycles, remainder = divmod(needed, members)
    assert remainder != 0 and cycles > 10**9  # a partial cycle, after a billion complete ones
    total = cycles * sum(sizes) + sum(sizes[:remainder])  # by the formula, not by a loop
    family = CardinalityBoundary()
    hint = Hint(kind="threshold", name="t", args={"collection": "orders", "count": count})
    start = time.perf_counter()
    made = list(family.propose(spec(), world(), Hints([hint])))
    assert time.perf_counter() - start < 1.0  # a loop over the request would not finish
    assert made == [] and len(family.limits_hit) == 1
    assert f"needs {total} more entities" in family.limits_hit[0]


def test_cluster_sizes_are_not_measured_when_no_target_needs_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from isitright.core.entities import EntitySchema
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from tests.test_core import spec, world

    calls = 0
    measure = EntitySchema.cluster

    def counted(self: EntitySchema, *args: Any) -> Any:
        nonlocal calls
        calls += 1
        return measure(self, *args)

    monkeypatch.setattr(EntitySchema, "cluster", counted)
    rows = len(world().state.entities("orders"))
    hint = Hint(kind="threshold", name="t", args={"collection": "orders", "count": rows - 1})
    assert list(CardinalityBoundary().propose(spec(), world(), Hints([hint]))) == []
    assert calls == 0
    # only the sources a small target copies are measured: one copy is needed, so one source is
    # measured, and the copy itself asks for its cluster once more
    assert rows >= 2
    hint = Hint(kind="threshold", name="t", args={"collection": "orders", "count": rows})
    list(CardinalityBoundary().propose(spec(), world(), Hints([hint])))  # one more than it has
    assert calls == 1 + 1  # measuring every source (the old way) would make it rows + 1


def test_measuring_cluster_sizes_stops_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from isitright.core.entities import EntitySchema
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from isitright.core.mutations import stop_generation_when
    from tests.test_core import spec, world

    calls = 0
    measure = EntitySchema.cluster

    def counted(self: EntitySchema, *args: Any) -> Any:
        nonlocal calls
        calls += 1
        return measure(self, *args)

    monkeypatch.setattr(EntitySchema, "cluster", counted)
    asked = 0

    def spent() -> bool:
        nonlocal asked
        asked += 1
        return asked > 1  # the deadline passes after the first source is measured

    hint = Hint(kind="threshold", name="t", args={"collection": "orders", "count": 10**12})
    with stop_generation_when(spent):
        made = list(CardinalityBoundary().propose(spec(), world(), Hints([hint])))
    assert made == [] and calls == 1


def test_the_same_number_written_as_an_integer_and_a_decimal_binds_to_its_own_column() -> None:
    from isitright.packs.sql.analysis import harvest_query_guidance, validate_read_only_query

    for where in ("a >= 1 AND b >= 1.0", "b >= 1.0 AND a >= 1"):
        guidance = harvest_query_guidance(
            validate_read_only_query(f"SELECT id FROM t WHERE {where}")
        )
        assert {type(v).__name__ for v in guidance.literals} == {"int", "Decimal"}
        assert {(c, type(v).__name__) for _, c, v in guidance.bound_literals} == {
            ("a", "int"),
            ("b", "Decimal"),
        }
    ddl = "CREATE TABLE t (id INTEGER PRIMARY KEY, a INTEGER, b NUMERIC(10,2));"
    for where in ("a >= 1 AND b >= 1.0", "b >= 1.0 AND a >= 1"):
        names = _hint_names(
            ddl, f"SELECT id FROM t WHERE {where}", f"SELECT id FROM t WHERE {where}"
        )
        assert "literal:t.a=1" in names and "literal:t.b='1.0'" in names
        assert "literal:t.b=1" not in names and "literal:t.a='1.0'" not in names


def test_a_having_in_a_subquery_of_the_outer_having_keeps_its_own_threshold() -> None:
    query = (
        "SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 5 "
        "AND EXISTS (SELECT region_id FROM orders GROUP BY region_id HAVING COUNT(*) >= 3)"
    )
    names = _hint_names(GROUPED, query, query)
    assert sorted(n for n in names if n.startswith("threshold:")) == [
        "threshold:orders:having=3:by=region_id",
        "threshold:orders:having=5:by=customer_id",
    ]


def test_a_count_in_a_where_subquery_is_not_a_having_threshold() -> None:
    from isitright.packs.sql.analysis import harvest_query_guidance, validate_read_only_query

    guidance = harvest_query_guidance(
        validate_read_only_query(
            "SELECT customer_id FROM orders WHERE id IN "
            "(SELECT order_id FROM lines GROUP BY order_id HAVING COUNT(*) >= 4) "
            "GROUP BY customer_id HAVING COUNT(*) >= 2"
        )
    )
    assert sorted(guidance.having) == [(2, ((None, "customer_id"),)), (4, ((None, "order_id"),))]
    assert sorted(guidance.counts) == [("having", 2), ("having", 4)]


def test_the_limit_notes_of_one_search_do_not_reach_the_next() -> None:
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.stochastic import Budget
    from tests.test_core import spec, world

    family = CardinalityBoundary()
    big = Hint(kind="threshold", name="big", args={"collection": "orders", "count": 100000})
    small = Hint(kind="threshold", name="small", args={"collection": "orders", "count": 4})
    agree = lambda *_: Evaluation(Verdict.AGREE)  # noqa: E731
    first = search(spec(), world(), Hints([big]), [family], agree, budget=Budget(attempts=20))
    assert any("'big'" in n for n in first.notes)
    second = search(spec(), world(), Hints([small]), [family], agree, budget=Budget(attempts=20))
    assert not any("generation limit" in n for n in second.notes), second.notes
    assert family.limits_hit == []


def test_a_family_whose_building_the_budget_cut_is_not_reached() -> None:
    from isitright.core.families import state as families
    from isitright.core.hints import Hint, Hints
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.stochastic import Budget
    from tests.test_core import spec, world

    class Closing(Budget):
        checks = 0

        def can_attempt(self) -> bool:
            self.checks += 1
            return self.checks <= 4 and super().can_attempt()

    threshold = Hint(kind="threshold", name="t", args={"collection": "orders", "count": 150})
    result = search(
        spec(),
        world(),
        Hints([threshold]),
        [families.CardinalityBoundary()],
        lambda *_: Evaluation(Verdict.AGREE),
        budget=Closing(attempts=1000),
    )
    assert result.family_coverage["cardinality_boundary"].proposals == 0
    assert result.families_skipped["cardinality_boundary"] == "not reached"


# --- review round 4 ---------------------------------------------------------------------------


def test_a_budget_that_closes_at_any_point_never_makes_a_family_not_applicable() -> None:
    from collections.abc import Iterator

    from isitright.core.families import default_mutators
    from isitright.core.hints import Hints
    from isitright.core.mutations import Mutation, World
    from isitright.core.search import Evaluation, Verdict, search
    from isitright.core.spec import WorldSpec
    from isitright.core.stochastic import Budget
    from tests.test_core import hints, spec, world

    class Burst:
        family, target, consumes = "burst", "state", frozenset[str]()

        def propose(self, spec: WorldSpec, world: World, hints: Hints) -> Iterator[Mutation]:
            for mutation in default_mutators()[3].propose(spec, world, hints):  # duplicate
                yield mutation.model_copy(update={"family": self.family})
                return  # one world is enough

    class Closing(Budget):
        allowed = 0
        calls = 0

        def can_attempt(self) -> bool:  # the budget closes after `allowed` questions
            self.calls += 1
            return self.calls <= self.allowed and super().can_attempt()

    reasons: dict[int, str | None] = {}
    for allowed in range(13):  # whichever question is the one that finds the budget closed
        budget = Closing(attempts=1000)
        budget.allowed = allowed
        result = search(
            spec(), world(), hints(), [Burst()], lambda *_: Evaluation(Verdict.AGREE), budget=budget
        )
        reasons[allowed] = result.families_skipped.get("burst")
    assert "not applicable" not in reasons.values(), reasons
    # the budget closes before the family is asked, while it builds, and between building and the
    # first application: all three are `not reached`; later the world runs and nothing is skipped
    assert {reasons[0], reasons[1], reasons[2], reasons[3]} == {"not reached"}, reasons
    assert reasons[12] is None, reasons


def _two_orders_with(first: int, second: int) -> Any:
    """Two orders whose clusters have 1 + first and 1 + second entities (their payments)."""
    from isitright.core.world import State
    from tests.test_core import base_state

    base = base_state()
    orders = tuple(o for o in base.entities("orders") if o["id"] in {"o1", "o2"})
    payments = tuple(
        {"id": f"p{o}-{i}", "order_id": o, "method_id": "m1", "amount": 1.0}
        for o, count in (("o1", first), ("o2", second))
        for i in range(count)
    )
    return State(
        {"customers": tuple(base.entities("customers")), "orders": orders, "payments": payments},
        {"customers": "id", "orders": "id", "payments": "id"},
        {"now": "2024-06-01T12:00:00Z", "page_size": 10},
    )


@pytest.mark.parametrize(
    ("count", "total"),
    [(202, 800), (203, 803), (204, 808), (205, 811)],
    ids=["no-remainder", "remainder-3", "no-remainder-101-cycles", "remainder-3-101-cycles"],
)
def test_the_total_of_unequal_clusters_is_read_off_cycles_and_the_first_remainder(
    count: int, total: int
) -> None:
    from isitright.core.families.state import CardinalityBoundary
    from isitright.core.hints import Hint, Hints
    from isitright.core.mutations import World
    from tests.test_core import spec

    state = _two_orders_with(2, 4)
    sizes = [len(spec().schema.cluster(state, ("orders", o))) for o in ("o1", "o2")]
    assert sizes == [3, 5]  # by hand: the order and 2, and the order and 4 payments
    family = CardinalityBoundary()
    hint = Hint(kind="threshold", name="t", args={"collection": "orders", "count": count})
    assert list(family.propose(spec(), World(state), Hints([hint]))) == []
    # 8 entities per complete cycle; the remainder is the first source (3), never the last (5)
    assert len(family.limits_hit) == 1
    assert f"needs {total} more entities" in family.limits_hit[0], family.limits_hit
