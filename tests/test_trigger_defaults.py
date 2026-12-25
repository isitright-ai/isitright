# Proposed fixture: pending owner review
"""A change during a run is matched against the call as the tool executes it.

A tool's input schema may declare defaults. `list_orders(customer_id="c1")` and
`list_orders(customer_id="c1", page=1, page_size=10)` are then the same call, and a change that
fires after one fires after the other. Before, the literal arguments were compared, so a change the
reference procedure saw never happened to an agent that relied on the defaults.
"""

from __future__ import annotations

import copy
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp.client.stdio import StdioServerParameters

from isitright.core.evidence import EvalCase
from isitright.core.families.other import Timing
from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import (
    SetField,
    Timer,
    Trigger,
    World,
    with_declared_defaults,
)
from isitright.core.oracles import Outcome, Role
from isitright.packs.mcp.model import Interference, McpScenario, load_scenario
from isitright.packs.mcp.oracle import judge_run, reference_outcome, successful_writes
from isitright.packs.mcp.replay import read_trace, replay_events, replay_run, rerun_eval_case
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime
from isitright.packs.mcp.serve import write_state
from isitright.packs.mcp.session import McpSession

SHOP = Path(__file__).parents[1] / "examples" / "agents" / "shop"
REF = f"{SHOP / 'scenario.py'}:SCENARIO"
SPELLED = {"customer_id": "c1", "page": 1, "page_size": 10}
SCHEMA = {
    "type": "object",
    "properties": {
        "customer_id": {"type": "string"},
        "page": {"type": "integer", "default": 1},
        "page_size": {"type": "integer", "default": 10},
    },
}


@pytest.fixture(scope="module")
def shop() -> McpScenario:
    return load_scenario(REF)


def with_timer(scenario: McpScenario, order: str = "o2", status: str = "cancelled") -> World:
    """The shop's baseline with one change that fires after the reference's own listing call."""
    timer = Timer(
        name="timing_1",
        trigger=Trigger(tool="list_orders", match=dict(SPELLED)),
        edits=[SetField(collection="orders", key=order, path=["status"], value=status)],
    )
    return World(scenario.base, timers=(timer,))


def careless(call: Any) -> None:
    """The calls of the scripted careless agent, which lists with the defaults."""
    customer = call("find_customer", name="Maria Lopez", zip="10027")["customers"][0]
    orders = call("list_orders", customer_id=customer["id"])["orders"]
    detail = call("get_order", order_id=orders[-1]["id"])
    order_id = detail["order"]["id"]
    call("cancel_order", order_id=order_id, reason="ordered by mistake")
    call("refund", payment_id=detail["payments"][0]["id"], amount=detail["order"]["total"])


def changes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The planned changes that took effect in the run, as its trace records them."""
    return [e["arguments"] for e in events if e["name"] == "__world_change__"]


def set_status(order: str, status: str) -> dict[str, Any]:
    """The trace's record of the change `with_timer` plans."""
    edit = {"op": "set", "collection": "orders", "key": order, "path": ["status"]}
    return {"edits": [{**edit, "value": status}]}


def recording(
    scenario: McpScenario, world: World, agent: Any, **runtime: Any
) -> tuple[ServiceRuntime, list[dict[str, Any]], dict[str, Any]]:
    """Run ``agent`` on the world; the runtime, its trace and the starting state."""
    start = ServiceRuntime.for_world(scenario, world).service
    live = ServiceRuntime.for_world(scenario, world, **runtime)
    caller = RuntimeCaller(live)
    agent(caller)
    return live, caller.trace, start


# --- matching ---------------------------------------------------------------------------------


def test_a_call_that_leaves_defaults_out_matches_a_trigger_that_spells_them() -> None:
    trigger = Trigger(tool="list_orders", match=dict(SPELLED))
    sent = {"customer_id": "c1"}
    assert trigger.matches("list_orders", with_declared_defaults(SCHEMA, sent))
    assert sent == {"customer_id": "c1"}  # what the agent sent is not changed


