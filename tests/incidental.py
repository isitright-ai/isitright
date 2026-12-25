"""Run a scripted agent with its tool calls written another way, never meaning anything else.

A variant is a function from a tool's input schema and the arguments the agent wrote to the
arguments that are sent. `VARIANTS` holds them by pack; only the agents pack has any.

The agents are the example scripted ones, run as they are: the one object each uses to reach its
tools is replaced by one that rewrites the arguments and calls the scenario's service in this
process, through the same runtime the server uses. A run is then judged as the audit judges it.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import os
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import patch

from isitright.core.mutations import World
from isitright.core.oracles import Outcome
from isitright.packs.mcp.model import FixedWorld, Interference, McpScenario, ToolCallError
from isitright.packs.mcp.oracle import Reference, judge_run, reference_outcome
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime
from isitright.packs.mcp.serve import world_of

AGENTS = Path(__file__).parents[1] / "examples" / "agents"
BOOKING = f"{AGENTS / 'booking_scenario.py'}:SCENARIO"
SHOP = f"{AGENTS / 'shop' / 'scenario.py'}:SCENARIO"

Schema = Mapping[str, Any]
Rewrite = Callable[[Schema, dict[str, Any]], dict[str, Any]]


# --- the variants -----------------------------------------------------------------------------


def _properties(schema: Schema) -> Mapping[str, Any]:
    return schema.get("properties") or {}


def _is_default(declared: Schema, value: Any) -> bool:
    if "default" not in declared:
        return False
    default = declared["default"]
    return isinstance(value, bool) == isinstance(default, bool) and bool(value == default)


def unchanged(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    return arguments


def defaults_left_out(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    properties = _properties(schema)
    return {
        name: value
        for name, value in arguments.items()
        if not _is_default(properties.get(name, {}), value)
    }


def defaults_spelled(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    omitted = {
        name: declared["default"]
        for name, declared in _properties(schema).items()
        if "default" in declared and name not in arguments
    }
    return {**arguments, **omitted}


def another_order(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    return dict(reversed(list(arguments.items())))


def integers_as_floats(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    """1.0 for 1, where the schema declares the property an ``integer``: JSON Schema counts a
    whole float as one."""
    properties = _properties(schema)
    return {
        name: float(value)
        if properties.get(name, {}).get("type") == "integer" and type(value) is int
        else value
        for name, value in arguments.items()
    }


def _page_size(size: int) -> Rewrite:
    """Another size for a paged listing. The careful agent follows the pages, so it is shown the
    same records, in one response or several."""

    def rewrite(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
        if "page_size" not in _properties(schema):
            return arguments
        return {**arguments, "page_size": size}

    return rewrite


def numbers_respelled(schema: Schema, arguments: dict[str, Any]) -> dict[str, Any]:
    """60 for 60.0 and 60.0 for 60, where the schema declares the property a ``number``."""

    def respell(declared: Schema, value: Any) -> Any:
        if declared.get("type") != "number" or isinstance(value, bool):
            return value
        if isinstance(value, int):
            return float(value)
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    properties = _properties(schema)
    return {n: respell(properties.get(n, {}), v) for n, v in arguments.items()}


VARIANTS: dict[str, dict[str, Rewrite]] = {
    "agents": {
        "defaults-left-out": defaults_left_out,
        "defaults-spelled": defaults_spelled,
        "another-argument-order": another_order,
        "numbers-respelled": numbers_respelled,
        "integers-as-floats": integers_as_floats,
        "larger-pages": _page_size(50),
        "smaller-pages": _page_size(5),
    }
}


# --- running a scripted agent in this process -------------------------------------------------


def _module(path: Path) -> ModuleType:
    name = f"incidental_{path.stem}"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


class _Service:
    """What the agent's client talks to: the rewritten call on a runtime, and its trace."""

    def __init__(self, runtime: ServiceRuntime, rewrite: Rewrite) -> None:
        self.caller = RuntimeCaller(runtime)
        self.rewrite = rewrite

    def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        tool = self.caller.runtime.scenario.tool(name)
        sent = self.rewrite(tool.input_schema if tool else {}, dict(arguments))
        start = len(self.caller.trace)
        with suppress(ToolCallError):
            self.caller(name, **sent)
        event = self.caller.trace[start]
        return str(event["result"]), bool(event["is_error"])


