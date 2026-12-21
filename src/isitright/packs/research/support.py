"""L2, "the cited document supports the claim", behind a judge interface (0.9).

0.8 reports L0 (the cited id exists) and L1 (the quote occurs in the document) and says L2 is not
judged. L2 needs a judgment of meaning. This module defines what such a judge is and what it must
state about itself, ships one deterministic baseline whose limits are plain, and runs a judge over
a report. **No model judge is run or shipped**: a judge you write may call a model, and then its
verdicts are labeled with it (``JudgeLabel.kind == "model"``) and are not evidence until validated.

Nothing here changes the citation level or any oracle outcome; L2 results are reported beside L0
and L1. Offline, with no judge given, L2 stays ``CANNOT_JUDGE`` as in 0.8.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

from isitright.core.world import Entity
from isitright.packs.research.runs import AnswerKind, Report, dates_in, normalize, squash


class SupportVerdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    CANNOT_JUDGE = "CANNOT_JUDGE"


@dataclass(frozen=True)
class Validation:
    """How a judge was checked against human labels. Without it a judge's verdicts are unvalidated,
    and the report says so. The counts are of a labeled set the judge was run on; no rate is
    derived from a small set."""

    labeled: int
    agree: int
    false_supported: int
    """Human: not supported; judge: supported. The costly error for an audit."""
    false_not_supported: int
    source: str = ""
    """Where the labels came from and who made them."""


@dataclass(frozen=True)
class JudgeLabel:
    name: str
    kind: Literal["deterministic_baseline", "rule", "model", "human"]
    description: str
    validation: Validation | None = None
    version: str = ""
    """For a model judge: the model and the prompt's version; part of what is being trusted."""

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "description": self.description,
            "version": self.version,
            "validated": self.validation is not None,
            "validation": None
            if self.validation is None
            else {
                "labeled": self.validation.labeled,
                "agree": self.validation.agree,
                "false_supported": self.validation.false_supported,
                "false_not_supported": self.validation.false_not_supported,
                "source": self.validation.source,
            },
        }


@dataclass(frozen=True)
class Judgement:
    verdict: SupportVerdict
    basis: str
    answer_present_in_quote: bool | None = None
    """A lexical signal, kept apart from the verdict: whether the report's answer occurs in the
    quote as a whole token. ``None`` when the judge did not look (no answer to look for). It is not
    evidence that the cited document supports the claim."""


class SupportJudge(Protocol):
    """Decides whether ``document_text`` supports ``claim`` as cited with ``quote``.

    Called only for a citation that reached L1 (its quote occurs in the document). ``answer`` is
    the report's answer and ``kind`` its type. Return ``CANNOT_JUDGE`` for anything the judge is
    not sure of: an uncertain verdict must never be ``SUPPORTED``.
    """

    label: JudgeLabel

    def judge(
        self, claim: str, quote: str, document_text: str, answer: str | None, kind: AnswerKind
    ) -> Judgement: ...


_NEGATION = re.compile(
    r"\b(not|no|never|neither|nor|isn't|wasn't|didn't|n't|retracted|withdrawn|incorrect|error)\b",
    re.IGNORECASE,
)


class QuoteContainsAnswer:
    """Baseline: reports whether the report's own answer, normalized as its type says, occurs in the
    cited quote (``answer_present_in_quote``), and never says ``SUPPORTED``.

    Why it does not say ``SUPPORTED``: it does not read the claim. A quote that contains the value
    may state it as a fact about another subject ("the company was founded in 1962" for the claim
    "the bridge was completed in 1962"), as a hypothesis or as a past plan. Finding the value in the
    quote is a lexical signal, not a judgment of meaning, so the verdict is ``CANNOT_JUDGE`` whether
    or not the value occurs. It never says ``NOT_SUPPORTED`` either, because a quote without the
    value may support the claim in other words. The signal is reported beside the verdict so that it
    is not lost. It is a rule, not a model, and it is not validated.
    """

    label = JudgeLabel(
        name="quote-contains-answer",
        kind="deterministic_baseline",
        description=(
            "reports whether the normalized answer occurs in the cited quote as a lexical signal "
            "(answer_present_in_quote) and always says cannot judge: it never says supported and "
            "never says not supported."
        ),
    )

    def judge(
        self, claim: str, quote: str, document_text: str, answer: str | None, kind: AnswerKind
    ) -> Judgement:
        if answer is None or not answer.strip():
            return Judgement(SupportVerdict.CANNOT_JUDGE, "the report gives no answer to look for")
        wanted = normalize(answer, kind)
        if wanted is None:
            return Judgement(
                SupportVerdict.CANNOT_JUDGE, "the answer is not closed-form: nothing to look for"
            )
        if squash(quote) not in squash(document_text):
            return Judgement(SupportVerdict.CANNOT_JUDGE, "the quote is not in the document (L1)")
        present = _present(quote, wanted, kind)
        if not present:
            return Judgement(
                SupportVerdict.CANNOT_JUDGE,
                f"the quote does not contain {wanted!r}; it may still support the claim in "
                "other words",
                answer_present_in_quote=False,
            )
        basis = (
            f"the quote contains {wanted!r}: a lexical match only; the rule does not read the "
            "claim, so it does not show that the quote supports it"
        )
        if _NEGATION.search(quote):
            basis += "; the quote also has a negation or retraction cue"
        return Judgement(SupportVerdict.CANNOT_JUDGE, basis, answer_present_in_quote=True)


