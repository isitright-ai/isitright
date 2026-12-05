"""What counts as an evaluated world, and what happens when a world is rerun to confirm a finding.

A world is evaluated when both queries ran on it and their results were compared. A world whose
query timed out or raised an error, whose comparison could not decide, or that the host refused is
not, whatever the search engine counted as executed. And a timeout while the world of a finding is
rerun for confirmation is an unsuccessful confirmation, not an exception and not a counterexample.

The failures are injected by replacing ``SqliteHost.run_pair`` and the comparison with functions
that fail on chosen calls; no query here is slow.

Proposed fixture: pending owner review (constructed schema, queries and injected failures)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import audit as audit_module
from isitright.packs.sql import check
from isitright.packs.sql.errors import StateRejected
from isitright.packs.sql.hosts import SqliteHost
from isitright.packs.sql.models import CheckConfig
from isitright.packs.sql.sqlite_sandbox import QueryTimeoutError

DDL = "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER)"
SAME = "SELECT count(*) FROM t"
DIFFERENT = "SELECT count(*) + 1 FROM t"
# five columns and a grouped query give a dozen first-level worlds, enough to count
WIDE = "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER, s TEXT, d REAL, k INTEGER)"
GROUPED = "SELECT s, n FROM t WHERE n > 1 GROUP BY s, n"
CONFIG = CheckConfig(timeout_seconds=5, max_attempts=24)
TIMEOUT = QueryTimeoutError("query exceeded the 5-second budget")


def _inject(
    monkeypatch: pytest.MonkeyPatch, raises: Callable[[int], Exception | None]
) -> list[int]:
    """Replace ``run_pair``: call number ``n`` (from 1) raises ``raises(n)`` unless that is None."""
    original = SqliteHost.run_pair
    calls: list[int] = []

    def run_pair(self: SqliteHost, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        error = raises(len(calls))
        if error is not None:
            raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SqliteHost, "run_pair", run_pair)
    return calls


def _ambiguous_when(monkeypatch: pytest.MonkeyPatch, ambiguous: Callable[[int], bool]) -> None:
    """Comparison number ``n`` (from 1) cannot decide when ``ambiguous(n)``; the others are made."""
    original = audit_module.compare_results
    made: list[int] = []

    def compare(*args: Any, **kwargs: Any) -> Any:
        made.append(1)
        if ambiguous(len(made)):
            raise audit_module.ComparisonError("the row order is ambiguous")
        return original(*args, **kwargs)

    monkeypatch.setattr(audit_module, "compare_results", compare)


def test_ambiguous_comparisons_are_not_evaluated_worlds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two timeouts and every other world ambiguous: nothing was compared."""
    _inject(monkeypatch, lambda n: TIMEOUT if n <= 2 else None)
    _ambiguous_when(monkeypatch, lambda n: True)
    report = check(
        engine="sqlite", ddl=WIDE, reference_sql=GROUPED, candidate_sql=GROUPED, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.headline.startswith("No generated world could be evaluated"), report.headline
    assert "2 timed out" in report.headline and "ambiguous" in report.headline
    assert [e["code"] for e in report.errors] == ["NO_EVALUATED_WORLD"]
    assert report.findings == []
    assert report.search is not None
    assert report.search.rejected.get("comparison_ambiguous", 0) >= 8  # the reviewer's 2 + 8


def test_one_compared_world_among_many_ambiguous_ones_is_too_few(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ambiguous_when(monkeypatch, lambda n: n > 1)
    report = check(
        engine="sqlite", ddl=WIDE, reference_sql=GROUPED, candidate_sql=GROUPED, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.headline.startswith("Too few generated worlds could be evaluated (1 of "), (
        report.headline
    )
    assert [e["code"] for e in report.errors] == ["FEW_EVALUATED_WORLDS"]


def test_a_few_ambiguous_worlds_among_many_compared_ones_are_named_not_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ambiguous_when(monkeypatch, lambda n: n in (4, 5))
    report = check(
        engine="sqlite", ddl=WIDE, reference_sql=GROUPED, candidate_sql=GROUPED, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, report.headline
    assert "2 generated state(s) were skipped: 2 comparisons were ambiguous" in report.headline
    assert report.errors == []


def test_a_search_whose_admitted_worlds_were_all_refused_by_the_host_is_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admissible worlds exist; none could be executed. That is not 0 agreeing worlds."""
    _inject(monkeypatch, lambda n: StateRejected("UNIQUE constraint failed: t.id"))
    report = check(engine="sqlite", ddl=DDL, reference_sql=SAME, candidate_sql=SAME, config=CONFIG)
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.headline.startswith("No generated world could be evaluated"), report.headline
    assert "refused by the engine" in report.headline
    assert [e["code"] for e in report.errors] == ["NO_EVALUATED_WORLD"]
    assert report.search is not None and report.search.executed == 0


def test_a_few_refused_worlds_among_evaluated_ones_do_not_make_a_search_inconclusive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _inject(monkeypatch, lambda n: StateRejected("UNIQUE constraint failed") if n == 3 else None)
    report = check(engine="sqlite", ddl=DDL, reference_sql=SAME, candidate_sql=SAME, config=CONFIG)
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, report.headline
    assert report.errors == []


def test_the_counts_name_each_kind_of_world_that_was_not_evaluated() -> None:
    from isitright.packs.sql.audit import _Tally, _too_few_worlds, worlds_too_few

    tally = _Tally(compared=1, artifacts=2, timed_out=2, errored=1, ambiguous=3, refused=4)
    assert worlds_too_few(tally)  # 3 evaluated, 6 that established nothing
    headline = _too_few_worlds(tally, ["boom"])
    assert headline.startswith("Too few generated worlds could be evaluated (3 of 9): "), headline
    for part in (
        "2 timed out",
        "1 raised a query error",
        "3 comparisons were ambiguous",
        "6 generated state(s) were skipped",  # the denominator: 3 evaluated + 6 = 9
        "4 other admitted state(s) were refused by the engine",  # kept apart, not in the 6
        "2 divergence(s) seen only on DuckDB were excluded as emulation artifacts",
    ):
        assert part in headline, (part, headline)
    assert "10 generated state(s)" not in headline
    only_refused = _too_few_worlds(_Tally(refused=3), [])
    assert only_refused.startswith(
        "No generated world could be evaluated: 3 admitted state(s) were refused by the engine"
    ), only_refused
    assert "first error: boom" in headline and "not evidence that the queries agree" in headline
    assert not worlds_too_few(_Tally(compared=4, timed_out=2, ambiguous=2))
    assert worlds_too_few(_Tally(compared=4, timed_out=2, ambiguous=3))
    assert worlds_too_few(_Tally(refused=1))  # admitted worlds, none could be executed
    assert not worlds_too_few(_Tally())  # nothing at all: another rule reports that
    assert not worlds_too_few(_Tally(compared=5, refused=40))  # refused worlds are not a majority


def test_an_emulation_artifact_is_an_evaluated_world_kept_apart() -> None:
    """The native engine compared the queries on that world and found them equal: not a world on
    which nothing was established, so a search made only of artifacts is not inconclusive."""
    from isitright.packs.sql.audit import _Tally, worlds_too_few

    assert not worlds_too_few(_Tally(artifacts=5))
    assert not worlds_too_few(_Tally(compared=1, artifacts=2, ambiguous=3))  # 3 and 3
    assert worlds_too_few(_Tally(compared=1, artifacts=2, ambiguous=4))


# --- a timeout while the world of a finding is rerun ------------------------------------------


def test_a_timeout_when_the_found_disagreement_is_rerun_is_not_a_finding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first world disagrees; every rerun of it times out."""
    _inject(monkeypatch, lambda n: None if n == 1 else TIMEOUT)
    report = check(
        engine="sqlite", ddl=DDL, reference_sql=SAME, candidate_sql=DIFFERENT, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.findings == []
    assert "timed out" in report.headline and "rerun" in report.headline, report.headline
    assert [e["code"] for e in report.errors] == ["NOT_REPRODUCED"]
    assert report.errors[0]["phase"] == "confirmation"


def test_a_timeout_on_the_minimized_world_falls_back_to_the_world_that_was_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the rerun of the world that minimization produced times out; the world the
    disagreement was found on reproduces it, so that world is the finding."""
    after_minimizing: list[int] = []
    original = audit_module.minimize_world
    calls = _inject(
        monkeypatch,
        lambda n: TIMEOUT if after_minimizing and n == after_minimizing[0] + 1 else None,
    )

    def minimize(*args: Any, **kwargs: Any) -> Any:
        minimized = original(*args, **kwargs)
        after_minimizing.append(len(calls))
        return minimized

    monkeypatch.setattr(audit_module, "minimize_world", minimize)
    report = check(
        engine="sqlite", ddl=DDL, reference_sql=SAME, candidate_sql=DIFFERENT, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.headline
    minimization = report.findings[0].minimization
    assert minimization["shown"] == "unminimized"
    assert "timed out" in minimization["reason"], minimization


def test_a_timeout_on_the_world_that_was_found_when_the_minimized_one_did_not_reproduce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The minimized world does not reproduce, and the fallback to the original times out."""
    after_minimizing: list[int] = []
    original = audit_module.minimize_world
    calls = _inject(
        monkeypatch,
        lambda n: TIMEOUT if after_minimizing and n > after_minimizing[0] else None,
    )

    def minimize(*args: Any, **kwargs: Any) -> Any:
        minimized = original(*args, **kwargs)
        after_minimizing.append(len(calls))
        return minimized

    monkeypatch.setattr(audit_module, "minimize_world", minimize)
    report = check(
        engine="sqlite", ddl=DDL, reference_sql=SAME, candidate_sql=DIFFERENT, config=CONFIG
    )
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE, report.headline
    assert report.findings == []
    assert [e["code"] for e in report.errors] == ["NOT_REPRODUCED"]
