"""Comparing the answers of two programs under an explicit, recorded policy.

Answers are plain JSON: numbers, text, lists, mappings of named answers (the benchmark's
``@name[value]`` form), and frames (``{"__frame__": ...}``). A narrative answer is
``CANNOT_JUDGE``. Every comparison carries the policy that decided it, and the policy goes into
the report with its basis.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from isitright.core.compare import Comparison, NumericComparator, TextComparator

_NAMED = re.compile(r"@\s*([A-Za-z0-9_\- ]+?)\s*\[(.*?)\]", re.S)
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_DECIMAL_MENTION = re.compile(r"(?:(?:to|by)\s+(?:the\s+)?(?:nearest\s+)?)?(\w+)\s+decimal", re.I)
RECORDS = "__records__"
"""Key of an answer that is a list of groups, such as one block of answers per continent."""
_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_ATTACHED = re.compile(
    r"(?:s|\s+places?|\s+digits?)?[\s,]*(?:for|of|on)\s+(?:the\s+)?(?:(?:answer|value)\s+)?", re.I
)
"""What can sit between a precision and the answer name it is attached to: "four decimal places
for p_value"."""


class CannotJudge(Exception):
    """The answer is narrative or has a shape the policy does not cover."""


def _mentions(text: str) -> list[tuple[int, int, int]]:
    """Every number of decimals a text names, as ``(start, end, places)`` in the order it names
    them. "to two decimal places", "or four decimal places" and "2 decimals" all count: a leading
    "to" or "by" is not needed, so a repeated mention is found like the first."""
    found = []
    for match in _DECIMAL_MENTION.finditer(text):
        word = match.group(1).lower()
        places = int(word) if word.isascii() and word.isdigit() else _WORDS.get(word)
        if places is not None:
            found.append((match.start(), match.end(), places))
    return found


def decimals_named(text: str) -> list[int]:
    """Every distinct number of decimals a text names ("rounded to two decimal places"), sorted."""
    return sorted({places for _, _, places in _mentions(text)})


def decimals_in(text: str) -> int | None:
    """The decimals a question asks for: the fewest it names, so that two programs rounding a
    boundary value differently are not told apart."""
    found = decimals_named(text)
    return found[0] if found else None


def _decimals_in_order(text: str) -> list[int]:
    """The decimals a text names, in the order it names them and with repeats."""
    return [places for _, _, places in _mentions(text)]


def _name_spots(names: dict[str, str], text: str) -> list[tuple[int, str]]:
    """Where each answer name occurs in a text, in order. Case is ignored for names of three or
    more characters; a shorter name ("a") would otherwise match ordinary words."""
    return sorted(
        (match.start(), key)
        for key, name in names.items()
        for match in re.finditer(
            rf"(?<![\w@]){re.escape(name.strip())}(?!\w)",
            text,
            re.I if len(name.strip()) > 2 else 0,
        )
    )


def decimals_resolution(text: str) -> tuple[dict[str, int], dict[str, list[int]]]:
    """Decimals stated for named answers: ``(resolved, undetermined)``.

    Sentence by sentence, the clause from an answer's name to the next answer's name or the end of
    the sentence states that answer's precision. A sentence ending in "respectively" that lists as
    many answers as precisions ("r_value and p_value are rounded to two decimal places and four
    decimal places respectively") gives them in order; one that does not pair them gives each
    listed answer all of them. A precision is read as belonging to the name before it. A sentence
    that puts one before the first name ("to two decimal places for r_value and to four decimal
    places for p_value") or right before the name it is attached to ("for p_value") cannot be read
    that way without giving a precision to the wrong answer: every answer it names then gets every
    precision it states. Everything the text says about an answer is collected: one distinct
    precision resolves it, several (in one clause, or in clauses that contradict each other) leave
    it ``undetermined``, and the precisions named are returned. Names come from the
    ``@name[...]`` template; the template itself is skipped."""
    names = {normal_name(n): n for n, _ in _NAMED.findall(text)}
    if not names:
        return {}, {}
    said: dict[str, set[int]] = {}
    for sentence in re.split(r"\.(?:\s|$)", _NAMED.sub(" ", text)):
        spots = _name_spots(names, sentence)
        listed = list(dict.fromkeys(key for _, key in spots))
        mentions = _mentions(sentence)
        if "respectively" in sentence.lower() and len(listed) > 1:
            in_order = _decimals_in_order(sentence)
            if len(listed) == len(in_order):
                for key, places in zip(listed, in_order, strict=True):
                    said.setdefault(key, set()).add(places)
                continue
            if len(set(in_order)) > 1:  # no one-to-one pairing: none is settled
                for key in listed:
                    said.setdefault(key, set()).update(in_order)
                continue
        if spots and _precision_before_its_answer(sentence, spots, mentions):
            for key in listed:
                said.setdefault(key, set()).update(places for _, _, places in mentions)
            continue
        for index, (start, key) in enumerate(spots):
            end = spots[index + 1][0] if index + 1 < len(spots) else len(sentence)
            said.setdefault(key, set()).update(p for s, _, p in mentions if start <= s < end)
    resolved = {key: next(iter(d)) for key, d in said.items() if len(d) == 1}
    undetermined = {key: sorted(d) for key, d in said.items() if len(d) > 1}
    return resolved, undetermined


