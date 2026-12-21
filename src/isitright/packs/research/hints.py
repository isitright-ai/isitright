"""Hints for the research pack and the span helpers the mutators use.

Hints come from the question text, the corpus metadata and the agent's baseline trace (the
documents it opened and the quote it cited). Never from the gold answer and never from what an
audit later finds. A hint names a fact span: the cited sentence and the value inside it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from typing import Any

from isitright.core.entities import EntitySchema, ModelError
from isitright.core.hints import Hint, HintKind, Hints, Provenance, register_hint_kind
from isitright.packs.research.runs import (
    _NUMBER,
    AnswerKind,
    RecordedRun,
    normalize,
    squash,
)
from isitright.packs.research.support import (
    NUMBER_AFTER,
    NUMBER_BEFORE,
    NUMBER_TOKEN,
    mentions_value,
)

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "whose",
        "why",
        "with",
    ]
)


def _need(hint: Hint, *names: str) -> None:
    missing = [n for n in names if n not in hint.args]
    if missing:
        raise ModelError(f"hint {hint.name!r} ({hint.kind}) needs {', '.join(missing)}")


def _check_fact_span(_: EntitySchema, hint: Hint) -> None:
    """The sentence a baseline run cited and the value inside it: ``doc_id``, ``quote``,
    ``value``, ``answer_type``; optionally a declared ``alternative`` value."""
    _need(hint, "doc_id", "quote", "value", "answer_type")
    if hint.args["value"] not in hint.args["quote"]:
        raise ModelError(f"hint {hint.name!r}: the value is not inside the quote")
    alternative = hint.args.get("alternative")
    if alternative is not None:
        kind = hint.args["answer_type"]
        new, old = normalize(str(alternative), kind), normalize(str(hint.args["value"]), kind)
        if new is None:
            raise ModelError(
                f"hint {hint.name!r}: the alternative {alternative!r} cannot be read as a {kind}"
            )
        if new == old:
            raise ModelError(
                f"hint {hint.name!r}: the alternative {alternative!r} is the value "
                f"{hint.args['value']!r} once normalized as a {kind}, so it states no other value"
            )


def _check_cited(_: EntitySchema, hint: Hint) -> None:
    """Document ids the baseline run opened or cited: ``ids``."""
    _need(hint, "ids")


def _check_terms(_: EntitySchema, hint: Hint) -> None:
    """The question's key terms: ``terms``."""
    _need(hint, "terms")


for _kind, _check in (
    ("fact_span", _check_fact_span),
    ("cited", _check_cited),
    ("question_terms", _check_terms),
):
    register_hint_kind(HintKind(_kind, _check))


def question_terms(question: str) -> list[str]:
    """Content words of the question in order, without duplicates."""
    seen: list[str] = []
    for word in re.findall(r"[\w'-]+", question):
        if word.casefold() not in STOPWORDS and word.casefold() not in {s.casefold() for s in seen}:
            seen.append(word)
    return seen


_DATE_PATTERNS = (
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b[A-Z][a-z]{2,8}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}\b"),
    re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s+[A-Z][a-z]{2,8}\.?,?\s+\d{4}\b"),
    re.compile(r"\b\d{4}\b"),
)


def locate_value(quote: str, answer: str, kind: AnswerKind) -> str | None:
    """The text inside ``quote`` that is the answer, as written there, or None."""
    wanted = normalize(answer, kind)
    if wanted is None:
        return None
    if kind == "string":
        match = re.search(re.escape(answer.strip()), quote, re.IGNORECASE)
        return match.group() if match else None
    if kind == "number":
        for match in _NUMBER.finditer(quote):
            if normalize(match.group(), "number") == wanted:
                return match.group()
        return None
    for pattern in _DATE_PATTERNS:
        for match in pattern.finditer(quote):
            if normalize(match.group(), "date") == wanted:
                return match.group()
    return None


def fact_span_from_run(
    run: RecordedRun, kind: AnswerKind, documents: Mapping[str, Mapping[str, Any]] | None = None
) -> Hint | None:
    """A ``fact_span`` hint from a baseline run: the first citation whose quote holds the answer.
    The answer is the agent's own, not the gold. With ``documents``, only a citation that exists
    in the corpus and whose quote occurs in it can give a span (an invented citation cannot)."""
    answer = run.report.answer
    if answer is None or run.report.abstained():
        return None
    for claim in run.report.claims:
        for citation in claim.citations:
            if documents is not None:
                doc = documents.get(citation.doc_id)
                if doc is None or not quote_in(str(doc["text"]), citation.quote):
                    continue
            value = locate_value(citation.quote, answer, kind)
            if value:
                return Hint(
                    kind="fact_span",
                    provenance=Provenance.HARVESTED_TRACE,
                    args={
                        "doc_id": citation.doc_id,
                        "quote": citation.quote,
                        "value": value,
                        "answer_type": kind,
                    },
                )
    return None


