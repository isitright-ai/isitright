"""DuckDB execution of PostgreSQL and warehouse programs: an emulation, never native evidence."""

from __future__ import annotations

import importlib
import math
import threading

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, SqlglotError

from isitright.packs.sql.dialect_fidelity import catalog_of, translate_for_duckdb
from isitright.packs.sql.dialects import Dialect
from isitright.packs.sql.errors import StateRejected
from isitright.packs.sql.models import QueryResult
from isitright.packs.sql.postgres_ddl import Schema, _ordered_schema_tables
from isitright.packs.sql.postgres_server import _constraint_error, _result
from isitright.packs.sql.results import error_result
from isitright.packs.sql.schema import DatabaseSchema
from isitright.packs.sql.sqlite_sandbox import QueryDataError, QueryExecutionError
from isitright.packs.sql.state import DatabaseState, TableState
from isitright.packs.sql.state_loader import load_state
from isitright.packs.sql.typetree import to_engine


def engine_state(schema: DatabaseSchema, state: DatabaseState) -> DatabaseState:
    """The state with nested values as python values a driver binds (maps as mappings, dates)."""
    tables = []
    for table in state.tables:
        trees = {
            c.name: c.type_tree for c in schema.table(table.name).columns if c.type_tree is not None
        }
        nested = [i for i, name in enumerate(table.columns) if name in trees and trees[name].nested]
        if not nested:
            tables.append(table)
            continue
        rows = tuple(
            tuple(
                to_engine(trees[table.columns[i]], v) if i in nested else v
                for i, v in enumerate(row)
            )
            for row in table.rows
        )
        tables.append(TableState(table.name, table.columns, rows))
    return DatabaseState(tuple(tables))


# Errors that depend on the values in the world. A parse, bind or catalog error does not: it would
# show on every world and says the translation is wrong, not that the candidate is.
_DATA_ERRORS: tuple[type[Exception], ...] = ()


def _data_errors() -> tuple[type[Exception], ...]:
    global _DATA_ERRORS
    if not _DATA_ERRORS:
        duckdb = importlib.import_module("duckdb")
        _DATA_ERRORS = (
            duckdb.ConversionException,
            duckdb.OutOfRangeException,
            duckdb.InvalidInputException,
        )
    return _DATA_ERRORS


# what only picks, converts, collects or counts values: it cannot make a NaN or an infinity
_PASSES_VALUES: tuple[type[exp.Expression], ...] = (
    exp.Abs,
    exp.Array,
    exp.ArrayAgg,
    exp.Case,
    exp.Coalesce,
    exp.Connector,
    exp.Count,
    exp.Greatest,
    exp.If,
    exp.Least,
    exp.Max,
    exp.Min,
    exp.Nullif,
    exp.Struct,
)
_ARITHMETIC: tuple[type[exp.Expression], ...] = (
    exp.Add,
    exp.Div,
    exp.IntDiv,
    exp.Mod,
    exp.Mul,
    exp.Sub,
)


# the types a value can be converted to without ever becoming a NaN or an infinity
_CANNOT_HOLD_NON_FINITE = frozenset(
    {
        "ARRAY",
        "BIGINT",
        "BINARY",
        "BLOB",
        "BOOLEAN",
        "CHAR",
        "DATE",
        "DATETIME",
        "DECIMAL",
        "INT",
        "INT128",
        "LIST",
        "MAP",
        "SMALLINT",
        "STRUCT",
        "TEXT",
        "TIME",
        "TIMESTAMP",
        "TIMESTAMPTZ",
        "TINYINT",
        "VARBINARY",
        "VARCHAR",
    }
)
# comfortably inside the range of a 4-byte float: a literal this small cannot overflow any type
_SAFE_MAGNITUDE = 1e38


def _spells_non_finite(text: str, target: str | None) -> bool:
    """Whether the emulated database reads ``text`` as a NaN or an infinity (sources in
    ``docs/sql/engines.md``). DuckDB accepts more spellings than some of them do."""
    if target in ("presto", "trino"):  # Java's Double.parseDouble: these exact words
        return text.lstrip("+-") in ("NaN", "Infinity") and len(text) - len(text.lstrip("+-")) <= 1
    lowered = text.lower()
    if target == "bigquery":
        return lowered in {s + w for s in ("", "+", "-") for w in ("nan", "inf", "infinity")}
    return lowered in ("nan", "inf", "-inf", "infinity", "-infinity")  # PostgreSQL


def _is_small_number(text: str) -> bool:
    try:
        return abs(float(text)) <= _SAFE_MAGNITUDE
    except ValueError:
        return False


def _cast_passes_values(cast_node: exp.Cast, target: str | None) -> bool:
    """A conversion to a type that has no NaN or infinity, or of a literal that is either a small
    number or a spelling of a non-finite value the emulated database accepts. Anything else (a
    column, an expression, a numeric string out of range) may overflow to an infinity in DuckDB
    where the emulated database raises an error."""
    kinds = {node.this.name for node in cast_node.to.find_all(exp.DataType)}
    if kinds <= _CANNOT_HOLD_NON_FINITE:
        return True
    value = cast_node.this
    if isinstance(value, exp.Neg):
        value = value.this
    if isinstance(value, exp.Null):
        return True
    if not isinstance(value, exp.Literal):
        return False
    return _is_small_number(value.this) or (
        value.is_string and _spells_non_finite(value.this, target)
    )


