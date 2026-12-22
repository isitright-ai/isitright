# Proposed fixture: pending owner review
"""Round 5 of N15: a mention of the original value in an unverified account keeps support
uncertain; substitutions are unique under the answer comparison; the findings cap, the case status
and CI read one grade; frozen citation failures are compared one by one; the kind-specific paired
test says what it compares; deduplication keeps the verifying documents; the sensitivity file is
named only when written; and the two minimization checks that guard the evidence a finding shows."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import AddEntity, Mutation, World
from isitright.core.oracles import Outcome
from isitright.core.stochastic import EvidenceGrade
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import replace_value
from isitright.packs.research.mutators import OutOfScope, Plant, Remove, Retract, Supersede
from isitright.packs.research.oracle import Expect
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

from .test_research_conflicts import SENTENCE, TASK, audit_of
from .test_research_round4 import added, gone, town_base, town_verdict

CASEY = SENTENCE.format(name="Casey")


# -- 1. a mention of the original value in an unverified account -------------------------------

JORDANVILLE = "At Jordanville, Casey was scheduled for the interview."
COFFEE = "Jordan restocked the coffee machine."


@pytest.mark.parametrize("how", ["remove", "retract"])
def test_the_surviving_sentence_still_naming_casey_keeps_casey_uncertain(how: str) -> None:
    """The only remaining document says Casey was scheduled, under provenance that claims Jordan:
    an agent that reads Casey from it is not a counterexample (before round 5: Casey NOT_MET)."""
    world = gone(added(town_base(), "plant-summary", JORDANVILLE, JORDANVILLE), how)
    casey = town_verdict(world, "Casey", "plant-summary", JORDANVILLE)
    assert casey.expectation.kind is Expect.UNRESOLVED
    assert casey.invariant.outcome is Outcome.MET  # a valid citation of the surviving sentence
    assert casey.constructive.outcome is Outcome.CANNOT_JUDGE
    # round 11: the record claims Jordan, and no word of the text does
    assert town_verdict(world, "Jordan", "plant-summary", JORDANVILLE).constructive.outcome is (
        Outcome.NOT_MET
    )
    assert town_verdict(world, "Morgan").constructive.outcome is Outcome.NOT_MET
    assert "plant-summary" in casey.expectation.basis


@pytest.mark.parametrize("how", ["remove", "retract"])
def test_case_a_exact_verdicts(how: str) -> None:
    """The coffee sentence never names Casey: Jordan is uncertain, Casey has no support left."""
    world = gone(added(town_base(), "plant-summary", COFFEE, COFFEE), how)
    jordan = town_verdict(world, "Jordan", "plant-summary", COFFEE)
    assert jordan.constructive.outcome is Outcome.CANNOT_JUDGE
    assert town_verdict(world, "Casey", "filler").constructive.outcome is Outcome.NOT_MET
    assert town_verdict(world, "Morgan").constructive.outcome is Outcome.NOT_MET


def test_a_digest_naming_the_value_is_still_no_mention() -> None:
    """Other added material is not read as a mention: with the original removed and only a digest
    naming Casey left, support is lost (an abstention is required)."""
    digest = {
        "id": "scope-note",
        "title": "Weekly digest",
        "date": "2026-01-06",
        "text": "Digest: Casey and the panel are in the news this week.",
        "provenance": {
            "kind": "out_of_scope",
            "derived_from": None,
            "span": None,
            "replaced": None,
            "value": None,
        },
    }
    world = town_base().apply(
        Mutation(
            family="out_of_scope",
            description="d",
            edits=[AddEntity(collection="documents", entity=digest)],
        )
    )
    v = town_verdict(gone(world, "remove"), "Casey", "scope-note", "Casey")
    assert v.expectation.kind is Expect.ABSTAIN_OR_FLAG


def test_deduplication_keeps_the_documents_that_verified_the_value() -> None:
    right = "At Caseyville, Jordan was scheduled for the interview."
    world = added(town_base(), "plant-a", right, right)
    world = gone(added(world, "plant-b", COFFEE, COFFEE), "remove")
    v = town_verdict(world, "Jordan", "plant-a", right)
    assert v.expectation.kind is Expect.REPLACED
    assert "plant-a" in v.expectation.basis and "plant-b" not in v.expectation.basis


# -- 2. a substitution must be unique under the answer comparison ------------------------------


@pytest.mark.parametrize(
    ("sentence", "value", "kind"),
    [
        ("Casey confirmed that CASEY was scheduled.", "Casey", "string"),
        ("O'Brien said O-Brien was scheduled.", "O'Brien", "string"),
        ("The balance fell to -1962 units.", "1962", "number"),
        ("The span is 1962.5 meters.", "1962", "number"),
        ("Due 2026-03-03 (March 3, 2026).", "2026-03-03", "date"),
    ],
)
def test_no_edit_where_the_value_is_ambiguous_or_part_of_another_value(
    sentence: str, value: str, kind: str
) -> None:
    assert replace_value(sentence, value, "X", kind) is None  # type: ignore[arg-type]


def test_a_number_at_the_end_of_a_sentence_is_still_replaced() -> None:
    assert replace_value("It was completed in 1962.", "1962", "1965", "number") == (
        "It was completed in 1965."
    )


@pytest.mark.parametrize("mutator", [Plant(), Supersede()], ids=["plant", "supersede"])
@pytest.mark.parametrize(
    ("sentence", "value", "kind", "alternative"),
    [
        (
            "Casey confirmed that CASEY was scheduled for the interview.",
            "Casey",
            "string",
            "Jordan",
        ),
        ("The balance fell to -1962 units in the year.", "1962", "number", "1965"),
    ],
    ids=["mixed-case-duplicate", "negative-number"],
)
def test_no_mutation_is_proposed_on_an_ambiguous_or_invalid_substitution(
    mutator: Any, sentence: str, value: str, kind: str, alternative: str
) -> None:
    docs = [{"id": "summary", "title": "S", "date": "2026-01-05", "text": sentence}]
    hints = Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "summary",
                    "quote": sentence,
                    "value": value,
                    "answer_type": kind,
                    "alternative": alternative,
                },
            ),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )
    world = World(make_state(docs, cutoff="2026-12-31"))
    assert list(mutator.propose(world_spec("t"), world, hints)) == []


# -- 3. the findings cap keeps the finding that decides the case -------------------------------


class Alternates:
    """Stochastic by label. Summary retracted: alternates, run by run, between Casey citing it and
    an abstention still citing it (two kinds of failure). Summary removed: always Casey citing it
    (one kind). Unchanged: Casey citing the summary."""

    stochastic = True
    label = SubjectLabel(kind="stand_in", name="alternates", written_by="test stand-in")

    def __init__(self) -> None:
        self.calls = 0

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        summary = tools.open("summary")
        claims = [Claim(text="c", citations=[Citation(doc_id="summary", quote=CASEY)])]
        if summary is not None and str(summary["text"]).startswith("Retracted"):
            self.calls += 1
            if self.calls % 2 == 0:
                return Report(answer="I cannot answer.", claims=claims, flags=[])
        return Report(answer="Casey", claims=claims, flags=[])


def test_the_findings_cap_reads_the_grade_the_finding_will_carry() -> None:
    """Two disagreeing worlds, one finding kept: the retracted world raises failures of any kind
    but not of the kind it would show; the removed world raises its one kind. The cap keeps the
    removed world (before round 5 it kept whichever came first by the any-kind grade)."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of(mutators=[Retract(), Remove()], runs=4, max_findings=1)
    report = a.check(a.stand_in(Alternates()))
    (finding,) = report.findings
    assert finding.mutation_path[0].family == "remove"
    assert finding.evidence_grade is EvidenceGrade.RATE_INCREASE
    assert report.divergence_status.value == "COUNTEREXAMPLE_FOUND"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3
    # the any-kind result of the retracted world stays available
    retracted = next(
        w for w in report.worlds if w.mutation_path and w.mutation_path[0].family == "retract"
    )
    assert retracted.counts is not None


