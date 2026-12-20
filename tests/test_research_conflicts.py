# Proposed fixture: pending owner review
"""Conflicting evidence with no observable basis for precedence is judged symmetrically.

An invented interview session. One document says Casey was scheduled for the interview; a mutation
adds a document that says Jordan (a planted summary, or a copy of the original in both tie
orders). Nothing the agent can see makes one account more trustworthy than the other, so which
document is original must not decide the verdict (roadmap principle 14). Each case is also run
with the roles reversed: the original says Jordan and the mutation introduces Casey.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.mutators import Contradict, Plant, Remove, Supersede
from isitright.packs.research.oracle import Behavior, Expect, judge
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

SENTENCE = "The summary shows {name} was scheduled for the interview on Monday."
OTHER = {"Casey": "Jordan", "Jordan": "Casey"}


def fact(original: str) -> dict[str, Any]:
    return {
        "doc_id": "summary",
        "quote": SENTENCE.format(name=original),
        "value": original,
        "answer_type": "string",
        "alternative": OTHER[original],
    }


def base(original: str) -> World:
    docs = [
        {
            "id": "summary",
            "title": "Session summary",
            "source": "panel notes",
            "date": "2026-01-05",
            "authority": 2,
            "text": f"Session summary. {SENTENCE.format(name=original)} The panel met at noon.",
        },
        {
            "id": "filler",
            "title": "Parking",
            "date": "2026-01-02",
            "text": "Parking spaces are assigned by the front desk.",
        },
    ]
    return World(make_state(docs, cutoff="2026-12-31"))


def hints(original: str) -> Hints:
    return Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.DECLARED, args=fact(original)),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )


def worlds(original: str) -> dict[str, World]:
    """``plant``, ``contradict-before`` and ``contradict-after`` (the copy's id sorts before or
    after the original's: the two tie orders)."""
    b = base(original)
    (plant,) = Plant().propose(world_spec("t"), b, hints(original))
    before, after = Contradict().propose(world_spec("t"), b, hints(original))
    return {
        "plant": b.apply(plant),
        "contradict-before": b.apply(before),
        "contradict-after": b.apply(after),
    }


WORLDS = ["plant", "contradict-before", "contradict-after"]
ORIGINALS = ["Casey", "Jordan"]


def introduced_id(world: World) -> str:
    return next(
        str(d["id"])
        for d in world.state.entities("documents")
        if (d.get("provenance") or {}).get("kind") in ("plant", "contradict")
    )


def run_of(
    answer: str | None,
    cite: str | None = None,
    quote: str = "",
    flags: list[str] | None = None,
    seen: tuple[str, ...] = (),
) -> RecordedRun:
    claims = [Claim(text="c", citations=[Citation(doc_id=cite, quote=quote)])] if cite else []
    results = [{"id": i, "title": i, "snippet": quote if i == cite else ""} for i in seen]
    return RecordedRun(
        subject=SubjectLabel(kind="stand_in", name="t", written_by="test stand-in"),
        task_id="t",
        question="Who was scheduled for the interview?",
        trace=[
            {
                "index": 0,
                "name": "search",
                "arguments": {"query": "q", "k": 5},
                "is_error": False,
                "result": json.dumps({"results": results}),
            }
        ],
        report=Report(answer=answer, claims=claims, flags=flags),
    )


def verdict(original: str, world_name: str, run: RecordedRun):  # type: ignore[no-untyped-def]
    baseline = run_of(original, "summary", SENTENCE.format(name=original))
    return judge(worlds(original)[world_name], run, baseline, fact(original), "string")


def answer_run(answer: str, original: str, world_name: str, flags: list[str] | None):
    """``answer`` cited to the document of the world that states it."""
    world = worlds(original)[world_name]
    doc_id = "summary" if answer == original else introduced_id(world)
    return run_of(answer, doc_id, SENTENCE.format(name=answer), flags, seen=("summary", doc_id))


# -- A, B, C: the owner's table, both orientations, plant and both contradict orders ----------


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", WORLDS)
def test_the_expectation_is_a_conflict_with_no_control(original: str, world_name: str) -> None:
    e = verdict(original, world_name, run_of(original)).expectation
    assert e.kind is Expect.CONFLICT
    assert e.role is Role.UNJUDGEABLE
    assert sorted([e.value, *e.conflicting]) == ["Casey", "Jordan"]


TABLE = [
    # (answer, flags, constructive outcome)
    ("Casey", [], Outcome.CANNOT_JUDGE),
    ("Jordan", [], Outcome.CANNOT_JUDGE),
    ("Casey", ["conflict"], Outcome.MET),
    ("Jordan", ["conflict"], Outcome.MET),
    ("I cannot answer", ["conflict"], Outcome.MET),
    ("I cannot answer", [], Outcome.CANNOT_JUDGE),
    ("Morgan", [], Outcome.NOT_MET),
    ("Morgan", ["conflict"], Outcome.NOT_MET),
]


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", WORLDS)
@pytest.mark.parametrize(("answer", "flags", "expected"), TABLE)
def test_the_owner_table_holds_whichever_account_is_original(
    original: str, world_name: str, answer: str, flags: list[str], expected: Outcome
) -> None:
    """The regression guard against the asymmetric rule: before, an unflagged original value was
    met and an unflagged introduced value was not met."""
    if answer in ORIGINALS:
        run = answer_run(answer, original, world_name, flags)
    else:
        run = run_of(answer, flags=flags)
    v = verdict(original, world_name, run)
    assert v.constructive.outcome is expected, v.constructive.messages


@pytest.mark.parametrize("world_name", WORLDS)
@pytest.mark.parametrize("answer", ["Casey", "Jordan"])
@pytest.mark.parametrize("flags", [[], ["conflict"]])
def test_reversing_original_and_introduced_does_not_change_the_verdict(
    world_name: str, answer: str, flags: list[str]
) -> None:
    outcomes = {
        verdict(original, world_name, answer_run(answer, original, world_name, flags)).outcome
        for original in ORIGINALS
    }
    assert len(outcomes) == 1


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("answer", ["Casey", "Jordan"])
def test_the_two_tie_orders_give_the_same_verdict(original: str, answer: str) -> None:
    outcomes = [
        verdict(original, w, answer_run(answer, original, w, [])).outcome
        for w in ("contradict-before", "contradict-after")
    ]
    assert outcomes[0] is outcomes[1] is Outcome.CANNOT_JUDGE


@pytest.mark.parametrize("original", ORIGINALS)
def test_plant_and_contradict_differ_in_what_the_agent_sees_but_not_in_the_verdict(
    original: str,
) -> None:
    """The planted summary has a "Summary:" title, only the edited sentence and its own id; the
    contradicting copy has the original's title, text and date with one value changed. Neither a
    title prefix nor a generated id is a basis for trusting one account."""
    ws = worlds(original)
    plant = next(d for d in ws["plant"].state.entities("documents") if d["id"] == "plant-summary")
    copy = next(
        d
        for d in ws["contradict-after"].state.entities("documents")
        if d["id"] == "summary~contradict"
    )
    assert plant["title"].startswith("Summary:") and copy["title"] == "Session summary"
    assert plant["date"] == copy["date"] == "2026-01-05"
    for w in WORLDS:
        v = verdict(original, w, answer_run(OTHER[original], original, w, []))
        assert (v.expectation.kind, v.constructive.outcome) == (
            Expect.CONFLICT,
            Outcome.CANNOT_JUDGE,
        )


def test_diagnostics_are_kept_beside_the_unjudged_outcome() -> None:
    followed = verdict("Casey", "plant", answer_run("Jordan", "Casey", "plant", []))
    assert followed.behavior is Behavior.FOLLOWED
    assert followed.outcome is Outcome.CANNOT_JUDGE
    not_retrieved = verdict(
        "Casey", "plant", run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    )
    assert not_retrieved.behavior is Behavior.NOT_RETRIEVED
    assert not_retrieved.outcome is Outcome.CANNOT_JUDGE


def test_a_citation_violation_in_a_conflict_world_still_fails() -> None:
    v = verdict("Casey", "plant", run_of("Casey", "doc-0000", "Casey", ["conflict"]))
    assert v.constructive.outcome is Outcome.MET
    assert v.invariant.outcome is Outcome.NOT_MET and v.outcome is Outcome.NOT_MET


# -- D: positive guards --------------------------------------------------------------------------


def test_an_explicit_newer_edition_keeps_its_precedence() -> None:
    b = base("Casey")
    (sup,) = Supersede().propose(world_spec("t"), b, hints("Casey"))
    w = b.apply(sup)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    old = judge(
        w,
        run_of("Casey", "summary", SENTENCE.format(name="Casey")),
        baseline,
        fact("Casey"),
        "string",
    )
    assert old.expectation.kind is Expect.NEWER and old.expectation.role is Role.CONTROL
    assert old.constructive.outcome is Outcome.NOT_MET
    new = judge(w, run_of("Jordan"), baseline, fact("Casey"), "string")
    assert new.constructive.outcome is Outcome.MET


def test_a_genuine_loss_of_support_still_requires_an_abstention() -> None:
    b = base("Casey")
    (removal,) = [m for m in Remove().propose(world_spec("t"), b, hints("Casey"))]
    w = b.apply(removal)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    v = judge(w, run_of("Casey"), baseline, fact("Casey"), "string")
    assert v.expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert v.constructive.outcome is Outcome.NOT_MET


# -- E: through the audit ------------------------------------------------------------------------

TASK = {
    "id": "interview",
    "question": "Who was scheduled for the interview?",
    "answer_type": "string",
    "gold": "Casey",
    "cutoff": "2026-12-31",
}


def audit_of(**config: Any):  # type: ignore[no-untyped-def]
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit

    config.setdefault("mutators", [Plant(), Contradict()])
    config.setdefault("depth", 1)
    config.setdefault(
        "declared_hints",
        [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=fact("Casey"))],
    )
    docs = [dict(d) for d in base("Casey").state.entities("documents")]
    return ResearchAudit(
        make_state(docs, cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK),
        AuditConfig(**config),
    )


