# Proposed fixture: pending owner review
"""Round 10 of N15: an added document that is only the replacement value claims nothing, whatever
its provenance records; a planted claim and an edited copy that keeps the claim are accounts."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.mutators import Contradict, Plant, Remove, Retract
from isitright.packs.research.oracle import Expect, Verdict, judge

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
