"""Native PostgreSQL server management and execution (temporary instance per audit).

Includes the Windows temp-directory handling: on Python 3.12.4+, mode=0o700 creates a restrictive
ACL that PostgreSQL's de-elevated process cannot traverse.
"""

from __future__ import annotations

import importlib
import math
import os
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from isitright.packs.sql.dialects import Dialect
from isitright.packs.sql.errors import StateRejected
from isitright.packs.sql.models import CanonicalValue, CanonicalValueKind, QueryResult, ResultColumn
from isitright.packs.sql.postgres_ddl import Schema, _ordered_schema_tables
from isitright.packs.sql.results import empty_array, error_result, nested_value
from isitright.packs.sql.sqlite_sandbox import (
    QueryDataError,
    QueryTimeoutError,
    canonicalize_sqlite_value,
)
from isitright.packs.sql.state import DatabaseState
from isitright.packs.sql.state_loader import load_state


def _constraint_error(error: Exception, engine: Literal["postgres", "duckdb"]) -> bool:
    """Classify load-time integrity and numeric-range violations, not query errors."""
    sqlstate = getattr(error, "sqlstate", None)
    if (
        engine == "postgres"
        and isinstance(sqlstate, str)
        and (sqlstate.startswith("23") or sqlstate in {"22001", "22003"})
    ):
        return True
    return engine == "duckdb" and type(error).__name__ in {
        "ConstraintException",
        "ConversionException",
    }


_NON_FINITE_REFUSED = (
    "non-finite numeric result is unsupported: an operation of this query returned it where the "
    "emulated database may raise an error"
)