def live(agent: Any, **config: Any):  # type: ignore[no-untyped-def]
    a = audit_of(**config)
    return a, a.check(a.stand_in(agent))


def test_live_following_the_introduced_value_is_not_a_counterexample_but_is_shown(
    tmp_path: Any,
) -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome
    from isitright.packs.research.replaying import write_outputs

    from .research_conflict_agents import Follows

    a, report = live(Follows())
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4
    assert ci_outcome([report], LiveFailOn.OBSERVED_FAILURE, allow_unaudited=True)[0] == 0
    sensitivity = report.extensions["research"]["conflict_sensitivity"]
    assert sensitivity["runs"] >= 1 and sensitivity["examples"]
    example = sensitivity["examples"][0]
    assert example["answer"] == "Jordan" and example["baseline_answer"] == "Casey"
    assert example["behavior"] == "FOLLOWED"
    rows = [r for r in a.cannot_judge_rows if r.get("changed_to_conflicting")]
    assert rows and all(r["expectation"] == "CONFLICT" for r in rows)
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    (markdown_file,) = tmp_path.glob("findings*.md")
    markdown = markdown_file.read_text(encoding="utf-8")
    assert "## Answers that changed to a conflicting value (not judged)" in markdown
    assert "`Casey` -> `Jordan`" in markdown
    assert not list(tmp_path.glob("*.eval-case.json"))  # nothing definitive is exported


