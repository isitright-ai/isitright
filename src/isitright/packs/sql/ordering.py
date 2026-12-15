"""The reference's top-level ORDER BY, LIMIT and OFFSET, as far as the comparison needs them.

Sort keys are resolved to result columns conservatively: only where the key is the same
expression as a returned expression (compared structurally, so a string literal or a quoted
identifier keeps its case) or an unambiguous output name. A qualified column (``t.x``) names a
source column and is never read as an output alias ``x``. A key that cannot be tied to a result
column with certainty is left unresolved; the comparison then treats a positional difference as
undecided instead of reporting it. This is not a lineage resolver.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from isitright.packs.sql.models import OrderKey

_CUTS = ("limit", "offset", "fetch")


def is_limited(expression: exp.Query) -> bool:
    """Whether the query cuts its rows with LIMIT, OFFSET or FETCH."""
    return any(expression.args.get(name) is not None for name in _CUTS)


def selection_unspecified(expression: exp.Query) -> bool:
    """A LIMIT, OFFSET or FETCH over rows with no ORDER BY: which rows come back is up to the
    engine, so a different choice is not a disagreement with the reference."""
    return is_limited(expression) and expression.args.get("order") is None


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


def query_collates(expression: exp.Expression) -> bool:
    """Whether the query names a collation anywhere (``name COLLATE NOCASE AS k ... ORDER BY k``
    sorts under it as much as ``ORDER BY name COLLATE NOCASE`` does): text sort keys are then
    compared under rules the comparison does not know."""
    return expression.find(exp.Collate) is not None


def order_keys(expression: exp.Query, dialect: str) -> list[OrderKey] | None:
    """The sort keys of the top-level ORDER BY, or None when there is no ORDER BY.

    A key is resolved to a result column when it is a column number, an unambiguous output name,
    or the same expression as exactly one returned expression. With a ``*`` in the select list
    the positions are unknown, so a plain column is kept by name and found among the result's
    columns when the results are compared (a name that occurs twice there is not found).
    """
    order = expression.args.get("order")
    if order is None:
        return None
    tree = normalize_identifiers(expression.copy(), dialect=dialect)
    assert isinstance(tree, exp.Query)
    sources = list(tree.find_all(exp.Table)) + list(tree.find_all(exp.Join))
    single = len(sources) <= 1  # a column qualifier cannot then name another source
    fold = dialect in ("sqlite", "bigquery")
    projections = list(tree.selects)
    has_star = any(
        isinstance(item, exp.Star) or (isinstance(item, exp.Column) and item.is_star)
        for item in projections
    )
    # ``SELECT * EXCEPT (a)``, ``* REPLACE (0 AS a)`` or ``* RENAME (a AS b)``: a returned name
    # no longer says which source column it was, so no key can be placed by name
    modified = any(_star_is_modified(item) for item in projections)
    keys: list[OrderKey] = []
    for item in tree.args["order"].expressions:
        descending = bool(item.args.get("desc"))
        target = item.this if isinstance(item, exp.Ordered) else item
        keys.append(
            _resolve(
                target, projections, has_star and not modified, single, fold, descending, modified
            )
        )
    return keys


def _star_is_modified(projection: exp.Expression) -> bool:
    star = projection.this if isinstance(projection, exp.Column) else projection
    return isinstance(star, exp.Star) and any(
        star.args.get(name) for name in ("except", "except_", "replace", "rename", "exclude")
    )


def _flat(expression: exp.Expression, single: bool) -> exp.Expression:
    """The expression with column qualifiers dropped when the query reads one table only (``t.a``
    and ``a`` are then one column); with several sources the qualifiers stay."""
    copy = expression.copy()
    if single:
        for column in copy.find_all(exp.Column):
            for part in ("table", "db", "catalog"):
                column.set(part, None)
    return copy


def _resolve(
    target: exp.Expression,
    projections: list[exp.Expression],
    has_star: bool,
    single: bool,
    fold: bool,
    descending: bool,
    modified_star: bool = False,
) -> OrderKey:
    unresolved = OrderKey(descending=descending)
    if modified_star:
        return unresolved
    if isinstance(target, exp.Literal) and not target.is_string and target.name.isdigit():
        position = int(target.name)
        if has_star or not 1 <= position <= len(projections):
            return unresolved
        return OrderKey(ordinal=position, descending=descending)
    qualified = isinstance(target, exp.Column) and bool(target.table)
    if has_star:
        # a qualifier that is still there names one of several sources: the result's bare column
        # names cannot say which of them it is
        if isinstance(target, exp.Column) and (not qualified or single):
            return OrderKey(name=target.name, fold_case=fold, descending=descending)
        return unresolved
    if isinstance(target, exp.Column) and not qualified:
        named = [
            index
            for index, projection in enumerate(projections, start=1)
            if isinstance(projection, exp.Alias) and projection.alias == target.name
        ]
        if named:  # a bare name that is an output alias is read as that alias, or not at all
            if len(named) == 1 and _alias_is_clear(
                target.name, projections[named[0] - 1], projections
            ):
                return OrderKey(ordinal=named[0], descending=descending)
            return unresolved
    # a qualified column is a source column, never an output alias
    wanted = _flat(target, single)
    matches = [
        index
        for index, projection in enumerate(projections, start=1)
        if _flat(_unalias(projection), single) == wanted
    ]
    if len(matches) == 1:
        return OrderKey(ordinal=matches[0], descending=descending)
    return unresolved


def _alias_is_clear(name: str, aliased: exp.Expression, projections: list[exp.Expression]) -> bool:
    """An output alias is a clear reading of a bare name in ORDER BY when no other returned
    expression reads a column of that name and the alias does not hide a column it is computed
    from (``SELECT x * 2 AS x, x AS y ... ORDER BY x`` is not)."""
    inner = _unalias(aliased)
    if not isinstance(inner, exp.Column) and any(
        column.name == name for column in inner.find_all(exp.Column)
    ):
        return False  # the alias hides a column it is computed from: two readings
    for projection in projections:
        if projection is aliased:
            continue
        for column in projection.find_all(exp.Column):
            if column.name == name:
                return False
    return True


def _unalias(projection: exp.Expression) -> exp.Expression:
    return projection.this if isinstance(projection, exp.Alias) else projection
