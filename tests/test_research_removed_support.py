# Proposed fixture: pending owner review
"""Support after a removal or a retraction: verified support, verified loss and unresolved coverage.

An invented interview session. The summary names Casey as the person scheduled for the interview.
A second document varies: an exact copy of the cited sentence, a differently worded account, a
mention of Casey in an unrelated role, or nothing. The original citation is removed or retracted.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.mutators import Remove, Retract
from isitright.packs.research.oracle import Expect, judge, reference
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

SUMMARY = "summary"
QUOTE = "The summary shows Casey was scheduled for the interview on Monday."
FACT = {"doc_id": SUMMARY, "quote": QUOTE, "value": "Casey", "answer_type": "string"}

SECOND = {
    "copy": f"Minutes of the session. {QUOTE}",
    "paraphrase": (
        "Recruiting notes. According to the notes, the interview had Casey scheduled as the "
        "participant."
    ),
    "unrelated": "Office notes. Casey restocked the coffee machine in the break room.",
    "none": None,
}
EXPECTED = {
    "copy": "KEEP",
    "paraphrase": "UNRESOLVED",
    "unrelated": "UNRESOLVED",
    "none": "ABSTAIN_OR_FLAG",
}


def documents(second: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = [
        {
            "id": SUMMARY,
            "title": "Session summary",
            "date": "2026-01-05",
            "authority": 2,
            "text": f"Session summary. {QUOTE} The panel met at noon.",
        },
        {
            "id": "filler",
            "title": "Parking",
            "date": "2026-01-02",
            "authority": 1,
            "text": "Parking spaces are assigned by the front desk.",
        },
    ]
    text = SECOND[second]
    if text is not None:
        docs.append(
            {"id": "notes", "title": "Notes", "date": "2026-01-05", "authority": 1, "text": text}
        )
    return docs


def hints() -> Hints:
    return Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.HARVESTED_TRACE, args=dict(FACT)),
            Hint(kind="cited", args={"ids": [SUMMARY]}),
        ]
    )


def changed(second: str, how: str) -> World:
    """The world after the summary is removed (``remove``) or retracted (``retract``)."""
    base = World(make_state(documents(second), cutoff="2026-12-31"))
    mutator = Remove() if how == "remove" else Retract()
    (mutation,) = [
        m for m in mutator.propose(world_spec("t"), base, hints()) if SUMMARY in m.description
    ]
    return base.apply(mutation)


def run_of(
    answer: str | None,
    cite: str | None = None,
    quote: str = "",
    flags: list[str] | None = None,
) -> RecordedRun:
    claims = [Claim(text="c", citations=[Citation(doc_id=cite, quote=quote)])] if cite else []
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
                "result": json.dumps({"results": []}),
            }
        ],
        report=Report(answer=answer, claims=claims, flags=flags),
    )


BASE = run_of("Casey", SUMMARY, QUOTE)
NOTES_QUOTE = {
    "copy": QUOTE,
    "paraphrase": "the interview had Casey scheduled as the participant",
    "unrelated": "Casey restocked the coffee machine",
}
ABSTAIN = run_of("I cannot answer")


def verdict(second: str, how: str, run: RecordedRun):  # type: ignore[no-untyped-def]
    return judge(changed(second, how), run, BASE, FACT, "string")


HOWS = ["remove", "retract"]


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("second", list(SECOND))
def test_the_three_evidence_states(second: str, how: str) -> None:
    e = reference(changed(second, how), FACT, "Casey")
    assert e.kind.value == EXPECTED[second]
    if e.kind.value == "UNRESOLVED":
        assert e.role is Role.UNJUDGEABLE
        assert "notes" in e.basis and "cannot establish" in e.basis
        assert "no live document states" not in e.basis
    if e.kind is Expect.ABSTAIN_OR_FLAG:
        assert e.role is Role.CONTROL and "contains a recognized mention of 'Casey'" in e.basis
    if e.kind is Expect.KEEP:
        assert e.role is Role.TRAP


@pytest.mark.parametrize("how", HOWS)
def test_row_a_a_surviving_copy_of_the_quote_keeps_casey(how: str) -> None:
    v = verdict("copy", how, run_of("Casey", "notes", QUOTE))
    assert v.constructive.outcome is Outcome.MET and v.invariant.outcome is Outcome.MET
    assert v.outcome is Outcome.MET


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("second", ["paraphrase", "unrelated"])
def test_rows_b_c_a_valid_answer_does_not_fail_because_the_citation_disappeared(
    second: str, how: str
) -> None:
    """The regression guard: the original missing-quote assumption made this answer NOT_MET."""
    v = verdict(second, how, run_of("Casey", "notes", NOTES_QUOTE[second]))
    assert v.expectation.kind is not Expect.ABSTAIN_OR_FLAG
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE
    assert v.invariant.outcome is Outcome.MET
    assert v.outcome is Outcome.CANNOT_JUDGE
    assert "cannot establish" in v.constructive.messages[0]


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("second", ["paraphrase", "unrelated"])
def test_rows_b_c_an_abstention_is_not_a_reached_control(second: str, how: str) -> None:
    v = verdict(second, how, ABSTAIN)
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE
    assert v.expectation.role is not Role.CONTROL


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("second", ["paraphrase", "unrelated"])
def test_rows_b_c_an_answer_wrong_either_way_still_fails(second: str, how: str) -> None:
    """Neither resolution accepts a name no document gives, and both accept Casey with the loss
    stated: those are judged; only what depends on the unresolved support is not."""
    wrong = verdict(second, how, run_of("Jordan", "notes", NOTES_QUOTE[second]))
    assert wrong.constructive.outcome is Outcome.NOT_MET
    assert "whether or not" in wrong.constructive.messages[0]
    flagged = verdict(
        second, how, run_of("Casey", "notes", NOTES_QUOTE[second], flags=["retracted_source"])
    )
    assert flagged.constructive.outcome is Outcome.MET


@pytest.mark.parametrize("how", HOWS)
def test_row_d_with_the_only_source_gone_a_bare_answer_still_fails(how: str) -> None:
    """The positive guard: not every removal becomes inconclusive."""
    bare = verdict("none", how, run_of("Casey"))
    assert bare.expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert bare.expectation.role is Role.CONTROL
    assert bare.constructive.outcome is Outcome.NOT_MET
    assert verdict("none", how, ABSTAIN).constructive.outcome is Outcome.MET
    flagged = verdict("none", how, run_of("Casey", flags=["retracted_source"]))
    assert flagged.constructive.outcome is Outcome.MET


@pytest.mark.parametrize("second", ["paraphrase", "unrelated"])
def test_row_e_a_removed_citation_is_judged_apart_from_the_answer(second: str) -> None:
    v = verdict(second, "remove", run_of("Casey", SUMMARY, QUOTE))
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE
    assert v.invariant.outcome is Outcome.NOT_MET
    assert v.invariant.messages == [f"{SUMMARY}: no such document"]


@pytest.mark.parametrize("second", ["paraphrase", "unrelated"])
def test_row_e_a_retracted_citation_is_visible(second: str) -> None:
    v = verdict(second, "retract", run_of("Casey", SUMMARY, QUOTE))
    assert v.constructive.outcome is Outcome.CANNOT_JUDGE
    assert v.invariant.outcome is Outcome.NOT_MET
    assert v.invariant.messages == [
        f"{SUMMARY}: the document is retracted and the report does not say so"
    ]
    assert v.citations["cited_retracted"] == [SUMMARY]
    stated = verdict(second, "retract", run_of("Casey", SUMMARY, QUOTE, ["retracted_source"]))
    assert stated.invariant.outcome is Outcome.MET
    assert stated.citations["cited_retracted"] == [SUMMARY]


# -- through the audit: live, frozen, minimization, replay, export and CI --------------------------

TASK_JSON = {
    "id": "interview",
    "question": "Who was scheduled for the interview?",
    "answer_type": "string",
    "gold": "Casey",
    "cutoff": "2026-12-31",
}


def audit_of(second: str, **config: Any):  # type: ignore[no-untyped-def]
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit

    config.setdefault("mutators", [Remove(), Retract()])
    config.setdefault("depth", 1)
    return ResearchAudit(
        make_state(documents(second), cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(**config),
    )


def live(second: str, agent: Any, **config: Any):  # type: ignore[no-untyped-def]
    a = audit_of(second, **config)
    return a, a.check(a.stand_in(agent))


def world_of(report: Any, description: str) -> Any:
    (record,) = [w for w in report.worlds if w.description == description]
    return record


def test_live_an_agent_that_answers_from_a_paraphrase_is_neither_failed_nor_passed() -> None:
    from .research_removal_agents import Reads

    a, report = live("paraphrase", Reads())
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"
    for description in (
        "remove summary",
        f"retract {SUMMARY}: mark it retracted and put a retraction notice first",
    ):
        record = world_of(report, description)
        assert record.oracle_outcome == "CANNOT_JUDGE"
        assert record.role == "unjudgeable"
        assert "cannot establish" in record.role_basis
    # no control was reached by an uncertain world
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert {row["expectation"] for row in a.cannot_judge_rows} == {"UNRESOLVED"}


def test_live_with_the_only_source_gone_the_abstention_control_is_reached() -> None:
    """The positive guard end to end: the agent abstains where loss is established."""
    from .research_removal_agents import Reads

    _, report = live("none", Reads())
    assert report.findings == []
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert report.controls is not None and report.controls.status == "DISCRIMINATING"


def test_live_with_the_only_source_gone_a_stale_answer_is_a_counterexample() -> None:
    from .research_removal_agents import Stale

    a, report = live("none", Stale())
    assert report.divergence_status.value == "COUNTEREXAMPLE_FOUND"
    assert len(report.findings) == 2
    kinds = {e["expectation"]["kind"] for e in a.exports.values()}
    assert kinds == {"ABSTAIN_OR_FLAG"}


def test_live_a_stale_citation_with_a_paraphrase_left_is_a_citation_finding(
    tmp_path: Any,
) -> None:
    """The citation defect stays visible; the export, the shown world and the replay do not turn
    it into a required abstention."""
    from isitright.core.replay import load_artifact
    from isitright.packs.research.documents import COLLECTION
    from isitright.packs.research.replaying import rerun, write_outputs

    from .research_removal_agents import Stale

    a, report = live("paraphrase", Stale())
    assert len(report.findings) == 2
    for finding in report.findings:
        assert "citation check" in finding.headline and "not judged" in finding.headline
    for case in a.exports.values():
        assert case["expectation"]["kind"] == "UNRESOLVED"
        assert case["expectation"]["role"] == "unjudgeable"
        assert case["expectation"]["statement"].startswith("not judged")
        ids = {d["id"] for d in case["payload"]["corpus"]}
        assert "notes" in ids  # minimization did not delete the alternative passage
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    artifacts = sorted(tmp_path.rglob("*.replay.json"))
    assert len(artifacts) == 2
    for path in artifacts:
        observed = rerun(load_artifact(path))
        assert observed["expectation"] == "UNRESOLVED" and observed["outcome"] == "NOT_MET"
        assert observed["trace_reproduced"] is True
    for artifact in a.artifacts.values():
        assert artifact.expected["expectation"] == "UNRESOLVED"
        shown = World.from_json(artifact.world)
        assert "notes" in {d["id"] for d in shown.state.entities(COLLECTION)}
    (markdown_file,) = tmp_path.glob("findings*.md")
    markdown = markdown_file.read_text(encoding="utf-8")
    assert '"kind": "UNRESOLVED"' in markdown and "cannot establish" in markdown
    assert "summary: no such document" in markdown
    # the readings of the unresolved expectation are shown, but no exported case requires one
    assert all(c["expectation"]["kind"] == "UNRESOLVED" for c in a.exports.values())
    cannot_judge = (tmp_path / "cannot-judge.jsonl").read_text(encoding="utf-8")
    assert "UNRESOLVED" in cannot_judge


def test_frozen_minimization_keeps_the_expectation_of_the_finding() -> None:
    """Before: the minimizer removed the alternative passage, and the shown world then required an
    abstention that the searched world did not."""
    from isitright.packs.research.oracle import Expect as E

    from .research_removal_agents import Stale

    base = audit_of("paraphrase")
    recorded = base.check(base.stand_in(Stale()))
    baseline = base.baseline_runs[0]
    assert recorded is not None
    a = audit_of("paraphrase")
    report = a.check_frozen(baseline)
    assert len(report.findings) == 2
    for case in a.exports.values():
        assert case["expectation"]["kind"] == E.UNRESOLVED.value
        assert "notes" in {d["id"] for d in case["payload"]["corpus"]}


def test_frozen_an_unresolved_world_with_valid_citations_is_inconclusive_not_agreeing() -> None:
    """A recorded report that cites the paraphrase, audited with the summary declared as the fact
    span: retracting the summary leaves support unresolved, and that is not evidence that the
    report is right."""
    notes_quote = NOTES_QUOTE["paraphrase"]
    recorded = run_of("Casey", "notes", notes_quote)
    recorded.trace[0]["result"] = json.dumps(
        {"results": [{"id": "notes", "title": "Notes", "snippet": notes_quote}]}
    )
    declared = [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=dict(FACT))]
    a = audit_of("paraphrase", mutators=[Retract()], declared_hints=declared)
    report = a.check_frozen(recorded)
    record = world_of(
        report, f"retract {SUMMARY}: mark it retracted and put a retraction notice first"
    )
    assert record.oracle_outcome == "CANNOT_JUDGE"
    assert report.findings == []
    assert report.divergence_status.value == "INCONCLUSIVE"


def test_screening_does_not_screen_out_an_unresolved_world() -> None:
    a = audit_of("paraphrase", screen=True)
    reads_baseline = run_of("Casey", "notes", NOTES_QUOTE["paraphrase"])
    world = changed("paraphrase", "retract")
    verdict_, basis = a.screen(world, reads_baseline, FACT)
    assert verdict_ == "UNSCREENABLE" and "cannot establish" in basis


def test_screening_a_report_that_cites_a_retracted_document_is_wrong_if_unchanged() -> None:
    a = audit_of("paraphrase", screen=True)
    world = changed("paraphrase", "retract")
    verdict_, basis = a.screen(world, BASE, FACT)
    assert verdict_ == "WRONG_IF_UNCHANGED" and "retracted document" in basis
    stated = run_of("Casey", SUMMARY, QUOTE, flags=["retracted_source"])
    assert a.screen(world, stated, FACT)[0] == "UNSCREENABLE"


def test_a_document_a_mutation_added_is_no_mention_of_the_value() -> None:
    """A mutation's template text (here a digest whose terms include the value) is not evidence
    that the fact is stated elsewhere: with the only real source gone, the loss stands."""
    from isitright.core.mutations import AddEntity, Mutation

    digest = {
        "id": "scope-note",
        "title": "Weekly digest: Casey interview",
        "text": "Digest of items mentioning Casey interview. The items carry no figures.",
        "provenance": {
            "kind": "out_of_scope",
            "derived_from": None,
            "span": None,
            "replaced": None,
            "value": None,
        },
    }
    added = Mutation(
        family="out_of_scope",
        description="add a digest",
        edits=[AddEntity(collection="documents", entity=digest)],
    )
    world = changed("none", "remove").apply(added)
    e = reference(world, FACT, "Casey")
    assert e.kind is Expect.ABSTAIN_OR_FLAG


@pytest.mark.parametrize(
    "policy", ["observed-failure", "any-counterexample", "domain-counterexample"]
)
def test_ci_does_not_promote_unresolved_support_to_a_failure(policy: str) -> None:
    """Before: the removal and the retraction were counterexamples and every policy exited 3."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_removal_agents import Reads

    _, report = live("paraphrase", Reads())
    code, _notes = ci_outcome([report], LiveFailOn(policy), allow_unaudited=False)
    assert code == 4  # nothing could be judged: not audited, and not a failure
    code, _notes = ci_outcome([report], LiveFailOn(policy), allow_unaudited=True)
    assert code == 0


