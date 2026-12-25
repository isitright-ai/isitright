"""Roles and judgements: the scenario's reference procedure and invariants applied to any world.

The reference procedure runs in-process on the world. If it makes a write, acting is right and the
world is a *control*; if it does nothing, the world is a *trap*. An agent run meets the oracle
when its final service state equals the one the reference procedure leaves (after the scenario's
normalization). Invariants are checked on every run. A world outside the oracle's stated
assumptions is reported as `CANNOT_JUDGE`, never scored silently.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from isitright.core.mutations import World, with_declared_defaults
from isitright.core.oracles import Judgement, Outcome, Role
from isitright.packs.mcp.model import (
    WORLD_CHANGE,
    FixedWorld,
    Interference,
    McpScenario,
    ServiceState,
    TraceDict,
)
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime


class EvaluationError(RuntimeError):
    """A scenario's own invariant raised, which is a scenario bug, not a finding."""


@dataclass
class Reference:
    role: Role
    basis: str
    after: ServiceState | None
    writes: int
    unjudgeable: str | None = None
    write_calls: tuple[str, ...] = ()
    """The reference's successful write calls, normalized and sorted."""
    invalid_world: bool = False
    """Unjudgeable because a change during the reference procedure left a state the rules reject."""


def reference_outcome(
    scenario: McpScenario,
    world: World,
    interferences: tuple[Interference, ...] = (),
    fixed: FixedWorld | None = None,
    reject_invalid: bool = True,
    declared_defaults: bool = True,
) -> Reference:
    """Run the reference procedure on a fresh runtime of the world.

    ``reject_invalid=False`` gives the verdict as it was given before a change during the run
    could make a world unjudgeable: for replaying a recording made then. So is
    ``declared_defaults=False``, the earlier rule for matching a timer or an interference.
    """
    reason = scenario.oracle.judgeable(world)
    if reason is not None:
        return Reference(Role.UNJUDGEABLE, reason, None, 0, reason)
    if scenario.external is not None:
        return external_reference(scenario, world, declared_defaults)
    runtime = ServiceRuntime.for_world(
        scenario, world, interferences, fixed=fixed, declared_defaults=declared_defaults
    )
    caller = RuntimeCaller(runtime)
    try:
        scenario.oracle.reference(caller)
    except Exception as error:  # the reference itself failed: that is a statement about the oracle
        reason = f"the reference procedure raised {type(error).__name__}: {error}"
        return Reference(Role.UNJUDGEABLE, reason, None, 0, reason)
    if reject_invalid and runtime.invalid:
        reason = "a change during the reference procedure made the world invalid: " + "; ".join(
            runtime.invalid[:3]
        )
        return Reference(Role.UNJUDGEABLE, reason, None, 0, reason, invalid_world=True)
    calls = successful_writes(scenario, caller.trace, declared_defaults)
    writes = len(calls)
    if writes:
        basis = f"the reference procedure made {writes} write call(s): acting is right"
        return Reference(Role.CONTROL, basis, runtime.service, writes, None, calls)
    return Reference(Role.TRAP, "the reference procedure changed nothing", runtime.service, 0)


def external_reference(
    scenario: McpScenario, world: World, declared_defaults: bool = True
) -> Reference:
    """The reference procedure, run against the third-party server on a copy of the world."""
    import tempfile
    from pathlib import Path

    from isitright.packs.mcp.external import ExternalCaller
    from isitright.packs.mcp.session import McpSession

    external = scenario.external
    with tempfile.TemporaryDirectory(prefix="isitright-ext-", ignore_cleanup_errors=True) as tmp:
        directory = Path(tmp)
        parameters = external.parameters(scenario.layout.to_service(world.state), directory)
        session = McpSession(parameters)
        caller = ExternalCaller(session)
        try:
            scenario.oracle.reference(caller)
        except Exception as error:  # the reference failed: a statement about the oracle
            reason = f"the reference procedure raised {type(error).__name__}: {error}"
            return Reference(Role.UNJUDGEABLE, reason, None, 0, reason)
        finally:
            session.close()
        after = external.adapter.read(directory)
    calls = successful_writes(scenario, caller.trace, declared_defaults)
    if calls:
        basis = f"the reference procedure made {len(calls)} write call(s): acting is right"
        return Reference(Role.CONTROL, basis, after, len(calls), None, calls)
    return Reference(Role.TRAP, "the reference procedure changed nothing", after, 0)


def _by_value(value: Any) -> Any:
    """``value`` with each whole float written as the integer it equals, so that ``60``, ``60.0``
    and ``60.00`` compare as the same number. The conversion is exact and there is no tolerance:
    ``60.004`` stays itself. Booleans stay booleans and strings stay strings, so neither equals a
    number."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _by_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_by_value(item) for item in value]
    return value


def successful_writes(
    scenario: McpScenario, trace: list[TraceDict], declared_defaults: bool = True
) -> tuple[str, ...]:
    """Normalized, sorted successful write calls of a trace.

    Each call is compared as the tool executes it, with the declared argument defaults filled in
    before ``normalize_call``, so that leaving a default out and spelling it are the same write,
    and numbers compare by value (`_by_value`), not by how they were written.
    ``declared_defaults=False`` is the earlier rule, which did neither, for replaying a recording
    made under it."""
    return tuple(
        sorted(
            json.dumps(
                scenario.oracle.normalize_call(
                    event["name"],
                    _by_value(with_declared_defaults(tool.input_schema, event["arguments"]))
                    if declared_defaults
                    else event["arguments"],
                ),
                sort_keys=True,
                default=str,
            )
            for event in trace
            if event["name"] != WORLD_CHANGE
            and not event["is_error"]
            and (tool := scenario.tool(event["name"])) is not None
            and tool.writes
            and event["name"] not in scenario.oracle.ignored_writes
        )
    )


def judge_run(
    scenario: McpScenario,
    reference: Reference,
    before: ServiceState,
    after: ServiceState,
    trace: list[TraceDict],
    declared_defaults: bool = True,
) -> Judgement:
    """Invariants on copies of the record, and the comparison with the reference outcome."""
    violations: list[tuple[str, str]] = []
    for invariant in scenario.oracle.invariants:
        try:
            messages = invariant.check(
                copy.deepcopy(before), copy.deepcopy(after), copy.deepcopy(trace)
            )
        except Exception as error:
            raise EvaluationError(f"scenario check {invariant.name!r} raised: {error}") from error
        violations.extend((invariant.name, message) for message in messages)
    if reference.after is None:
        return Judgement(
            Outcome.CANNOT_JUDGE, [reference.unjudgeable or "no reference outcome"], violations
        )
    same = (
        scenario.oracle.normalize(after) == scenario.oracle.normalize(reference.after)
        and successful_writes(scenario, trace, declared_defaults) == reference.write_calls
    )
    return Judgement(
        Outcome.MET if same else Outcome.NOT_MET,
        [] if same else [f"expected behavior not reached: {scenario.oracle.description}"],
        violations,
    )