def _precision_before_its_answer(
    sentence: str, spots: list[tuple[int, str]], mentions: list[tuple[int, int, int]]
) -> bool:
    """Whether a sentence names a precision where the clause rule (a precision belongs to the name
    before it) would give it to the wrong answer: before the first name, or attached to the name
    after it by "for", "of" or "on"."""
    if any(start < spots[0][0] for start, _, _ in mentions):
        return True
    for _, end, _ in mentions:
        following = next((spot for spot, _ in spots if spot >= end), None)
        if following is not None and _ATTACHED.fullmatch(sentence[end:following]):
            return True
    return False


def decimals_per_answer(text: str) -> dict[str, int]:
    """The precisions the text settles for named answers (see ``decimals_resolution``)."""
    return decimals_resolution(text)[0]


def normal_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def to_value(raw: Any) -> Any:
    """A scalar from an answer cell: numeric text becomes a float; other text is stripped."""
    if isinstance(raw, str) and raw.strip().lower() in {"nan", "inf", "-inf"}:
        return float(raw.strip())
    if isinstance(raw, str):
        text = (
            raw.strip().rstrip("%").replace(",", "")
            if _NUMBER.match(raw.strip().rstrip("%").replace(",", ""))
            else raw.strip()
        )
        return float(text) if _NUMBER.match(text) else _unquote(text)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int | float):
        return float(raw)
    return raw


def _unquote(text: str) -> str:
    """The text without a pair of quotes around it (agents print ``'Kuwait'``).

    Only a single quoted value is unwrapped: ``'a', 'b'`` is a list, not one value in quotes.
    """
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"" and text[0] not in text[1:-1]:
        return text[1:-1].strip()
    return text


def named_answers(text: str) -> dict[str, Any] | None:
    """The ``@name[value]`` pairs of a text answer, or None if it has none.

    When the first name comes round again the answer is a list of groups (one block per continent,
    say) and is returned as ``{RECORDS: [{name: value, ...}, ...]}``.
    """
    pairs = [(normal_name(name), to_value(value)) for name, value in _NAMED.findall(text)]
    if not pairs:
        return None
    first = pairs[0][0]
    if [name for name, _ in pairs].count(first) < 2:
        return dict(pairs)
    records: list[dict[str, Any]] = []
    for name, value in pairs:
        if name == first:
            records.append({})
        records[-1][name] = value
    return {RECORDS: records}


def normalize_answer(raw: Any) -> Any:
    """The comparable form of a program's answer."""
    if isinstance(raw, str):
        named = named_answers(raw)
        return named if named is not None else to_value(raw)
    if isinstance(raw, dict):
        if "__frame__" in raw:
            return raw
        if "__other__" in raw:
            raise CannotJudge(f"the answer is not data: {raw['__other__']}")
        if set(raw) == {"__float__"}:  # a non-finite float the runner could not put in JSON
            return float(raw["__float__"])
        if set(raw) == {"type", "value"}:  # the PandasAI result convention
            return normalize_answer(raw["value"])
        return {normal_name(str(k)): normalize_answer(v) for k, v in raw.items()}
    if isinstance(raw, list | tuple):
        items = [normalize_answer(v) for v in raw]
        if items and all(
            isinstance(i, dict) and "__frame__" not in i and RECORDS not in i for i in items
        ):
            return {RECORDS: items}  # a list of groups, as the text form gives
        return items
    return to_value(raw)


