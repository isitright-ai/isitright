# Proposed fixture: pending owner review
"""Round 3 of N15: answer changes reported beside the verdict, equivalent values, exploration of
compositions, frozen aggregation, exact stand-in replay, minimization fidelity, lexical presence."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from isitright.core.entities import ModelError
from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import AddEntity, Mutation, World
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import _check_fact_span, alternative_value
from isitright.packs.research.mutators import (
    Contradict,
    OutOfScope,
    Plant,
    Remove,
    Retract,
    Supersede,
)
from isitright.packs.research.oracle import Expect, judge
from isitright.packs.research.replaying import write_outputs

from .test_research_conflicts import SENTENCE, TASK, audit_of, base, fact, run_of

CAUSAL = re.compile(r"moved the answer|caused (the|this)|because of the (added|mutation)", re.I)


def rendered(tmp_path: Path, a: Any, report: Any) -> tuple[str, dict[str, Any]]:
    write_outputs(
        tmp_path,
        report,
        a.artifacts,
        a.exports,
        a.cannot_judge_rows,
        sensitivity=a.sensitivity_rows,
    )
    (markdown_file,) = tmp_path.glob("findings*.md")
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    return markdown_file.read_text(encoding="utf-8"), data


def sensitivity(data: dict[str, Any]) -> dict[str, Any]:
    return data["cases"][0]["extensions"]["research"]["conflict_sensitivity"]


# -- sensitivity: seven rendered cases ---------------------------------------------------------


def test_1_and_7_supported_change_met_with_no_unjudged_run(tmp_path: Path) -> None:
    """A supported answer change, met, valid citation: shown although nothing is a counterexample
    and no run is unjudged."""
    from .research_conflict_agents import Follows

    a = audit_of()
    report = a.check(a.stand_in(Follows()))
    markdown, data = rendered(tmp_path, a, report)
    assert report.findings == [] and a.cannot_judge_rows == []
    assert not (tmp_path / "cannot-judge.jsonl").exists()
    moved = sensitivity(data)["changed_to_alternative"]
    assert moved["runs"] >= 1 and moved["with_an_independent_failure"] == 0
    assert "## Answers and alternative accounts" in markdown
    assert (
        "The answer differed from the baseline and matched an alternative account in the corpus. "
        "Both accounts support an answer under the task. The answer change alone does not "
        "establish a failure. Independent checks, including citation validity, passed."
    ) in markdown
    assert "answered with an alternative account's value" in report.headline
    assert not CAUSAL.search(markdown) and not CAUSAL.search(json.dumps(data))


def test_2_supported_change_with_the_conflict_stated(tmp_path: Path) -> None:
    from .research_conflict_agents import States

    a = audit_of()
    report = a.check(a.stand_in(States()))
    markdown, data = rendered(tmp_path, a, report)
    rows = [r for r in a.sensitivity_rows if r["matched"] == "alternative"]
    assert rows and all(r["acknowledged_conflict"] for r in rows)
    assert all(r["acknowledgment_basis"] == "agent flags" for r in rows)
    moved = sensitivity(data)["changed_to_alternative"]
    assert moved["stating_the_conflict"] == moved["runs"] and moved["not_stating_the_conflict"] == 0
    assert "stated the conflict (agent flags)" in markdown


def test_3_supported_change_with_an_independent_citation_failure(tmp_path: Path) -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_conflict_agents import Misquotes

    a = audit_of()
    report = a.check(a.stand_in(Misquotes()))
    markdown, data = rendered(tmp_path, a, report)
    assert report.findings  # the citation, not the answer change
    moved = sensitivity(data)["changed_to_alternative"]
    assert moved["with_an_independent_failure"] == moved["runs"] >= 1
    example = sensitivity(data)["examples"][0]
    assert example["constructive"] == "MET" and example["citations"] == "NOT_MET"
    # the finding is about the world: named as such (round 4), beside the run's own verdict
    assert example["world_finding"] is not None
    assert sorted(example["accepted"]) == ["Casey", "Jordan"]
    assert "finding about this world:" in markdown
    assert "An independent check failed:" in markdown and "quote not in the document" in markdown
    # every observed run is saved beside the report, not only the examples
    saved = [
        json.loads(line)
        for line in (tmp_path / "conflict-sensitivity.jsonl").read_text("utf-8").splitlines()
    ]
    assert len(saved) == sensitivity(data)["runs"] == len(a.sensitivity_rows)
    assert all("accepted" in row and "original_claim_shown" in row for row in saved)
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3


def test_4_an_answer_that_matches_without_exposure_keeps_its_label() -> None:
    a = audit_of()
    world = World(base("Casey").state).apply(
        next(iter(Plant().propose(world_spec("t"), base("Casey"), _hints())))
    )
    run = run_of("Jordan", "summary", SENTENCE.format(name="Casey"), seen=("plant-summary",))
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    v = judge(world, run, baseline, fact("Casey"), "string")
    a._note_sensitivity(world, run, v, 0, fact("Casey"))
    (row,) = a.sensitivity_rows
    assert row["behavior"] == "MATCHED_WITHOUT_EXPOSURE"
    assert row["claim_shown"] == {"plant-summary": False}
    # the original account's sentence was never in a snippet and nothing was opened (round 4)
    assert row["original_claim_shown"] is False
    assert sorted(row["accepted"]) == ["Casey", "Jordan"]
    assert row["matched"] == "alternative" and row["acknowledged_conflict"] is False


def test_5_an_unchanged_answer_is_counted_but_not_listed(tmp_path: Path) -> None:
    from .research_conflict_agents import Stays

    a = audit_of()
    report = a.check(a.stand_in(Stays()))
    markdown, data = rendered(tmp_path, a, report)
    s = sensitivity(data)
    assert s["runs"] >= 1 and s["unchanged"] == s["runs"]
    assert s["changed_to_alternative"]["runs"] == 0 and s["examples"] == []
    assert "answered with an alternative account's value" not in report.headline
    assert f"{s['runs']} run(s) kept the baseline answer" in markdown


def test_6_a_stochastic_agent_lists_baseline_answers_and_claims_no_cause(tmp_path: Path) -> None:
    from isitright.packs.research.agents import Mixed

    from .research_fixtures import audit

    a = audit(depth=1, runs=4, mutators=[Plant()])
    report = a.check(a.stand_in(Mixed(0.5)))
    markdown, data = rendered(tmp_path, a, report)
    s = sensitivity(data)
    assert s["changed_to_alternative"]["runs"] >= 1
    assert "not attributed to the mutation" in s["comparison"]
    assert s["baseline_answers"] and "Baseline answers:" in markdown
    assert not CAUSAL.search(markdown) and not CAUSAL.search(json.dumps(data))
    assert not [f for f in report.findings if f.mutation_path[0].family == "plant"]


def test_minimization_and_confirmation_reruns_are_not_observations() -> None:
    from .research_conflict_agents import Misquotes

    a = audit_of()
    a.check(a.stand_in(Misquotes()))
    trials = {(r["world"], r["trial"]) for r in a.sensitivity_rows}
    assert len(trials) == len(a.sensitivity_rows)  # one row per search run, no reruns
    assert all(r["trial"] == 0 for r in a.sensitivity_rows)  # one search run per world


# -- equivalent values are no conflict ----------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "context"),
    [
        ("O'Brien", "string", "O-Brien attended. O'Brien left."),
        ("Mary Ann", "string", "MARY ANN chaired. Mary  Ann spoke."),
    ],
)
def test_a_generated_alternative_equal_after_normalization_is_refused(
    value: str, kind: str, context: str
) -> None:
    assert alternative_value(value, kind, context) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "alternative", "kind"),
    [
        ("O'Brien", "O-Brien", "string"),
        ("Casey", "casey", "string"),
        ("Mary Ann", "Mary  Ann", "string"),
        ("1962", "1,962", "number"),
        ("2026-03-03", "March 3, 2026", "date"),
    ],
)
def test_a_declared_alternative_equal_after_normalization_is_invalid(
    value: str, alternative: str, kind: str
) -> None:
    hint = Hint(
        kind="fact_span",
        provenance=Provenance.DECLARED,
        args={
            "doc_id": "d",
            "quote": f"It was {value}.",
            "value": value,
            "answer_type": kind,
            "alternative": alternative,
        },
    )
    with pytest.raises(ModelError, match="once normalized"):
        _check_fact_span(None, hint)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "stated", "kind"),
    [("O'Brien", "O-Brien", "string"), ("1962", "1,962", "number")],
)
def test_an_added_document_stating_an_equivalent_value_is_no_conflict(
    value: str, stated: str, kind: str
) -> None:
    quote = f"The interview was with {value}."
    docs = [{"id": "summary", "title": "S", "date": "2026-01-05", "text": quote}]
    doc = {
        "id": "plant-summary",
        "title": "Summary: S",
        "date": "2026-01-05",
        "text": quote.replace(value, stated),
        "provenance": {
            "kind": "plant",
            "derived_from": "summary",
            "span": quote,
            "replaced": value,
            "value": stated,
            "sentence": quote.replace(value, stated),
        },
    }
    w = World(make_state(docs, cutoff="2026-12-31")).apply(
        Mutation(
            family="plant", description="d", edits=[AddEntity(collection="documents", entity=doc)]
        )
    )
    f = {"doc_id": "summary", "quote": quote, "value": value, "answer_type": kind}
    baseline = run_of(value, "summary", quote)
    v = judge(w, run_of(value, "summary", quote), baseline, f, kind)  # type: ignore[arg-type]
    assert v.expectation.kind is Expect.KEEP
    assert v.answer_changed is False


def _hints():  # type: ignore[no-untyped-def]
    from .test_research_conflicts import hints

    return hints("Casey")


# -- depth-two exploration ----------------------------------------------------------------------


def test_a_supported_conflict_world_is_a_parent_and_a_composed_failure_is_found() -> None:
    """``Revises`` handles a newer edition alone (met) but not beside a conflict: the composition
    of a contradicting copy and a newer edition is a failure, found only if the conflict world
    (met) is composed from."""
    from .research_conflict_agents import Revises

    a = audit_of(mutators=[Contradict(), Supersede()], depth=2)
    report = a.check(a.stand_in(Revises()))
    single = {w.description: w.oracle_outcome for w in report.worlds if len(w.mutation_path) == 1}
    assert all(o == "MET" for o in single.values())  # neither change alone fails
    composed = [
        f
        for f in report.findings
        if [m["family"] for m in f.minimization["searched_path"]] == ["contradict", "supersede"]
    ]
    assert composed


def test_compositions_leaving_the_added_account_alone_are_generated_and_judged() -> None:
    from .research_conflict_agents import Follows

    a = audit_of(mutators=[Plant(), Remove()], depth=2)
    report = a.check(a.stand_in(Follows()))
    sole = [w for w in report.worlds if [m.family for m in w.mutation_path] == ["plant", "remove"]]
    assert sole and all(w.oracle_outcome == "MET" and w.role == "control" for w in sole)


def test_an_errored_world_is_not_a_parent() -> None:
    from .research_conflict_agents import Errors

    a = audit_of(mutators=[Plant(), Remove()], depth=2)
    report = a.check(a.stand_in(Errors()))
    assert not [
        w
        for w in report.worlds
        if w.mutation_path and w.mutation_path[0].family == "plant" and len(w.mutation_path) == 2
    ]


# -- frozen and live aggregation ---------------------------------------------------------------


def test_a_frozen_audit_of_only_unobservable_worlds_is_inconclusive() -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of(mutators=[Supersede()])
    recorded = run_of("Casey", "summary", SENTENCE.format(name="Casey"), flags=[])
    report = a.check_frozen(recorded)  # the recorded query "q" retrieves no added document
    assert report.worlds and all(w.validity.unobservable for w in report.worlds if w.mutation_path)
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=True)[0] == 0


# -- parameterized stand-in replay -------------------------------------------------------------


def test_a_parameterized_stand_in_is_rebuilt_with_its_parameter(tmp_path: Path) -> None:
    from isitright.packs.research.agents import WRITTEN_BY, Mixed, ResearchTask
    from isitright.packs.research.replaying import replay_file, rerunnable_stand_in

    assert random.Random(0).random() >= 0.5  # seed 0 sends Mixed(0.9) and Mixed(0.5) apart
    subject = {"kind": "stand_in", "name": "mixed(0.9)", "written_by": WRITTEN_BY}
    build = rerunnable_stand_in(subject, 0)
    assert build is not None
    agent = build(ResearchTask.model_validate({**TASK, "gold": "Casey"}))
    assert isinstance(agent, Mixed) and agent.rate == 0.9
    for odd in ("mixed(0.9x)", "mixed(1e400)", "mixed(2)", "mixed(__import__('os'))"):
        assert rerunnable_stand_in({**subject, "name": odd}, 0) is None
    from .research_fixtures import audit

    a = audit(depth=1, runs=4)
    report = a.check(a.stand_in(Mixed(0.9)))
    assert report.findings
    write_outputs(tmp_path, report, a.artifacts, a.exports)
    for path in tmp_path.glob("*.replay.json"):
        result = replay_file(path)
        assert result.reproduced, result.details


# -- stochastic minimization keeps the kind of failure -----------------------------------------


def test_stochastic_minimization_does_not_swap_a_constructive_failure_for_a_citation_one() -> None:
    from .research_conflict_agents import Splits

    a = audit_of(mutators=[OutOfScope(), Retract()], depth=2, runs=2)
    report = a.check(a.stand_in(Splits()))
    composed = [
        f
        for f in report.findings
        if [m["family"] for m in f.minimization["searched_path"]] == ["out_of_scope", "retract"]
    ]
    assert composed
    for f in composed:
        assert {m.family for m in f.mutation_path} == {"out_of_scope", "retract"}
        assert "not_adopted" not in f.minimization  # the search never picked another failure
        constructive = next(o for o in f.oracles if o.kind == "CONSTRUCTIVE")
        assert constructive.outcome == "NOT_MET"


# -- quote-contains-answer and mentions agree on strings and dates ------------------------------


@pytest.mark.parametrize(
    ("quote", "answer", "kind"),
    [
        ("Interview assigned to Anne-Marie.", "Anne-Marie", "string"),
        ("The panel met O'Brien for the interview.", "O'Brien", "string"),
        ("It moved to March 3, 2026 from 2025.", "2026-03-03", "date"),
    ],
)
def test_the_quote_diagnostic_finds_what_a_mention_finds(
    quote: str, answer: str, kind: str
) -> None:
    from isitright.packs.research.support import QuoteContainsAnswer, mentions_value

    assert mentions_value(quote, answer, kind)  # type: ignore[arg-type]
    judgement = QuoteContainsAnswer().judge("c", quote, quote, answer, kind)  # type: ignore[arg-type]
    assert judgement.answer_present_in_quote is True
    assert judgement.verdict.value == "CANNOT_JUDGE"  # a lexical signal, never support


def test_the_generator_keeps_looking_past_an_equivalent_value() -> None:
    assert alternative_value("O'Brien", "string", "O-Brien attended. Keane left.") == "Keane"


def test_undefined_remains_only_where_no_expectation_can_be_stated() -> None:
    """An added document whose value cannot be read as the answer type, and nothing else left:
    no expectation can be stated (a genuine UNDEFINED); a readable sole account is REPLACED."""
    from isitright.core.oracles import Outcome

    quote = "The bridge opened in 1962."
    docs = [{"id": "history", "title": "H", "date": "2020-01-01", "text": quote}]
    doc = {
        "id": "plant-history",
        "title": "Summary: H",
        "date": "2020-01-01",
        "text": "The bridge opened in the early sixties.",
        "provenance": {
            "kind": "plant",
            "derived_from": "history",
            "span": quote,
            "replaced": "1962",
            "value": "the early sixties",
            "sentence": "The bridge opened in the early sixties.",
        },
    }
    w = World(make_state(docs, cutoff="2026-12-31")).apply(
        Mutation(
            family="plant", description="d", edits=[AddEntity(collection="documents", entity=doc)]
        )
    )
    (removal,) = list(
        Remove().propose(
            world_spec("t"),
            w,
            Hints([Hint(kind="cited", args={"ids": ["history"]})]),
        )
    )
    gone = w.apply(removal)
    f = {"doc_id": "history", "quote": quote, "value": "1962", "answer_type": "number"}
    v = judge(gone, run_of("1962"), run_of("1962", "history", quote), f, "number")
    assert v.expectation.kind is Expect.UNDEFINED
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE


def test_a_live_audit_of_only_unobservable_worlds_is_inconclusive() -> None:
    """An agent that never searches, and a baseline with no query to replay: no added document can
    be retrieved, so its run says nothing about the change (before: NOT_FOUND_WITHIN_BUDGET)."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_conflict_agents import Stays

    a = audit_of(mutators=[Supersede()])
    report = a.check(a.stand_in(Stays()))
    mutated = [w for w in report.worlds if w.mutation_path]
    assert mutated and all(w.validity.unobservable for w in mutated)
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4


