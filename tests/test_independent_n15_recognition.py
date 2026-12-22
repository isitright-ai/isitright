# Proposed fixture: pending owner review
"""Independent N15 review: recognition, edits, harvesting, substitution and performance.
Expected values are hand labelled from the written requirements, never computed by the helper
under test."""

from __future__ import annotations

import time
import tracemalloc
from typing import Any

import pytest

from isitright.core.entities import ModelError
from isitright.core.hints import HINT_KINDS, Hint
from isitright.core.mutations import World
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import (
    edit_span,
    hints_from_run,
    restates,
    substitution_holds,
)
from isitright.packs.research.mutators import Contradict, Plant, Supersede
from isitright.packs.research.runs import (
    Citation,
    Claim,
    RecordedRun,
    Report,
    SubjectLabel,
    normalize,
)
from isitright.packs.research.support import mentions_value

# (kind, value, text, expected mention)
MENTIONS = [
    ("string", "Casey", "casey, signed.", True),
    ("string", "Casey", "Caseyville", False),
    ("string", "Casey", "McCasey", False),
    ("string", "Casey", "Casey2", False),
    ("string", "Casey", "Casey_x", False),
    ("string", "The Board", "board met", True),
    ("string", "Ann Lee", "Ann  Lee.", True),
    ("string", "Ann Lee", "Ann, Lee", True),
    ("string", "Lee", "Ashlee", False),
    ("string", "the", "the end", False),
    ("string", "", "anything", False),
    *[
        ("number", "1965", t, True)
        for t in ("1965 kg", "(1965)", "was 1965.", "1965, then", "1,965", "1965.0")
    ],
    *[
        ("number", "1965", t, False)
        for t in (
            "1965a",
            "a1965",
            "1965kg",
            "-1965",
            "+1965",
            "1965-1970",
            "1970-1965",
            "12/1965",
            "1965/12",
            "1965.5",
            "3.1965",
            "21,965",
            "1965,000",
            "v.1965",
        )
    ],
    *[("number", "965", t, False) for t in ("1965", "1,965", "965-1", "0.965")],
    ("number", "196", "1,96", False),
    ("number", "-5", "fell to -5 overnight", True),
    ("number", "5", "fell to -5", False),
    *[
        ("date", "2024-03-05", t, True)
        for t in ("March 5, 2024", "5 March 2024", "2024-03-05", "from 2024-03-01 to 2024-03-05")
    ],
    ("date", "2024-03-05", "2024-03-15", False),
    ("date", "2024-03-05", "15 March 2024", False),
    ("date", "2024-03-05", "March 5, 20245", False),
    # revised from phase 1 R16: abbreviated months and ordinals are read, as answers are
    ("date", "2024-03-05", "Mar 5, 2024", True),
    ("date", "2024-03-05", "March 5th, 2024", True),
    ("date", "2024-03-05", "05/03/2024", False),
    *[("date", "2024", t, True) for t in ("March 5, 2024", "2024-03-05", "in 2024.")],
    ("date", "2024", "id 12024", False),
    ("date", "2024", "2024a", False),
]


@pytest.mark.parametrize(("kind", "value", "text", "expected"), MENTIONS)
def test_mentions(kind: str, value: str, text: str, expected: bool) -> None:
    assert mentions_value(text, value, kind) is expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kind", "answer", "value"),
    [
        ("number", "1,965", "1965"),
        ("number", "1965.0", "1965"),
        ("date", "March 5, 2024", "2024-03-05"),
    ],
)
def test_answer_normalization_equivalents(kind: str, answer: str, value: str) -> None:
    assert normalize(answer, kind) == normalize(value, kind)  # type: ignore[arg-type]


# -- edits ------------------------------------------------------------------------------------

NONE_EDITS = [
    ("Ashlee was scheduled.", "lee was scheduled", "Lee", "Kim", "string"),
    ("1965 units shipped.", "965 units shipped", "965", "970", "number"),
    ("Range 1965-1970 applies.", "1965", "1965", "1966", "number"),
    ("Cost was -12 points.", "12 points", "12", "14", "number"),
    ("Version 3.12 units.", "12 units", "12", "14", "number"),
    (
        "Casey was scheduled. Casey was scheduled.",
        "Casey was scheduled",
        "Casey",
        "Jordan",
        "string",
    ),
    ("go Casey go Casey go", "go Casey go", "Casey", "Jordan", "string"),
    ("Total 1,965 (1965) units.", "1,965 (1965) units", "1965", "1966", "number"),
    (
        "On 2024-03-05 (5 March 2024) they met.",
        "On 2024-03-05 (5 March 2024) they met",
        "2024-03-05",
        "2024-03-07",
        "date",
    ),
    ("Casey was scheduled.", "Casey was scheduled", "Morgan", "Jordan", "string"),
    ("We shipped 12 units.", "shipped 12 units", "12", "many", "number"),
    ("We shipped 12 units.", "shipped 12 units", "12", "12.0", "number"),
    ("Built in 1965a wing.", "Built in 1965", "1965", "1970", "number"),
]


