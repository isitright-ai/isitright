"""A candidate that errors on a valid world where the reference returns a result is a finding of
its own kind ("candidate errors") for the warehouse dialects, confirmed natively when a host runs.

The schema and queries are constructed."""

from __future__ import annotations

import importlib.util
import sqlite3
from typing import Any

import pytest

pytest.importorskip("duckdb")

from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import BigQueryHost, check
from isitright.packs.sql.comparison import compare_results
from isitright.packs.sql.hosts import PostgresHost, SqliteHost
from isitright.packs.sql.mapping import build_model
from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ComparisonPolicy,
    QueryResult,
    ResultColumn,
)
from isitright.packs.sql.postgres_ddl import Schema, parse_postgres_database_schema
from isitright.packs.sql.postgres_server import _postgres_server, is_postgres_data_error
from isitright.packs.sql.replaying import export_eval_cases, replay_report
from isitright.packs.sql.results import error_result, is_error_result
from isitright.packs.sql.sqlite_sandbox import (
    QueryDataError,
    QueryExecutionError,
    sqlite_query_error,
)
from isitright.packs.sql.sqlite_schema import introspect_schema
from isitright.packs.sql.state import DatabaseState, TableState

DDL = "CREATE TABLE t (id INT64, s STRING)"
SAFE = "SELECT id, SAFE_CAST(s AS INT64) AS n FROM t"
PLAIN = "SELECT id, CAST(s AS INT64) AS n FROM t"


def test_an_error_result_is_a_one_row_text_result_and_is_recognized() -> None:
    result = error_result("ConversionException: could not convert 'x'\n\nLINE 1: SELECT")
    assert is_error_result(result)
    assert result.rows[0][0].value == "ConversionException: could not convert 'x'"  # first line
    ordinary = QueryResult(
        columns=[ResultColumn(name="query_error")],
        rows=[[CanonicalValue(kind=CanonicalValueKind.TEXT, value="a text")]],
    )
    assert not is_error_result(ordinary)


def test_comparing_an_error_result_with_a_result_names_the_candidate() -> None:
    reference = QueryResult(
        columns=[ResultColumn(name="n")],
        rows=[[CanonicalValue(kind=CanonicalValueKind.INTEGER, value=1)]],
    )
    outcome = compare_results(reference, error_result("boom"), policy=ComparisonPolicy())
    assert not outcome.matches and outcome.difference == "candidate errors: boom"


def test_a_candidate_that_errors_where_the_reference_does_not_is_a_finding() -> None:
    report = check(reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL)
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert "candidate errors" in report.headline
    finding = report.findings[0]
    assert finding.divergence["kind"] == "candidate_errors"
    assert finding.divergence["difference"].startswith("candidate errors: ")
    assert is_error_result(QueryResult.model_validate(finding.divergence["candidate_result"]))
    assert finding.fidelity.found_on == "EMULATED"
    assert finding.divergence["reproduces"] is True
    # the replay and the exported eval case reproduce it
    assert replay_report(report)["reproduced"] is True
    assert export_eval_cases(report)[0].expectation["outputs_differ"] is True


def test_the_reference_erroring_or_both_erroring_is_still_not_a_finding() -> None:
    reversed_pair = check(reference_sql=PLAIN, candidate_sql=SAFE, dialect="bigquery", ddl=DDL)
    assert reversed_pair.findings == []
    both = check(reference_sql=PLAIN, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL)
    assert both.findings == []


def test_ordinary_divergences_do_not_carry_the_kind() -> None:
    report = check(
        reference_sql="SELECT id FROM t WHERE id > 1",
        candidate_sql="SELECT id FROM t WHERE id >= 1",
        dialect="bigquery",
        ddl=DDL,
    )
    assert report.findings and "kind" not in report.findings[0].divergence


class _BadRequest(Exception):
    """Shaped like google.api_core's ``BadRequest`` for a data error."""

    code = 400
    errors = ({"reason": "invalidQuery", "message": "Bad int64 value: x"},)