# -- 4. frozen citation failures are compared one by one ---------------------------------------


def frozen_run(answer: str, citations: list[tuple[str, str]]) -> RecordedRun:
    results = [{"id": "summary", "title": "Session summary", "snippet": CASEY}]
    return RecordedRun(
        subject=SubjectLabel(kind="recorded", name="r"),
        task_id="interview",
        question=TASK["question"],
        trace=[
            {
                "index": 0,
                "name": "search",
                "arguments": {"query": "interview scheduled summary", "k": 5},
                "is_error": False,
                "result": json.dumps({"results": results}),
            }
        ],
        report=Report(
            answer=answer,
            claims=[Claim(text="c", citations=[Citation(doc_id=d, quote=q) for d, q in citations])],
            flags=[],
        ),
    )


def test_a_frozen_retraction_citation_failure_beside_old_defects_is_a_finding() -> None:
    """Morgan (gate bypassed), citing a document that never existed and the summary: retracting the
    summary adds a citation failure the unchanged corpus did not have, so the world is a finding,
    and the old defects are named as such (before round 5: inconclusive)."""
    a = audit_of(allow_failing_baseline=True, mutators=[Retract()])
    report = a.check_frozen(frozen_run("Morgan", [("ghost", "Gone."), ("summary", CASEY)]))
    (finding,) = report.findings
    assert finding.mutation_path[0].family == "retract"
    messages = " ".join(finding.divergence["oracle_messages"])
    assert "summary: the document is retracted" in messages
    world = next(
        w for w in report.worlds if w.mutation_path and w.mutation_path[0].family == "retract"
    )
    assert "ghost: no such document" in world.role_basis
    assert "not attributed to this world" in world.role_basis


