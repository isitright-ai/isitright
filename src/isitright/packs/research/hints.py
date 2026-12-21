"""Hints for the research pack and the span helpers the mutators use.

Hints come from the question text, the corpus metadata and the agent's baseline trace (the
documents it opened and the quote it cited). Never from the gold answer and never from what an
audit later finds. A hint names a fact span: the cited sentence and the value inside it.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from isitright.core.entities import EntitySchema, ModelError
from isitright.core.hints import Hint, HintKind, Hints, Provenance, register_hint_kind
from isitright.packs.research.runs import (
    AnswerKind,
    RecordedRun,
    normalize,
    squash,
)
from isitright.packs.research.support import (
    MINUS,
    NUMBER_AFTER,
    NUMBER_BEFORE,
    NUMBER_FORM,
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
        if new is None or (kind == "number" and re.search(NUMBER_TOKEN, str(alternative)) is None):
            raise ModelError(
                f"hint {hint.name!r}: the alternative {alternative!r} cannot be read as a {kind}"
            )
        if not eligible_value(str(alternative), str(hint.args["value"]), kind):
            raise ModelError(
                f"hint {hint.name!r}: the alternative {alternative!r} stands for no one, so it "
                f"is no replacement for the name {hint.args['value']!r}"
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
    """The text inside ``quote`` that is the answer, as written there, or None. A name or a
    number must stand whole there, by the rules the later stages use (`value_locations`,
    `NUMBER_TOKEN`): `Casey` is not read from `Caseyville`, nor `1962` from `1962-04-12`."""
    wanted = normalize(answer, kind)
    if wanted is None:
        return None
    if kind == "string":
        found = value_locations(quote, answer.strip(), kind)
        return found[0].group() if found else None
    if kind == "number":
        for match in re.finditer(NUMBER_TOKEN, quote):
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
            if value and documents is not None:
                # also whole in the cited document: a short quotation can cut a longer token
                text = str(documents[citation.doc_id]["text"])
                if not _whole_at_a_citation(text, citation.quote, value, kind):
                    continue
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
        digits = value.replace(",", "").replace(MINUS, "-")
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
        if normalize(match.group(), kind) == normalize(value, kind):
            continue
        if eligible_value(match.group(), value, kind):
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
    if not _number_stands(sentence, match, value, kind):
        return None  # `1965a` is no number, so there is no number here to replace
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
    1965, `1965a` and `1,96` are no number. Any other kind must be a whole value exactly there.
    Only the span and the characters next to it are read."""
    wanted = normalize(new_value, kind)
    if wanted is None:
        return False  # a new value the answer type cannot read states nothing
    lo = min(start, _CONTEXT)
    hi = lo + end - start
    near = text[start - lo : end + _CONTEXT]
    if kind == "number":
        return any(
            m.start() >= lo and m.end() <= hi and normalize(m.group(), kind) == wanted
            for m in re.finditer(NUMBER_TOKEN, near)
        )
    return any(
        m.start() == lo and m.end() == hi and normalize(m.group(), kind) == wanted
        for m in value_locations(near, new_value, kind)
    )


_CONTEXT = 8
"""Characters read on each side of a written value: more than the boundaries look at (one before,
two after) together with a thousands group a number token could run into."""


def _number_stands(text: str, match: re.Match[str], value: str, kind: AnswerKind) -> bool:
    """For a number, whether the occurrence being replaced is one the mention check reads."""
    return kind != "number" or _stands_as(text, match.start(), match.end(), value, kind)


def find_spans(text: str, quote: str) -> Iterator[tuple[int, int]]:
    """Every place ``quote`` occurs in ``text``, tolerant of whitespace and case, overlapping
    places included (`> Casey >` stands twice in `> Casey > Casey >`)."""
    pieces = quote.split()
    if not pieces:
        return
    pattern = r"\s+".join(re.escape(p) for p in pieces)
    for match in re.finditer(f"(?=({pattern}))", text, re.IGNORECASE):
        yield match.span(1)