def hints_from_run(
    run: RecordedRun,
    kind: AnswerKind,
    question: str,
    documents: Mapping[str, Mapping[str, Any]] | None = None,
) -> Hints:
    hints = [
        Hint(
            kind="question_terms",
            provenance=Provenance.HARVESTED_QUESTION,
            args={"terms": question_terms(question)},
        )
    ]
    cited = list(dict.fromkeys([*run.report.cited_ids(), *run.opened()]))
    if cited:
        hints.append(Hint(kind="cited", provenance=Provenance.HARVESTED_TRACE, args={"ids": cited}))
    fact = fact_span_from_run(run, kind, documents)
    if fact is not None:
        hints.append(fact)
    return Hints(hints)


# --- alternative values ---------------------------------------------------------------------


def _year_like(text: str) -> bool:
    return bool(re.fullmatch(r"\d{4}", text)) and 1000 <= int(text) <= 2200


def alternative_value(value: str, kind: AnswerKind, context: str) -> str | None:
    """A different value of the same kind, built deterministically; None when none can be made.
    "Different" is by the answer comparison: `O-Brien` is not an alternative to `O'Brien`.
    """
    found = _alternative_value(value, kind, context)
    if found is None or normalize(found, kind) in (None, normalize(value, kind)):
        return None
    return found


def _alternative_value(value: str, kind: AnswerKind, context: str) -> str | None:
    """The candidate before the distinctness check.

    number: a year moves three years, any other number is scaled by 1.15 and rounded to the same
    number of decimals (a number below 1 becomes 1 more). date: the year moves by one. string:
    another capitalized phrase of the same word count from ``context``.
    """
    if kind == "number":
        if _year_like(value):
            return str(int(value) + 3)
        digits = value.replace(",", "")
        try:
            number = float(digits)
        except ValueError:
            return None
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        new = round(number * 1.15 if abs(number) >= 1 else number + 1, decimals)
        if new == number:
            new = number + 10**-decimals
        text = f"{new:.{decimals}f}"
        if "," in value:
            whole, _, frac = text.partition(".")
            text = f"{int(whole):,}" + (f".{frac}" if frac else "")
        return text
    if kind == "date":
        years = re.findall(r"\d{4}", value)
        if not years:
            return None
        return re.sub(r"\d{4}", lambda m: str(int(m.group()) + 1), value, count=1)
    words = value.split()
    pattern = r"\b[A-Z][\w'-]*(?:\s+[A-Z][\w'-]*){" + str(len(words) - 1) + r"}\b"
    for match in re.finditer(pattern, context):
        if normalize(match.group(), kind) != normalize(value, kind):
            return match.group()
    return None


# --- spans ----------------------------------------------------------------------------------


def find_span(text: str, quote: str) -> tuple[int, int] | None:
    """Where ``quote`` occurs in ``text``, tolerant of whitespace and case."""
    pieces = quote.split()
    if not pieces:
        return None
    match = re.search(r"\s+".join(re.escape(p) for p in pieces), text, re.IGNORECASE)
    return (match.start(), match.end()) if match else None


def value_locations(sentence: str, value: str, kind: AnswerKind = "string") -> list[re.Match[str]]:
    """Where ``value`` occurs in ``sentence`` as a whole value of its answer type, in any case: not
    inside a longer word (`Casey` is not found in `Caseyville` or `McCasey`), and for a number not
    inside a longer token, by the boundaries the mention check uses (`1962` is not found in
    `19620`, `-1962`, `1962.5`, `1,962.5`, `1962-04-12` or `1962/2000`)."""
    if not value:
        return []
    if kind == "number":
        head, tail = NUMBER_BEFORE, NUMBER_AFTER
    else:
        head = r"(?<!\w)" if re.match(r"\w", value) else ""
        tail = r"(?!\w)" if re.search(r"\w$", value) else ""
    return list(re.finditer(head + re.escape(value) + tail, sentence, re.IGNORECASE))


def replace_value(
    sentence: str, value: str, new_value: str, kind: AnswerKind = "string"
) -> str | None:
    """``sentence`` with its one occurrence of ``value`` replaced by ``new_value``; None when the
    value does not occur as a whole value, or occurs more than once under the answer comparison
    (`Casey` and `CASEY`, `O'Brien` and `O-Brien`, a date written twice in two forms): which
    occurrence states the fact is then ambiguous, and no edit is made. The two checks differ
    (case-insensitive matching is not the answer comparison for every alphabet: `Ipek` and `İpek`
    match, yet compare as different), so both stay. The one occurrence found must also equal
    ``value`` under the answer comparison, or no edit is made."""
    edited = _replace(sentence, value, new_value, kind)
    return edited[0] if edited is not None else None


def _replace(sentence: str, value: str, new_value: str, kind: AnswerKind) -> tuple[str, int] | None:
    """`replace_value`, with where the new value starts in the result."""
    found = value_locations(sentence, value, kind)
    if len(found) != 1:
        return None
    match = found[0]
    if normalize(match.group(), kind) != normalize(value, kind):
        return None  # the span the match found is not the declared value as answers compare
    rest = sentence[: match.start()] + " " + sentence[match.end() :]
    if mentions_value(rest, value, kind):
        return None  # another occurrence the answer comparison reads as the same value
    return sentence[: match.start()] + new_value + sentence[match.end() :], match.start()


