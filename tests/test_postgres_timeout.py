"""PostgreSQL: a query that hits the library's own per-query timeout skips the world, like SQLite.

Only a cancellation caused by the statement timeout the library sets is a skipped world. Another
cancellation (a user, another backend), a lost connection and any other error are not.

The schema and queries are constructed."""

from __future__ import annotations

import importlib.util
import threading
from typing import Any

import pytest

from isitright.packs.sql.hosts import PostgresHost
from isitright.packs.sql.postgres_ddl import Schema, parse_postgres_database_schema
from isitright.packs.sql.postgres_server import (
    _postgres_server,
    is_postgres_data_error,
    is_postgres_statement_timeout,
)
from isitright.packs.sql.sqlite_sandbox import QueryTimeoutError
from isitright.packs.sql.state import DatabaseState, TableState

pytestmark = pytest.mark.skipif(
    not all(
        importlib.util.find_spec(name) is not None for name in ("embedded_postgres", "psycopg")
    ),
    reason="optional PostgreSQL dependencies not installed",
)

DDL = "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER)"
FAST = "SELECT count(*) FROM t"
# The scalar subquery is evaluated whatever t holds, and runs far longer than the timeouts below.
# The audit refuses generate_series, so these run on the host directly; the audit's handling of a
# skipped world is tested on SQLite (test_unevaluated_worlds.py).
SLOW = "SELECT count(*) + (SELECT count(*) FROM generate_series(1, 4000000000)) FROM t"


def _fake(sqlstate: str | None, message: str) -> Exception:
    error = RuntimeError(message)
    if sqlstate is not None:
        error.sqlstate = sqlstate  # type: ignore[attr-defined]
    return error


def _world(rows: int) -> DatabaseState:
    return DatabaseState((TableState("t", ("id", "n"), tuple((i, i) for i in range(rows))),))


def _host(server: tuple[Any, str]) -> PostgresHost:
    return PostgresHost(Schema(parse_postgres_database_schema(DDL)), server)


def test_only_the_statement_timeout_is_a_timeout() -> None:
    timeout = "canceling statement due to statement timeout"
    assert is_postgres_statement_timeout(_fake("57014", timeout))
    for sqlstate, message in (
        ("57014", "canceling statement due to user request"),
        ("55P03", "canceling statement due to lock timeout"),  # a lock timeout is 55P03
        ("57014", "canceling autovacuum task"),
        ("55P03", "could not obtain lock on row in relation"),
        ("08006", "server closed the connection unexpectedly"),
        ("57P01", "terminating connection due to administrator command"),
        ("22012", "division by zero"),
        (None, timeout),
    ):
        assert not is_postgres_statement_timeout(_fake(sqlstate, message)), (sqlstate, message)
    assert not is_postgres_data_error(_fake("57014", timeout))


@pytest.mark.bundled_postgres
def test_a_cancellation_that_the_library_did_not_cause_is_not_a_timeout() -> None:
    """Real server messages: ``statement_timeout`` and ``pg_cancel_backend`` both end in 57014."""
    import psycopg

    with _postgres_server() as (_, uri), psycopg.connect(uri, autocommit=True) as connection:
        connection.execute("SET statement_timeout = 100")
        with pytest.raises(psycopg.errors.QueryCanceled) as limited:
            connection.execute("SELECT pg_sleep(30)")
        assert is_postgres_statement_timeout(limited.value)

        connection.execute("SET statement_timeout = 0")
        pid = connection.info.backend_pid
        with psycopg.connect(uri, autocommit=True) as other:
            canceller = threading.Timer(
                0.5, lambda: other.execute("SELECT pg_cancel_backend(%s)", (pid,))
            )
            canceller.start()
            try:
                with pytest.raises(psycopg.errors.QueryCanceled) as cancelled:
                    connection.execute("SELECT pg_sleep(30)")
            finally:
                canceller.join()
        assert getattr(cancelled.value, "sqlstate", None) == "57014"
        assert not is_postgres_statement_timeout(cancelled.value)


@pytest.mark.bundled_postgres
def test_a_slow_query_raises_a_timeout_and_the_next_world_runs_on_the_same_server() -> None:
    with _postgres_server() as server, _host(server) as host:
        with pytest.raises(QueryTimeoutError, match=r"0.3-second"):
            host.run_pair(_world(3), FAST, SLOW, timeout_seconds=0.3, max_result_rows=100)
        with pytest.raises(QueryTimeoutError, match=r"0.3-second"):
            host.run_pair(_world(3), SLOW, FAST, timeout_seconds=0.3, max_result_rows=100)
        left, right = host.run_pair(_world(3), FAST, FAST, timeout_seconds=5, max_result_rows=100)
        assert left.rows[0][0].value == 3 and right.rows[0][0].value == 3


@pytest.mark.bundled_postgres
def test_a_cancellation_by_someone_else_is_not_swallowed() -> None:
    """``pg_cancel_backend`` on the query's own backend: 57014, but not the library's timeout."""
    import psycopg

    with (
        _postgres_server() as server,
        _host(server) as host,
        pytest.raises(psycopg.errors.QueryCanceled),
    ):
        host.run_pair(
            _world(1),
            FAST,
            "SELECT pg_cancel_backend(pg_backend_pid())",
            timeout_seconds=5,
            max_result_rows=100,
        )