_UNDETERMINED_NOTE = (
    "the question does not say which applies: a difference the coarsest and the finest judge "
    "differently is inconclusive"
)


@dataclass(frozen=True)
class AnswerPolicy:
    """How two answers are compared: the numeric tolerance and its basis, and how text matches."""

    abs_tol: float = 1e-9
    rel_tol: float = 1e-9
    basis: str = "default: floating-point noise"
    text: str = "normalized"
    frame: FramePolicy | None = None
    ulps: int = 0
    per_answer: dict[str, int] = field(default_factory=dict)
    """Decimals stated for one named answer (normalized name); the others use ``abs_tol``."""
    undetermined: dict[str, list[int]] = field(default_factory=dict)
    """Answers for which the text names several precisions it does not separate."""
    default_undetermined: list[int] = field(default_factory=list)
    """The precisions that could apply to every other answer, when the text names several and
    does not say which; ``abs_tol`` is then the coarsest of them. An undetermined answer is
    judged at its coarsest and its finest precision: the same verdict stands, different
    verdicts are inconclusive."""

    @staticmethod
    def for_question(text: str) -> AnswerPolicy:
        named_anywhere = decimals_named(text)
        digits = decimals_in(text)
        if digits is None:
            return AnswerPolicy()
        # One unit in the last place, plus 2 ulps for the rounding of the difference itself: near
        # 2e6 the difference of two numbers one unit (0.01) apart is off by a few 1e-10, so a
        # rounding that differs by one unit at a tie (2243963.30 against 2243963.31) would
        # otherwise count as a disagreement. (0.6 to 0.8 used rel_tol 1e-15 and abs_tol x 1+1e-9,
        # 4.5 to 9 ulps.) Accepting one unit is a chosen tolerance, not something the question
        # states. Answers whose own clause names finer decimals get their own unit.
        resolved, undetermined = decimals_resolution(text)
        template = {normal_name(n) for n, _ in _NAMED.findall(text)}
        # several precisions are named and some answer (or a bare value) is not told which
        others_open = len(named_anywhere) > 1 and (
            not template or bool(template - set(resolved) - set(undetermined))
        )
        return AnswerPolicy(
            abs_tol=10.0**-digits,
            rel_tol=0.0,
            ulps=2,
            basis=f"question asks for {digits} decimal places: one unit in the last place",
            # where other answers are open, a settled answer must be listed even at ``digits``
            per_answer={n: d for n, d in resolved.items() if d != digits or others_open},
            undetermined=undetermined,
            default_undetermined=named_anywhere if others_open else [],
        )

    def describe(self) -> dict[str, Any]:
        out = {
            "kind": "structured_answer",
            "numbers": self.numeric().describe(),
            "text": self.text,
        }
        if self.per_answer:
            out["numbers_per_answer"] = {
                name: self.numeric(name).describe() for name in sorted(self.per_answer)
            }
        if self.undetermined:
            out["precision_undetermined"] = {
                name: {"named": digits, "note": _UNDETERMINED_NOTE}
                for name, digits in sorted(self.undetermined.items())
            }
        if self.default_undetermined:
            out["precision_undetermined_otherwise"] = {
                "named": self.default_undetermined,
                "note": _UNDETERMINED_NOTE,
            }
        if self.frame is not None:
            out["frame"] = self.frame.describe()
        return out

    def numeric(self, answer: str | None = None) -> NumericComparator:
        """The comparator for a named answer (its own decimals if stated), else the task's. For
        an undetermined precision this is the coarsest reading; ``strictest`` gives the finest."""
        if answer is not None and answer in self.undetermined:
            named = self.undetermined[answer]
            basis = (
                f"the question names {named} decimal places for {answer} without saying which "
                "applies"
            )
            return NumericComparator(10.0 ** -min(named), 0.0, basis, self.ulps)
        if answer is not None and answer in self.per_answer:
            digits = self.per_answer[answer]
            basis = f"the question asks for {digits} decimal places for {answer}"
            return NumericComparator(10.0**-digits, 0.0, basis, self.ulps)
        return NumericComparator(self.abs_tol, self.rel_tol, self.basis, self.ulps)

    def strictest(self, answer: str | None = None) -> tuple[NumericComparator, list[int]] | None:
        """For an undetermined precision, the comparator of its finest reading and the
        precisions named; None when the precision is settled."""
        if answer is not None and answer in self.undetermined:
            named = self.undetermined[answer]
        elif answer in self.per_answer or not self.default_undetermined:
            return None
        else:
            named = self.default_undetermined
        basis = f"{max(named)} decimal places, the finest the question names"
        return NumericComparator(10.0 ** -max(named), 0.0, basis, self.ulps), named


