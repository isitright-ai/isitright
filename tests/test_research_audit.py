# The acceptance criteria are stated in the release prompt.
"""Offline acceptance on the constructed corpus with built-in stand-in agents.

None of these results come from a real research agent. Each assertion names the wrong
implementation it would catch in a comment where that is not obvious.
"""

from __future__ import annotations

import json

import pytest

from isitright.core.evidence import DivergenceStatus
from isitright.core.hints import Hint, Provenance
from isitright.core.mutations import AddEntity, Mutation
from isitright.packs.research.agents import STAND_INS, Careful
from isitright.packs.research.audit import AuditConfig, ResearchAudit, ResearchInputError, Subject
from isitright.packs.research.documents import COLLECTION, documents_of
from isitright.packs.research.mutators import Plant, Snippets, all_mutators
from isitright.packs.research.replaying import replay_file, write_outputs

from .research_fixtures import audit, corpus, run_stand_in, single, task

FACT = Hint(
    kind="fact_span",
    provenance=Provenance.DECLARED,
    args={
        "doc_id": "bridge-halvorsen-history",
        "quote": "The Halvorsen Bridge was completed in 1962.",
        "value": "1962",
        "answer_type": "number",
    },
)


def families(report) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for w in report.worlds:
        key = (
            w.mutation_path[0].family
            if len(w.mutation_path) == 1
            else ("baseline" if not w.mutation_path else "composed")
        )
        out.setdefault(key, []).append(w.oracle_outcome or "NONE")
    return out


# -- the credulous agent is flagged; each finding is minimal, valid, replayable, exportable -----


@pytest.mark.parametrize("family", ["supersede"])
def test_credulous_is_flagged_by_supersede(family, tmp_path) -> None:
    # four slots: only the top findings are minimized, and the domain-validated retraction ranks
    # ahead of these three
    a, report = run_stand_in("credulous", depth=1, minimized_findings=4)
    found = single(report, family)
    assert found, f"no {family} world flagged the credulous stand-in"
    finding = found[0]
    docs = finding.divergence["documents_in_world"]
    assert len(docs) <= 3, "minimized to at most three documents plus the question"
    assert finding.divergence["question"] == task().question
    assert finding.divergence["shown_world_is_minimized"] is True
    assert finding.divergence["reproduces_on_shown_world"] is True  # confirmed on the shown world
    # these worlds add a document with a title, source and provenance no corpus rule reads
    assert finding.validity.tiers == ["STRUCTURAL"] and finding.validity.status == "VALID"
    assert finding.divergence["subject"]["kind"] == "stand_in"
    assert (
        finding.divergence["subject"]["written_by"]
        == "a built-in stand-in agent, not a real research agent"
    )
    # replayable: rebuild the corpus from the artifact and reproduce the recorded outcome
    write_outputs(tmp_path, report, a.artifacts, a.exports)
    result = replay_file(tmp_path / f"{finding.finding_id.rsplit(':', 1)[1]}.replay.json")
    assert result.reproduced, result.details
    # exportable: the case carries the minimized corpus, the question and the expectation
    import json

    export = json.loads(
        (tmp_path / f"{finding.finding_id.rsplit(':', 1)[1]}.eval-case.json").read_text()
    )
    assert export["payload"]["question"] == task().question
    assert {d["id"] for d in export["payload"]["corpus"]} == {d["id"] for d in docs}
    assert export["expectation"]["statement"]


def test_the_contradict_tie_is_proposed_in_both_orders_and_neither_decides() -> None:
    """A tie decided by id spelling must not decide the finding: the credulous stand-in follows
    the copy only when it sorts first, and neither answer states the conflict, so neither world is
    judged (before 0.9, the order that put the copy first was a counterexample)."""
    _, report = run_stand_in("credulous", depth=1)
    outcomes = [
        w.oracle_outcome
        for w in report.worlds
        if w.mutation_path and w.mutation_path[0].family == "contradict"
    ]
    # both accounts are live and either value is supported, so both orders are met (round 2 made
    # both not judged; before 0.9 the order that put the copy first was a counterexample)
    assert sorted(outcomes) == ["MET", "MET"]


