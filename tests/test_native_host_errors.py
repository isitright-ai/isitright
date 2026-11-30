"""A native host confirms a candidate error only when it recognizes a data error.

Confirmation reads a data error of the candidate as "the candidate errors natively too", which
verifies a finding. A failure to reach the engine, a resource limit, a static query error and any
error that is not recognized must leave the finding unverified instead.

Proposed fixture: pending owner review (fake clients and queries written by Claude).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from isitright.core.evidence import DivergenceStatus
from isitright.packs.sql import BigQueryHost, check
from isitright.packs.sql.dialects import get_dialect
from isitright.packs.sql.errors import SqlInputError
from isitright.packs.sql.native import ConnectionHost, NativeHostError, TrinoHost, engine_error
from isitright.packs.sql.sqlite_sandbox import (
    QueryDataError,
    QueryExecutionError,
    QueryStaticError,
)

DDL = "CREATE TABLE t (id INT64, s STRING)"
SAFE = "SELECT id, SAFE_CAST(s AS INT64) AS n FROM t"
PLAIN = "SELECT id, CAST(s AS INT64) AS n FROM t"
INLINE = "SELECT 1 AS x"


class ServiceUnavailable(Exception):
    """Shaped like google.api_core's errors: an HTTP status in ``code``."""

    code = 503


class _Job:
    def __init__(self, failure: BaseException | None) -> None:
        self.failure = failure
        self.total_bytes_processed = 0
        self.total_bytes_billed = 0
        self.job_id = "job"
        self.schema = [
            type("F", (), {"name": n, "field_type": "INTEGER", "mode": "NULLABLE"})()
            for n in ("id", "n")
        ]

    def result(self, timeout: Any = None, max_results: Any = None) -> list[Any]:
        if self.failure is not None:
            raise self.failure
        return [(10, None)]


class _Client:
    """The reference runs; the candidate's result read fails with ``failure``."""

    def __init__(self, failure: BaseException) -> None:
        self.failure = failure

    def query(self, sql: str, job_config: dict[str, Any], location: Any = None) -> _Job:
        if job_config.get("dry_run"):
            return _Job(None)
        return _Job(None if "SAFE_CAST" in sql else self.failure)


def _confirmed(failure: BaseException) -> Any:
    host = BigQueryHost(client_factory=lambda: _Client(failure), config_factory=lambda **kw: kw)
    return check(reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, confirm=host)


@pytest.mark.parametrize(
    "failure",
    [ConnectionError("connection reset"), TimeoutError("read timed out"), ServiceUnavailable()],
    ids=["connection", "timeout", "http-503"],
)
def test_a_failure_to_reach_bigquery_does_not_confirm_a_candidate_error(
    failure: BaseException,
) -> None:
    report = _confirmed(failure)
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    verification = report.findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED", verification
    assert report.findings[0].fidelity.verified_on is None


def _bigquery_error(status: int, reason: str, message: str) -> Exception:
    """Shaped like google.api_core's errors: ``code`` and a list of ``errors`` with a reason."""
    errors = [{"reason": reason, "message": message, "location": "query"}]
    return type("BadRequest", (Exception,), {"code": status, "errors": errors})(message)


def _engine_query_error(name: str, kind: str, message: str) -> Exception:
    """Shaped like the trino client's query errors: ``error_name``, ``error_type``, ``message``."""
    attrs = {"error_name": name, "error_type": kind, "message": message}
    return type("TrinoUserError", (Exception,), attrs)(f"name={name}, message={message}")


def test_a_data_error_on_bigquery_confirms_the_candidate_error() -> None:
    report = _confirmed(_bigquery_error(400, "invalidQuery", "Bad int64 value: x"))
    verification = report.findings[0].fidelity.verification
    assert verification is not None and verification.status == "VERIFIED"


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Bad int64 value: x"),  # the right words are not a structured data error
        _bigquery_error(400, "jobRateLimitExceeded", "Exceeded rate limits"),
        _bigquery_error(400, "jobBackendError", "The job encountered an error"),
        _bigquery_error(400, "jobInternalError", "The job encountered an internal error"),
        _bigquery_error(400, "resourcesExceeded", "Resources exceeded"),
        _bigquery_error(400, "invalidQuery", "Unrecognized name: x"),
        _bigquery_error(400, "invalidQuery", "Something nobody has listed"),
        _bigquery_error(404, "notFound", "Not found: Job p:US.j"),
        _bigquery_error(409, "duplicate", "Already Exists"),
        _bigquery_error(499, "stopped", "Job execution was cancelled"),
    ],
    ids=[
        "runtime-error",
        "rate-limit-400",
        "backend-400",
        "internal-400",
        "resources-400",
        "static-name",
        "unlisted-400",
        "missing-job-404",
        "conflict-409",
        "cancelled-499",
    ],
)
def test_nothing_but_a_recognized_data_error_confirms_on_bigquery(failure: Exception) -> None:
    verification = _confirmed(failure).findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED", verification


