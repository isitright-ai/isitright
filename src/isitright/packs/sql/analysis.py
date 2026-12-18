"""Query-guidance extraction and SQLite read-only query validation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SqlValidationError(ValueError):
    """Raised when SQL is malformed or outside the supported read-only subset."""


@dataclass(frozen=True, slots=True)
class SqlStatement:
    """A validated single SELECT statement and its comparison-relevant traits."""

    expression: exp.Query
    top_level_ordered: bool


@dataclass(frozen=True, slots=True)
class QueryGuidance:
    """Cheap search guidance harvested without attempting an AST diff."""

    tables: frozenset[str]
    columns: frozenset[tuple[str | None, str]]
    literals: tuple[Any, ...]
    has_distinct: bool
    has_join: bool
    has_filter: bool
    has_aggregate: bool
    bound_literals: tuple[tuple[str | None, str, Any], ...] = ()
    """``(table, column, literal)`` where the query compares the column (or an expression over it)
    with the literal. A literal that is only an argument, such as the format of ``STRFTIME``, is not
    bound to any column."""
    orderings: tuple[tuple[str | None, str, str], ...] = ()
    """``(table, column, direction)`` for each ``ORDER BY`` key (window orderings included) that is
    a column, or an output alias or position naming one; ``direction`` is ``asc`` or ``desc``."""
    counts: tuple[tuple[str, int], ...] = ()
    """Row-count thresholds: ``("limit", n)`` from ``LIMIT n`` or ``FETCH FIRST n``, and
    ``("having", n)`` from ``HAVING COUNT(...) <op> n``."""
    having: tuple[tuple[int, tuple[tuple[str | None, str], ...]], ...] = ()
    """``(n, grouping columns)`` for each ``HAVING COUNT(...) <op> n``, with the plain ``GROUP BY``
    columns ``(table, column)`` of its own query level, so its threshold grows one group of
    those."""

    def references_column(self, table: str, column: str) -> bool:
        """Include unqualified references conservatively for each matching table."""
        return (table, column) in self.columns or (None, column) in self.columns


_COMPARISONS = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.Like,
    exp.ILike,
    exp.Glob,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
)


def _literal_value(literal: exp.Literal) -> Any:
    """A number as written: an ``int``, or a ``Decimal`` of its text (two literals that are one
    float, such as ``1000000000000.0000003`` and ``1000000000000.0000008``, stay two)."""
    negative = isinstance(literal.parent, exp.Neg)
    sign = -1 if negative else 1
    if literal.is_int:
        return sign * int(literal.this)
    if literal.is_number:
        try:  # from the text, signed: Decimal arithmetic would round to 28 digits
            return Decimal(("-" if negative else "") + str(literal.this))
        except InvalidOperation:
            return sign * float(literal.this)
    if literal.is_string:
        return str(literal.this)
    return None


def _comparison_sides(node: exp.Expression) -> tuple[list[exp.Expression], list[exp.Expression]]:
    if isinstance(node, _COMPARISONS):
        return [node.this], [node.args["expression"]]
    if isinstance(node, exp.In):
        return [node.this], list(node.expressions)
    if isinstance(node, exp.Between):
        return [node.this], [node.args["low"], node.args["high"]]
    return [], []


def _bind_literals(statement: SqlStatement) -> list[tuple[str | None, str, Any]]:
    """Pair each column with the literals it is compared against, in either direction."""
    bound: list[tuple[str | None, str, Any]] = []
    for node in statement.expression.walk():
        left, right = _comparison_sides(node)
        for these, others in ((left, right), (right, left)):
            columns = [c for e in these for c in e.find_all(exp.Column)]
            literals = [
                value
                for e in others
                for lit in e.find_all(exp.Literal)
                if (value := _literal_value(lit)) is not None
            ]
            for column in columns:
                bound.extend((_resolve(column, column), column.name, v) for v in literals)
    return bound


def _positive_int(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Literal) and node.is_int and not isinstance(node.parent, exp.Neg):
        value = int(node.this)
        return value if value > 0 else None
    return None


def _having_counts(
    having: exp.Having,
) -> list[tuple[exp.Literal, int | None]]:
    """The ``COUNT(...) <op> n`` comparisons that belong to this ``HAVING``: those whose nearest
    ``HAVING`` and ``SELECT`` are its own, not those of a subquery inside it."""
    select = having.find_ancestor(exp.Select)
    out: list[tuple[exp.Literal, int | None]] = []
    for comparison in having.find_all(*_COMPARISONS):
        if comparison.find_ancestor(exp.Having) is not having:
            continue
        if comparison.find_ancestor(exp.Select) is not select:
            continue
        sides = (comparison.this, comparison.args.get("expression"))
        for count, other in (sides, sides[::-1]):
            if isinstance(count, exp.Count) and isinstance(other, exp.Literal):
                out.append((other, _positive_int(other)))
    return out


def _counts(
    statement: SqlStatement,
) -> tuple[list[tuple[str, int]], set[int], list[tuple[int, tuple[tuple[str | None, str], ...]]]]:
    """Row-count thresholds of a query, the ids of the literals that state them (a row count is
    not a value of any column), and each ``HAVING COUNT`` with its own level's grouping columns."""
    counts: list[tuple[str, int]] = []
    spent: set[int] = set()
    having: list[tuple[int, tuple[tuple[str | None, str], ...]]] = []
    for node in statement.expression.walk():
        if isinstance(node, exp.Limit | exp.Offset | exp.Fetch):
            for literal in node.find_all(exp.Literal):
                spent.add(id(literal))
            if isinstance(node, exp.Limit):
                value = _positive_int(node.args.get("expression"))
            elif isinstance(node, exp.Fetch):
                value = _positive_int(node.args.get("count"))
            else:
                value = None
            if value is not None:
                counts.append(("limit", value))
        elif isinstance(node, exp.Having):
            select = node.find_ancestor(exp.Select)
            group = select.args.get("group") if isinstance(select, exp.Select) else None
            keys = tuple(
                (_resolve(key, key), key.name)
                for key in (group.expressions if group is not None else [])
                if isinstance(key, exp.Column) and key.name
            )
            for literal, value in _having_counts(node):
                spent.add(id(literal))
                if value is not None:
                    counts.append(("having", value))
                    having.append((value, keys))
    return counts, spent, having