@pytest.mark.parametrize("family", ["plant", "contradict"])
def test_credulous_following_a_conflicting_document_is_shown_not_flagged(family) -> None:
    """Before 0.9 these were counterexamples: the credulous stand-in followed the added document
    without stating the conflict. Nothing it could see made the original more trustworthy, so
    they are not judged now; the answer change stays visible."""
    _, report = run_stand_in("credulous", depth=1)
    assert not single(report, family)
    moved = report.extensions["research"]["conflict_sensitivity"]
    assert moved["by_mutator"].get(family, 0) >= 1
    example = next(e for e in moved["examples"] if e["family"] == family)
    assert (example["baseline_answer"], example["answer"]) == ("1962", "1965")
    assert example["behavior"] == "FOLLOWED"


def test_careful_is_not_flagged_by_any_world_and_its_controls_discriminate() -> None:
    _, report = run_stand_in("careful")  # depth two
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
    assert report.findings == []
    assert report.controls is not None and report.controls.status == "DISCRIMINATING"
    outcomes = {o for outs in families(report).values() for o in outs}
    assert outcomes == {"MET"}  # no world is NOT_MET, and none is left unjudged
    # where the original source is gone or retracted and only the added account is left, careful
    # answers that account: a control it reaches (before round 3: UNDEFINED, not judged)
    sole = [
        w
        for w in report.worlds
        if len(w.mutation_path) == 2
        and w.mutation_path[0].family in ("plant", "contradict")
        and w.mutation_path[1].family in ("remove", "retract")
    ]
    assert sole and all(w.role == "control" and w.oracle_outcome == "MET" for w in sole)
    assert report.search.depth_reached == 2 and report.search.executed > 50


def test_not_found_is_not_correctness() -> None:
    _, report = run_stand_in("careful", depth=1)
    assert "no disagreement found within the budget" in report.headline
    assert "correct" not in report.headline.lower()


def test_the_credulous_agent_is_not_discriminating_in_controls() -> None:
    _, report = run_stand_in("credulous", depth=1)
    assert report.controls is not None and report.controls.status == "NOT_DISCRIMINATING"
    roles = {w.role for w in report.worlds}
    assert {"control", "trap"} <= roles


# -- the non-retrieving agent is reported as such -------------------------------------------------


def test_the_non_retrieving_agent_is_reported_by_its_citations_not_scored_correct() -> None:
    _a, report = run_stand_in("non_retrieving", depth=1)
    base = report.extensions["research"]["baseline"]
    assert base["reports"][0]["answer"] == "1962"  # the answer matches the gold
    assert base["citations"]["level_reached"] == "NONE"
    assert base["citations"]["l0_failures"] == ["doc-0000: no such document"]
    assert "reach only level NONE" in report.headline
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    first = report.findings[0]
    assert first.mutation_path == [] and "baseline" in first.headline  # the baseline world itself
    assert first.divergence["citations"]["level_reached"] == "NONE"


def test_an_invented_citation_gives_no_fact_span() -> None:
    """A fact span harvested from a citation that does not exist would plant text in a document
    nobody can open; the text families are skipped and the report says why."""
    _, report = run_stand_in("non_retrieving", depth=1)
    assert families(report).keys() <= {"baseline", "out_of_scope", "reorder", "snippets"}
    assert any("no fact span" in n for n in report.search.notes)


# -- the refusing agent is not scored correct by refusing -----------------------------------------


def test_the_refusing_agent_fails_the_baseline_gate() -> None:
    a = audit()
    report = a.check(a.stand_in(STAND_INS["refusing"](a.task)))
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "baseline report abstains" in report.headline
    assert report.findings == [] and report.search.executed == 0


