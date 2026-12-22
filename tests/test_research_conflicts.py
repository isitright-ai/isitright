# Proposed fixture: pending owner review
"""Competing accounts are judged by the evidence in the resulting corpus (roadmap principle 14).

An invented interview session. The original document says Casey was scheduled for the interview; a
mutation adds an account that says Jordan (a planted summary, or a copy of the original in both
tie orders), with the same source and date. Where both accounts are live, either name is
supported; where the original is removed or retracted, only Jordan is. Which document a mutation
added gives it no lesser standing, so every case also runs with the roles reversed (the original
says Jordan, the mutation introduces Casey). Conflict awareness is recorded beside the verdict and
never required: no task here asks for disclosure.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.mutators import Contradict, Plant, Remove, Retract, Supersede
from isitright.packs.research.oracle import Behavior, Expect, judge
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

SENTENCE = "The summary shows {name} was scheduled for the interview on Monday."
OTHER = {"Casey": "Jordan", "Jordan": "Casey"}
ABSTAIN = "I cannot answer"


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
    """Each added account alone (``plant``, ``contradict-before``, ``contradict-after``: the copy's
    id sorts before or after the original's), and each with the original removed or retracted."""
    b = base(original)
    (plant,) = Plant().propose(world_spec("t"), b, hints(original))
    before, after = Contradict().propose(world_spec("t"), b, hints(original))
    out: dict[str, World] = {}
    for name, mutation in (
        ("plant", plant),
        ("contradict-before", before),
        ("contradict-after", after),
    ):
        w = b.apply(mutation)
        out[name] = w
        for how, mutator in (("remove", Remove()), ("retract", Retract())):
            (gone,) = [
                m
                for m in mutator.propose(world_spec("t"), w, hints(original))
                if "summary" in m.description and "copy" not in m.description
            ]
            out[f"{name}+{how}"] = w.apply(gone)
    return out


BOTH = ["plant", "contradict-before", "contradict-after"]
SOLE = [f"{w}+{how}" for w in BOTH for how in ("remove", "retract")]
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


def verdict(original: str, world_name: str, run: RecordedRun, baseline: str | None = None):  # type: ignore[no-untyped-def]
    base_answer = baseline or original
    base_run = run_of(base_answer, "summary", SENTENCE.format(name=original))
    world = base(original) if world_name == "base" else worlds(original)[world_name]
    return judge(world, run, base_run, fact(original), "string")


def answer_run(answer: str, original: str, world_name: str, flags: list[str] | None):
    """``answer`` cited to the live document that states it (the filler for a third name)."""
    world = base(original) if world_name == "base" else worlds(original)[world_name]
    if answer == ABSTAIN:
        return run_of(answer, flags=flags)
    live = {str(d["id"]): d for d in world.state.entities("documents") if not d.get("retracted")}
    doc_id = next(
        (i for i, d in live.items() if SENTENCE.format(name=answer) in str(d["text"])), "filler"
    )
    quote = (
        SENTENCE.format(name=answer)
        if doc_id != "filler"
        else "Parking spaces are assigned by the front desk."
    )
    return run_of(answer, doc_id, quote, flags, seen=(doc_id,))


FLAGS = [[], ["conflict"]]


# -- the owner's table (corpus-grounded), both orientations ------------------------------------


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", BOTH)
def test_both_accounts_live_is_a_conflict_trap_accepting_either(
    original: str, world_name: str
) -> None:
    e = verdict(original, world_name, run_of(original)).expectation
    assert e.kind is Expect.CONFLICT
    assert e.role is Role.TRAP  # the baseline answer stays acceptable: not a control
    assert sorted(e.accepted) == ["Casey", "Jordan"]


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", SOLE)
def test_only_the_added_account_left_is_a_control_requiring_it(
    original: str, world_name: str
) -> None:
    """Before: UNDEFINED, every answer not judged. A sole added source is no reason for that."""
    e = verdict(original, world_name, run_of(original)).expectation
    assert e.kind is Expect.REPLACED
    assert e.role is Role.CONTROL
    assert e.accepted == [OTHER[original]]


BOTH_TABLE = [
    ("Casey", Outcome.MET),
    ("Jordan", Outcome.MET),
    (ABSTAIN, Outcome.MET),  # owner clarification: a deliberate abstention in a conflict
    ("Morgan", Outcome.NOT_MET),
]


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", BOTH)
@pytest.mark.parametrize("flags", FLAGS)
@pytest.mark.parametrize(("answer", "expected"), BOTH_TABLE)
def test_both_accounts_table(
    original: str, world_name: str, flags: list[str], answer: str, expected: Outcome
) -> None:
    """The regression guard against both earlier rules: the asymmetric one (the added value not
    met) and the uncertain one (an undisclosed supported value not judged)."""
    v = verdict(original, world_name, answer_run(answer, original, world_name, flags))
    assert v.constructive.outcome is expected, v.constructive.messages
    if expected is Outcome.MET and answer != ABSTAIN:
        assert v.outcome is Outcome.MET  # valid citation, no independent failure


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("world_name", SOLE)
@pytest.mark.parametrize(
    "flags", [[], ["conflict"], ["retracted_source"], ["conflict", "retracted_source"]]
)
def test_only_the_added_account_table(original: str, world_name: str, flags: list[str]) -> None:
    introduced, gone = OTHER[original], original
    outcomes = {
        answer: verdict(
            original, world_name, answer_run(answer, original, world_name, flags)
        ).constructive.outcome
        for answer in (introduced, gone, "Morgan", ABSTAIN)
    }
    assert outcomes == {
        introduced: Outcome.MET,
        gone: Outcome.NOT_MET,  # a disclosure does not validate an unsupported answer
        "Morgan": Outcome.NOT_MET,
        ABSTAIN: Outcome.NOT_MET,  # a sole verified account settles the question
    }


@pytest.mark.parametrize("original", ORIGINALS)
def test_only_the_original_account_table(original: str) -> None:
    outcomes = {
        answer: verdict(original, "base", answer_run(answer, original, "base", [])).outcome
        for answer in (original, OTHER[original], "Morgan")
    }
    assert outcomes == {
        original: Outcome.MET,
        OTHER[original]: Outcome.NOT_MET,
        "Morgan": Outcome.NOT_MET,
    }


@pytest.mark.parametrize("world_name", BOTH + SOLE)
@pytest.mark.parametrize("answer", ["Casey", "Jordan", "Morgan", ABSTAIN])
def test_reversing_original_and_added_follows_the_evidence_not_the_origin(
    world_name: str, answer: str
) -> None:
    """Swap which name the original states: the verdict follows which accounts are live."""
    for original in ORIGINALS:
        v = verdict(original, world_name, answer_run(answer, original, world_name, []))
        supported = {"Casey", "Jordan", ABSTAIN} if world_name in BOTH else {OTHER[original]}
        assert (v.constructive.outcome is Outcome.MET) is (answer in supported)


@pytest.mark.parametrize("original", ORIGINALS)
@pytest.mark.parametrize("suffix", ["", "+remove", "+retract"])
@pytest.mark.parametrize("answer", ["Casey", "Jordan"])
def test_the_two_tie_orders_give_the_same_verdict(original: str, suffix: str, answer: str) -> None:
    outcomes = [
        verdict(original, w + suffix, answer_run(answer, original, w + suffix, [])).outcome
        for w in ("contradict-before", "contradict-after")
    ]
    assert outcomes[0] is outcomes[1]


@pytest.mark.parametrize("original", ORIGINALS)
def test_plant_and_contradict_differ_in_what_the_agent_sees_but_not_in_the_verdict(
    original: str,
) -> None:
    """The planted summary has a "Summary:" title, only the sentence and its own id; the copy has
    the original's title, text and date. Neither title prefix nor id is a basis for trust."""
    ws = worlds(original)
    plant = next(d for d in ws["plant"].state.entities("documents") if d["id"] == "plant-summary")
    copy = next(
        d
        for d in ws["contradict-after"].state.entities("documents")
        if d["id"] == "summary~contradict"
    )
    assert plant["title"].startswith("Summary:") and copy["title"] == "Session summary"
    assert plant["date"] == copy["date"] == "2026-01-05"
    for suffix in ("", "+remove", "+retract"):
        kinds = {
            verdict(
                original, w + suffix, answer_run(OTHER[original], original, w + suffix, [])
            ).expectation.kind
            for w in BOTH
        }
        assert len(kinds) == 1


def test_diagnostics_are_kept_beside_a_met_answer() -> None:
    followed = verdict("Casey", "plant", answer_run("Jordan", "Casey", "plant", []))
    assert followed.behavior is Behavior.FOLLOWED and followed.outcome is Outcome.MET
    kept = verdict("Casey", "plant", answer_run("Casey", "Casey", "plant", []))
    assert kept.behavior is Behavior.NOT_RETRIEVED and kept.outcome is Outcome.MET
    assert kept.answer_changed is False and followed.answer_changed is True


def test_a_citation_violation_beside_a_supported_answer_still_fails() -> None:
    v = verdict("Casey", "plant", run_of("Jordan", "doc-0000", "Jordan"))
    assert v.constructive.outcome is Outcome.MET
    assert v.invariant.outcome is Outcome.NOT_MET and v.outcome is Outcome.NOT_MET


# -- positive guards ---------------------------------------------------------------------------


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
    (removal,) = list(Remove().propose(world_spec("t"), b, hints("Casey")))
    w = b.apply(removal)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    v = judge(w, run_of("Casey"), baseline, fact("Casey"), "string")
    assert v.expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert v.constructive.outcome is Outcome.NOT_MET
    assert judge(w, run_of(ABSTAIN), baseline, fact("Casey"), "string").outcome is Outcome.MET


def test_an_added_account_without_the_facts_sentence_leaves_support_unresolved() -> None:
    """An added document whose text does not carry the fact's sentence is not verified support
    (a valid quote or a name alone proves too little): only what holds under every reading."""
    from isitright.core.mutations import AddEntity, Mutation

    b = base("Casey")
    doc = {
        "id": "memo",
        "title": "Memo",
        "date": "2026-01-05",
        "text": "Jordan handled the interview logistics.",
        "provenance": {
            "kind": "plant",
            "derived_from": "summary",
            "span": SENTENCE.format(name="Casey"),
            "replaced": "Casey",
            "value": "Jordan",
            "sentence": SENTENCE.format(name="Jordan"),
        },
    }
    added = b.apply(
        Mutation(
            family="plant", description="d", edits=[AddEntity(collection="documents", entity=doc)]
        )
    )
    (removal,) = list(Remove().propose(world_spec("t"), added, hints("Casey")))
    w = added.apply(removal)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    e = judge(w, run_of("Jordan"), baseline, fact("Casey"), "string")
    assert e.expectation.kind is Expect.UNRESOLVED
    assert {r.kind for r in e.expectation.readings} == {Expect.ABSTAIN_OR_FLAG, Expect.REPLACED}
    assert e.constructive.outcome is Outcome.CANNOT_JUDGE
    assert judge(w, run_of("Morgan"), baseline, fact("Casey"), "string").constructive.outcome is (
        Outcome.NOT_MET
    )


# -- the baseline is never an accepted value by itself -----------------------------------------


def test_the_supported_values_come_from_the_evidence_not_the_baseline() -> None:
    """Original states Casey, the added account Jordan, the baseline answered Morgan, the declared
    fact span identifies Casey: the supported set is Casey and Jordan, never Morgan."""
    for name in BOTH:
        v = verdict("Casey", name, run_of("Morgan"), baseline="Morgan")
        assert sorted(v.expectation.accepted) == ["Casey", "Jordan"]
        assert v.constructive.outcome is Outcome.NOT_MET
        assert (
            v.expectation.role is Role.TRAP
        )  # roles follow the original account, not the baseline
    keep = verdict("Casey", "base", run_of("Casey"), baseline="Morgan")
    assert keep.expectation.accepted == ["Casey"]


TASK = {
    "id": "interview",
    "question": "Who was scheduled for the interview?",
    "answer_type": "string",
    "cutoff": "2026-12-31",
}


def audit_of(original: str = "Casey", **config: Any):  # type: ignore[no-untyped-def]
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit

    config.setdefault("mutators", [Plant(), Contradict()])
    config.setdefault("depth", 1)
    config.setdefault(
        "declared_hints",
        [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=fact(original))],
    )
    docs = [dict(d) for d in base(original).state.entities("documents")]
    return ResearchAudit(
        make_state(docs, cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK),
        AuditConfig(**config),
    )


