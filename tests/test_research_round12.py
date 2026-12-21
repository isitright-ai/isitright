# Proposed fixture: pending owner review
"""Round 12 of N15: what stands in a name's place is the whole span between the unchanged words;
one rule says what may replace a name, for generated and declared alternatives, claims found in
documents and recorded substitutions; a newer edition without a recorded sentence is checked with
the same matcher; many distinct alternatives stay cheap to judge."""

from __future__ import annotations

from typing import Any

import pytest

from isitright.core.entities import ModelError
from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import (
    Restatement,
    _check_fact_span,
    alternative_value,
    eligible_value,
    restatements,
)
from isitright.packs.research.mutators import Contradict, Plant, Supersede
from isitright.packs.research.oracle import Expect

from .test_research_conflicts import ABSTAIN
from .test_research_round11 import CLAIM, C, M, N, doc, judged, outcomes, record

LEE = "Jordan Lee was scheduled for the interview."


def pairs(found: list[Restatement]) -> list[tuple[str, bool]]:
    return [(r.value, r.unambiguous) for r in found]


# -- 1. the whole span between the unchanged words ---------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        [doc("log", LEE)],
        [doc("plant", LEE, provenance=record("plant", "Jordan Lee", LEE))],
    ],
    ids=["original-corpus", "introduced"],
)
def test_a_longer_name_is_one_name_whoever_wrote_it(origin: Any) -> None:
    """Before round 12: the original document gave `Lee` alone, rejecting `Jordan Lee`."""
    answers = ("Jordan Lee", "Casey", ABSTAIN, "Lee")
    if origin[0]["id"] == "plant":
        assert judged(origin, "Jordan Lee").expectation.kind is Expect.REPLACED
        assert outcomes(origin, *answers) == [M, N, N, N]
    else:
        assert judged(origin, "Jordan Lee").expectation.kind is Expect.UNRESOLVED
        assert outcomes(origin, *answers) == [C, N, C, N]  # uncertain, never rejected


def test_a_name_of_another_length_is_uncertain_and_never_cut() -> None:
    assert pairs(restatements(LEE, CLAIM, "Casey", "string")) == [("Jordan Lee", False)]
    assert pairs(
        restatements("Jordan was scheduled for the interview.", CLAIM, "Casey", "string")
    ) == [("Jordan", True)]


def test_a_shorter_name_replaces_a_longer_one() -> None:
    quote = "Casey Lee was scheduled for the interview."
    other = "Jordan was scheduled for the interview."
    assert pairs(restatements(other, quote, "Casey Lee", "string")) == [("Jordan", False)]
    docs = [doc("log", other)]
    assert outcomes(docs, "Jordan", "Casey Lee", ABSTAIN, quote=quote, value="Casey Lee") == [
        C,
        N,
        C,
    ]


@pytest.mark.parametrize(
    ("quote", "text", "expected"),
    [
        (
            "The panel scheduled Casey for the interview.",
            "The panel scheduled Jordan Lee for the interview.",
            "Jordan Lee",
        ),
        ("The panel scheduled Casey", "The panel scheduled Jordan Lee yesterday.", "Jordan Lee"),
        (
            "Casey was scheduled for the interview.",
            "Notes say Jordan Lee was scheduled for the interview.",
            "Jordan Lee",
        ),
        (
            "Casey was scheduled for the interview.",
            "Yesterday Jordan Lee was scheduled for the interview.",
            "Yesterday Jordan Lee",
        ),
    ],
    ids=["middle", "end", "start-after-words", "start-with-an-adverb"],
)
def test_the_value_is_taken_whole_wherever_it_stands_in_the_claim(
    quote: str, text: str, expected: str
) -> None:
    found = restatements(text, quote, "Casey", "string")
    assert [r.value for r in found] == [expected]  # no part of it as another account


# -- 2. one rule for what may replace a name ---------------------------------------------------


def proposals(mutator: Any, text: str, alternative: str | None = None) -> list[Any]:
    args: dict[str, Any] = {
        "doc_id": "summary",
        "quote": CLAIM,
        "value": "Casey",
        "answer_type": "string",
    }
    if alternative:
        args["alternative"] = alternative
    hints = Hints(
        [
            Hint(kind="fact_span", provenance=Provenance.DECLARED, args=args),
            Hint(kind="cited", args={"ids": ["summary"]}),
        ]
    )
    world = World(make_state([doc("summary", text)], cutoff="2026-12-31"))
    return list(mutator.propose(world_spec("t"), world, hints))


MUTATORS = [Plant(), Contradict(), Supersede()]
IDS = ["plant", "contradict", "supersede"]


@pytest.mark.parametrize("mutator", MUTATORS, ids=IDS)
@pytest.mark.parametrize(
    "tail",
    ["Nobody else attended.", "He arrived late.", "Someone took notes. The panel met."],
)
def test_no_mutation_replaces_a_name_with_a_word_that_names_no_one(mutator: Any, tail: str) -> None:
    assert proposals(mutator, f"{CLAIM} {tail}") == []


@pytest.mark.parametrize("mutator", MUTATORS, ids=IDS)
def test_an_unsuitable_word_does_not_hide_a_legitimate_alternative(mutator: Any) -> None:
    text = f"{CLAIM} Nobody else came. He waited. Jordan chaired."
    made = proposals(mutator, text)
    assert made and all("Jordan" in str(m.description) for m in made)