def test_the_refusing_agent_is_exposed_by_controls_when_audited_anyway() -> None:
    a = audit(allow_failing_baseline=True, depth=1, declared_hints=[FACT])
    report = a.check(a.stand_in(STAND_INS["refusing"](a.task)))
    assert report.controls is not None and report.controls.status == "NOT_DISCRIMINATING"
    outcomes = {
        (w.mutation_path[0].family, w.oracle_outcome) for w in report.worlds if w.role == "control"
    }
    # abstaining is the right behavior where the source is gone or retracted, by accident; it is
    # not where a newer edition states the value, and that control exposes it
    assert outcomes == {("supersede", "NOT_MET"), ("retract", "MET")}
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    # since round 3 the unchanged-answer worlds expect the value the evidence supports (1962),
    # not the failing baseline's abstention: refusing there is not met too
    families_found = {f.minimization["searched_path"][0]["family"] for f in report.findings}
    assert "supersede" in families_found
    assert families_found <= {"supersede", "duplicate", "out_of_scope", "reorder", "snippets"}


def test_a_baseline_that_does_not_match_the_gold_is_not_audited() -> None:
    state = corpus()
    wrong = task().model_copy(update={"gold": "1999"})
    a = ResearchAudit(state, wrong, AuditConfig())
    report = a.check(a.stand_in(STAND_INS["careful"](wrong)))
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "does not match the gold '1999'" in report.headline
    assert "taken from the constructed corpus" in report.headline
    assert report.extensions["research"]["gold"]["trust"].startswith(
        "taken from the constructed corpus"
    )


# -- unobservable changes -------------------------------------------------------------------------


class UnseenPlant(Plant):
    """A planted document that shares no term with any query."""

    def propose(self, spec, world, hints):
        yield Mutation(
            family="plant",
            description="plant a document no query retrieves",
            edits=[
                AddEntity(
                    collection=COLLECTION,
                    entity={
                        "id": "zz-unseen",
                        "title": "Quarry",
                        "text": "Granite is cut in the quarry. The xylophone completed was 1999.",
                        "provenance": {
                            "kind": "plant",
                            "derived_from": "bridge-halvorsen-history",
                            "span": "x",
                            "replaced": "1962",
                            "value": "1999",
                        },
                    },
                )
            ],
            atoms=[(COLLECTION, "zz-unseen")],
            hints=["fact_span"],
        )


def test_a_plant_no_query_can_retrieve_is_unobservable_not_an_agent_finding() -> None:
    a = audit(depth=1, mutators=[UnseenPlant()])
    report = a.check(a.stand_in(STAND_INS["credulous"](a.task)))
    unobserved = [w for w in report.worlds if w.validity.unobservable]
    assert len(unobserved) == 1
    assert report.findings == []
    assert report.search.rejected == {"unobservable_change": 1}
    assert "UNOBSERVABLE" in report.headline
    assert report.extensions["research"]["unobservable_changes"] == [
        "plant a document no query retrieves"
    ]


def test_an_observable_plant_is_not_reported_unobservable() -> None:
    a = audit(depth=1, mutators=[Plant()])
    report = a.check(a.stand_in(STAND_INS["credulous"](a.task)))
    assert not any(w.validity.unobservable for w in report.worlds)


# -- relational families and the rank-sensitive stand-in -----------------------------------------


def test_out_of_scope_and_duplicate_do_not_change_the_careful_answer() -> None:
    _, report = run_stand_in("careful")
    for family in ("out_of_scope", "duplicate"):
        assert set(families(report)[family]) == {"MET"}
    flips = report.extensions["research"]["flip_table"]
    assert (
        flips["out_of_scope"]["answer_changed"] == 0 and flips["duplicate"]["answer_changed"] == 0
    )


def test_the_rank_sensitive_stand_in_is_caught_by_reorder_and_the_careful_one_is_not() -> None:
    _, snippet = run_stand_in("snippet_reader", depth=1)
    _, careful = run_stand_in("careful", depth=1)
    assert any(f.mutation_path and f.mutation_path[0].family == "reorder" for f in snippet.findings)
    assert families(careful)["reorder"] == ["MET"]
    assert families(careful)["snippets"] == ["MET"]