class _Job:
    def __init__(self, names: Any = (), rows: Any = (), error: bool = False) -> None:
        self.error = error
        self.total_bytes_processed = 0
        self.total_bytes_billed = 0
        self.job_id = "job"
        self.schema = [
            type("F", (), {"name": n, "field_type": "INTEGER", "mode": "NULLABLE"})() for n in names
        ]
        self._rows = list(rows)

    def result(self, timeout: Any = None, max_results: Any = None) -> list[Any]:
        if self.error:  # BigQuery raises a data-dependent error when the job's result is read
            raise _BadRequest()
        return self._rows


class _Client:
    def __init__(self, candidate_errors: bool) -> None:
        self.candidate_errors = candidate_errors

    def query(self, sql: str, job_config: dict[str, Any], location: Any = None) -> _Job:
        if job_config.get("dry_run"):
            return _Job()
        return _Job(
            ["id", "n"], [(10, None)], error=self.candidate_errors and "SAFE_CAST" not in sql
        )


def _confirmed(candidate_errors: bool) -> Any:
    host = BigQueryHost(
        client_factory=lambda: _Client(candidate_errors), config_factory=lambda **kw: kw
    )
    return check(reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, confirm=host)


def test_the_error_is_confirmed_when_the_candidate_errors_natively_too() -> None:
    finding = _confirmed(True).findings[0]
    assert finding.fidelity.verified_on == "NATIVE_INLINE"
    assert finding.fidelity.verification.status == "VERIFIED"
    assert finding.divergence["kind"] == "candidate_errors"
    native = finding.divergence["native_results"]
    assert native["candidate_result"]["rows"][0][0]["engine_type"] == "query_error"


def test_an_error_that_does_not_happen_natively_is_an_emulation_artifact() -> None:
    report = _confirmed(False)
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert report.findings == []
    assert report.extensions["sql"]["emulation_artifact_count"] == 1


def test_an_error_at_the_dry_run_is_not_a_confirmation() -> None:
    """BigQuery refuses a bad query at the dry run, whatever the data: that is a static error, so
    the finding stays unverified instead of being called a data-dependent error."""

    class Static(_Client):
        def query(self, sql: str, job_config: dict[str, Any], location: Any = None) -> _Job:
            if job_config.get("dry_run") and "SAFE_CAST" not in sql:
                raise RuntimeError("No matching signature")
            return super().query(sql, job_config, location)

    host = BigQueryHost(client_factory=lambda: Static(True), config_factory=lambda **kw: kw)
    report = check(
        reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, confirm=host
    )
    verification = report.findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED"
    assert "native run failed" in verification.note


# --- gold trusted ---------------------------------------------------------------------------------


def test_gold_trusted_is_recorded_and_an_untrusted_reference_is_said_beside_a_finding() -> None:
    plain = check(reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL)
    assert "gold_trusted" not in plain.inputs  # unknown: nothing is recorded
    untrusted = check(
        reference_sql=SAFE,
        candidate_sql=PLAIN,
        dialect="bigquery",
        ddl=DDL,
        gold_trusted=False,
        gold_trust_basis="does not reproduce the published result on the real data",
    )
    assert untrusted.inputs["gold_trusted"] == {
        "value": False,
        "basis": "does not reproduce the published result on the real data",
    }
    assert "marked untrusted" in untrusted.headline
    assert any("marked untrusted" in a for a in untrusted.assumptions)
    trusted = check(
        reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, gold_trusted=True
    )
    assert trusted.inputs["gold_trusted"]["value"] is True
    assert "untrusted" not in trusted.headline


def test_a_suite_case_carries_gold_trusted() -> None:
    from isitright.packs.sql import SuiteCase, check_suite

    report = check_suite(
        cases=[
            SuiteCase(
                case_id="a",
                reference_sql=SAFE,
                candidate_sql=PLAIN,
                gold_trusted=False,
                gold_trust_basis="stated in the suite",
            )
        ],
        dialect="bigquery",
        ddl=DDL,
    )
    assert report.cases[0].inputs["gold_trusted"]["value"] is False
    assert "gold_trusted" not in report.cases[0].extensions.get("metadata", {})


