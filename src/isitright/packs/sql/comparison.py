"""Comparison of canonical query results under explicit report policies."""

from __future__ import annotations

import itertools
import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal, cast

from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ColumnComparisonPolicy,
    ComparisonPolicy,
    EffectiveOrdering,
    FloatComparisonMode,
    NumericPolicy,
    OrderingPolicy,
    QueryResult,
    VectorSort,
    VectorTolerance,
)
from isitright.packs.sql.results import is_error_result


class ComparisonError(ValueError):
    """Raised when a selected comparison policy is ambiguous for the results."""


UNDERDETERMINED = "reference is underdetermined on this world"


@dataclass(frozen=True, slots=True)
class CutTies:
    """Whether a tie group of the reference's sort keys is cut by its OFFSET (``start``) or by its
    LIMIT (``end``): the rows on either side of the cut have equal sort keys."""

    start: bool
    end: bool
    unknown: bool = False
    """The rows beyond the cut could not be read: nothing is known about either end."""

    def __bool__(self) -> bool:
        return self.start or self.end or self.unknown


@dataclass(frozen=True, slots=True)
class ComparisonOutcome:
    matches: bool
    difference: str | None
    ordered: bool


DifferenceKind = Literal["error", "row_count", "row_values"]


def difference_kind(
    reference: QueryResult, candidate: QueryResult, policy: ComparisonPolicy | None = None
) -> DifferenceKind | None:
    """The kind of difference between two results that do not match, by this precedence:

    1. ``error``: the candidate errors and the reference does not;
    2. ``row_count``: otherwise, the row counts differ (whatever the columns do);
    3. ``row_values``: otherwise, the values or the columns differ.

    With a ``policy`` the counts are those the comparison sees: under ``rows_as_set`` duplicate
    rows count once, and under ``by_value`` rows that differ only in the kind of a number are one
    row. Without one they are the raw row counts.

    ``None`` when the reference itself errors: whatever the candidate does, the reference cannot
    establish what the answer is, so there is no trustworthy difference to classify (two queries
    that both error, with different messages, are not a counterexample).

    Minimization keeps a smaller world only when its difference has the kind that was found. That
    is a coarse safeguard: two differences of one kind may still have different root causes.
    """
    if is_error_result(reference):
        return None
    if is_error_result(candidate):
        return "error"
    if policy is not None:
        reference, candidate = _normalized_pair(reference, candidate, policy)
    if len(reference.rows) != len(candidate.rows):
        return "row_count"
    return "row_values"


def _normalized_pair(
    reference: QueryResult,
    candidate: QueryResult,
    policy: ComparisonPolicy,
    numbers: Literal["exact", "lossy"] = "exact",
) -> tuple[QueryResult, QueryResult]:
    """The two results as the output comparison reads them: NaN or NULL as 0, booleans as
    numbers, numbers by value, duplicate rows collapsed, each only when the policy asks. Sort keys
    and ties are never read from this (NULL and 0, or two large integers, are different sort
    keys): they come from the reference as the engine returned it."""
    if policy.nan_as_zero:
        reference, candidate = _map_cells(reference, _zero_nan), _map_cells(candidate, _zero_nan)
    if policy.booleans_as_numbers:
        reference, candidate = (
            _map_cells(reference, _boolean_number),
            _map_cells(candidate, _boolean_number),
        )
    if policy.null_as_zero:
        reference, candidate = _zero_nulls(reference), _zero_nulls(candidate)
    if policy.numeric_policy is NumericPolicy.BY_VALUE:
        reference_mixed, candidate_mixed = _mixed_columns(reference, candidate, policy)
        reference = _numbers_by_value(reference, policy, reference_mixed, numbers)
        candidate = _numbers_by_value(candidate, policy, candidate_mixed, numbers)
    if policy.rows_as_set:
        reference, candidate = (
            _distinct_rows(reference, "reference"),
            _distinct_rows(candidate, "candidate"),
        )
    return reference, candidate


def compare_results(
    reference: QueryResult,
    candidate: QueryResult,
    *,
    policy: ComparisonPolicy,
    reference_has_order_by: bool = False,
    cut_ties: Callable[[], CutTies] | None = None,
) -> ComparisonOutcome:
    """Compare two query results, retaining type and duplicate semantics.

    ``cut_ties`` is called only when rows differ and the reference has a LIMIT or OFFSET, in every
    comparison mode (ordered, unordered, column vectors, a preset), to learn whether the cut leaves
    the rows it returns open: a tie group of its sort keys cut through, or (with no ORDER BY) rows
    left out. It needs the reference's rows beyond the cut, read on the engine that produced the
    results. Without it a limited reference is taken as not checked: a difference is undecided.

    Under ``by_value`` with a float tolerance, a column that holds floats and exact numbers is first
    compared exactly. If that differs and a float comparison would match, the numbers are
    equal only through a tolerance that cannot be applied to the exact ones, and the comparison is
    undecided (``ComparisonError``), never a match through lost precision.
    """
    if is_error_result(candidate) and not is_error_result(reference):
        return ComparisonOutcome(
            False,
            f"candidate errors: {candidate.rows[0][0].value}",
            resolve_ordering(policy.ordering, reference_has_order_by=reference_has_order_by)
            is EffectiveOrdering.ORDERED,
        )
    outcome = _compare(reference, candidate, policy, reference_has_order_by, cut_ties, "exact")
    if outcome.matches or not _has_mixed_numbers(reference, candidate, policy):
        return outcome
    if _compare(reference, candidate, policy, reference_has_order_by, cut_ties, "lossy").matches:
        raise ComparisonError(
            "mixed exact and floating-point numbers: the results are equal only under a "
            "tolerance that cannot be applied to the exact numbers of the same column"
        )
    return outcome