def _holds_non_finite(value: Any) -> bool:
    """Whether a NaN or an infinity is anywhere in a nested value, keys of a mapping included."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, Decimal):
        return not value.is_finite()
    if isinstance(value, dict):
        return any(_holds_non_finite(k) or _holds_non_finite(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(_holds_non_finite(item) for item in value)
    return False


def _result(
    cursor: Any, limit: int, *, dialect: Dialect | None = None, refuse_non_finite: bool = False
) -> QueryResult:
    """The rows as canonical values. ``refuse_non_finite``: a NaN or infinity here may stand for
    an error of the database being emulated, so it is not a result."""
    rows = cursor.fetchmany(limit + 1)
    if len(rows) > limit:
        raise RuntimeError(f"query exceeded {limit} result rows")
    array_columns = [str(col[1]).endswith("[]") for col in cursor.description or ()]

    def canonical(value: Any, array_typed: bool = False) -> CanonicalValue:
        if isinstance(value, list | dict):
            if refuse_non_finite and _holds_non_finite(value):
                raise RuntimeError(_NON_FINITE_REFUSED)
            return nested_value(value, dialect)
        if value is None and array_typed and dialect is not None and not dialect.null_arrays:
            return empty_array(dialect)
        if isinstance(value, bool):
            return CanonicalValue(kind=CanonicalValueKind.BOOLEAN, value=value)
        if isinstance(value, Decimal):
            if refuse_non_finite and not value.is_finite():
                raise RuntimeError(_NON_FINITE_REFUSED)
            return CanonicalValue(kind=CanonicalValueKind.DECIMAL, value=str(value))
        if isinstance(value, datetime):
            return CanonicalValue(kind=CanonicalValueKind.DATETIME, value=value.isoformat())
        if isinstance(value, time):
            return CanonicalValue(kind=CanonicalValueKind.TIME, value=value.isoformat())
        if isinstance(value, date):
            return CanonicalValue(kind=CanonicalValueKind.DATE, value=value.isoformat())
        if isinstance(value, uuid.UUID):
            return CanonicalValue(
                kind=CanonicalValueKind.ENGINE_SPECIFIC, value=str(value), engine_type="UUID"
            )
        if refuse_non_finite and isinstance(value, float) and not math.isfinite(value):
            raise RuntimeError(_NON_FINITE_REFUSED)
        if value is not None and not isinstance(value, (bool, int, float, str)):
            raise RuntimeError(f"unsupported result type: {type(value).__name__}")
        return canonicalize_sqlite_value(value)

    return QueryResult(
        columns=[ResultColumn(name=str(col[0])) for col in cursor.description or ()],
        rows=[[canonical(value, array_columns[i]) for i, value in enumerate(row)] for row in rows],
    )


@contextmanager
def _temporary_postgres_directory() -> Iterator[Path]:
    """Create a temporary directory that PostgreSQL can access on Windows."""
    directory = Path(tempfile.gettempdir()) / f"isitright-pg-{uuid.uuid4().hex}"
    # On Python 3.12.4+, mode=0o700 creates a restrictive Windows ACL that
    # PostgreSQL's de-elevated process cannot traverse. Windows ignores other
    # modes, so use the default there and retain owner-only access on POSIX.
    if os.name == "nt":
        directory.mkdir()
    else:
        directory.mkdir(mode=0o700)
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


class PostgresAsRootError(RuntimeError):
    """The bundled PostgreSQL server refuses to start for the root user (PostgreSQL's own rule)."""


@contextmanager
def _postgres_server() -> Iterator[tuple[Any, str]]:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise PostgresAsRootError("the bundled PostgreSQL server must not run as root")
    embedded = importlib.import_module("embedded_postgres")
    psycopg = importlib.import_module("psycopg")
    with (
        _temporary_postgres_directory() as directory,
        embedded.get_server(directory / "data", cleanup_mode="stop") as server,
    ):
        yield psycopg, server.get_uri()


def _execute_postgres(
    psycopg: Any,
    uri: str,
    schema: Schema,
    state: DatabaseState,
    reference: str,
    candidate: str | None,
    timeout_seconds: float,
    max_rows: int,
) -> tuple[QueryResult, QueryResult, str]:
    with psycopg.connect(uri, autocommit=True) as connection:
        version = str(connection.execute("SHOW server_version").fetchone()[0])
        for table in _ordered_schema_tables(schema.database):
            connection.execute(table.ddl.replace("CREATE TABLE", "CREATE TEMPORARY TABLE", 1))
        try:
            load_state(
                schema.database,
                state,
                execute=connection.execute,
                parameter="%s",
            )
        except Exception as error:
            if _constraint_error(error, "postgres"):
                raise StateRejected(str(error)) from error
            raise
        left: QueryResult | None = None
        try:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(max(1, int(timeout_seconds * 1000))),),
                )
                left = _result(connection.execute(reference), max_rows)
                right = (
                    QueryResult()
                    if candidate is None  # one query only
                    else _result(connection.execute(candidate), max_rows)
                )
        except psycopg.Error as error:  # the transaction is rolled back by now
            if is_postgres_statement_timeout(error):  # skip the world, as SQLite does
                raise QueryTimeoutError(
                    f"query exceeded the {timeout_seconds:g}-second budget"
                ) from error
            if not is_postgres_data_error(error):
                raise
            data_error = QueryDataError(f"{type(error).__name__}: {error}")
            if left is None:  # the reference fails on this world: skip it
                raise data_error from error
            return left, error_result(str(data_error)), version
        return left, right, version


def is_postgres_data_error(error: Exception) -> bool:
    """A cardinality violation (SQLSTATE class 21, a scalar subquery with several rows) or a data
    exception (class 22: a failed cast, division by zero, an overflow): errors the data causes, not
    the query text, the connection or a timeout."""
    sqlstate = getattr(error, "sqlstate", None)
    return isinstance(sqlstate, str) and sqlstate.startswith(("21", "22"))


def is_postgres_statement_timeout(error: Exception) -> bool:
    """A query cancelled by the ``statement_timeout`` the library sets for each query.

    SQLSTATE 57014 means query cancellation in general: a user request, ``pg_cancel_backend`` and
    the statement timeout all carry it. The server's primary message names the cause, so the
    message is checked as well; any other 57014 is not a timeout. A lock timeout is reported as
    55P03 (``lock_not_available``), not 57014, and is no more a statement timeout than the rest."""
    if getattr(error, "sqlstate", None) != "57014":
        return False
    diag = getattr(error, "diag", None)
    message = getattr(diag, "message_primary", None) or str(error)
    return "statement timeout" in message
