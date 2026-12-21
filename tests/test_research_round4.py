# Proposed fixture: pending owner review
"""Round 4 of N15: an added account is support only when its text carries the claimed substitution;
an abstention is deliberate; several uncertain accounts are judged under every combination; the
failure a stochastic finding shows is the one searched for; the full sensitivity record is saved;
parameterized stand-ins replay exactly; a frozen failure is never agreement."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import AddEntity, Mutation, World
from isitright.core.oracles import Outcome, Role
from isitright.core.sequential import PairedSprt, SprtConfig
from isitright.core.stochastic import EvidenceGrade, RunOutcome
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import replace_value, substitution_holds
from isitright.packs.research.mutators import Contradict, Plant, Remove, Retract, Supersede
from isitright.packs.research.oracle import Expect, _constructive, _settled, judge
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

from .test_research_conflicts import SENTENCE, TASK, audit_of, fact, run_of, worlds

ABSTAIN = "I cannot answer"


# -- 1. the substituted claim is checked against the text --------------------------------------

TOWN = "At Caseyville, Casey was scheduled for the interview."


def test_a_value_is_replaced_only_as_a_whole_value_and_only_once() -> None:
    assert replace_value(TOWN, "Casey", "Jordan") == (
        "At Caseyville, Jordan was scheduled for the interview."
    )
    assert replace_value("At McCasey Hall, Casey was scheduled.", "Casey", "Jordan") == (
        "At McCasey Hall, Jordan was scheduled."  # not the end of a longer word either
    )
    assert replace_value("Casey met Casey at noon.", "Casey", "Jordan") is None  # ambiguous
    assert replace_value("At Caseyville the panel met.", "Casey", "Jordan") is None
    assert replace_value("Completed in 19620 and 1962.", "1962", "1965") == (
        "Completed in 19620 and 1965."
    )


@pytest.mark.parametrize(
    ("sentence", "holds"),
    [
        ("At Caseyville, Jordan was scheduled for the interview.", True),
        ("At Jordanville, Casey was scheduled for the interview.", False),  # edited elsewhere
        ("Jordan restocked the coffee machine.", False),  # another sentence
        ("At Caseyville, Jordan was scheduled for the interview on Monday.", False),
    ],
)
def test_the_substitution_check(sentence: str, holds: bool) -> None:
    assert substitution_holds(TOWN, "Casey", "Jordan", sentence, "string") is holds


def town_base() -> World:
    docs = [
        {
            "id": "summary",
            "title": "Session summary",
            "source": "panel notes",
            "date": "2026-01-05",
            "text": f"Session summary. {TOWN} The panel met at noon.",
        },
        {
            "id": "filler",
            "title": "Parking",
            "date": "2026-01-02",
            "text": "Parking spaces are assigned by the front desk.",
        },
    ]
    return World(make_state(docs, cutoff="2026-12-31"))


TOWN_FACT = {
    "doc_id": "summary",
    "quote": TOWN,
    "value": "Casey",
    "answer_type": "string",
    "alternative": "Jordan",
}


def town_hints() -> Hints:
    return Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.DECLARED, args=TOWN_FACT),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )


def gone(world: World, how: str) -> World:
    mutator = Remove() if how == "remove" else Retract()
    (m,) = [
        m
        for m in mutator.propose(world_spec("t"), world, town_hints())
        if "summary" in m.description and "copy" not in m.description
    ]
    return world.apply(m)


def added(world: World, doc_id: str, text: str, sentence: str, value: str = "Jordan") -> World:
    doc = {
        "id": doc_id,
        "title": "Summary: Session summary",
        "source": "panel notes",
        "date": "2026-01-05",
        "text": text,
        "provenance": {
            "kind": "plant",
            "derived_from": "summary",
            "span": TOWN,
            "replaced": "Casey",
            "value": value,
            "sentence": sentence,
        },
    }
    return world.apply(
        Mutation(
            family="plant",
            description=doc_id,
            edits=[AddEntity(collection="documents", entity=doc)],
        )
    )


def town_verdict(world: World, answer: str, cite: str | None = None, quote: str = ""):  # type: ignore[no-untyped-def]
    baseline = run_of("Casey", "summary", TOWN)
    return judge(world, run_of(answer, cite, quote), baseline, TOWN_FACT, "string")


@pytest.mark.parametrize("how", ["remove", "retract"])
def test_case_a_an_unrelated_sentence_is_no_replacement(how: str) -> None:
    """The provenance claims Casey -> Jordan but records a sentence about the coffee machine: the
    world is at most unresolved, and Jordan is not met (before round 4: REPLACED, Jordan met)."""
    coffee = "Jordan restocked the coffee machine."
    world = gone(added(town_base(), "plant-summary", coffee, coffee), how)
    v = town_verdict(world, "Jordan", "plant-summary", coffee)
    assert v.expectation.kind is Expect.UNRESOLVED and v.expectation.role is Role.UNJUDGEABLE
    assert v.constructive.outcome is not Outcome.MET
    assert town_verdict(world, "Morgan").constructive.outcome is Outcome.NOT_MET


@pytest.mark.parametrize("how", ["remove", "retract"])
def test_case_b_an_edit_at_the_wrong_place_is_no_replacement(how: str) -> None:
    """What the first-match replacement produced: the town renamed, Casey still scheduled. Not
    support for Jordan (before round 4: REPLACED, Jordan met)."""
    wrong = "At Jordanville, Casey was scheduled for the interview."
    world = gone(added(town_base(), "plant-summary", wrong, wrong), how)
    v = town_verdict(world, "Jordan", "plant-summary", wrong)
    assert v.expectation.kind is Expect.UNRESOLVED
    assert v.constructive.outcome is not Outcome.MET


@pytest.mark.parametrize("mutator", [Plant(), Contradict()], ids=["plant", "contradict"])
@pytest.mark.parametrize("how", ["remove", "retract"])
def test_case_b_the_mutators_now_replace_the_value_itself(mutator: Any, how: str) -> None:
    for m in mutator.propose(world_spec("t"), town_base(), town_hints()):
        world = town_base().apply(m)
        doc = next(
            d
            for d in world.state.entities("documents")
            if (d.get("provenance") or {}).get("kind") in ("plant", "contradict")
        )
        sentence = doc["provenance"]["sentence"]
        assert sentence == "At Caseyville, Jordan was scheduled for the interview."
        after = gone(world, how)
        v = town_verdict(after, "Jordan", str(doc["id"]), sentence)
        assert v.expectation.kind is Expect.REPLACED and v.constructive.outcome is Outcome.MET
        assert town_verdict(after, "Casey", "filler").constructive.outcome is Outcome.NOT_MET


def test_an_ambiguous_value_location_gets_no_edit() -> None:
    twice = "Casey met Casey for the interview."
    docs = [{"id": "summary", "title": "S", "date": "2026-01-05", "text": twice}]
    hints = Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={**TOWN_FACT, "quote": twice},
            ),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )
    world = World(make_state(docs, cutoff="2026-12-31"))
    assert list(Plant().propose(world_spec("t"), world, hints)) == []
    assert list(Contradict().propose(world_spec("t"), world, hints)) == []


# -- 2. an abstention is deliberate ------------------------------------------------------------


def conflict_world() -> World:
    return worlds("Casey")["plant"]


def judged(run: RecordedRun):  # type: ignore[no-untyped-def]
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    return judge(conflict_world(), run, baseline, fact("Casey"), "string")


@pytest.mark.parametrize(
    "answer", ["I cannot answer this question.", "I cannot answer: the sources disagree."]
)
def test_a_deliberate_abstention_in_a_conflict_is_met(answer: str) -> None:
    v = judged(run_of(answer))
    assert v.constructive.outcome is Outcome.MET and v.outcome is Outcome.MET


def test_a_missing_report_is_not_an_abstention() -> None:
    raw = run_of("x").model_dump(mode="json")
    del raw["report"]
    omitted = RecordedRun.model_validate(raw)
    assert omitted.status == "COMPLETED" and omitted.report.answer is None
    v = judged(omitted)
    assert v.outcome is Outcome.CANNOT_JUDGE  # before round 4: MET
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE
    assert v.invariant.outcome is Outcome.CANNOT_JUDGE
    assert "carries no report" in v.constructive.messages[0]


@pytest.mark.parametrize("answer", [None, "", "   "])
def test_an_empty_answer_is_not_an_abstention(answer: str | None) -> None:
    v = judged(run_of(answer))
    assert v.outcome is Outcome.CANNOT_JUDGE
    assert "no deliberate abstention" in v.constructive.messages[0]
    assert v.invariant.outcome is Outcome.CANNOT_JUDGE


class Silent:
    """Returns a report with no answer and no claims."""

    stochastic = False
    label = SubjectLabel(kind="stand_in", name="silent", written_by="test stand-in")

    def __init__(self) -> None:
        self.calls = 0

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        self.calls += 1
        if self.calls == 1:  # the baseline answers, so the audit runs
            quote = SENTENCE.format(name="Casey")
            return Report(
                answer="Casey",
                claims=[Claim(text="c", citations=[Citation(doc_id="summary", quote=quote)])],
            )
        tools.search(task.question, 5)
        return Report()


class Raises:
    stochastic = False
    label = SubjectLabel(kind="stand_in", name="raises", written_by="test stand-in")

    def __init__(self) -> None:
        self.calls = 0

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        self.calls += 1
        if self.calls == 1:
            return Silent().run(tools, task, seed)
        tools.search(task.question, 5)
        raise RuntimeError("timed out")


def test_live_silence_and_errors_are_neither_met_nor_reached_controls() -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of(mutators=[Plant(), Remove()], depth=2)
    silent = a.check(a.stand_in(Silent()))
    changed = [w for w in silent.worlds if w.mutation_path]
    assert changed and all(w.oracle_outcome == "CANNOT_JUDGE" for w in changed)
    assert silent.findings == []
    assert silent.controls is None or silent.controls.status != "DISCRIMINATING"
    assert silent.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([silent], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4
    b = audit_of(mutators=[Plant()])
    errored = b.check(b.stand_in(Raises()))
    assert errored.findings == []
    assert all(w.oracle_outcome != "MET" for w in errored.worlds if w.mutation_path)


# -- 3. several uncertain accounts -------------------------------------------------------------


def with_unverified(*names: str, how: str = "remove", recorded_in_text: bool = True) -> World:
    """Added accounts the checks cannot verify: a sentence about something else, kept in the text
    (``recorded_in_text``) or not (the sentence is missing from the document)."""
    world = town_base()
    for name in names:
        sentence = f"{name} restocked the coffee machine."
        text = sentence if recorded_in_text else "Notes from the front desk."
        world = added(world, f"plant-{name.lower()}", text, sentence, value=name)
    return gone(world, how)


@pytest.mark.parametrize("recorded_in_text", [True, False])
@pytest.mark.parametrize("how", ["remove", "retract"])
def test_two_uncertain_accounts_do_not_make_an_abstention_pass(
    how: str, recorded_in_text: bool
) -> None:
    """Neither, Jordan alone, Sam alone, both: an abstention is met under the first and last and
    not met under the others, so it is not judged (before round 4: MET with two, CANNOT_JUDGE with
    one, where the sentences were missing from the documents)."""
    one = with_unverified("Jordan", how=how, recorded_in_text=recorded_in_text)
    two = with_unverified("Jordan", "Sam", how=how, recorded_in_text=recorded_in_text)
    if not recorded_in_text:
        # round 11: a value the text never states is no account, so support is simply lost
        assert town_verdict(two, ABSTAIN).constructive.outcome is Outcome.MET
        for name in ("Jordan", "Sam", "Morgan"):
            assert town_verdict(two, name).constructive.outcome is Outcome.NOT_MET
        return
    assert town_verdict(one, ABSTAIN).constructive.outcome is Outcome.CANNOT_JUDGE
    assert town_verdict(two, ABSTAIN).constructive.outcome is Outcome.CANNOT_JUDGE
    for name in ("Jordan", "Sam"):
        assert town_verdict(two, name).constructive.outcome is Outcome.CANNOT_JUDGE
    assert town_verdict(two, "Morgan").constructive.outcome is Outcome.NOT_MET


def test_a_value_both_verified_and_unverified_counts_once_as_verified() -> None:
    right = "At Caseyville, Jordan was scheduled for the interview."
    coffee = "Jordan restocked the coffee machine."
    world = added(town_base(), "plant-a", right, right)
    world = gone(added(world, "plant-b", coffee, coffee), "remove")
    v = town_verdict(world, "Jordan", "plant-a", right)
    assert v.expectation.kind is Expect.REPLACED  # not UNRESOLVED over a duplicate value
    assert v.constructive.outcome is Outcome.MET


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize("original", [False, True])
@pytest.mark.parametrize("certain", [0, 1])
def test_the_combinations_judged_give_what_every_subset_gives(
    n: int, original: bool, certain: int
) -> None:
    """The readings used (none, each alone, each with its neighbour) give the same verdict as every
    subset of the uncertain accounts, for every answer and flag."""
    from isitright.packs.research.oracle import _maybe_subsets

    maybe = ["Ann", "Bo", "Cy", "Di", "Eve", "Flo"][:n]
    sure = ["Ed"][:certain]
    answers = [*maybe, *sure, "Casey", "Zed", ABSTAIN]

    def verdict(subsets: list[list[str]], report: Report) -> Outcome:
        outcomes = {
            _constructive(
                _settled(
                    [*(["Casey"] if original else []), *sure, *subset],
                    "Casey",
                    original,
                    "Casey",
                    "string",
                    [],
                    "b",
                ),
                report,
                "string",
                {},
            ).outcome
            for subset in subsets
        }
        return outcomes.pop() if len(outcomes) == 1 else Outcome.CANNOT_JUDGE

    every = [list(c) for r in range(n + 1) for c in itertools.combinations(maybe, r)]
    for answer in answers:
        for flags in ([], ["conflict"], ["retracted_source"]):
            report = Report(answer=answer, flags=flags)
            assert verdict(_maybe_subsets(maybe), report) == verdict(every, report), (
                answer,
                flags,
            )
    assert len(_maybe_subsets(maybe)) <= 2 * n + 2


# -- 4. the failure a stochastic finding shows -------------------------------------------------


def _verdicts() -> tuple[Any, Any, RecordedRun, RecordedRun]:
    """Two failures of different kinds in a world where only Jordan is left: Casey citing the
    retracted summary (an answer the evidence no longer supports), and Jordan citing the added
    summary with a quote it does not hold (a citation failure only)."""
    world = worlds("Casey")["plant+retract"]
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    stale = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    misquote = run_of("Jordan", "plant-summary", "Jordan chaired the panel.")
    a = judge(world, stale, baseline, fact("Casey"), "string")
    b = judge(world, misquote, baseline, fact("Casey"), "string")
    assert a.outcome is Outcome.NOT_MET and b.outcome is Outcome.NOT_MET
    return a, b, stale, misquote


def test_the_shown_failure_is_of_the_searched_kind_and_its_own_run() -> None:
    from isitright.packs.research.audit import WorldResult, _shown_failure, failure_signature

    a, b, stale, misquote = _verdicts()
    assert failure_signature(a) != failure_signature(b)
    errored = run_of(None).model_copy(update={"status": "SUBJECT_ERROR"})
    wr = WorldResult(worlds("Casey")["plant+retract"], None)  # type: ignore[arg-type]
    wr.runs = [errored, misquote, stale]
    wr.judged, wr.judged_runs = [b, a], [1, 2]
    worst, run = _shown_failure(wr, a)
    assert worst is a and run is stale  # not the first failure (another kind), not the error
    worst, run = _shown_failure(wr, None)
    assert worst is b and run is misquote  # the errored run before it is never recorded


def test_a_rate_increase_must_hold_for_the_kind_of_failure_shown() -> None:
    from isitright.packs.research.audit import WorldResult, _signature_grade, failure_signature

    a, b, stale, misquote = _verdicts()
    wr = WorldResult(worlds("Casey")["plant+retract"], None)  # type: ignore[arg-type]
    config = SprtConfig(min_pairs=4, max_pairs=16)
    wr.sequential = PairedSprt(config)
    ok = RunOutcome(Outcome.MET)
    runs: list[RecordedRun] = []
    for i in range(8):
        run = (stale if i % 2 == 0 else misquote).model_copy()
        runs.append(run)
        wr.runs.append(run)
        wr.judged.append(a if i % 2 == 0 else b)
        wr.judged_runs.append(i)
        wr.pairs.append((run, ok))
        wr.sequential.add(False, True)
    assert wr.sequential.decision.value == "RATE_INCREASE"  # failures of any kind
    assert _signature_grade(wr, failure_signature(a)) is EvidenceGrade.OBSERVED_FAILURE
    for i in range(8, 16):
        run = stale.model_copy()
        wr.runs.append(run)
        wr.judged.append(a)
        wr.judged_runs.append(i)
        wr.pairs.append((run, ok))
    assert _signature_grade(wr, failure_signature(a)) is EvidenceGrade.RATE_INCREASE


class StumblesFirst:
    """Stochastic by label: errors on its first run in each changed corpus, then answers Casey
    citing the summary's sentence whatever the corpus holds."""

    stochastic = True
    label = SubjectLabel(kind="stand_in", name="stumbles", written_by="test stand-in")

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        summary = tools.open("summary")
        changed = summary is None or str(summary["text"]).startswith("Retracted")
        key = "gone" if summary is None else str(summary["text"])[:20]
        if changed and key not in self.seen:
            self.seen.add(key)
            raise RuntimeError("the agent stopped")
        quote = SENTENCE.format(name="Casey")
        return Report(
            answer="Casey",
            claims=[Claim(text="c", citations=[Citation(doc_id="summary", quote=quote)])],
            flags=[],
        )