def test_a_finding_verified_only_on_the_unminimized_world_says_so() -> None:
    """Native confirmation runs on the minimized world first; when only the larger world found
    before minimizing differs natively, that world is the one shown (so the verification describes
    it) and the minimized one is attached as emulated and unverified (found in review of the
    Spider case bq284, where the emulation's ``count_if`` gave NULL on the minimized state)."""

    class OnlyTheSecondWorld(_Client):
        candidate_calls = 0

        def query(self, sql: str, job_config: dict[str, Any], location: Any = None) -> _Job:
            if job_config.get("dry_run"):
                return _Job()
            if "SAFE_CAST" in sql:
                return _Job(["id", "n"], [(10, None)])
            self.candidate_calls += 1
            return _Job(["id", "n"], [(10, None)], error=self.candidate_calls > 1)

    client = OnlyTheSecondWorld(True)
    host = BigQueryHost(client_factory=lambda: client, config_factory=lambda **kw: kw)
    report = check(
        reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, confirm=host
    )
    finding = report.findings[0]
    worlds = [c["world"] for c in finding.divergence["native_confirmation"]]
    assert worlds == ["minimized", "unminimized divergent"]
    assert finding.fidelity.verification.status == "VERIFIED"
    assert "the world shown" in finding.fidelity.verification.note
    assert "attached as emulated and unverified" in finding.fidelity.verification.note
    attached = finding.divergence["minimized_world"]
    assert attached["fidelity"] == "EMULATED" and attached["verified"] is False
    assert attached["native_result"] == "agree"
    assert finding.minimization["shown"] == "unminimized"


# --- SQLite and PostgreSQL (0.9): a data error of the candidate is a finding there too -----------

SQLITE_DDL = "CREATE TABLE doc (id INTEGER PRIMARY KEY, body TEXT)"
# json_extract raises "malformed JSON" on text that is not JSON; the reference guards it. The
# literal 'none' gives the generator a text value for body (a text column is otherwise NULL).
SQLITE_SAFE = (
    "SELECT id FROM doc WHERE body = 'none' "
    "OR CASE WHEN json_valid(body) THEN json_extract(body, '$.a') END = 1"
)
SQLITE_PLAIN = "SELECT id FROM doc WHERE json_extract(body, '$.a') = 1 OR body = 'none'"

PG_DDL = "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT NOT NULL)"
# A deliberately restricted pair, not a general integer conversion: the reference returns NULL
# for every text but '1' and '2', including valid integers such as '3' and '-1'. It is a
# candidate-error fixture (the candidate's CAST fails where the reference does not), not a claim
# that the two queries are otherwise equivalent.
PG_SAFE = "SELECT id, CASE WHEN s IN ('1', '2') THEN CAST(s AS INTEGER) END AS n FROM t"
PG_PLAIN = "SELECT id, CAST(s AS INTEGER) AS n FROM t"
HAS_POSTGRES = all(
    importlib.util.find_spec(name) is not None for name in ("embedded_postgres", "psycopg")
)


def test_sqlite_data_errors_are_told_apart_from_other_errors() -> None:
    assert isinstance(
        sqlite_query_error(sqlite3.OperationalError("malformed JSON")), QueryDataError
    )
    assert isinstance(
        sqlite_query_error(sqlite3.OperationalError("integer overflow")), QueryDataError
    )
    for static in ("no such column: x", 'near "SELEC": syntax error', "no such table: y"):
        error = sqlite_query_error(sqlite3.OperationalError(static))
        assert type(error) is QueryExecutionError and str(error) == static


def test_postgres_data_errors_are_classes_21_and_22_only() -> None:
    def error(sqlstate: str) -> Exception:
        failure = RuntimeError("x")
        failure.sqlstate = sqlstate  # type: ignore[attr-defined]
        return failure

    assert is_postgres_data_error(error("22P02"))  # invalid_text_representation
    assert is_postgres_data_error(error("22012"))  # division_by_zero
    assert is_postgres_data_error(error("21000"))  # cardinality_violation
    for other in ("42703", "42601", "57014", "08006", "23505"):  # column, syntax, timeout, ...
        assert not is_postgres_data_error(error(other))
    assert not is_postgres_data_error(RuntimeError("no sqlstate"))