def _selection_open(policy: ComparisonPolicy, cut_ties: Callable[[], CutTies] | None) -> None:
    """Raise when the reference's LIMIT or OFFSET leaves which rows it returns open. Ignoring the
    order of the rows is not ignoring the uncertainty over which rows come back."""
    if not policy.order_limited:
        return
    cut = _cut_of(cut_ties)
    if not cut:
        return
    raise ComparisonError(UNDERDETERMINED + _selection_reason(policy, cut))


def _selection_reason(policy: ComparisonPolicy, cut: CutTies) -> str:
    if cut.unknown:
        return ": the rows beyond its LIMIT or OFFSET could not be read"
    if policy.order_keys is None:
        return ": its LIMIT or OFFSET picks rows without an ORDER BY"
    return ": its LIMIT or OFFSET cuts through a tie"


def _compare(
    reference: QueryResult,
    candidate: QueryResult,
    policy: ComparisonPolicy,
    reference_has_order_by: bool,
    cut_ties: Callable[[], CutTies] | None,
    numbers: Literal["exact", "lossy"],
) -> ComparisonOutcome:
    original = reference  # sort keys and ties are read from the reference as returned
    returned = candidate
    reference, candidate = _normalized_pair(reference, candidate, policy, numbers)
    if policy.empty_results_ignore_columns and not reference.rows and not candidate.rows:
        ordering = resolve_ordering(policy.ordering, reference_has_order_by=reference_has_order_by)
        return ComparisonOutcome(True, None, ordering is EffectiveOrdering.ORDERED)
    if (
        policy.columns is ColumnComparisonPolicy.CONTAINED
        or policy.column_vectors
        or policy.reference_columns is not None
    ):
        return _compare_vectors(
            reference, candidate, policy, reference_has_order_by, cut_ties, (original, returned)
        )
    reference_rows, candidate_rows, column_difference = _align_columns(
        reference, candidate, policy.columns
    )
    effective_ordering = resolve_ordering(
        policy.ordering,
        reference_has_order_by=reference_has_order_by,
    )
    ordered = effective_ordering is EffectiveOrdering.ORDERED

    if column_difference is not None:
        return ComparisonOutcome(
            matches=False,
            difference=column_difference,
            ordered=ordered,
        )

    if len(reference_rows) != len(candidate_rows):
        if policy.rows_as_set:
            # the number of distinct rows is not decided while the cut leaves the rows open
            _selection_open(policy, cut_ties)
        return ComparisonOutcome(
            matches=False,
            difference=(
                f"row count differs: reference={len(reference_rows)}, "
                f"candidate={len(candidate_rows)}"
            ),
            ordered=ordered,
        )

    if ordered:
        first = next(
            (
                index
                for index, (reference_row, candidate_row) in enumerate(
                    zip(reference_rows, candidate_rows, strict=True)
                )
                if not _rows_equal(reference_row, candidate_row, policy)
            ),
            None,
        )
        if first is None:
            return ComparisonOutcome(matches=True, difference=None, ordered=True)
        if policy.order_keys is None:  # ordered was asked for and the reference has no ORDER BY
            _selection_open(policy, cut_ties)
            return ComparisonOutcome(False, f"ordered row {first} differs", True)
        return _compare_tie_groups(
            original, reference_rows, candidate_rows, policy, cut_ties=cut_ties
        )

    if _unordered_rows_match(reference_rows, candidate_rows, policy):
        return ComparisonOutcome(matches=True, difference=None, ordered=False)
    _selection_open(policy, cut_ties)
    return ComparisonOutcome(
        matches=False,
        difference="unordered row multiset differs",
        ordered=False,
    )


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _ascii_lower(name: str) -> str:
    """Case folding of the ASCII letters only: SQLite compares identifiers that way (``"Ä"`` and
    ``"ä"`` are two columns), and a name that is not ASCII is found only by its exact spelling."""
    return name.translate(_ASCII_LOWER)


def _key_indexes(policy: ComparisonPolicy, result: QueryResult) -> list[int] | None:
    """The positions of the reference's sort keys among the result's columns, or None when a key
    cannot be found there."""
    assert policy.order_keys is not None
    columns = [column.name for column in result.columns]
    indexes: list[int] = []
    for key in policy.order_keys:
        if key.ordinal is not None:
            index = key.ordinal - 1
            if not 0 <= index < len(columns):
                return None
        elif key.name is not None:
            wanted = _ascii_lower(key.name) if key.fold_case else key.name
            found = [
                i
                for i, name in enumerate(columns)
                if (_ascii_lower(name) if key.fold_case else name) == wanted
            ]
            if len(found) != 1:
                return None
            index = found[0]
        else:
            return None
        indexes.append(index)
    return indexes


def _tie_key(cell: CanonicalValue) -> object:
    """What decides whether two sort keys tie. Exact, never a tolerance (a tolerance is not
    transitive and the engine's sort has none): numbers by exact value across kinds, NULL with
    NULL, text by its exact characters. That is the documented default of SQLite (BINARY),
    PostgreSQL (deterministic collations) and DuckDB (BINARY), and of BigQuery without a
    collation; see ``docs/sql/index.md`` for the vendor pages (fetched 2026-12-12). It is assumed
    only where the collation is established: a native engine that isitright does not control,
    and any collation named in the query or a table, count as unknown, and text under an unknown
    collation is not read at all (see ``_text_keys_under_unknown_collation``)."""
    kind = cell.kind
    value = cell.value
    if kind is CanonicalValueKind.NULL:
        return ("null",)
    if kind in (CanonicalValueKind.INTEGER, CanonicalValueKind.DECIMAL, CanonicalValueKind.FLOAT):
        try:
            number = Decimal(cast(float | int | str, value))
        except InvalidOperation:
            return ("text", str(value))
        if number.is_nan():
            return ("nan",)
        return ("number", number)
    if kind is CanonicalValueKind.TEXT:
        return ("text", str(value))
    return (kind, _nested_key(value))


def _same_keys(left: list[CanonicalValue], right: list[CanonicalValue]) -> bool:
    return [_tie_key(cell) for cell in left] == [_tie_key(cell) for cell in right]


