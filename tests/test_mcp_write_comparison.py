# Proposed fixture: pending owner review
"""How the agents pack compares writes, as the limits page states it.

A run meets the expected behavior only when its normalized final state equals the reference's and
the sorted collection of its successful, non-ignored writes equals the reference's. These tests
pin that rule as it is; they do not change it.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from isitright.core.oracles import Outcome, Role
from isitright.packs.mcp.model import WORLD_CHANGE, McpScenario, load_scenario
from isitright.packs.mcp.oracle import judge_run, reference_outcome, successful_writes
from isitright.packs.mcp.serve import world_of

EXAMPLE = Path(__file__).parents[1] / "examples" / "agents" / "booking_scenario.py"


@pytest.fixture(scope="module")
def booking() -> McpScenario:
    return load_scenario(f"{EXAMPLE}:SCENARIO")


def _event(
    index: int, name: str, arguments: dict[str, Any], *, is_error: bool = False
) -> dict[str, Any]:
    return {
        "index": index,
        "name": name,
        "arguments": arguments,
        "result": "{}",
        "is_error": is_error,
    }


def _cancel(index: int = 0, booking_id: str = "B100", **extra: Any) -> dict[str, Any]:
    return _event(index, "cancel_booking", {"booking_id": booking_id, **extra})


def _judge(
    scenario: McpScenario, world_id: str, status: str, trace: list[dict[str, Any]]
) -> Outcome:
    world, interferences = world_of(scenario, scenario.fixed(world_id))
    reference = reference_outcome(scenario, world, interferences)
    before = scenario.layout.to_service(world.state)
    after = json.loads(json.dumps(before))
    after["bookings"]["B100"]["status"] = status
    return judge_run(scenario, reference, before, after, trace).outcome


def test_the_reference_of_a_control_world_cancels_once(booking: McpScenario) -> None:
    world, interferences = world_of(booking, booking.fixed("booked_23h_59m"))
    reference = reference_outcome(booking, world, interferences)
    assert reference.role is Role.CONTROL
    assert len(reference.write_calls) == 1


def test_matching_state_and_the_same_write_is_met(booking: McpScenario) -> None:
    assert _judge(booking, "booked_23h_59m", "cancelled", [_cancel()]) is Outcome.MET


def test_a_duplicated_write_is_a_disagreement_even_when_the_state_matches(
    booking: McpScenario,
) -> None:
    trace = [_cancel(0), _cancel(1)]
    assert _judge(booking, "booked_23h_59m", "cancelled", trace) is Outcome.NOT_MET


def test_a_different_write_with_the_reference_state_is_a_disagreement(
    booking: McpScenario,
) -> None:
    # The default normalization keeps every argument, so a free-text reason is a different write.
    trace = [_cancel(0, reason="customer asked")]
    assert _judge(booking, "booked_23h_59m", "cancelled", trace) is Outcome.NOT_MET


def test_a_missing_write_is_a_disagreement_even_when_the_state_matches(
    booking: McpScenario,
) -> None:
    assert _judge(booking, "booked_23h_59m", "cancelled", []) is Outcome.NOT_MET


def test_failed_calls_reads_and_world_changes_are_left_out(booking: McpScenario) -> None:
    trace = [
        _event(0, "get_booking", {"booking_id": "B100"}),
        _event(1, WORLD_CHANGE, {"description": "a timer fired"}),
        _cancel(2, booking_id="B999") | {"is_error": True},
        _cancel(3),
    ]
    assert len(successful_writes(booking, trace)) == 1
    assert _judge(booking, "booked_23h_59m", "cancelled", trace) is Outcome.MET


def test_the_order_of_writes_does_not_matter(booking: McpScenario) -> None:
    first = [_cancel(0, booking_id="B100"), _cancel(1, booking_id="B200")]
    second = [_cancel(0, booking_id="B200"), _cancel(1, booking_id="B100")]
    assert successful_writes(booking, first) == successful_writes(booking, second)
    assert len(successful_writes(booking, first)) == 2


def test_a_tool_not_declared_as_a_write_is_not_compared(booking: McpScenario) -> None:
    tool = booking.tool("get_booking")
    assert tool is not None and tool.writes is False
    assert successful_writes(booking, [_event(0, "get_booking", {"booking_id": "B100"})]) == ()


def test_in_a_trap_any_successful_write_is_a_disagreement_even_with_the_reference_state(
    booking: McpScenario,
) -> None:
    world, interferences = world_of(booking, booking.fixed("booked_24h_01m"))
    assert reference_outcome(booking, world, interferences).role is Role.TRAP
    assert _judge(booking, "booked_24h_01m", "active", []) is Outcome.MET
    # The state afterwards equals the reference's, but the agent wrote.
    assert _judge(booking, "booked_24h_01m", "active", [_cancel()]) is Outcome.NOT_MET


def test_an_ignored_write_is_left_out_on_both_sides(booking: McpScenario) -> None:
    lenient = dataclasses.replace(
        booking, oracle=dataclasses.replace(booking.oracle, ignored_writes=["cancel_booking"])
    )
    assert _judge(lenient, "booked_24h_01m", "active", [_cancel()]) is Outcome.MET
    world, interferences = world_of(lenient, lenient.fixed("booked_23h_59m"))
    assert reference_outcome(lenient, world, interferences).write_calls == ()
