"""The frozen audit end to end on a small synthetic task (no benchmark data)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("pandas")

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from isitright.core.evidence import AuditReport, DivergenceStatus
from isitright.core.search import Verdict
from isitright.packs.data.audit import AuditConfig, AuditInputError, DataAudit
from isitright.packs.data.host import UntrustedCodeError
from isitright.packs.data.reports import (
    build_report,
    export_eval_cases,
    replay_artifact,
    write_report,
)
from isitright.packs.data.task import TaskError, load_task
from tests.data_factories import CORRECT, DROPNA_FORGOTTEN, ORDERS, make_task, program

CONFIG = AuditConfig(attempts=80, trust_code=True, reuse=20, timeout_seconds=20.0)
SCHEMA = Path(__file__).parents[1] / "schemas" / "report-0.9.schema.json"


@pytest.fixture(scope="module")
def audit(tmp_path_factory: pytest.TempPathFactory):
    task = load_task(make_task(tmp_path_factory.mktemp("task")))
    with DataAudit(task, CONFIG) as value:
        yield value


def test_a_correct_program_has_no_counterexample_within_the_budget(audit: DataAudit) -> None:
    case = audit.check_frozen(program(CORRECT, "correct"))
    assert case.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert case.subject_kind == "FROZEN_ARTIFACT" and case.search.executed > 10
    assert "Not found within budget" in case.headline
    assert case.comparison_policy["numbers"]["basis"].startswith("question asks for 2")
    assert case.execution_fidelity.found_on == "NATIVE_ISOLATED"
    assert case.extensions["data"]["host"]["isolation"] == "process reused for 20 runs"


@pytest.fixture(scope="module")
def mistaken(audit: DataAudit):
    return audit.check_frozen(program(DROPNA_FORGOTTEN, "dropna_forgotten"))


def test_a_mistaken_program_is_found_minimized_and_scoped_to_the_program(mistaken) -> None:
    assert mistaken.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    finding = mistaken.findings[0]
    assert finding.minimization["rows_after"] <= 3
    assert finding.divergence["scope"].startswith("this program on this world")
    assert finding.divergence["gold_answer"] != finding.divergence["program_answer"]
    assert finding.divergence["reproduces"] is True
    assert "DOMAIN_VALIDATED" in finding.validity.tiers
    assert finding.fidelity.found_on == "NATIVE_ISOLATED" and finding.fidelity.verified_on is None
    assert (
        finding.oracles[0].kind == "REFERENCE_PROGRAM" and finding.oracles[0].outcome == "NOT_MET"
    )
    assert finding.world_diff and finding.mutation_path
    assert set(finding.divergence["data_files"]) == {"orders.csv"}
    counts = mistaken.extensions["data"]["world_counts"]
    assert counts["disagreed"] >= 1 and counts["judged"] == counts["agreed"] + counts["disagreed"]
    assert counts["judged"] + counts["not_compared"] + counts["not_run"] == mistaken.search.executed


def test_the_replay_artifact_reproduces_the_finding_from_the_concrete_world(
    audit: DataAudit, mistaken, tmp_path: Path
) -> None:
    artifact = audit.artifacts[mistaken.findings[0].finding_id]
    result = replay_artifact(artifact, trust_code=True)
    assert result.reproduced, result.details
    assert artifact.inputs["program_sha256"] and artifact.world["state"]["collections"]


def test_the_report_validates_against_the_schema_and_exports_an_eval_case(
    audit: DataAudit, mistaken, tmp_path: Path
) -> None:
    report = build_report([mistaken], 1.0)
    write_report(report, tmp_path / "out", audit.artifacts)
    payload = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).validate(payload)
    assert payload["schema_version"] == "0.9"
    assert (tmp_path / "out" / payload["cases"][0]["findings"][0]["replay"]["artifact"]).is_file()
    cases = export_eval_cases(AuditReport.model_validate(payload), tmp_path / "eval")
    directory = tmp_path / "eval" / cases[0].case_id
    assert (directory / "orders.csv").is_file() and (directory / "gold.py").is_file()
    assert (directory / "question.txt").read_text(encoding="utf-8").startswith("What is the mean")
    assert "expected_answer" in cases[0].expectation
    assert "not a statement about an agent" in cases[0].expectation["scope"]


def test_a_program_that_already_disagrees_on_the_original_data_is_inconclusive(
    audit: DataAudit,
) -> None:
    case = audit.check_frozen(program(CORRECT.replace(".mean()", ".median()"), "median"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert case.errors[0]["code"] == "BASELINE_DISAGREES" and not case.findings


def test_a_nondeterministic_program_is_inconclusive_not_scored(audit: DataAudit) -> None:
    # Two draws agree within the tolerance (0.01) about 2% of the time if the answer is in [0, 1),
    # which made this test flaky; a draw over a billion values does not.
    code = "import random\nprint(f'@north_mean[{random.randint(0, 10**9):.2f}]')"
    case = audit.check_frozen(program(code, "random"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert case.errors[0]["code"] == "NONDETERMINISTIC"
    assert any("random" in f for f in case.extensions["data"]["program_flags"])


def test_a_program_that_cannot_be_replayed_is_unsupported_with_the_reason(audit: DataAudit) -> None:
    network = audit.check_frozen(program("import requests\nrequests.get('http://x')", "net"))
    assert network.divergence_status is DivergenceStatus.UNSUPPORTED
    assert "network" in network.errors[0]["message"]
    elsewhere = audit.check_frozen(program("import pandas as pd\npd.read_csv('other.csv')", "file"))
    assert elsewhere.divergence_status is DivergenceStatus.UNSUPPORTED
    crash = audit.check_frozen(program("raise RuntimeError('x')", "crash"))
    assert crash.divergence_status is DivergenceStatus.UNSUPPORTED
    assert crash.errors[0]["code"] == "BASELINE_RUN"
    assert crash.search.executed == 0


def test_a_narrative_answer_cannot_be_judged(audit: DataAudit) -> None:
    case = audit.check_frozen(
        program("print('The north region looks higher than the rest.')", "text")
    )
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert (
        case.errors[0]["code"] == "CANNOT_JUDGE" or case.errors[0]["code"] == "BASELINE_DISAGREES"
    )


_CANNOT_JUDGE = (Verdict.INCONCLUSIVE, "cannot_judge", {})


def _judging(  # type: ignore[no-untyped-def]
    audit: DataAudit, monkeypatch: pytest.MonkeyPatch, unjudged, outcome=_CANNOT_JUDGE
) -> None:
    """Judge the original data for real; then give the worlds ``unjudged`` picks ``outcome``."""
    real, calls = audit.judge, [0]

    def judge(pair):  # type: ignore[no-untyped-def]
        calls[0] += 1
        if calls[0] > 1 and unjudged(calls[0]):
            return outcome
        return real(pair)

    monkeypatch.setattr(audit, "judge", judge)


def test_worlds_that_could_not_be_compared_are_named_beside_the_result(
    audit: DataAudit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _judging(audit, monkeypatch, lambda call: call % 2 == 0)
    case = audit.check_frozen(program(CORRECT, "some-unjudged"))
    assert case.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    unjudged = case.search.rejected["cannot_judge"]
    assert 0 < unjudged < case.search.executed
    assert f"could not be compared on {unjudged} of them" in case.headline


def test_when_no_world_could_be_compared_the_result_is_inconclusive(
    audit: DataAudit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _judging(audit, monkeypatch, lambda call: True)
    case = audit.check_frozen(program(CORRECT, "all-unjudged"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE and not case.findings
    assert "could not be compared" in case.headline


RAN = {"gold_status": "ok", "program_status": "ok"}


@pytest.mark.parametrize(
    ("verdict", "reason", "detail", "kind"),
    [
        (Verdict.INCONCLUSIVE, "reference_undefined", RAN, "not_compared"),
        (Verdict.INCONCLUSIVE, "reference_error", {**RAN, "gold_status": "error"}, "not_run"),
        (Verdict.INCONCLUSIVE, "reference_timeout", {**RAN, "gold_status": "timeout"}, "not_run"),
        (Verdict.ERROR, "program_timeout", {**RAN, "program_status": "timeout"}, "not_run"),
        (Verdict.ERROR, "program_memory", {**RAN, "program_status": "memory"}, "not_run"),
        (Verdict.ERROR, "program_blocked", {**RAN, "program_status": "unsupported"}, "not_run"),
    ],
)
def test_no_world_judged_is_inconclusive_whatever_kept_it_from_being_judged(
    audit: DataAudit,
    monkeypatch: pytest.MonkeyPatch,
    verdict: Verdict,
    reason: str,
    detail: dict,
    kind: str,
) -> None:
    _judging(audit, monkeypatch, lambda call: True, (verdict, reason, detail))
    case = audit.check_frozen(program(CORRECT, f"none-judged-{reason}"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE and not case.findings
    executed = case.search.executed
    assert executed > 0
    counts = case.extensions["data"]["world_counts"]
    assert counts == {
        "judged": 0,
        "agreed": 0,
        "disagreed": 0,
        "not_compared": executed if kind == "not_compared" else 0,
        "not_run": executed if kind == "not_run" else 0,
    }
    assert "no world could be judged" in case.headline


def test_worlds_that_did_not_run_are_counted_apart_from_worlds_that_could_not_be_compared(
    audit: DataAudit, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = audit.judge, [0]
    timeout = (Verdict.ERROR, "program_timeout", {**RAN, "program_status": "timeout"})

    def judge(pair):  # type: ignore[no-untyped-def]
        calls[0] += 1
        if calls[0] > 1 and calls[0] % 3 == 0:
            return timeout
        if calls[0] > 1 and calls[0] % 3 == 1:
            return _CANNOT_JUDGE
        return real(pair)

    monkeypatch.setattr(audit, "judge", judge)
    case = audit.check_frozen(program(CORRECT, "mixed"))
    counts = case.extensions["data"]["world_counts"]
    assert case.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert counts["agreed"] > 0 and counts["not_compared"] > 0 and counts["not_run"] > 0
    assert counts["judged"] == counts["agreed"] + counts["disagreed"]
    assert counts["judged"] + counts["not_compared"] + counts["not_run"] == case.search.executed
    assert f"could not be compared on {counts['not_compared']} of them" in case.headline
    assert f"did not run on {counts['not_run']}" in case.headline


def _gold_known_only_on_the_original(otherwise: str) -> str:
    return (
        "import io\n"
        "import pandas as pd\n"
        f"ORIGINAL = {ORDERS!r}\n"
        'df = pd.read_csv("orders.csv")\n'
        "if df.equals(pd.read_csv(io.StringIO(ORIGINAL))):\n"
        '    north = df[df["region"] == "north"]["amount"].dropna()\n'
        '    result = {"north_mean": round(float(north.mean()), 2)}\n'
        "else:\n"
        f"    {otherwise}\n"
    )


@pytest.mark.parametrize(
    ("otherwise", "kind"),
    [
        ('result = {"north_mean": float("nan")}', "not_compared"),  # an undefined reference answer
        ('raise RuntimeError("no answer away from the original data")', "not_run"),
    ],
)
def test_an_audit_whose_references_gave_no_answer_on_any_generated_world_is_inconclusive(
    tmp_path: Path, otherwise: str, kind: str
) -> None:
    directory = make_task(tmp_path / "t")
    (directory / "gold.py").write_text(
        _gold_known_only_on_the_original(otherwise), encoding="utf-8"
    )
    config = AuditConfig(attempts=30, trust_code=True, reuse=20, timeout_seconds=120.0)
    with DataAudit(load_task(directory), config) as value:
        case = value.check_frozen(program(CORRECT, "correct"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE and not case.findings
    assert case.search.executed > 0
    counts = case.extensions["data"]["world_counts"]
    assert counts["judged"] == 0 and counts[kind] == case.search.executed
    assert "no world could be judged" in case.headline


def test_a_generated_world_with_an_ambiguous_numerical_difference_is_not_a_finding(
    tmp_path: Path,
) -> None:
    """The reference gives four decimals and the program two: the original data agrees on both
    readings of the question, a world whose mean has more decimals differs by less than 0.005,
    which the two-decimal reading accepts and the four-decimal one does not."""
    directory = make_task(tmp_path / "t")
    (directory / "data" / "orders.csv").write_text(
        "id,region,amount,note\n1,north,10.0,a\n2,north,20.0,b\n3,north,30.0,c\n"
        "4,south,30.0,d\n5,east,50.0,e\n",
        encoding="utf-8",
    )
    (directory / "gold.py").write_text(
        "import pandas as pd\n"
        'df = pd.read_csv("orders.csv")\n'
        'north = df[df["region"] == "north"]["amount"].dropna()\n'
        'result = {"north_mean": round(float(north.mean()), 4)}\n',
        encoding="utf-8",
    )
    question = (
        "Format: @north_mean[north_mean] where north_mean is rounded to two decimal places or "
        "four decimal places."
    )
    spec = yaml.safe_load((directory / "task.yaml").read_text(encoding="utf-8"))
    (directory / "task.yaml").write_text(
        yaml.safe_dump({**spec, "question": question}), encoding="utf-8"
    )
    with DataAudit(load_task(directory), CONFIG) as value:
        assert value.task.policy.undetermined == {"northmean": [2, 4]}
        case = value.check_frozen(program(CORRECT, "two-decimals"))
    counts = case.extensions["data"]["world_counts"]
    assert not case.findings and case.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND
    assert counts["agreed"] > 0, counts  # the original data's answer agrees, and so do some worlds
    assert counts["not_compared"] > 0 and counts["disagreed"] == 0, counts
    assert case.search.rejected["cannot_judge"] == counts["not_compared"]
    assert f"could not be compared on {counts['not_compared']} of them" in case.headline


def test_a_difference_the_question_does_not_settle_is_not_a_finding(tmp_path: Path) -> None:
    """The program prints four decimals where the question allows two or four: on the original
    data the two readings give different verdicts, so nothing is decided."""
    directory = make_task(tmp_path / "t")
    text = (directory / "task.yaml").read_text(encoding="utf-8")
    assert "Round to 2 decimal places." in text
    (directory / "task.yaml").write_text(
        text.replace(
            "Round to 2 decimal places.", "Round to 2 decimal places, or to 4 decimal places."
        ),
        encoding="utf-8",
    )
    with DataAudit(load_task(directory), CONFIG) as value:
        case = value.check_frozen(program(CORRECT.replace("{m:.2f}", "{m:.4f}"), "four"))
    assert case.divergence_status is DivergenceStatus.INCONCLUSIVE and not case.findings
    assert case.errors[0]["code"] == "CANNOT_JUDGE"
    assert "decimal places applies" in case.errors[0]["message"]
    assert case.comparison_policy["precision_undetermined_otherwise"]["named"] == [2, 4]


def test_nothing_runs_without_trust_code(tmp_path: Path) -> None:
    task = load_task(make_task(tmp_path / "t"))
    with (
        DataAudit(task, AuditConfig(attempts=5)) as untrusted,
        pytest.raises(UntrustedCodeError),
    ):
        untrusted.check_frozen(program(CORRECT))


def test_a_task_directory_is_checked(tmp_path: Path) -> None:
    with pytest.raises(TaskError, match=r"task\.yaml"):
        load_task(tmp_path)
    directory = make_task(tmp_path / "t")
    (directory / "data" / "orders.csv").unlink()
    with pytest.raises(TaskError, match="not found"):
        load_task(directory)


def test_a_table_the_mapper_cannot_hold_is_an_input_error(tmp_path: Path) -> None:
    directory = make_task(tmp_path / "t")
    (directory / "data" / "orders.csv").write_text("a,a\n1,2\n", encoding="utf-8")
    with pytest.raises(AuditInputError):
        DataAudit(load_task(directory), AuditConfig(trust_code=True))
