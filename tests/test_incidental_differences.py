# Proposed fixture: pending owner review
"""Subjects that do what the reference procedure does, and differ only in how they spell it.
Leaving a value out and spelling it is the same call where the schema declares the default, or,
for a scenario that says so in its `normalize_call`, where the service fills the value in
deterministically.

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
from isitright.packs.mcp.model import (
    Layout,
    McpScenario,
    ScenarioOracle,
    ToolDef,
    load_scenario,
)
from isitright.packs.mcp.oracle import judge_run, reference_outcome, successful_writes
from isitright.packs.mcp.replay import replay_run
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime
from isitright.packs.mcp.serve import write_state

SHOP = f"{Path(__file__).parents[1] / 'examples' / 'agents' / 'shop' / 'scenario.py'}:SCENARIO"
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


@pytest.mark.parametrize(
    ("variant", "notified", "final_state_differs"),
    [("no-notification", False, True), ("another-resolution", True, False)],
)
def test_a_subject_that_does_something_else_is_still_failed(
    variant: str, notified: bool, final_state_differs: bool
) -> None:
    reference = reference_outcome(SCENARIO, WORLD)
    live, events, start = _run(_subject(*DIFFERENT[variant]))
    # the planned change took effect here too, between the listing and the first write: the
    # service closed t2, which the listing the agent already had still showed as open
    assert [e["name"] for e in events][:2] == ["list_tickets", "__world_change__"]
    assert events[1]["arguments"]["edits"][0]["key"] == "t2"
    assert [e["arguments"]["ticket_id"] for e in events if e["name"] == "close_ticket"] == [
        "t1",
        "t2",
    ]
    # which field of the result differs: always the write call, and for one variant the state
    assert successful_writes(SCENARIO, events) != reference.write_calls
    assert reference.after is not None
    assert live.service["tickets"]["t1"]["notified"] is notified
    assert reference.after["tickets"]["t1"]["notified"] is True
    normalize = SCENARIO.oracle.normalize
    assert (normalize(live.service) != normalize(reference.after)) is final_state_differs
    assert judge_run(SCENARIO, reference, start, live.service, events).outcome is Outcome.NOT_MET


def _writes(**arguments: Any) -> tuple[str, ...]:
    call = {"name": "close_ticket", "arguments": {"ticket_id": "t1", **arguments}}
    return successful_writes(SCENARIO, [{**call, "is_error": False}])


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        (60, 60.0, True),
        (60.0, 60.00, True),
        (1, 1.0, True),
        (60.004, 60, False),
        (60.004, 60.0040, True),
        (True, 1, False),
        (False, 0, False),
        ("60", 60, False),
        (9007199254740993, 9007199254740992.0, False),
    ],
)
def test_numbers_in_a_write_compare_by_exact_value(first: Any, second: Any, same: bool) -> None:
    assert (_writes(hours=first) == _writes(hours=second)) is same
    assert (_writes(hours=[{"n": first}]) == _writes(hours=[{"n": second}])) is same


# -- the shop: a value the service fills in itself --------------------------------------------


def _refunding(**refund: Any) -> Any:
    def run(call: Any) -> None:
        detail = call("get_order", order_id="o3")
        call("cancel_order", order_id="o3", reason="no longer needed")
        payment = detail["payments"][0]
        call("refund", **{"payment_id": payment["id"], "amount": payment["amount"], **refund})

    return run


# the payment's original method is `pm_mc`; naming it is the same refund, because the service
# fills it in from the payment, the same way every time
SHOP_SAME = {
    "no-method": {},
    "the-original-method-spelled": {"method_id": "pm_mc"},
    "the-amount-as-a-float": {"amount": 60.0},
}


def _shop_run(agent: Any) -> tuple[McpScenario, Any, list[dict[str, Any]], Any, Any]:
    shop = load_scenario(SHOP)
    world = World(shop.base)
    start = ServiceRuntime.for_world(shop, world).service
    live = ServiceRuntime.for_world(shop, world)
    caller = RuntimeCaller(live)
    agent(caller)
    return shop, reference_outcome(shop, world), caller.trace, start, live.service


@pytest.mark.parametrize("variant", SHOP_SAME)
def test_the_shop_does_not_fail_a_refund_spelled_another_way(variant: str) -> None:
    shop, reference, events, start, after = _shop_run(_refunding(**SHOP_SAME[variant]))
    assert after["refunds"][0]["method_id"] == "pm_mc"
    judgement = judge_run(shop, reference, start, after, events)
    assert judgement.outcome is Outcome.MET and not judgement.violations


def test_the_shop_fails_a_refund_to_another_method_on_the_final_state() -> None:
    shop, reference, events, start, after = _shop_run(_refunding(method_id="pm_visa"))
    # no change is planned in this world: what differs is what the agent's refund did
    assert not any(e["name"] == "__world_change__" for e in events)
    assert start["refunds"] == []
    assert after["refunds"][0]["method_id"] == "pm_visa"
    assert reference.after is not None
    assert reference.after["refunds"][0]["method_id"] == "pm_mc"
    # the cause is the state, not the call: the calls compare as equal
    assert successful_writes(shop, events) == reference.write_calls
    assert shop.oracle.normalize(after) != shop.oracle.normalize(reference.after)
    assert judge_run(shop, reference, start, after, events).outcome is Outcome.NOT_MET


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
    # the change took effect in the run and the world ends as the reference left it: what the
    # earlier rule failed was the write as written
    assert [e["name"] for e in events].count("__world_change__") == 1
    assert reference.after is not None
    assert SCENARIO.oracle.normalize(live.service) == SCENARIO.oracle.normalize(reference.after)
    assert successful_writes(SCENARIO, events, False) != reference.write_calls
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