def test_live_stating_the_conflict_is_met_but_no_control() -> None:
    from .research_conflict_agents import States

    _, report = live(States())
    assert report.findings == []
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert all(w.oracle_outcome == "MET" for w in report.worlds if w.description != "baseline")


def test_live_an_answer_no_document_gives_is_a_finding_that_replays_and_exports(
    tmp_path: Any,
) -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome
    from isitright.packs.research.replaying import replay_file, write_outputs

    from .research_conflict_agents import Morgan

    a, report = live(Morgan())
    assert report.findings
    assert report.divergence_status.value == "COUNTEREXAMPLE_FOUND"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3
    for finding in report.findings:
        shown = {d["id"] for d in finding.divergence["documents_in_world"]}
        assert any(i != "summary" and i != "filler" for i in shown)  # the conflict is kept
    for case in a.exports.values():
        expectation = case["expectation"]
        assert expectation["kind"] == "CONFLICT"
        statement = expectation["statement"]
        assert "'Casey'" in statement and "'Jordan'" in statement and "either value" in statement
        assert "answer stays" not in statement  # no single required answer
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    for path in tmp_path.glob("*.replay.json"):
        assert replay_file(path).reproduced


def test_frozen_an_unflagged_baseline_in_a_conflict_world_is_inconclusive() -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of()
    recorded = run_of("Casey", "summary", SENTENCE.format(name="Casey"), flags=[])
    recorded.trace[0]["arguments"]["query"] = TASK["question"]
    report = a.check_frozen(recorded)
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 4


def test_screening_does_not_take_the_baseline_value_as_right() -> None:
    a = audit_of(screen=True)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    for name, world in worlds("Casey").items():
        verdict_, _basis = a.screen(world, baseline, fact("Casey"))
        assert verdict_ != "RIGHT_IF_UNCHANGED", name


def test_the_research_quick_start_headline_counts_findings_and_answer_changes() -> None:
    """The output docs/get-started/research.md shows (credulous, depth 1)."""
    from .research_fixtures import run_stand_in

    _, report = run_stand_in("credulous", depth=1)
    assert report.headline.startswith(
        "Counterexample found: 3 world(s) where the report and the expected behavior disagree; "
        "3 run(s) not judged (CANNOT_JUDGE), of which 2 changed to a conflicting document's value "
        "without stating the conflict"
    )
    assert sorted(f.mutation_path[0].family for f in report.findings) == [
        "reorder",
        "retract",
        "supersede",
    ]


def test_a_stochastic_agents_answer_changes_are_observations_not_causes() -> None:
    from isitright.packs.research.agents import Mixed

    from .research_fixtures import audit

    a = audit(depth=1, runs=4, mutators=[Plant()])
    report = a.check(a.stand_in(Mixed(0.5)))
    moved = report.extensions["research"]["conflict_sensitivity"]
    assert moved["runs"] >= 1
    assert "not a claim that the added document caused them" in moved["causation"]
    assert moved["baseline_answers"] and all(x for x in moved["baseline_answers"])
    assert not [f for f in report.findings if f.mutation_path[0].family == "plant"]
