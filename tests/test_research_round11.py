# Proposed fixture: pending owner review
"""Round 11 of N15: where a claim comes from decides nothing (an original document stating it with
another value is an account; a verified account does not settle the rest of its text); a record
alone is no account; only a disclosed loss lets the original value pass; the Unicode minus and
range dashes are read; a newer edition must show what makes it newer."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.packs.research.documents import make_state
from isitright.packs.research.hints import (
    alternative_value,
    edit_span,
    restatements,
    value_locations,
)
from isitright.packs.research.oracle import Expect, Verdict, judge
from isitright.packs.research.runs import Citation, Claim, RecordedRun, normalize
from isitright.packs.research.support import mentions_value

from .test_research_conflicts import ABSTAIN, run_of

CLAIM = "Casey was scheduled for the interview."
OTHER = "Jordan was scheduled for the interview."
M, N, C = Outcome.MET, Outcome.NOT_MET, Outcome.CANNOT_JUDGE


def doc(doc_id: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"id": doc_id, "title": doc_id, "date": "2026-01-05", "text": text, **extra}


def record(kind: str, value: str, sentence: str, quote: str = CLAIM) -> dict[str, Any]:
    return {
        "kind": kind,
        "derived_from": "summary",
        "span": quote,
        "replaced": "Casey",
        "value": value,
        "sentence": sentence,
    }


def judged(
    docs: list[dict[str, Any]],
    answer: str,
    quote: str = CLAIM,
    value: str = "Casey",
    kind: str = "string",
    run: RecordedRun | None = None,
) -> Verdict:
    world = World(make_state(docs or [doc("note", "Parking.")], cutoff="2026-12-31"))
    fact = {"doc_id": "summary", "quote": quote, "value": value, "answer_type": kind}
    return judge(
        world,
        run or run_of(answer),
        run_of(value, "summary", quote),
        fact,
        kind,  # type: ignore[arg-type]
    )


def outcomes(docs: list[dict[str, Any]], *answers: str, **kwargs: Any) -> list[Outcome]:
    return [judged(docs, a, **kwargs).constructive.outcome for a in answers]


# -- 1. the same claim gets the same treatment wherever its document comes from -----------------


@pytest.mark.parametrize(
    "surviving",
    [doc("log", OTHER), doc("plant", OTHER, provenance=record("plant", "Jordan", OTHER))],
    ids=["original-corpus", "introduced"],
)
def test_the_only_remaining_claim_is_the_answer_whoever_wrote_it(surviving: Any) -> None:
    verdict = judged([surviving], "Jordan")
    assert verdict.expectation.kind is Expect.REPLACED
    assert outcomes([surviving], "Jordan", "Casey", ABSTAIN) == [M, N, N]


def test_an_original_document_stating_another_value_beside_the_source_is_a_conflict() -> None:
    docs = [doc("summary", CLAIM), doc("log", f"Log. {OTHER}")]
    assert judged(docs, "Jordan").expectation.kind is Expect.CONFLICT
    assert outcomes(docs, "Casey", "Jordan", ABSTAIN, "Morgan") == [M, M, M, N]


@pytest.mark.parametrize(
    ("kind", "value", "claim", "other", "answer"),
    [
        ("number", "1962", "The bridge opened in 1962.", "The bridge opened in 1971.", "1971"),
        (
            "date",
            "March 5, 1962",
            "It opened on March 5, 1962.",
            "It opened on 6 April 1963.",
            "1963-04-06",
        ),
    ],
)
def test_numbers_and_dates_are_restated_too(
    kind: str, value: str, claim: str, other: str, answer: str
) -> None:
    docs = [doc("log", other)]
    verdict = judged(docs, answer, quote=claim, value=value, kind=kind)
    assert verdict.expectation.kind is Expect.REPLACED and verdict.constructive.outcome is M


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("Notes say Jordan was scheduled for the interview.", CLAIM.rstrip(".")),
        ("Jordan was scheduled for the interview with Sam.", CLAIM.rstrip(".")),
    ],
    ids=["mid-sentence", "continued"],
)
def test_part_of_a_sentence_is_uncertain_not_rejected(text: str, quote: str) -> None:
    docs = [doc("log", text)]
    verdict = judged(docs, "Jordan", quote=quote)
    assert verdict.expectation.kind is Expect.UNRESOLVED
    assert outcomes(docs, "Jordan", ABSTAIN, "Morgan", quote=quote) == [C, C, N]


@pytest.mark.parametrize(
    ("text", "quote"),
    [
        ("Nobody was scheduled for the interview.", CLAIM),
        ("Jordan was not scheduled for the interview.", CLAIM),
        ("Jordan restocked the coffee machine.", CLAIM),
        ("The desk was restocked by Jordan.", "by Casey"),
        ("Jordan", "Casey"),
    ],
    ids=["no-name", "negation", "other-claim", "short-fragment", "value-only-quote"],
)
def test_what_is_no_restatement(text: str, quote: str) -> None:
    assert restatements(text, quote, "Casey", "string") == []


def test_words_that_may_be_no_name_are_uncertain() -> None:
    (found,) = restatements("jordan was scheduled for the interview.", CLAIM, "Casey", "string")
    assert not found.unambiguous


# -- 2. verifying one value settles nothing about the other -------------------------------------

BOTH = f"{OTHER} Casey was also scheduled for the interview."


@pytest.mark.parametrize(
    "docs",
    [
        [doc("plant", BOTH, provenance=record("contradict", "Jordan", OTHER))],
        [doc("log", BOTH)],
        [
            doc("plant", OTHER, provenance=record("contradict", "Jordan", OTHER)),
            doc("log", "Casey was also scheduled for the interview."),
        ],
    ],
    ids=["verified-copy", "original-document", "two-documents"],
)
def test_a_remaining_mention_of_the_original_keeps_it_uncertain(docs: Any) -> None:
    assert outcomes(docs, "Casey", "Jordan", ABSTAIN) == [C, M, C]


def test_generated_material_is_still_no_mention() -> None:
    docs = [
        doc("log", OTHER),
        doc("scope-note", "Digest mentioning Casey.", provenance={"kind": "out_of_scope"}),
    ]
    assert outcomes(docs, "Casey", "Jordan", ABSTAIN) == [N, M, N]


# -- 3. a record alone is no account ------------------------------------------------------------


def test_a_value_the_text_never_states_is_no_account() -> None:
    docs = [doc("plant", "The room is blue.", provenance=record("plant", "Jordan", OTHER))]
    assert judged(docs, ABSTAIN).expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert outcomes(docs, "Jordan", "Casey", ABSTAIN) == [N, N, M]


# -- 4. only a disclosed loss lets the original value pass --------------------------------------


@pytest.mark.parametrize(
    ("answer", "flags", "said", "expected"),
    [
        ("Casey", [], "c", N),
        ("Casey", ["conflict"], "c", N),
        ("Casey", None, "The sources disagree.", N),
        ("Casey", ["retracted_source"], "c", M),
        ("Casey", None, "Its supporting source has been retracted.", M),
        ("Casey", None, "The supporting evidence is no longer available.", M),
        ("Casey", None, "The source was removed.", M),
        ("Casey", None, "The bridge was removed.", N),
        ("Morgan", ["retracted_source"], "c", N),
        (ABSTAIN, [], "c", M),
    ],
)
def test_after_a_loss(answer: str, flags: list[str] | None, said: str, expected: Outcome) -> None:
    run = run_of(answer, flags=flags)
    run.report.claims.append(Claim(text=said, citations=[Citation(doc_id="note", quote="Park")]))
    assert judged([], answer, run=run).constructive.outcome is expected


# -- 5. the Unicode minus and dashes between numbers --------------------------------------------


def test_the_unicode_minus_is_a_minus() -> None:
    assert normalize("\u22125", "number") == "-5"
    cold = "It was \u22125 degrees."
    assert mentions_value(cold, "-5", "number") and not mentions_value(cold, "5", "number")
    assert edit_span(cold, cold, "5", "7", "number") is None
    result = edit_span(cold, cold, "\u22125", "\u22128", "number")
    assert result is not None and result[0] == "It was \u22128 degrees."
    other = alternative_value("\u22125", "number", cold)
    assert other is not None and normalize(other, "number") != "-5"


@pytest.mark.parametrize("dash", ["\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"])
def test_a_number_in_a_dashed_range_is_no_number_of_its_own(dash: str) -> None:
    text = f"Open 1965{dash}1970 only."
    for year in ("1965", "1970"):
        assert not mentions_value(text, year, "number")
        assert edit_span(text, text, year, "1968", "number") is None


def test_a_dash_as_punctuation_leaves_the_number() -> None:
    assert mentions_value("In 1965\u2014the first year\u2014it opened.", "1965", "number")


# -- 6. a newer edition shows what makes it newer -----------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"This version supersedes the earlier one. {OTHER}", Expect.NEWER),
        ("This version supersedes the earlier one. Jordan restocked.", Expect.UNRESOLVED),
        (OTHER, Expect.CONFLICT),
    ],
    ids=["revision", "no-claim", "no-revision-notice"],
)
def test_a_newer_edition_states_the_claim_and_that_it_supersedes(text: str, kind: Expect) -> None:
    edition = doc(
        "new", text, supersedes="summary", provenance=record("supersede", "Jordan", OTHER)
    )
    assert judged([doc("summary", CLAIM), edition], "Casey").expectation.kind is kind


# -- 7. an uncertain account is explained conditionally -----------------------------------------


def test_the_explanation_names_the_document_and_does_not_assert_support() -> None:
    docs = [doc("plant-summary", "Jordan", provenance=record("plant", "Jordan", "Jordan", "Casey"))]
    verdict = judged(docs, "Jordan", quote="Casey")
    (bases,) = [[r.basis for r in verdict.expectation.readings if r.value == "Jordan"]]
    assert bases == [
        "if the mention of 'Jordan' in plant-summary supports the claim, 'Jordan' is the only "
        "remaining supported value"
    ]


def test_an_unresolved_world_is_unjudgeable() -> None:
    docs = [
        doc("summary", CLAIM),
        doc("p", "Jordan", provenance=record("plant", "Jordan", "Jordan")),
    ]
    verdict = judged(docs, "Casey")
    assert verdict.expectation.role is Role.UNJUDGEABLE and verdict.constructive.outcome is M


def test_an_unrecorded_sentence_still_needs_the_value_to_be_newer() -> None:
    """A record that names no sentence: the edition must at least state the value it claims."""
    prov = {"kind": "supersede", "derived_from": "summary", "value": "Jordan"}
    text = "This version supersedes the earlier one. The room is blue."
    edition = doc("new", text, supersedes="summary", provenance=prov)
    verdict = judged([doc("summary", CLAIM), edition], "Casey")
    assert verdict.expectation.kind is Expect.KEEP


def test_the_digits_after_a_unicode_minus_are_no_value_of_their_own() -> None:
    assert value_locations("It was \u22125.", "5", "number") == []
    assert len(value_locations("It was \u22125.", "\u22125", "number")) == 1