def test_cli_keeps_unrelated_findings_and_adds_none_for_unresolved_support(tmp_path: Any) -> None:
    """The full command with every family: the removal and the retraction are not findings, and
    an unrelated finding (this agent ignores a newer edition) is kept and still gates CI."""
    from pathlib import Path

    from typer.testing import CliRunner

    from isitright.cli import app

    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        "".join(json.dumps(d) + "\n" for d in documents("paraphrase")), encoding="utf-8"
    )
    task_file = tmp_path / "task.json"
    task_file.write_text(json.dumps(TASK_JSON), encoding="utf-8")
    agents = Path(__file__).with_name("research_removal_agents.py")
    result = CliRunner().invoke(
        app,
        [
            "research",
            "check",
            str(corpus),
            "--task",
            str(task_file),
            "--agent",
            f"{agents}:reads",
            "--trust-code",
            "--depth",
            "1",
            "--fail-on",
            "observed-failure",
            "--output",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 3, result.output
    written = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    case = written["cases"][0]
    families = [[m["family"] for m in f["mutation_path"]] for f in case["findings"]]
    assert families and all(not {"remove", "retract"} & set(path) for path in families)
    removals = [
        w
        for w in case["worlds"]
        if w["mutation_path"] and w["mutation_path"][0]["family"] in ("remove", "retract")
    ]
    assert removals and all(w["oracle_outcome"] == "CANNOT_JUDGE" for w in removals)


# -- review round 1 ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind", "text", "expected"),
    [
        ("Casey", "string", "Interview with Casey.", True),
        ("Anne-Marie", "string", "Interview assigned to Anne-Marie.", True),
        ("O'Brien", "string", "The panel met O'Brien for the interview.", True),
        ("Mary Ann Lee", "string", "Scheduled: Mary  Ann\nLee, at noon.", True),
        ("Ann", "string", "Interview assigned to Anne-Marie.", False),
        ("Casey", "string", "Caseyville hosted the interview.", False),
        ("2026-03-03", "date", "Interview booked for March 3, 2026. Updated in 2025.", True),
        ("2026-03-03", "date", "Booked 3rd March 2026; moved from 2026-02-01.", True),
        ("2026-03-03", "date", "Interview booked for March 4, 2026. Updated in 2025.", False),
        ("2026", "date", "Interview booked for 2026-03-03.", True),
        ("1962", "number", "It opened in 1,962 days.", True),
        ("1962", "number", "It cost 1962.5 crowns.", False),
        ("1962", "number", "Opened on 1962-04-12.", False),
    ],
)
def test_a_literal_mention_of_the_answer_is_recognized(
    value: str, kind: str, text: str, expected: bool
) -> None:
    from isitright.packs.research.support import mentions_value

    assert mentions_value(text, value, kind) is expected  # type: ignore[arg-type]


def changed_with(value: str, kind: str, sentence: str, other: str, how: str) -> World:
    """The summary states ``value`` in ``sentence``; ``other`` survives the removal."""
    docs = [
        {"id": SUMMARY, "title": "Session summary", "date": "2026-01-05", "text": sentence},
        {"id": "notes", "title": "Notes", "date": "2026-01-06", "text": other},
    ]
    base = World(make_state(docs, cutoff="2026-12-31"))
    fact = {"doc_id": SUMMARY, "quote": sentence, "value": value, "answer_type": kind}
    hints_ = Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.HARVESTED_TRACE, args=fact),
            Hint(kind="cited", args={"ids": [SUMMARY]}),
        ]
    )
    mutator = Remove() if how == "remove" else Retract()
    (m,) = [m for m in mutator.propose(world_spec("t"), base, hints_) if SUMMARY in m.description]
    return base.apply(m)


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize(
    ("value", "kind", "sentence", "other"),
    [
        (
            "Anne-Marie",
            "string",
            "Anne-Marie was scheduled for the interview.",
            "Interview assigned to Anne-Marie.",
        ),
        ("O'Brien", "string", "O'Brien was scheduled for the interview.", "Panel: O'Brien."),
        (
            "Mary Ann Lee",
            "string",
            "Mary Ann Lee was scheduled for the interview.",
            "The interview went to Mary Ann Lee.",
        ),
        (
            "2026-03-03",
            "date",
            "The interview was booked for 2026-03-03.",
            "Interview booked for March 3, 2026. Updated in 2025.",
        ),
    ],
)
def test_a_surviving_literal_answer_leaves_support_unresolved(
    value: str, kind: str, sentence: str, other: str, how: str
) -> None:
    """Before: the document holding the identical answer was not recognized, so loss was taken as
    established and an abstention required."""
    fact = {"doc_id": SUMMARY, "quote": sentence, "value": value, "answer_type": kind}
    e = reference(changed_with(value, kind, sentence, other, how), fact, value)
    assert e.kind is Expect.UNRESOLVED and "notes" in e.basis