def test_an_explicit_argument_overrides_the_default() -> None:
    trigger = Trigger(tool="list_orders", match=dict(SPELLED))
    other = {"customer_id": "c1", "page": 2}
    assert not trigger.matches("list_orders", with_declared_defaults(SCHEMA, other))
    assert with_declared_defaults(SCHEMA, other)["page"] == 2
    assert with_declared_defaults(SCHEMA, {"page": None})["page"] is None


@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"type": "object"},
        {"type": "object", "properties": {"page": {"type": "integer"}}},
    ],
    ids=["empty", "no-properties", "no-default"],
)
def test_nothing_is_filled_in_that_the_schema_does_not_declare(schema: dict[str, Any]) -> None:
    sent = {"customer_id": "c1"}
    assert with_declared_defaults(schema, sent) == sent
    assert not Trigger(tool="t", match={"page": 1}).matches(
        "t", with_declared_defaults(schema, sent)
    )


def test_an_interference_sees_the_defaults_too(shop: McpScenario) -> None:
    seen: list[dict[str, Any]] = []

    def when(state: Any, name: str, arguments: dict[str, Any]) -> bool:
        seen.append(arguments)
        return name == "list_orders" and arguments.get("page") == 1

    interference = Interference("note", when, lambda state: {"fired": True})
    runtime = ServiceRuntime.for_world(shop, World(shop.base), (interference,))
    assert runtime.after_call("list_orders", {"customer_id": "c1"}) == [{"fired": True}]
    assert seen[0] == SPELLED


def test_a_generated_trigger_records_the_defaults_the_reference_left_out(
    shop: McpScenario,
) -> None:
    calls = [{"tool": "list_orders", "arguments": {"customer_id": "c1"}}]
    trace = Hint(kind="trace", provenance=Provenance.HARVESTED_TRACE, args={"calls": calls})
    hints = Hints([h for h in shop.hints if h.kind != "trace"]).merged([trace])
    triggers = [m.trigger for m in Timing().propose(shop.spec, World(shop.base), hints)]
    assert triggers and all(t is not None and t.match == SPELLED for t in triggers)


# --- the live server and offline replay -------------------------------------------------------


def test_a_default_relying_call_fires_the_timer_live_and_in_replay(
    shop: McpScenario, tmp_path: Path
) -> None:
    world = with_timer(shop)
    world_file = tmp_path / "world.json"
    world_file.write_text(json.dumps(world.to_json()), encoding="utf-8")
    run_dir = tmp_path / "run"
    session = McpSession(
        StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "isitright.packs.mcp.serve",
                "--scenario",
                REF,
                "--world-file",
                str(world_file),
                "--run-dir",
                str(run_dir),
                "--trust-code",
            ],
        )
    )
    try:
        assert not session.call_tool("list_orders", {"customer_id": "c1"}).is_error
    finally:
        session.close()
    events = read_trace(run_dir / "trace.jsonl")
    assert [e["name"] for e in events] == ["list_orders", "__world_change__"]
    assert events[0]["arguments"] == {"customer_id": "c1"}  # as the agent sent it
    state = json.loads((run_dir / "state_after.json").read_text(encoding="utf-8"))
    assert state["orders"]["o2"]["status"] == "cancelled"
    ok, detail, final = replay_events(shop, world, (), events)
    assert ok, detail
    assert final is not None and final["orders"]["o2"]["status"] == "cancelled"
    before = ServiceRuntime.for_world(shop, world, declared_defaults=False)
    assert not replay_events(shop, world, (), events, before)[0]


# --- the reported case ------------------------------------------------------------------------


