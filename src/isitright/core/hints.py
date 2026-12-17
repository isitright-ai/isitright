"""Hints: what the task, the tool schemas, the programs and the baseline trace say matters.

Generic mutators applied blindly would mutate every field of every entity. Hints focus them.
A hint has a kind (`lookup`, `ordering`, `gate`, `scope`, `threshold` and any kind a pack or user
registers), a provenance and arguments that point into the entity model with dotted paths. Each
family declares which kinds it consumes. Hints prioritize: unhinted mutations still run on the
budget that remains.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from isitright.core.constraints import ExprEnv, Expression
from isitright.core.entities import EntitySchema, ModelError
from isitright.core.jsonpaths import shape_leaf, split_hint_path
from isitright.core.world import Entity, State


class Provenance(StrEnum):
    DECLARED = "declared"
    HARVESTED_PROGRAM = "harvested:program"
    HARVESTED_SCHEMA = "harvested:schema"
    HARVESTED_TRACE = "harvested:trace"
    HARVESTED_QUESTION = "harvested:question"
    PROPOSED = "proposed"
    """Reserved for 0.5 (LLM-proposed, until confirmed)."""


class Hint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    name: str = ""
    provenance: Provenance = Provenance.DECLARED
    args: dict[str, Any] = Field(default_factory=dict)

    def model_post_init(self, _context: Any) -> None:
        if not self.name:
            self.name = self.kind


@dataclass(frozen=True)
class HintKind:
    """A registered kind: how to check its arguments against the entity model."""

    name: str
    check: Callable[[EntitySchema, Hint], None]


HINT_KINDS: dict[str, HintKind] = {}


def register_hint_kind(kind: HintKind) -> None:
    """Register (or replace) a hint kind. Built-ins use the same registry as user kinds."""
    HINT_KINDS[kind.name] = kind


def _need(hint: Hint, *names: str) -> None:
    missing = [n for n in names if n not in hint.args]
    if missing:
        raise ModelError(f"hint {hint.name!r} ({hint.kind}) needs {', '.join(missing)}")


def _where(schema: EntitySchema, hint: Hint) -> None:
    collection = schema.collection(hint.args["collection"])
    where = hint.args.get("where")
    if where:
        expression = Expression(str(where))
        for name in expression.names():
            collection.field(name)


def _check_lookup(schema: EntitySchema, hint: Hint) -> None:
    _need(hint, "collection", "fields", "value")
    collection = schema.collection(hint.args["collection"])
    for name in hint.args["fields"]:
        collection.field(name)
    if len(hint.args["fields"]) != len(hint.args["value"]):
        raise ModelError(f"hint {hint.name!r}: fields and value differ in length")


def _check_ordering(schema: EntitySchema, hint: Hint) -> None:
    _need(hint, "collection", "field")
    schema.collection(hint.args["collection"]).field(hint.args["field"])
    if hint.args.get("direction", "desc") not in {"asc", "desc"}:
        raise ModelError(f"hint {hint.name!r}: direction must be asc or desc")


def _check_gate(schema: EntitySchema, hint: Hint) -> None:
    _need(hint, "collection", "field", "allows")
    schema.collection(hint.args["collection"]).field(hint.args["field"])


def _check_scope(schema: EntitySchema, hint: Hint) -> None:
    _need(hint, "collection")
    _where(schema, hint)


def _check_threshold(schema: EntitySchema, hint: Hint) -> None:
    """A cut-off on a field (``path`` and ``value``) or on a collection size (``collection``
    and ``count``, optionally limited by ``where``), such as a page size. With ``group_by`` (field
    names) the count is the size of one group of entities that share those fields.

    A cut-off on a field may say where the cut-off value itself falls: ``holds`` is the side of
    the cut-off where the condition the hint names is true (``above`` or ``below``), and
    ``inclusive`` says whether the cut-off value is on that side. They come together. Without
    them a world that sits exactly on the cut-off has no agreed right answer (is "within 24 hours"
    true at exactly 24 hours?), and a pack that judges worlds may decline to judge it.
    """
    if "count" in hint.args:
        _need(hint, "collection", "count")
        _where(schema, hint)
        collection = schema.collection(hint.args["collection"])
        for name in hint.args.get("group_by", []):  # a count per group (HAVING COUNT)
            collection.field(name)
    else:
        _need(hint, "path", "value")
        schema.resolve(hint.args["path"])
        if ("inclusive" in hint.args) != ("holds" in hint.args):
            raise ModelError(f"hint {hint.name!r}: inclusive and holds come together")
        if "inclusive" in hint.args:
            if not isinstance(hint.args["inclusive"], bool):
                raise ModelError(f"hint {hint.name!r}: inclusive must be true or false")
            if hint.args["holds"] not in {"above", "below"}:
                raise ModelError(f"hint {hint.name!r}: holds must be above or below")


def _check_column(schema: EntitySchema, hint: Hint) -> None:
    """A field a program or a task reads: ``collection`` and ``field``."""
    _need(hint, "collection", "field")
    schema.collection(hint.args["collection"]).field(hint.args["field"])


def _check_literal(schema: EntitySchema, hint: Hint) -> None:
    """A constant a program compares a field with: ``path`` and ``value``. Optionally ``step``,
    the distance of a number's neighbors (the field's scale), and ``type`` (``date`` or
    ``datetime``), how to step a text that spells one on a field the model does not type."""
    _need(hint, "path", "value")
    schema.resolve(hint.args["path"])
    step = hint.args.get("step")
    if step is not None and (
        isinstance(step, bool) or not isinstance(step, int | float) or not step > 0
    ):
        raise ModelError(f"hint {hint.name!r}: step must be a positive number")
    if hint.args.get("type", "date") not in {"date", "datetime"}:
        raise ModelError(f"hint {hint.name!r}: type must be date or datetime")


def _check_tolerance(schema: EntitySchema, hint: Hint) -> None:
    """How exactly an answer must match: ``abs`` and/or ``rel``, with the ``basis`` for it. It
    configures a comparator; no mutation family reads it."""
    _need(hint, "basis")
    if not ({"abs", "rel"} & set(hint.args)):
        raise ModelError(f"hint {hint.name!r}: tolerance needs abs or rel")
    if "path" in hint.args:
        schema.resolve(hint.args["path"])


def _check_json_path(schema: EntitySchema, hint: Hint) -> None:
    """A path inside a json field (``orders.items[*].price``), optionally with other fields of
    the same entity whose value a leaf may take (``same_as``)."""
    _need(hint, "path")
    collection_name, field_name, tokens = split_hint_path(str(hint.args["path"]))
    collection = schema.collection(collection_name)
    spec = collection.field(field_name)
    if spec.type != "json":
        raise ModelError(f"{collection_name}.{field_name} is {spec.type}, not json")
    if spec.shape is not None and shape_leaf(spec.shape, tokens) is None:
        raise ModelError(f"path {hint.args['path']!r} is not in the declared shape of the field")
    for other in hint.args.get("same_as", []):
        collection.field(other)


for _kind, _check in (
    ("json_path", _check_json_path),
    ("lookup", _check_lookup),
    ("ordering", _check_ordering),
    ("gate", _check_gate),
    ("scope", _check_scope),
    ("threshold", _check_threshold),
    ("column", _check_column),
    ("literal", _check_literal),
    ("tolerance", _check_tolerance),
):
    register_hint_kind(HintKind(_kind, _check))


class DuplicateHintName(ModelError):
    """Two hints of one declaration have the same name; one would silently replace the other."""


def _describe(position: int, hint: Hint) -> str:
    return f"entry {position} ({hint.kind}, {hint.provenance.value})"


class Hints:
    """The hints for one task: shared hints inherited from the scenario or suite, then its own.

    Names are unique within one list: two hints with one name (an unnamed hint is named after its
    kind) are refused, naming both entries. A task replaces a shared hint only through
    ``merged``, which records the replacement in ``overrides``.
    """

    def __init__(self, hints: Iterable[Hint] = ()) -> None:
        self._hints: dict[str, Hint] = {}
        self.overrides: list[dict[str, str]] = []
        """Each name ``merged`` replaced: ``name``, ``kind``, ``replaced`` and ``by``
        (the provenances of the replaced and of the replacing hint)."""
        positions: dict[str, int] = {}
        for position, hint in enumerate(hints, start=1):
            if hint.name in self._hints:
                earlier = self._hints[hint.name]
                raise DuplicateHintName(
                    f"two hints are named {hint.name!r}: "
                    f"{_describe(positions[hint.name], earlier)} and {_describe(position, hint)}; "
                    "give each a distinct name (an unnamed hint is named after its kind)"
                )
            self._hints[hint.name] = hint
            positions[hint.name] = position

    def __iter__(self) -> Any:
        return iter(self._hints.values())

    def __len__(self) -> int:
        return len(self._hints)

    def of(self, *kinds: str) -> list[Hint]:
        return [h for h in self._hints.values() if h.kind in kinds]

    def get(self, name: str) -> Hint | None:
        return self._hints.get(name)

    def merged(self, task: Iterable[Hint]) -> Hints:
        """Shared hints first; a task hint with the same name overrides, and the override is
        recorded. The task's own list must have unique names."""
        own = Hints(task)
        out = Hints(self._hints.values())
        out.overrides = [dict(o) for o in self.overrides]
        for hint in own:
            replaced = out._hints.get(hint.name)
            if replaced is not None:
                out.overrides.append(
                    {
                        "name": hint.name,
                        "kind": hint.kind,
                        "replaced": replaced.provenance.value,
                        "by": hint.provenance.value,
                    }
                )
            out._hints[hint.name] = hint
        return out

    def validate(self, schema: EntitySchema) -> None:
        """Load-time check: every hint must resolve in the entity model."""
        for hint in self._hints.values():
            kind = HINT_KINDS.get(hint.kind)
            if kind is None:
                raise ModelError(f"unknown hint kind {hint.kind!r} (hint {hint.name!r})")
            try:
                kind.check(schema, hint)
            except ModelError as error:
                raise ModelError(f"hint {hint.name!r}: {error}") from error
        for hint in self._hints.values():
            where = hint.args.get("where")
            if where:
                for ref in Expression(str(where)).hint_refs():
                    if ref not in self._hints:
                        raise ModelError(f"hint {hint.name!r} refers to unknown hint ${ref}")

    def values(self, schema: EntitySchema, state: State) -> dict[str, Any]:
        """What ``$name`` means in this state: the entities a lookup matches, else the arguments."""
        out: dict[str, Any] = {}
        for hint in self._hints.values():
            out[hint.name] = (
                lookup_matches(state, hint) if hint.kind == "lookup" else dict(hint.args)
            )
        return out

    def env(self, schema: EntitySchema, state: State, collection: str | None = None) -> ExprEnv:
        return ExprEnv(
            schema.collection(collection) if collection else None,
            state.params,
            self.values(schema, state),
        )

    def scoped(self, schema: EntitySchema, state: State, hint: Hint) -> list[Entity]:
        """Entities of a scope hint's collection that satisfy its ``where`` clause."""
        name = hint.args["collection"]
        where = hint.args.get("where")
        rows = list(state.entities(name))
        if not where:
            return rows
        expression, env = Expression(str(where)), self.env(schema, state, name)
        return [row for row in rows if expression.holds(row, env)]

    def to_json(self) -> list[dict[str, Any]]:
        return [h.model_dump(mode="json") for h in self._hints.values()]


def lookup_matches(state: State, hint: Hint) -> list[Entity]:
    """Entities matching every field of a lookup hint exactly."""
    fields, wanted = hint.args["fields"], hint.args["value"]
    return [
        e
        for e in state.entities(hint.args["collection"])
        if all(str(e.get(f)) == str(v) for f, v in zip(fields, wanted, strict=True))
    ]


def hints_from_json(data: Any) -> list[Hint]:
    """Parse the file form: a mapping ``kind: args`` or a list of ``{kind, name, args...}``."""
    if isinstance(data, Mapping):
        return [Hint(kind=str(k), args=dict(v)) for k, v in data.items()]
    out = []
    for item in data:
        item = dict(item)
        out.append(
            Hint(
                kind=item.pop("kind"),
                name=item.pop("name", ""),
                provenance=Provenance(item.pop("provenance", "declared")),
                args=item.pop("args", item),
            )
        )
    return out