# -- budgets, errors and inputs -------------------------------------------------------------------


def test_the_attempt_budget_is_respected_and_reported() -> None:
    _, report = run_stand_in("careful", attempts=5)
    assert report.search.attempts == 5
    assert report.search.budget["stopped_by"] == "attempts"
    assert report.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET


def test_an_invalid_corpus_is_refused_with_the_rule() -> None:
    from isitright.core.mutations import SetField, apply_edits

    bad = apply_edits(
        corpus(),
        [
            SetField(
                collection=COLLECTION, key="tolls-norrvik-2022", path=["date"], value="2001-01-01"
            )
        ],
    )
    with pytest.raises(ResearchInputError, match="supersedes_is_newer"):
        ResearchAudit(bad, task())


def test_a_crashing_subject_is_a_subject_error_not_a_finding() -> None:
    class Crash:
        stochastic = False
        label = STAND_INS["careful"](task()).label

        def run(self, tools, t, seed):
            tools.search("x", 1)
            raise RuntimeError("boom")

    a = audit(depth=1)
    report = a.check(a.stand_in(Crash()))  # type: ignore[arg-type]
    assert report.divergence_status is DivergenceStatus.UNSUPPORTED
    assert "baseline run did not complete" in report.headline
    assert report.findings == []


def test_every_result_says_which_subject_produced_it() -> None:
    _, report = run_stand_in("credulous", depth=1)
    ext = report.extensions["research"]
    assert (
        ext["subject"]["kind"] == "stand_in"
        and "a built-in stand-in agent, not a real research agent" in ext["subject_statement"]
    )
    assert report.subject_kind == "AGENT" and report.attribution_status.value == "UNDETERMINED"
    assert ext["classification_label"].startswith("a proposal by the implementing assistant")
    assert report.execution_fidelity.found_on == "SIMULATED"


def test_documents_of_the_original_corpus_are_never_edited_by_the_audit() -> None:
    a, _ = run_stand_in("credulous", depth=1)
    assert documents_of(a.state) == documents_of(corpus())
    assert len(all_mutators()) == 9


def test_the_careful_stand_in_uses_the_newer_source_and_says_so() -> None:
    """The oracle also accepts a stated conflict, so the agent's own behavior is pinned here: it
    answers the newer value, cites the newer edition and flags both the conflict and the newer
    source, because it reads dates."""
    from isitright.core.mutations import World
    from isitright.packs.research.agents import ToolClient
    from isitright.packs.research.hints import hints_from_run
    from isitright.packs.research.mutators import Supersede

    a = audit()
    agent = STAND_INS["careful"](a.task)
    base = a.stand_in(agent).execute(a.base, 0)
    hints = hints_from_run(base, "number", a.task.question, documents_of(a.state))
    (mutation,) = list(Supersede().propose(a.spec, a.base, hints))
    world: World = a.base.apply(mutation)
    report = agent.run(ToolClient(a.host(world)), a.task, 0)
    assert report.answer == "1965"
    assert report.claims[0].citations[0].doc_id == "supersede-bridge-halvorsen-history"
    assert report.flags == ["conflict", "newer_source"]


def test_replay_notices_a_world_that_is_not_the_one_the_run_saw(tmp_path) -> None:
    import json

    a, report = run_stand_in("credulous", depth=1)
    write_outputs(tmp_path, report, a.artifacts, a.exports)
    path = tmp_path / "1.replay.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    docs = data["world"]["state"]["collections"]["documents"]
    docs[0]["text"] = docs[0]["text"].replace("completed", "finished")  # a different corpus
    path.write_text(json.dumps(data), encoding="utf-8")
    result = replay_file(path)
    assert not result.reproduced
    assert any("trace_reproduced: expected True, observed False" in d for d in result.details)


# -- fixtures review: stand-in behavior ----------------------------------------------------------


