# Proposed fixture: pending owner review
"""The benchmark-inspired presets against what each evaluator's code says.

``reading`` is the evaluator's rule as read from its pinned source (not run). ``observed`` is what
the pinned evaluator returned when someone ran it on the case: no case has one yet, so the presets
are not shown to conform and are documented as benchmark-inspired. A difference between the
reading and isitright must be named in ``known_difference``.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from isitright.packs.sql.comparison import compare_results
from isitright.packs.sql.models import (
    CanonicalValue,
    CanonicalValueKind,
    ComparisonPolicy,
    QueryResult,
    ResultColumn,
)
from isitright.packs.sql.presets import preset_fields

TABLE = json.loads((Path(__file__).parent / "preset_conformance_cases.json").read_text("utf-8"))
CASES = TABLE["cases"]


def _cell(value: Any) -> CanonicalValue:
    if value is None:
        return CanonicalValue(kind=CanonicalValueKind.NULL, value=None)
    if isinstance(value, bool):
        return CanonicalValue(kind=CanonicalValueKind.BOOLEAN, value=value)
    if isinstance(value, int):
        return CanonicalValue(kind=CanonicalValueKind.INTEGER, value=value)
    if isinstance(value, float):
        return CanonicalValue(kind=CanonicalValueKind.FLOAT, value=value)
    return CanonicalValue(kind=CanonicalValueKind.TEXT, value=value)


def _result(columns: list[str], rows: list[list[Any]]) -> QueryResult:
    return QueryResult(
        columns=[ResultColumn(name=n) for n in columns],
        rows=[[_cell(v) for v in row] for row in rows],
    )


def _policy(preset: str) -> ComparisonPolicy:
    fields = preset_fields(preset)
    return ComparisonPolicy(
        columns=fields["column_policy"],
        ordering=fields["ordering_policy"],
        numeric_policy=fields["numeric_policy"],
        float_mode=fields["float_mode"],
        float_relative_tolerance=fields["float_relative_tolerance"],
        float_absolute_tolerance=fields["float_absolute_tolerance"],
        null_as_zero=fields["null_as_zero"],
        column_vectors=fields["column_vectors"],
        rows_as_set=fields["rows_as_set"],
    )


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_isitright_gives_the_recorded_answer(case: dict[str, Any]) -> None:
    reference = _result(case["columns"], case["reference"])
    candidate = _result(case.get("candidate_columns", case["columns"]), case["candidate"])
    answer = compare_results(reference, candidate, policy=_policy(case["preset"])).matches
    assert answer is case["isitright"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_a_difference_from_the_evaluator_is_named(case: dict[str, Any]) -> None:
    differs = case["reading"] != case["isitright"]
    assert differs == ("known_difference" in case), case["id"]
    if case["observed"] is not None:  # a recorded run of the pinned evaluator outranks the reading
        assert (case["observed"] != case["isitright"]) == ("known_difference" in case)


def test_every_preset_has_cases_and_a_pinned_evaluator() -> None:
    assert {c["preset"] for c in CASES} == set(TABLE["evaluators"]) == {"bird", "spider2"}
    for evaluator in TABLE["evaluators"].values():
        assert len(evaluator["commit"]) == 40


def test_no_run_of_the_evaluator_is_recorded_yet() -> None:
    """When observations are recorded this test is the place to say so: until then the presets
    are described as benchmark-inspired, in the docs and in the CLI help."""
    assert all(case["observed"] is None for case in CASES)
