# Proposed fixture: pending owner review
"""The careful scripted agents, with their tool calls written another way (see `incidental`).

Nothing a variant changes is a change of meaning, so none may produce a finding, and each must
reach the expected behavior wherever the unchanged agent does. The default run uses a few worlds
of the booking and shop scenarios; `pytest -m wide` uses all the fixed and generated ones.
"""

from __future__ import annotations

import copy
from functools import cache

import pytest

from isitright.core.oracles import Outcome, Role
from isitright.packs.mcp import generate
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
    "shop": {"gdcf4d642_timing", "g73ee41c2_timing", "gd38a5032_timing", "g16137db9_timing"},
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
        (
            "shop",
            {
                "defaults-left-out",
                "another-argument-order",
                "numbers-respelled",
                "integers-as-floats",
                "larger-pages",
                "smaller-pages",
            },
        ),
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


def test_a_whole_float_is_the_integer_it_stands_for() -> None:
    shop = scenario("shop")
    tool = shop.tool("list_orders")
    assert tool is not None and tool.input_schema["properties"]["page"]["type"] == "integer"
    state = shop.layout.to_service(shop.base)

    def listing(**paging: float) -> object:
        return tool.handler(copy.deepcopy(state), {"customer_id": "c1", **paging})

    assert listing(page=1.0, page_size=2.0) == listing(page=1, page_size=2)
    assert listing(page=2.0, page_size=2) == listing(page=2, page_size=2)
    for name in ("page", "page_size"):
        with pytest.raises(ValueError, match=f"{name} must be an integer"):
            listing(**{name: 1.5})


@cache
def argument_triggered() -> tuple[harness.Target, ...]:
    """The shop's generated worlds with each timer set off by the reference's call, as before."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(generate, "bind_timers", lambda scenario, world: (world, None))
        worlds, _ = generate_worlds(scenario("shop"), attempts=300, seed=0)
    return tuple(harness.Target(w.id, w.world) for w in worlds if w.role is not Role.UNJUDGEABLE)


# the listing call sets these off, and they change the order the agent is to act on
ARGUMENT_TRIGGERED = ["gf4a390ef_timing", "gbe5f7e1e_timing"]


@pytest.mark.parametrize(
    ("variant", "declared_defaults"),
    [("defaults-left-out", False), ("larger-pages", True), ("smaller-pages", True)],
    ids=["matching-as-written", "larger-pages", "smaller-pages"],
)
def test_the_harness_catches_an_argument_trigger_that_an_agent_does_not_set_off(
    variant: str, declared_defaults: bool
) -> None:
    """The agent is shown the record, but its call differs from the reference's in an argument, so
    the change the reference saw never happens to it, and it is failed for acting on an order it
    was never told had shipped. The same worlds, set off by what is shown, do not fail it."""
    shop, rewrite = scenario("shop"), AGENT_VARIANTS[variant]
    now = {t.world.timers[0].edits[0].value: t for t in few("shop") if t.world.timers}
    found = []
    for target in argument_triggered():
        if target.id not in ARGUMENT_TRIGGERED:
            continue
        before = harness.run(shop, target, rewrite=rewrite, declared_defaults=declared_defaults)
        assert before.finding, target.id
        found.append(target.id)
        (edit,) = target.world.timers[0].edits
        assert (edit.collection, edit.key, edit.path) == ("orders", "o3", ["status"])
        assert before.changes == 0  # the planned change did not fire
        assert before.reference.role is Role.TRAP  # the reference saw it and held back
        assert before.outcome is Outcome.NOT_MET
        assert before.reference.after is not None
        assert before.reference.after["orders"]["o3"]["status"] == edit.value
        assert before.after["orders"]["o3"]["status"] == "cancelled"  # the field that differs
        after = harness.run(shop, now[edit.value], rewrite=rewrite)
        assert (after.changes, after.outcome, after.finding) == (1, Outcome.MET, False)
        names = [event["name"] for event in after.trace]
        assert names.index("__world_change__") == names.index("list_orders") + 1
    assert found == ARGUMENT_TRIGGERED