def _text_keys_under_unknown_collation(
    policy: ComparisonPolicy, reference: QueryResult, indexes: list[int]
) -> bool:
    """Whether a sort key of the reference is text that may be ordered and tied under a collation
    the comparison does not know. Then nothing that depends on how those keys order or tie (which
    row a LIMIT keeps, where a tie ends, in what order the rows come) can be decided, and no
    emulation of case, accent or punctuation rules is attempted: it would be a guess."""
    return policy.collation_unknown and any(
        row[i].kind is CanonicalValueKind.TEXT for row in reference.rows for i in indexes
    )


def _cut_of(cut_ties: Callable[[], CutTies] | None) -> CutTies:
    """The cut, read when needed; without a reader it is unknown (a cut tie is never assumed
    clean)."""
    if cut_ties is None:
        return CutTies(False, False, unknown=True)
    return cut_ties()


def _tie_groups(original: QueryResult, indexes: list[int]) -> list[tuple[int, int]]:
    """The runs of rows of the reference, as it was returned, that have equal sort keys."""
    rows = original.rows
    groups: list[tuple[int, int]] = []
    start = 0
    while start < len(rows):
        end = start + 1
        first = [rows[start][i] for i in indexes]
        while end < len(rows) and _same_keys(first, [rows[end][i] for i in indexes]):
            end += 1
        groups.append((start, end))
        start = end
    return groups


def _compare_tie_groups(
    original: QueryResult,
    reference_rows: list[list[CanonicalValue]],
    candidate_rows: list[list[CanonicalValue]],
    policy: ComparisonPolicy,
    *,
    cut_ties: Callable[[], CutTies] | None,
) -> ComparisonOutcome:
    """Ordered rows that differ by position: compare them by tie group of the reference's sort
    keys. Rows must agree in order across groups of distinct keys and as a multiset inside a group
    of equal keys. A difference that sits only in a group the reference's LIMIT or OFFSET cuts
    through, or any difference when the keys cannot be found in the result, is not a counterexample
    (the reference does not decide which rows it returns): ``ComparisonError``. Text keys under a
    collation the comparison does not know fall back to comparing the rows as a multiset. The
    groups come
    from ``original``, the reference as the engine returned it (NULL and 0 are different keys
    whatever ``null_as_zero`` does to the output); the rows compared are the normalized ones."""
    indexes = _key_indexes(policy, original)
    if indexes is None:
        raise ComparisonError(UNDERDETERMINED + ": its sort keys are not among its result columns")
    if _text_keys_under_unknown_collation(policy, original, indexes):
        # The rows differ by position. Whether that is an order error, a tie, or a different
        # selection depends on the collation. The rows themselves do not: a different multiset
        # is a difference whatever the order, unless a LIMIT kept rows by that order.
        if _unordered_rows_match(reference_rows, candidate_rows, policy):
            raise ComparisonError(
                UNDERDETERMINED + ": the rows differ only in an order that depends on a collation "
                "not known to the comparison"
            )
        if policy.order_limited:
            raise ComparisonError(
                UNDERDETERMINED + ": which rows its LIMIT or OFFSET keeps depends on a collation "
                "not known to the comparison"
            )
        return ComparisonOutcome(False, "unordered row multiset differs", True)
    groups = _tie_groups(original, indexes)
    different = _different_groups(groups, reference_rows, candidate_rows, policy)
    if not different:
        return ComparisonOutcome(matches=True, difference=None, ordered=True)
    undecided: set[tuple[int, int]] = set()
    cut = CutTies(False, False)
    if policy.order_limited and groups:
        cut = _cut_of(cut_ties)
        if cut.start or cut.unknown:
            undecided.add(groups[0])
        if cut.end or cut.unknown:
            undecided.add(groups[-1])
    decided = [group for group in different if group not in undecided]
    if not decided:
        raise ComparisonError(UNDERDETERMINED + _selection_reason(policy, cut))
    low, high = decided[0]
    detail = "" if high - low == 1 else f" (a group of {high - low} rows with equal sort keys)"
    return ComparisonOutcome(False, f"ordered row {low} differs{detail}", True)


def _different_groups(
    groups: list[tuple[int, int]],
    reference_rows: list[list[CanonicalValue]],
    candidate_rows: list[list[CanonicalValue]],
    policy: ComparisonPolicy,
) -> list[tuple[int, int]]:
    return [
        (low, high)
        for low, high in groups
        if not _unordered_rows_match(reference_rows[low:high], candidate_rows[low:high], policy)
    ]


def cut_ties_of(policy: ComparisonPolicy, reference: QueryResult, full: QueryResult) -> CutTies:
    """Whether the reference's OFFSET or LIMIT cuts a tie group, from the same query's result
    without them, read on the engine whose results are compared. With no ORDER BY the cut is
    "tied" whenever it leaves rows out (which rows come back is then not decided). Anything that
    cannot be read is unknown."""
    unknown = CutTies(False, False, unknown=True)
    if is_error_result(full) or is_error_result(reference):
        return unknown
    if policy.order_keys is None:
        left_out = len(full.rows) != len(reference.rows)
        return CutTies(left_out, left_out)
    if not reference.rows:
        return CutTies(False, False)
    indexes = _key_indexes(policy, full)
    offset = policy.order_offset
    if indexes is None or offset is None:
        return unknown
    keys = [[row[i] for i in indexes] for row in full.rows]
    end = offset + len(reference.rows)
    if _text_keys_under_unknown_collation(policy, full, indexes):
        return unknown  # where a tie ends depends on a collation that is not known
    at_start = 0 < offset < len(keys) and _same_keys(keys[offset - 1], keys[offset])
    at_end = 0 < end < len(keys) and _same_keys(keys[end - 1], keys[end])
    return CutTies(at_start, at_end)