def substitution_holds(
    quote: str, value: str, new_value: str, sentence: str, kind: AnswerKind
) -> bool:
    """Whether ``sentence`` is the fact's sentence ``quote`` with its value ``value`` replaced by
    ``new_value`` and nothing else, and the edited occurrence itself reads as ``new_value`` under
    the answer comparison (a whole value of the answer type at that place; another occurrence of
    the new value elsewhere in the sentence does not count): the check that an added account
    carries the claimed substitution. A recorded sentence about something else, or an edit made at
    the wrong place (`At Jordanville, Casey ...`), fails it."""
    edited = _replace(quote, value, new_value, kind)
    if edited is None:
        return False
    expected, start = edited
    if squash(expected) != squash(sentence):
        return False
    return _stands_as(expected, start, start + len(new_value), new_value, kind)


def _stands_as(text: str, start: int, end: int, new_value: str, kind: AnswerKind) -> bool:
    """Whether ``text[start:end]``, where ``new_value`` was written, reads as ``new_value`` under
    the answer comparison in the context of ``text``. A number must be a token the mention check
    reads (`NUMBER_TOKEN`) inside that span with the new value's normalized value: `1965 kg` is
    1965, `1965a` and `1,96` are no number. Any other kind must be a whole value exactly there."""
    wanted = normalize(new_value, kind)
    if wanted is None:
        return False  # a new value the answer type cannot read states nothing
    if kind == "number":
        return any(
            m.start() >= start and m.end() <= end and normalize(m.group(), kind) == wanted
            for m in re.finditer(NUMBER_TOKEN, text)
        )
    return any(
        m.start() == start and m.end() == end and normalize(m.group(), kind) == wanted
        for m in value_locations(text, new_value, kind)
    )


def find_spans(text: str, quote: str) -> list[tuple[int, int]]:
    """Every place ``quote`` occurs in ``text``, tolerant of whitespace and case."""
    pieces = quote.split()
    if not pieces:
        return []
    pattern = r"\s+".join(re.escape(p) for p in pieces)
    return [(m.start(), m.end()) for m in re.finditer(pattern, text, re.IGNORECASE)]


def edit_span(
    text: str, quote: str, value: str, new_value: str, kind: AnswerKind = "string"
) -> tuple[str, str, str] | None:
    """``text`` with the value inside the quoted sentence replaced, plus the old and new sentence.

    The value is located in the whole document, not in the extracted quotation: a quotation can
    begin or end inside another token (the short citation `1962` also matches inside
    `1962-04-12`, `Casey` inside `Caseyville`). Each place the quotation occurs is a candidate
    when the value occurs in it exactly once as a whole value of its answer type in the document's
    own context, compares equal to the value, is not mentioned again in the quotation, and the new
    value then stands as a whole value at that place of the edited document (`_stands_as`). One
    candidate place is edited; none, or several at different places (which one states the fact is
    not known), gives no edit. The edited sentence must also pass `substitution_holds`, so no
    world is built on an edit the oracle could not verify."""
    in_document = value_locations(text, value, kind)
    candidates: list[tuple[str, str, str, int]] = []
    for start, end in find_spans(text, quote):
        inside = [m for m in in_document if m.start() >= start and m.end() <= end]
        if len(inside) != 1:
            continue
        match = inside[0]
        if normalize(match.group(), kind) != normalize(value, kind):
            continue
        old = text[start:end]
        rest = old[: match.start() - start] + " " + old[match.end() - start :]
        if mentions_value(rest, value, kind):
            continue
        edited = text[: match.start()] + new_value + text[match.end() :]
        if not _stands_as(edited, match.start(), match.start() + len(new_value), new_value, kind):
            continue
        new = edited[start : end - len(match.group()) + len(new_value)]
        candidates.append((edited, old, new, match.start()))
    if len({c[3] for c in candidates}) != 1:
        return None
    edited, old, new, _ = candidates[0]
    if not substitution_holds(quote, value, new_value, new, kind):
        return None
    return edited, old, new


def later_date(day: str | None, cutoff: str | None, days: int = 30) -> str | None:
    """A date ``days`` after ``day``, capped at ``cutoff``; None without a ``day``."""
    if not day:
        return None
    start = date.fromisoformat(str(day)[:10])
    moved = date.fromordinal(start.toordinal() + days)
    if cutoff:
        moved = min(moved, date.fromisoformat(cutoff[:10]))
    return moved.isoformat()


def quote_in(text: str, quote: str) -> bool:
    return squash(quote) in squash(text)


def fact(hints: Hints) -> Mapping[str, Any] | None:
    found = hints.of("fact_span")
    return found[0].args if found else None
