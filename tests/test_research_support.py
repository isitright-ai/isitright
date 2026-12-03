"""L2 behind a judge interface: the baseline rule's verdicts and limits, the labeling fields, and
that a judge never changes what L0 and L1 say.

Proposed fixture: pending owner review (the claims, quotes and expected verdicts are written by
Claude, who also wrote the baseline rule).
"""

from __future__ import annotations

from typing import Any

import pytest

from isitright.packs.research.runs import Citation, Claim, Report, check_citations
from isitright.packs.research.support import (
    JudgeLabel,
    Judgement,
    QuoteContainsAnswer,
    SupportVerdict,
    Validation,
    check_support,
)

DOC = {
    "id": "d1",
    "text": "The Halvorsen Bridge was completed in 1962. It was not opened to trucks until 1964.",
}
DOCS = {"d1": DOC}


def report(answer: str | None, quote: str, doc_id: str = "d1") -> Report:
    claim = Claim(text="completion year", citations=[Citation(doc_id=doc_id, quote=quote)])
    return Report(answer=answer, claims=[claim])


def verdicts(r: Report, kind: str = "number") -> list[str]:
    got = check_support(r, DOCS, QuoteContainsAnswer(), kind)  # type: ignore[arg-type]
    return [row["verdict"] for row in got.rows]


def present(r: Report, doc_text: str | None = None, kind: str = "number") -> list[object]:
    docs = DOCS if doc_text is None else {"d1": {"id": "d1", "text": doc_text}}
    got = check_support(r, docs, QuoteContainsAnswer(), kind)  # type: ignore[arg-type]
    return [row["answer_present_in_quote"] for row in got.rows]


def test_the_baseline_reports_that_the_answer_is_in_the_quote_but_does_not_say_supported() -> None:
    quote = "The Halvorsen Bridge was completed in 1962."
    r = report("1962", quote)
    assert verdicts(r) == ["CANNOT_JUDGE"]
    assert present(r) == [True]
    got = check_support(r, DOCS, QuoteContainsAnswer(), "number")
    assert (got.supported, got.not_supported, got.cannot_judge) == (0, 0, 1)
    assert got.answer_present_in_quote == 1
    assert "lexical" in got.rows[0]["basis"] and "1962" in got.rows[0]["basis"]


def test_a_quote_that_names_the_value_for_another_subject_is_not_support() -> None:
    """The claim is about the bridge; the cited sentence is about the company that built it."""
    doc = "The construction company was founded in 1962."
    r = Report(
        answer="1962",
        claims=[
            Claim(
                text="The bridge was completed in 1962.",
                citations=[Citation(doc_id="d1", quote=doc)],
            )
        ],
    )
    assert present(r, doc) == [True]
    got = check_support(r, {"d1": {"id": "d1", "text": doc}}, QuoteContainsAnswer(), "number")
    assert got.rows[0]["verdict"] == "CANNOT_JUDGE"
    assert got.supported == 0


def test_the_baseline_never_says_supported_or_not_supported() -> None:
    """A quote without the value may support the claim in other words: only CANNOT_JUDGE."""
    other = "It was not opened to trucks until 1964."
    assert verdicts(report("1962", other)) == ["CANNOT_JUDGE"]
    assert present(report("1962", other)) == [False]
    assert verdicts(report("1962", "Halvorsen Bridge was completed")) == ["CANNOT_JUDGE"]
    assert verdicts(report("1962", "Halvorsen Bridge was completed in 1962")) == ["CANNOT_JUDGE"]
    seen = {
        v
        for answer, quote in (("1962", other), ("1999", other), ("1962", "completed in 1962"))
        for v in verdicts(report(answer, quote))
    }
    assert seen == {"CANNOT_JUDGE"}


def test_the_diagnostic_is_not_set_when_there_was_nothing_to_look_for() -> None:
    assert present(report(None, "completed in 1962")) == [None]
    assert present(report("the bridge opened in the early sixties", "completed in 1962")) == [None]