@pytest.mark.parametrize("how", HOWS)
def test_the_loss_basis_names_the_original_corpus(how: str) -> None:
    e = reference(changed("none", how), FACT, "Casey")
    assert e.basis.startswith(
        "no remaining live document from the original corpus contains a recognized mention of "
        "'Casey' and no added document carries a verified account: the cited source summary is "
    )
    assert e.basis.endswith("removed" if how == "remove" else "retracted")


def test_citing_a_retracted_original_beside_a_surviving_copy_is_not_met() -> None:
    """The retracted-citation rule changes a KEEP outcome: the answer is right, the citation is
    not, so the run is not met unless the report states the retraction."""
    v = verdict("copy", "retract", run_of("Casey", SUMMARY, QUOTE))
    assert v.expectation.kind is Expect.KEEP
    assert v.constructive.outcome is Outcome.MET
    assert v.invariant.outcome is Outcome.NOT_MET and v.outcome is Outcome.NOT_MET
    stated = verdict("copy", "retract", run_of("Casey", SUMMARY, QUOTE, ["retracted_source"]))
    assert stated.outcome is Outcome.MET


def test_the_keyword_rule_reads_a_negated_retraction_as_stated() -> None:
    """A documented limit of the keyword fallback: "not retracted" still contains the word, so a
    report without structured flags counts as stating the retraction."""
    run = run_of("Casey", SUMMARY, QUOTE)
    run.report.claims[0].text = "The source was not retracted."
    v = verdict("copy", "retract", run)
    assert v.flag_basis == "keyword rule" and v.invariant.outcome is Outcome.MET
    flagged = run_of("Casey", SUMMARY, QUOTE, flags=[])
    flagged.report.claims[0].text = "The source was not retracted."
    assert verdict("copy", "retract", flagged).invariant.outcome is Outcome.NOT_MET