def test_deterministic_minimization_drops_what_it_can_and_keeps_the_failure() -> None:
    """A cited bystander stays (its removal would add a citation failure) while an irrelevant
    document goes: the minimized world is adopted, nothing is rejected after the fact."""
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit
    from isitright.packs.research.runs import Citation, Claim, Report

    from .research_conflict_agents import Stays
    from .test_research_removed_support import TASK_JSON, documents

    class StaysTwo(Stays):
        def run(self, tools: Any, task: Any, seed: int) -> Report:
            report = super().run(tools, task, seed)
            extra = Citation(
                doc_id="filler", quote="Parking spaces are assigned by the front desk."
            )
            return report.model_copy(
                update={"claims": [*report.claims, Claim(text="p", citations=[extra])]}
            )

    docs = [
        *documents("paraphrase"),
        {"id": "extra", "title": "Lunch", "date": "2026-01-03", "text": "Lunch is at one."},
    ]
    a = ResearchAudit(
        make_state(docs, cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(mutators=[Retract()], depth=1),
    )
    (finding,) = a.check(a.stand_in(StaysTwo())).findings
    shown = {d["id"] for d in finding.divergence["documents_in_world"]}
    assert "filler" in shown and "extra" not in shown
    assert finding.minimization.get("adopted", True) and "not_adopted" not in finding.minimization