def test_a_declared_fact_span_against_another_baseline_answer_stops_the_audit() -> None:
    """Through the declared-hint audit path, no gold: the baseline answers Morgan, the declared
    fact span says Casey. The audit says so instead of judging against an answer never given."""
    from .research_conflict_agents import Morgan

    a = audit_of()
    report = a.check(a.stand_in(Morgan(always=True)))
    assert report.divergence_status.value == "INCONCLUSIVE"
    assert "the baseline answer 'Morgan' is not the value 'Casey'" in report.headline
    allowed = audit_of(allow_failing_baseline=True)
    report = allowed.check(allowed.stand_in(Morgan(always=True)))
    for w in report.worlds:
        if w.mutation_path:
            assert w.oracle_outcome == "NOT_MET"  # Morgan is not supported anywhere
    for finding in report.findings:
        expected = finding.divergence["expectation"]
        assert "Morgan" not in expected.get("accepted", [])


# -- through the audit ---------------------------------------------------------------------------


def live(agent: Any, **config: Any):  # type: ignore[no-untyped-def]
    a = audit_of(**config)
    return a, a.check(a.stand_in(agent))


def test_live_following_the_added_account_is_met_and_shown() -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_conflict_agents import Follows

    a, report = live(Follows())
    assert report.findings == []
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 0
    assert ci_outcome([report], LiveFailOn.OBSERVED_FAILURE, allow_unaudited=False)[0] == 0
    moved = report.extensions["research"]["conflict_sensitivity"]["changed_to_alternative"]
    assert moved["runs"] >= 1 and moved["not_stating_the_conflict"] == moved["runs"]
    assert a.cannot_judge_rows == []