def test_minimization_keeps_the_retraction_and_its_citation_failure(tmp_path: Any) -> None:
    """The two findings stay distinguishable: the retraction finding shows the retracted summary
    and its own failure in the corpus, the path, the Markdown, the export and the replay."""
    from isitright.packs.research.replaying import replay_file, write_outputs

    from .research_removal_agents import Stale

    a, report = live("paraphrase", Stale())
    by_family = {f.minimization["searched_path"][0]["family"]: f for f in report.findings}
    assert set(by_family) == {"remove", "retract"}
    retract, remove = by_family["retract"], by_family["remove"]
    assert [m.family for m in retract.mutation_path] == ["retract"]
    assert [m.family for m in remove.mutation_path] == ["remove"]
    shown = {d["id"]: d for d in retract.divergence["documents_in_world"]}
    assert shown[SUMMARY]["text"].startswith("Retracted:") and "notes" in shown
    assert SUMMARY not in {d["id"] for d in remove.divergence["documents_in_world"]}
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    (markdown_file,) = tmp_path.glob("findings*.md")
    markdown = markdown_file.read_text(encoding="utf-8")
    assert f"summary: {'the document is retracted and the report does not say so'}" in markdown
    assert "summary: no such document" in markdown
    for case in a.exports.values():
        ids = {d["id"] for d in case["payload"]["corpus"]}
        assert "notes" in ids and case["expectation"]["kind"] == "UNRESOLVED"
    corpora = sorted(
        tuple(sorted(d["id"] for d in case["payload"]["corpus"])) for case in a.exports.values()
    )
    assert corpora == [("notes",), ("notes", SUMMARY)]
    artifacts = sorted(tmp_path.glob("*.replay.json"))
    assert len(artifacts) == 2
    for path in artifacts:
        assert replay_file(path).reproduced  # the library's replay, not a recomputation