def _sqlite_schema() -> Any:
    with sqlite3.connect(":memory:") as connection:
        connection.executescript(SQLITE_DDL)
        return build_model(introspect_schema(connection), "sqlite").db


@pytest.mark.parametrize(
    ("body", "reference_returns", "candidate"),
    [
        ('{"a":1}', True, "row"),
        ('{"a":2}', False, "no row"),
        ("none", True, "error"),
        (None, False, "no row"),
    ],
    ids=["a-is-1", "a-is-2", "not-json", "null"],
)
def test_the_sqlite_pair_on_predetermined_worlds(
    body: str | None, reference_returns: bool, candidate: str
) -> None:
    """The fixture behaves as intended on worlds written by hand, not only on generated ones."""
    world = DatabaseState((TableState("doc", ("id", "body"), ((1, body),)),))
    left, right = SqliteHost(_sqlite_schema()).run_pair(
        world, SQLITE_SAFE, SQLITE_PLAIN, timeout_seconds=5, max_result_rows=100
    )
    assert bool(left.rows) is reference_returns
    if candidate == "error":
        assert is_error_result(right)
        assert "malformed JSON" in str(right.rows[0][0].value)
    else:
        assert not is_error_result(right)
        assert bool(right.rows) is (candidate == "row")


def test_sqlite_interruption_a_lock_and_disk_failures_are_not_data_errors() -> None:
    for message in ("interrupted", "database is locked", "disk I/O error"):
        error = sqlite_query_error(sqlite3.OperationalError(message))
        assert type(error) is QueryExecutionError and str(error) == message


