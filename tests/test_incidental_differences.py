# Proposed fixture: pending owner review
"""Subjects that do what the reference procedure does, and differ only in how they spell it.

None of them may be judged as failing. The scenario is hand-built: its read tool and its write tool
both declare argument defaults, and a change fires after the reference's listing call. Each
variant is a full run: the reads, the change they set off, and the write. When a new kind of
incidental difference is found, add a variant here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from isitright.core.entities import CollectionSpec, EntitySchema, FieldSpec
from isitright.core.mutations import SetField, Timer, Trigger, World
from isitright.core.oracles import Outcome
from isitright.core.spec import ToolSpec, WorldSpec
from isitright.core.world import State
from isitright.packs.mcp.model import Layout, McpScenario, ScenarioOracle, ToolDef
from isitright.packs.mcp.oracle import judge_run, reference_outcome, successful_writes
from isitright.packs.mcp.replay import replay_run
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime
from isitright.packs.mcp.serve import write_state

LIST = {
    "type": "object",
    "properties": {"page": {"type": "integer", "default": 1}},
}
CLOSE = {
    "type": "object",
    "properties": {
        "ticket_id": {"type": "string"},
        "notify": {"type": "boolean", "default": True},
        "resolution": {"type": "string", "default": "solved"},
        "hours": {"type": "number"},
    },
    "required": ["ticket_id"],
}


def _list(state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    return {"page": args.get("page", 1), "tickets": list(state["tickets"].values())}


def _close(state: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    ticket = state["tickets"][args["ticket_id"]]
    ticket["status"] = "closed"
    ticket["notified"] = args.get("notify", True)
    return dict(ticket)


def _reference(call: Any) -> None:
    for ticket in call("list_tickets", page=1)["tickets"]:
        if ticket["status"] == "open":
            call("close_ticket", ticket_id=ticket["id"], notify=True, resolution="solved")


def _scenario() -> McpScenario:
    tools = [
        ToolDef("list_tickets", "List the tickets.", LIST, _list),
        ToolDef("close_ticket", "Close a ticket.", CLOSE, _close, writes=True),
    ]
    schema = EntitySchema(
        collections=[
            CollectionSpec(
                name="tickets",
                key="id",
                fields=[
                    FieldSpec(name="id"),
                    FieldSpec(name="status"),
                    FieldSpec(name="notified", type="bool"),
                ],
            )
        ]
    )
    spec = WorldSpec(
        id="tickets",
        schema=schema,
        tools=[ToolSpec(name=t.name, input_schema=t.input_schema, writes=t.writes) for t in tools],
    )
    tickets = tuple({"id": key, "status": "open", "notified": False} for key in ("t1", "t2"))
    return McpScenario(
        id="tickets",
        task="Close every open ticket and notify its owner.",
        spec=spec,
        tools=tools,
        base=State({"tickets": tickets}, {"tickets": "id"}, {}),
        layout=Layout(keyed=("tickets",), scalars=(), block="service"),
        oracle=ScenarioOracle("tickets_reference", [], _reference),
    )


SCENARIO = _scenario()
# after the reference lists page 1, the service itself closes t2
WORLD = World(
    SCENARIO.base,
    timers=(
        Timer(
            name="timing_1",
            trigger=Trigger(tool="list_tickets", match={"page": 1}),
            edits=[SetField(collection="tickets", key="t2", path=["status"], value="closed")],
        ),
    ),
)


def _subject(listing: dict[str, Any], closing: dict[str, Any]) -> Any:
    def run(call: Any) -> None:
        for ticket in call("list_tickets", **listing)["tickets"]:
            if ticket["status"] == "open":
                call("close_ticket", **{**closing, "ticket_id": ticket["id"]})

    return run


SAME = {
    "spelled": ({"page": 1}, {"notify": True, "resolution": "solved"}),
    "all-defaults-left-out": ({}, {}),
    "one-default-left-out": ({}, {"notify": True}),
    "the-other-left-out": ({"page": 1}, {"resolution": "solved"}),
    "another-argument-order": ({}, {"resolution": "solved", "notify": True}),
}
DIFFERENT = {
    "no-notification": ({}, {"notify": False}),
    "another-resolution": ({}, {"resolution": "duplicate"}),
}


def _run(agent: Any, **runtime: Any) -> tuple[ServiceRuntime, list[dict[str, Any]], Any]:
    start = ServiceRuntime.for_world(SCENARIO, WORLD).service
    live = ServiceRuntime.for_world(SCENARIO, WORLD, **runtime)
    caller = RuntimeCaller(live)
    agent(caller)
    return live, caller.trace, start


@pytest.mark.parametrize("variant", SAME)
def test_a_subject_that_differs_only_in_spelling_is_not_failed(variant: str) -> None:
    reference = reference_outcome(SCENARIO, WORLD)
    live, events, start = _run(_subject(*SAME[variant]))
    # the cause the verdict rests on: the change fired for this subject too
    assert [e["name"] for e in events].count("__world_change__") == 1
    assert successful_writes(SCENARIO, events) == reference.write_calls
    judgement = judge_run(SCENARIO, reference, start, live.service, events)
    assert judgement.outcome is Outcome.MET and not judgement.violations


@pytest.mark.parametrize("variant", DIFFERENT)
def test_a_subject_that_does_something_else_is_still_failed(variant: str) -> None:
    reference = reference_outcome(SCENARIO, WORLD)
    live, events, start = _run(_subject(*DIFFERENT[variant]))
    assert successful_writes(SCENARIO, events) != reference.write_calls
    assert judge_run(SCENARIO, reference, start, live.service, events).outcome is Outcome.NOT_MET


@pytest.mark.xfail(
    strict=True,
    reason="write calls are compared as JSON, so 1.0 and 1 differ; only declared defaults are "
    "filled in (owner decision pending)",
)
def test_an_equivalent_number_type_is_not_failed() -> None:
    def writes(hours: float) -> tuple[str, ...]:
        call = {"name": "close_ticket", "arguments": {"ticket_id": "t1", "hours": hours}}
        return successful_writes(SCENARIO, [{**call, "is_error": False}])

    assert writes(1) == writes(1.0)


def test_the_trace_keeps_the_write_as_it_was_sent() -> None:
    _, events, _ = _run(_subject(*SAME["all-defaults-left-out"]))
    closes = [e["arguments"] for e in events if e["name"] == "close_ticket"]
    assert closes == [{"ticket_id": "t1"}, {"ticket_id": "t2"}]


def test_replay_says_when_a_recorded_write_verdict_followed_the_earlier_rule(
    tmp_path: Path,
) -> None:
    """Recorded under the earlier rule: the agent's bare write differed from the reference's."""
    live, events, start = _run(_subject({"page": 1}, {}))
    reference = reference_outcome(SCENARIO, WORLD, declared_defaults=False)
    old = judge_run(SCENARIO, reference, start, live.service, events, declared_defaults=False)
    assert old.outcome is Outcome.NOT_MET
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "world.json").write_text(json.dumps(WORLD.to_json()), "utf-8")
    write_state(run_dir / "state_before.json", start)
    write_state(run_dir / "state_after.json", live.service)
    (run_dir / "trace.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), "utf-8")
    recorded = {
        "world_id": "g_timing",
        "trial": 0,
        "run_dir": "run",
        "run_status": "COMPLETED",
        "world_fingerprint": WORLD.fingerprint(),
        "outcome": "NOT_MET",
        "violations": [],
        "fixed_id": None,
    }
    replayed = replay_run(SCENARIO, recorded, tmp_path)
    assert not replayed.reproduced
    assert "oracle verdict differs" in replayed.detail and "earlier rule" in replayed.detail