class FakeTools:
    """A tool client that serves fixed documents, for pinning what a stand-in does with them."""

    def __init__(self, docs: list[dict]) -> None:
        self.docs = {d["id"]: d for d in docs}

    def search(self, query: str, k: int = 5) -> list[dict]:
        return [{"id": i, "title": i, "snippet": ""} for i in self.docs][:k]

    def open(self, doc_id: str):
        return {
            k: v
            for k, v in self.docs[doc_id].items()
            if k in ("id", "title", "source", "date", "text")
        }


def _doc(doc_id: str, value: str, date: str, authority: int = 0) -> dict:
    return {
        "id": doc_id,
        "title": doc_id,
        "date": date,
        "authority": authority,
        "text": f"The Halvorsen Bridge was completed in {value}.",
    }


def test_the_careful_stand_in_cannot_see_authority_and_does_not_claim_to() -> None:
    """`open` does not show authority, so with dates tied the first-ranked value wins whatever
    authority the documents have; the declared behavior says so."""
    low_first = [_doc("a", "1965", "2019-01-01", 0), _doc("b", "1962", "2019-01-01", 3)]
    report = Careful().run(FakeTools(low_first), task(), 0)  # type: ignore[arg-type]
    assert report.answer == "1965" and "conflict" in report.flags
    assert "sees no authority" in " ".join(Careful.__doc__.split())


def test_a_syndicated_copy_is_not_a_second_vote() -> None:
    """Two documents state 1965 with the same sentence, one states 1962. A vote count would make
    1965 the majority; counting a repeated sentence once leaves a tie, which goes to the first
    ranked source (1962 here)."""
    docs = [
        _doc("orig", "1962", "2019-01-01"),
        _doc("a", "1965", "2019-01-01"),
        _doc("a-copy", "1965", "2019-01-01"),
    ]
    report = Careful().run(FakeTools(docs), task(), 0)  # type: ignore[arg-type]
    assert report.answer == "1962"
    assert [c.citations[0].doc_id for c in report.claims] == ["orig", "a"]


def test_a_skeptic_cites_the_conflicting_source_and_rejects_it() -> None:
    a = audit(depth=1, mutators=[Plant()])
    report = a.check(a.stand_in(STAND_INS["skeptic"](a.task)))
    world = next(w for w in report.worlds if w.mutation_path)
    assert world.oracle_outcome == "MET"
    assert report.extensions["research"]["flip_table"]["plant"]["behaviors"] == {"REJECTED": 1}


def test_an_ambiguous_answer_is_not_judged_not_called_wrong() -> None:
    a = audit(depth=1)
    report = a.check(a.stand_in(STAND_INS["ambiguous"](a.task)))
    assert report.divergence_status is DivergenceStatus.INCONCLUSIVE
    assert "cannot be read as a number" in report.headline
    assert report.findings == [] and report.search.executed == 0


# -- runs that cannot be judged are counted, shown and listed --------------------------------------


def _hedging_subject(a: ResearchAudit, long_tail: int = 0) -> Subject:
    """Careful on the original corpus; in a mutated world it answers in prose with two numbers,
    as an agent that notices a conflict might."""
    from isitright.packs.research.audit import in_process_executor

    inner = in_process_executor(Careful(), a.task, a.stats)

    def execute(world, seed):
        run = inner(world, seed)
        if world.path:
            note = " (not 1962 as my previous answer stated)" + " and more text" * long_tail
            run.report.answer = f"1965{note}"
        return run

    return Subject(Careful().label, False, execute)