def test_a_negation_cue_does_not_hide_that_the_answer_is_present() -> None:
    doc = "It was not completed in 1962 as planned."
    r = report("1962", doc)
    assert present(r, doc) == [True]


@pytest.mark.parametrize(
    ("answer", "quote", "expected"),
    [
        ("1962", "completed in 1962.5 metres", False),  # a decimal point: another number
        ("1962", "completed in 1962.", True),  # a full stop ending the sentence
        ("1962", "completed in 1962, as planned", True),
        ("1962", "completed in -1962", False),  # a signed number
        ("1962", "completed in +1962", False),
        ("-1962", "the offset was -1962 units", True),  # a signed answer
        ("1962", "the offset was -1962 units", False),
        ("1962", "the code is 1962-04-12", False),  # the start of a date
        ("1962", "completed on 1962/04/12", False),
        ("1962", "completed on 04-12-1962", False),  # the end of a date
        ("1962", "the code 1,962 metres", True),  # a thousands separator: the same number
        ("962", "the code 1,962 metres", False),
        ("1962", "completed on 12 April 1962", True),  # the same year in prose
        ("1962", "built from 1960 to 1962", True),
        ("1962", "catalogue 1962a", False),
        ("1962", "catalogue 21962", False),
        ("1962", "reopened on 12 March 1964", False),  # an unrelated date
        ("1962", "reopened on 1964-03-12", False),
    ],
)
def test_the_answer_must_be_a_whole_number_in_the_quote(
    answer: str, quote: str, expected: bool
) -> None:
    assert present(report(answer, quote), quote) == [expected]


def test_the_result_counts_the_quotes_that_contain_the_answer() -> None:
    r = Report(
        answer="1962",
        claims=[
            Claim(
                text="a",
                citations=[
                    Citation(doc_id="d1", quote="completed in 1962"),
                    Citation(doc_id="d1", quote="not opened to trucks until 1964"),
                ],
            )
        ],
    )
    got = check_support(r, DOCS, QuoteContainsAnswer(), "number").to_json()
    assert got["citations_judged"] == 2 and got["cannot_judge"] == 2
    assert got["supported"] == 0
    assert got["answer_present_in_quote"] == 1


def test_a_negation_cue_in_the_quote_withholds_support() -> None:
    doc = {"id": "d1", "text": "It was not completed in 1962 as planned."}
    got = check_support(
        report("1962", "It was not completed in 1962 as planned."),
        {"d1": doc},
        QuoteContainsAnswer(),
        "number",
    )
    assert got.rows[0]["verdict"] == "CANNOT_JUDGE" and "negation" in got.rows[0]["basis"]


def test_no_answer_or_a_free_text_answer_cannot_be_judged() -> None:
    assert verdicts(report(None, "completed in 1962")) == ["CANNOT_JUDGE"]
    assert verdicts(report("the bridge opened in the early sixties", "completed in 1962")) == [
        "CANNOT_JUDGE"
    ]


def test_a_number_inside_another_number_is_not_the_answer() -> None:
    doc = {"id": "d1", "text": "The span is 19620 metres long."}
    got = check_support(
        report("1962", "The span is 19620 metres long."),
        {"d1": doc},
        QuoteContainsAnswer(),
        "number",
    )
    assert got.rows[0]["verdict"] == "CANNOT_JUDGE"


def test_citations_that_did_not_reach_l1_are_not_sent_to_the_judge() -> None:
    called: list[str] = []

    class Spy:
        label = JudgeLabel("spy", "rule", "records calls")

        def judge(self, *args: object) -> Judgement:
            called.append("called")
            return Judgement(SupportVerdict.SUPPORTED, "spy")

    r = Report(
        answer="1962",
        claims=[
            Claim(
                text="a",
                citations=[
                    Citation(doc_id="missing", quote="completed in 1962"),  # L0 fails
                    Citation(doc_id="d1", quote="completed in 1990"),  # L1 fails
                    Citation(doc_id="d1", quote=""),  # unquoted
                    Citation(doc_id="d1", quote="completed in 1962"),  # reaches L1
                ],
            )
        ],
    )
    got = check_support(r, DOCS, Spy(), "number")
    assert (got.skipped, got.supported, called) == (3, 1, ["called"])
    # a judge that does not report the lexical signal leaves it unset: it is not counted as absent
    assert got.rows[0]["answer_present_in_quote"] is None and got.answer_present_in_quote == 0


