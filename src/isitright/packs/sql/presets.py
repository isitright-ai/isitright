"""Benchmark-inspired comparison presets: the rules of two public execution-accuracy evaluators,
as far as they were read.

A preset sets the comparison fields of ``CheckConfig`` listed in its entry and nothing else. It is
inspired by the evaluator, not shown to conform to it: nobody has run the pinned evaluator on the
cases in ``tests/preset_conformance_cases.json`` (``observed`` is empty there), and the differences
known from reading the code are named in that file and in ``docs/sql/warehouses.md``.

Basis (fetched 2026-12-11; the code was read, not run):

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
  ``math.isclose(abs_tol=1e-2)``; row counts must match (duplicates count); NaN and NULL are read
  as 0 in ``evaluate.py``.

Where isitright cannot express a rule of the evaluator it is not in the preset and is listed in
``docs/sql/warehouses.md``: ``condition_cols`` per instance is ``--reference-columns``, and the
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
    },
    "spider2": {
        "column_policy": ColumnComparisonPolicy.CONTAINED,
        "ordering_policy": OrderingPolicy.UNORDERED,
        "numeric_policy": NumericPolicy.BY_VALUE,
        "float_mode": FloatComparisonMode.ISCLOSE,
        # the evaluator's isclose keeps its default relative tolerance of 1e-9; isitright's vector
        # comparison applies the absolute tolerance only, and the policy records what is applied
        "float_relative_tolerance": 0.0,
        "float_absolute_tolerance": 1e-2,
        "null_as_zero": True,
        "column_vectors": True,
        "rows_as_set": False,
    },
}


def preset_fields(name: str) -> dict[str, Any]:
    """The ``CheckConfig`` fields a preset sets, or ``SqlInputError`` for an unknown name."""
    try:
        return dict(PRESETS[name])
    except KeyError:
        raise SqlInputError(f"preset must be one of {', '.join(PRESETS)}, not {name!r}") from None