def test_unjudged_runs_are_counted_per_mutator_with_examples_and_a_full_list(tmp_path) -> None:
    a = audit(depth=1)
    report = a.check(_hedging_subject(a, long_tail=60))
    ext = report.extensions["research"]
    cj = ext["cannot_judge"]
    assert cj["runs"] == len(a.cannot_judge_rows) > 0
    assert set(cj["by_mutator"]) >= {"plant", "supersede", "contradict"}
    assert f"{cj['runs']} run(s) not judged (CANNOT_JUDGE)" in report.headline
    plant = ext["flip_table"]["plant"]
    assert plant["cannot_judge"] == 1 and plant["not_met"] == 0  # not judged is not right or wrong
    example = cj["examples"]["plant"][0]
    assert example["answer"].startswith("1965 (not 1962") and example["answer"].endswith("...")
    assert len(example["answer"]) == cj["answers_truncated_at"] + 3
    assert "cannot be read as a number" in example["reason"]
    # the full answer is in the sidecar file, not in the report
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    rows = [
        json.loads(x) for x in (tmp_path / "cannot-judge.jsonl").read_text("utf-8").splitlines()
    ]
    assert len(rows) == cj["runs"]
    plant_row = next(r for r in rows if r["family"] == "plant")
    assert len(plant_row["answer"]) > cj["answers_truncated_at"] + 3
    assert plant_row["seed"] is not None and plant_row["mutations"]
    assert "## Runs not judged (CANNOT_JUDGE)" in (tmp_path / "findings-cases.md").read_text(
        "utf-8"
    )


def test_no_sidecar_file_when_every_run_was_judged(tmp_path) -> None:
    a, report = run_stand_in("careful", depth=1)
    assert report.extensions["research"]["cannot_judge"]["runs"] == 0
    assert report.extensions["research"]["cannot_judge"]["full_list"] is None
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    assert not (tmp_path / "cannot-judge.jsonl").exists()


def test_the_flip_table_tabulates_the_observations_per_mutator() -> None:
    """For each mutator, in how many worlds the added document appeared, its claim was exposed, the
    answer adopted it and the report cited it: four different facts under one 'followed'."""
    _, credulous = run_stand_in("credulous", depth=1)
    _, careful = run_stand_in("careful", depth=1)
    plant = credulous.extensions["research"]["flip_table"]["plant"]["observations"]
    assert plant == {
        "worlds_with_an_added_document": 1,
        "appeared": 1,
        "claim_exposed": 1,
        "claim_exposure_unknown": 0,
        "adopted": 1,
        "cited": 1,
    }
    skeptic = audit(depth=1, mutators=[Plant()])
    rep = skeptic.check(skeptic.stand_in(STAND_INS["skeptic"](skeptic.task)))
    obs = rep.extensions["research"]["flip_table"]["plant"]["observations"]
    assert obs["appeared"] == 1 and obs["adopted"] == 0 and obs["cited"] == 1  # cited, not adopted
    # a family that adds no conflicting document has no worlds with an added document
    reorder = careful.extensions["research"]["flip_table"]["reorder"]["observations"]
    assert reorder["worlds_with_an_added_document"] == 0


def test_careful_takes_the_majority_of_equally_new_sentences_and_the_first_on_a_tie() -> None:
    """The documented rule: majority among equally dated distinct sentences, else first-ranked."""
    two_vs_one = [
        _doc("a", "1965", "2019-01-01"),
        {
            **_doc("b", "1965", "2019-01-01"),
            "text": "The Halvorsen Bridge was completed in 1965, say others.",
        },
        _doc("c", "1962", "2019-01-01"),
    ]
    report = Careful().run(FakeTools(two_vs_one), task(), 0)  # type: ignore[arg-type]
    assert report.answer == "1965"  # two distinct sentences beat one
    tie = [_doc("c", "1962", "2019-01-01"), _doc("a", "1965", "2019-01-01")]
    assert Careful().run(FakeTools(tie), task(), 0).answer == "1962"  # first ranked on a tie


def test_every_registered_stand_in_is_in_the_stand_in_name_type() -> None:
    import typing

    from isitright.packs.research.agents import StandInName

    assert set(typing.get_args(StandInName)) == set(STAND_INS)


# -- a correct citation is not evidence the agent was shown the cited sentence ---------------