def _distinct_rows(result: QueryResult, side: str) -> QueryResult:
    """The rows once each, in first-seen order (cells that equal nothing, like NaN, stay apart)."""
    seen: set[tuple[object, ...]] = set()
    rows: list[list[CanonicalValue]] = []
    serial = 0
    for row in result.rows:
        key = []
        for cell in row:
            serial += 1
            key.append(_exact_key(cell, side, serial))
        if (marker := tuple(key)) not in seen:
            seen.add(marker)
            rows.append(row)
    return QueryResult(columns=result.columns, rows=rows)


def _tolerant(policy: ComparisonPolicy) -> bool:
    """Whether floats compare under a tolerance (a mode that allows one, with one that is set)."""
    return policy.float_mode is not FloatComparisonMode.EXACT and (
        policy.float_relative_tolerance > 0 or policy.float_absolute_tolerance > 0
    )


Mixed = tuple[set[int] | None, set[int] | None]


def _mixed_columns(
    reference: QueryResult, candidate: QueryResult, policy: ComparisonPolicy
) -> Mixed:
    """The columns of each result that hold a float and an exact number (an integer or a decimal),
    over both results, when a tolerance is in play; ``None`` stands for every column (the policy
    keeps neither positions nor names, so a mixed column cannot be named). A column is the same
    column in both results by position, or by name under ``by_name``."""
    nothing: Mixed = (set(), set())
    if policy.numeric_policy is not NumericPolicy.BY_VALUE or not _tolerant(policy):
        return nothing
    if policy.columns is ColumnComparisonPolicy.BY_NAME:
        wanted = [c.name for c in reference.columns]
        got = [c.name for c in candidate.columns]
        if len(set(wanted)) != len(wanted) or len(set(got)) != len(got):
            return (None, None)
        # pair the candidate's columns with the reference's by name; a name that has no partner
        # is compared with nothing (the column comparison will say so)
        partner = {got.index(name): i for i, name in enumerate(wanted) if name in got}
    else:
        partner = {i: i for i in range(max(len(reference.columns), len(candidate.columns)))}
        if policy.columns not in (
            ColumnComparisonPolicy.POSITIONAL,
            ColumnComparisonPolicy.NAMES_AND_POSITIONS,
        ):
            return _any_mixed(reference, candidate)
    floats: set[int] = set()
    exact: set[int] = set()
    for result, side in ((reference, False), (candidate, True)):
        for row in result.rows:
            for i, cell in enumerate(row):
                if side and i not in partner:
                    continue
                key = partner[i] if side else i
                if cell.kind is CanonicalValueKind.FLOAT:
                    floats.add(key)
                elif cell.kind in (CanonicalValueKind.INTEGER, CanonicalValueKind.DECIMAL):
                    exact.add(key)
    mixed = floats & exact
    if not mixed:
        return nothing
    return (mixed, {c for c, r in partner.items() if r in mixed})


def _any_mixed(reference: QueryResult, candidate: QueryResult) -> Mixed:
    """Policies that keep neither positions nor names: any float beside an exact number anywhere
    makes every column suspect."""
    has_float = has_exact = False
    for result in (reference, candidate):
        for row in result.rows:
            for cell in row:
                has_float = has_float or cell.kind is CanonicalValueKind.FLOAT
                has_exact = has_exact or cell.kind in (
                    CanonicalValueKind.INTEGER,
                    CanonicalValueKind.DECIMAL,
                )
    return (None, None) if has_float and has_exact else (set(), set())


def _has_mixed_numbers(
    reference: QueryResult, candidate: QueryResult, policy: ComparisonPolicy
) -> bool:
    ref, cand = _mixed_columns(reference, candidate, policy)
    return ref is None or cand is None or bool(ref) or bool(cand)


def _numbers_by_value(
    result: QueryResult,
    policy: ComparisonPolicy,
    mixed: set[int] | None,
    numbers: Literal["exact", "lossy"],
) -> QueryResult:
    """The ``by_value`` numeric policy, for one result. Every integer and decimal is an exact
    decimal, and so is a float when no tolerance applies (the exact value of its bits), so large
    identifiers and long decimals differ from their neighbors. Floats compared with floats keep
    the tolerance. A column that holds both floats and exact numbers is written as exact decimals
    (``exact``) and, only to learn whether a match would depend on lost precision, as floats
    (``lossy``). Booleans and text are never numbers."""
    tolerant = _tolerant(policy)
    rows: list[list[CanonicalValue]] = []
    for row in result.rows:
        out: list[CanonicalValue] = []
        for i, cell in enumerate(row):
            in_mixed = mixed is None or i in mixed
            if tolerant and cell.kind is CanonicalValueKind.FLOAT and not in_mixed:
                out.append(cell)  # floats among floats: the tolerance applies
            else:
                out.append(_by_value_cell(cell, as_float=in_mixed and numbers == "lossy"))
        rows.append(out)
    return QueryResult(columns=result.columns, rows=rows)


def _by_value_cell(cell: CanonicalValue, *, as_float: bool) -> CanonicalValue:
    kind = cell.kind
    if kind not in (
        CanonicalValueKind.INTEGER,
        CanonicalValueKind.DECIMAL,
        CanonicalValueKind.FLOAT,
    ):
        return cell
    try:
        if as_float:
            return CanonicalValue(
                kind=CanonicalValueKind.FLOAT, value=float(cast(float | int | str, cell.value))
            )
        number = Decimal(cast(float | int | str, cell.value))
    except (ValueError, OverflowError, InvalidOperation):
        return cell
    if not number.is_finite():
        # no decimal form is kept for these: a decimal and a float one are the same number
        return CanonicalValue(
            kind=CanonicalValueKind.FLOAT,
            value=float("nan") if number.is_nan() else float(number),
        )
    return CanonicalValue(kind=CanonicalValueKind.DECIMAL, value=format(number, "f"))


