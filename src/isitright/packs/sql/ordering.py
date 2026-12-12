"""The reference's top-level ORDER BY, LIMIT and OFFSET, as far as the comparison needs them."""

from __future__ import annotations

from sqlglot import exp

from isitright.packs.sql.models import OrderKey

_CUTS = ("limit", "offset", "fetch")


def is_limited(expression: exp.Query) -> bool:
    """Whether the query cuts its sorted rows with LIMIT, OFFSET or FETCH."""
    return any(expression.args.get(name) is not None for name in _CUTS)


def literal_offset(expression: exp.Query) -> int | None:
    """The OFFSET as a number: 0 when there is none, None when it is not a plain number."""
    offset = expression.args.get("offset")
    if offset is None:
        return 0
    value = offset.expression
    if isinstance(value, exp.Literal) and not value.is_string and value.name.isdigit():
        return int(value.name)
    return None


def without_cut(expression: exp.Query) -> exp.Query:
    """A copy of the query with LIMIT, OFFSET and FETCH removed and its ORDER BY kept."""
    copy = expression.copy()
    for name in _CUTS:
        copy.set(name, None)
    return copy


def order_keys(expression: exp.Query) -> list[OrderKey] | None:
    """The sort keys of the top-level ORDER BY, or None when there is no ORDER BY.

    A key is resolved to a result column when it is a column number, an output alias, a column the
    query returns, or an expression equal to a returned expression. With a ``*`` in the select list
    the positions are unknown, so a column is kept by name and found among the result's columns
    when the results are compared. Anything else is an unresolved key.
    """
    order = expression.args.get("order")
    if order is None:
        return None
    projections = list(expression.selects)
    has_star = any(
        isinstance(item, exp.Star) or (isinstance(item, exp.Column) and item.is_star)
        for item in projections
    )
    keys: list[OrderKey] = []
    for item in order.expressions:
        descending = bool(item.args.get("desc"))
        target = item.this if isinstance(item, exp.Ordered) else item
        keys.append(_resolve(target, projections, has_star, descending))
    return keys


def _resolve(
    target: exp.Expression, projections: list[exp.Expression], has_star: bool, descending: bool
) -> OrderKey:
    if isinstance(target, exp.Literal) and not target.is_string and target.name.isdigit():
        position = int(target.name)
        if has_star or not 1 <= position <= len(projections):
            return OrderKey(descending=descending)
        return OrderKey(ordinal=position, descending=descending)
    if has_star:
        if isinstance(target, exp.Column):
            return OrderKey(name=target.name, descending=descending)
        return OrderKey(descending=descending)
    if isinstance(target, exp.Column) and not target.table:
        for index, projection in enumerate(projections, start=1):
            if (
                isinstance(projection, exp.Alias)
                and projection.alias.lower() == target.name.lower()
            ):
                return OrderKey(ordinal=index, descending=descending)
    matches = [
        index
        for index, projection in enumerate(projections, start=1)
        if _same_expression(_unalias(projection), target)
    ]
    if len(matches) == 1:
        return OrderKey(ordinal=matches[0], descending=descending)
    return OrderKey(descending=descending)


def _unalias(projection: exp.Expression) -> exp.Expression:
    return projection.this if isinstance(projection, exp.Alias) else projection


def _same_expression(left: exp.Expression, right: exp.Expression) -> bool:
    if isinstance(left, exp.Column) and isinstance(right, exp.Column):
        if left.name.lower() != right.name.lower():
            return False
        # a qualifier on one side only names the same column of the one table that has it
        return not (left.table and right.table) or left.table.lower() == right.table.lower()
    return left.sql().lower() == right.sql().lower()
