# Proposed fixture: pending owner review
"""The benchmark-inspired presets against what the pinned evaluators answered.

The typed inputs are the harness's own (``benchmarks/preset_harness/cases.json``), and isitright's
side is computed by the harness's function, so the preprocessing and options are those of the
executed cases. ``observed`` is what an evaluator returned in the recorded run; ``isitright`` is
what the preset answers now. No evaluator code is imported or run here.
"""

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from isitright.packs.sql.models import CheckConfig, comparison_policy
from isitright.packs.sql.presets import PRESETS

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "benchmarks" / "preset_harness"


def _load_harness() -> Any:
    """``run_harness.py`` is isitright's own code; importing it loads no evaluator."""
    spec = importlib.util.spec_from_file_location("preset_harness", HARNESS / "run_harness.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HARNESS_CODE = _load_harness()
INPUTS = json.loads((HARNESS / "cases.json").read_text("utf-8"))
CASES = {case["id"]: case for case in INPUTS["cases"]}
TABLE = json.loads((ROOT / "tests" / "preset_conformance_cases.json").read_text("utf-8"))
RECORD = TABLE["cases"]
RUN = json.loads((ROOT / TABLE["observation"]["run"]).read_text("utf-8"))
INTENTIONAL = {"spider2-text-NA-is-missing", "spider2-text-true-is-one"}


def _isitright(case: dict[str, Any]) -> str:
    return HARNESS_CODE.isitright_side(case, rows_from_sqlite=case["preset"] == "bird")


@pytest.mark.parametrize("name", list(CASES))
def test_the_preset_gives_the_recorded_answer(name: str) -> None:
    assert _isitright(CASES[name]) == RECORD[name]["isitright"]


@pytest.mark.parametrize("name", list(CASES))
def test_a_preset_differs_from_its_evaluator_only_where_intended(name: str) -> None:
    entry = RECORD[name]
    differs = entry["isitright"] != entry["observed"]
    assert differs == ("intentional_difference" in entry) == (name in INTENTIONAL)


def test_the_second_run_saw_the_answers_the_fixture_holds() -> None:
    """The presets as they are now, against the evaluators: the second recorded run."""
    second = json.loads((ROOT / TABLE["second_observation"]["run"]).read_text("utf-8"))
    assert second["dry_run"] is False and second["counts"]["evaluator_errors"] == 0
    assert (
        second["environment"]["isitright_commit"]
        == (TABLE["second_observation"]["isitright_commit"])
    )
    assert {c["id"]: (c["observed"], c["isitright"]) for c in second["cases"]} == {
        name: (entry["observed"], entry["isitright"]) for name, entry in RECORD.items()
    }
    for name in ("cases.json", "bird_compare.py", "spider2_compare.py"):
        assert second["environment"]["file_sha256"][name] == RUN["environment"]["file_sha256"][name]


def test_the_recorded_answers_are_those_of_the_run() -> None:
    assert set(RECORD) == set(CASES)
    assert {c["id"]: c["observed"] for c in RUN["cases"]} == {
        name: entry["observed"] for name, entry in RECORD.items()
    }
    assert RUN["dry_run"] is False and RUN["counts"]["evaluator_errors"] == 0
    assert RUN["environment"]["isitright_commit"] == TABLE["observation"]["isitright_commit"]


@pytest.mark.parametrize("name", ["cases.json", "bird_compare.py", "spider2_compare.py"])
def test_the_inputs_and_evaluators_are_those_that_were_run(name: str) -> None:
    """The run was made from a Windows checkout, so its hashes are of CRLF line endings."""
    path = HARNESS / name if name == "cases.json" else HARNESS / "extracted" / name
    if not path.exists():
        pytest.skip("the evaluator code is not part of the source distribution")
    content = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    assert hashlib.sha256(content).hexdigest() == RUN["environment"]["file_sha256"][name]


def test_every_preset_has_cases_and_a_pinned_evaluator() -> None:
    assert {c["preset"] for c in CASES.values()} == set(INPUTS["evaluators"]) == set(PRESETS)
    for evaluator in INPUTS["evaluators"].values():
        assert len(evaluator["commit"]) == 40


def test_the_harness_applies_every_field_a_preset_sets() -> None:
    for name, fields in PRESETS.items():
        policy = comparison_policy(CheckConfig.model_validate(fields)).model_dump()
        renamed = {"column_policy": "columns", "ordering_policy": "ordering"}
        for field, value in fields.items():
            assert policy[renamed.get(field, field)] == value, (name, field)
