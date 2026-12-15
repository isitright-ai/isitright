"""World spec: what states can exist, plus the tools and parameters of a service."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from isitright.core.constraints import (
    Constraint,
    Pattern,
    PythonConstraint,
    Validity,
    ValidityStatus,
    ValidityTier,
    check_constraints,
    check_paths,
    constraints_to_json,
)
from isitright.core.entities import CollectionSpec, EntitySchema, ModelError
from isitright.core.values import unsupported_pattern
from isitright.core.world import Atom, Entity, State, canonical_json

if TYPE_CHECKING:
    from isitright.core.mutations import Mutation, ResponseEdit

FaultModel = Literal["DECLARED", "UNDECLARED"]
MAX_TIMER_FIRINGS = 500
"""The most timer firings checked for one world. Beyond it the world is INDETERMINATE."""


class ResponseFault(BaseModel):
    """A way a tool's reply may depart from the plain answer that the tool's contract permits."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["reorder", "drop_field", "empty_ack", "error"]
    field: str | None = None
    """The output key reordered or dropped; None for ``empty_ack`` and ``error``."""


class ToolSpec(BaseModel):
    """One tool of a service. ``exposes`` lists the entity fields a call can show the agent."""

    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    writes: bool = False
    exposes: list[str] = Field(default_factory=list)
    """Paths such as ``orders.status`` that appear in this tool's output."""
    list_field: str | None = None
    """For a tool that returns a list under one key (``orders``): response edits may reorder it."""
    nested_lists: list[str] = Field(default_factory=list)
    """Output keys holding lists (``payments``) that a response edit may drop."""
    response_faults: list[ResponseFault] = Field(default_factory=list)
    """The response faults the tool's contract permits. A response edit outside this list still
    runs; a world that has one is not ``DOMAIN_VALIDATED``."""


