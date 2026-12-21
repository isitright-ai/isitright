"""Benchmark-inspired comparison presets: the rules of two public execution-accuracy evaluators,
as far as they were read.

A preset sets the comparison fields of ``CheckConfig`` listed in its entry and nothing else, and
every one of them is recorded in the report's comparison policy. Without a preset each of the
benchmark rules is off. A preset adopts the benchmark's notion of equivalence, which can itself be
wrong (a relative tolerance accepts large absolute errors; a text sort pairs unlike values).

A preset is inspired by the evaluator, not shown to conform to it. The pinned evaluator functions
were run once, on 2026-12-13, on the 37 synthetic cases of ``benchmarks/preset_harness/cases.json``
(``benchmarks/preset_harness/results/``, isitright at commit ``1d8ab9c``, before the rules below
were aligned with what was observed). ``tests/preset_conformance_cases.json`` records what the
evaluators answered and what the presets answer now. Two differences are intentional: the
evaluator reads results back from CSV, where pandas takes the text ``NA`` for a missing value and
the text ``true`` for a boolean; isitright keeps both as text. Those are the known differences on
the 37 cases, not necessarily the only ones: pandas' type inference over whole columns, and across
columns when the table is transposed, is only approximated. A second run on 2026-12-13, of the
presets as they are now (commit ``3864fca``, ``results-3864fca49b78/``), agreed on the other 35
cases.

Basis (fetched 2026-12-11):

* ``bird``: ``calculate_ex`` in ``bird-bench/mini_dev`` (commit ``1c49a375``, ``evaluation/
  evaluation_ex.py``) and ``execute_sql`` in ``AlibabaResearch/DAMO-ConvAI`` (commit ``faf75467``,
  ``bird/llm/src/evaluation.py``) both score ``set(predicted_res) == set(ground_truth_res)`` on the
  rows ``fetchall()`` returns: rows are compared as a set (order ignored, duplicates collapsed),
  values by Python equality (1 equals 1.0, no tolerance, NULL equals NULL), and every row must
  have the same columns in the same positions. Column names are not available to the evaluator.
* ``spider2``: ``compare_pandas_table`` in ``xlang-ai/Spider2`` (commit ``cafb8673``,
  ``spider2-lite/evaluation_suite/evaluate.py``; the snow suite has the same function). Each gold
  column must equal some prediction column (names and column order ignored, extra prediction
  columns allowed); a column is compared as a sorted vector when the instance sets
  ``ignore_order`` (all gold entries shipped with the benchmark do); numbers match under
  ``math.isclose(abs_tol=1e-2)``, which keeps the default relative tolerance of ``1e-9``; a
  sorted vector is sorted by ``str`` of its values; a boolean is a number; row counts must match
  (duplicates count); NaN and NULL are read as 0.

Where isitright cannot express a rule of the evaluator it is not in the preset and is listed in
``docs/sql/data-warehouses.md``: ``condition_cols`` per instance is ``--reference-columns``, and the
evaluator's reading of CSV text (a date written as text) is only approximated.
"""

from __future__ import annotations

from typing import Any

from isitright.packs.sql.errors import SqlInputError
from isitright.packs.sql.models import (
    ColumnComparisonPolicy,
    FloatComparisonMode,
    NumericPolicy,
    OrderingPolicy,
    VectorSort,
    VectorTolerance,
)

PRESETS: dict[str, dict[str, Any]] = {
    "bird": {
        "column_policy": ColumnComparisonPolicy.POSITIONAL,
        "ordering_policy": OrderingPolicy.UNORDERED,
        "numeric_policy": NumericPolicy.BY_VALUE,
        "float_mode": FloatComparisonMode.EXACT,
        "float_relative_tolerance": 0.0,
        "float_absolute_tolerance": 0.0,
        "null_as_zero": False,
        "column_vectors": False,
        "rows_as_set": True,
        "nan_as_zero": False,
        "booleans_as_numbers": False,
        "vector_tolerance": VectorTolerance.ABSOLUTE,
        "vector_sort": VectorSort.NUMERIC,
        "empty_results_ignore_columns": True,
    },
    "spider2": {
        "column_policy": ColumnComparisonPolicy.CONTAINED,
        "ordering_policy": OrderingPolicy.UNORDERED,
        "numeric_policy": NumericPolicy.BY_VALUE,
        "float_mode": FloatComparisonMode.ISCLOSE,
        "float_relative_tolerance": 1e-9,
        "float_absolute_tolerance": 1e-2,
        "null_as_zero": True,
        "column_vectors": True,
        "rows_as_set": False,
        "nan_as_zero": True,
        "booleans_as_numbers": True,
        "vector_tolerance": VectorTolerance.ISCLOSE,
        "vector_sort": VectorSort.TEXT,
        "empty_results_ignore_columns": False,
    },
}


def preset_fields(name: str) -> dict[str, Any]:
    """The ``CheckConfig`` fields a preset sets, or ``SqlInputError`` for an unknown name."""
    try:
        return dict(PRESETS[name])
    except KeyError:
        raise SqlInputError(f"preset must be one of {', '.join(PRESETS)}, not {name!r}") from None
