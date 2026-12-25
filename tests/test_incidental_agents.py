# Proposed fixture: pending owner review
"""The careful scripted agents, with their tool calls written another way (see `incidental`).

Nothing a variant changes is a change of meaning, so none may produce a finding, and each must
reach the expected behavior wherever the unchanged agent does. The default run uses a few worlds
of the booking and shop scenarios; `pytest -m wide` uses all the fixed and generated ones.
"""

from __future__ import annotations

from functools import cache

import pytest

from isitright.core.oracles import Outcome, Role
from isitright.packs.mcp.generate import generate_worlds
from isitright.packs.mcp.model import McpScenario, load_scenario
from tests import incidental as harness

AGENT_VARIANTS = harness.VARIANTS["agents"]
SCENARIOS = {"booking": harness.BOOKING, "shop": harness.SHOP}
FEW_FIXED = {
    "booking": None,  # all four
    "shop": {
        "W0_baseline",
        "W10_split_payment",
        "W11_status_changes_mid_run",
        "B06_ships_after_listing",
    },
}
FEW_GENERATED = {
    "booking": 3,
    # the listing call sets these off: two change the order to act on, two another order
    "shop": {"gf4a390ef_timing", "gbe5f7e1e_timing", "g72d7b515_timing", "g24256626_timing"},
}


@cache
def scenario(name: str) -> McpScenario:
    return load_scenario(SCENARIOS[name])


@cache
def generated(name: str) -> tuple[harness.Target, ...]:
    """The worlds generated within 300 attempts that the reference procedure can judge."""
    worlds, _ = generate_worlds(scenario(name), attempts=300, seed=0)
    return tuple(harness.Target(w.id, w.world) for w in worlds if w.role is not Role.UNJUDGEABLE)


def few(name: str) -> list[harness.Target]:
    wanted = FEW_FIXED[name]
    fixed = harness.fixed_targets(scenario(name))
    fixed = [t for t in fixed if wanted is None or t.id in wanted]
    chosen = FEW_GENERATED[name]
    some = (
        list(generated(name)[:chosen])
        if isinstance(chosen, int)
        else [t for t in generated(name) if t.id in chosen]
    )
    assert len(fixed) == (4 if wanted is None else len(wanted))
    assert len(some) == (chosen if isinstance(chosen, int) else len(chosen))
    return [*fixed, *some]


def everything(name: str) -> list[harness.Target]:
    return [*harness.fixed_targets(scenario(name)), *generated(name)]


def check(name: str, variant: str, targets: list[harness.Target]) -> None:
    rewrite = AGENT_VARIANTS[variant]
    for target in targets:
        base = harness.run(scenario(name), target)
        other = harness.run(scenario(name), target, rewrite=rewrite)
        assert base.reached, f"the unchanged agent did not reach it in {target.id}"
        assert other.reached and not other.finding, f"{variant} was failed in {target.id}"
        # the verdict rests on the same world: what was planned happened to both
        assert other.changes == base.changes, f"{variant} saw other changes in {target.id}"


@pytest.mark.parametrize("variant", AGENT_VARIANTS)
@pytest.mark.parametrize("name", SCENARIOS)
def test_a_careful_agent_that_writes_its_calls_another_way_is_not_failed(
    name: str, variant: str
) -> None:
    check(name, variant, few(name))


@pytest.mark.wide
@pytest.mark.parametrize("variant", AGENT_VARIANTS)
@pytest.mark.parametrize("name", SCENARIOS)
def test_the_same_in_every_fixed_and_generated_world(name: str, variant: str) -> None:
    check(name, variant, everything(name))


def sent(name: str, variant: str) -> list[dict[str, object]]:
    """The arguments the careful agent's calls had in a few worlds, as recorded."""
    rewrite = AGENT_VARIANTS.get(variant, harness.unchanged)
    return [
        event["arguments"]
        for target in few(name)
        for event in harness.run(scenario(name), target, rewrite=rewrite).trace
        if event["name"] != "__world_change__"
    ]


def written(calls: list[dict[str, object]]) -> str:
    """The calls with their argument order and number types kept."""
    return repr(calls)


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        # booking's tools declare no default and no number, and its careful agent makes one call
        # with two arguments
        ("booking", {"another-argument-order"}),
        # the shop's careful agent spells both declared defaults, so there is none left to spell
        ("shop", {"defaults-left-out", "another-argument-order", "numbers-respelled"}),
    ],
)
def test_which_variants_change_what_the_careful_agents_send(name: str, changes: set[str]) -> None:
    base = written(sent(name, "unchanged"))
    assert {v for v in AGENT_VARIANTS if written(sent(name, v)) != base} == changes


def test_spelling_the_defaults_does_not_change_what_the_careless_shop_agent_is_told() -> None:
    """The careless agent lists with the defaults left out, so here the other direction has
    something to spell. It is not careful: what it must do is get the same result either way."""
    shop = scenario("shop")
    spelled = AGENT_VARIANTS["defaults-spelled"]
    for target in few("shop"):
        bare = harness.run(shop, target, "careless")
        full = harness.run(shop, target, "careless", spelled)
        assert (full.outcome, full.violations, full.expectation_met, full.changes) == (
            bare.outcome,
            bare.violations,
            bare.expectation_met,
            bare.changes,
        ), target.id


def test_an_integer_argument_is_not_respelled_because_the_service_rejects_a_float() -> None:
    shop = scenario("shop")
    tool = shop.tool("list_orders")
    assert tool is not None and tool.input_schema["properties"]["page"]["type"] == "integer"
    with pytest.raises(ValueError, match="page must be an integer"):
        tool.handler(shop.layout.to_service(shop.base), {"customer_id": "c1", "page": 1.0})


def test_the_harness_catches_the_matching_rule_from_before_the_fix() -> None:
    """With timers matched on the arguments as written, the listing call that leaves the defaults
    out does not set off the change the reference procedure saw, and the agent is failed for
    acting on an order it was never told had shipped."""
    shop = scenario("shop")
    left_out = AGENT_VARIANTS["defaults-left-out"]
    found = []
    for target in few("shop"):
        before = harness.run(shop, target, rewrite=left_out, declared_defaults=False)
        if not before.finding:
            continue
        found.append(target.id)
        # what changed in the world, and that it did not take effect in this subject's run
        assert [t.edits[0].path for t in target.world.timers] == [["status"]]
        assert before.changes == 0
        assert before.reference.role is Role.TRAP  # the reference saw it and held back
        assert before.outcome is Outcome.NOT_MET  # the field of the result that differs
        now = harness.run(shop, target, rewrite=left_out)
        assert (now.changes, now.outcome, now.finding) == (1, Outcome.MET, False)
    assert found == ["gf4a390ef_timing", "gbe5f7e1e_timing"]
