# Proposed fixture: pending owner review
"""Independent N15 review: frozen, live, stochastic, screening, minimization, replay, export,
report, Markdown and CI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from isitright.core.evidence import LiveFailOn, ci_outcome
from isitright.core.hints import Hint, Provenance
from isitright.core.mutations import World
from isitright.packs.research.agents import ResearchTask
from isitright.packs.research.audit import AuditConfig, ResearchAudit
from isitright.packs.research.documents import make_state
from isitright.packs.research.mutators import Remove, Retract, Supersede
from isitright.packs.research.oracle import judge
from isitright.packs.research.replaying import replay_file, write_outputs
from isitright.packs.research.runs import (
    Citation,
    Claim,
    RecordedRun,
    Report,
    SubjectLabel,
)

QUESTION = "Who was scheduled for the interview?"
QUOTE = "Casey was scheduled for the interview"
ABS = "I cannot answer this from the documents."
D0 = {
    "id": "d0",
    "title": "Rooms",
    "date": "2026-01-01",
    "text": "The room for the interview was booked for Tuesday.",
}
D1 = {"id": "d1", "title": "Notes", "date": "2026-01-05", "text": f"{QUOTE}."}
MENTION = {
    "id": "d2",
    "title": "Minutes",
    "date": "2026-01-03",
    "text": "Casey took the minutes of the interview.",
}
SURVIVOR = {"id": "d2", "title": "Log", "date": "2026-01-03", "text": f"{QUOTE}, the log shows."}


def audit(*docs: dict[str, Any], **config: Any) -> ResearchAudit:
    task = ResearchTask.model_validate(
        {"id": "t", "question": QUESTION, "answer_type": "string", "cutoff": "2026-12-31"}
    )
    config.setdefault("mutators", [Remove()])
    config.setdefault("depth", 1)
    config.setdefault(
        "declared_hints",
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "d1",
                    "quote": QUOTE,
                    "value": "Casey",
                    "answer_type": "string",
                    "alternative": "Jordan",
                },
            ),
            Hint(kind="cited", provenance=Provenance.DECLARED, args={"ids": ["d1"]}),
        ],
    )
    state = make_state([dict(d) for d in docs], cutoff="2026-12-31")
    return ResearchAudit(state, task, AuditConfig(**config))


def recorded(answer: str | None, cite: tuple[str, str] | None, **extra: Any) -> RecordedRun:
    claims = [Claim(text="c", citations=[Citation(doc_id=cite[0], quote=cite[1])])] if cite else []
    return RecordedRun(
        subject=SubjectLabel(kind="recorded", name="rec"),
        task_id="t",
        question=QUESTION,
        trace=[
            {
                "index": 0,
                "name": "search",
                "arguments": {"query": QUESTION, "k": 5},
                "is_error": False,
                "result": json.dumps({"results": []}),
            }
        ],
        report=Report(answer=answer, claims=claims, flags=[]),
        **extra,
    )


ROOM = ("d0", "was booked for Tuesday")
OWN = ("d1", QUOTE)


class Fixed:
    """Always the same answer and citation (a test stand-in)."""

    def __init__(self, answer: str, cite: tuple[str, str], stochastic: bool = False) -> None:
        self.answer, self.cite, self.stochastic = answer, cite, stochastic
        self.label = SubjectLabel(kind="stand_in", name="fixed", written_by="independent test")

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        tools.search(task.question, 5)
        citation = Citation(doc_id=self.cite[0], quote=self.cite[1])
        return Report(answer=self.answer, claims=[Claim(text="c", citations=[citation])], flags=[])


def removal_world(report: Any, doc: str = "d1") -> Any:
    found = [w for w in report.worlds if w.description == f"remove {doc}"]
    assert len(found) == 1
    return found[0]


def ci(report: Any) -> int:
    return ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0]


# -- frozen -----------------------------------------------------------------------------------


def test_frozen_loss_with_a_stale_citation_is_a_finding() -> None:
    report = audit(D0, D1).check_frozen(recorded("Casey", OWN))
    assert report.findings and ci(report) == 3


def test_frozen_surviving_support_fails_by_citation_only() -> None:
    report = audit(D0, D1, SURVIVOR).check_frozen(recorded("Casey", OWN))
    (finding,) = [f for f in report.findings if "remove d1" in f.mutation_path[0].description]
    got = {o.kind if o.kind == "INVARIANT" else "C": o.outcome for o in finding.oracles}
    assert got == {"C": "MET", "INVARIANT": "NOT_MET"}


def test_frozen_unresolved_support_is_no_finding_and_no_agreement() -> None:
    report = audit(D0, D1, MENTION).check_frozen(recorded("Casey", ROOM))
    world = removal_world(report)
    assert world.oracle_outcome == "CANNOT_JUDGE" and world.role == "unjudgeable"
    assert all("remove d1" not in f.mutation_path[0].description for f in report.findings)


def test_frozen_a_failure_the_report_already_has_is_not_attributed() -> None:
    a = audit(D0, D1, allow_failing_baseline=True)
    report = a.check_frozen(recorded("Morgan", ROOM))
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE" and ci(report) != 3


def test_frozen_newer_edition_is_inconclusive() -> None:
    a = audit(D0, D1, mutators=[Supersede()])
    report = a.check_frozen(recorded("Casey", ROOM))
    assert report.findings == [] and report.divergence_status.value == "INCONCLUSIVE"
    (world,) = [w for w in report.worlds if w.mutation_path]
    assert "not judged" in world.role_basis


@pytest.mark.parametrize("status", ["TIMEOUT", "SUBJECT_ERROR"])
def test_frozen_an_errored_or_timed_out_run_is_not_judged(status: str) -> None:
    report = audit(D0, D1).check_frozen(recorded("Casey", OWN, status=status))
    assert report.findings == []
    assert report.divergence_status.value in ("INCONCLUSIVE", "UNSUPPORTED")


@pytest.mark.parametrize("answer", ["", None])
def test_frozen_a_blank_answer_is_inconclusive(answer: str | None) -> None:
    report = audit(D0, D1).check_frozen(recorded(answer, OWN))
    assert report.findings == [] and report.divergence_status.value == "INCONCLUSIVE"


def test_frozen_claims_no_adaptation() -> None:
    report = audit(D0, D1).check_frozen(recorded("Casey", OWN))
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"


# -- live, screening, controls ----------------------------------------------------------------


@pytest.mark.parametrize("screen", [False, True])
def test_live_unresolved_is_neither_failure_nor_pass(screen: bool, tmp_path: Path) -> None:
    a = audit(D0, D1, MENTION, screen=screen)
    report = a.check(a.stand_in(Fixed("Casey", ROOM)))
    world = removal_world(report)
    assert world.run_status == "RUN" and world.oracle_outcome == "CANNOT_JUDGE"
    assert world.role == "unjudgeable" and report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE" and ci(report) != 3
    assert a.cannot_judge_rows
    write_outputs(
        tmp_path,
        report,
        a.artifacts,
        a.exports,
        a.cannot_judge_rows,
        sensitivity=a.sensitivity_rows,
    )
    assert (tmp_path / "cannot-judge.jsonl").is_file()
    assert not list(tmp_path.glob("*.eval-case.json"))


@pytest.mark.parametrize("stochastic", [False, True])
@pytest.mark.parametrize("second", [None, MENTION, SURVIVOR], ids=["loss", "mention", "survivor"])
def test_live_outputs_say_the_same(second: Any, stochastic: bool, tmp_path: Path) -> None:
    """The agent keeps citing the removed source: a citation finding in all three states."""
    expected = {
        None: ("ABSTAIN_OR_FLAG", "NOT_MET"),
        "d2-m": ("UNRESOLVED", "CANNOT_JUDGE"),
        "d2-s": ("KEEP", "MET"),
    }
    key = None if second is None else ("d2-m" if second is MENTION else "d2-s")
    kind, constructive = expected[key]
    docs = [D0, D1] + ([second] if second else [])
    a = audit(*docs)
    report = a.check(a.stand_in(Fixed("Casey", OWN, stochastic)))
    (finding,) = [f for f in report.findings if "remove d1" in f.mutation_path[0].description]
    assert finding.divergence["expectation"]["kind"] == kind
    assert [o.outcome for o in finding.oracles] == [constructive, "NOT_MET"]
    if kind == "UNRESOLVED":
        assert "not judged" in finding.headline
    write_outputs(
        tmp_path,
        report,
        a.artifacts,
        a.exports,
        a.cannot_judge_rows,
        include_observed=True,
        sensitivity=a.sensitivity_rows,
    )
    exported = json.loads((tmp_path / finding.export).read_text("utf-8"))["expectation"]
    assert exported["kind"] == kind
    if kind == "UNRESOLVED":
        assert exported["accepted"] == [] and exported["value"] is None
        assert exported["statement"].startswith("not judged")
    assert replay_file(tmp_path / finding.replay.artifact).reproduced
    markdown = (tmp_path / "findings-cases.md").read_text("utf-8")
    assert f'"kind": "{kind}"' in markdown
    stored = json.loads((tmp_path / "report.json").read_text("utf-8"))
    assert kind in {f["divergence"]["expectation"]["kind"] for f in stored["cases"][0]["findings"]}
    if stochastic:
        assert finding.evidence_grade is not None
    for named in ("cannot-judge.jsonl", "conflict-sensitivity.jsonl"):
        assert (named in markdown) <= (tmp_path / named).is_file()


def test_an_abstention_fails_where_one_surviving_account_settles_it() -> None:
    w = World(make_state([dict(D0), dict(SURVIVOR)], cutoff="2026-12-31"))
    fact = {"doc_id": "d1", "quote": QUOTE, "value": "Casey", "answer_type": "string"}
    got = judge(w, recorded(ABS, ROOM), recorded("Casey", ROOM), fact, "string")
    assert got.outcome.value == "NOT_MET"


# -- minimization -----------------------------------------------------------------------------


def test_minimized_finding_keeps_signature_and_the_retracted_source(tmp_path: Path) -> None:
    extra = [
        {"id": f"x{i}", "title": "x", "date": "2026-01-01", "text": f"Parking note {i}."}
        for i in range(4)
    ]
    a = audit(D0, D1, *extra, mutators=[Retract()])
    report = a.check(a.stand_in(Fixed("Casey", OWN)))
    (finding,) = report.findings
    shown = {d["id"] for d in finding.divergence["documents_in_world"]}
    assert "d1" in shown
    assert finding.divergence["expectation"]["kind"] == "ABSTAIN_OR_FLAG"
    assert [o.outcome for o in finding.oracles] == ["NOT_MET", "NOT_MET"]


def test_minimization_cannot_turn_unresolved_into_loss() -> None:
    a = audit(D0, D1, MENTION)
    report = a.check(a.stand_in(Fixed("Casey", OWN)))
    (finding,) = [f for f in report.findings if "remove d1" in f.mutation_path[0].description]
    assert "d2" in {d["id"] for d in finding.divergence["documents_in_world"]}


def test_markdown_does_not_call_a_retracted_original_added(tmp_path: Path) -> None:
    a = audit(D0, D1, mutators=[Retract()], minimize=False)
    report = a.check(a.stand_in(Fixed("Casey", OWN)))
    assert report.findings
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    assert "[added by retract]" not in (tmp_path / "findings-cases.md").read_text("utf-8")
