"""Data contracts of the SQL pack: query results, comparison policy, suite inputs, check config."""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationInfo,
    field_serializer,
    model_validator,
)

SQL_EVIDENCE_VERSION = "0.9"
"""Recorded in ``extensions.sql.evidence_version`` of every SQL case report, and the version of
the SQL replay artifacts. A report or artifact without it was written before 0.9, when the
comparison recorded nothing about how ties and cut rows were read."""


class ContractModel(BaseModel):
    """Base class for closed, deterministic report contracts."""

    model_config = ConfigDict(extra="forbid")


class ColumnComparisonPolicy(StrEnum):
    POSITIONAL = "positional"
    BY_NAME = "by_name"
    NAMES_AND_POSITIONS = "names_and_positions"
    CONTAINED = "contained"
    """Every reference column equals some candidate column, at any position (a benchmark rule).
    Columns are compared as vectors; extra candidate columns are allowed."""


class OrderingPolicy(StrEnum):
    AUTO = "auto"
    ORDERED = "ordered"
    UNORDERED = "unordered"


class EffectiveOrdering(StrEnum):
    ORDERED = "ordered"
    UNORDERED = "unordered"


class FloatComparisonMode(StrEnum):
    EXACT = "exact"
    ISCLOSE = "isclose"


class NumericPolicy(StrEnum):
    STRICT = "strict"
    """A number equals a number of the same kind: the integer 1 and the float 1.0 differ."""
    BY_VALUE = "by_value"
    """Integers, decimals and floats are compared as numbers, floats under the float tolerance:
    1, 1.0 and 1.00 are equal. Booleans and text stay distinct from numbers."""


_NON_FINITE = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}


def non_finite_name(value: float) -> str | None:
    """``NaN``, ``Infinity`` or ``-Infinity``; None for a finite number."""
    if math.isfinite(value):
        return None
    if math.isnan(value):
        return "NaN"
    return "Infinity" if value > 0 else "-Infinity"


_TAGS = ("$float", "$literal")


def portable(value: Any) -> Any:
    """A state or nested value as standard JSON can hold it, reversibly (``from_portable``).

    A float that JSON has no number for is ``{"$float": name}``: written as a number it would come
    back as NULL. A mapping that itself looks like a tag (one key, ``$float`` or ``$literal``) is
    wrapped, ``{"$literal": {...}}``, so data is never read back as something it was not."""
    if isinstance(value, float):
        name = non_finite_name(value)
        return value if name is None else {"$float": name}
    if isinstance(value, list | tuple):
        return [portable(item) for item in value]
    if isinstance(value, dict):
        written = {key: portable(item) for key, item in value.items()}
        return {"$literal": written} if len(value) == 1 and next(iter(value)) in _TAGS else written
    return value