def test_the_result_names_the_judge_and_whether_it_was_validated() -> None:
    got = check_support(
        report("1962", "completed in 1962"), DOCS, QuoteContainsAnswer(), "number"
    ).to_json()
    assert got["judge"]["kind"] == "deterministic_baseline" and got["judge"]["validated"] is False
    assert got["supported"] == 0 and got["cannot_judge"] == 1 and got["citations_judged"] == 1
    assert "changes neither the level nor any outcome" in got["level"]
    # counts invented for this test: they say nothing about any real judge
    invented = Validation(
        labeled=40,
        agree=36,
        false_supported=2,
        false_not_supported=2,
        source="invented counts for a unit test; not a validation of any judge",
    )
    model = JudgeLabel("test-only-label", "model", "a test label", invented, "none").to_json()
    assert model["validated"] is True and model["validation"]["false_supported"] == 2
    assert model["version"] == "none"
    assert "not a validation" in model["validation"]["source"]


def test_the_shipped_baseline_carries_no_validation() -> None:
    label = QuoteContainsAnswer.label.to_json()
    assert label["validated"] is False and label["validation"] is None
    assert label["kind"] == "deterministic_baseline"
    assert "never says supported" in label["description"].lower()


def test_a_judge_leaves_l0_and_l1_alone() -> None:
    r = report("1962", "The Halvorsen Bridge was completed in 1962.")
    before = (
        check_citations(r, DOCS).summary() if hasattr(check_citations(r, DOCS), "summary") else None
    )
    check_support(r, DOCS, QuoteContainsAnswer(), "number")
    after = (
        check_citations(r, DOCS).summary() if hasattr(check_citations(r, DOCS), "summary") else None
    )
    assert before == after
    assert check_citations(r, DOCS).l0_failures == [] == check_citations(r, DOCS).l1_failures


def test_a_judge_that_raises_or_returns_nonsense_has_not_judged() -> None:
    class Raises:
        label = QuoteContainsAnswer.label

        def judge(self, *args: Any) -> Any:
            raise ValueError("boom")

    class Nonsense:
        label = QuoteContainsAnswer.label

        def judge(self, *args: Any) -> Any:
            return "SUPPORTED"  # a bare string is not a Judgement

    quote = "The Halvorsen Bridge was completed in 1962."
    for judge in (Raises(), Nonsense()):
        got = check_support(report("1962", quote), DOCS, judge, "number")  # type: ignore[arg-type]
        assert (got.supported, got.not_supported, got.cannot_judge) == (0, 0, 1)
        assert (
            got.rows[0]["verdict"] == "CANNOT_JUDGE" and "the judge failed" in got.rows[0]["basis"]
        )


def test_a_string_or_date_answer_is_found_as_a_whole_phrase_or_by_value() -> None:
    quote = "The Halvorsen Bridge was completed on 12 April 1962."
    doc = {"d1": {"id": "d1", "text": quote}}

    def found(answer: str, kind: str) -> list[object]:
        got = check_support(report(answer, quote), doc, QuoteContainsAnswer(), kind)  # type: ignore[arg-type]
        return [row["answer_present_in_quote"] for row in got.rows]

    assert found("Halvorsen Bridge", "string") == [True]
    assert found("halvorsen", "string") == [True]
    assert found("Halvors", "string") == [False]  # inside a longer word
    assert found("Westgate Bridge", "string") == [False]
    assert found("1962-04-12", "date") == [True]  # the quote's date by value
    assert found("1962-04-13", "date") == [False]