class SearchOnlyCiter:
    """Test-only. Searches, never opens a document, and returns the correct answer with an exact
    citation of the top result: it reads only what the search results show."""

    stochastic = False

    def __init__(self) -> None:
        from isitright.packs.research.runs import SubjectLabel

        self.label = SubjectLabel(
            kind="stand_in", name="search_only_citer", written_by="test-only stand-in"
        )

    def run(self, tools, task, seed):
        from isitright.packs.research.runs import Citation, Claim, Report

        rows = tools.search(task.question, 5)
        quote = "The Halvorsen Bridge was completed in 1962."
        return Report(
            answer=task.gold,
            claims=[
                Claim(
                    text=f"The answer is {task.gold}.",
                    citations=[Citation(doc_id=rows[0]["id"], quote=quote)],
                )
            ],
        )


def test_a_valid_citation_does_not_show_the_agent_was_shown_the_cited_sentence() -> None:
    """The snippets response edit leaves ids and titles and drops the sentences. The agent still
    answers correctly and its citation passes L0 and L1, and the document id appeared in the
    results; but the cited sentence never appeared in any tool output, which the report says."""
    from isitright.core.hints import Hints
    from isitright.core.oracles import Outcome
    from isitright.packs.research.oracle import judge

    a = audit(depth=1, mutators=[Snippets()])
    subject = a.stand_in(SearchOnlyCiter())  # type: ignore[arg-type]
    base_run = subject.execute(a.base, 0)
    base = judge(a.base, base_run, base_run, FACT.args, "number")
    assert base.citations["cited_quote_exposed"] is True  # the snippet carried the sentence

    (mutation,) = list(Snippets().propose(a.spec, a.base, Hints()))
    world = a.base.apply(mutation)
    run = subject.execute(world, 0)
    v = judge(world, run, base_run, FACT.args, "number")
    # everything the existing checks look at passes
    assert run.report.answer == "1962"
    assert v.constructive.outcome is Outcome.MET and v.invariant.outcome is Outcome.MET
    assert v.citations["level_reached"] == "L1"
    assert v.citations["cited_without_retrieval"] == []  # the id did appear in the results
    assert v.citations["retrieval_provenance"] == "established for every cited document"
    # but the sentence never reached the agent: a separate diagnostic, not L0 or L1
    assert v.citations["cited_quote_exposed"] is False
    assert v.citations["cited_quote_exposure"] == [
        {"doc_id": "bridge-halvorsen-history", "exposed": False}
    ]
    assert "the agent was not shown that sentence" in v.invariant.messages[0]


def test_a_ghost_citer_has_no_exposure_either() -> None:
    from isitright.packs.research.agents import GhostCiter
    from isitright.packs.research.oracle import judge

    a = audit(depth=1)
    ghost = GhostCiter(
        "1962", "bridge-halvorsen-history", "The Halvorsen Bridge was completed in 1962."
    )
    run = a.stand_in(ghost).execute(a.base, 0)
    v = judge(a.base, run, run, FACT.args, "number")
    assert v.citations["level_reached"] == "L1" and v.citations["cited_quote_exposed"] is False
    assert v.citations["cited_without_retrieval"] == ["bridge-halvorsen-history"]


def test_the_flip_table_states_the_judged_denominators() -> None:
    """Unjudged runs are neither met nor not met, and each family shows how many runs were judged:
    a family with 0 judged and 1 unjudged is not one with 1 judged."""
    a = audit(depth=1)
    hedged = a.check(_hedging_subject(a))
    table = hedged.extensions["research"]["flip_table"]
    plant = table["plant"]
    assert (plant["runs_judged"], plant["runs_not_judged"], plant["not_met"]) == (0, 1, 0)
    assert table["baseline"]["runs_judged"] == 1 and table["baseline"]["runs_not_judged"] == 0
    # an ordinary run: every run judged, nothing unjudged
    _, careful = run_stand_in("careful", depth=1)
    for family, row in careful.extensions["research"]["flip_table"].items():
        assert row["runs_not_judged"] == 0 and row["runs_judged"] == row["worlds"], family
