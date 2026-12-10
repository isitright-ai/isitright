"""World spec: what states can exist, plus the tools and parameters of a service."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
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
from isitright.core.entities import EntitySchema, ModelError
from isitright.core.values import unsupported_pattern
from isitright.core.world import Atom, State, canonical_json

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

    def __post_init__(self) -> None:
        try:
            check_paths(self.schema, self.constraints)
        except ModelError as error:
            raise ModelError(f"world spec {self.id!r}: {error}") from error

    def validate(self, state: State) -> Validity:
        return check_constraints(self.schema, self.constraints, self.python_constraints, state)

    def validate_world(self, state: State, path: Sequence[Mutation] = ()) -> Validity:
        """Validity of a mutated world: its state, the states its timers can leave, and its edits.

        The states after the timers fire are checked like the state itself. Two things withhold
        DOMAIN_VALIDATED: a response edit its tool does not declare, and a change that no declared
        rule covers, since nothing checked what the change did to the content. A field set or
        unset is covered by a rule that reads it; an added row, by rules over every field it
        carries; a removed row, by a rule over its table's rows. Only declared domain rules cover
        (not structural or proposed ones), and a check-only Python rule covers what it says it
        reads (``PythonConstraint.reads``), nothing when it says nothing."""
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
        uncovered = self.uncovered(path)
        if not uncovered:
            return validity
        return _without_domain(
            validity,
            f"{', '.join(uncovered)} changed with no declared rule over its content: STRUCTURAL "
            "only, not DOMAIN_VALIDATED",
        )

    def uncovered(self, path: Sequence[Mutation]) -> list[str]:
        """What the path changes that no declared domain rule covers: ``collection.field`` for a
        field, ``collection rows`` for rows added or removed with no rule over their table."""
        from isitright.core.mutations import (  # mutations imports this module
            AddEntity,
            RemoveEntity,
            SetField,
            UnsetField,
        )

        fields: set[str] = set()
        tables: set[str] = set()
        for rule in self.constraints:
            if rule.is_domain_rule():
                fields.update(rule.paths())
                tables.update(rule.collections())
        for check_only in self.python_constraints:
            if check_only.is_domain_rule():
                fields.update(r for r in check_only.reads if "." in r)
                tables.update(r.split(".", 1)[0] for r in check_only.reads)
        out: set[str] = set()
        for mutation in path:
            for edit in mutation.edits:
                if isinstance(edit, SetField | UnsetField):
                    name = f"{edit.collection}.{edit.path[0]}"
                    if name not in fields:
                        out.add(name)
                elif isinstance(edit, AddEntity):
                    out.update(
                        f"{edit.collection}.{name}"
                        for name in edit.entity
                        if f"{edit.collection}.{name}" not in fields
                    )
                elif isinstance(edit, RemoveEntity) and edit.collection not in tables:
                    out.add(f"{edit.collection} rows")
        return sorted(out)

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