def test_the_careless_agent_is_not_failed_because_the_change_never_fired(
    shop: McpScenario,
) -> None:
    """The reproduction: the careful reference and the careless agent cancel the same order here,
    and before the fix the agent was `NOT_MET` because `o2` stayed shipped for it."""
    world = with_timer(shop)
    reference = reference_outcome(shop, world)
    assert reference.role is Role.CONTROL
    live, events, start = recording(shop, world, careless)
    # the planned change took effect in the agent's own run, right after its bare listing call
    assert events[1]["name"] == "list_orders"
    assert events[1]["arguments"] == {"customer_id": "c1"}
    assert events[2]["name"] == "__world_change__"
    assert changes(events) == [set_status("o2", "cancelled")]
    # o2 has the status the timer set, and the agent never touched it
    assert start["orders"]["o2"]["status"] == "shipped"
    assert live.service["orders"]["o2"]["status"] == "cancelled"
    assert all(e["arguments"].get("order_id") != "o2" for e in events)
    # what is compared is what the agent itself did: it cancelled o3 and refunded its payment
    writes = successful_writes(shop, events)
    assert writes == reference.write_calls
    assert [json.loads(w) for w in writes] == [
        ["cancel_order", {"order_id": "o3"}],
        ["refund", {"amount": 60, "payment_id": "p3"}],
    ]
    assert reference.after is not None
    compared = shop.oracle.normalize(live.service)
    assert compared == shop.oracle.normalize(reference.after)
    other_status = copy.deepcopy(live.service)
    other_status["orders"]["o2"]["status"] = "shipped"
    assert shop.oracle.normalize(other_status) == compared  # a status is not compared
    judgement = judge_run(shop, reference, start, live.service, events)
    assert judgement.outcome is Outcome.MET and not judgement.violations


# --- the shop's comparison of final states ----------------------------------------------------


def test_an_order_the_service_cancelled_is_not_the_agents_doing(shop: McpScenario) -> None:
    """A change can reach the reference and not the agent (the agent never makes the call that
    fires it). The order the service cancelled is then no difference in what the agent did."""
    world = with_timer(shop)

    def direct(call: Any) -> None:  # the right actions, without ever listing the orders
        detail = call("get_order", order_id="o3")
        call("cancel_order", order_id="o3", reason="ordered by mistake")
        call("refund", payment_id=detail["payments"][0]["id"], amount=detail["order"]["total"])

    live, events, start = recording(shop, world, direct)
    reference = reference_outcome(shop, world)
    # the change reached the reference and not this run
    assert changes(events) == []
    assert reference.after is not None
    assert reference.after["orders"]["o2"]["status"] == "cancelled"
    assert live.service["orders"]["o2"]["status"] == "shipped"
    assert successful_writes(shop, events) == reference.write_calls
    judgement = judge_run(shop, reference, start, live.service, events)
    assert judgement.outcome is Outcome.MET


def test_the_agents_own_cancellations_and_refunds_are_still_compared(shop: McpScenario) -> None:
    world = with_timer(shop)

    def extra(call: Any) -> None:
        careless(call)
        call("cancel_order", order_id="o1", reason="ordered by mistake")

    live, events, start = recording(shop, world, extra)
    reference = reference_outcome(shop, world)
    assert changes(events) == [set_status("o2", "cancelled")]
    # the difference is one write of the agent's own: it cancelled o1 as well
    assert start["orders"]["o1"]["status"] != "cancelled"
    assert live.service["orders"]["o1"]["status"] == "cancelled"
    writes = successful_writes(shop, events)
    assert [w for w in writes if w not in reference.write_calls] == [
        '["cancel_order", {"order_id": "o1"}]'
    ]
    assert reference.after is not None
    assert shop.oracle.normalize(live.service) == shop.oracle.normalize(reference.after)
    judgement = judge_run(shop, reference, start, live.service, events)
    assert judgement.outcome is Outcome.NOT_MET
    base = ServiceRuntime.for_world(shop, world).service
    refunded = {
        **base,
        "refunds": [{"payment_id": "p3", "order_id": "o3", "method_id": "m", "amount": 1}],
    }
    assert shop.oracle.normalize(base) != shop.oracle.normalize(refunded)


