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


def test_a_longer_name_is_one_name_whoever_wrote_it() -> None:
    """Before round 12 the original document gave `Lee` alone, rejecting `Jordan Lee`; before
    round 13 the original corpus left it uncertain while the same sentence from a plant was met."""
    origin = [doc("log", LEE)]
    assert judged(origin, "Jordan Lee").expectation.kind is Expect.REPLACED
    assert outcomes(origin, "Jordan Lee", "Casey", ABSTAIN, "Lee", "Jordan") == [M, N, N, C, C]


def test_a_name_of_any_length_is_certain_where_the_whole_claim_is_kept() -> None:
    assert pairs(restatements(LEE, CLAIM, "Casey", "string")) == [("Jordan Lee", True)]
    found = restatements(
        "Jordan Morgan Smith was scheduled for the interview.", CLAIM, "Casey", "string"
    )
    assert pairs(found) == [("Jordan Morgan Smith", True)]
    assert pairs(
        restatements("Jordan was scheduled for the interview.", CLAIM, "Casey", "string")
    ) == [("Jordan", True)]


def test_a_shorter_name_replaces_a_longer_one() -> None:
    quote = "Casey Lee was scheduled for the interview."
    other = "Jordan was scheduled for the interview."
    assert pairs(restatements(other, quote, "Casey Lee", "string")) == [("Jordan", True)]
    docs = [doc("log", other)]
    assert outcomes(docs, "Jordan", "Casey Lee", ABSTAIN, quote=quote, value="Casey Lee") == [
        M,
        N,
        N,
    ]


def _origins(text: str, new: str, quote: str, value: str) -> dict[str, list[dict[str, Any]]]:
    sentence = quote.replace(value, new)
    return {
        "original": [doc("log", text)],
        "plant": [doc("log", text, provenance=record("plant", new, sentence, quote))],
        "contradict": [doc("log", text, provenance=record("contradict", new, sentence, quote))],
    }


EQUAL = [
    ("Jordan was scheduled for the interview.", "Jordan", CLAIM, "Casey"),
    (LEE, "Jordan Lee", CLAIM, "Casey"),
    ("Jordan Morgan Smith was scheduled for the interview.", "Jordan Morgan Smith", CLAIM, "Casey"),
    (
        "Jordan was scheduled for the interview.",
        "Jordan",
        "Casey Lee was scheduled for the interview.",
        "Casey Lee",
    ),
    (
        "Interview Notes\n\nJordan Lee was scheduled for the interview.",
        "Jordan Lee",
        CLAIM,
        "Casey",
    ),
    ("Notes say Jordan was scheduled for the interview.", "Jordan", CLAIM.rstrip("."), "Casey"),
    (
        "Notes say Jordan Lee was scheduled for the interview.",
        "Jordan Lee",
        CLAIM.rstrip("."),
        "Casey",
    ),
    ("Yesterday Jordan was scheduled for the interview.", "Jordan", CLAIM, "Casey"),
]


@pytest.mark.parametrize(("text", "new", "quote", "value"), EQUAL)
def test_the_same_visible_claim_gets_the_same_judgment_whoever_added_it(
    text: str, new: str, quote: str, value: str
) -> None:
    """Paired: an original document, a plant and a copy that say the same, judged alike for every
    kind of answer, whether the claim is certain or not."""
    answers = (new, value, ABSTAIN, "Morgan", new.split()[-1])
    seen = []
    for docs in _origins(text, new, quote, value).values():
        verdict = judged(docs, answers[0], quote=quote, value=value)
        seen.append((verdict.expectation.kind, outcomes(docs, *answers, quote=quote, value=value)))
    assert seen[0] == seen[1] == seen[2], seen


