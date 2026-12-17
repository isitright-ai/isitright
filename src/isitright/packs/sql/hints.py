"""Hints harvested from SQL programs with SQLGlot.

``column``: a column either program reads. ``literal``: a literal in either program, paired with
every referenced column it could be compared to; numbers carry a ``step`` relative to the column's
scale, and an ISO date or timestamp text is a boundary of a date or timestamp column. ``scope``: a
table either program reads (so duplicates, empty relations and dangling references there are tried
first). ``ordering``: a column either program orders by, with its direction. ``threshold``: a row
count from ``LIMIT``, ``FETCH FIRST`` or ``HAVING COUNT``, on each table the programs read.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from isitright.core.entities import ModelError, parse_instant
from isitright.core.hints import Hint, Hints, Provenance
from isitright.packs.sql.analysis import QueryGuidance
from isitright.packs.sql.mapping import SqlModel
from isitright.packs.sql.schema import ColumnSchema

_NUMERIC = {"int", "float", "decimal"}


def hints_from_guidance(model: SqlModel, guidance: QueryGuidance) -> Hints:
    hints: list[Hint] = []
    referenced: list[tuple[str, str, str]] = []
    for table in model.db.tables:
        if table.name not in guidance.tables:
            continue
        hints.append(
            Hint(
                kind="scope",
                name=f"scope:{table.name}",
                provenance=Provenance.HARVESTED_PROGRAM,
                args={"collection": table.name},
            )
        )
        for column in table.columns:
            if column.hidden or not guidance.references_column(table.name, column.name):
                continue
            field_type = model.schema.collection(table.name).field(column.name).type
            referenced.append((table.name, column.name, field_type))
            hints.append(
                Hint(
                    kind="column",
                    name=f"column:{table.name}.{column.name}",
                    provenance=Provenance.HARVESTED_PROGRAM,
                    args={"collection": table.name, "field": column.name},
                )
            )
    for literal in guidance.literals:
        for table_name, column_name, kind in referenced:
            if guidance.bound_literals and not _is_bound(
                guidance, table_name, column_name, literal
            ):
                continue  # the query never compares this column with this literal
            column = next(c for c in model.db.table(table_name).columns if c.name == column_name)
            if column.primary_key_position:
                continue
            args = _literal_args(column, kind, literal)
            if args is not None:
                hints.append(
                    Hint(
                        kind="literal",
                        name=f"literal:{table_name}.{column_name}={args['value']!r}",
                        provenance=Provenance.HARVESTED_PROGRAM,
                        args={"path": f"{table_name}.{column_name}", **args},
                    )
                )
    hints.extend(_ordering_hints(referenced, guidance))
    tables = [t.name for t in model.db.tables if t.name in guidance.tables]
    for table_name in tables:
        for source, count in guidance.counts:
            if source == "limit":
                hints.append(_threshold(table_name, f"limit={count}", count))
        columns = model.columns(table_name)
        for count, keys in guidance.having:  # a count per group of its own level's columns
            group = list(
                dict.fromkeys(c for q, c in keys if q in (None, table_name) and c in columns)
            )
            label = f"having={count}" + (f":by={','.join(group)}" if group else "")
            hints.append(_threshold(table_name, label, count, group))
    return Hints(list({h.name: h for h in hints}.values()))


def _threshold(table: str, label: str, count: int, group: list[str] | None = None) -> Hint:
    args: dict[str, Any] = {"collection": table, "count": count}
    if group:
        args["group_by"] = group
    return Hint(
        kind="threshold",
        name=f"threshold:{table}:{label}",
        provenance=Provenance.HARVESTED_PROGRAM,
        args=args,
    )


def _ordering_hints(referenced: list[tuple[str, str, str]], guidance: QueryGuidance) -> list[Hint]:
    """An ``ordering`` hint for each column a query orders by, on each table that has it."""
    out: list[Hint] = []
    for qualifier, column_name, direction in guidance.orderings:
        for table_name, name, _ in referenced:
            if name != column_name or qualifier not in (None, table_name):
                continue
            out.append(
                Hint(
                    kind="ordering",
                    name=f"ordering:{table_name}.{name}:{direction}",
                    provenance=Provenance.HARVESTED_PROGRAM,
                    args={"collection": table_name, "field": name, "direction": direction},
                )
            )
    return out


def _literal_args(column: ColumnSchema, kind: str, literal: Any) -> dict[str, Any] | None:
    """The ``value`` (and ``step`` or ``type``) of a literal hint on a column, or None when the
    literal cannot be a value of the column."""
    numeric = isinstance(literal, int | float | Decimal) and not isinstance(literal, bool)
    textual = isinstance(literal, str)
    if numeric and kind in _NUMERIC | {"json"}:
        if kind == "json" and not _numeric_affinity(column.declared_type):
            return None
        step = numeric_step(column, literal)
        value: Any = literal
        if isinstance(literal, Decimal):  # exact digits for a decimal field (held as text)
            value = str(literal) if kind == "decimal" else float(literal)
        return {"value": value, **({"step": step} if step is not None else {})}
    if textual and kind in {"date", "datetime"}:
        instant = _instant_text(literal, kind)
        return {"value": instant} if instant is not None else None
    if textual and kind in {"text", "json"}:
        if kind == "json" and _numeric_affinity(column.declared_type):
            return None
        if kind == "json" and _temporal_affinity(column.declared_type):
            # SQLite keeps dates as text and compares them as text: the literal stays as written
            # and is stepped as the date or timestamp it spells.
            spelled = _instant_text(literal, "datetime")
            if spelled is not None:
                step_as = "date" if _DATE_TEXT.fullmatch(literal.strip()) else "datetime"
                return {"value": literal, "type": step_as}
        return {"value": literal}
    return None


_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
_INSTANT_TEXT = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?([+-]\d{2}(:?\d{2})?|Z)?"
)


def _instant_text(literal: str, kind: str) -> str | None:
    """An ISO date or timestamp as the column stores it: a date-only text compared with a
    timestamp means its midnight. Anything else is not a boundary of the column."""
    text = literal.strip()
    try:
        parse_instant(text)
    except ValueError:
        return None
    if _DATE_TEXT.fullmatch(text):
        return text if kind == "date" else f"{text} 00:00:00"
    if _INSTANT_TEXT.fullmatch(text) and kind != "date":
        return text
    return None


def numeric_step(column: ColumnSchema, literal: int | float | Decimal) -> int | float | None:
    """The neighbor step of a number on a column, relative to the column's scale.

    A declared ``NUMERIC(p, s)`` steps by ``10^-s``. Otherwise a number with ``d`` decimals steps by
    ``10^-(d+1)``, and a number of magnitude ``10^e`` by at least ``10^(e-15)``, so the step lands
    strictly between the literal and the next value at the literal's own precision and is not
    absorbed by a float. A whole number below ``2^53`` keeps the step of 1 (None: the default).
    """
    declared = column.declared_type.upper()
    if declared in {"DECIMAL", "NUMERIC"} and len(column.type_parameters) >= 2:
        return _power(-column.type_parameters[1])
    value = (
        literal
        if isinstance(literal, Decimal)
        else Decimal(repr(literal) if isinstance(literal, float) else literal)
    )
    if not value.is_finite():
        return None
    whole = value == value.to_integral_value()
    if whole and abs(value) < 2**53:
        return None
    exponent = value.as_tuple().exponent
    decimals = -exponent if isinstance(exponent, int) and exponent < 0 and not whole else 0
    magnitude = value.copy_abs().adjusted() if value else 0
    return _power(max(-(decimals + 1), magnitude - 15))


def _power(exponent: int) -> int | float:
    return 10**exponent if exponent >= 0 else float(Decimal(1).scaleb(exponent))


def _is_bound(guidance: QueryGuidance, table: str, column: str, literal: Any) -> bool:
    return any(
        name == column
        and qualifier in (None, table)
        and value == literal
        and type(value) is type(literal)
        for qualifier, name, value in guidance.bound_literals
    )


def _numeric_affinity(declared: str) -> bool:
    """SQLite fields are untyped in the entity model: use the declared affinity instead."""
    upper = declared.upper()
    return any(t in upper for t in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))


def _temporal_affinity(declared: str) -> bool:
    """A SQLite column declared as a date or a timestamp (stored as text)."""
    upper = declared.upper()
    return "DATE" in upper or "TIME" in upper


def validate_hints(model: SqlModel, hints: Hints) -> None:
    try:
        hints.validate(model.schema)
    except ModelError as error:  # pragma: no cover - harvested hints always resolve
        raise ValueError(str(error)) from error


_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")
_QUOTED = re.compile(r"'([^']{1,60})'|\"([^\"]{1,60})\"")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
MAX_QUESTION_LITERALS = 8
MAX_QUESTION_HINTS = 60


def question_literals(question: str) -> list[Any]:
    """Numbers, quoted strings and ISO dates the question names, in order of appearance."""
    found: list[tuple[int, Any]] = []
    covered: list[tuple[int, int]] = []  # spans of quoted strings and dates: no numbers inside
    for match in _QUOTED.finditer(question):
        found.append((match.start(), match.group(1) or match.group(2)))
        covered.append(match.span())
    for match in _ISO_DATE.finditer(question):
        if not any(a <= match.start() < b for a, b in covered):
            found.append((match.start(), match.group(0)))
            covered.append(match.span())
    for match in _NUMBER.finditer(question):
        if any(a <= match.start() < b for a, b in covered):
            continue
        text = match.group(0)
        found.append((match.start(), float(text) if "." in text else int(text)))
    values = [value for _, value in sorted(found, key=lambda item: item[0])]
    return list(dict.fromkeys(values))[:MAX_QUESTION_LITERALS]


def hints_from_question(model: SqlModel, guidance: QueryGuidance, question: str) -> list[Hint]:
    """``literal`` hints for the constants the question names, on the columns the queries read.

    Provenance ``harvested:question``. A constant is paired with every referenced column of a
    compatible type, as program literals are; it never comes from a result file or a finding.
    """
    out: list[Hint] = []
    for literal in question_literals(question):
        for table in model.db.tables:
            if table.name not in guidance.tables:
                continue
            for column in table.columns:
                if column.hidden or column.primary_key_position:
                    continue
                if not guidance.references_column(table.name, column.name):
                    continue
                kind = model.schema.collection(table.name).field(column.name).type
                numeric = isinstance(literal, int | float) and not isinstance(literal, bool)
                if (numeric and kind in _NUMERIC) or (isinstance(literal, str) and kind == "text"):
                    out.append(
                        Hint(
                            kind="literal",
                            name=f"question-literal:{table.name}.{column.name}={literal!r}",
                            provenance=Provenance.HARVESTED_QUESTION,
                            args={"path": f"{table.name}.{column.name}", "value": literal},
                        )
                    )
    return out[:MAX_QUESTION_HINTS]