def _confirmed_on_trino(failure: BaseException) -> Any:
    """The reference runs; the candidate's execution fails with ``failure``."""

    class Cursor:
        description = [("id", "bigint"), ("n", "bigint")]  # noqa: RUF012

        def execute(self, sql: str) -> None:
            if "TRY_CAST" not in sql:
                raise failure

        def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
            return [(10, None)]

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            pass

    return check(
        reference_sql="SELECT id, TRY_CAST(s AS BIGINT) AS n FROM t",
        candidate_sql="SELECT id, CAST(s AS BIGINT) AS n FROM t",
        dialect="trino",
        ddl="CREATE TABLE t (id bigint, s varchar)",
        confirm=TrinoHost(connect=Connection),
    )


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (_engine_query_error("INVALID_CAST_ARGUMENT", "USER_ERROR", "Cannot cast"), "VERIFIED"),
        (_engine_query_error("EXCEEDED_TIME_LIMIT", "INSUFFICIENT_RESOURCES", "x"), "NOT_VERIFIED"),
        (_engine_query_error("QUERY_QUEUE_FULL", "INSUFFICIENT_RESOURCES", "x"), "NOT_VERIFIED"),
        (_engine_query_error("SYNTAX_ERROR", "USER_ERROR", "x"), "NOT_VERIFIED"),
        (_engine_query_error("SOMETHING_NEW", "USER_ERROR", "x"), "NOT_VERIFIED"),
        (RuntimeError("TrinoUserError(DIVISION_BY_ZERO)"), "NOT_VERIFIED"),
    ],
    ids=["cast", "time-limit", "queue-full", "syntax", "unlisted", "runtime-error"],
)
def test_nothing_but_a_recognized_data_error_confirms_on_trino(
    failure: BaseException, status: str
) -> None:
    finding = _confirmed_on_trino(failure).findings[0]
    assert finding.fidelity.verification.status == status, finding.fidelity.verification


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (ValueError("Division by zero"), QueryExecutionError),
        (RuntimeError("INVALID_CAST_ARGUMENT"), QueryExecutionError),
        (ConnectionRefusedError("refused"), NativeHostError),
        (OSError("network is unreachable"), NativeHostError),
        (QueryDataError("the function says the data caused it"), QueryDataError),
        (NativeHostError("the function says the engine did"), NativeHostError),
    ],
)
def test_the_connection_host_classifies_what_the_users_function_raises(
    failure: BaseException, kind: type[Exception]
) -> None:
    def run(sql: str) -> tuple[list[str], list[list[Any]]]:
        raise failure

    host = ConnectionHost(run=run)
    with pytest.raises(kind) as raised:
        host.run_inline(INLINE, get_dialect("presto"), timeout_seconds=5, max_rows=10)
    assert type(raised.value) is kind  # a host error is not a query error, and the reverse
    assert str(failure) in str(raised.value)


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (RuntimeError("TrinoUserError(DIVISION_BY_ZERO)"), QueryExecutionError),
        (ConnectionError("connection refused"), NativeHostError),
    ],
)
def test_the_trino_host_classifies_errors_the_same_way(
    failure: BaseException, kind: type[Exception]
) -> None:
    class Cursor:
        description: list[Any] = []  # noqa: RUF012

        def execute(self, sql: str) -> None:
            raise failure

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            pass

    host = TrinoHost(connect=Connection)
    with pytest.raises(kind) as raised:
        host.run_inline(INLINE, get_dialect("trino"), timeout_seconds=5, max_rows=10)
    assert type(raised.value) is kind


# --- setup failures, the status matrix, and the shapes the client libraries use -------------
#
# The libraries (google-cloud-bigquery, trino) are optional extras and are not installed in the
# test environment, so the exception shapes below imitate the documented ones: google.api_core's
# errors carry the HTTP status in ``code``; google.auth's credential errors carry none; the trino
# client raises ``Http<NNN>Error`` classes without a status attribute; requests' errors carry
# ``response.status_code`` and are OSErrors. Unverified against the real libraries: see REVIEW.md.