def _unordered_rows_match(
    reference_rows: list[list[CanonicalValue]],
    candidate_rows: list[list[CanonicalValue]],
    policy: ComparisonPolicy,
) -> bool:
    """Whether the rows match as multisets under the policy.

    Rows are grouped by everything that must be exactly equal: every non-float cell, and every
    float cell too when the policy compares floats exactly. A reference row can only match a
    candidate row of the same group, so the groups are counted (a counted multiset) and only the
    float cells of a group are matched with a tolerance. Within a group, equal float parts are one
    class with a count, and the classes are matched by an iterative maximum flow, so the result
    does not depend on the order of the rows and no recursion is used.
    """
    reference_groups = _group_rows(reference_rows, policy, "reference")
    candidate_groups = _group_rows(candidate_rows, policy, "candidate")
    if reference_groups.keys() != candidate_groups.keys():
        return False
    for key, reference_floats in reference_groups.items():
        candidate_floats = candidate_groups[key]
        if len(reference_floats) != len(candidate_floats):
            return False
        if not reference_floats[0]:
            continue  # no float cells to compare: equal groups of equal size match
        if not _floats_match(reference_floats, candidate_floats, policy):
            return False
    return True


_NEVER_EQUAL = object()


def _exact_key(value: CanonicalValue, side: str, serial: int) -> object:
    """A hashable key that is equal for two cells exactly when `_values_equal` says so, for a cell
    that is not compared with a tolerance. A NaN has the key of every other NaN of its kind. A
    decimal that cannot be read equals nothing and gets a key no other cell has."""
    kind = value.kind
    raw = value.value
    if kind is CanonicalValueKind.DECIMAL:
        try:
            number = Decimal(cast(str, raw))
        except InvalidOperation:
            return (kind, _NEVER_EQUAL, side, serial)
        if number.is_nan():
            return (kind, "NaN")
        return (kind, number)  # equal decimals hash alike (1.0 and 1.00)
    if kind is CanonicalValueKind.FLOAT:
        as_float = float(cast(float, raw))
        if math.isnan(as_float):
            return (kind, "NaN")
        return (kind, as_float)
    return (kind, _nested_key(raw))


def _nested_key(value: object) -> object:
    """A hashable key for a JSON value that is equal exactly when Python's ``==`` is, which is what
    the ordered comparison uses for these kinds: [1] and [1.0], {"n": 2} and {"n": 2.0}, and [True]
    and [1] are equal, and the key order of an object does not matter. One NaN equals another."""
    if isinstance(value, float) and math.isnan(value):
        return ("nan",)
    if isinstance(value, list):
        return ("list", tuple(_nested_key(item) for item in value))
    if isinstance(value, dict):
        return ("dict", frozenset((key, _nested_key(item)) for key, item in value.items()))
    return value


def _group_rows(
    rows: list[list[CanonicalValue]], policy: ComparisonPolicy, side: str
) -> dict[tuple[object, ...], list[tuple[float, ...]]]:
    """Group rows by their exactly-compared cells. Each group lists the float parts of its rows
    (empty tuples when the policy compares floats exactly)."""
    tolerant = policy.float_mode is not FloatComparisonMode.EXACT
    groups: dict[tuple[object, ...], list[tuple[float, ...]]] = {}
    serial = 0
    for row in rows:
        key: list[object] = []
        floats: list[float] = []
        for cell in row:
            serial += 1
            if (
                tolerant
                and cell.kind is CanonicalValueKind.FLOAT
                and not math.isnan(float(cast(float, cell.value)))
            ):
                key.append((cell.kind, "within tolerance"))
                floats.append(float(cast(float, cell.value)))
            else:
                key.append(_exact_key(cell, side, serial))
        groups.setdefault(tuple(key), []).append(tuple(floats))
    return groups


def _floats_close(left: float, right: float, policy: ComparisonPolicy) -> bool:
    return math.isclose(
        left,
        right,
        rel_tol=policy.float_relative_tolerance,
        abs_tol=policy.float_absolute_tolerance,
    )


def _window(value: float, policy: ComparisonPolicy) -> float | None:
    """A distance that every float close to ``value`` lies within, or None when there is no bound.

    ``isclose`` holds when |a - b| <= max(rel * max(|a|, |b|), abs). Take the b with the larger
    magnitude: |b| <= |a| + |a - b|, so for rel < 1 the distance is at most rel * |a| / (1 - rel),
    or abs. The bound is widened a little so rounding cannot exclude a close value; the candidates
    inside the window are still checked with ``isclose`` itself.
    """
    rel = policy.float_relative_tolerance
    if rel >= 1.0:
        return None
    reach = max(rel * abs(value) / (1.0 - rel), policy.float_absolute_tolerance)
    return reach * (1.0 + 1e-9) + 1e-300


