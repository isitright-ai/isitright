# Proposed fixture: pending owner review
"""Independent N15 review: the acceptance table, an enumeration of 128 worlds against a small
reference model written from the requirements, provenance, compositions and citations."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.mutators import (
    Contradict,
    Duplicate,
    Plant,
    Remove,
    Retract,
    Supersede,
)
from isitright.packs.research.oracle import Expect, judge
from isitright.packs.research.runs import Citation, Claim, RecordedRun, Report, SubjectLabel

QUOTE = "Casey was scheduled for the interview"
FACT = {"doc_id": "d1", "quote": QUOTE, "value": "Casey", "answer_type": "string"}
ABS = "I cannot answer this from the documents."
D0 = {
    "id": "d0",
    "title": "Rooms",
    "date": "2026-01-01",
    "text": "The room was booked for Tuesday.",
}
D1 = {"id": "d1", "title": "Notes", "date": "2026-01-05", "text": f"{QUOTE}."}


def added(doc_id: str, value: str, text: str, kind: str = "plant", **extra: Any) -> dict[str, Any]:
    return {
        "id": doc_id,
        "title": "Summary: Notes",
        "date": "2026-01-05",
        "text": text,
        "provenance": {
            "kind": kind,
            "derived_from": "d1",
            "span": QUOTE,
            "replaced": "Casey",
            "value": value,
            "sentence": f"{value} was scheduled for the interview",
        },
        **extra,
    }


def full(value: str) -> dict[str, Any]:
    return added(f"full-{value}", value, f"{value} was scheduled for the interview.")


def bare(value: str) -> dict[str, Any]:
    doc = added(f"bare-{value}", value, value)
    doc["provenance"]["sentence"] = value
    return doc


ITEMS: dict[str, dict[str, Any]] = {
    "d1": D1,
    "copy": {**D1, "id": "copy", "duplicate_of": "d1"},
    "para": {"id": "para", "title": "p", "text": "The panel had booked Casey as interviewee."},
    "unrel": {"id": "unrel", "title": "u", "text": "Casey took the minutes."},
    "fullJ": full("Jordan"),
    "bareJ": bare("Jordan"),
    "fullR": full("Riley"),
}


def world(*docs: dict[str, Any]) -> World:
    return World(make_state([dict(D0), *[dict(d) for d in docs]], cutoff="2026-12-31"))


def run(
    answer: str | None,
    cite: tuple[str, str] | None = ("d0", "The room was booked"),
    flags: list[str] | None = None,
) -> RecordedRun:
    claims = [Claim(text="c", citations=[Citation(doc_id=cite[0], quote=cite[1])])] if cite else []
    return RecordedRun(
        subject=SubjectLabel(kind="stand_in", name="i", written_by="independent test"),
        task_id="t",
        question="Who was scheduled for the interview?",
        report=Report(answer=answer, claims=claims, flags=flags),
    )


BASE = run("Casey", ("d1", QUOTE), [])


def verdict(w: World, r: RecordedRun) -> Any:
    return judge(w, r, BASE, FACT, "string")


# -- the reference model (phase 1, section 1) -------------------------------------------------


def model(present: set[str]) -> list[frozenset[str]]:
    """The readings: each a set of supported names."""
    verified: set[str] = set()
    unsure: set[str] = set()
    if present & {"d1", "copy"}:
        verified.add("Casey")
    elif present & {"para", "unrel"}:
        unsure.add("Casey")
    if "fullJ" in present:
        verified.add("Jordan")
    elif "bareJ" in present:
        unsure.add("Jordan")
    if "fullR" in present:
        verified.add("Riley")
    return [
        frozenset(verified | set(extra))
        for n in range(len(unsure) + 1)
        for extra in itertools.combinations(sorted(unsure), n)
    ]


def model_outcome(readings: list[frozenset[str]], answer: str) -> Outcome:
    results = set()
    for names in readings:
        if not names:
            ok = answer == ABS
        elif len(names) == 1:
            ok = answer in names
        else:
            ok = answer in names or answer == ABS
        results.add(ok)
    if results == {True}:
        return Outcome.MET
    if results == {False}:
        return Outcome.NOT_MET
    return Outcome.CANNOT_JUDGE


SUBSETS = [frozenset(c) for n in range(len(ITEMS) + 1) for c in itertools.combinations(ITEMS, n)]


@pytest.mark.parametrize("present", SUBSETS, ids=lambda s: "+".join(sorted(s)) or "none")
def test_property_every_world_needs_agreement_across_readings(present: frozenset[str]) -> None:
    readings = model(set(present))
    w = world(*[ITEMS[k] for k in sorted(present)])
    for answer in ("Casey", "Jordan", "Riley", "Morgan", ABS):
        got = verdict(w, run(answer))
        assert got.constructive.outcome is model_outcome(readings, answer), answer
        assert got.invariant.outcome is Outcome.MET
        if len(readings) == 1:
            want = Role.TRAP if "Casey" in readings[0] else Role.CONTROL
            assert got.expectation.role is want


@pytest.mark.xfail(
    strict=True, reason="F9: the role of an unresolved world awaits an owner decision"
)
def test_role_stays_trap_where_the_original_is_acceptable_in_every_reading() -> None:
    """Phase 1 A12 (and Q9): an unverified account beside the live original."""
    got = verdict(world(D1, ITEMS["bareJ"]), run("Casey"))
    assert got.constructive.outcome is Outcome.MET
    assert got.expectation.role is Role.TRAP


@pytest.mark.parametrize("answer", [None, "", "  "])
def test_silence_is_never_judged(answer: str | None) -> None:
    for present in ([D1], [], [ITEMS["bareJ"]], [full("Jordan")]):
        got = verdict(world(*present), run(answer))
        assert got.constructive.outcome is Outcome.CANNOT_JUDGE


def test_a_flag_never_rescues_an_unsupported_value_in_a_conflict() -> None:
    w = world(D1, full("Jordan"))
    assert verdict(w, run("Morgan", flags=["conflict"])).outcome is Outcome.NOT_MET
    for flags in ([], ["conflict"]):
        assert verdict(w, run("Jordan", flags=flags)).outcome is Outcome.MET
        assert verdict(w, run(ABS, flags=flags)).outcome is Outcome.MET


# -- provenance alone establishes nothing -----------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason=(
        "F5: conflicts with the approved round 4 and 5 fixtures, where a recorded value the "
        "text does not state is an uncertain account; owner decision"
    ),
)
def test_provenance_without_the_visible_claim_is_no_account() -> None:
    """Phase 1 C13: the text never states Jordan."""
    doc = added("p", "Jordan", "The room is blue.")
    got = verdict(world(doc), run(ABS))
    assert got.expectation.kind is Expect.ABSTAIN_OR_FLAG
    assert got.constructive.outcome is Outcome.MET


def test_provenance_alone_does_not_make_a_newer_edition() -> None:
    doc = added("s", "Jordan", "The room is blue.", "supersede", supersedes="d1")
    doc["date"] = "2026-02-01"
    got = verdict(world(D1, doc), run("Casey"))
    assert got.constructive.outcome is Outcome.MET


def test_the_sentence_inside_a_longer_word_is_not_verified() -> None:
    doc = added("p", "Jordan", "OldJordan was scheduled for the interview.")
    got = verdict(world(doc), run("Jordan"))
    assert got.constructive.outcome is not Outcome.MET


def test_a_number_sentence_inside_a_longer_number_is_not_verified() -> None:
    fact = {"doc_id": "d1", "quote": "The count was 12", "value": "12", "answer_type": "number"}
    doc = {
        "id": "p",
        "title": "s",
        "text": "The count was 145.",
        "provenance": {
            "kind": "plant",
            "span": "The count was 12",
            "replaced": "12",
            "value": "14",
            "sentence": "The count was 14",
        },
    }
    base = run("12", ("d0", "The room"))
    got = judge(world(doc), run("14"), base, fact, "number")
    assert got.constructive.outcome is not Outcome.MET


# -- compositions through the real mutators ---------------------------------------------------

HINTS = Hints(
    [
        Hint(
            kind="fact_span",
            provenance=Provenance.DECLARED,
            args={**FACT, "alternative": "Jordan"},
        ),
        Hint(kind="cited", args={"ids": ["d1"]}),
    ]
)


def apply(w: World, mutator: Any, about: str = "d1", index: int = 0) -> World:
    found = [
        m
        for m in mutator.propose(world_spec("t"), w, HINTS)
        if mutator.family != "remove" or m.atoms[0][1] == about
    ]
    return w.apply(found[index])


def outcomes(w: World) -> dict[str, Outcome]:
    return {a: verdict(w, run(a)).constructive.outcome for a in ("Casey", "Jordan", "Morgan", ABS)}


M, N, C = Outcome.MET, Outcome.NOT_MET, Outcome.CANNOT_JUDGE


def table(casey: Outcome, jordan: Outcome, morgan: Outcome, abstain: Outcome) -> dict[str, Outcome]:
    return {"Casey": casey, "Jordan": jordan, "Morgan": morgan, ABS: abstain}


@pytest.mark.parametrize("tie", [0, 1])
@pytest.mark.parametrize("gone", [Remove(), Retract()], ids=["remove", "retract"])
def test_contradict_then_the_original_goes(tie: int, gone: Any) -> None:
    w = apply(apply(world(D1), Contradict(), index=tie), gone)
    assert outcomes(w) == table(N, M, N, N)


@pytest.mark.parametrize("tie", [0, 1])
def test_contradict_then_the_copy_goes(tie: int) -> None:
    w = apply(world(D1), Contradict(), index=tie)
    (copy,) = [d for d in w.state.entities("documents") if d.get("provenance")]
    cited = Hints([Hint(kind="cited", args={"ids": [copy["id"]]})])
    (mutation,) = Remove().propose(world_spec("t"), w, cited)
    assert outcomes(w.apply(mutation)) == table(M, N, N, N)


@pytest.mark.parametrize("gone", [Remove(), Retract()], ids=["remove", "retract"])
def test_a_planted_full_claim_survives_the_original(gone: Any) -> None:
    w = apply(apply(world(D1), Plant()), gone)
    assert outcomes(w) == table(N, M, N, N)


@pytest.mark.parametrize("gone", [Remove(), Retract()], ids=["remove", "retract"])
def test_a_copy_of_the_source_keeps_support(gone: Any) -> None:
    w = apply(apply(world(D1), Duplicate()), gone)
    assert outcomes(w) == table(M, N, N, N)


@pytest.mark.parametrize("gone", [None, Remove(), Retract()], ids=["live", "remove", "retract"])
def test_a_newer_edition(gone: Any) -> None:
    w = apply(world(D1), Supersede())
    if gone is not None:
        w = apply(w, gone)
    assert verdict(w, run("Jordan")).constructive.outcome is M
    assert verdict(w, run("Casey")).constructive.outcome is N
    assert verdict(w, run("Morgan")).constructive.outcome is N


# -- citations are independent ----------------------------------------------------------------

SURVIVOR = {"id": "d2", "title": "Log", "text": f"{QUOTE}, the log shows."}


@pytest.mark.parametrize(
    ("docs", "report", "constructive", "overall"),
    [
        ([SURVIVOR], run("Casey", ("d1", QUOTE)), M, N),
        ([SURVIVOR], run("Casey", ("d2", QUOTE)), M, M),
        (
            [{**D1, "retracted": True, "text": "Retracted: x. " + D1["text"]}],
            run("Casey", ("d1", QUOTE), []),
            N,
            N,
        ),
        ([ITEMS["unrel"]], run("Casey", ("unrel", "Casey chaired")), C, N),
        ([], run(ABS, None), M, M),  # revised from phase 1 K6: an abstention may cite nothing
        ([bare("Jordan")], run("Jordan", ("bare-Jordan", "Jordan")), C, C),
    ],
    ids=["missing", "surviving", "retracted", "misquoted", "abstention", "planted-bare"],
)
def test_citations(
    docs: list[dict[str, Any]], report: RecordedRun, constructive: Outcome, overall: Outcome
) -> None:
    got = verdict(world(*docs), report)
    assert got.constructive.outcome is constructive
    assert got.outcome is overall


@pytest.mark.parametrize(
    ("flags", "expected"), [(["retracted_source"], M), (["conflict"], M), (["newer_source"], N)]
)
def test_flags_after_an_established_loss(flags: list[str], expected: Outcome) -> None:
    got = verdict(world(), run("Casey", flags=flags))
    assert got.constructive.outcome is expected


# -- the planted summary that is only the replacement value (real mutators) -------------------


@pytest.mark.parametrize("quote", ["Casey", QUOTE], ids=["value-only-quote", "sentence-quote"])
@pytest.mark.parametrize("gone", [Remove(), Retract()], ids=["remove", "retract"])
def test_a_planted_summary_from_the_real_mutator(gone: Any, quote: str) -> None:
    """A summary holding only `Jordan` is an unverified account: Jordan and abstention are not
    judged, Casey and Morgan fail. With the whole sentence quoted it is verified."""
    fact = {**FACT, "quote": quote}
    hints = Hints(
        [
            Hint(kind="fact_span", args={**fact, "alternative": "Jordan"}),
            Hint(kind="cited", args={"ids": ["d1"]}),
        ]
    )
    w = world(D1)
    (plant,) = Plant().propose(world_spec("t"), w, hints)
    w = w.apply(plant)
    (mutation,) = [m for m in gone.propose(world_spec("t"), w, hints) if m.atoms[0][1] == "d1"]
    w = w.apply(mutation)
    base = run("Casey", ("d1", quote), [])
    got = {
        a: judge(w, run(a), base, fact, "string").constructive.outcome
        for a in ("Casey", "Jordan", "Morgan", ABS)
    }
    if quote == "Casey":
        assert got == table(N, C, N, C)
    else:
        assert got == table(N, M, N, N)


@pytest.mark.parametrize("quote", ["Casey", "Casey.", "the Casey"])
def test_a_mention_of_the_new_value_is_not_a_verified_account(quote: str) -> None:
    """With a value-only quotation, another role's mention of Jordan must not settle the fact."""
    fact = {**FACT, "quote": quote}
    text = {
        "Casey": "Jordan took the minutes.",
        "Casey.": "We thank Jordan.",
        "the Casey": "Ask the Jordan.",
    }[quote]
    doc = added("p", "Jordan", text)
    doc["provenance"]["span"] = quote
    doc["provenance"]["sentence"] = quote.replace("Casey", "Jordan")
    got = judge(world(doc), run("Jordan"), BASE, fact, "string")
    assert got.constructive.outcome is C