def _with_status(name: str, **attrs: Any) -> Exception:
    return type(name, (Exception,), attrs)(f"{name} happened")


@pytest.mark.parametrize("status", [401, 403, 407, 408, 429, 500, 502, 503, 504, 599])
def test_statuses_that_refuse_or_fail_the_caller_leave_the_finding_unconfirmed(
    status: int,
) -> None:
    for shape in (
        _with_status("GoogleShaped", code=status),
        _with_status("StatusCodeShaped", status_code=status),
        _with_status("HttpStatusShaped", http_status=status),
        _with_status("RequestsShaped", response=type("R", (), {"status_code": status})()),
        _with_status(f"Http{status}Error"),
    ):
        assert type(engine_error(shape)) is NativeHostError, (status, type(shape).__name__)


@pytest.mark.parametrize("status", [400, 404, 409, 412, 422, 499])
def test_statuses_about_the_query_stay_the_querys_own_error(status: int) -> None:
    for shape in (
        _with_status("GoogleShaped", code=status),
        _with_status("StatusCodeShaped", status_code=status),
        _with_status("RequestsShaped", response=type("R", (), {"status_code": status})()),
        _with_status(f"Http{status}Error"),
    ):
        assert type(engine_error(shape)) is QueryExecutionError, (status, type(shape).__name__)


@pytest.mark.parametrize("number", [1476, 8134, 0, 7, 9999, True])
def test_a_database_error_number_is_not_an_http_status(number: Any) -> None:
    # an Oracle ORA-01476 (division by zero) or SQL Server 8134 in ``code`` is the query's error
    assert type(engine_error(_with_status("OracleShaped", code=number))) is QueryExecutionError


def test_credential_failures_are_host_errors_whatever_their_class_carries() -> None:
    for name in ("DefaultCredentialsError", "RefreshError", "TransportError"):
        assert type(engine_error(_with_status(name))) is NativeHostError


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_bigquery_result_failures_by_status_do_not_confirm(status: int) -> None:
    verification = _confirmed(_with_status("GoogleShaped", code=status)).findings[0]
    assert verification.fidelity.verification.status == "NOT_VERIFIED"


@pytest.mark.parametrize("status", [400, 404, 409, 412, 422, 499])
def test_a_status_alone_does_not_confirm(status: int) -> None:
    finding = _confirmed(_with_status("GoogleShaped", code=status)).findings[0]
    assert finding.fidelity.verification.status == "NOT_VERIFIED"


@pytest.mark.parametrize(
    "failure",
    [
        _with_status("DefaultCredentialsError"),
        ConnectionError("no route"),
        RuntimeError("client could not be built"),
        _with_status("GoogleShaped", code=400),  # even a query-shaped error: this is not a query
    ],
    ids=["credentials", "network", "generic", "query-shaped"],
)
def test_a_failure_to_build_the_bigquery_client_is_a_host_error(failure: BaseException) -> None:
    def factory() -> Any:
        raise failure

    host = BigQueryHost(client_factory=factory, config_factory=lambda **kw: kw)
    with pytest.raises(NativeHostError, match="cannot reach the engine"):
        host.run_inline(INLINE, get_dialect("bigquery"), timeout_seconds=5, max_rows=10)
    report = check(
        reference_sql=SAFE, candidate_sql=PLAIN, dialect="bigquery", ddl=DDL, confirm=host
    )
    verification = report.findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED"


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError("refused"),
        ValueError("bad connect arguments"),
        _with_status("Http503Error"),
        _with_status("GoogleShaped", code=400),
    ],
    ids=["refused", "value-error", "http-503", "query-shaped"],
)
def test_a_failure_to_open_the_trino_connection_is_a_host_error(failure: BaseException) -> None:
    def connect() -> Any:
        raise failure

    host = TrinoHost(connect=connect)
    with pytest.raises(NativeHostError, match="cannot reach the engine") as raised:
        host.run_inline(INLINE, get_dialect("trino"), timeout_seconds=5, max_rows=10)
    assert type(raised.value) is NativeHostError


def test_a_missing_client_library_is_still_an_input_error_not_a_host_error() -> None:
    def factory() -> Any:
        raise SqlInputError("install isitright[bigquery]")

    host = BigQueryHost(client_factory=factory, config_factory=lambda **kw: kw)
    with pytest.raises(SqlInputError, match="install isitright"):
        host.run_inline(INLINE, get_dialect("bigquery"), timeout_seconds=5, max_rows=10)

    def connect() -> Any:
        raise SqlInputError("install isitright[trino]")

    with pytest.raises(SqlInputError):
        TrinoHost(connect=connect).run_inline(
            INLINE, get_dialect("trino"), timeout_seconds=5, max_rows=10
        )