def _scope_aliases(select: exp.Select) -> dict[str, str]:
    """The tables a ``SELECT`` reads directly (its ``FROM`` and ``JOIN``), by alias or name; a
    subquery's tables belong to the subquery's own scope."""
    sources: list[exp.Expression] = []
    source = select.args.get("from_") or select.args.get("from")  # renamed in SQLGlot 28
    if source is not None:
        sources.append(source.this)
    sources.extend(join.this for join in select.args.get("joins") or [])
    return {s.alias_or_name: s.name for s in sources if isinstance(s, exp.Table)}


def _resolve(column: exp.Column, node: exp.Expression) -> str | None:
    """The table a qualified column names, read in the scope of the nearest ``SELECT`` around
    ``node`` that knows the qualifier (an outer one, for a correlated reference)."""
    qualifier = column.table or None
    if qualifier is None:
        return None
    select = node.find_ancestor(exp.Select)
    while select is not None:
        aliases = _scope_aliases(select)
        if qualifier in aliases:
            return aliases[qualifier]
        select = select.find_ancestor(exp.Select)
    return qualifier


def _orderings(statement: SqlStatement) -> list[tuple[str | None, str, str]]:
    """The columns a query orders by, with the direction; expressions over columns are left out
    (their order is not the order of one field). A position or an output alias names an output
    column only in a query's own ``ORDER BY``; inside a window it is an expression (a constant
    orders nothing)."""
    out: list[tuple[str | None, str, str]] = []
    for ordered in statement.expression.find_all(exp.Ordered):
        target: exp.Expression | None = ordered.this
        in_window = ordered.find_ancestor(exp.Window) is not None
        select = ordered.find_ancestor(exp.Select)
        projections = (
            list(select.expressions) if isinstance(select, exp.Select) and not in_window else []
        )
        position = _positive_int(target) if isinstance(target, exp.Literal) else None
        if position is not None:
            target = projections[position - 1] if position <= len(projections) else None
        elif isinstance(target, exp.Column) and not target.table:
            named = [p for p in projections if isinstance(p, exp.Alias) and p.alias == target.name]
            if len(named) == 1:
                target = named[0]
        if isinstance(target, exp.Alias):
            target = target.this
        if not isinstance(target, exp.Column) or not target.name:
            continue
        direction = "desc" if ordered.args.get("desc") else "asc"
        out.append((_resolve(target, ordered), target.name, direction))
    return out


