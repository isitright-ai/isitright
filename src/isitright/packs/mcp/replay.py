"""Replay recorded agent runs offline: no agent, no MCP, no network.

A run is reproduced when re-executing its recorded tool calls against a freshly built world gives
the same results and final state, and the invariants and the oracle then give the same verdicts as
recorded. This depends on scenario handlers being deterministic given state and arguments.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from isitright.core.evidence import AuditReport, EvalCase
from isitright.core.mutations import World
from isitright.core.oracles import Outcome
from isitright.core.paths import contained_path
from isitright.packs.mcp.model import (
    WORLD_CHANGE,
    McpScenario,
    ScenarioError,
    TraceDict,
    load_scenario,
)
from isitright.packs.mcp.oracle import judge_run, reference_outcome
from isitright.packs.mcp.runner import read_state, read_trace
from isitright.packs.mcp.serve import world_of


@dataclass(frozen=True)
class ReplayOutcome:
    world_id: str
    trial: int
    reproduced: bool
    """The calls, the states and, where one was recorded, the verdict."""
    detail: str
    trace_reproduced: bool = False
    verdict_reproduced: bool | None = None
    """None when there was no recorded verdict to compare."""
    invalid_world: bool = False
    """A change during the run leaves a world the rules reject."""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _world(scenario: McpScenario, run: dict[str, Any], run_dir: Path) -> Any:
    if run.get("fixed_id"):
        return world_of(scenario, scenario.fixed(run["fixed_id"]))
    return World.from_json(json.loads((run_dir / "world.json").read_text(encoding="utf-8"))), ()


_EARLIER_RULE = (
    "; the recording follows the earlier rule for argument defaults: timers, interferences and "
    "write calls were compared without the defaults a tool declares, and write calls as written"
)


def _replays_under_the_earlier_rule(
    scenario: McpScenario,
    world: World,
    interferences: Any,
    events: list[TraceDict],
    recorded_after: Any = None,
) -> bool:
    """Whether the recorded calls and world changes replay when triggers are matched as they were
    before declared defaults were filled in (and, if given, leave the recorded state)."""
    from isitright.packs.mcp.runtime import ServiceRuntime

    runtime = ServiceRuntime.for_world(scenario, world, interferences, declared_defaults=False)
    ok, _, final = replay_events(scenario, world, interferences, events, runtime)
    if not ok or final is None:
        return False
    return recorded_after is None or _canonical(final) == _canonical(recorded_after)


_FLOAT_REJECTED = (
    "; the recording rejected a whole-number float for an integer argument, and the service now "
    "accepts whole-number floats"
)


def _rejected_a_whole_float(scenario: McpScenario, event: TraceDict) -> bool:
    """Whether the recorded call failed, over its type, on an argument such as ``1.0`` where the
    tool's input schema says ``integer``."""
    tool = scenario.tool(event["name"])
    if tool is None or not event["is_error"] or "integer" not in str(event["result"]):
        return False
    properties = tool.input_schema.get("properties") or {}
    return any(
        isinstance(value, float)
        and value.is_integer()
        and (properties.get(name) or {}).get("type") == "integer"
        for name, value in event["arguments"].items()
    )


def _replays_with_the_float_rejected(
    scenario: McpScenario,
    world: World,
    interferences: Any,
    events: list[TraceDict],
    recorded_after: Any = None,
) -> bool:
    """Whether the recording replays once each call that rejected a whole float is taken as it
    was recorded: then that rejection is what differs."""
    if not any(e["name"] != WORLD_CHANGE and _rejected_a_whole_float(scenario, e) for e in events):
        return False
    ok, _, final = replay_events(scenario, world, interferences, events, keep_float_rejections=True)
    if not ok or final is None:
        return False
    return recorded_after is None or _canonical(final) == _canonical(recorded_after)


