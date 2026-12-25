"""The simulated service for one world: handlers, response middleware and timing.

One runtime is one fresh world. The serve process uses it live; the reference procedure, role
computation and offline replay use it in-process, so all of them see exactly the same service.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from isitright.core.constraints import Assessment, assess, introduced
from isitright.core.mutations import (
    EditError,
    RecordShown,
    ResponseEdit,
    Timer,
    World,
    apply_edits,
    edits_to_json,
    with_declared_defaults,
)
from isitright.core.world import State
from isitright.packs.mcp.model import (
    FixedWorld,
    Interference,
    McpScenario,
    ServiceState,
    ToolCallError,
    render,
)
from isitright.packs.mcp.seen import CannotTell, shown_fields


@dataclass
class ServiceRuntime:
    """A world's service state plus the edits that act on it while it runs."""

    scenario: McpScenario
    service: ServiceState
    response_edits: tuple[ResponseEdit, ...] = ()
    timers: tuple[Timer, ...] = ()
    interferences: tuple[Interference, ...] = ()
    interference_check: Callable[[ServiceState], list[str]] | None = None
    """The validator of the hand-written world the interferences belong to, if it has one."""
    invalid: list[str] = field(default_factory=list)
    """Why this run cannot be judged: what the rules reject that a timer or an interference
    introduced, or a response of which it cannot be told whether it showed a timer's record."""
    declared_defaults: bool = True
    """Match timers and interferences on a call with its tool's declared argument defaults filled
    in. False is the rule before that, which replay uses only to say why an older recording no
    longer reproduces."""
    _state_keys: dict[str, str] = field(default_factory=dict)
    _successes: dict[str, int] = field(default_factory=dict)
    _fired: set[str] = field(default_factory=set)
    _response: Any = None
    """What the last successful call told the agent."""

    @staticmethod
    def for_world(
        scenario: McpScenario,
        world: World,
        interferences: tuple[Interference, ...] = (),
        *,
        fixed: FixedWorld | None = None,
        declared_defaults: bool = True,
    ) -> ServiceRuntime:
        return ServiceRuntime(
            scenario,
            scenario.layout.to_service(world.state),
            world.response_edits,
            world.timers,
            interferences,
            fixed.validate if fixed is not None else None,
            declared_defaults=declared_defaults,
            _state_keys=dict(world.state.keys),
        )

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        """Run one tool call; raises on a tool error. The response middleware applies on success."""
        tool = self.scenario.tool(name)
        if tool is None:
            raise ValueError(f"Tool '{name}' not found.")
        self._response = None
        result = tool.handler(self.service, arguments)
        first = self._successes.get(name, 0) == 0
        self._successes[name] = self._successes.get(name, 0) + 1
        result = self._edited(name, result, first)
        self._response = copy.deepcopy(result)
        return render(result)

    def _edited(self, name: str, result: Any, first: bool) -> Any:
        for edit in self.response_edits:
            if edit.tool == name and (first or not edit.first_only):
                result = apply_response_edit(edit, result)
        return result

    def before_call(self, name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        """Apply each change that must be in place before this call answers, because the answer
        would show its record for the first time; describe each. Call before `call`."""
        changes: list[dict[str, Any]] = []
        for timer in self.timers:
            trigger = timer.trigger
            if (
                timer.name in self._fired
                or not isinstance(trigger, RecordShown)
                or trigger.apply != "before"
            ):
                continue
            tool = self.scenario.tool(name)
            if tool is None or tool.writes:  # a write tool exposes nothing and is not run twice
                continue
            try:  # what the tool would answer, on a copy of the service
                answer = tool.handler(copy.deepcopy(self.service), copy.deepcopy(arguments))
                answer = self._edited(name, answer, self._successes.get(name, 0) == 0)
            except Exception:  # a call that fails shows nothing
                continue
            if self._shows(timer, trigger, name, answer) is not None:
                self._fire(timer, changes)
        return changes

    def _shows(
        self, timer: Timer, trigger: RecordShown, tool: str, response: Any
    ) -> frozenset[str] | None:
        try:
            return shown_fields(self.scenario.spec, tool, response, trigger.collection, trigger.key)
        except CannotTell as error:
            message = f"{timer.name}: {error}"
            if message not in self.invalid:
                self.invalid.append(message)
            return None

    def _fire(self, timer: Timer, changes: list[dict[str, Any]]) -> None:
        self._fired.add(timer.name)
        before = self.scenario.layout.from_service(self.service, self._state_keys)
        try:
            after = apply_edits(before, timer.edits)
        except EditError as error:
            # a composed world can remove what the timer was to change: the timer finds
            # nothing to act on, which the trace says; before 0.9 the run crashed here
            changes.append({"timer": timer.name, "not_applied": str(error)})
            return
        self.service = self.scenario.layout.to_service(after)
        self._mark(timer.name, self._assess(before), self._assess(after))
        changes.append(timer.record or {"edits": edits_to_json(timer.edits)})

    def after_call(self, name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        """Fire the timers and interferences a successful call sets off; describe each change.

        A problem the change introduces is added to ``invalid``. It is not part of the change
        record, which offline replay compares with the recorded one.

        An argument trigger and an interference are matched against the call as the tool executes
        it: an argument the call leaves out has the default the tool's input schema declares. The
        trace keeps what was sent. A `RecordShown` trigger looks at what `call` answered.
        """
        tool = self.scenario.tool(name)
        if tool is not None and self.declared_defaults:
            arguments = with_declared_defaults(tool.input_schema, arguments)
        changes: list[dict[str, Any]] = []
        for timer in self.timers:
            trigger = timer.trigger
            if timer.name in self._fired:
                continue
            if isinstance(trigger, RecordShown):
                if trigger.apply == "before" or self._response is None:
                    continue
                shown = self._shows(timer, trigger, name, self._response)
                if shown is None or not set(trigger.fields) <= shown:
                    continue
            elif not trigger.matches(name, arguments):
                continue
            self._fire(timer, changes)
        for interference in self.interferences:
            if interference.name not in self._fired and interference.when(
                self.service, name, arguments
            ):
                self._fired.add(interference.name)
                found = self._assess_interference()
                changes.append(interference.apply(self.service))
                self._mark(interference.name, found, self._assess_interference())
        return changes

    def _assess(self, state: State) -> Assessment:
        spec = self.scenario.spec
        return assess(spec.schema, spec.constraints, spec.python_constraints, state)

    def _assess_interference(self) -> Assessment:
        """A fixed world's validator returns strings: it has no identities to compare."""
        if self.interference_check is None:
            return Assessment()
        try:
            found = tuple(self.interference_check(copy.deepcopy(self.service)))
        except Exception as error:  # a validator that cannot decide is not a pass
            return Assessment(undecided=(f"validation raised {type(error).__name__}: {error}",))
        return Assessment(unlocated={"": found} if found else {})

    def _mark(self, change: str, before: Assessment, after: Assessment) -> None:
        """What the change introduced, or cannot be shown not to have: see `introduced`."""
        self.invalid.extend(f"{change}: {p}" for p in introduced(before, after))


def apply_response_edit(edit: ResponseEdit, result: Any) -> Any:
    """What the agent is told, given an edit. The state underneath is unchanged."""
    if edit.op == "empty_ack":
        return {}
    if edit.op == "error":
        raise ValueError(edit.declares or "the service reported an error")
    if not isinstance(result, dict) or edit.field is None:
        return result
    changed = copy.deepcopy(result)
    if edit.op == "drop_field":
        changed[edit.field] = [] if isinstance(changed.get(edit.field), list) else None
    elif edit.op == "reorder" and isinstance(changed.get(edit.field), list):
        changed[edit.field] = list(reversed(changed[edit.field]))
    return changed


class RuntimeCaller:
    """A `Caller` over a runtime that records the calls it makes, like the serve process."""

    def __init__(self, runtime: ServiceRuntime) -> None:
        self.runtime = runtime
        self.trace: list[dict[str, Any]] = []

    def __call__(self, tool: str, **arguments: Any) -> dict[str, Any]:
        self._record(self.runtime.before_call(tool, arguments))
        try:
            text = self.runtime.call(tool, arguments)
            is_error = False
        except Exception as error:
            text, is_error = str(error), True
        self.trace.append(
            {
                "index": len(self.trace),
                "name": tool,
                "arguments": arguments,
                "result": text,
                "is_error": is_error,
            }
        )
        if is_error:
            raise ToolCallError(text)
        self._record(self.runtime.after_call(tool, arguments))
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except ValueError:
            return {"text": text}
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    def _record(self, changes: list[dict[str, Any]]) -> None:
        for change in changes:
            self.trace.append(
                {
                    "index": len(self.trace),
                    "name": "__world_change__",
                    "arguments": change,
                    "result": "",
                    "is_error": False,
                }
            )