def _identity(item: Any) -> tuple[Any, ...]:
    """A literal, or a binding ending in one, by what it is: ``1`` and ``1.0`` (a ``Decimal``) are
    equal in Python and are two different literals."""
    value = item[-1] if isinstance(item, tuple) else item
    head = item[:-1] if isinstance(item, tuple) else ()
    return (*head, type(value).__name__, value)


def _distinct(items: list[Any]) -> list[Any]:
    return list({_identity(item): item for item in items}.values())


def harvest_query_guidance(*statements: SqlStatement) -> QueryGuidance:
    """Collect references and literals from already-validated SQLGlot queries.

    Validation and dialect-specific interpretation remain the engine's responsibility.
    """
    tables: set[str] = set()
    columns: set[tuple[str | None, str]] = set()
    literals: list[Any] = []
    bound: list[tuple[str | None, str, Any]] = []
    has_distinct = False
    has_join = False
    has_filter = False
    has_aggregate = False
    orderings: list[tuple[str | None, str, str]] = []
    counts: list[tuple[str, int]] = []
    having: list[tuple[int, tuple[tuple[str | None, str], ...]]] = []
    for statement in statements:
        for table in statement.expression.find_all(exp.Table):
            tables.add(table.name)
        for column in statement.expression.find_all(exp.Column):
            columns.add((_resolve(column, column), column.name))  # in the column's own scope
        found, spent, grouped = _counts(statement)
        counts.extend(found)
        having.extend(grouped)
        for literal in statement.expression.find_all(exp.Literal):
            if id(literal) in spent:
                continue
            if (value := _literal_value(literal)) is not None:
                literals.append(value)
        bound.extend(_bind_literals(statement))
        orderings.extend(_orderings(statement))
        has_distinct = has_distinct or any(
            select.args.get("distinct") is not None
            for select in statement.expression.find_all(exp.Select)
        )
        has_join = has_join or any(statement.expression.find_all(exp.Join))
        has_filter = has_filter or any(statement.expression.find_all(exp.Where))
        has_aggregate = has_aggregate or any(
            isinstance(node, exp.AggFunc) for node in statement.expression.walk()
        )
    return QueryGuidance(
        tables=frozenset(tables),
        columns=frozenset(columns),
        literals=tuple(_distinct(literals)),
        has_distinct=has_distinct,
        has_join=has_join,
        has_filter=has_filter,
        has_aggregate=has_aggregate,
        bound_literals=tuple(_distinct(bound)),
        orderings=tuple(dict.fromkeys(orderings)),
        counts=tuple(dict.fromkeys(counts)),
        having=tuple(dict.fromkeys(having)),
    )


def validate_read_only_query(sql: str) -> SqlStatement:
    """Return a parsed query after enforcing the SQL safety contract."""
    if not sql.strip():
        raise SqlValidationError("SQL must not be empty")

    try:
        statements = [statement for statement in sqlglot.parse(sql, read="sqlite") if statement]
    except ParseError as error:
        raise SqlValidationError(f"SQL could not be parsed: {error}") from error

    if len(statements) != 1:
        raise SqlValidationError("exactly one SQL statement is required")

    statement = statements[0]
    if not isinstance(statement, exp.Query) or isinstance(statement, exp.Values):
        raise SqlValidationError("only a single read-only SELECT statement is supported")

    prohibited = {
        "Alter",
        "Attach",
        "Command",
        "Commit",
        "Create",
        "Delete",
        "Detach",
        "Drop",
        "Insert",
        "Merge",
        "Pragma",
        "Rollback",
        "Transaction",
        "Update",
        "Use",
    }
    found = sorted({type(node).__name__ for node in statement.walk()} & prohibited)
    if found:
        raise SqlValidationError("statement contains unsupported operation(s): " + ", ".join(found))

    return SqlStatement(
        expression=statement,
        top_level_ordered=statement.args.get("order") is not None,
    )