def _floats_match(
    reference: list[tuple[float, ...]],
    candidate: list[tuple[float, ...]],
    policy: ComparisonPolicy,
) -> bool:
    """Whether the float parts of two equally sized groups of rows can be paired one to one, every
    pair within the tolerance in every position.

    Equal float parts are one class with a count. Each reference class looks only at the candidate
    classes whose first float lies in a window around its own (found by bisection on the sorted
    first floats), so the work does not grow with the product of the two sides. Equal classes are
    paired first; what is left is paired by shortest augmenting paths, one at a time, which does not
    use recursion. This decides the same question as a maximum flow over every close pair.
    """
    reference_classes = Counter(reference)
    candidate_classes = Counter(candidate)
    reference_keys = list(reference_classes)
    candidate_keys = list(candidate_classes)
    supply = [reference_classes[key] for key in reference_keys]
    demand = [candidate_classes[key] for key in candidate_keys]
    if sum(supply) != sum(demand):
        return False

    # candidate classes that can match something, ordered by their first float (rows reach this
    # without NaN: it is grouped as an exact value; a NaN tuple given here matches nothing)
    order = sorted(
        (j for j, key in enumerate(candidate_keys) if not any(math.isnan(x) for x in key)),
        key=lambda j: candidate_keys[j][0] if candidate_keys[j] else 0.0,
    )
    firsts = [candidate_keys[j][0] if candidate_keys[j] else 0.0 for j in order]
    edge_cache: dict[int, list[int]] = {}

    def edges(i: int) -> list[int]:
        cached = edge_cache.get(i)
        if cached is not None:
            return cached
        row = reference_keys[i]
        found: list[int] = []
        if not any(math.isnan(x) for x in row):
            if not row:
                low, high = 0, len(order)
            else:
                first = row[0]
                reach = _window(first, policy) if math.isfinite(first) else 0.0
                if reach is None:
                    low, high = 0, len(order)
                else:
                    low = bisect_left(firsts, first - reach)
                    high = bisect_right(firsts, first + reach)
            for position in range(low, high):
                j = order[position]
                other = candidate_keys[j]
                if all(_floats_close(a, b, policy) for a, b in zip(row, other, strict=True)):
                    found.append(j)
        edge_cache[i] = found
        return found

    flow: dict[tuple[int, int], int] = {}
    matched_to: list[dict[int, int]] = [{} for _ in candidate_keys]  # j -> {i: units}
    left = list(supply)
    free = list(demand)

    def push(i: int, j: int, units: int) -> None:
        flow[(i, j)] = flow.get((i, j), 0) + units
        matched_to[j][i] = matched_to[j].get(i, 0) + units

    # pair equal classes first (a class equals itself unless it holds a NaN)
    index_of = {key: j for j, key in enumerate(candidate_keys)}
    for i, key in enumerate(reference_keys):
        j = index_of.get(key)
        if j is not None and not any(math.isnan(x) for x in key):
            units = min(left[i], free[j])
            if units:
                push(i, j, units)
                left[i] -= units
                free[j] -= units

    for start in range(len(reference_keys)):
        while left[start] > 0:
            if not _augment(start, left, free, edges, flow, matched_to):
                return False
    return True


def _augment(
    start: int,
    left: list[int],
    free: list[int],
    edges: Callable[[int], list[int]],
    flow: dict[tuple[int, int], int],
    matched_to: list[dict[int, int]],
) -> bool:
    """Find one shortest augmenting path from reference class ``start`` (which still has units to
    place) to a candidate class with a free unit, alternating over unused and used pairs, and push
    the largest amount it can carry. Returns False when there is none."""
    # nodes are ("r", i) or ("c", j); parent links rebuild the path
    parent: dict[tuple[str, int], tuple[str, int] | None] = {("r", start): None}
    queue: deque[tuple[str, int]] = deque([("r", start)])
    end: int | None = None
    while queue and end is None:
        kind, index = queue.popleft()
        if kind == "r":
            for j in edges(index):
                reached = ("c", j)
                if reached in parent:
                    continue
                parent[reached] = (kind, index)
                if free[j] > 0:
                    end = j
                    break
                queue.append(reached)
        else:
            for i in matched_to[index]:
                taken = ("r", i)
                if taken not in parent and matched_to[index][i] > 0:
                    parent[taken] = (kind, index)
                    queue.append(taken)
    if end is None:
        return False
    # the amount: what the start still has, what the end still has, and the flow taken back
    amount = min(left[start], free[end])
    node: tuple[str, int] | None = ("c", end)
    while node is not None and parent[node] is not None:
        before = parent[node]
        assert before is not None
        if node[0] == "r":  # a step back along a used pair: from candidate ``before`` to ref node
            amount = min(amount, matched_to[before[1]][node[1]])
        node = before
    node = ("c", end)
    while parent[node] is not None:
        before = parent[node]
        assert before is not None
        if node[0] == "c":  # forward: reference class ``before`` -> candidate class node
            flow[(before[1], node[1])] = flow.get((before[1], node[1]), 0) + amount
            matched_to[node[1]][before[1]] = matched_to[node[1]].get(before[1], 0) + amount
        else:  # backward: candidate class ``before`` gives back to reference class node
            flow[(node[1], before[1])] -= amount
            matched_to[before[1]][node[1]] -= amount
        node = before
    left[start] -= amount
    free[end] -= amount
    return True


def _align_columns(
    reference: QueryResult,
    candidate: QueryResult,
    policy: ColumnComparisonPolicy,
) -> tuple[list[list[CanonicalValue]], list[list[CanonicalValue]], str | None]:
    reference_names = [column.name for column in reference.columns]
    candidate_names = [column.name for column in candidate.columns]
    if len(reference_names) != len(candidate_names):
        return (
            reference.rows,
            candidate.rows,
            f"column count differs: reference={len(reference_names)}, "
            f"candidate={len(candidate_names)}",
        )

    if policy is ColumnComparisonPolicy.POSITIONAL:
        return reference.rows, candidate.rows, None
    if policy is ColumnComparisonPolicy.NAMES_AND_POSITIONS:
        if reference_names != candidate_names:
            return reference.rows, candidate.rows, "column names or positions differ"
        return reference.rows, candidate.rows, None

    if len(set(reference_names)) != len(reference_names) or len(set(candidate_names)) != len(
        candidate_names
    ):
        raise ComparisonError("by_name comparison requires unique result column names")
    if set(reference_names) != set(candidate_names):
        return reference.rows, candidate.rows, "column names differ"
    candidate_indexes = [candidate_names.index(name) for name in reference_names]
    aligned_candidate = [[row[index] for index in candidate_indexes] for row in candidate.rows]
    return reference.rows, aligned_candidate, None


def resolve_ordering(
    ordering: OrderingPolicy,
    *,
    reference_has_order_by: bool,
) -> EffectiveOrdering:
    """Resolve ordering, using only the reference query as AUTO's contract."""
    if ordering is OrderingPolicy.ORDERED:
        return EffectiveOrdering.ORDERED
    if ordering is OrderingPolicy.UNORDERED:
        return EffectiveOrdering.UNORDERED
    if reference_has_order_by:
        return EffectiveOrdering.ORDERED
    return EffectiveOrdering.UNORDERED