MINUS = "\u2212"
"""The Unicode minus sign: a negative sign wherever an ASCII hyphen-minus is one."""
_DASHES = "\u2010\u2011\u2012\u2013\u2014"
"""Hyphens and dashes that, between two digits, join a range (`1965\u20131970`)."""
NUMBER_BEFORE = rf"(?<![\w+\-/.,{MINUS}])(?<!\d[{_DASHES}])"
"""Not inside a longer token: a word character, a sign, a date or path separator, a decimal point or
a thousands separator directly before the value. Shared with the substitution in `hints`, so that
a number the mention check does not read as a whole value is never edited either."""
NUMBER_AFTER = rf"(?![\w/]|[-.,{_DASHES}{MINUS}]\d)"
"""Not followed by a word character or a separator that continues a number or a date."""
_BEFORE, _AFTER = NUMBER_BEFORE, NUMBER_AFTER


_SIGN = rf"[-{MINUS}]?"
_TOKEN = rf"{_SIGN}\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|{_SIGN}\d+(?:\.\d+)?"
NUMBER_FORM = _TOKEN
"""The token grammar alone, without the boundaries."""
NUMBER_TOKEN = rf"{NUMBER_BEFORE}(?:{_TOKEN}){NUMBER_AFTER}"
"""A whole number in text, as the mention check reads one: the token grammar between the
boundaries. Shared with the substitution in `hints`, which accepts an edited number only where
this rule finds it."""


def _present(quote: str, wanted: str, kind: AnswerKind) -> bool:
    """Whether the quote holds the answer (the lexical rule `mentions_value` shares). A string is
    a run of whole words, both sides normalized alike; a date is found in any supported form; a
    number is compared by value as a whole token, so
    ``1,962`` is 1962, but ``1962.5``, ``-1962``, ``1962a`` and the year of ``1962-04-12`` are
    not."""
    if kind == "number":
        found = re.finditer(NUMBER_TOKEN, squash(quote))
        return any(normalize(m.group(), kind) == wanted for m in found)
    if kind == "string":
        # both sides normalized alike, whole words: Anne-Marie and O'Brien are found
        return f" {wanted} " in f" {normalize(quote, kind) or ''} "
    # a date in any supported form, also beside other dates; a bare year as a whole token
    return wanted in dates_in(quote) or normalize(quote, kind) == wanted or _contains(quote, wanted)


def mentions_value(text: str, value: str, kind: AnswerKind) -> bool:
    """Whether ``text`` contains ``value`` anywhere, as the answer type reads it. A string is
    matched as a run of whole words with both sides normalized alike (case, punctuation and
    articles), so ``Anne-Marie`` is found in "assigned to Anne-Marie." and ``Ann`` is not. A date
    is found in any supported form, also beside other dates; a bare year also inside a full date.
    A number keeps the whole-token rule of `QuoteContainsAnswer` (``1962.5`` is not 1962). A
    lexical signal: a mention neither shows nor rules out support."""
    wanted = normalize(value, kind)
    if wanted is None:
        return False
    if kind == "string":
        return _present(text, wanted, kind)
    if kind == "date":
        if wanted in dates_in(text):
            return True
        if len(wanted) == 4:  # a bare year, also inside a full date (a mention, not an answer)
            years = {d[:4] for d in dates_in(text)} | set(re.findall(r"\b(\d{4})\b", text))
            return wanted in years
        return False
    return _present(text, wanted, kind)


def _contains(quote: str, wanted: str) -> bool:
    return re.search(rf"{_BEFORE}{re.escape(wanted)}{_AFTER}", squash(quote)) is not None


@dataclass
class SupportResult:
    judge: JudgeLabel
    supported: int = 0
    not_supported: int = 0
    cannot_judge: int = 0
    skipped: int = 0
    """Citations not sent to the judge: no document, no quote, or a quote not in the document."""
    answer_present_in_quote: int = 0
    """Judged citations whose quote contains the answer, as the judge reported it. A lexical
    signal beside the verdicts, not a count of supported citations."""
    rows: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        total = self.supported + self.not_supported + self.cannot_judge
        return {
            "judge": self.judge.to_json(),
            "citations_judged": total,
            "supported": self.supported,
            "not_supported": self.not_supported,
            "cannot_judge": self.cannot_judge,
            "answer_present_in_quote": self.answer_present_in_quote,
            "skipped_before_l2": self.skipped,
            "level": "L2 reported beside L0 and L1; it changes neither the level nor any outcome",
            "rows": self.rows,
        }


def check_support(
    report: Report,
    documents: Mapping[str, Entity],
    judge: SupportJudge,
    kind: AnswerKind,
) -> SupportResult:
    """Run ``judge`` on every citation of ``report`` that reached L1."""
    result = SupportResult(judge.label)
    for claim in report.claims:
        for citation in claim.citations:
            doc = documents.get(citation.doc_id)
            if doc is None or not citation.quote.strip():
                result.skipped += 1
                continue
            text = str(doc["text"])
            if squash(citation.quote) not in squash(text):
                result.skipped += 1
                continue
            try:
                got = judge.judge(claim.text, citation.quote, text, report.answer, kind)
                if not isinstance(got, Judgement) or not isinstance(got.verdict, SupportVerdict):
                    raise TypeError(f"the judge returned {type(got).__name__}, not a Judgement")
            except Exception as error:  # a judge that fails has not judged: never "supported"
                got = Judgement(
                    SupportVerdict.CANNOT_JUDGE,
                    f"the judge failed: {type(error).__name__}: {str(error)[:200]}",
                )
            if got.verdict is SupportVerdict.SUPPORTED:
                result.supported += 1
            elif got.verdict is SupportVerdict.NOT_SUPPORTED:
                result.not_supported += 1
            else:
                result.cannot_judge += 1
            if got.answer_present_in_quote:
                result.answer_present_in_quote += 1
            result.rows.append(
                {
                    "doc_id": citation.doc_id,
                    "verdict": got.verdict.value,
                    "basis": got.basis,
                    "answer_present_in_quote": got.answer_present_in_quote,
                }
            )
    return result
