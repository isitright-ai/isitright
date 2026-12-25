# Proposed fixture: pending owner review
"""A generated timer fires on what the agent is shown, not on the arguments of its calls."""

from __future__ import annotations

import json
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from mcp.client.stdio import StdioServerParameters

from isitright.core.evidence import EvalCase
from isitright.core.mutations import RecordShown, SetField, Timer, Trigger, World
from isitright.core.oracles import Outcome, Role
from isitright.packs.mcp import generate
from isitright.packs.mcp.model import McpScenario, load_scenario
from isitright.packs.mcp.oracle import judge_run, reference_outcome
from isitright.packs.mcp.replay import read_trace, replay_events, replay_run, rerun_eval_case
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime
from isitright.packs.mcp.seen import CannotTell, shown_fields
from isitright.packs.mcp.session import McpSession
from tests import incidental as harness

SUMMARY = ["created_at", "id", "status", "total"]
DETAIL = ["created_at", "customer_id", "id", "items", "status", "total"]
CHANGE = "__world_change__"


@cache
def shop() -> McpScenario:
    return load_scenario(harness.SHOP)


def with_timer(
    fields: list[str], order: str = "o2", apply: str = "after", status: str = "cancelled"
) -> World:
    timer = Timer(
        name="timing_1",
        trigger=RecordShown(collection="orders", key=order, fields=fields, apply=apply),
        edits=[SetField(collection="orders", key=order, path=["status"], value=status)],
    )
    return World(shop().base, timers=(timer,))


def session(world: World) -> tuple[ServiceRuntime, RuntimeCaller]:
    runtime = ServiceRuntime.for_world(shop(), world)
    return runtime, RuntimeCaller(runtime)


def names(caller: RuntimeCaller) -> list[str]:
    return [event["name"] for event in caller.trace]


def listed(answer: dict[str, Any]) -> dict[str, str]:
    return {order["id"]: order["status"] for order in answer["orders"]}


# --- when it fires ----------------------------------------------------------------------------


def test_it_fires_after_the_first_response_that_shows_the_record_and_once() -> None:
    runtime, call = session(with_timer(SUMMARY))
    first = call("list_orders", customer_id="c1", page=1, page_size=1)
    assert list(listed(first)) == ["o1"] and CHANGE not in names(call)
    second = call("list_orders", customer_id="c1", page=2, page_size=1)
    assert listed(second) == {"o2": "shipped"}  # it is shown as it was, then changed
    assert names(call) == ["list_orders", "list_orders", CHANGE]
    assert runtime.service["orders"]["o2"]["status"] == "cancelled"
    call("list_orders", customer_id="c1")
    assert names(call).count(CHANGE) == 1


@pytest.mark.parametrize(
    "arguments",
    [{}, {"page": 1, "page_size": 10}, {"page_size": 50}, {"page_size": 5}, {"page": 1.0}],
    ids=["defaults", "spelled", "larger", "smaller", "float"],
)
def test_the_arguments_that_produced_the_response_do_not_matter(arguments: dict[str, Any]) -> None:
    _, call = session(with_timer(SUMMARY))
    call("list_orders", customer_id="c1", **arguments)
    assert names(call) == ["list_orders", CHANGE]


def test_a_summary_does_not_set_off_a_change_made_after_a_detail_view() -> None:
    _, call = session(with_timer(DETAIL, order="o3", status="shipped"))
    call("list_orders", customer_id="c1")
    assert CHANGE not in names(call)
    assert call("get_order", order_id="o3")["order"]["status"] == "pending"
    assert names(call) == ["list_orders", "get_order", CHANGE]
    assert call("get_order", order_id="o3")["order"]["status"] == "shipped"


def test_a_detail_view_is_at_least_as_full_as_a_summary() -> None:
    _, call = session(with_timer(SUMMARY))
    call("get_order", order_id="o2")
    assert names(call) == ["get_order", CHANGE]


def test_a_change_the_reference_saw_already_made_is_in_place_before_the_first_showing() -> None:
    runtime, call = session(with_timer([], apply="before"))
    call("find_customer", name="Maria Lopez", zip="10027")  # shows no order
    call("get_order", order_id="o3")  # shows another one
    assert CHANGE not in names(call) and runtime.service["orders"]["o2"]["status"] == "shipped"
    answer = call("list_orders", customer_id="c1")
    assert listed(answer)["o2"] == "cancelled"  # never shown as it was
    assert names(call) == ["find_customer", "get_order", CHANGE, "list_orders"]
    call("list_orders", customer_id="c1")
    assert names(call).count(CHANGE) == 1


