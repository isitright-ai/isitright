# Proposed fixture: pending owner review
"""Round 10 of N15: an added document that is only the replacement value claims nothing, whatever
its provenance records; a planted claim and an edited copy that keeps the claim are accounts."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.entities import ModelError
from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import _check_fact_span, fact_span_from_run, locate_value
from isitright.packs.research.mutators import Contradict, Plant, Remove, Retract
from isitright.packs.research.oracle import Expect, Verdict, judge
from isitright.packs.research.runs import Citation, Claim

from .test_research_conflicts import ABSTAIN, run_of

CLAIM = "Casey was scheduled for the interview."
TEXT = f"{CLAIM} Jordan took notes."


def _base() -> World:
    docs = [{"id": "summary", "title": "Notes", "date": "2026-01-05", "text": TEXT}]
    return World(make_state(docs, cutoff="2026-12-31"))


def _hints(quote: str) -> Hints:
    return Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "summary",
                    "quote": quote,
                    "value": "Casey",
                    "answer_type": "string",
                    "alternative": "Jordan" if quote != "Casey" else "Morgan",
                },
            ),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )


def _automatic(quote: str) -> Hints:
    """No declared alternative: the mutators pick `Jordan` from the document."""
    args = dict(_hints(quote).of("fact_span")[0].args)
    del args["alternative"]
    return Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.DECLARED, args=args),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )


def _world(quote: str, mutator: Any, gone: Any | None) -> tuple[World, dict[str, Any]]:
    hints = _automatic(quote)
    base = _base()
    added = next(iter(mutator.propose(world_spec("t"), base, hints)))
    world = base.apply(added)
    if gone is not None:
        (removal,) = [
            m
            for m in gone.propose(world_spec("t"), world, hints)
            if m.description.split()[1].rstrip(":") == "summary"
        ]
        world = world.apply(removal)
    return world, dict(hints.of("fact_span")[0].args)


def _judge(world: World, fact: dict[str, Any], answer: str, quote: str) -> Verdict:
    return judge(world, run_of(answer), run_of("Casey", "summary", quote), fact, "string")


GONE = pytest.mark.parametrize("gone", [Remove(), Retract()], ids=["remove", "retract"])


@GONE
@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ("Jordan", Outcome.CANNOT_JUDGE),
        ("Casey", Outcome.NOT_MET),
        ("Morgan", Outcome.NOT_MET),
        (ABSTAIN, Outcome.CANNOT_JUDGE),
    ],
    ids=["planted-value", "original", "third", "abstention"],
)
def test_a_planted_name_alone_leaves_support_unresolved(
    gone: Any, answer: str, outcome: Outcome
) -> None:
    """Before round 10 the world expected `Jordan` (`REPLACED`) from the record of the edit."""
    world, fact = _world("Casey", Plant(), gone)
    (planted,) = [d for d in world.state.entities("documents") if d["id"] == "plant-summary"]
    assert planted["text"] == "Jordan"
    verdict = _judge(world, fact, answer, "Casey")
    assert verdict.expectation.kind is Expect.UNRESOLVED
    assert verdict.constructive.outcome is outcome


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [("Casey", Outcome.MET), ("Jordan", Outcome.CANNOT_JUDGE), ("Morgan", Outcome.NOT_MET)],
    ids=["original", "planted-value", "third"],
)
def test_beside_the_original_a_planted_name_is_uncertain(answer: str, outcome: Outcome) -> None:
    world, fact = _world("Casey", Plant(), None)
    verdict = _judge(world, fact, answer, "Casey")
    assert verdict.expectation.kind is Expect.UNRESOLVED
    assert verdict.constructive.outcome is outcome


@GONE
@pytest.mark.parametrize(
    ("quote", "mutator"),
    [(CLAIM, Plant()), (CLAIM, Contradict()), ("Casey", Contradict())],
    ids=["planted-claim", "copy-long-quote", "copy-short-quote"],
)
def test_an_added_document_stating_the_claim_is_the_only_account(
    gone: Any, quote: str, mutator: Any
) -> None:
    world, fact = _world(quote, mutator, gone)
    for answer, outcome in (
        ("Jordan", Outcome.MET),
        ("Casey", Outcome.NOT_MET),
        (ABSTAIN, Outcome.NOT_MET),
    ):
        verdict = _judge(world, fact, answer, quote)
        assert verdict.expectation.kind is Expect.REPLACED
        assert verdict.constructive.outcome is outcome


def test_a_citation_failure_still_fails_beside_the_unresolved_value() -> None:
    world, fact = _world("Casey", Plant(), Remove())
    verdict = judge(
        world,
        run_of("Jordan", "summary", "Casey"),
        run_of("Casey", "summary", "Casey"),
        fact,
        "string",
    )
    assert verdict.constructive.outcome is Outcome.CANNOT_JUDGE
    assert verdict.outcome is Outcome.NOT_MET


# -- harvesting reads the answer by the same rules as the later stages ----------------------------


@pytest.mark.parametrize(
    ("quote", "answer", "kind", "located"),
    [
        ("Caseyville hosted it.", "Casey", "string", None),
        ("Caseyville hosted casey.", "Casey", "string", "casey"),
        ("Opened on 1962-04-12.", "1962", "number", None),
        ("Part 1962a shipped.", "1962", "number", None),
        ("Opened 1962-04-12 as number 1962.", "1962", "number", "1962"),
        ("It weighs 1,962 kg.", "1962", "number", "1,962"),
    ],
)
def test_harvesting_reads_only_a_whole_value(
    quote: str, answer: str, kind: str, located: str | None
) -> None:
    assert locate_value(quote, answer, kind) == located  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("first", "quote", "answer", "kind"),
    [
        ("Caseyville hosted it.", "Caseyville hosted it.", "Casey", "string"),
        ("Caseyville hosted it.", "Casey", "Casey", "string"),
        ("Opened on 1962-04-12.", "1962", "1962", "number"),
    ],
    ids=["longer-word", "short-quote-in-a-word", "short-quote-in-a-date"],
)
def test_harvesting_passes_over_a_citation_without_the_value(
    first: str, quote: str, answer: str, kind: str
) -> None:
    """The first citation gave the fact span although its document does not hold the value."""
    documents = {"a": {"id": "a", "text": first}, "b": {"id": "b", "text": f"Log: {answer}."}}
    run = run_of(answer, "a", quote)
    run.report.claims.append(
        Claim(text="c", citations=[Citation(doc_id="b", quote=f"Log: {answer}.")])
    )
    hint = fact_span_from_run(run, kind, documents)  # type: ignore[arg-type]
    assert hint is not None and hint.args["doc_id"] == "b"


@pytest.mark.parametrize(
    ("alternative", "refused"), [("1970", False), ("$1,970", False), ("1970a", True)]
)
def test_a_declared_alternative_that_is_no_number_is_refused(
    alternative: str, refused: bool
) -> None:
    args = {
        "doc_id": "d",
        "quote": "Built in 1965.",
        "value": "1965",
        "answer_type": "number",
        "alternative": alternative,
    }
    hint = Hint(kind="fact_span", provenance=Provenance.DECLARED, args=args)
    if refused:
        with pytest.raises(ModelError, match="cannot be read"):
            _check_fact_span(None, hint)  # type: ignore[arg-type]
    else:
        _check_fact_span(None, hint)  # type: ignore[arg-type]


def test_a_copy_of_a_document_that_is_only_the_name_is_no_verified_account() -> None:
    """The edited copy keeps no surrounding text here: it is `Jordan` and nothing else."""
    world = World(
        make_state([{"id": "summary", "title": "N", "text": "Casey"}], cutoff="2026-12-31")
    )
    hints = _hints("Casey")
    args = dict(hints.of("fact_span")[0].args, alternative="Jordan")
    declared = Hints(
        [Hint(kind="fact_span", provenance=Provenance.DECLARED, args=args), *hints.of("cited")]
    )
    copy = next(iter(Contradict().propose(world_spec("t"), world, declared)))
    world = world.apply(copy)
    (removal,) = [
        m
        for m in Remove().propose(world_spec("t"), world, declared)
        if m.description.split()[1] == "summary"
    ]
    verdict = _judge(world.apply(removal), args, "Jordan", "Casey")
    assert verdict.expectation.kind is Expect.UNRESOLVED