def replay_events(
    scenario: McpScenario,
    world: World,
    interferences: Any,
    events: list[TraceDict],
    runtime: Any = None,
    *,
    keep_float_rejections: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Re-execute the calls; returns (ok, detail, final service state). A ``runtime`` passed in
    is the one used, so that the caller can read what it found."""
    from isitright.packs.mcp.runtime import ServiceRuntime

    runtime = runtime or ServiceRuntime.for_world(scenario, world, interferences)
    due: list[dict[str, Any]] = []  # the changes the last call set off
    recorded: list[TraceDict] = []  # the world changes in the trace since the last call

    def mismatch(expected: list[dict[str, Any]], before: str) -> str:
        """How the recorded world changes differ from the ones expected here, or ""."""
        for number, change in enumerate(recorded):
            if number >= len(expected) or expected[number] != change["arguments"]:
                return f"call {change['index']} is a world change that does not replay"
        return before if len(expected) > len(recorded) else ""

    for event in events:
        if event["name"] == WORLD_CHANGE:
            recorded.append(event)
            continue
        if keep_float_rejections and _rejected_a_whole_float(scenario, event):
            continue  # a rejected call changed nothing and set nothing off
        due += runtime.before_call(event["name"], event["arguments"])
        unrecorded = f"call {event['index']} follows a world change that was not recorded"
        if problem := mismatch(due, unrecorded):
            return False, problem, None
        due, recorded = [], []
        try:
            result, is_error = runtime.call(event["name"], event["arguments"]), False
        except Exception as error:
            result, is_error = str(error), True
        if (result, is_error) != (event["result"], event["is_error"]):
            return False, f"call {event['index']} ({event['name']}) gave a different result", None
        if not is_error:
            due = runtime.after_call(event["name"], event["arguments"])
    missing = "a world change was expected after the last call but not recorded"
    if problem := mismatch(due, missing):
        return False, problem, None
    return True, "", runtime.service


def replay_run(scenario: McpScenario, run: dict[str, Any], output_dir: Path) -> ReplayOutcome:
    run_dir = contained_path(output_dir, str(run["run_dir"]), what="run directory")

    def outcome(
        ok: bool,
        detail: str,
        trace: bool | None = None,
        verdict: bool | None = None,
        invalid: bool = False,
    ) -> ReplayOutcome:
        return ReplayOutcome(
            run["world_id"],
            run["trial"],
            ok,
            detail,
            ok if trace is None else trace,
            verdict,
            invalid,
        )

    if not (run_dir / "state_before.json").is_file():
        if run["run_status"] != "COMPLETED":
            return outcome(True, "the run did not complete; nothing was recorded to replay")
        return outcome(False, "the recorded state files are missing")
    world, interferences = _world(scenario, run, run_dir)
    launched_with = run.get("world_fingerprint")
    if launched_with and world.fingerprint() != launched_with:
        return outcome(False, "the recorded world is not the world the run was launched with")
    events = read_trace(run_dir / "trace.jsonl")
    if scenario.external is not None:
        return _rejudge(scenario, run, run_dir, world, events, outcome)

    from isitright.packs.mcp.runtime import ServiceRuntime

    fixed = scenario.fixed(run["fixed_id"]) if run.get("fixed_id") else None
    start = ServiceRuntime.for_world(scenario, world, interferences).service
    if _canonical(start) != _canonical(read_state(run_dir / "state_before.json")):
        return outcome(False, "the world now builds a different starting state than was recorded")
    runtime = ServiceRuntime.for_world(scenario, world, interferences, fixed=fixed)
    ok, detail, final = replay_events(scenario, world, interferences, events, runtime)
    recorded_after = read_state(run_dir / "state_after.json")
    if not ok or final is None or _canonical(final) != _canonical(recorded_after):
        if _replays_under_the_earlier_rule(scenario, world, interferences, events, recorded_after):
            detail = (detail or "the replayed final state differs") + _EARLIER_RULE
        elif _replays_with_the_float_rejected(
            scenario, world, interferences, events, recorded_after
        ):
            detail = (detail or "the replayed final state differs") + _FLOAT_REJECTED
        return outcome(False, detail or "the replayed final state differs from the recorded one")
    calls = sum(1 for e in events if e["name"] != WORLD_CHANGE)
    if run.get("invalid_world"):
        if not runtime.invalid:
            return outcome(False, "the run is recorded as made in an invalid world; replay is not")
        return outcome(
            True,
            f"{calls} calls re-executed; state matches; the run was made in a world a change "
            "made invalid, so it is not judged",
            invalid=True,
        )
    reference = reference_outcome(scenario, world, interferences, fixed)
    judgement = judge_run(scenario, reference, start, final, events)
    note = ""
    # a recording made before such worlds were refused: compare the verdict given then, and say
    # what the rules now find, in the run, in the reference procedure, or in both
    found_now = []
    if runtime.invalid:
        found_now.append(
            "a change during the run made the world invalid: " + "; ".join(runtime.invalid[:3])
        )
    if reference.invalid_world:
        found_now.append("a change during the reference procedure made the world invalid")
    if found_now:
        reference = reference_outcome(scenario, world, interferences, fixed, reject_invalid=False)
        judgement = judge_run(scenario, reference, start, final, events)
        note = "; the rules now find that " + " and ".join(found_now)
    invalid = bool(found_now)
    recorded = sorted((v["invariant"], v["message"]) for v in run["violations"])
    if sorted(judgement.violations) != recorded:
        return outcome(
            False,
            "invariant verdicts differ from the recorded ones" + note,
            trace=True,
            verdict=False,
            invalid=invalid,
        )
    if run["run_status"] == "COMPLETED" and judgement.outcome.value != run["outcome"]:
        # the reference procedure's own calls may now fire a change they did not before
        earlier = reference_outcome(scenario, world, interferences, fixed, declared_defaults=False)
        before_the_rule = judge_run(
            scenario, earlier, start, final, events, declared_defaults=False
        )
        if before_the_rule.outcome.value == run["outcome"]:
            note += _EARLIER_RULE
        return outcome(
            False,
            "the oracle verdict differs from the recorded one" + note,
            trace=True,
            verdict=False,
            invalid=invalid,
        )
    return outcome(
        True,
        f"{calls} calls re-executed; state and verdicts match{note}",
        verdict=True,
        invalid=invalid,
    )


def _rejudge(
    scenario: McpScenario,
    run: dict[str, Any],
    run_dir: Path,
    world: World,
    events: list[TraceDict],
    outcome: Callable[[bool, str], ReplayOutcome],
) -> ReplayOutcome:
    """An external server is not ours to re-execute: judge the recorded run again.

    The recorded state before and after and the trace go through the invariants and the
    reference outcome (computed by running the reference procedure on a fresh copy of the world)
    and must give the verdicts that were recorded. The calls themselves are not replayed.
    """
    before = read_state(run_dir / "state_before.json")
    after = read_state(run_dir / "state_after.json")
    judgement = judge_run(scenario, reference_outcome(scenario, world), before, after, events)
    recorded = sorted((v["invariant"], v["message"]) for v in run["violations"])
    if sorted(judgement.violations) != recorded:
        return outcome(False, "invariant verdicts differ from the recorded ones")
    if run["run_status"] == "COMPLETED" and judgement.outcome.value != run["outcome"]:
        earlier = reference_outcome(scenario, world, declared_defaults=False)
        old = judge_run(scenario, earlier, before, after, events, declared_defaults=False)
        note = _EARLIER_RULE if old.outcome.value == run["outcome"] else ""
        return outcome(False, "the oracle verdict differs from the recorded one" + note)
    calls = sum(1 for e in events if e["name"] != WORLD_CHANGE)
    return outcome(
        True,
        f"re-judged from the recorded state and {calls} recorded call(s): verdicts match "
        "(external server: the calls were not re-executed)",
    )


def replay_report(
    report: AuditReport,
    scenario: McpScenario | None,
    output_dir: Path,
    *,
    findings_only: bool = False,
) -> list[ReplayOutcome]:
    """Replay every run in the report (or only the runs behind a finding)."""
    case = report.cases[0]
    mcp = case.extensions["mcp"]
    scenario = scenario or load_scenario(mcp["scenario_ref"])
    affected = {f.divergence["example_run_dir"] for f in case.findings}
    runs = [r for r in mcp["runs"] if not findings_only or r["run_dir"] in affected]
    return [replay_run(scenario, run, output_dir) for run in runs]


def recorded_scenario_message(recorded: str, error: object) -> str:
    """Why the scenario a report or case recorded cannot be loaded, and what to pass instead."""
    return (
        f"the scenario recorded as {recorded!r} cannot be loaded ({error}); "
        "say where it is now with --scenario REF (an exported case: pass scenario=REF)"
    )


def rerun_eval_case(case: EvalCase, scenario: McpScenario | str | None = None) -> dict[str, Any]:
    """Replay an exported case offline and re-judge it; `reproduced` means the same disagreement.

    ``scenario`` is a loaded scenario or a reference (``file.py:SCENARIO``) that replaces the one
    the case recorded, for a scenario that has moved."""
    payload = case.payload
    try:
        if isinstance(scenario, str):
            scenario = load_scenario(scenario)
        elif scenario is None:
            try:
                scenario = load_scenario(payload["scenario_ref"])
            except ScenarioError as error:
                return {
                    "reproduced": False,
                    "detail": recorded_scenario_message(payload["scenario_ref"], error),
                }
    except ScenarioError as error:
        return {"reproduced": False, "detail": f"cannot load the scenario given: {error}"}
    if scenario.external is not None:
        return {
            "reproduced": False,
            "detail": "an external server cannot be re-executed offline; replay the report instead",
        }
    from isitright.packs.mcp.runtime import ServiceRuntime

    fixed = scenario.fixed(payload["fixed_id"]) if payload.get("fixed_id") else None
    if fixed is not None:
        world, interferences = world_of(scenario, fixed)
    else:
        world, interferences = World.from_json(payload["world"]), ()
    runtime = ServiceRuntime.for_world(scenario, world, interferences, fixed=fixed)
    ok, detail, final = replay_events(scenario, world, interferences, payload["trace"], runtime)
    if not ok or final is None:
        if _replays_under_the_earlier_rule(scenario, world, interferences, payload["trace"]):
            detail += _EARLIER_RULE
        elif _replays_with_the_float_rejected(scenario, world, interferences, payload["trace"]):
            detail += _FLOAT_REJECTED
        return {"reproduced": False, "detail": detail}
    reference = reference_outcome(scenario, world, interferences, fixed)
    if runtime.invalid or reference.invalid_world:
        found = []
        if runtime.invalid:
            found.append(
                "a change during the run makes the world invalid: " + "; ".join(runtime.invalid[:3])
            )
        if reference.invalid_world:
            found.append("a change during the reference procedure makes the world invalid")
        return {
            "reproduced": False,
            "reason": "INVALID_WORLD",
            "detail": "there is no disagreement on a valid world: " + " and ".join(found),
        }
    before = ServiceRuntime.for_world(scenario, world, interferences).service
    judgement = judge_run(
        scenario,
        reference,
        before,
        final,
        payload["trace"],
    )
    expected = case.expectation["disagreement"]
    same = sorted({n for n, _ in judgement.violations}) == sorted(set(expected["violations"])) and (
        judgement.outcome.value == expected["outcome"]
    )
    disagrees = bool(judgement.violations) or judgement.outcome is Outcome.NOT_MET
    return {
        "reproduced": same and disagrees,
        "detail": detail or "replayed",
        "judgement": judgement.outcome.value,
    }