def test_the_generator_goes_on_past_an_unsuitable_word() -> None:
    assert alternative_value("Casey", "string", "Nobody and He met Jordan.") == "Jordan"
    assert alternative_value("Casey", "string", "Nobody and He met.") is None


@pytest.mark.parametrize(
    ("candidate", "original", "ok"),
    [
        ("Jordan", "Casey", True),
        ("Jordan Lee", "Casey", True),
        ("Nobody", "Casey", False),
        ("He", "Casey", False),
        ("The Panel", "Casey", False),
        ("the red one", "blue", True),  # not a name: no word is excluded
        ("7", "5", True),
    ],
)
def test_the_eligibility_rule(candidate: str, original: str, ok: bool) -> None:
    assert eligible_value(candidate, original, "string") is ok


def test_a_declared_alternative_follows_the_rule() -> None:
    args = {"doc_id": "d", "quote": CLAIM, "value": "Casey", "answer_type": "string"}
    with pytest.raises(ModelError, match="stands for no one"):
        _check_fact_span(
            None,  # type: ignore[arg-type]
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={**args, "alternative": "Nobody"},
            ),
        )
    _check_fact_span(
        None,  # type: ignore[arg-type]
        Hint(
            kind="fact_span", provenance=Provenance.DECLARED, args={**args, "alternative": "Jordan"}
        ),
    )


@pytest.mark.parametrize(
    "origin",
    [
        [doc("log", "Nobody was scheduled for the interview.")],
        [
            doc(
                "plant",
                "Nobody was scheduled for the interview.",
                provenance=record("plant", "Nobody", "Nobody was scheduled for the interview."),
            )
        ],
    ],
    ids=["original-corpus", "introduced"],
)
def test_a_recorded_substitution_follows_the_rule_too(origin: Any) -> None:
    """The same sentence in any document: nobody was scheduled, so the support is lost."""
    assert judged(origin, ABSTAIN).expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert outcomes(origin, "Nobody", "Casey", ABSTAIN) == [N, N, M]


# -- 3. a newer edition without a recorded sentence --------------------------------------------

NOTICE = "This version supersedes the old one."


def edition(text: str) -> list[dict[str, Any]]:
    prov = {"kind": "supersede", "derived_from": "summary", "value": "Jordan"}
    return [doc("summary", CLAIM), doc("new", text, supersedes="summary", provenance=prov)]


@pytest.mark.parametrize(
    ("text", "kind", "casey"),
    [
        (f"{NOTICE} Jordan restocked the coffee machine.", Expect.UNRESOLVED, M),
        (f"{NOTICE} Notes say Jordan was scheduled for the interview.", Expect.UNRESOLVED, M),
        (f"{NOTICE} Jordan was scheduled for the interview.", Expect.NEWER, N),
        (f"{NOTICE} {LEE}", Expect.NEWER, N),
        ("Jordan was scheduled for the interview.", Expect.CONFLICT, M),
        (f"{NOTICE} The room is blue.", Expect.KEEP, M),
    ],
    ids=[
        "mention",
        "part-of-a-sentence",
        "claim",
        "longer-name",
        "claim-without-notice",
        "no-value",
    ],
)
def test_the_edition_must_state_the_claim_to_be_newer(text: str, kind: Expect, casey: Any) -> None:
    value = "Jordan Lee" if "Lee" in text else "Jordan"
    docs = edition(text)
    docs[1]["provenance"]["value"] = value
    verdict = judged(docs, "Casey")
    assert verdict.expectation.kind is kind
    assert verdict.constructive.outcome is casey


# -- 4. many distinct alternatives -------------------------------------------------------------


@pytest.mark.parametrize("count", [3, 12, 60])
def test_many_distinct_alternatives_make_readings_that_grow_linearly(count: int) -> None:
    text = " ".join(f"Entry {i}: the count was {i + 10}." for i in range(count))
    docs = [doc("log", text)]
    quote, value = "the count was 5", "5"
    verdict = judged(docs, "11", quote=quote, value=value, kind="number")
    readings = verdict.expectation.readings
    assert verdict.expectation.kind is Expect.UNRESOLVED
    # the original may or may not still be supported (`Entry 5` mentions it): two states, each
    # with none and each alone; never a set of all the others
    assert len(readings) <= 2 * (count + 1)
    assert sum(len(r.accepted) for r in readings) <= 2 * (count + 1) + count
    assert max(len(r.accepted) for r in readings) <= 2
    assert [verdict.constructive.outcome] == [C]
    for answer, outcome in (("999", N), (ABSTAIN, C)):
        got = judged(docs, answer, quote=quote, value=value, kind="number")
        assert got.constructive.outcome is outcome


def test_a_recorded_sentence_does_not_make_an_edition_of_a_word_that_names_no_one() -> None:
    sentence = "Nobody was scheduled for the interview."
    prov = record("supersede", "Nobody", sentence)
    docs = [
        doc("summary", CLAIM),
        doc("new", f"{NOTICE} {sentence}", supersedes="summary", provenance=prov),
    ]
    assert judged(docs, "Casey").expectation.kind is Expect.KEEP