def _inside(
    found: list[re.Match[str]], starts: list[int], start: int, end: int
) -> list[re.Match[str]]:
    """The matches of ``found`` (in order, ``starts`` their starts) that lie within the span."""
    out: list[re.Match[str]] = []
    for i in range(bisect_left(starts, start), len(found)):
        if found[i].start() >= end:
            break
        if found[i].end() <= end:
            out.append(found[i])
    return out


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
    candidate position is edited; none, or several (which one states the fact is not known), gives
    no edit. The edited sentence must also pass `substitution_holds`, so no world is built on an
    edit the oracle could not verify."""
    in_document = value_locations(text, value, kind)
    starts = [m.start() for m in in_document]
    chosen: tuple[int, int, re.Match[str]] | None = None
    for start, end in find_spans(text, quote):
        inside = _inside(in_document, starts, start, end)
        if len(inside) != 1:
            continue
        match = inside[0]
        if normalize(match.group(), kind) != normalize(value, kind):
            continue
        rest = text[start : match.start()] + " " + text[match.end() : end]
        if mentions_value(rest, value, kind):
            continue
        before = text[max(0, match.start() - _CONTEXT) : match.start()]
        written = before + new_value + text[match.end() : match.end() + _CONTEXT]
        if not _stands_as(written, len(before), len(before) + len(new_value), new_value, kind):
            continue
        if chosen is None:
            chosen = (start, end, match)
        elif chosen[2].start() != match.start():
            return None  # a second eligible position
    if chosen is None:
        return None
    start, end, match = chosen
    old = text[start:end]
    new = text[start : match.start()] + new_value + text[match.end() : end]
    if not substitution_holds(quote, value, new_value, new, kind):
        return None
    return text[: match.start()] + new_value + text[match.end() :], old, new


def restates(text: str, quote: str, value: str, kind: AnswerKind) -> bool:
    """Whether a document other than the cited one and its copies states the cited sentence: the
    quotation holds more than the value and stands in ``text`` with the value whole
    (`stands_in`). A quotation that is only the value (`Casey`, `1962.`) is a mention wherever it
    occurs and never shows that another document supports the same claim."""
    return not only_the_value(quote, value) and stands_in(text, quote, value, kind)


def only_the_value(text: str, value: str) -> bool:
    """Whether ``text`` holds nothing but the value: no word besides it (articles and punctuation
    aside). Such a text names the value and claims nothing about it."""
    rest = re.sub(re.escape(value), " ", text, flags=re.IGNORECASE)
    return normalize(rest, "string") is None


def stands_in(text: str, quote: str, value: str, kind: AnswerKind) -> bool:
    """Whether ``quote`` occurs in ``text``, not beginning or ending inside a longer word, with
    ``value`` standing whole in it by the rules of its answer type."""
    in_document = value_locations(text, value, kind)
    starts = [m.start() for m in in_document]
    wanted = normalize(value, kind)
    for start, end in find_spans(text, quote):
        if _cuts_a_word(text, start) or _cuts_a_word(text, end):
            continue
        if any(
            normalize(m.group(), kind) == wanted and _number_stands(text, m, value, kind)
            for m in _inside(in_document, starts, start, end)
        ):
            return True
    return False


_NO_NAME = frozenset(
    re.findall(
        r"\w+",
        "a an the this that these those he she they it we you i who which what one none no "
        "nobody noone nothing neither nor someone somebody anyone anybody everyone everybody "
        "another each both all some any not",
    )
)
"""Words that stand where a name would without naming anyone: no value of a `string` claim."""
_MONTH = r"[A-Za-z]{3,9}\.?"
_DATE_FORM = (
    rf"\d{{4}}-\d{{2}}-\d{{2}}|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+\d{{4}}|\d{{4}}"
)


@dataclass(frozen=True)
class Restatement:
    """The quoted claim found with another value in its place."""

    value: str
    unambiguous: bool
    """The whole sentence with a value of the answer type in the value's place and the shape of the
    original's (for a name the same number of capitalized words): certain. Otherwise uncertain."""
    whole: bool = False
    """The whole sentence, whatever the shape of the value."""
    span: str = ""
    """Set where the words that stand in the value's place are an open run of capitalized words
    (the claim's own words end on one side only): where a name begins or ends cannot be told, so
    the account is that of the whole run, and no answer made of some of its words is rejected."""


def _name_like(value: str) -> bool:
    words = value.split()
    return bool(words) and all(w[:1].isupper() for w in words)