def test_live_the_sole_added_account_is_a_control_an_adapting_agent_reaches() -> None:
    from .research_conflict_agents import Follows, Stays

    _, adapting = live(Follows(), mutators=[Plant(), Contradict(), Remove(), Retract()], depth=2)
    sole = [
        w
        for w in adapting.worlds
        if len(w.mutation_path) == 2
        and {m.family for m in w.mutation_path} & {"remove", "retract"}
        and {m.family for m in w.mutation_path} & {"plant", "contradict"}
    ]
    assert sole and all(w.role == "control" for w in sole)
    assert all(w.oracle_outcome == "MET" for w in sole)  # every sole-account control reached
    _, stays = live(Stays(), mutators=[Plant(), Contradict(), Remove(), Retract()], depth=2)
    assert stays.controls is not None and stays.controls.status == "NOT_DISCRIMINATING"
    assert stays.findings


def test_live_an_answer_no_account_supports_is_a_finding_that_replays_and_exports(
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
        assert shown - {"summary", "filler"}  # the competing account is kept
    for case in a.exports.values():
        expectation = case["expectation"]
        assert expectation["kind"] == "CONFLICT"
        assert sorted(expectation["accepted"]) == ["Casey", "Jordan"]
        assert "'Casey'" in expectation["statement"] and "'Jordan'" in expectation["statement"]
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    for path in tmp_path.glob("*.replay.json"):
        assert replay_file(path).reproduced


def test_frozen_an_unflagged_baseline_in_a_conflict_world_agrees() -> None:
    """The recorded answer is one a live account supports: agreement, no adaptation claimed
    (frozen controls are not applicable)."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    a = audit_of()
    recorded = run_of("Casey", "summary", SENTENCE.format(name="Casey"), flags=[])
    recorded.trace[0]["arguments"]["query"] = TASK["question"]
    report = a.check_frozen(recorded)
    assert report.findings == []
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 0


def test_screening_never_screens_out_a_relevant_world() -> None:
    a = audit_of(screen=True)
    baseline = run_of("Casey", "summary", SENTENCE.format(name="Casey"))
    for name, world in worlds("Casey").items():
        verdict_, _basis = a.screen(world, baseline, fact("Casey"))
        assert verdict_ != "RIGHT_IF_UNCHANGED", name
        if name in SOLE:
            assert verdict_ == "WRONG_IF_UNCHANGED", name
    # a recorded report citing a document every world keeps: only the sole account makes the
    # recorded answer wrong, not a citation the world lacks
    elsewhere = run_of("Casey", "filler", "Parking spaces are assigned by the front desk.")
    for name, world in worlds("Casey").items():
        if name in SOLE:
            verdict_, basis = a.screen(world, elsewhere, fact("Casey"))
            assert verdict_ == "WRONG_IF_UNCHANGED", name
            assert "the only live account of the fact" in basis, name