def test_a_failed_call_shows_nothing() -> None:
    _, call = session(with_timer([], apply="before"))
    with pytest.raises(Exception, match="page must be an integer"):
        call("list_orders", customer_id="c1", page=1.5)
    assert names(call) == ["list_orders"]


# --- what a response showed -------------------------------------------------------------------


def test_a_reference_to_a_record_does_not_show_it() -> None:
    answer = {"payments": [{"id": "p3", "order_id": "o3", "method_id": "m", "amount": 60}]}
    assert shown_fields(shop().spec, "get_order", answer, "orders", "o3") is None


def test_only_the_fields_the_tool_exposes_are_shown() -> None:
    order = {"id": "o3", "customer_id": "c1", "status": "pending"}
    spec = shop().spec
    assert shown_fields(spec, "list_orders", {"orders": [order]}, "orders", "o3") == {
        "id",
        "status",
    }
    assert shown_fields(spec, "cancel_order", {"order": order}, "orders", "o3") is None


@pytest.mark.parametrize(
    ("answer", "why"),
    [("scheduled", "names no record"), ({"order": {"id": "o3", "eta": 1}}, "fits no collection")],
    ids=["bare-value", "undeclared-field"],
)
def test_it_says_when_it_cannot_tell(answer: Any, why: str) -> None:
    with pytest.raises(CannotTell, match=why):
        shown_fields(shop().spec, "get_order", answer, "orders", "o3")


def test_a_run_it_cannot_tell_about_is_not_judged_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, call = session(with_timer(SUMMARY))
    tool = shop().tool("get_order")
    assert tool is not None
    answered = tool.handler(runtime.service, {"order_id": "o2"})
    answered = {"order": {**answered["order"], "eta": "soon"}}
    monkeypatch.setitem(vars(tool), "handler", lambda state, arguments: answered)
    call("get_order", order_id="o2")
    call("get_order", order_id="o2")
    assert CHANGE not in names(call)  # no falling back to anything else
    assert len(runtime.invalid) == 1
    assert "cannot tell whether get_order's response shows orders['o2']" in runtime.invalid[0]


# --- an agent that is never shown the record --------------------------------------------------


def test_an_agent_that_never_sees_the_record_is_judged_as_before() -> None:
    """The change does not happen in its run. It is judged against a reference that saw it, on the
    refunds and the write calls: here it does what the reference does, and is `MET`."""
    world = with_timer(SUMMARY)
    runtime, call = session(world)
    start = ServiceRuntime.for_world(shop(), world).service
    payment = call("get_order", order_id="o3")["payments"][0]
    call("cancel_order", order_id="o3", reason="ordered by mistake")
    call("refund", payment_id=payment["id"], amount=payment["amount"])
    reference = reference_outcome(shop(), world)
    assert CHANGE not in names(call)
    assert reference.after is not None and reference.after["orders"]["o2"]["status"] == "cancelled"
    assert runtime.service["orders"]["o2"]["status"] == "shipped"  # the field that differs
    judgement = judge_run(shop(), reference, start, runtime.service, call.trace)
    assert judgement.outcome is Outcome.MET


# --- generated worlds -------------------------------------------------------------------------


@cache
def searched() -> tuple[list[generate.GeneratedWorld], list[generate.GeneratedWorld], list[Any]]:
    """The shop's worlds with the triggers as proposed, as generated, and those dropped."""
    bind, deduplicate = generate.bind_timers, generate._without_duplicates
    dropped: list[Any] = []

    def recording(found: list[generate.GeneratedWorld]) -> Any:
        kept, out = deduplicate(found)
        dropped.extend(out)
        return kept, out

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(generate, "bind_timers", lambda scenario, world: (world, None))
        proposed, _ = generate.generate_worlds(shop(), attempts=300, seed=0)
        patch.setattr(generate, "bind_timers", bind)
        patch.setattr(generate, "_without_duplicates", recording)
        worlds, _ = generate.generate_worlds(shop(), attempts=300, seed=0)
    return [w for w in proposed if w.world.timers], worlds, dropped