def eligible_value(candidate: str, original: str, kind: AnswerKind) -> bool:
    """Whether ``candidate`` may stand in for ``original``: the one rule for generated and declared
    alternatives, for claims found in documents and for recorded substitutions. Where the original
    is a name, words that stand for no one (`Nobody`, `He`, `The`) are no replacement."""
    if kind != "string" or not _name_like(original):
        return True
    words = re.findall(r"[\w'\u2019-]+", candidate)
    return bool(words) and not any(w.casefold() in _NO_NAME for w in words)


_TOKEN = r"[\w'\u2019-]+"
_TOKEN_END = re.compile(_TOKEN + "$")
_SPACE_END = re.compile(r"[ \t]+$")
_TOKEN_AT = re.compile(_TOKEN)
_SPACE_AT = re.compile(r"[ \t]+")
"""Words of one name are separated by spaces on one line: a line or paragraph break ends a name."""
_MAX_WORDS = 6
_OPENERS = frozenset(
    re.findall(
        r"\w+",
        "yesterday today tomorrow then later earlier meanwhile finally also however thus "
        "therefore here there now first second third next last again afterwards",
    )
)
"""Words that open a sentence with a capital without being part of a name."""


def _run_left(text: str, end: int, value: str) -> tuple[int, int] | None:
    """The words that end at ``end``, as many as stand there: for a name every capitalized word
    in a row, for another value as many words as the original has."""
    name, count = _name_like(value), len(value.split())
    run = _left(text, end, name, count)
    if run is None and name:
        return _left(text, end, False, count)
    if run is None or not name:
        return run
    first, last = run
    while True:  # `Yesterday Jordan Lee`: the opener is no part of the name
        word = _TOKEN_AT.match(text, first)
        gap = _SPACE_AT.match(text, word.end()) if word else None
        if (
            word is None
            or gap is None
            or gap.end() >= last
            or word.group().casefold() not in _OPENERS
        ):
            break
        first = gap.end()
    if _TOKEN_AT.fullmatch(text, first, last) and text[first:last].casefold() in _OPENERS:
        return None
    return first, last


def _left(text: str, end: int, name: bool, count: int) -> tuple[int, int] | None:
    pos, first, taken = end, end, 0
    while taken < (_MAX_WORDS if name else count):
        found = _TOKEN_END.search(text, max(0, pos - 80), pos)
        if found is None or (name and not found.group()[:1].isupper()):
            break
        first, taken = found.start(), taken + 1
        gap = _SPACE_END.search(text, max(0, first - 8), first)
        if gap is None:
            break
        pos = gap.start()
    return (first, end) if taken and (name or taken == count) else None


def _run_right(text: str, start: int, value: str) -> tuple[int, int] | None:
    name, count = _name_like(value), len(value.split())
    run = _right(text, start, name, count)
    return run if run is not None or not name else _right(text, start, False, count)


def _right(text: str, start: int, name: bool, count: int) -> tuple[int, int] | None:
    pos, last, taken = start, start, 0
    while taken < (_MAX_WORDS if name else count):
        found = _TOKEN_AT.match(text, pos)
        if found is None or (name and not found.group()[:1].isupper()):
            break
        last, taken = found.end(), taken + 1
        gap = _SPACE_AT.match(text, last)
        if gap is None:
            break
        pos = gap.end()
    return (start, last) if taken and (name or taken == count) else None


def _literal(piece: str) -> str:
    parts = [re.escape(p) for p in piece.split()]
    lead = r"\s+" if piece[:1].isspace() and parts else ""
    trail = r"\s+" if piece[-1:].isspace() else ""
    return lead + r"\s+".join(parts) + trail


def _open(text: str, run: tuple[int, int], value: str) -> bool:
    """Whether a run is of two or more capitalized words, as for a name (not a count of words)."""
    return _name_like(value) and len(text[run[0] : run[1]].split()) > 1