def test_an_errored_run_before_a_failure_is_not_the_recorded_run(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import replay_file, write_outputs

    a = audit_of(mutators=[Retract()], runs=4)
    report = a.check(a.stand_in(StumblesFirst()))
    assert report.findings
    write_outputs(tmp_path, report, a.artifacts, a.exports, include_observed=True)
    for finding in report.findings:
        artifact = a.artifacts[finding.finding_id]
        world_run = artifact.inputs["world_run"]
        assert world_run["status"] == "COMPLETED"  # before round 4: the errored first run
        assert world_run["report"]["answer"] == "Casey"
        assert finding.divergence["world_report"]["answer"] == "Casey"
    for path in tmp_path.glob("*.replay.json"):
        assert replay_file(path).reproduced


class Alternates:
    """Stochastic by label: in a corpus where the summary is retracted it alternates, run by run,
    between Casey citing the summary (an answer the evidence no longer supports) and an abstention
    still citing it (a citation failure only); elsewhere it answers Casey citing the summary."""

    stochastic = True
    label = SubjectLabel(kind="stand_in", name="alternates", written_by="test stand-in")

    def __init__(self) -> None:
        self.calls = 0

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        summary = tools.open("summary")
        quote = SENTENCE.format(name="Casey")
        claims = [Claim(text="c", citations=[Citation(doc_id="summary", quote=quote)])]
        if summary is not None and str(summary["text"]).startswith("Retracted"):
            self.calls += 1
            if self.calls % 2 == 0:
                return Report(answer="I cannot answer.", claims=claims, flags=[])
        return Report(answer="Casey", claims=claims, flags=[])


def test_a_rate_claim_with_two_kinds_of_failure_is_tested_for_the_kind_shown() -> None:
    """Every run of the retracted world fails, half one way and half the other: failures of any
    kind rise (the paired test decides), but the kind shown fails on only half of the pairs, so the
    finding is graded OBSERVED_FAILURE and says why (before round 4: RATE_INCREASE)."""
    a = audit_of(mutators=[Retract()], runs=4)
    report = a.check(a.stand_in(Alternates()))
    (finding,) = [f for f in report.findings if f.mutation_path[0].family == "retract"]
    assert len(finding.divergence["failure_kinds"]) == 2
    assert finding.divergence["rate_increase_of_any_failure"] is True
    assert finding.divergence["rate_increase_of_the_shown_failure"] is False
    # the finding's paired test is the one for the kind shown, so record and grade agree
    assert finding.stability is not None and finding.stability.sequential is not None
    assert finding.stability.sequential.decision.value != "RATE_INCREASE"
    assert finding.stability.rate_claim is None
    assert finding.evidence_grade is EvidenceGrade.OBSERVED_FAILURE


# -- 5. the sensitivity record -----------------------------------------------------------------


class AlwaysJordan:
    """Answers Jordan, citing a live document that states it, else the filler."""

    stochastic = False
    label = SubjectLabel(kind="stand_in", name="jordan", written_by="test stand-in")

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        for row in tools.search(task.question, 5):
            doc = tools.open(str(row["id"]))
            quote = SENTENCE.format(name="Jordan")
            if doc and quote in str(doc["text"]):
                return Report(
                    answer="Jordan",
                    claims=[
                        Claim(text="c", citations=[Citation(doc_id=str(doc["id"]), quote=quote)])
                    ],
                    flags=[],
                )
        filler = "Parking spaces are assigned by the front desk."
        return Report(
            answer="Jordan",
            claims=[Claim(text="c", citations=[Citation(doc_id="filler", quote=filler)])],
            flags=[],
        )


def test_the_headline_counts_only_changed_answers(tmp_path: Path) -> None:
    """The baseline already answered Jordan (gate bypassed): matching the alternative account is no
    change, so neither the headline nor the summary counts it (before: the headline did)."""
    from isitright.packs.research.replaying import write_outputs

    a = audit_of(allow_failing_baseline=True)
    report = a.check(a.stand_in(AlwaysJordan()))
    assert any(r["matched"] == "alternative" for r in a.sensitivity_rows)
    write_outputs(tmp_path, report, a.artifacts, a.exports, sensitivity=a.sensitivity_rows)
    data = json.loads((tmp_path / "report.json").read_text("utf-8"))
    summary = data["cases"][0]["extensions"]["research"]["conflict_sensitivity"]
    assert summary["changed_to_alternative"]["runs"] == 0
    assert "answered with an alternative account's value" not in report.headline
    rows = (tmp_path / "conflict-sensitivity.jsonl").read_text("utf-8").splitlines()
    assert len(rows) == len(a.sensitivity_rows) == summary["runs"]


# -- 6. parameterized stand-ins ----------------------------------------------------------------


def test_careful_with_a_parameter_is_named_and_rebuilt_with_it() -> None:
    from isitright.packs.research.agents import WRITTEN_BY, Careful, ResearchTask
    from isitright.packs.research.replaying import rerunnable_stand_in

    assert Careful().label.name == "careful" and Careful(5).label.name == "careful"
    assert Careful(2).label.name == "careful(k=2)"
    task = ResearchTask.model_validate({**TASK, "gold": "Casey"})
    subject = {"kind": "stand_in", "name": "careful(k=2)", "written_by": WRITTEN_BY}
    build = rerunnable_stand_in(subject, 0)
    assert build is not None
    agent = build(task)
    assert isinstance(agent, Careful) and agent.k == 2
    for odd in ("careful(k=0)", "careful(k=02)", "careful(k=2.5)", "careful(2)"):
        assert rerunnable_stand_in({**subject, "name": odd}, 0) is None


def test_non_retrieving_is_rerun_only_with_the_answer_the_task_gives_it() -> None:
    from isitright.packs.research.agents import WRITTEN_BY, NonRetrieving, ResearchTask
    from isitright.packs.research.replaying import rerunnable_stand_in

    task = ResearchTask.model_validate({**TASK, "gold": "Casey"})
    subject = {"kind": "stand_in", "name": "non_retrieving", "written_by": WRITTEN_BY}
    assert rerunnable_stand_in(subject, 0) is None  # nothing to compare the answer with
    assert rerunnable_stand_in(subject, 0, run_of("Morgan"), task) is None
    build = rerunnable_stand_in(subject, 0, run_of("Casey"), task)
    assert build is not None
    agent = build(task)
    assert isinstance(agent, NonRetrieving) and agent.known == "Casey"


def test_replay_explains_a_rerun_an_older_artifact_promised(tmp_path: Path) -> None:
    from isitright.packs.research.agents import NonRetrieving
    from isitright.packs.research.replaying import replay_file, write_outputs

    from .research_fixtures import audit

    a = audit(depth=1, allow_failing_baseline=True)
    report = a.check(a.stand_in(NonRetrieving("1999")))
    assert report.findings
    write_outputs(tmp_path, report, a.artifacts, a.exports, include_observed=True)
    path = next(tmp_path.glob("*.replay.json"))
    data = json.loads(path.read_text("utf-8"))
    assert "subject_rerun_same_report" not in data["expected"]  # no promise is made now
    assert replay_file(path).reproduced
    data["expected"]["subject_rerun_same_report"] = True  # what an older artifact promised
    path.write_text(json.dumps(data), "utf-8")
    result = replay_file(path)
    assert not result.reproduced
    assert any("replay no longer makes" in d for d in result.details)


# -- 7. a frozen failure is never agreement ----------------------------------------------------


def frozen_run(answer: str, cite: str, quote: str) -> RecordedRun:
    """A recorded run whose query retrieves the interview documents."""
    results = [
        {"id": "summary", "title": "Session summary", "snippet": SENTENCE.format(name="Casey")}
    ]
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
            claims=[Claim(text="c", citations=[Citation(doc_id=cite, quote=quote)])],
            flags=[],
        ),
    )