@pytest.mark.parametrize(("text", "quote", "value", "new", "kind"), NONE_EDITS)
def test_no_edit(text: str, quote: str, value: str, new: str, kind: str) -> None:
    if new == "12.0":
        pytest.skip("equal values are refused at the hint: see the next test")
    assert edit_span(text, quote, value, new, kind) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "alternative", "kind"),
    [
        ("12", "12.0", "number"),
        ("12", "many", "number"),
        ("Casey", "casey.", "string"),
        ("Casey", "the Casey", "string"),
    ],
)
def test_a_declared_alternative_that_states_no_other_value_is_refused(
    value: str, alternative: str, kind: str
) -> None:
    hint = Hint(
        kind="fact_span",
        args={
            "doc_id": "a",
            "quote": value,
            "value": value,
            "answer_type": kind,
            "alternative": alternative,
        },
    )
    kind_check = HINT_KINDS["fact_span"]
    with pytest.raises(ModelError):
        kind_check.check(None, hint)


EDITS = [
    (
        "Casey was scheduled for the interview. Sam took notes.",
        "Casey was scheduled for the interview",
        "Casey",
        "Jordan",
        "string",
        "Jordan was scheduled for the interview. Sam took notes.",
    ),
    (
        "McCasey was scheduled. Casey was scheduled.",
        "Casey was scheduled",
        "Casey",
        "Jordan",
        "string",
        "McCasey was scheduled. Jordan was scheduled.",
    ),
    # revised from phase 1 E13: a declared value is the value as written
    (
        "We shipped 1,965 units.",
        "shipped 1,965 units",
        "1,965",
        "1970",
        "number",
        "We shipped 1970 units.",
    ),
    (
        "Met on March 5, 2024.",
        "Met on March 5, 2024",
        "March 5, 2024",
        "2024-03-07",
        "date",
        "Met on 2024-03-07.",
    ),
    (
        "Casey was scheduled.\n\nCasey left.",
        "Casey was scheduled",
        "Casey",
        "Jordan",
        "string",
        "Jordan was scheduled.\n\nCasey left.",
    ),
]


@pytest.mark.parametrize(("text", "quote", "value", "new", "kind", "expected"), EDITS)
def test_exact_edit(text: str, quote: str, value: str, new: str, kind: str, expected: str) -> None:
    result = edit_span(text, quote, value, new, kind)  # type: ignore[arg-type]
    assert result is not None and result[0] == expected


# hand labelled: whether the token stands whole when attached like this
NUMBER_ATTACH = [
    ("", "", True),
    (" ", " ", True),
    ("(", ")", True),
    ("", ".", True),
    ("", ", then", True),
    ("", " kg", True),
    ("a", "", False),
    ("", "a", False),
    ("-", "", False),
    ("+", "", False),
    ("/", "", False),
    ("", "/2", False),
    ("", "-2", False),
    (".", "", False),
    ("", ".5", False),
    (",", "", False),
    ("", ",500", False),
    ("3,", "", False),
    ("", "_", False),
]


@pytest.mark.parametrize(("pre", "post", "whole"), NUMBER_ATTACH)
def test_property_detection_edit_and_verification_agree(pre: str, post: str, whole: bool) -> None:
    sentence = f"The count was {pre}4711{post}"
    assert mentions_value(sentence, "4711", "number") is whole
    result = edit_span(sentence, sentence, "4711", "5000", "number")
    assert (result is not None) is whole
    if result is not None:
        assert result[0] == f"The count was {pre}5000{post}"  # only the intended characters
        assert mentions_value(result[2], "5000", "number")
        assert substitution_holds(sentence, "4711", "5000", result[2], "number")


@pytest.mark.parametrize(("pre", "post", "whole"), [c for c in NUMBER_ATTACH if not c[2]])
def test_property_extracting_a_quote_creates_no_value(pre: str, post: str, whole: bool) -> None:
    text = f"The count was {pre}4711{post}"
    for quote in ("4711", "was 4711", "4711 ok", f"was {pre}4711"):
        if quote in text:
            assert edit_span(text, quote, "4711", "5000", "number") is None
            assert not restates(text, f"count {quote}", "4711", "number")