# --- the four classes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "kind", "message", "expected"),
    [
        ("DIVISION_BY_ZERO", "USER_ERROR", "Division by zero", QueryDataError),
        ("NUMERIC_VALUE_OUT_OF_RANGE", "USER_ERROR", "bigint overflow", QueryDataError),
        ("SUBQUERY_MULTIPLE_ROWS", "USER_ERROR", "multiple rows", QueryDataError),
        ("INVALID_FUNCTION_ARGUMENT", "USER_ERROR", "Key not present in map: z", QueryDataError),
        ("INVALID_FUNCTION_ARGUMENT", "USER_ERROR", "pattern is wrong", QueryExecutionError),
        ("EXCEEDED_TIME_LIMIT", "INSUFFICIENT_RESOURCES", "x", NativeHostError),
        ("EXCEEDED_MEMORY_LIMIT", "", "x", NativeHostError),
        ("EXCEEDED_LOCAL_MEMORY_LIMIT", "", "x", NativeHostError),
        ("QUERY_QUEUE_FULL", "", "x", NativeHostError),
        ("DIVISION_BY_ZERO", "INTERNAL_ERROR", "x", NativeHostError),
        ("USER_CANCELED", "USER_ERROR", "x", NativeHostError),
        ("SYNTAX_ERROR", "USER_ERROR", "x", QueryStaticError),
        ("COLUMN_NOT_FOUND", "USER_ERROR", "x", QueryStaticError),
        ("SOMETHING_NEW", "USER_ERROR", "x", QueryExecutionError),
    ],
)
def test_an_engine_error_name_decides_the_class(
    name: str, kind: str, message: str, expected: type[Exception]
) -> None:
    assert type(engine_error(_engine_query_error(name, kind, message))) is expected


@pytest.mark.parametrize(
    ("status", "reason", "message", "expected"),
    [
        (400, "invalidQuery", "division by zero: 1 / 0", QueryDataError),
        (400, "invalidQuery", "Array index 5 is out of bounds (overflow)", QueryDataError),
        (400, "invalidQuery", "Integer Overflow", QueryDataError),
        (400, "invalidQuery", "Array cannot have a null element; field f0_", QueryDataError),
        (400, "invalidQuery", "Bad int64 value: x", QueryDataError),
        (400, "invalidQuery", "Syntax error: Unexpected keyword", QueryStaticError),
        (400, "invalidQuery", "No matching signature", QueryExecutionError),
        (400, "invalid", "division by zero: 1 / 0", QueryExecutionError),
        (404, "invalidQuery", "division by zero: 1 / 0", QueryExecutionError),
        (400, "jobRateLimitExceeded", "x", NativeHostError),
        (400, "timeout", "x", NativeHostError),
    ],
)
def test_a_bigquery_reason_and_message_decide_the_class(
    status: int, reason: str, message: str, expected: type[Exception]
) -> None:
    error = _bigquery_error(status, reason, message)
    assert type(engine_error(error, "bigquery")) is expected


def test_bigquery_messages_mean_nothing_on_another_engine() -> None:
    """BigQuery's wording is not evidence about another engine."""
    error = _bigquery_error(400, "invalidQuery", "division by zero: 1 / 0")
    assert type(engine_error(error)) is QueryExecutionError


@pytest.mark.parametrize(
    "message",
    [
        "Bad double value: x",
        "Bad bool value: x",
        "int64 overflow: 9223372036854775807 + 1",
        "numeric overflow",
        "Scalar subquery produced more than one element",
        "Invalid date: 'x'",
        "Invalid timestamp: 'x'",
    ],
)
def test_a_bigquery_message_without_evidence_does_not_confirm(message: str) -> None:
    """Plausible wordings that no run recorded and no documentation quotes stay unknown."""
    error = _bigquery_error(400, "invalidQuery", message)
    assert type(engine_error(error, "bigquery")) is QueryExecutionError
    verification = _confirmed(error).findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED"


_ABSENT = object()