def from_portable(value: Any) -> Any:
    """The reverse of ``portable``, for data that was written by it and nothing else: it is applied
    where a report or artifact is read, never to what an engine returned."""
    if isinstance(value, list):
        return [from_portable(item) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((tag, inner),) = value.items()
        if tag == "$literal" and isinstance(inner, dict):
            return {key: from_portable(item) for key, item in inner.items()}
        if tag == "$float" and isinstance(inner, str) and inner in _NON_FINITE:
            return _NON_FINITE[inner]
    return {key: from_portable(item) for key, item in value.items()}


SERIALIZED = {"serialized": True}
"""The validation context that says a ``dict`` being read is the JSON form of a result."""


class VectorTolerance(StrEnum):
    ABSOLUTE = "absolute"
    """Column vectors compare numbers under ``float_absolute_tolerance`` only."""
    ISCLOSE = "isclose"
    """Column vectors apply the relative and the absolute tolerance (``math.isclose``)."""


class VectorSort(StrEnum):
    NUMERIC = "numeric"
    """An unordered column vector is sorted by value: numbers first, then text, then NULL."""
    TEXT = "text"
    """An unordered column vector is sorted by the text of each value, so ``10`` comes before
    ``5`` (the rule of the Spider 2.0 evaluator)."""


class CanonicalValueKind(StrEnum):
    NULL = "null"
    BOOLEAN = "boolean"
    INTEGER = "integer"
    DECIMAL = "decimal"
    FLOAT = "float"
    TEXT = "text"
    BINARY = "binary"
    DATE = "date"
    TIME = "time"
    DATETIME = "datetime"
    JSON = "json"
    ENGINE_SPECIFIC = "engine_specific"


def check_combination(
    *,
    rows_as_set: bool,
    ordering: OrderingPolicy,
    columns: ColumnComparisonPolicy,
    column_vectors: bool,
    reference_columns: list[int] | None,
) -> None:
    """Refuse comparison options whose combined meaning is not defined. Rows as a set (duplicates
    collapse) is defined for whole rows compared without order: with an order the group sizes the
    comparison relies on are no longer the rows' counts, and with a column projection a duplicate
    in a column nobody compares would change the verdict."""
    if not rows_as_set:
        return
    problems = []
    if ordering is not OrderingPolicy.UNORDERED:
        problems.append("--ordering unordered")
    if columns is ColumnComparisonPolicy.CONTAINED or reference_columns is not None:
        problems.append("whole-row columns (not contained, no reference_columns)")
    if column_vectors:
        problems.append("no column vectors")
    if problems:
        raise ValueError("rows_as_set needs " + " and ".join(problems))


# Notes on a case's validity record that say which state it is about, when it is not the state of a
# finding. The Markdown report prints them.
ORIGINAL_STATE_NOTE = "this describes the original database; no generated state is reported"
SCHEMA_BASE_NOTE = "this describes the base state generated from the schema; no data was supplied"
UNCONFIRMED_STATE_NOTE = "this describes the generated state whose difference was not confirmed"
STATE_NOTES = (ORIGINAL_STATE_NOTE, SCHEMA_BASE_NOTE, UNCONFIRMED_STATE_NOTE)


class CheckConfig(ContractModel):
    """Deterministic controls shared by single-case and suite analysis."""

    seed: int = 0
    max_attempts: int = Field(default=500, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0)
    max_result_rows: int = Field(default=10_000, ge=1)
    minimization_max_attempts: int = Field(default=500, ge=0)
    column_policy: ColumnComparisonPolicy = ColumnComparisonPolicy.POSITIONAL
    ordering_policy: OrderingPolicy = OrderingPolicy.AUTO
    float_mode: FloatComparisonMode = FloatComparisonMode.ISCLOSE
    float_relative_tolerance: float = Field(default=1e-9, ge=0)
    float_absolute_tolerance: float = Field(default=1e-12, ge=0)
    numeric_policy: NumericPolicy = NumericPolicy.STRICT
    """How numbers of different kinds compare (``strict`` or ``by_value``)."""
    column_vectors: bool = False
    """When the ordering is unordered, compare each column as its own sorted vector, so the
    correlation between columns of a row is not checked (a benchmark rule)."""
    null_as_zero: bool = False
    """Count NULL as the number 0 before comparing (a benchmark rule)."""
    rows_as_set: bool = False
    """Collapse duplicate rows before comparing unordered rows (a benchmark rule). Only for an
    unordered comparison of whole rows: see ``check_combination``."""
    reference_columns: list[int] | None = None
    """Compare only these reference columns (0-based), as the benchmark's ``condition_cols``."""
    nan_as_zero: bool = False
    """Count a numeric NaN as the number 0 before comparing (a benchmark rule). Text is never
    read as NaN."""
    booleans_as_numbers: bool = False
    """Count true as 1 and false as 0 before comparing (a benchmark rule)."""
    vector_tolerance: VectorTolerance = VectorTolerance.ABSOLUTE
    """Which tolerances a column-vector comparison applies to numbers."""
    vector_sort: VectorSort = VectorSort.NUMERIC
    """How an unordered column vector is sorted before it is compared."""
    empty_results_ignore_columns: bool = False
    """Two results without rows match whatever their columns are (a benchmark rule)."""
    wall_time_seconds: float | None = Field(default=None, gt=0)
    """Stop the search after this long; the report says it was stopped by the time cap."""
    nested_scope: Literal["path", "column"] = "path"
    """Nested columns (warehouse dialects): generate and mutate only the paths inside a column the
    queries read (``path``, 0.9), or every field of a column they read (``column``, as in 0.7)."""

    @model_validator(mode="after")
    def _valid_combination(self) -> Self:
        check_combination(
            rows_as_set=self.rows_as_set,
            ordering=self.ordering_policy,
            columns=self.column_policy,
            column_vectors=self.column_vectors,
            reference_columns=self.reference_columns,
        )
        return self


class SuiteCase(ContractModel):
    """One JSONL input record; unknown fields are retained as metadata."""

    case_id: str = Field(min_length=1)
    reference_sql: str = Field(min_length=1)
    candidate_sql: str = Field(min_length=1)
    question: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)
    gold_trusted: bool | None = None
    """Whether the reference query is known to be right (true, false, or absent for unknown)."""
    gold_trust_basis: str | None = None

    @model_validator(mode="before")
    @classmethod
    def collect_extra_metadata(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        known = {
            "case_id",
            "reference_sql",
            "candidate_sql",
            "question",
            "metadata",
            "params",
            "gold_trusted",
            "gold_trust_basis",
        }
        result = dict(value)
        metadata = dict(result.get("metadata") or {})
        for key in list(result):
            if key not in known:
                metadata[key] = result.pop(key)
        result["metadata"] = metadata
        return result


class OrderKey(ContractModel):
    """One sort key of the reference's top-level ORDER BY, resolved against its result columns.

    ``ordinal`` (1-based) is set when the key is a result column known by position, ``name`` when
    it can only be found by the result's column names (a ``SELECT *``). A key with neither cannot
    be resolved (an expression the query does not return)."""

    ordinal: int | None = None
    name: str | None = None
    fold_case: bool = False
    """``name`` is matched to the result's column names ignoring case (SQLite and BigQuery report
    a column in the case it was declared in); otherwise exactly."""
    descending: bool = False


class ComparisonPolicy(ContractModel):
    columns: ColumnComparisonPolicy = ColumnComparisonPolicy.POSITIONAL
    ordering: OrderingPolicy = OrderingPolicy.AUTO
    effective_ordering: EffectiveOrdering | None = None
    float_mode: FloatComparisonMode = FloatComparisonMode.ISCLOSE
    float_relative_tolerance: float = Field(default=1e-9, ge=0)
    float_absolute_tolerance: float = Field(default=1e-12, ge=0)
    column_vectors: bool = False
    null_as_zero: bool = False
    reference_columns: list[int] | None = None
    rows_as_set: bool = False
    nan_as_zero: bool = False
    booleans_as_numbers: bool = False
    vector_tolerance: VectorTolerance = VectorTolerance.ABSOLUTE
    vector_sort: VectorSort = VectorSort.NUMERIC
    empty_results_ignore_columns: bool = False
    numeric_policy: NumericPolicy = NumericPolicy.STRICT
    order_keys: list[OrderKey] | None = None
    """The reference's sort keys. Without them an ordered comparison is positional (a 0.8
    artifact); with them rows are compared in order across distinct keys and as a multiset inside
    a group of equal keys."""
    order_limited: bool = False
    """The reference has a top-level LIMIT or OFFSET, so a tie group may be cut."""
    order_offset: int | None = 0
    """The reference's OFFSET (0 when it has none); None when it is not a plain number."""
    collation_unknown: bool = False
    """The reference names a collation (``COLLATE`` anywhere in the query) or a table is declared
    with one, so text sort keys may tie and order under rules the comparison does not know. The
    default collations of the supported engines tie exactly equal text only, unless the database
    or dataset default was changed, which the comparison cannot see."""
    unordered_rows_are_multiset: bool = True
    """False when ``rows_as_set``: duplicate rows collapse, so rows are compared as a set."""

    @model_validator(mode="after")
    def _valid_combination(self) -> Self:
        check_combination(
            rows_as_set=self.rows_as_set,
            ordering=self.ordering,
            columns=self.columns,
            column_vectors=self.column_vectors,
            reference_columns=self.reference_columns,
        )
        self.unordered_rows_are_multiset = not self.rows_as_set
        return self


def comparison_policy(config: CheckConfig, **fields: Any) -> ComparisonPolicy:
    """The comparison a configuration asks for. ``fields`` are the policy fields that come from
    the queries rather than the configuration (sort keys, the LIMIT, the collation)."""
    return ComparisonPolicy(
        columns=config.column_policy,
        ordering=config.ordering_policy,
        float_mode=config.float_mode,
        float_relative_tolerance=config.float_relative_tolerance,
        float_absolute_tolerance=config.float_absolute_tolerance,
        numeric_policy=config.numeric_policy,
        column_vectors=config.column_vectors,
        null_as_zero=config.null_as_zero,
        reference_columns=config.reference_columns,
        rows_as_set=config.rows_as_set,
        nan_as_zero=config.nan_as_zero,
        booleans_as_numbers=config.booleans_as_numbers,
        vector_tolerance=config.vector_tolerance,
        vector_sort=config.vector_sort,
        empty_results_ignore_columns=config.empty_results_ignore_columns,
        **fields,
    )


class CanonicalValue(ContractModel):
    """An engine-neutral, JSON-safe query-result value.

    Decimal values use exact strings and binary values use base64 strings. The
    adapter may retain its native type name in ``engine_type`` for diagnostics.
    """

    kind: CanonicalValueKind
    value: JsonValue
    engine_type: str | None = None

    @model_validator(mode="before")
    @classmethod
    def read_serialized(cls, data: Any, info: ValidationInfo) -> Any:
        if not isinstance(data, dict):
            return data
        kind, value = data.get("kind"), data.get("value")
        # a float cell cannot hold text, so a name there can only be a written non-finite float
        if kind == CanonicalValueKind.FLOAT and isinstance(value, str) and value in _NON_FINITE:
            return {**data, "value": _NON_FINITE[value]}
        # a nested value can look like anything: tags are read only from serialized data
        if kind == CanonicalValueKind.JSON and (
            info.mode == "json" or (info.context or {}).get("serialized")
        ):
            return {**data, "value": from_portable(value)}
        return data

    @field_serializer("value", when_used="json")
    def write_non_finite(self, value: Any) -> Any:
        """In memory a non-finite float stays a float. In JSON it is its name (``"NaN"``,
        ``"Infinity"``, ``"-Infinity"``), which is neither a number that becomes NULL nor SQL
        NULL; inside a nested value it is tagged (``portable``)."""
        if self.kind is CanonicalValueKind.FLOAT and isinstance(value, float):
            return non_finite_name(value) or value
        return portable(value)

    @model_validator(mode="after")
    def value_matches_kind(self) -> Self:
        value = self.value
        valid = {
            CanonicalValueKind.NULL: value is None,
            CanonicalValueKind.BOOLEAN: isinstance(value, bool),
            CanonicalValueKind.INTEGER: isinstance(value, int) and not isinstance(value, bool),
            CanonicalValueKind.DECIMAL: isinstance(value, str),
            CanonicalValueKind.FLOAT: isinstance(value, float),
            CanonicalValueKind.TEXT: isinstance(value, str),
            CanonicalValueKind.BINARY: isinstance(value, str),
            CanonicalValueKind.DATE: isinstance(value, str),
            CanonicalValueKind.TIME: isinstance(value, str),
            CanonicalValueKind.DATETIME: isinstance(value, str),
            CanonicalValueKind.JSON: True,
            CanonicalValueKind.ENGINE_SPECIFIC: self.engine_type is not None,
        }[self.kind]
        if not valid:
            raise ValueError(f"value does not match canonical kind {self.kind}")
        return self


class ResultColumn(ContractModel):
    name: str


class QueryResult(ContractModel):
    columns: list[ResultColumn] = Field(default_factory=list)
    rows: list[list[CanonicalValue]] = Field(default_factory=list)