@pytest.mark.parametrize("k", [1, 2, 3, 50])
def test_property_multiple_positions(k: int) -> None:
    text = "Intro. " + "Casey was scheduled. " * k + "End."
    result = edit_span(text, "Casey was scheduled", "Casey", "Jordan")
    if k == 1:
        assert result is not None and result[0] == "Intro. Jordan was scheduled. End."
    else:
        assert result is None


CLAIM = "Casey was scheduled for the interview"


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        ("Jordan was scheduled for the interview", True),
        ("Jordan", False),
        ("Jordan took notes", False),
        ("Jordan was scheduled for the interviews", False),
        ("OldJordan was scheduled for the interview", False),
        ("Jordan was booked for the interview", False),
        ("Jordan was not scheduled for the interview", False),
    ],
)
def test_substitution_holds(sentence: str, expected: bool) -> None:
    assert substitution_holds(CLAIM, "Casey", "Jordan", sentence, "string") is expected


@pytest.mark.parametrize(
    ("quote", "value", "other", "expected"),
    [
        ("Casey", "Casey", "Casey was scheduled for the interview.", False),
        ("the Casey", "Casey", "Ask the Casey.", False),
        ("1965", "1965", "There were 1965 attendees.", False),
        ("12 units", "12", "We returned 112 units.", False),
        ("12 units", "12", "We returned -12 units.", False),
        ("12 units", "12", "We returned 3.12 units.", False),
        ("scheduled Casey", "Casey", "We rescheduled Casey.", False),
        ("Casey was", "Casey", "Casey was ill.", True),
    ],
)
def test_surviving_original_support(quote: str, value: str, other: str, expected: bool) -> None:
    kind = "number" if value.isdigit() else "string"
    assert restates(other, quote, value, kind) is expected  # type: ignore[arg-type]


# -- harvesting -------------------------------------------------------------------------------


def _run(answer: str, *cites: tuple[str, str]) -> RecordedRun:
    claims = [Claim(text="c", citations=[Citation(doc_id=d, quote=q) for d, q in cites])]
    return RecordedRun(
        subject=SubjectLabel(kind="stand_in", name="i"),
        task_id="t",
        question="q",
        report=Report(answer=answer, claims=claims),
    )


@pytest.mark.parametrize("mutator", [Plant(), Contradict(), Supersede()], ids=lambda m: m.family)
def test_a_harvested_number_followed_by_a_comma_edits_only_the_number(mutator: Any) -> None:
    """A year followed by a comma: the value is the year, and the comma is unrelated text."""
    text = "In 1965, the bridge opened."
    docs = {"a": {"id": "a", "title": "A", "text": text, "date": "2026-01-01"}}
    hints = hints_from_run(_run("1965", ("a", text)), "number", "When?", docs)
    assert hints.of("fact_span")[0].args["value"] == "1965"
    world = World(make_state(list(docs.values()), "2026-12-31"))
    mutations = list(mutator.propose(world_spec("t"), world, hints))
    assert mutations
    for mutation in mutations:
        added = [d for d in world.apply(mutation).state.entities("documents") if d["id"] != "a"]
        # a year moves three years (the documented alternative rule), the comma stays
        assert added[0]["text"].endswith("In 1968, the bridge opened.")


def test_harvesting_takes_the_value_only_where_it_stands_whole() -> None:
    """The first citation holds `Ann` only inside `Annual`; the second states it."""
    docs = {
        "d0": {"id": "d0", "title": "0", "text": "Annual review was led by Bob."},
        "d1": {"id": "d1", "title": "1", "text": "Ann was scheduled."},
    }
    run = _run("Ann", ("d0", "Annual review was led by Bob"), ("d1", "Ann was scheduled"))
    hints = hints_from_run(run, "string", "Who?", docs)
    assert hints.of("fact_span")[0].args["doc_id"] == "d1"


# -- performance ------------------------------------------------------------------------------


def _cost(text: str, quote: str) -> tuple[float, int]:
    tracemalloc.start()
    start = time.perf_counter()
    edit_span(text, quote, "Casey", "Jordan")
    restates(text, quote, "Casey", "string")
    elapsed = time.perf_counter() - start
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return elapsed, peak


@pytest.mark.parametrize(
    "unit", ["Casey went home. ", "Nothing to see here. "], ids=["repeated", "large"]
)
def test_property_large_documents_scale_linearly(unit: str) -> None:
    tail = "Casey went home."
    small = unit * 10_000 + tail
    large = unit * 40_000 + tail
    t1, _ = _cost(small, "Casey went home")
    t4, peak = _cost(large, "Casey went home")
    assert t4 < max(12 * t1, 1.0)
    assert peak < 15 * len(large)