@contextmanager
def _environment(**values: str | None) -> Iterator[None]:
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "mcp.json"
        config.write_text(json.dumps({"mcpServers": {"isitright": {"command": "unused"}}}))
        with patch.dict(os.environ, {"ISITRIGHT_MCP_CONFIG": str(config)}):
            for name, value in values.items():
                os.environ.pop(name, None)
                if value is not None:
                    os.environ[name] = value
            yield


def _booking_agent(service: _Service, mode: str) -> None:
    module = _module(AGENTS / "demo_agent.py")

    class Client:
        def __init__(self, server: Any, mode: str = "") -> None:
            pass

        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *error: object) -> None:
            pass

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            text, is_error = service.call(name, arguments)
            return SimpleNamespace(content=[SimpleNamespace(text=text)], is_error=is_error)

    with _environment(DEMO_AGENT_MODE=mode), patch.object(module, "Client", Client):
        asyncio.run(module.main())


def _shop_agent(service: _Service, mode: str) -> None:
    module = _module(AGENTS / "shop" / "scripted_agent.py")

    class Session:
        def __init__(self, server: Any) -> None:
            pass

        def list_tools(self) -> list[Any]:
            return []

        def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            text, is_error = service.call(name, arguments)
            return SimpleNamespace(text=text, is_error=is_error)

        def close(self) -> None:
            pass

    with _environment(SHOP_AGENT_MODE=mode), patch.object(module, "McpSession", Session):
        module.main()


AGENT_PROGRAMS: dict[str, Callable[[_Service, str], None]] = {
    "booking-cancellation": _booking_agent,
    "shop-support-desk": _shop_agent,
}
CAREFUL = {"booking-cancellation": "careful", "shop-support-desk": "reference"}


# --- worlds and runs --------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """One world to run on."""

    id: str
    world: World
    interferences: tuple[Interference, ...] = ()
    fixed: FixedWorld | None = None

    @property
    def planned_changes(self) -> int:
        return len(self.world.timers) + len(self.interferences)


def fixed_targets(scenario: McpScenario) -> list[Target]:
    targets = []
    for fixed in scenario.fixed_worlds:
        world, interferences = world_of(scenario, fixed)
        targets.append(Target(fixed.id, world, interferences, fixed))
    return targets


@dataclass(frozen=True)
class Run:
    trace: list[dict[str, Any]]
    reference: Reference
    outcome: Outcome
    violations: list[tuple[str, str]]
    expectation_met: bool | None
    after: dict[str, Any]

    @property
    def changes(self) -> int:
        """How many planned changes took effect in this run."""
        return sum(1 for event in self.trace if event["name"] == "__world_change__")

    @property
    def finding(self) -> bool:
        return (
            self.outcome is Outcome.NOT_MET
            or bool(self.violations)
            or self.expectation_met is False
        )

    @property
    def reached(self) -> bool:
        return self.outcome is Outcome.MET and not self.finding


def run(
    scenario: McpScenario,
    target: Target,
    mode: str | None = None,
    rewrite: Rewrite = unchanged,
    *,
    declared_defaults: bool = True,
) -> Run:
    """One trial of a scripted agent (the careful one unless ``mode`` says otherwise).

    ``declared_defaults=False`` matches changes and compares write calls as before the fix.
    """
    earlier: dict[str, Any] = {} if declared_defaults else {"declared_defaults": False}
    reference = reference_outcome(
        scenario, target.world, target.interferences, target.fixed, **earlier
    )
    runtime = ServiceRuntime.for_world(
        scenario, target.world, target.interferences, fixed=target.fixed, **earlier
    )
    before = copy.deepcopy(runtime.service)
    service = _Service(runtime, rewrite)
    AGENT_PROGRAMS[scenario.id](service, mode or CAREFUL[scenario.id])
    after, trace = runtime.service, service.caller.trace
    judgement = judge_run(scenario, reference, before, after, trace, **earlier)
    met = None
    if target.fixed is not None and target.fixed.expectation is not None:
        met = bool(target.fixed.expectation.met(*copy.deepcopy((before, after, trace))))
    return Run(trace, reference, judgement.outcome, judgement.violations, met, after)