@pytest.mark.parametrize("kind", [_ABSENT, None, "", "SOMETHING_UNKNOWN", "user_error", 0])
@pytest.mark.parametrize(
    "name",
    [
        "DIVISION_BY_ZERO",
        "INVALID_CAST_ARGUMENT",
        "NUMERIC_VALUE_OUT_OF_RANGE",
        "SUBQUERY_MULTIPLE_ROWS",
        "INVALID_FUNCTION_ARGUMENT",
    ],
)
def test_a_data_error_name_needs_the_user_error_type(name: str, kind: Any) -> None:
    attrs = {"error_name": name, "message": "Array subscript out of bounds"}
    if kind is not _ABSENT:
        attrs["error_type"] = kind
    error = type("TrinoUserError", (Exception,), attrs)(name)
    assert type(engine_error(error)) is QueryExecutionError


@pytest.mark.parametrize("kind", ["INSUFFICIENT_RESOURCES", "INTERNAL_ERROR", "EXTERNAL"])
def test_a_data_error_name_with_a_conflicting_type_is_a_host_error(kind: str) -> None:
    error = _engine_query_error("INVALID_CAST_ARGUMENT", kind, "x")
    assert type(engine_error(error)) is NativeHostError


@pytest.mark.parametrize("kind", ["", "SOMETHING_UNKNOWN", "INTERNAL_ERROR"])
def test_an_inconsistent_error_type_leaves_a_trino_finding_unverified(kind: str) -> None:
    failure = _engine_query_error("INVALID_CAST_ARGUMENT", kind, "Cannot cast")
    finding = _confirmed_on_trino(failure).findings[0]
    assert finding.fidelity.verification.status == "NOT_VERIFIED"


def test_every_recorded_native_error_is_recognized_as_a_data_error() -> None:
    """The errors Trino 484 and BigQuery returned for the fixtures, as recorded."""
    path = Path(__file__).parent / "warehouse_native_observations.json"
    records = json.loads(path.read_text(encoding="utf-8"))["records"]
    errors = [r for r in records if r["observed"] == "ERROR"]
    assert {r["engine"] for r in errors} == {"trino", "bigquery"}
    for record in errors:
        if record["engine"] == "trino":
            match = re.search(r'type=(\w+), name=(\w+), message="(.*)", query_id', record["error"])
            assert match is not None, record["id"]
            kind, name, message = match.groups()
            classified = engine_error(_engine_query_error(name, kind, message))
        else:
            reason = re.search(r"reason: (\w+), location: \w+, message: (.*)", record["error"])
            assert reason is not None, record["id"]
            error = _bigquery_error(400, reason.group(1), reason.group(2))
            classified = engine_error(error, "bigquery")
        assert type(classified) is QueryDataError, (record["id"], record["error"])


# --- the real exception classes, when the client libraries are installed -------------------------
# (the extras ``bigquery`` and ``trino`` are not in CI's ``all``, so these run only where the
# libraries are present; the shapes above are the same ones, written by hand)


def test_trino_client_classes_are_told_apart() -> None:
    exceptions = pytest.importorskip("trino.exceptions")
    for name in ("TrinoConnectionError", "TrinoAuthError", "HttpError"):
        assert type(engine_error(getattr(exceptions, name)("x"))) is NativeHostError, name
    for name in ("Http502Error", "Http503Error", "Http504Error"):
        assert type(engine_error(getattr(exceptions, name)("x"))) is NativeHostError, name
    query = {"errorName": "DIVISION_BY_ZERO", "message": "Division by zero", "errorCode": 8}
    assert type(engine_error(exceptions.TrinoUserError(query))) is QueryDataError


def test_google_client_classes_are_told_apart() -> None:
    api = pytest.importorskip("google.api_core.exceptions")
    for name in (
        "Forbidden",
        "Unauthorized",
        "TooManyRequests",
        "ServiceUnavailable",
        "InternalServerError",
        "DeadlineExceeded",
    ):
        assert type(engine_error(getattr(api, name)("x"))) is NativeHostError, name
    for name in ("BadRequest", "NotFound"):
        assert type(engine_error(getattr(api, name)("x"))) is QueryExecutionError, name
    auth = pytest.importorskip("google.auth.exceptions")
    for name in ("DefaultCredentialsError", "RefreshError", "TransportError"):
        assert type(engine_error(getattr(auth, name)("x"))) is NativeHostError, name


def test_requests_errors_are_host_errors() -> None:
    requests = pytest.importorskip("requests")
    for error in (
        requests.exceptions.ConnectionError("x"),
        requests.exceptions.Timeout("x"),
        requests.exceptions.HTTPError("x"),
    ):
        assert type(engine_error(error)) is NativeHostError