def _rows_equal(
    reference: list[CanonicalValue],
    candidate: list[CanonicalValue],
    policy: ComparisonPolicy,
) -> bool:
    return len(reference) == len(candidate) and all(
        _values_equal(left, right, policy) for left, right in zip(reference, candidate, strict=True)
    )


def _values_equal(
    reference: CanonicalValue,
    candidate: CanonicalValue,
    policy: ComparisonPolicy,
) -> bool:
    if reference.kind is not candidate.kind:
        return False
    if reference.kind is CanonicalValueKind.DECIMAL:
        try:
            left = Decimal(cast(str, reference.value))
            right = Decimal(cast(str, candidate.value))
        except InvalidOperation:
            return False
        if left.is_nan() or right.is_nan():
            return left.is_nan() and right.is_nan()
        return left == right
    if reference.kind is CanonicalValueKind.JSON:
        return _nested_key(reference.value) == _nested_key(candidate.value)
    if reference.kind is not CanonicalValueKind.FLOAT:
        return reference.value == candidate.value
    reference_float = cast(float, reference.value)
    candidate_float = cast(float, candidate.value)
    # two observed NaNs are the same observation (this is not the SQL expression NaN = NaN)
    if math.isnan(reference_float) or math.isnan(candidate_float):
        return math.isnan(reference_float) and math.isnan(candidate_float)
    if policy.float_mode is FloatComparisonMode.EXACT:
        return reference_float == candidate_float
    return math.isclose(
        reference_float,
        candidate_float,
        rel_tol=policy.float_relative_tolerance,
        abs_tol=policy.float_absolute_tolerance,
    )


# --- benchmark-style comparison: columns as vectors ----------------------------------------------

_NUMERIC = (CanonicalValueKind.INTEGER, CanonicalValueKind.FLOAT, CanonicalValueKind.DECIMAL)


def _zero_nulls(result: QueryResult) -> QueryResult:
    zero = CanonicalValue(kind=CanonicalValueKind.INTEGER, value=0)
    rows = [
        [zero if cell.kind is CanonicalValueKind.NULL else cell for cell in row]
        for row in result.rows
    ]
    return QueryResult(columns=result.columns, rows=rows)


_PLAIN_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?")
_TEXT_LIKE = (
    CanonicalValueKind.TEXT,
    CanonicalValueKind.DATE,
    CanonicalValueKind.TIME,
    CanonicalValueKind.DATETIME,
)


def _number(value: CanonicalValue) -> float | None:
    """A number, or text that reads as a plain number: the benchmark writes both results to CSV
    and reads them back, so the text ``2012`` and the integer 2012 are the same value there."""
    if value.kind in _NUMERIC:
        return float(cast(str | int | float, value.value))
    if value.kind is CanonicalValueKind.TEXT and _PLAIN_NUMBER.fullmatch(str(value.value).strip()):
        return float(str(value.value))
    return None


def _sort_key(value: CanonicalValue) -> tuple[int, float, str]:
    number = _number(value)
    if number is not None:
        # a NaN is unordered: give it its own place so that both columns sort alike
        return (3, 0.0, "") if math.isnan(number) else (0, number, "")
    return (2 if value.kind is CanonicalValueKind.NULL else 1, 0.0, str(value.value))


def _columns_of(result: QueryResult) -> list[list[CanonicalValue]]:
    width = len(result.columns)
    return [[row[i] for row in result.rows] for i in range(width)]


def _map_cells(
    result: QueryResult, change: Callable[[CanonicalValue], CanonicalValue]
) -> QueryResult:
    rows = [[change(cell) for cell in row] for row in result.rows]
    return QueryResult(columns=result.columns, rows=rows)


def _is_nan(cell: CanonicalValue) -> bool:
    """A numeric NaN: a float or a decimal that is not a number. Text is never one."""
    if cell.kind is CanonicalValueKind.FLOAT:
        return math.isnan(float(cast(float, cell.value)))
    if cell.kind is CanonicalValueKind.DECIMAL:
        try:
            return Decimal(cast(str, cell.value)).is_nan()
        except InvalidOperation:
            return False
    return False


def _zero_nan(cell: CanonicalValue) -> CanonicalValue:
    """A NaN as the zero of its own kind: under the strict numeric policy a float NaN then equals
    the float 0.0, as the kinds of the column require."""
    if not _is_nan(cell):
        return cell
    value: float | str = 0.0 if cell.kind is CanonicalValueKind.FLOAT else "0"
    return CanonicalValue(kind=cell.kind, value=value, engine_type=cell.engine_type)


def _boolean_number(cell: CanonicalValue) -> CanonicalValue:
    if cell.kind is not CanonicalValueKind.BOOLEAN:
        return cell
    return CanonicalValue(kind=CanonicalValueKind.INTEGER, value=int(bool(cell.value)))


def _sort_texts(column: list[CanonicalValue], policy: ComparisonPolicy) -> list[tuple[int, str]]:
    """The keys of ``VectorSort.TEXT``, from the column as the engine returned it: ``str`` of each
    value as the Spider 2.0 evaluator holds it after writing the result to CSV and reading it
    back. A column of numbers with a float, a decimal or a missing value is read as floats, so 5
    is ``5.0`` there; a column that also holds other values keeps each number as written. A NULL
    or NaN that the policy counts as 0 is ``0``. pandas' other type inference (text ``true``,
    ``NA``) is not reproduced."""
    zeroed = [
        (cell.kind is CanonicalValueKind.NULL and policy.null_as_zero)
        or (policy.nan_as_zero and _is_nan(cell))
        for cell in column
    ]
    other = any(
        cell.kind is not CanonicalValueKind.NULL and not _is_nan(cell) and _number(cell) is None
        for cell in column
    )
    floating = not other and any(
        cell.kind in (CanonicalValueKind.NULL, CanonicalValueKind.FLOAT, CanonicalValueKind.DECIMAL)
        or (cell.kind is CanonicalValueKind.TEXT and set(str(cell.value)) & set(".eE"))
        for cell in column
    )
    keys: list[tuple[int, str]] = []
    for cell, zero in zip(column, zeroed, strict=True):
        if zero:
            keys.append((0, "0"))
        elif cell.kind is CanonicalValueKind.NULL:
            keys.append((1, ""))  # a NULL that stays NULL sorts last
        else:
            number = _number(cell)
            if number is None or (other and cell.kind is not CanonicalValueKind.FLOAT):
                keys.append((0, str(cell.value)))
            elif floating or other:
                keys.append((0, repr(number)))
            else:
                keys.append((0, str(int(cast(str | int, cell.value)))))
    return keys