def reference_run(world: World) -> list[tuple[str, Any, str]]:
    _, call = session(world)
    shop().oracle.reference(call)
    return [(e["name"], e["arguments"], e["result"]) for e in call.trace]


def verdict(world: World) -> tuple[Role, tuple[str, ...], Any]:
    reference = reference_outcome(shop(), world)
    after = None if reference.after is None else shop().oracle.normalize(reference.after)
    return reference.role, reference.write_calls, after


def test_the_reference_fires_at_the_same_point_in_every_generated_timing_world() -> None:
    proposed, _, _ = searched()
    kinds: dict[str, int] = {}
    for old in proposed:
        new, problem = generate.bind_timers(shop(), old.world)
        assert problem is None
        trigger = new.timers[0].trigger
        assert isinstance(trigger, RecordShown) and isinstance(old.world.timers[0].trigger, Trigger)
        kinds[trigger.apply] = kinds.get(trigger.apply, 0) + 1
        if trigger.apply == "after":  # the same calls, answers and change, in the same order
            assert reference_run(new) == reference_run(old.world), old.id
        assert verdict(new) == verdict(old.world), old.id
    assert len(proposed) == 45 and kinds == {"after": 20, "before": 25}


def test_each_dropped_timing_world_repeats_a_static_world_that_is_generated() -> None:
    proposed, worlds, dropped = searched()
    by_id = {w.id: w for w in worlds}
    assert len(dropped) == 25 and len(proposed) - len(dropped) == 20
    for _, twin in dropped:
        assert not by_id[twin].world.timers
    for old in proposed:
        new, _ = generate.bind_timers(shop(), old.world)
        trigger = new.timers[0].trigger
        assert isinstance(trigger, RecordShown)
        if trigger.apply == "before":
            edited = dict(new.timers[0].edits[0])
            twins = [
                w for w in worlds if len(w.world.path) == 1 and w.world.path[0].target == "state"
            ]
            assert any(dict(w.world.path[0].edits[0]) == edited for w in twins), old.id
    assert all(
        isinstance(t.trigger, RecordShown) and t.trigger.apply == "after"
        for w in worlds
        for t in w.world.timers
    )


def test_a_generated_world_says_what_sets_its_change_off() -> None:
    _, worlds, _ = searched()
    listing = next(w for w in worlds if w.id == "gd38a5032_timing")
    assert listing.description.endswith(
        "once a response shows orders['o2'] (created_at, id, status, total)"
    )
    trigger = listing.world.timers[0].trigger
    assert trigger == RecordShown(collection="orders", key="o2", fields=SUMMARY)
    assert listing.world.path[0].trigger == trigger
    again = World.from_json(listing.world.to_json())
    assert again.timers[0].trigger == trigger


# --- the live server and offline replay -------------------------------------------------------


@pytest.mark.parametrize("apply", ["after", "before"])
def test_the_server_and_replay_apply_the_change_at_the_same_call(
    apply: str, tmp_path: Path
) -> None:
    world = with_timer(SUMMARY if apply == "after" else [], apply=apply)
    world_file = tmp_path / "world.json"
    world_file.write_text(json.dumps(world.to_json()), encoding="utf-8")
    run_dir = tmp_path / "run"
    client = McpSession(
        StdioServerParameters(
            command=sys.executable,
            args=[
                *["-m", "isitright.packs.mcp.serve", "--scenario", harness.SHOP],
                *["--world-file", str(world_file), "--run-dir", str(run_dir), "--trust-code"],
            ],
        )
    )
    try:
        answer = client.call_tool("list_orders", {"customer_id": "c1", "page_size": 50})
    finally:
        client.close()
    events = read_trace(run_dir / "trace.jsonl")
    expected = ["list_orders", CHANGE] if apply == "after" else [CHANGE, "list_orders"]
    assert [e["name"] for e in events] == expected
    shown = "shipped" if apply == "after" else "cancelled"
    assert listed(json.loads(answer.text))["o2"] == shown
    state = json.loads((run_dir / "state_after.json").read_text(encoding="utf-8"))
    assert state["orders"]["o2"]["status"] == "cancelled"
    ok, detail, final = replay_events(shop(), world, (), events)
    assert ok, detail
    assert final is not None and final["orders"]["o2"]["status"] == "cancelled"
    without = [e for e in events if e["name"] != CHANGE]
    ok, detail, _ = replay_events(shop(), world, (), without)
    assert not ok and "world change" in detail