@pytest.mark.parametrize("gap", ["\n", "\n\n", "\r\n\r\n", "\n\n\n", " \n \n"])
@pytest.mark.parametrize(
    ("heading", "name"),
    [("Notes", "Jordan"), ("Interview Notes", "Jordan"), ("Interview Notes", "Jordan Lee")],
)
def test_a_heading_before_a_name_is_no_part_of_it(gap: str, heading: str, name: str) -> None:
    text = f"{heading}{gap}{name} was scheduled for the interview."
    assert pairs(restatements(text, CLAIM, "Casey", "string")) == [(name, True)]
    docs = [doc("log", text)]
    assert outcomes(docs, name, "Casey", ABSTAIN) == [M, N, N]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Yesterday Jordan Lee was scheduled for the interview.", ["Jordan Lee"]),
        ("Today Jordan was scheduled for the interview.", ["Jordan"]),
        ("Then Later Jordan was scheduled for the interview.", ["Jordan"]),
        ("Yesterday was scheduled for the interview.", []),
    ],
    ids=["opener-and-name", "opener", "two-openers", "only-an-opener"],
)
def test_an_opener_is_no_part_of_a_name(text: str, expected: list[str]) -> None:
    assert [r.value for r in restatements(text, CLAIM, "Casey", "string")] == expected


def test_where_a_names_first_word_cannot_be_told_no_part_of_it_is_rejected() -> None:
    """`Interview Jordan` on one line: the account is that of the whole run; `Jordan` is not
    rejected, nor `Interview`, but a name that is no part of it is."""
    docs = [doc("log", "Interview Jordan was scheduled for the interview.")]
    assert outcomes(docs, "Interview Jordan", "Jordan", "Interview", "Casey", ABSTAIN) == [
        M,
        C,
        C,
        N,
        N,
    ]
    assert outcomes(docs, "Jordan Morgan", "Interviews") == [N, N]


def test_a_single_word_is_no_open_run() -> None:
    docs = [doc("log", "Jordan was scheduled for the interview.")]
    assert outcomes(docs, "Jordan", "Jord", "Morgan") == [M, N, N]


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
            "Jordan Lee",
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


def test_a_name_in_the_middle_of_a_claim_does_not_run_across_lines() -> None:
    quote = "The panel scheduled Casey for the interview."
    assert (
        restatements(
            "The panel scheduled Jordan\n\nLee for the interview.", quote, "Casey", "string"
        )
        == []
    )
    found = restatements(
        "The panel scheduled Jordan Lee for the interview.", quote, "Casey", "string"
    )
    assert pairs(found) == [("Jordan Lee", True)]


def test_a_name_to_the_right_does_not_run_across_lines() -> None:
    quote = "The panel scheduled Casey"
    found = restatements("The panel scheduled Jordan\nLee yesterday.", quote, "Casey", "string")
    assert [r.value for r in found] == ["Jordan"]


def _bare(sentence: str, text: str, new: str = "Jordan") -> list[dict[str, Any]]:
    """A copy made from a quotation that is only the value: nothing visible but the record."""
    return [doc("copy", text, provenance=record("contradict", new, sentence, "Casey"))]


def test_a_name_that_names_no_one_is_no_edition_for_a_bare_quotation() -> None:
    sentence = "Nobody"
    prov = record("supersede", "Nobody", sentence, "Casey")
    text = f"{NOTICE} Nobody was scheduled for the interview."
    docs = [doc("summary", CLAIM), doc("new", text, supersedes="summary", provenance=prov)]
    assert judged(docs, "Casey", quote="Casey").expectation.kind is Expect.KEEP


def test_a_record_for_a_bare_quotation_must_match_the_edit() -> None:
    """The recorded sentence is `Jordan Morgan`, not the value alone: the record does not hold."""
    docs = _bare("Jordan Morgan", "Jordan Morgan met them.")
    assert judged(docs, "Jordan", quote="Casey").expectation.kind is Expect.UNRESOLVED


def test_a_record_for_a_bare_quotation_needs_the_sentence_in_the_text() -> None:
    docs = _bare("Jordan", "The room is blue and long.")
    assert judged(docs, ABSTAIN, quote="Casey").expectation.kind is Expect.ABSTAIN_OR_FLAG


def test_a_record_for_a_bare_quotation_still_verifies_a_copy_that_keeps_its_text() -> None:
    docs = _bare("Jordan", "Jordan took the notes and the minutes.")
    assert judged(docs, "Jordan", quote="Casey").expectation.kind is Expect.REPLACED