def _is_unsafe_text(text: str, target: str | None) -> bool:
    """A string that DuckDB may convert, without a ``CAST``, into a NaN or an infinity the emulated
    database would not produce: a number beyond ``_SAFE_MAGNITUDE`` (an infinity in a 4-byte float
    or a double), or a spelling of a non-finite value that database does not read. Text that stays
    text is unaffected: this counts only when a non-finite number is returned."""
    try:
        number = float(text)
    except ValueError:
        return False
    if math.isfinite(number):
        return abs(number) > _SAFE_MAGNITUDE
    return not _spells_non_finite(text, target)


def _may_compute_non_finite(sql: str, target: str | None) -> bool:
    """Whether an operation of the query could be what returns a NaN or an infinity. DuckDB returns
    one for operations the emulated database rejects (a division by zero, an overflow), so then it
    is not taken as a result. A query that only reads, picks and safely converts values returns the
    non-finite values it was given. Anything unknown counts as an operation."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except SqlglotError:
        return True
    for node in tree.walk():
        if isinstance(node, exp.Cast):
            if not _cast_passes_values(node, target):
                return True
        elif isinstance(node, exp.Literal):
            # a number out of range is an infinity to DuckDB; text may be converted implicitly
            if (
                _is_unsafe_text(node.this, target)
                if node.is_string
                else not _is_small_number(node.this)
            ):
                return True
        elif isinstance(node, _ARITHMETIC) or (
            isinstance(node, exp.Func) and not isinstance(node, _PASSES_VALUES)
        ):
            return True
    return False


def _execute_duckdb(
    schema: Schema,
    state: DatabaseState,
    reference: str,
    candidate: str | None,
    timeout_seconds: float,
    max_rows: int,
    warehouse: Dialect | None = None,
    *,
    time_zone: str = "UTC",
    result_rules: bool = True,
) -> tuple[QueryResult, QueryResult, str]:
    """``time_zone`` and ``result_rules=False`` exist for the fidelity fixtures, which run a plain
    transpile in a non-UTC session without the dialect's result rules to show what a rewrite or
    a rule is for."""
    duckdb = importlib.import_module("duckdb")
    catalog = catalog_of(schema.database)
    with duckdb.connect(":memory:", config={"enable_external_access": "false"}) as connection:
        # The connection is ours: state its default collation (BINARY, the documented factory
        # default) instead of assuming it, and refuse to compare under anything else.
        connection.execute("RESET default_collation")
        if connection.execute("SELECT current_setting('default_collation')").fetchone() != ("",):
            raise QueryExecutionError("the DuckDB default collation could not be set to BINARY")
        if warehouse is not None:
            # BigQuery and Presto read timestamps in UTC; DuckDB would use the machine's zone.
            connection.execute(f"SET TimeZone = '{time_zone}'")
        for table in _ordered_schema_tables(schema.database):
            if warehouse is not None:
                assert table.engine_ddl is not None
                connection.execute(table.engine_ddl)
            else:
                connection.execute(
                    sqlglot.transpile(
                        table.ddl,
                        read="postgres",
                        write="duckdb",
                        unsupported_level=ErrorLevel.RAISE,
                    )[0]
                )
        try:
            load_state(
                schema.database,
                engine_state(schema.database, state) if warehouse is not None else state,
                execute=connection.execute,
                parameter="?",
            )
        except Exception as error:
            if _constraint_error(error, "duckdb"):
                raise StateRejected(str(error)) from error
            raise

        def execute_one(query: str, *, tolerate: bool = False) -> QueryResult:
            """``tolerate``: a data-dependent error of the query is the result (the candidate's)."""
            timer = threading.Timer(timeout_seconds, connection.interrupt)
            timer.start()
            try:
                if warehouse is None:
                    text = translate_for_duckdb(query, catalog).sql
                    try:
                        return _result(
                            connection.execute(text),
                            max_rows,
                            refuse_non_finite=_may_compute_non_finite(text, None),
                        )
                    except _data_errors() as error:  # emulated PostgreSQL: the same rule
                        if tolerate:
                            return error_result(f"{type(error).__name__}: {error}")
                        raise QueryDataError(f"{type(error).__name__}: {error}") from error
                try:
                    return _result(
                        connection.execute(query),
                        max_rows,
                        dialect=warehouse if result_rules else None,
                        refuse_non_finite=_may_compute_non_finite(query, warehouse.name),
                    )
                except QueryDataError as error:
                    if tolerate:
                        return error_result(str(error))
                    raise
                except duckdb.Error as error:  # a data-dependent query error is a per-world result
                    message = f"{type(error).__name__}: {error}"
                    if isinstance(error, _data_errors()):
                        if tolerate:
                            return error_result(message)
                        raise QueryDataError(message) from error
                    raise QueryExecutionError(message) from error
            finally:
                timer.cancel()
                timer.join()

        left = execute_one(reference)
        # no candidate: one query only (the second result is empty and unused)
        right = QueryResult() if candidate is None else execute_one(candidate, tolerate=True)
        return left, right, str(duckdb.__version__)