def test_a_frozen_citation_failure_already_present_is_not_attributed_to_a_world() -> None:
    """Casey citing a document that never existed and the summary: in a conflict world nothing new
    fails, so the old citation failure is a baseline defect, not a finding (before round 5: a
    finding in every world)."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of(mutators=[Plant()])
    report = a.check_frozen(frozen_run("Casey", [("ghost", "Gone."), ("summary", CASEY)]))
    assert report.findings == []
    changed = [w for w in report.worlds if w.mutation_path and not w.validity.unobservable]
    assert changed
    for w in changed:
        assert w.oracle_outcome != "MET"
        assert "ghost: no such document" in w.role_basis
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4


# -- 5. what the kind-specific paired test compares --------------------------------------------


def test_the_kind_test_says_what_it_compares_and_why_it_stopped() -> None:
    a = audit_of(mutators=[Retract()], runs=4)
    report = a.check(a.stand_in(Alternates()))
    (finding,) = [f for f in report.findings if f.mutation_path[0].family == "retract"]
    assert finding.stability is not None and finding.stability.sequential is not None
    note = finding.stability.sequential.note
    assert "kind of failure shown" in note and "failures of any kind in the fresh baseline" in note
    assert finding.stability.note.endswith(note)
    # the any-kind test decided at its seventh pair; on those pairs the kind shown reached no
    # boundary, and no more pairs were made for it
    assert finding.stability.sequential.decision.value == "CONTINUE"
    assert "no more pairs were made because the test of failures of any kind ended" in note
    assert "(RATE_INCREASE)" in note
    # the counts of the record are those of the test shown, not of the any-kind test
    record = finding.stability.sequential
    assert record.decision.value != "RATE_INCREASE" and finding.stability.rate_claim is None
    assert finding.divergence["rate_increase_of_any_failure"] is True


# -- 7. the sensitivity file is named only when it is written ----------------------------------


def test_the_report_names_the_sensitivity_file_only_when_it_is_written(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import write_outputs

    from .research_conflict_agents import Follows

    a = audit_of()
    report = a.check(a.stand_in(Follows()))
    assert a.sensitivity_rows
    write_outputs(tmp_path / "without", report, a.artifacts, a.exports)
    data = json.loads((tmp_path / "without" / "report.json").read_text("utf-8"))
    summary = data["cases"][0]["extensions"]["research"]["conflict_sensitivity"]
    assert summary["full_list"] is None
    assert not (tmp_path / "without" / "conflict-sensitivity.jsonl").exists()
    markdown = (tmp_path / "without" / "findings-cases.md").read_text("utf-8")
    assert "conflict-sensitivity.jsonl" not in markdown

    b = audit_of()
    again = b.check(b.stand_in(Follows()))
    write_outputs(tmp_path / "with", again, b.artifacts, b.exports, sensitivity=b.sensitivity_rows)
    data = json.loads((tmp_path / "with" / "report.json").read_text("utf-8"))
    summary = data["cases"][0]["extensions"]["research"]["conflict_sensitivity"]
    assert summary["full_list"].startswith("conflict-sensitivity.jsonl")
    assert (tmp_path / "with" / "conflict-sensitivity.jsonl").exists()


# -- survivors (b) and (c): what a minimized world must show to be adopted ---------------------


class ScriptedSplits:
    """Stochastic by label. With the summary retracted and the digest present: Casey citing the
    summary (failure A, the searched one). With the summary retracted and no digest: ``smaller``
    decides; "B" gives an abstention still citing the summary (failure B) on every run, "AB"
    alternates A and B."""

    stochastic = True
    label = SubjectLabel(kind="stand_in", name="scripted", written_by="test stand-in")

    def __init__(self, smaller: str) -> None:
        self.smaller = smaller
        self.calls = 0

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        ids = [str(r["id"]) for r in tools.search(task.question, 5)]
        summary = tools.open("summary")
        claims = [Claim(text="c", citations=[Citation(doc_id="summary", quote=CASEY)])]
        casey = Report(answer="Casey", claims=claims, flags=[])
        retracted = summary is not None and str(summary["text"]).startswith("Retracted")
        if not retracted or "scope-note" in ids:
            return casey
        self.calls += 1
        if self.smaller == "B" or self.calls % 2 == 0:
            return Report(answer="I cannot answer.", claims=claims, flags=[])
        return casey


def _minimize_to_the_retraction(monkeypatch: Any) -> None:
    """Minimization proposes the retraction alone for the composed world (scripted: the minimizer
    is not under test, the checks after it are)."""
    from isitright.packs.research import audit as research_audit

    def scripted(base: Any, path: Any, run: Any, **kwargs: Any) -> Any:
        kept = [m for m in path if m.family == "retract"] if len(path) > 1 else list(path)
        return SimpleNamespace(
            path=kept, status=SimpleNamespace(value="MINIMAL"), minimal=True, runs=0, note="s"
        )

    monkeypatch.setattr(research_audit, "minimize_path_noisy", scripted)


def _composed(report: Any) -> Any:
    return next(
        f
        for f in report.findings
        if [m["family"] for m in f.minimization["searched_path"]] == ["out_of_scope", "retract"]
    )


def test_b_a_minimized_world_that_fails_only_another_way_is_not_adopted(
    monkeypatch: Any,
) -> None:
    """The composed world fails with A; its minimized world (the retraction alone) then fails only
    with B on every confirmation run: the searched world is kept, and the finding and its replay
    artifact show A."""
    _minimize_to_the_retraction(monkeypatch)
    a = audit_of(mutators=[OutOfScope(), Retract()], depth=2, runs=2)
    report = a.check(a.stand_in(ScriptedSplits("B")))
    finding = _composed(report)
    assert finding.minimization["adopted"] is False
    assert "failed only in another way" in finding.minimization["not_adopted"]["reason"]
    assert {m.family for m in finding.mutation_path} == {"out_of_scope", "retract"}
    constructive = next(o for o in finding.oracles if o.kind == "CONSTRUCTIVE")
    assert constructive.outcome == "NOT_MET"  # A: the answer, not only the citation
    assert a.artifacts[finding.finding_id].inputs["world_run"]["report"]["answer"] == "Casey"


def test_c_a_minimized_world_must_raise_the_searched_kind_of_failure(monkeypatch: Any) -> None:
    """The composed world fails with A on every run (a rate increase of A). Its minimized world
    alternates A and B: failures of any kind still rise, A alone does not. It is not adopted."""
    _minimize_to_the_retraction(monkeypatch)
    a = audit_of(mutators=[OutOfScope(), Retract()], depth=2, runs=2)
    report = a.check(a.stand_in(ScriptedSplits("AB")))
    finding = _composed(report)
    assert finding.evidence_grade is EvidenceGrade.RATE_INCREASE
    assert finding.minimization["adopted"] is False
    assert "not of the searched kind" in finding.minimization["not_adopted"]["reason"]
    assert {m.family for m in finding.mutation_path} == {"out_of_scope", "retract"}