def test_sqlite_candidate_that_errors_on_a_valid_world_is_a_finding() -> None:
    report = check(
        engine="sqlite", ddl=SQLITE_DDL, reference_sql=SQLITE_SAFE, candidate_sql=SQLITE_PLAIN
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.headline
    finding = report.findings[0]
    assert finding.divergence["kind"] == "candidate_errors"
    assert finding.divergence["difference"] == "candidate errors: malformed JSON"
    assert finding.divergence["candidate_state"]["doc"][0]["body"] is not None
    assert finding.fidelity.found_on == "NATIVE_ISOLATED"
    assert report.headline.startswith("Generated counterexample (candidate errors)")
    assert replay_report(report)["reproduced"] is True
    assert export_eval_cases(report)[0].expectation["outputs_differ"] is True


def test_sqlite_reference_that_errors_skips_the_world_and_is_not_a_finding() -> None:
    report = check(
        engine="sqlite", ddl=SQLITE_DDL, reference_sql=SQLITE_PLAIN, candidate_sql=SQLITE_SAFE
    )
    assert report.findings == []
    assert report.search is not None and report.search.rejected.get("query_error", 0) > 0


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_postgres_candidate_errors_are_a_finding_and_reference_errors_skip_the_world() -> None:
    with _postgres_server() as server:
        found = check(
            engine="postgres",
            ddl=PG_DDL,
            reference_sql=PG_SAFE,
            candidate_sql=PG_PLAIN,
            _server=server,
        )
        assert found.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, found.headline
        divergence = found.findings[0].divergence
        assert divergence["kind"] == "candidate_errors"
        assert divergence["difference"].startswith("candidate errors: InvalidTextRepresentation")
        assert found.findings[0].fidelity.found_on == "NATIVE_ISOLATED"
        # before 0.9 a PostgreSQL query error stopped the whole audit with an ENGINE_ERROR; now the
        # world is skipped, and a search that could evaluate no world says so (it did not agree)
        reversed_pair = check(
            engine="postgres",
            ddl=PG_DDL,
            reference_sql=PG_PLAIN,
            candidate_sql=PG_SAFE,
            _server=server,
        )
        assert reversed_pair.findings == []
        assert reversed_pair.divergence_status is DivergenceStatus.INCONCLUSIVE
        assert reversed_pair.headline.startswith("No generated world could be evaluated")
        assert [e["code"] for e in reversed_pair.errors] == ["NO_EVALUATED_WORLD"]
        assert reversed_pair.search is not None
        assert reversed_pair.search.rejected.get("query_error", 0) > 0


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_an_emulated_candidate_error_is_verified_on_postgres() -> None:
    report = check(engine="duckdb", ddl=PG_DDL, reference_sql=PG_SAFE, candidate_sql=PG_PLAIN)
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND, report.headline
    finding = report.findings[0]
    assert finding.divergence["kind"] == "candidate_errors"
    assert finding.fidelity.found_on == "EMULATED"
    assert finding.fidelity.verified_on == "NATIVE_ISOLATED"
    assert finding.fidelity.verification is not None
    assert finding.fidelity.verification.status == "VERIFIED"


def _pg_world(*texts: str) -> DatabaseState:
    return DatabaseState(
        (TableState("t", ("id", "s"), tuple((i, text) for i, text in enumerate(texts, 1))),)
    )


def _pg_host(server: tuple[Any, str]) -> PostgresHost:
    return PostgresHost(Schema(parse_postgres_database_schema(PG_DDL)), server)


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_a_scalar_subquery_with_several_rows_is_a_cardinality_violation_and_a_data_error() -> None:
    """The audit's query subset has no subqueries, so this runs on the host: a real 21000."""
    with _postgres_server() as server, _pg_host(server) as host:
        one, two = _pg_world("1"), _pg_world("1", "2")
        reference = "SELECT max(id) AS m FROM t"
        candidate = "SELECT (SELECT id FROM t) AS m"
        left, right = host.run_pair(
            one, reference, candidate, timeout_seconds=5, max_result_rows=10
        )
        assert not is_error_result(right) and left.rows == right.rows
        left, right = host.run_pair(
            two, reference, candidate, timeout_seconds=5, max_result_rows=10
        )
        assert is_error_result(right)
        assert "CardinalityViolation" in str(right.rows[0][0].value)
        assert not is_error_result(left)


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_two_queries_that_both_error_on_a_world_skip_it() -> None:
    with _postgres_server() as server, _pg_host(server) as host:
        with pytest.raises(QueryDataError, match="InvalidTextRepresentation"):
            host.run_pair(_pg_world("x"), PG_PLAIN, PG_PLAIN, timeout_seconds=5, max_result_rows=10)
        report = check(
            engine="postgres",
            ddl=PG_DDL,
            reference_sql=PG_PLAIN,
            candidate_sql=PG_PLAIN,
            _server=server,
        )
    assert report.findings == []  # both erring is not a finding
    assert report.search is not None and report.search.rejected.get("query_error", 0) > 0
    assert report.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND


@pytest.mark.bundled_postgres
@pytest.mark.skipif(not HAS_POSTGRES, reason="optional PostgreSQL dependencies not installed")
def test_a_data_error_on_one_world_does_not_spoil_the_next_on_the_same_server() -> None:
    """The failed world's transaction is rolled back and its connection closed: the next world,
    on the same server and host, runs from a clean state."""
    with _postgres_server() as server, _pg_host(server) as host:
        left, right = host.run_pair(
            _pg_world("x"), PG_SAFE, PG_PLAIN, timeout_seconds=5, max_result_rows=10
        )
        assert is_error_result(right) and not is_error_result(left)
        with pytest.raises(QueryDataError):  # the reference errors: the world is skipped
            host.run_pair(_pg_world("x"), PG_PLAIN, PG_SAFE, timeout_seconds=5, max_result_rows=10)
        left, right = host.run_pair(
            _pg_world("1", "2"), PG_SAFE, PG_PLAIN, timeout_seconds=5, max_result_rows=10
        )
        assert left.rows == right.rows and len(left.rows) == 2