class ParamSpec(BaseModel):
    """A service parameter (a page cap, a sort order) that the pack's handlers honor.

    Generic mutators set its value; ``values`` lists the values worth trying besides the default.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str = "json"
    default: Any = None
    values: list[Any] = Field(default_factory=list)
    description: str = ""


@dataclass(frozen=True)
class Operation:
    """One of the service's own write operations, used by the prior-operation family.

    ``options(state)`` yields argument sets; ``apply(state, arguments)`` returns the new state, or
    None when the operation does not apply. The result is reachable by construction.
    """

    name: str
    options: Callable[[State], Iterator[dict[str, Any]]]
    apply: Callable[[State, dict[str, Any]], State | None]
    touches: Callable[[dict[str, Any]], list[Atom]] = lambda _: []


def _response_edits(path: Sequence[Mutation]) -> list[ResponseEdit]:
    return [m.response for m in path if m.target == "response" and m.response is not None]


def _fault_name(edit: ResponseEdit) -> str:
    return f"{edit.tool} {edit.op}" + (f" {edit.field}" if edit.field else "")


def _is_names(value: object) -> bool:
    return isinstance(value, tuple | list) and all(isinstance(n, str) for n in value)


def _examined(
    conditional: dict[str, list[Callable[[Entity, State], bool]]],
    name: str,
    collection: str,
    key: Any,
    state: State | None,
) -> bool:
    """Whether a rule that examines ``name`` only on some entities examines it on this one. A
    condition that raises, an entity that is not there, or no state to ask: it does not."""
    conditions = conditional.get(name)
    if not conditions or state is None:
        return False
    entity = state.get((collection, key))
    if entity is None:
        return False
    for applies in conditions:
        try:
            if applies(entity, state):
                return True
        except Exception:
            continue
    return False


def _without_domain(validity: Validity, note: str) -> Validity:
    tiers = tuple(t for t in validity.tiers if t is not ValidityTier.DOMAIN_VALIDATED)
    return replace(validity, tiers=tiers, notes=(*validity.notes, note))


@dataclass
class WorldSpec:
    id: str
    schema: EntitySchema
    constraints: list[Constraint] = field(default_factory=list)
    python_constraints: list[PythonConstraint] = field(default_factory=list)
    params: list[ParamSpec] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=list)
    operations: list[Operation] = field(default_factory=list)
    policy: str | None = None
    coverage_exempt: tuple[str, ...] = ()
    """``collection.field`` names that need no rule for a change to them to count as covered.
    Only for bookkeeping that is not domain content (a provenance note the subject never sees, a
    row key isitright made up); never for a field that could change what the subject does. An
    exemption grants no tier by itself and does not cover removing a row."""

    def __post_init__(self) -> None:
        try:
            check_paths(self.schema, self.constraints)
            for rule in self.python_constraints:
                self._check_reads(rule)
            self._check_exempt()
        except ModelError as error:
            raise ModelError(f"world spec {self.id!r}: {error}") from error

    def _check_exempt(self) -> None:
        """Every exemption names a field of the schema."""
        if not _is_names(self.coverage_exempt):
            raise ModelError("coverage_exempt must be a tuple of names")
        for name in self.coverage_exempt:
            try:
                self.schema.resolve(name)
            except ModelError as error:
                raise ModelError(f"coverage_exempt names {name!r}: {error}") from error

    def _check_reads(self, rule: PythonConstraint) -> None:
        """Reject a ``reads`` entry that names nothing: a typo must not count as coverage."""
        if not _is_names(rule.reads):
            raise ModelError(f"rule {rule.name!r}: reads must be a tuple of names")
        params = {p.name for p in self.params}
        for name in rule.reads:
            if name.startswith("@"):
                if name[1:] not in params:
                    raise ModelError(f"rule {rule.name!r} reads unknown parameter {name!r}")
                continue
            try:
                if not self._is_collection(name):
                    self.schema.resolve(name)
            except ModelError as error:
                raise ModelError(f"rule {rule.name!r} reads {name!r}: {error}") from error
        self._check_conditions(rule)

    def _check_conditions(self, rule: PythonConstraint) -> None:
        """``reads_when`` narrows a field of a top-level entity the rule reads, with a function.
        Nothing else is evaluated per entity, so nothing else is accepted."""
        if not isinstance(rule.reads_when, Mapping):
            raise ModelError(f"rule {rule.name!r}: reads_when must map names to functions")
        for name, applies in rule.reads_when.items():
            if name not in rule.reads:
                raise ModelError(f"rule {rule.name!r}: reads_when names {name!r}, not in reads")
            parts = name.split(".")
            if name.startswith("@") or len(parts) != 2 or self._is_collection_name(name):
                raise ModelError(
                    f"rule {rule.name!r}: reads_when {name!r}: only a field of a top-level "
                    "collection can be conditional"
                )
            if not callable(applies):
                raise ModelError(f"rule {rule.name!r}: reads_when {name!r} is not a function")

    def _is_collection(self, path: str) -> bool:
        """Whether the path names a collection, top-level or embedded."""
        head, *rest = path.split(".")
        owner = self.schema.collection(head)
        for part in rest:
            nested = owner.embedded_spec(part)
            if nested is None:
                return False
            owner = nested
        return True

    def validate(self, state: State) -> Validity:
        return check_constraints(self.schema, self.constraints, self.python_constraints, state)

    def validate_world(self, state: State, path: Sequence[Mutation] = ()) -> Validity:
        """Validity of a mutated world: its state, the states its timers can leave, and its edits.

        The states after the timers fire are checked like the state itself. Two things withhold
        DOMAIN_VALIDATED: a response edit its tool does not declare, and a change that no declared
        rule covers, since nothing checked what the change did to the content. A field set or
        unset is covered by a rule that reads it; an added row, by rules over every field it
        carries; a removed row, by a rule over its table's rows; a parameter, by a rule that
        reads it. Embedded entities count by their full path. Only declared domain rules cover
        (not structural or proposed ones), and a check-only Python rule covers what it says it
        reads (``PythonConstraint.reads``), nothing when it says nothing; where it examines a name
        only on some entities (``reads_when``), only on those."""
        validity = self.validate(state)
        if validity.status is not ValidityStatus.VALID:
            return validity
        fired = self._after_timers(state, path)
        if fired is not None:
            return fired
        undeclared = [e for e in _response_edits(path) if not self.permits(e)]
        if undeclared:
            names = ", ".join(sorted({_fault_name(e) for e in undeclared}))
            validity = _without_domain(
                validity,
                f"response edit(s) the tool's contract does not declare ({names}): STRUCTURAL "
                "only, not DOMAIN_VALIDATED",
            )
        uncovered = self.uncovered(path, state)
        if not uncovered:
            return validity
        return _without_domain(
            validity,
            f"{', '.join(uncovered)} changed with no declared rule over its content: STRUCTURAL "
            "only, not DOMAIN_VALIDATED",
        )

    def uncovered(self, path: Sequence[Mutation], state: State | None = None) -> list[str]:
        """What the path changes that no declared domain rule covers: ``collection.field`` for a
        field, ``collection rows`` for rows removed with no rule over their table,
        ``parameter name`` for a parameter. ``state`` is the world the path leads to: without it a
        rule that examines a field only on some entities covers it on none."""
        from isitright.core.mutations import (  # mutations imports this module
            AddEntity,
            RemoveEntity,
            SetField,
            SetParam,
            UnsetField,
        )

        fields: set[str] = set()
        tables: set[str] = set()
        params: set[str] = set()
        conditional: dict[str, list[Callable[[Entity, State], bool]]] = {}
        for rule in self.constraints:
            if rule.is_domain_rule():
                fields.update(rule.paths())
                tables.update(rule.collections())
                params.update(rule.params_read())
        for check_only in self.python_constraints:
            if not check_only.is_domain_rule():
                continue
            for name in check_only.reads:
                if name.startswith("@"):
                    params.add(name[1:])
                elif self._is_collection_name(name):
                    tables.add(name)
                else:
                    if name in check_only.reads_when:
                        conditional.setdefault(name, []).append(check_only.reads_when[name])
                    else:
                        fields.add(name)
                    tables.add(name.rsplit(".", 1)[0])
        fields.update(self.coverage_exempt)
        out: set[str] = set()
        for mutation in path:
            for edit in mutation.edits:
                if isinstance(edit, SetParam):
                    if edit.name not in params:
                        out.add(f"parameter {edit.name}")
                elif isinstance(edit, AddEntity):
                    changed = self._fields_of(edit.collection, edit.entity) - fields
                    key = edit.entity.get(self.schema.collection(edit.collection).key)
                    # a timer fires later: what a rule would examine then is not known here
                    seen = None if mutation.target == "timing" else state
                    out.update(
                        n
                        for n in changed
                        if not _examined(conditional, n, edit.collection, key, seen)
                    )
                elif isinstance(edit, RemoveEntity):
                    if edit.collection not in tables:
                        out.add(f"{edit.collection} rows")
                elif isinstance(edit, SetField | UnsetField):
                    name, embedded, whole = self._target(edit.collection, edit.path)
                    if not embedded:
                        seen = None if mutation.target == "timing" else state
                        if name not in fields and not _examined(
                            conditional, name, edit.collection, edit.key, seen
                        ):
                            out.add(name)
                    elif isinstance(edit, UnsetField):
                        if name not in tables:
                            out.add(f"{name} rows")
                    else:  # an embedded entity (or all of them) set to a new value
                        # what it held before is not known here, so every declared field counts,
                        # and replacing all of them can drop entities
                        values = [edit.value] if whole == "one" else (edit.value or {}).values()
                        changed = {f"{name}.{f.name}" for f in self._embedded(name).fields}
                        for value in values:
                            changed |= self._fields_of(name, value or {})
                        out.update(changed - fields)
                        if whole == "all" and name not in tables:
                            out.add(f"{name} rows")
        return sorted(out)

    def _is_collection_name(self, name: str) -> bool:
        try:
            return self._is_collection(name)
        except ModelError:
            return False

    def _target(self, collection: str, path: Sequence[Any]) -> tuple[str, bool, str]:
        """What a field edit's path points at, with entity keys dropped: the dotted name, whether
        it is embedded entities rather than a field, and then whether ``one`` or ``all``."""
        name, owner, tokens = collection, self.schema.collection(collection), list(path)
        while tokens:
            token = str(tokens.pop(0))
            nested = owner.embedded_spec(token)
            name = f"{name}.{token}"
            if nested is None:
                return name, False, ""  # a field; what is inside a json value is not resolved
            owner = nested
            if not tokens:
                return name, True, "all"
            tokens.pop(0)  # the key of the embedded entity
            if not tokens:
                return name, True, "one"
        return name, False, ""

    def _embedded(self, path: str) -> CollectionSpec:
        """The collection a dotted collection path names."""
        head, *rest = path.split(".")
        owner = self.schema.collection(head)
        for part in rest:
            nested = owner.embedded_spec(part)
            assert nested is not None
            owner = nested
        return owner

    def _fields_of(self, collection: str, entity: Any) -> set[str]:
        """The ``collection.field`` names a new entity carries, embedded entities included."""
        owner = self._embedded(collection)
        out: set[str] = set()
        for name, value in entity.items():
            if owner.embedded_spec(name) is None:
                out.add(f"{collection}.{name}")
                continue
            for inner in (value or {}).values():
                out |= self._fields_of(f"{collection}.{name}", inner)
        return out

    def validate_shown(self, base: State, state: State, path: Sequence[Mutation]) -> Validity:
        """Validity of the world a finding shows. Coverage is asked of the path's mutations and of
        every difference between ``base`` and the world: minimization removes rows, which change
        what the subject sees as much as a mutation does, and can shrink a value so that the
        mutation which set it no longer appears in the surviving path."""
        from isitright.core.mutations import Mutation, edits_between  # mutations imports this

        left = edits_between(base, state)
        if left:
            kept = Mutation(family="minimization", description="differences shown", edits=left)
            path = (*path, kept)
        return self.validate_world(state, path)

    def covers_removal(self, collection: str) -> bool:
        """Whether a declared domain rule covers removing a row of the collection."""
        from isitright.core.mutations import Mutation, RemoveEntity  # mutations imports this

        removal = RemoveEntity(collection=collection, key=None)
        probe = Mutation(family="minimization", description="a removed row", edits=[removal])
        return not self.uncovered((probe,))

    def permits(self, edit: ResponseEdit) -> bool:
        """Whether the contract of the edited tool declares this fault, by operation and field."""
        return any(
            fault.op == edit.op and fault.field == edit.field
            for tool in self.tools
            if tool.name == edit.tool
            for fault in tool.response_faults
        )

    def fault_model(self, path: Sequence[Mutation]) -> FaultModel | None:
        """None for a path with no response edit; UNDECLARED if any of them is not declared."""
        edits = _response_edits(path)
        if not edits:
            return None
        return "DECLARED" if all(self.permits(e) for e in edits) else "UNDECLARED"

    def _after_timers(self, state: State, path: Sequence[Mutation]) -> Validity | None:
        """The validity of the first state the path's timers can leave that is not valid, or None.

        Triggers can fire in any order and only some may fire, so every order of every subset is
        checked. A state, and a state with the same timers left, is looked at once. A timer whose
        target is gone changes nothing, as at run time. When the orders are too many to finish,
        the answer is INDETERMINATE: part of them says nothing about the rest.
        """
        from isitright.core.mutations import (  # mutations imports this module
            EditError,
            apply_edits,
            edits_to_json,
        )

        timers = [m.edits for m in path if m.target == "timing" and m.trigger is not None]
        names = [canonical_json(edits_to_json(edits)) for edits in timers]
        checked = {state.fingerprint()}
        seen: set[tuple[str, tuple[str, ...]]] = set()
        stack = [(state, tuple(range(len(timers))))]
        fired = 0
        while stack:
            current, left = stack.pop()
            for index in left:
                fired += 1
                if fired > MAX_TIMER_FIRINGS:
                    return replace(
                        self.validate(state),
                        status=ValidityStatus.INDETERMINATE,
                        tiers=(),
                        problems=(
                            "after a timer fires: not all orders of the timers could be checked "
                            f"within {MAX_TIMER_FIRINGS} firings",
                        ),
                    )
                try:
                    after = apply_edits(current, timers[index])
                except EditError:
                    after = current
                mark = after.fingerprint()
                if mark not in checked:
                    checked.add(mark)
                    result = self.validate(after)
                    if result.status is not ValidityStatus.VALID:
                        return replace(
                            result,
                            problems=tuple(f"after a timer fires: {p}" for p in result.problems),
                        )
                rest = tuple(i for i in left if i != index)
                key = (mark, tuple(sorted(names[i] for i in rest)))
                if rest and key not in seen:
                    seen.add(key)
                    stack.append((after, rest))
        return None

    def unsupported_patterns(self) -> list[str]:
        """Patterns that checking handles but generation cannot honor, with the reason."""
        out = []
        for rule in self.constraints:
            if isinstance(rule, Pattern) and (reason := unsupported_pattern(rule.regex)):
                out.append(f"{rule.path}: pattern {rule.regex!r} {reason}")
        return out

    def exposed_paths(self) -> set[str]:
        return {p for tool in self.tools for p in tool.exposes}

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "schema": self.schema.model_dump(mode="json"),
            "constraints": constraints_to_json(self.constraints),
            "check_only_constraints": [c.name for c in self.python_constraints],
            "params": [p.model_dump(mode="json") for p in self.params],
            "tools": [t.model_dump(mode="json") for t in self.tools],
        }