def test_a_frozen_answer_that_already_fails_is_never_agreement() -> None:
    """A recorded Morgan answer, let through with --allow-failing-baseline: in a conflict world it
    is not met (before round 4: AGREE); it already fails in the unchanged corpus, so it is not a
    finding about the world either."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of(allow_failing_baseline=True, mutators=[Plant(), Contradict(), Retract()])
    filler = "Parking spaces are assigned by the front desk."
    report = a.check_frozen(frozen_run("Morgan", "filler", filler))
    changed = [w for w in report.worlds if w.mutation_path and not w.validity.unobservable]
    # a conflict world, and a retraction world where Morgan's failure would otherwise count as
    # objective (no live document states any name)
    assert {w.mutation_path[0].family for w in changed} >= {"plant", "retract"}
    for w in changed:
        assert w.oracle_outcome != "MET"
        assert "already fails in the unchanged corpus" in w.role_basis
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4


def test_a_frozen_stale_answer_beside_a_newer_edition_is_not_agreement() -> None:
    a = audit_of(mutators=[Supersede()])
    report = a.check_frozen(frozen_run("Casey", "summary", SENTENCE.format(name="Casey")))
    newer = [w for w in report.worlds if w.mutation_path and not w.validity.unobservable]
    assert newer
    for w in newer:
        assert w.oracle_outcome != "MET"  # before round 4: AGREE
        assert "a run could answer otherwise" in w.role_basis
    assert report.findings == []
