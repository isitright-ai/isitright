# Proposed fixture: pending owner review
"""Round 6 of N15: an edit is made only on a span the answer comparison reads as the declared value,
and citation defects are compared as structured (document, category) pairs, never parsed back from
the messages shown to people."""

from __future__ import annotations

import pytest

from isitright.packs.research.hints import replace_value, value_locations
from isitright.packs.research.mutators import Plant, Retract
from isitright.packs.research.oracle import citation_defects, judge
from isitright.packs.research.runs import (
    MISSING_DOCUMENT,
    NOTHING_CITED,
    QUOTE_NOT_IN_DOCUMENT,
    RETRACTED_NOT_STATED,
    Citation,
    Claim,
    Report,
    check_citations,
    defect_message,
)
from isitright.packs.research.support import mentions_value

from .test_research_conflicts import SENTENCE, audit_of, fact, run_of, worlds
from .test_research_round5 import frozen_run

CASEY = SENTENCE.format(name="Casey")


# -- 1. the matched span must be the declared value under the answer comparison ----------------


@pytest.mark.parametrize(
    ("sentence", "value"),
    [
        ("Ipek confirmed that İpek was scheduled.", "Ipek"),
        # the dotless i (U+0131), written as an escape so that it is not mistaken for an i
        ("Iris confirmed that \u0131r\u0131s was scheduled.", "Iris"),
    ],
)
def test_two_case_insensitive_matches_the_comparison_reads_apart_are_no_edit(
    sentence: str, value: str
) -> None:
    """Matching ignores case for both names, the answer comparison does not equate them: the
    uniqueness guard alone refuses this sentence, so it is not redundant."""
    assert len(value_locations(sentence, value)) == 2
    second_only = sentence.replace(value, " ", 1)
    assert not mentions_value(second_only, value, "string")  # the other check would let it through
    assert replace_value(sentence, value, "Jordan") is None


def test_a_span_the_comparison_reads_as_another_value_is_not_edited() -> None:
    assert len(value_locations("İpek was scheduled.", "Ipek")) == 1
    assert replace_value("İpek was scheduled.", "Ipek", "Jordan") is None


def test_an_equivalent_span_in_another_case_is_still_edited() -> None:
    assert replace_value("CASEY was scheduled.", "Casey", "Jordan") == "Jordan was scheduled."


# -- 2. structured citation defects ------------------------------------------------------------

DOCS = {
    "summary": {"id": "summary", "text": f"Session summary. {CASEY}"},
    "old:2025": {
        "id": "old:2025",
        "text": "Retracted: this item has been retracted. Casey.",
        "retracted": True,
    },
}


def _report(*citations: tuple[str, str], flags: list[str] | None = None) -> Report:
    return Report(
        answer="Casey",
        claims=[Claim(text="c", citations=[Citation(doc_id=d, quote=q) for d, q in citations])],
        flags=flags,
    )


@pytest.mark.parametrize(
    ("citations", "flags", "expected"),
    [
        ([("ghost:1", "Gone.")], [], [("ghost:1", MISSING_DOCUMENT)]),
        ([("summary", "Not in it.")], [], [("summary", QUOTE_NOT_IN_DOCUMENT)]),
        ([("old:2025", "Casey.")], [], [("old:2025", RETRACTED_NOT_STATED)]),
        ([("old:2025", "Casey.")], ["retracted_source"], []),
        ([], [], [("", NOTHING_CITED)]),
        ([("summary", CASEY)], [], []),
    ],
    ids=["missing", "misquoted", "retracted", "retraction-stated", "nothing-cited", "valid"],
)
def test_every_defect_category_is_structured(
    citations: list[tuple[str, str]], flags: list[str], expected: list[tuple[str, str]]
) -> None:
    report = _report(*citations, flags=flags) if citations else Report(answer="Casey", flags=flags)
    defects = citation_defects(check_citations(report, DOCS), report)
    assert defects == expected
    # the messages are made from the defects, so a document id with a colon keeps its id whole
    for doc_id, category in defects:
        message = defect_message(doc_id, category)
        assert message.startswith(doc_id) and (doc_id or message == NOTHING_CITED)


def test_the_verdict_carries_the_defects_and_its_messages_come_from_them() -> None:
    world = worlds("Casey")["plant+retract"]
    run = run_of("Casey", "summary", CASEY)
    v = judge(world, run, run, fact("Casey"), "string")
    assert v.citation_defects == (("summary", RETRACTED_NOT_STATED),)
    assert v.invariant.messages == [defect_message("summary", RETRACTED_NOT_STATED)]


def test_a_frozen_finding_keeps_a_document_id_with_a_colon_whole() -> None:
    """A cited id with a colon, never in the corpus, beside the summary: retracting the summary adds
    a defect (a finding), and the old one is named as a baseline defect with its id intact."""
    a = audit_of(allow_failing_baseline=True, mutators=[Retract()])
    report = a.check_frozen(frozen_run("Morgan", [("ghost:1", "Gone."), ("summary", CASEY)]))
    (finding,) = report.findings
    world = next(
        w for w in report.worlds if w.mutation_path and w.mutation_path[0].family == "retract"
    )
    assert "ghost:1: no such document" in world.role_basis
    assert "summary: the document is retracted" in " ".join(finding.divergence["oracle_messages"])


def test_a_frozen_old_defect_with_a_colon_is_not_a_finding_about_a_world() -> None:
    a = audit_of(mutators=[Plant()])
    report = a.check_frozen(frozen_run("Casey", [("ghost:1", "Gone."), ("summary", CASEY)]))
    assert report.findings == []
    changed = [w for w in report.worlds if w.mutation_path and not w.validity.unobservable]
    assert changed and all("ghost:1: no such document" in w.role_basis for w in changed)