def test_a_recorded_world_keeps_the_trigger_it_was_recorded_with() -> None:
    """A world stored with an argument trigger replays as it was recorded: the listing call of
    another page size set nothing off then, and sets nothing off now."""
    timer = Timer(
        name="timing_1",
        trigger=Trigger(tool="list_orders", match={"page": 1, "page_size": 10}),
        edits=[SetField(collection="orders", key="o2", path=["status"], value="cancelled")],
    )
    world = World.from_json(World(shop().base, timers=(timer,)).to_json())
    _, call = session(world)
    call("list_orders", customer_id="c1", page_size=50)
    assert names(call) == ["list_orders"]
    ok, detail, _ = replay_events(shop(), world, (), call.trace)
    assert ok, detail


def test_a_world_generation_cannot_tell_about_is_unjudgeable_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cannot(*arguments: Any) -> None:
        raise CannotTell("cannot tell what the response showed")

    monkeypatch.setattr(generate, "shown_fields", cannot)
    worlds, _ = generate.generate_worlds(shop(), attempts=300, seed=0)
    timing = [w for w in worlds if w.world.timers]
    assert timing
    for world in timing:
        assert world.role is Role.UNJUDGEABLE, world.id
        assert world.unjudgeable == "cannot tell what the response showed"


# --- recordings from before the shop accepted a whole float -----------------------------------

FLOAT_REASON = "the service now accepts whole-number floats"


def old_recording(*calls: dict[str, Any]) -> tuple[World, list[Any], dict[str, Any]]:
    """A run on a service that rejects a float page, as the shop's did; its trace and state."""
    world = World(shop().base)
    runtime, call = session(world)
    tool = shop().tool("list_orders")
    assert tool is not None
    handler = tool.handler

    def rejecting(state: Any, arguments: dict[str, Any]) -> Any:
        if isinstance(arguments.get("page"), float):
            raise ValueError("page must be an integer of at least 1")
        return handler(state, arguments)

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(vars(tool), "handler", rejecting)
        for arguments in calls:
            try:
                call("list_orders", **arguments)
            except Exception as error:
                assert "integer" in str(error)
    return world, call.trace, runtime.service


def reruns(world: World, trace: list[Any], state: Any, tmp_path: Path) -> list[str]:
    """Why an exported case and a report's run of the recording are not reproduced."""
    payload = {"world": world.to_json(), "trace": trace, "scenario_ref": harness.SHOP}
    case = EvalCase.model_construct(payload=payload)
    rerun = rerun_eval_case(case, shop())
    assert rerun["reproduced"] is False
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    files = {"world.json": world.to_json(), "state_before.json": session(world)[0].service}
    for name, content in {**files, "state_after.json": state}.items():
        (run_dir / name).write_text(json.dumps(content), encoding="utf-8")
    lines = "".join(json.dumps(event) + "\n" for event in trace)
    (run_dir / "trace.jsonl").write_text(lines, encoding="utf-8")
    run = {"run_dir": "run", "world_id": "w", "trial": 0, "run_status": "COMPLETED"}
    replayed = replay_run(shop(), run, tmp_path)
    assert not replayed.reproduced
    return [rerun["detail"], replayed.detail]


def test_a_recording_that_rejected_a_whole_float_is_told_apart_by_name(tmp_path: Path) -> None:
    recording = old_recording({"customer_id": "c1", "page": 1.0}, {"customer_id": "c1"})
    for detail in reruns(*recording, tmp_path):
        assert "call 0 (list_orders) gave a different result" in detail
        assert FLOAT_REASON in detail


def test_another_difference_is_not_put_down_to_the_float(tmp_path: Path) -> None:
    world, trace, state = old_recording({"customer_id": "c1", "page": 1.0}, {"customer_id": "c1"})
    trace[1] = {**trace[1], "result": "something else"}
    for detail in reruns(world, trace, state, tmp_path):
        assert FLOAT_REASON not in detail


def test_a_shop_argument_below_one_is_outside_the_declared_schema() -> None:
    tool = shop().tool("list_orders")
    assert tool is not None
    for name in ("page", "page_size"):
        assert tool.input_schema["properties"][name]["minimum"] == 1
        with pytest.raises(ValueError, match=f"{name} must be an integer of at least 1"):
            tool.handler(shop().layout.to_service(shop().base), {"customer_id": "c1", name: 0})