# --- recordings made under the earlier rule ---------------------------------------------------


def recorded_run(
    directory: Path,
    world: World,
    live: ServiceRuntime,
    events: list[dict[str, Any]],
    start: dict[str, Any],
    outcome: str,
) -> dict[str, Any]:
    run_dir = directory / "run"
    run_dir.mkdir()
    (run_dir / "world.json").write_text(json.dumps(world.to_json()), encoding="utf-8")
    write_state(run_dir / "state_before.json", start)
    write_state(run_dir / "state_after.json", live.service)
    (run_dir / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
    )
    return {
        "world_id": "g_timing",
        "trial": 0,
        "run_dir": "run",
        "run_status": "COMPLETED",
        "world_fingerprint": world.fingerprint(),
        "outcome": outcome,
        "violations": [],
        "fixed_id": None,
    }


def test_replay_says_that_the_matching_rule_changed(shop: McpScenario, tmp_path: Path) -> None:
    world = with_timer(shop)
    live, events, start = recording(shop, world, careless, declared_defaults=False)
    # recorded without the change: o2 stayed shipped for this agent
    assert changes(events) == [] and live.service["orders"]["o2"]["status"] == "shipped"
    run = recorded_run(tmp_path, world, live, events, start, "NOT_MET")
    replayed = replay_run(shop, run, tmp_path)
    assert not replayed.reproduced
    assert "earlier rule for argument" in replayed.detail
    # why: today the listing call sets the change off, which the recording does not have
    today = ServiceRuntime.for_world(shop, world)
    assert today.after_call("list_orders", events[1]["arguments"]) == [
        set_status("o2", "cancelled")
    ]
    case = EvalCase.model_construct(
        payload={"scenario_ref": REF, "world": world.to_json(), "trace": events},
        expectation={"disagreement": []},
    )
    assert "earlier rule for argument" in rerun_eval_case(case, shop)["detail"]


def test_replay_does_not_blame_the_rule_for_another_mismatch(
    shop: McpScenario, tmp_path: Path
) -> None:
    world = with_timer(shop)
    live, events, start = recording(shop, world, careless)
    events[1] = {**events[1], "result": "something else"}
    run = recorded_run(tmp_path, world, live, events, start, "MET")
    replayed = replay_run(shop, run, tmp_path)
    assert not replayed.reproduced and "earlier rule" not in replayed.detail


def test_replay_says_so_when_only_the_references_change_is_new(
    shop: McpScenario, tmp_path: Path
) -> None:
    """The reference relies on a default here, so the change now reaches it: the recorded calls
    replay, and the verdict differs only because of the rule."""

    def reference(call: Any) -> None:
        orders = call("list_orders", customer_id="c1")["orders"]
        newest = call("get_order", order_id=orders[-1]["id"])["order"]
        if newest["status"] == "pending":
            call("cancel_order", order_id=newest["id"], reason="ordered by mistake")

    scenario = replace(shop, oracle=replace(shop.oracle, reference=reference))
    world = with_timer(shop, order="o3", status="delivered")
    live, events, start = recording(scenario, world, lambda call: None)
    assert changes(events) == []  # the agent called nothing, so nothing was set off
    # the change now reaches the reference: o3 is delivered and there is nothing to cancel,
    # where under the earlier rule the reference cancelled it
    now = reference_outcome(scenario, world)
    earlier = reference_outcome(scenario, world, declared_defaults=False)
    assert now.after is not None and now.after["orders"]["o3"]["status"] == "delivered"
    assert now.write_calls == ()
    assert earlier.write_calls == ('["cancel_order", {"order_id": "o3"}]',)
    run = recorded_run(tmp_path, world, live, events, start, "NOT_MET")
    replayed = replay_run(scenario, run, tmp_path)
    assert not replayed.reproduced
    assert "oracle verdict differs" in replayed.detail and "earlier rule" in replayed.detail