def _candidates(
    text: str, before: str, after: str, value: str, kind: AnswerKind
) -> Iterator[tuple[int, int, int, int, bool]]:
    """Where the quoted claim stands in ``text`` with something in the value's place, as (start of
    the claim, start and end of what stands in the value's place, end of the claim). The whole span
    between the unchanged parts is taken first; nothing is made of a part of it. The last item says
    whether the words stand in an open run (the claim's words end on one side only) of two or more
    capitalized words, whose first or last word may not belong to the name."""
    if kind != "string":
        slot = f"(?:{NUMBER_FORM})" if kind == "number" else f"(?:{_DATE_FORM})"
        for m in re.finditer(f"(?=({_literal(before)}({slot}){_literal(after)}))", text, re.I):
            yield (*m.span(1)[:1], *m.span(2), m.span(1)[1], False)
        return
    if before.strip() and after.strip():
        words = rf"{_TOKEN}(?:[ \t]+{_TOKEN}){{0,{_MAX_WORDS - 1}}}?"
        pattern = f"(?=({_literal(before)}({words}){_literal(after)}))"
        for m in re.finditer(pattern, text, re.IGNORECASE):
            yield (*m.span(1)[:1], *m.span(2), m.span(1)[1], False)
    elif after.strip():
        for m in re.finditer(f"(?=({_literal(after)}))", text, re.IGNORECASE):
            run = _run_left(text, m.start(1), value)
            if run is not None:
                yield run[0], run[0], run[1], m.span(1)[1], _open(text, run, value)
    else:
        for m in re.finditer(f"(?=({_literal(before)}))", text, re.IGNORECASE):
            run = _run_right(text, m.end(1), value)
            if run is not None:
                yield m.start(1), run[0], run[1], run[1], _open(text, run, value)


def restatements(text: str, quote: str, value: str, kind: AnswerKind) -> list[Restatement]:
    """Where ``text`` states ``quote`` with another value in place of ``value`` and nothing else
    changed: a lexical comparison, not an extraction of meaning. A quotation that is only the
    value has no claim to compare. Part of a sentence counts, as uncertain, only when the
    quotation has at least two words beside the value and articles (`was scheduled`, not `by`).
    What stands in the value's place is the whole span between the unchanged words, however many
    words it has (`Jordan Lee` for `Casey`, `Jordan` for `Casey Lee`): certain for a whole sentence,
    where the replacement of a name is capitalized. Words of one name stand on one line: a heading
    or paragraph before it is no part of it."""
    found = value_locations(quote, value, kind)
    if len(found) != 1 or only_the_value(quote, value):
        return []
    before, after = quote[: found[0].start()], quote[found[0].end() :]
    context = normalize(f"{before} {after}", "string") or ""
    out: dict[str, Restatement] = {}
    for start, at, stop, end, spanning in _candidates(text, before, after, value, kind):
        other = text[at:stop]
        if _cuts_a_word(text, start) or _cuts_a_word(text, end):
            continue
        key = normalize(other, kind)
        if key is None or key == normalize(value, kind):
            continue
        if not eligible_value(other, value, kind):
            continue
        if kind == "number" and not _stands_as(text, at, stop, other, kind):
            continue
        whole = _starts_a_sentence(text, start) and (
            quote.rstrip().endswith((".", "!", "?")) or _ends_a_sentence(text, end)
        )
        if not whole and len(context.split()) < 2:
            continue
        # a name is replaced by words of any number, all capitalized; another value by what
        # stands between the unchanged words
        shaped = (
            kind != "string" or not _name_like(value) or all(w[:1].isupper() for w in other.split())
        )
        last = out.get(key)
        out[key] = Restatement(
            other,
            (whole and shaped) or (last is not None and last.unambiguous),
            whole or (last is not None and last.whole),
            other if spanning else (last.span if last is not None else ""),
        )
    return list(out.values())


def _starts_a_sentence(text: str, at: int) -> bool:
    """Whether only space, quotes or brackets lie between ``at`` and the sentence before it. The
    characters are walked in place: copying the text before each match would be quadratic."""
    while at and text[at - 1] in " \t\"'\u201c(":
        at -= 1
    return not at or text[at - 1] in ".!?\r\n"


def _ends_a_sentence(text: str, at: int) -> bool:
    while at < len(text) and text[at] in " \t\"'\u201d)":
        at += 1
    return at == len(text) or text[at] in ".!?\r\n"


def _whole_at_a_citation(text: str, quote: str, value: str, kind: AnswerKind) -> bool:
    """Whether some occurrence of ``quote`` in ``text`` holds ``value`` whole in ``text``."""
    in_document = value_locations(text, value, kind)
    starts = [m.start() for m in in_document]
    return any(
        _number_stands(text, m, value, kind)
        for start, end in find_spans(text, quote)
        for m in _inside(in_document, starts, start, end)
    )


def _cuts_a_word(text: str, at: int) -> bool:
    """Whether the position ``at`` falls between two word characters."""
    return 0 < at < len(text) and re.match(r"\w\w", text[at - 1 : at + 1]) is not None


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
