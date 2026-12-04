"""A world that was skipped (a timeout, a query error) is not a world that agreed.

A search in which no world could be evaluated, or in which most could not, is inconclusive, and a
search that skipped some says so beside its result. SQLite is the engine used here because it runs
a slow recursive query that the PostgreSQL subset refuses; the accounting is the audit's own and
the same for every engine.

Proposed fixture: pending owner review (constructed schema and queries)."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import check
from isitright.packs.sql.hosts import SqliteHost
from isitright.packs.sql.models import CheckConfig
from isitright.packs.sql.sqlite_sandbox import QueryExecutionError, QueryTimeoutError

DDL = "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER)"
FAST = "SELECT count(*) FROM t"
RECURSIVE = "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r WHERE x < 400000000) "
# runs for every world, far longer than the timeout below
SLOW = RECURSIVE + "SELECT count(*) + (SELECT count(*) FROM r) FROM t"
# runs long only on a world with two rows or more (SQLite evaluates a CASE branch only when chosen)
SLOW_ON_TWO_ROWS = (
    RECURSIVE + "SELECT count(*) + CASE WHEN count(*) >= 2 THEN (SELECT count(*) FROM r) "
    "ELSE 0 END FROM t"
)
CONFIG = CheckConfig(timeout_seconds=0.2, max_attempts=24)


def test_a_search_in_which_every_world_timed_out_is_inconclusive() -> None:
    report = check(engine="sqlite", ddl=DDL, reference_sql=FAST, candidate_sql=SLOW, config=CONFIG)
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.headline.startswith("No generated world could be evaluated")
    assert (
        "timed out" in report.headline and "not evidence that the queries agree" in report.headline
    )
    assert report.findings == []
    assert report.search is not None
    assert report.search.rejected.get("query_timeout", 0) > 0
    assert "query_error" not in report.search.rejected  # a timeout is counted as one
    assert [e["code"] for e in report.errors] == ["NO_EVALUATED_WORLD"]


def test_a_search_in_which_the_reference_errors_on_every_world_is_inconclusive() -> None:
    report = check(
        engine="sqlite",
        ddl=DDL,
        reference_sql=(
            "SELECT json_extract('x', '$.a') FROM t UNION ALL SELECT json_extract('x', '$.a')"
        ),
        candidate_sql=FAST,
        config=CONFIG,
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.headline.startswith("No generated world could be evaluated")
    assert "query error" in report.headline and "malformed JSON" in report.headline
    assert report.search is not None and report.search.rejected.get("query_error", 0) > 0


def test_worlds_that_time_out_are_named_beside_the_result() -> None:
    report = check(
        engine="sqlite",
        ddl=DDL,
        reference_sql=FAST,
        candidate_sql=SLOW_ON_TWO_ROWS,
        config=CONFIG,
    )
    assert report.search is not None
    timed_out = report.search.rejected.get("query_timeout", 0)
    assert timed_out > 0
    assert "timed out" in report.headline
    assert report.findings == []  # a timeout is never a candidate-errors finding


def test_a_query_that_is_fast_on_every_world_is_reported_as_before() -> None:
    report = check(engine="sqlite", ddl=DDL, reference_sql=FAST, candidate_sql=FAST, config=CONFIG)
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert "skipped" not in report.headline and report.errors == []


def test_the_rule_for_too_few_worlds() -> None:
    from isitright.packs.sql.audit import _Tally, worlds_too_few

    assert not worlds_too_few(_Tally(compared=5))  # nothing skipped: nothing to report
    assert not worlds_too_few(_Tally())  # nothing was run at all: another rule reports that
    assert worlds_too_few(_Tally(timed_out=1))  # one skipped, none evaluated
    assert worlds_too_few(_Tally(compared=2, errored=3))  # the skipped outnumber the evaluated
    assert not worlds_too_few(_Tally(compared=3, timed_out=3))  # as many evaluated as skipped
    assert not worlds_too_few(_Tally(compared=7, timed_out=2))


def test_the_headline_counts_what_was_evaluated_and_what_was_skipped() -> None:
    from isitright.packs.sql.audit import _Tally, _too_few_worlds

    none = _too_few_worlds(_Tally(timed_out=3, errored=1), ["boom"])
    assert none.startswith(
        "No generated world could be evaluated: 4 generated state(s) were skipped"
    )
    assert "3 timed out, 1 raised a query error" in none and "first error: boom" in none
    few = _too_few_worlds(_Tally(compared=1, timed_out=4), [])
    assert few.startswith(
        "Too few generated worlds could be evaluated (1 of 5): 4 generated state(s)"
    )
    assert "first error" not in few and "4 timed out" in few


def _skip_first_world(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    """Make the first generated world fail with ``error`` and run the others as usual."""
    original = SqliteHost.run_pair
    calls: list[int] = []

    def failing_first(self: SqliteHost, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SqliteHost, "run_pair", failing_first)


def test_a_search_that_skipped_one_world_and_evaluated_the_rest_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _skip_first_world(monkeypatch, QueryTimeoutError("query exceeded the 0.2-second budget"))
    report = check(engine="sqlite", ddl=DDL, reference_sql=FAST, candidate_sql=FAST, config=CONFIG)
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, report.headline
    assert report.headline.endswith("; 1 generated state(s) were skipped: 1 timed out")
    assert report.search is not None and report.search.rejected.get("query_timeout") == 1
    assert report.errors == []


def test_a_world_skipped_for_a_query_error_is_counted_apart_from_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _skip_first_world(monkeypatch, QueryExecutionError("no such column: x"))
    report = check(engine="sqlite", ddl=DDL, reference_sql=FAST, candidate_sql=FAST, config=CONFIG)
    assert report.headline.endswith("; 1 generated state(s) were skipped: 1 raised a query error")
    assert report.search is not None and report.search.rejected.get("query_error") == 1
