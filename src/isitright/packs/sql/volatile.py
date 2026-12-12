"""Functions whose result can differ between two runs on the same data.

A query that calls one cannot be compared with another query: it may differ from itself. Such a
query is unsupported, and the message names the function.

Basis of the lists, per dialect (read 2026-12-11):

* PostgreSQL: the volatility page of the manual names ``timeofday()`` and the sequence functions as
  VOLATILE and the current-time functions as STABLE (constant in a statement, different on the
  next run); the math, UUID and date/time function pages describe ``random``, ``setseed``,
  ``gen_random_uuid``, ``uuidv4``, ``uuidv7``, ``now``, ``clock_timestamp`` and the others. The
  special literals ``'now'``, ``'today'``, ``'tomorrow'`` and ``'yesterday'`` convert to the current
  date and time when cast to a date or time type.
* SQLite: ``deterministic.html`` names ``random``, ``changes`` and ``last_insert_rowid`` as
  non-deterministic and ``randomblob`` is listed with them in ``c_deterministic.html``; the date and
  time page says the time value ``'now'`` means the current time and that an omitted time value
  means ``'now'``; ``CURRENT_TIMESTAMP`` and its siblings are keywords for the current time.
* BigQuery: ``RAND``, ``GENERATE_UUID``, ``CURRENT_*`` and ``SESSION_USER`` (the cached-results
  page lists the current-time and session functions as non-deterministic).
* Trino, PrestoDB, DuckDB: ``random``, ``rand``, ``uuid``, ``shuffle``, ``now`` and the current-time
  functions. The vendors' pages do not classify them as volatile in words; the lists are from the
  function descriptions ("returns a random value", "current timestamp").

This is a detector of known functions, not a guarantee: SQL it accepts can still be
non-deterministic (a window function over an incompletely ordered frame, an aggregate that depends
on the order of its input, ``LIMIT`` without ``ORDER BY``, a function this list does not name). A
top-level ``LIMIT`` or ``OFFSET`` without ``ORDER BY`` is handled in the comparison, not here, and
a reference that differs between two runs on the original data is caught by running it twice.
In SQLite a date or time call is refused when its time value is ``'now'``, missing, or built
from constants alone (``'n' || 'ow'``). A time value read from a column is accepted, and that is a
limit: the generated worlds change the data, and a column that holds the text ``'now'`` makes
``date(col)`` read the current date. The detector does not look at the data.
"""

from __future__ import annotations

from sqlglot import exp

_TYPED = tuple(
    cls
    for cls in (
        getattr(exp, name, None)
        for name in (
            "Rand",
            "Random",
            "Uuid",
            "CurrentTimestamp",
            "CurrentTimestampLTZ",
            "CurrentDate",
            "CurrentTime",
            "CurrentDatetime",
            "Localtime",
            "Localtimestamp",
            "SessionUser",
        )
    )
    if cls is not None
)

# Functions sqlglot does not know by name (they parse as exp.Anonymous).
_NAMES = frozenset(
    {
        "random",
        "rand",
        "random_normal",
        "randomblob",
        "setseed",
        "shuffle",
        "uuid",
        "uuidv4",
        "uuidv7",
        "gen_random_uuid",
        "uuid_generate_v4",
        "generate_uuid",
        "now",
        "today",
        "sysdate",
        "clock_timestamp",
        "statement_timestamp",
        "transaction_timestamp",
        "timeofday",
        "nextval",
        "setval",
        "currval",
        "lastval",
        "changes",
        "total_changes",
        "last_insert_rowid",
        "current_timestamp",
        "current_date",
        "current_time",
        "current_datetime",
        "localtime",
        "localtimestamp",
        "session_user",
        # DuckDB
        "get_current_timestamp",
        "get_current_time",
        "current_localtime",
        "current_localtimestamp",
        "ago",
        "txid_current",
    }
)

# SQLite date and time functions: the time value 'now', or no time value at all, means now.
_SQLITE_TIME = frozenset({"date", "time", "datetime", "julianday", "unixepoch", "strftime"})
_SQLITE_TYPED = frozenset(
    {"Date", "Time", "TsOrDsToTimestamp", "TsOrDsToDate", "TsOrDsToTime", "TimeToStr", "StrToTime"}
)
_SPECIAL_LITERALS = frozenset({"now", "today", "tomorrow", "yesterday"})


def volatile_functions(expression: exp.Expression, dialect: str) -> list[str]:
    """The volatile calls in a query, each as it reads in the query's dialect, without repeats."""
    found: list[str] = []
    for node in expression.walk():
        text = _volatile(node, dialect)
        if text is not None and text not in found:
            found.append(text)
    return found


def _volatile(node: exp.Expression, dialect: str) -> str | None:
    if isinstance(node, _TYPED):
        return _spell(node, dialect)
    if isinstance(node, exp.Anonymous):
        name = node.name.lower()
        if name in _NAMES:
            return _spell(node, dialect)
        if dialect == "sqlite" and name in _SQLITE_TIME and _reads_now(node):
            return _spell(node, dialect)
        return None
    if dialect == "sqlite" and isinstance(node, exp.Func):
        if type(node).__name__ in _SQLITE_TYPED and _reads_now(node):
            # the call that holds the conversion reads better than the conversion itself
            holder = node.parent if isinstance(node.parent, exp.Func) else node
            return _spell(holder, dialect)
        return None
    if isinstance(node, exp.TableSample) and not node.args.get("seed"):
        return "TABLESAMPLE without a seed"
    if (
        isinstance(node, exp.Cast)
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
        and node.this.name.strip().lower() in _SPECIAL_LITERALS
        and node.to.is_type(*exp.DataType.TEMPORAL_TYPES)
    ):
        return _spell(node, dialect)
    return None


def _reads_now(node: exp.Expression) -> bool:
    """A SQLite date or time call whose time value is 'now', has no time value, or is built from
    constants alone (``'n' || 'ow'``), which is refused because the text it makes is not shown. A
    literal other than 'now', or an expression that reads a column, is accepted: the column's
    values are data, which may hold 'now', and this does not look at them."""
    arguments = [
        value
        for key, item in node.args.items()
        for value in (item if isinstance(item, list) else [item])
        if isinstance(value, exp.Expression) and key != "format"
    ]
    if type(node).__name__ == "TimeToStr":
        return node.args.get("this") is None  # the time value is its own node, checked on its own
    if not arguments and isinstance(node, exp.Anonymous | exp.Func):
        return True
    return any(not _is_fixed(item) for item in arguments)


def _is_fixed(argument: exp.Expression) -> bool:
    if isinstance(argument, exp.Literal):
        return not (argument.is_string and argument.name.strip().lower() == "now")
    if argument.find(exp.Column) is None:
        return False  # constants combined by an expression: the result is not shown
    return not any(
        isinstance(item, exp.Literal) and item.is_string and item.name.strip().lower() == "now"
        for item in argument.walk()
    ) and not any(
        isinstance(item, exp.Subquery | exp.Placeholder | exp.Parameter) for item in argument.walk()
    )


def _spell(node: exp.Expression, dialect: str) -> str:
    try:
        return node.sql(dialect=dialect)
    except Exception:  # an unprintable node is still named
        return type(node).__name__
