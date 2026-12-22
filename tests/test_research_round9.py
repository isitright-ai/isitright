# Proposed fixture: pending owner review
"""Round 9 of N15: another document supports the cited claim only with the value standing whole
and more than the value quoted; overlapping quotations are all found; the edit stops at a second
eligible position; the original number must be one the mention check reads."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome
from isitright.packs.research import hints as research_hints
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import (
    edit_span,
    hints_from_run,
    replace_value,
    restates,
    substitution_holds,
)
from isitright.packs.research.mutators import Duplicate, Remove, Retract
from isitright.packs.research.oracle import Expect, judge

from .test_research_conflicts import ABSTAIN, run_of
from .test_research_round8 import MUTATOR_IDS, MUTATORS, _proposals

# (cited document, the other document, short citation, answer type, expected, outcome of abstaining)
SHORT_SUPPORT = [
    (
        "Casey was scheduled for the interview.",
        "Caseyville hosted the meeting.",
        "Casey",
        "string",
        Expect.ABSTAIN_OR_FLAG,
        Outcome.MET,
    ),
    (
        "The bridge was completed in 1962.",
        "On 1962-04-12 the doors opened.",
        "1962",
        "number",
        Expect.ABSTAIN_OR_FLAG,
        Outcome.MET,
    ),
    (
        "Casey was scheduled for the interview.",
        "Casey restocked the coffee machine.",
        "Casey",
        "string",
        Expect.UNRESOLVED,
        Outcome.CANNOT_JUDGE,
    ),
]
IDS = ["inside-a-word", "inside-a-date", "bare-mention"]


def _world(cited: str, other: str) -> World:
    docs = [
        {"id": "summary", "title": "Summary", "date": "2026-01-05", "text": cited},
        {"id": "notes", "title": "Notes", "date": "2026-01-04", "text": other},
    ]
    return World(make_state(docs, cutoff="2026-12-31"))


def _declared(quote: str, value: str, kind: str) -> Hints:
    return Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={"doc_id": "summary", "quote": quote, "value": value, "answer_type": kind},
            ),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )


def _gone(world: World, mutator: Any, hints: Hints) -> World:
    (mutation,) = [
        m
        for m in mutator.propose(world_spec("t"), world, hints)
        if m.description.split()[1].rstrip(":") == "summary"
    ]
    return world.apply(mutation)


@pytest.mark.parametrize("source", ["declared", "harvested"])
@pytest.mark.parametrize("mutator", [Remove(), Retract()], ids=["remove", "retract"])
@pytest.mark.parametrize(
    ("cited", "other", "quote", "kind", "expected", "outcome"), SHORT_SUPPORT, ids=IDS
)
def test_a_short_citation_elsewhere_is_no_support(
    cited: str,
    other: str,
    quote: str,
    kind: str,
    expected: Expect,
    outcome: Outcome,
    mutator: Any,
    source: str,
) -> None:
    """Before round 9 all three expected the original value (`KEEP`), so abstaining was NOT_MET."""
    world = _world(cited, other)
    baseline = run_of(quote, "summary", quote)
    if source == "declared":
        hints = _declared(quote, quote, kind)
    else:
        documents = {str(d["id"]): d for d in world.state.entities("documents")}
        hints = hints_from_run(baseline, kind, "Who or when?", documents)  # type: ignore[arg-type]
    (fact,) = [h.args for h in hints.of("fact_span")]
    assert (fact["quote"], fact["value"]) == (quote, quote)
    verdict = judge(
        _gone(world, mutator, hints),
        run_of(ABSTAIN),
        baseline,
        dict(fact),
        kind,  # type: ignore[arg-type]
    )
    assert verdict.expectation.kind is expected
    assert verdict.constructive.outcome is outcome


CLAIM = "Casey was scheduled for the interview."


@pytest.mark.parametrize(
    ("other", "quote", "supports"),
    [
        (f"Notes. {CLAIM}", CLAIM, True),
        ("Casey was scheduled by the panel.", "Casey was scheduled", True),
        (f"Mc{CLAIM}", CLAIM, False),
        ("Nearby Casey restocked.", "by Casey", False),
        ("We asked Caseys team.", "asked Casey", False),
        ("Casey restocked.", "Casey.", False),
        ("Casey restocked.", "the Casey", False),
    ],
    ids=["sentence", "part", "glued-value", "cut-start", "cut-end", "punctuation", "article"],
)
def test_another_document_supports_with_the_claim_and_a_whole_value(
    other: str, quote: str, supports: bool
) -> None:
    assert restates(other, quote, "Casey", "string") is supports


def test_a_surviving_statement_of_the_claim_keeps_the_value() -> None:
    world = _world(CLAIM, f"Meeting notes. {CLAIM}")
    hints = _declared(CLAIM, "Casey", "string")
    verdict = judge(
        _gone(world, Remove(), hints),
        run_of("Casey", "notes", CLAIM),
        run_of("Casey", "summary", CLAIM),
        dict(hints.of("fact_span")[0].args),
        "string",
    )
    assert verdict.expectation.kind is Expect.KEEP and verdict.outcome is Outcome.MET


@pytest.mark.parametrize("original_stays", [True, False], ids=["original", "copy"])
def test_the_cited_document_and_its_copy_support_a_bare_citation(original_stays: bool) -> None:
    world = _world(CLAIM, "Parking is assigned by the desk.")
    hints = _declared("Casey", "Casey", "string")
    (copy,) = Duplicate().propose(world_spec("t"), world, hints)
    changed = world.apply(copy)
    if not original_stays:
        changed = _gone(changed, Remove(), hints)
    verdict = judge(
        changed,
        run_of("Casey"),
        run_of("Casey", "summary", "Casey"),
        dict(hints.of("fact_span")[0].args),
        "string",
    )
    assert verdict.expectation.kind is Expect.KEEP


def test_a_number_that_is_no_number_is_not_support() -> None:
    assert not restates("The count was 1965a.", "count was 1965a.", "1965a", "number")
    assert restates("The load was 1965 kg.", "load was 1965 kg.", "1965 kg", "number")


# -- overlapping quotations -------------------------------------------------------------------

ROUTE = "Route: A > Casey > Casey > B"


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
def test_overlapping_occurrences_give_no_edit(mutator: Any) -> None:
    """Both places of `> Casey >` share the middle mark; the second was missed."""
    assert edit_span(ROUTE, "> Casey >", "Casey", "Jordan") is None
    assert _proposals(mutator, ROUTE, "> Casey >", "Casey", "string", "Jordan") == []
    one = "Route: A > Casey > B"
    assert len(_proposals(mutator, one, "> Casey >", "Casey", "string", "Jordan")) >= 1


# -- the edit stops at a second eligible position ----------------------------------------------


def test_the_search_stops_at_the_second_eligible_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked: list[int] = []
    real = research_hints._stands_as

    def counted(*args: Any) -> bool:
        checked.append(1)
        return real(*args)

    monkeypatch.setattr(research_hints, "_stands_as", counted)
    assert edit_span("Casey went home. " * 500, "Casey", "Casey", "Jordan") is None
    assert len(checked) == 2


# -- the original number ----------------------------------------------------------------------


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
def test_an_original_that_is_no_number_is_not_replaced(mutator: Any) -> None:
    text = "The count was 1965a."
    assert edit_span(text, "1965a", "1965a", "1970", "number") is None
    assert replace_value(text, "1965a", "1970", "number") is None
    assert not substitution_holds(text, "1965a", "1970", "The count was 1970.", "number")
    assert _proposals(mutator, text, text, "1965a", "number", "1970") == []


def test_an_original_with_a_unit_is_replaced() -> None:
    text = "The load was 1965 kg."
    result = edit_span(text, text, "1965 kg", "1970 kg", "number")
    assert result is not None and result[0] == "The load was 1970 kg."


# -- the value inside the quotation, and a long document ----------------------------------------


@pytest.mark.parametrize(
    ("other", "supports"),
    [("It opened on 1962.", True), ("It opened on 1962-04-12.", False)],
    ids=["year", "date"],
)
def test_a_quoted_number_must_stand_whole_in_the_other_document(other: str, supports: bool) -> None:
    assert restates(other, "opened on 1962", "1962", "number") is supports


def test_the_new_value_is_read_with_its_neighbours_far_into_a_document() -> None:
    """Only the characters next to the written value are read, wherever they are."""
    prefix = "The panel met and went through the agenda. " * 20
    glued = prefix + "Ask x#Casey today."
    assert edit_span(glued, "#Casey", "#Casey", "Jordan") is None
    result = edit_span(prefix + "Ask #Casey today.", "#Casey", "#Casey", "Jordan")
    assert result is not None and result[0] == prefix + "Ask Jordan today."


def test_a_new_value_next_to_the_written_place_does_not_count() -> None:
    """The written `Jordan` is glued to a letter; the one beside it is not the edited place."""
    sentence = "Ask x#Casey, Jordan."
    written = "Ask xJordan, Jordan."
    assert not substitution_holds(sentence, "#Casey", "Jordan", written, "string")
    assert edit_span(sentence, sentence, "#Casey", "Jordan") is None