def _sorted_vector(
    vector: list[CanonicalValue], returned: list[CanonicalValue], policy: ComparisonPolicy
) -> list[CanonicalValue]:
    """An unordered column in the order it is compared in. ``returned`` is the same column before
    any normalization, which is what the text sort reads."""
    if policy.vector_sort is VectorSort.NUMERIC:
        return sorted(vector, key=_sort_key)
    keys = _sort_texts(returned, policy)
    return [vector[i] for i in sorted(range(len(vector)), key=keys.__getitem__)]


def _vector_values_equal(
    left: CanonicalValue, right: CanonicalValue, policy: ComparisonPolicy
) -> bool:
    if left.kind is CanonicalValueKind.NULL and right.kind is CanonicalValueKind.NULL:
        return True
    a, b = _number(left), _number(right)
    if a is not None and b is not None:
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        relative = (
            policy.float_relative_tolerance
            if policy.vector_tolerance is VectorTolerance.ISCLOSE
            else 0.0
        )
        return math.isclose(a, b, rel_tol=relative, abs_tol=policy.float_absolute_tolerance)
    if left.kind in _TEXT_LIKE and right.kind in _TEXT_LIKE:  # a date and its text are the same
        return str(left.value) == str(right.value)
    return left.kind is right.kind and _nested_key(left.value) == _nested_key(right.value)


def _vectors_match(
    left: list[CanonicalValue], right: list[CanonicalValue], policy: ComparisonPolicy
) -> bool:
    return len(left) == len(right) and all(
        _vector_values_equal(a, b, policy) for a, b in zip(left, right, strict=True)
    )


def _order_is_ambiguous(
    reference: QueryResult, policy: ComparisonPolicy, cut_ties: Callable[[], CutTies] | None
) -> bool:  # ``reference`` is the reference as the engine returned it
    """Whether the reference's own order leaves room: a sort key that cannot be read from its
    result, two rows with equal keys, or a LIMIT or OFFSET that cuts a tie. Vectors are compared
    by position, so in that case a positional difference decides nothing."""
    if policy.order_keys is None:
        return False  # no ORDER BY was resolved: ordered was asked for, and means position
    indexes = _key_indexes(policy, reference)
    if indexes is None or _text_keys_under_unknown_collation(policy, reference, indexes):
        return True
    keys = [[row[i] for i in indexes] for row in reference.rows]
    if any(_same_keys(a, b) for a, b in itertools.pairwise(keys)):
        return True
    return bool(policy.order_limited and _cut_of(cut_ties))


def _compare_vectors(
    reference: QueryResult,
    candidate: QueryResult,
    policy: ComparisonPolicy,
    reference_has_order_by: bool,
    cut_ties: Callable[[], CutTies] | None = None,
    returned: tuple[QueryResult, QueryResult] | None = None,
) -> ComparisonOutcome:
    """Each reference column must equal a candidate column (any position if ``contained``, the
    same position otherwise); an unordered comparison sorts every column on its own."""
    ordered = resolve_ordering(policy.ordering, reference_has_order_by=reference_has_order_by) is (
        EffectiveOrdering.ORDERED
    )
    original, unchanged = returned or (reference, candidate)
    wanted, got = _columns_of(reference), _columns_of(candidate)
    wanted_returned, got_returned = _columns_of(original), _columns_of(unchanged)
    if policy.reference_columns is not None:
        if any(not 0 <= i < len(wanted) for i in policy.reference_columns):
            raise ComparisonError(
                f"reference_columns {policy.reference_columns} do not fit the reference's "
                f"{len(wanted)} columns"
            )
        wanted = [wanted[i] for i in policy.reference_columns]
        wanted_returned = [wanted_returned[i] for i in policy.reference_columns]
        names = [reference.columns[i].name for i in policy.reference_columns]
    else:
        names = [column.name for column in reference.columns]
    contained = (
        policy.columns is ColumnComparisonPolicy.CONTAINED or policy.reference_columns is not None
    )
    if not contained and len(wanted) != len(got):
        return ComparisonOutcome(
            False,
            f"column count differs: reference={len(wanted)}, candidate={len(got)}",
            ordered,
        )
    if len(reference.rows) != len(candidate.rows):
        return ComparisonOutcome(
            False,
            f"row count differs: reference={len(reference.rows)}, candidate={len(candidate.rows)}",
            ordered,
        )
    if not ordered:
        wanted = [
            _sorted_vector(vector, before, policy)
            for vector, before in zip(wanted, wanted_returned, strict=True)
        ]
        got = [
            _sorted_vector(vector, before, policy)
            for vector, before in zip(got, got_returned, strict=True)
        ]
    for index, vector in enumerate(wanted):
        pool = got if contained else [got[index]]
        if not any(_vectors_match(vector, other, policy) for other in pool):
            candidate_names = ", ".join(column.name for column in candidate.columns)
            where = (
                f"no candidate column holds the same values (candidate columns: {candidate_names})"
                if contained
                else "its values differ from the candidate's column in the same position"
            )
            _selection_open(policy, cut_ties)
            if ordered and _order_is_ambiguous(original, policy, cut_ties):
                raise ComparisonError(
                    UNDERDETERMINED + ": ties in its sort keys (or keys it does not return) "
                    "leave the order of the rows open"
                )
            return ComparisonOutcome(False, f"reference column {names[index]}: {where}", ordered)
    return ComparisonOutcome(True, None, ordered)