@dataclass(frozen=True)
class FramePolicy:
    index: str = "ignore"
    dtype: str = "kind"
    column_order: str = "strict"
    row_order: str = "strict"

    def describe(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "dtype": self.dtype,
            "column_order": self.column_order,
            "row_order": self.row_order,
        }


def _kind(dtype: str) -> str:
    if dtype.startswith(("int", "uint", "Int", "UInt")):
        return "int"
    if dtype.startswith(("float", "Float")):
        return "float"
    if dtype.startswith("bool") or dtype == "boolean":
        return "bool"
    return "text"


@dataclass
class DataComparator:
    """Compares two normalized answers; ``compare`` takes raw answers from the host."""

    policy: AnswerPolicy = field(default_factory=AnswerPolicy)

    def describe(self) -> dict[str, Any]:
        return self.policy.describe()

    def compare(self, expected: Any, actual: Any) -> Comparison:
        undecided: list[str] = []
        try:
            left, right = normalize_answer(expected), normalize_answer(actual)
            difference = self._differs(left, right, "answer", undecided)
        except CannotJudge as error:
            return Comparison(False, str(error), inconclusive=True)
        # a difference under every reading outweighs one that depends on the reading
        if difference is None and undecided:
            return Comparison(False, undecided[0], inconclusive=True)
        return Comparison(difference is None, difference)

    def _differs(
        self, left: Any, right: Any, where: str, undecided: list[str], answer: str | None = None
    ) -> str | None:
        if isinstance(left, dict) and "__frame__" in left:
            if not (isinstance(right, dict) and "__frame__" in right):
                return f"{where}: expected a table, got {_shape(right)}"
            return self._frames(left["__frame__"], right["__frame__"], undecided)
        left_groups = isinstance(left, dict) and RECORDS in left
        right_groups = isinstance(right, dict) and RECORDS in right
        if left_groups or right_groups:
            if not left_groups:
                return f"{where}: expected a single answer, got groups of answers"
            if not right_groups:
                return f"{where}: expected groups of answers, got {_shape(right)}"
            return self._groups(left[RECORDS], right[RECORDS], where, undecided)
        if isinstance(left, dict):
            if not isinstance(right, dict) and len(left) == 1:
                # a bare value stands for a task with a single named answer
                name, value = next(iter(left.items()))
                return self._differs(value, right, where, undecided, name)
            if not isinstance(right, dict):
                return f"{where}: expected named answers {sorted(left)}, got {_shape(right)}"
            if set(left) != set(right):
                return f"{where}: names differ: expected {sorted(left)}, got {sorted(right)}"
            for name in sorted(left):
                inner = self._differs(left[name], right[name], f"{where}[{name}]", undecided, name)
                if inner:
                    return inner
            return None
        if isinstance(left, list):
            if isinstance(right, str):  # "a, b" or "['a', 'b']" for ["a", "b"]; "" for []
                inside = right.strip().removeprefix("[").removesuffix("]")
                right = [to_value(item) for item in inside.split(",") if item.strip()]
            if not isinstance(right, list) or len(left) != len(right):
                return f"{where}: expected {len(left)} items, got {_shape(right)}"
            if all(isinstance(item, str) for item in left + right):
                # a list of names (outlier countries) has no stated order: compare as multisets
                if sorted(x.casefold() for x in left) != sorted(x.casefold() for x in right):
                    return f"{where}: expected {sorted(left)}, got {sorted(right)}"
                return None
            for position, (a, b) in enumerate(zip(left, right, strict=True)):
                inner = self._differs(a, b, f"{where}[{position}]", undecided, answer)
                if inner:
                    return inner
            return None
        return self._scalars(left, right, where, undecided, answer)

    def _groups(
        self, left: list[Any], right: list[Any], where: str, undecided: list[str]
    ) -> str | None:
        """Groups of answers, matched by the value of their first answer, so their order is free."""
        if len(left) != len(right):
            return f"{where}: expected {len(left)} groups, got {len(right)}"
        if not left:
            return None
        key = next(iter(left[0]))

        def label(group: dict[str, Any]) -> str:
            return str(group.get(key, "")).casefold()

        if len({label(g) for g in left}) == len(left) and len({label(g) for g in right}) == len(
            right
        ):
            by_label = {label(g): g for g in right}
            matched = []
            for group in left:
                other = by_label.get(label(group))
                if other is None:
                    return f"{where}: the answer has no group {group.get(key)!r}"
                matched.append((label(group), group, other))
        else:  # the first answer does not tell the groups apart: compare in order
            matched = [(str(i), a, b) for i, (a, b) in enumerate(zip(left, right, strict=True))]
        for name, a, b in matched:
            inner = self._differs(a, b, f"{where}[{name}]", undecided)
            if inner:
                return inner
        return None

    def _scalars(
        self, left: Any, right: Any, where: str, undecided: list[str], answer: str | None = None
    ) -> str | None:
        if left is None or right is None:
            return None if left is right else f"{where}: expected {left!r}, got {right!r}"
        left_number = isinstance(left, float) and not isinstance(left, bool)
        right_number = isinstance(right, float) and not isinstance(right, bool)
        if left_number and right_number:
            outcome = self.policy.numeric(answer).compare(left, right)
            if not outcome.matches:
                return f"{where}: {outcome.difference}"
            finest = self.policy.strictest(answer)
            if finest is not None and not finest[0].compare(left, right).matches:
                undecided.append(
                    f"{where}: expected {left!r}, got {right!r}; the verdict depends on which of "
                    f"{finest[1]} decimal places applies, which the question does not say"
                )
            return None
        if left_number != right_number:
            return f"{where}: expected {left!r}, got {right!r}"
        outcome = TextComparator(self.policy.text).compare(left, right)
        return None if outcome.matches else f"{where}: {outcome.difference}"

    def _frames(
        self, left: dict[str, Any], right: dict[str, Any], undecided: list[str]
    ) -> str | None:
        policy = self.policy.frame or FramePolicy()
        lcols, rcols = left["columns"], right["columns"]
        if policy.column_order == "ignore":
            if sorted(lcols) != sorted(rcols):
                return f"columns differ: expected {lcols}, got {rcols}"
        elif lcols != rcols:
            return f"columns differ: expected {lcols}, got {rcols}"
        order = [rcols.index(c) for c in lcols]
        lrows = [list(r) for r in left["data"]]
        rrows = [[r[i] for i in order] for r in right["data"]]
        if len(lrows) != len(rrows):
            return f"row count differs: expected {len(lrows)}, got {len(rrows)}"
        if policy.dtype != "ignore":
            rdt = [right["dtypes"][i] for i in order]
            for name, a, b in zip(lcols, left["dtypes"], rdt, strict=True):
                same = a == b if policy.dtype == "strict" else _kind(a) == _kind(b)
                if not same:
                    return f"dtype of {name!r} differs: expected {a}, got {b}"
        if policy.index == "strict" and left["index"] != right["index"]:
            return "index differs"
        if policy.row_order == "ignore":
            lrows.sort(key=repr)
            rrows.sort(key=repr)
        for position, (a, b) in enumerate(zip(lrows, rrows, strict=True)):
            for name, x, y in zip(lcols, a, b, strict=True):
                where = f"row {position} column {name!r}"
                inner = self._scalars(to_value(x), to_value(y), where, undecided)
                if inner:
                    return inner
        return None


def _shape(value: Any) -> str:
    if isinstance(value, dict):
        return "a table" if "__frame__" in value else f"named answers {sorted(value)}"
    return repr(value)[:80]


def is_finite_number(value: Any) -> bool:
    return isinstance(value, float) and math.isfinite(value)


def undefined_answer(raw: Any) -> bool:
    """Whether an answer holds NaN or infinity: the reference has no defined answer for the world
    (an empty column's mean), so there is nothing to compare a program with."""
    try:
        value = normalize_answer(raw)
    except CannotJudge:
        return False
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return True
        if isinstance(item, dict) and "__frame__" not in item:
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False