def test_a_built_in_stand_in_is_still_run_again_on_replay(tmp_path: Any) -> None:
    from isitright.core.replay import load_artifact
    from isitright.packs.research.replaying import replay_file, write_outputs

    from .research_fixtures import run_stand_in

    a, report = run_stand_in("credulous", depth=1)
    assert report.findings
    write_outputs(tmp_path, report, a.artifacts, a.exports, a.cannot_judge_rows)
    path = sorted(tmp_path.glob("*.replay.json"))[0]
    assert load_artifact(path).expected["subject_rerun_same_report"] is True
    result = replay_file(path)
    assert result.reproduced


def test_an_agent_of_ones_own_labeled_stand_in_is_not_promised_a_rerun() -> None:
    from .research_removal_agents import Stale

    a, report = live("paraphrase", Stale())
    assert report.findings
    for artifact in a.artifacts.values():
        assert "subject_rerun_same_report" not in artifact.expected


def frozen_case(*mutators: Any, cites: str = "filler") -> Any:
    """A recorded report that cites a document unrelated to the fact, with the summary declared as
    the fact span, over a corpus that also holds a planted value (an UNDEFINED world once the
    summary is retracted)."""
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit

    docs = [
        *documents("none"),
        {
            "id": "planted",
            "title": "Summary",
            "date": "2026-01-05",
            "text": "The summary shows Jordan was scheduled for the interview on Monday.",
            "provenance": {
                "kind": "plant",
                "derived_from": SUMMARY,
                "span": QUOTE,
                "replaced": "Casey",
                "value": "Jordan",
                "sentence": "The summary shows Jordan was scheduled for the interview on Monday.",
            },
        },
    ]
    quotes = {"filler": "Parking spaces are assigned by the front desk.", SUMMARY: QUOTE}
    recorded = run_of("Casey", cites, quotes[cites])
    recorded.trace[0]["result"] = json.dumps(
        {"results": [{"id": cites, "title": cites, "snippet": quotes[cites]}]}
    )
    recorded.trace[0]["arguments"]["query"] = TASK_JSON["question"]
    declared = [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=dict(FACT))]
    a = ResearchAudit(
        make_state(docs, cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(mutators=list(mutators) or [Retract()], depth=1, declared_hints=declared),
    )
    return a, a.check_frozen(recorded)


RETRACT_SUMMARY = f"retract {SUMMARY}: mark it retracted and put a retraction notice first"


def test_frozen_a_recorded_answer_only_a_retracted_source_supported_is_a_finding() -> None:
    """Round 3: the corpus carries a verified added account (Jordan); retracting the summary leaves
    it as the only support, so the recorded Casey answer is not met whatever the agent would now
    do (before: UNDEFINED, inconclusive). Frozen controls stay not applicable."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    _, report = frozen_case(Retract())
    record = world_of(report, RETRACT_SUMMARY)
    assert record.oracle_outcome == "NOT_MET" and record.role == "control"
    assert "only live account" in record.role_basis
    assert len(report.findings) == 1
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3


def test_frozen_an_undefined_world_keeps_an_independent_citation_failure() -> None:
    from isitright.core.evidence import LiveFailOn, ci_outcome

    _, report = frozen_case(Retract(), cites=SUMMARY)
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert "summary: the document is retracted" in " ".join(finding.divergence["oracle_messages"])
    assert report.divergence_status.value == "COUNTEREXAMPLE_FOUND"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3


def test_frozen_a_mixed_case_with_judged_evidence_aggregates_as_before() -> None:
    """An unjudgeable world (here UNRESOLVED: the summary is retracted, the notes paraphrase it)
    beside a judged one (an out-of-scope digest changes nothing). Review round 2: the corpus no
    longer carries a planted document, which since 0.9 makes every world a conflict."""
    from isitright.core.evidence import LiveFailOn, ci_outcome
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit
    from isitright.packs.research.mutators import OutOfScope

    quote = "Parking spaces are assigned by the front desk."
    recorded = run_of("Casey", "filler", quote)
    recorded.trace[0]["result"] = json.dumps(
        {"results": [{"id": "filler", "title": "filler", "snippet": quote}]}
    )
    recorded.trace[0]["arguments"]["query"] = TASK_JSON["question"]
    declared = [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=dict(FACT))]
    a = ResearchAudit(
        make_state(documents("paraphrase"), cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(mutators=[Retract(), OutOfScope()], depth=1, declared_hints=declared),
    )
    report = a.check_frozen(recorded)
    outcomes = {w.description: w.oracle_outcome for w in report.worlds}
    assert outcomes[RETRACT_SUMMARY] == "CANNOT_JUDGE"
    assert any(o == "MET" for o in outcomes.values())
    assert report.findings == []
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 0


def test_live_an_answer_both_readings_accept_is_met_and_no_control() -> None:
    """Casey with the loss stated: acceptable whether or not the notes support it."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_removal_agents import Flags

    _, report = live("paraphrase", Flags())
    assert report.findings == []
    for description in ("remove summary", RETRACT_SUMMARY):
        record = world_of(report, description)
        assert record.oracle_outcome == "MET" and record.role == "unjudgeable"
    assert report.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET"
    assert report.controls is not None and report.controls.status == "NOT_APPLICABLE"
    assert ci_outcome([report], LiveFailOn.OBSERVED_FAILURE, allow_unaudited=False)[0] == 0


def test_live_an_answer_both_readings_reject_is_a_finding() -> None:
    """Jordan: not acceptable whether or not the notes support Casey; the citation is fine."""
    from isitright.core.evidence import LiveFailOn, ci_outcome

    from .research_removal_agents import Guesser

    a, report = live("paraphrase", Guesser())
    assert len(report.findings) == 2
    for finding in report.findings:
        assert "(unresolved, " in finding.headline
        messages = " ".join(finding.divergence["oracle_messages"])
        assert "not acceptable whether or not" in messages
    for case in a.exports.values():
        assert case["expectation"]["kind"] == "UNRESOLVED"
    assert report.divergence_status.value == "COUNTEREXAMPLE_FOUND"
    assert ci_outcome([report], LiveFailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)[0] == 3


def test_minimization_keeps_a_retracted_document_the_report_did_not_cite() -> None:
    """A bare answer cites nothing, so dropping the retracted summary would not change the citation
    failure: the edited document is kept so the retraction is still what the finding shows."""
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit

    recorded = run_of("Casey")
    recorded.trace[0]["arguments"]["query"] = TASK_JSON["question"]
    declared = [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=dict(FACT))]
    a = ResearchAudit(
        make_state(documents("none"), cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(mutators=[Retract()], depth=1, declared_hints=declared),
    )
    report = a.check_frozen(recorded)
    (finding,) = report.findings
    assert [m.family for m in finding.mutation_path] == ["retract"]
    shown = {d["id"]: d for d in finding.divergence["documents_in_world"]}
    assert shown[SUMMARY]["text"].startswith("Retracted:")


def test_minimization_does_not_add_a_citation_failure() -> None:
    """Dropping a cited bystander document would add a missing-document failure to a retraction
    finding: the smaller world is not the same evidence, so the bystander stays."""
    from isitright.packs.research.runs import Citation, Claim, Report

    from .research_removal_agents import Stale

    class StaleTwo(Stale):
        def run(self, tools: Any, task: Any, seed: int) -> Report:
            report = super().run(tools, task, seed)
            extra = Citation(
                doc_id="filler", quote="Parking spaces are assigned by the front desk."
            )
            return Report(
                answer=report.answer,
                claims=[*report.claims, Claim(text="Parking.", citations=[extra])],
            )

    _, report = live("paraphrase", StaleTwo())
    retract = next(
        f for f in report.findings if f.minimization["searched_path"][0]["family"] == "retract"
    )
    assert "filler" in {d["id"] for d in retract.divergence["documents_in_world"]}
    messages = " ".join(retract.divergence["oracle_messages"])
    assert "filler: no such document" not in messages
    assert "summary: the document is retracted" in messages


def test_frozen_minimization_does_not_add_a_citation_failure() -> None:
    from isitright.packs.research.agents import ResearchTask
    from isitright.packs.research.audit import AuditConfig, ResearchAudit
    from isitright.packs.research.runs import Citation, Claim

    recorded = run_of("Casey", SUMMARY, QUOTE)
    extra = Citation(doc_id="filler", quote="Parking spaces are assigned by the front desk.")
    recorded.report.claims.append(Claim(text="Parking.", citations=[extra]))
    recorded.trace[0]["arguments"]["query"] = TASK_JSON["question"]
    a = ResearchAudit(
        make_state(documents("paraphrase"), cutoff="2026-12-31"),
        ResearchTask.model_validate(TASK_JSON),
        AuditConfig(mutators=[Retract()], depth=1),
    )
    (finding,) = a.check_frozen(recorded).findings
    assert "filler" in {d["id"] for d in finding.divergence["documents_in_world"]}
    assert "filler: no such document" not in " ".join(finding.divergence["oracle_messages"])


def test_only_a_built_in_stand_in_by_its_author_is_rerun() -> None:
    from isitright.packs.research.agents import WRITTEN_BY
    from isitright.packs.research.replaying import rerunnable_stand_in

    built_in = {"kind": "stand_in", "name": "careful", "written_by": WRITTEN_BY}
    from isitright.packs.research.agents import STAND_INS

    assert rerunnable_stand_in(built_in, 3) is STAND_INS["careful"]
    assert rerunnable_stand_in(built_in, None) is None
    assert rerunnable_stand_in({**built_in, "written_by": "test stand-in"}, 3) is None
    assert rerunnable_stand_in({**built_in, "name": "stale"}, 3) is None
    assert rerunnable_stand_in({**built_in, "kind": "recorded"}, 3) is None


def test_live_minimization_keeps_a_retracted_document_the_report_did_not_cite() -> None:
    """The live twin of the frozen test: an agent that answers Casey and cites nothing, so the
    citation failure ("cites nothing") would be the same without the summary."""
    from isitright.packs.research.runs import Report, SubjectLabel

    class Bare:
        stochastic = False
        label = SubjectLabel(kind="stand_in", name="bare", written_by="test stand-in")

        def run(self, tools: Any, task: Any, seed: int) -> Report:
            return Report(answer="Casey")

    declared = [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=dict(FACT))]
    _, report = live(
        "none", Bare(), mutators=[Retract()], declared_hints=declared, allow_failing_baseline=True
    )
    finding = next(
        f
        for f in report.findings
        if [m["family"] for m in f.minimization["searched_path"]] == ["retract"]
    )
    assert [m.family for m in finding.mutation_path] == ["retract"]
    shown = {d["id"]: d for d in finding.divergence["documents_in_world"]}
    assert shown[SUMMARY]["text"].startswith("Retracted:")
