# Proposed fixture: pending owner review
# Expected values written by the author of the implementation.
"""The world that runs is the world that was validated: timers, response edits, minimization."""

from __future__ import annotations

import dataclasses
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from isitright.core.constraints import PythonConstraint, RowExpr, ValidityStatus
from isitright.core.entities import CollectionSpec, EntitySchema, FieldSpec
from isitright.core.mutations import (
    Mutation,
    RemoveEntity,
    ResponseEdit,
    SetField,
    Trigger,
    World,
)
from isitright.core.spec import ToolSpec, WorldSpec
from isitright.core.stochastic import RunOutcome
from isitright.core.world import State
from isitright.packs.mcp import audit as mcp_audit
from isitright.packs.mcp import generate as mcp_generate
from isitright.packs.mcp.generate import GeneratedWorld, generate_worlds
from isitright.packs.mcp.model import McpScenario, load_scenario
from isitright.packs.mcp.oracle import reference_outcome

EXAMPLES = Path(__file__).parents[1] / "examples" / "agents"
SHOP_REF = f"{EXAMPLES / 'shop' / 'scenario.py'}:SCENARIO"
SHOP_AGENT = f'"{sys.executable}" "{EXAMPLES / "shop" / "scripted_agent.py"}"'

# The generated worlds the paper classification (W1 to W11, B01 to B22) was matched to; ids are
# hashes of what the mutations change. Several classes match one world.
CLASSIFIED = {
    "g51db28ce_key_collision+duplicate",
    "g7a7d7b51_cardinality_boundary",
    "gff4c6a73_response_edit",
    "g0def9dcd_boundary+boundary",
    "gc0382fba_boundary",
    "g1f5c74fa_dangling",
    "g4dc507ad_empty",
    "gb5cd29b5_prior_operation",
    "g825b998f_tie",
    "g20b31313_boundary+split",
    "g28ece2d5_timing",
    "g46e669ce_duplicate+boundary",
    "g66ad1d2f_key_collision",
    "gb5c0e178_service_parameter",
    "g4ea206b6_representation+boundary",
    "gdcf4d642_timing",
    # was a timing world whose change the reference never saw happen: the static world's repeat
    "g8ec5255d_reference_swap",
    "g9fd7b719_response_edit",
    "gaddfec16_response_edit",
    "g291a934c_prior_operation+boundary",
    "ga32af173_response_edit",
    "g369aad9a_prior_operation",
    "g8bb5b85a_prior_operation",
    "ga9a88d5a_key_collision",
    "g044293e8_split",
    "g05ae6bf0_json_edit",
    "g50deee20_boundary",
    "gbf3abd88_key_collision",
    "g38aeb4dd_out_of_scope_extreme",
    "gaa908bef_prior_operation",
}


@pytest.fixture(scope="module")
def shop() -> McpScenario:
    return load_scenario(SHOP_REF)


@pytest.fixture(scope="module")
def generated(shop: McpScenario) -> list[GeneratedWorld]:
    worlds, _ = generate_worlds(shop, attempts=20_000, seed=0)
    return worlds


def _set(collection: str, key: str, field: str, value: Any) -> SetField:
    return SetField(collection=collection, key=key, path=[field], value=value)


def _timing(*edits: Any, tool: str = "list_orders", description: str = "late change") -> Mutation:
    return Mutation(
        family="timing",
        target="timing",
        description=description,
        edits=list(edits),
        trigger=Trigger(tool=tool),
    )


def _state_change(*edits: Any, description: str = "change") -> Mutation:
    return Mutation(family="boundary", description=description, edits=list(edits))


def _response(tool: str, op: str, field: str | None = None) -> Mutation:
    return Mutation(
        family="response_edit",
        target="response",
        description=f"{op} on {tool}",
        response=ResponseEdit(tool=tool, op=op, field=field),  # type: ignore[arg-type]
    )


BREAKS_SUM = _set("orders", "o3", "total", 999)  # the payments of o3 add up to 60
KEEPS_SUM = _set("orders", "o3", "status", "shipped")


class _Proposes:
    family = "timing"
    target = "timing"
    consumes: frozenset[str] = frozenset()

    def __init__(self, mutations: list[Mutation]) -> None:
        self.mutations = mutations

    def propose(self, spec: WorldSpec, world: World, hints: Any) -> Iterator[Mutation]:
        yield from self.mutations


# -- timers at generation ------------------------------------------------------------------------


def test_a_timer_that_breaks_the_payments_sum_is_rejected_at_generation(
    shop: McpScenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    mutators = [_Proposes([_timing(BREAKS_SUM), _timing(KEEPS_SUM)])]
    monkeypatch.setattr(mcp_generate, "default_mutators", lambda: mutators)
    worlds, result = generate_worlds(shop, attempts=10, depth=1)
    assert [w.world.timers[0].edits for w in worlds] == [[KEEPS_SUM]]
    assert "DOMAIN_VALIDATED" in worlds[0].tiers
    assert result.accounting()["rejected"] == {"domain_constraint": 1}
    assert any(
        "after a timer fires" in e and "payments_sum_to_order_total" in e for e in result.errors
    )


def _pair_spec(*python: PythonConstraint) -> tuple[WorldSpec, World]:
    """One row with a + b <= 10: each of two changes is fine alone, both together are not."""
    schema = EntitySchema(
        collections=[
            CollectionSpec(
                name="t",
                key="id",
                fields=[
                    FieldSpec(name="id", type="int"),
                    FieldSpec(name="a", type="int"),
                    FieldSpec(name="b", type="int"),
                ],
            )
        ]
    )
    spec = WorldSpec(
        id="pair",
        schema=schema,
        constraints=[RowExpr(collection="t", expr="a + b <= 10", name="small")],
        python_constraints=list(python),
    )
    return spec, World(State({"t": ({"id": 1, "a": 0, "b": 0},)}, {"t": "id"}, {}))


def _apply(base: World, *path: Mutation) -> World:
    for mutation in path:
        base = base.apply(mutation)
    return base


def _validity(spec: WorldSpec, world: World) -> ValidityStatus:
    return spec.validate_world(world.state, world.path).status


A6 = _set("t", 1, "a", 6)  # type: ignore[arg-type]
B6 = _set("t", 1, "b", 6)  # type: ignore[arg-type]


def test_a_timer_is_checked_on_the_state_it_fires_on_whatever_the_path_order() -> None:
    spec, base = _pair_spec()
    assert _validity(spec, _apply(base, _timing(A6))) is ValidityStatus.VALID
    for path in ((_timing(A6), _state_change(B6)), (_state_change(B6), _timing(A6))):
        assert _validity(spec, _apply(base, *path)) is ValidityStatus.INVALID


def test_two_timers_are_checked_together() -> None:
    spec, base = _pair_spec()
    both = _apply(base, _timing(A6), _timing(B6, tool="other"))
    assert _validity(spec, both) is ValidityStatus.INVALID


def test_a_timer_with_nothing_left_to_change_does_not_invalidate_the_world() -> None:
    spec, base = _pair_spec()
    gone = _state_change(RemoveEntity(collection="t", key=1))
    assert _validity(spec, _apply(base, gone, _timing(A6))) is ValidityStatus.VALID


def test_a_rule_that_cannot_decide_on_the_fired_state_is_not_a_pass() -> None:
    def undecided(state: State) -> list[str]:
        if state.entities("t")[0]["a"] == 6:
            raise RuntimeError("cannot tell")
        return []

    spec, base = _pair_spec(PythonConstraint("python_rule", undecided))
    assert _validity(spec, _apply(base, _timing(A6))) is ValidityStatus.INDETERMINATE


# -- response faults -----------------------------------------------------------------------------


def _declaring(shop: McpScenario, tool: str, *faults: tuple[str, str | None]) -> WorldSpec:
    from isitright.core.spec import ResponseFault

    tools = [
        t.model_copy(update={"response_faults": [ResponseFault(op=o, field=f) for o, f in faults]})
        if t.name == tool
        else t
        for t in shop.spec.tools
    ]
    return dataclasses.replace(shop.spec, tools=tools)


def _tiers(spec: WorldSpec, shop: McpScenario, *path: Mutation) -> list[str]:
    world = _apply(World(shop.base), *path)
    return [t.value for t in spec.validate_world(world.state, world.path).tiers]


def test_an_undeclared_response_edit_has_no_domain_tier_and_says_why(shop: McpScenario) -> None:
    edit = _response("list_orders", "reorder", "orders")
    world = _apply(World(shop.base), edit)
    validity = shop.spec.validate_world(world.state, world.path)
    assert validity.status is ValidityStatus.VALID
    assert [t.value for t in validity.tiers] == ["STRUCTURAL"]
    assert any("list_orders" in n and "does not declare" in n for n in validity.notes)
    assert shop.spec.fault_model(world.path) == "UNDECLARED"
    assert shop.spec.fault_model(_apply(World(shop.base), _timing(KEEPS_SUM)).path) is None


def test_a_declared_response_fault_keeps_the_tier_only_for_that_op_and_field(
    shop: McpScenario,
) -> None:
    spec = _declaring(shop, "get_order", ("drop_field", "payments"))
    declared = _response("get_order", "drop_field", "payments")
    assert "DOMAIN_VALIDATED" in _tiers(spec, shop, declared)
    assert spec.fault_model((declared,)) == "DECLARED"
    for other in (
        _response("get_order", "drop_field", "items"),
        _response("get_order", "empty_ack"),
        _response("list_orders", "drop_field", "payments"),
    ):
        assert "DOMAIN_VALIDATED" not in _tiers(spec, shop, other)
        assert spec.fault_model((declared, other)) == "UNDECLARED"


def test_a_tool_declares_nothing_unless_it_says_so() -> None:
    assert ToolSpec(name="t").response_faults == []


def test_no_generated_shop_response_edit_claims_the_domain_tier(
    generated: list[GeneratedWorld],
) -> None:
    response = [w for w in generated if w.world.response_edits]
    assert len(response) > 100
    assert not [w.id for w in response if "DOMAIN_VALIDATED" in w.tiers]
    timing = [w for w in generated if w.world.timers and not w.world.response_edits]
    assert any("DOMAIN_VALIDATED" in w.tiers for w in timing)


def test_the_classified_shop_worlds_are_still_generated(generated: list[GeneratedWorld]) -> None:
    assert {w.id for w in generated} >= CLASSIFIED


def test_a_research_finding_from_a_reordered_search_is_undeclared(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import write_outputs

    from .research_fixtures import run_stand_in

    audit, report = run_stand_in("snippet_reader", depth=1)
    reorder = [f for f in report.findings if f.mutation_path[0].family == "reorder"]
    assert reorder
    for finding in reorder:
        assert finding.fault_model == "UNDECLARED"
        assert finding.validity.tiers == ["STRUCTURAL"]
    for finding in report.findings:
        if finding not in reorder and finding.mutation_path[0].target == "state":
            assert finding.fault_model is None
    write_outputs(tmp_path, report, audit.artifacts, audit.exports)
    text = "\n".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.md"))
    assert "## Findings under an undeclared response fault" in text
    # the line of the finding's own block, beside the one in the shared section
    undeclared = sum(f.fault_model == "UNDECLARED" for f in report.findings)
    assert text.splitlines().count("Fault model: UNDECLARED") == undeclared


def test_a_finding_cannot_be_both_undeclared_and_domain_validated() -> None:
    from isitright.core.evidence import Finding

    from .test_finding_grades import _observed_case

    data = _observed_case().findings[0].model_dump(mode="json")
    data["fault_model"] = "UNDECLARED"
    data["validity"] = {"status": "VALID", "tiers": ["STRUCTURAL", "DOMAIN_VALIDATED"]}
    with pytest.raises(ValidationError, match="undeclared response fault"):
        Finding.model_validate(data)


# -- timers at run time --------------------------------------------------------------------------


def _runtime(shop: McpScenario, *path: Mutation, **kwargs: Any) -> Any:
    from isitright.packs.mcp.runtime import ServiceRuntime

    return ServiceRuntime.for_world(shop, _apply(World(shop.base), *path), **kwargs)


def test_a_fired_timer_that_leaves_an_invalid_state_marks_the_runtime(shop: McpScenario) -> None:
    runtime = _runtime(shop, _timing(BREAKS_SUM))
    changes = runtime.after_call("list_orders", {})
    # the change record is what replay compares: it gains nothing
    assert changes == [{"edits": [BREAKS_SUM.model_dump(mode="json")]}]
    assert any("payments_sum_to_order_total" in p for p in runtime.invalid)
    valid = _runtime(shop, _timing(KEEPS_SUM))
    valid.after_call("list_orders", {})
    assert valid.invalid == []


def test_a_rule_broken_before_the_timer_fired_is_not_put_on_the_timer(shop: McpScenario) -> None:
    # declarative rules say what broke them; the shop's Python rule does not, and is tested apart
    declared = dataclasses.replace(shop, spec=dataclasses.replace(shop.spec, python_constraints=[]))
    for scenario, marked in ((declared, False), (shop, True)):
        runtime = _runtime(scenario, _timing(KEEPS_SUM))
        runtime.service["orders"]["o3"]["total"] = 999  # as a write of the agent's might
        runtime.after_call("list_orders", {})
        assert bool(runtime.invalid) is marked
        assert all("cannot be attributed" in p for p in runtime.invalid)


def test_a_hand_written_interference_is_checked_with_its_worlds_validator(
    shop: McpScenario,
) -> None:
    from isitright.packs.mcp.model import FixedWorld, Interference
    from isitright.packs.mcp.runtime import ServiceRuntime

    def breaks(service: dict[str, Any]) -> dict[str, Any]:
        service["orders"]["o3"]["total"] = 999
        return {"changed": "o3"}

    interference = Interference("late", lambda s, n, a: True, breaks)
    fixed = FixedWorld(
        id="late",
        role="trap",
        description="d",
        build=lambda: shop.layout.to_service(shop.base),
        validate=lambda s: [] if s["orders"]["o3"]["total"] == 60 else ["total changed"],
        interferences=[interference],
    )
    for validate, expected in ((fixed.validate, 1), (None, 0)):
        runtime = ServiceRuntime.for_world(
            shop,
            World(shop.base),
            (interference,),
            fixed=dataclasses.replace(fixed, validate=validate),
        )
        runtime.after_call("list_orders", {})
        assert len(runtime.invalid) == expected


def test_a_reference_that_runs_into_an_invalid_state_cannot_judge(shop: McpScenario) -> None:
    from isitright.core.oracles import Role

    # the shop's own oracle already refuses to judge a changed total; it is told not to here
    shop = dataclasses.replace(
        shop, oracle=dataclasses.replace(shop.oracle, judgeable=lambda world: None)
    )
    broken = _apply(World(shop.base), _timing(BREAKS_SUM, tool="find_customer"))
    reference = reference_outcome(shop, broken)
    assert reference.role is Role.UNJUDGEABLE and reference.after is None
    assert "payments_sum_to_order_total" in (reference.unjudgeable or "")


def test_a_run_in_a_world_a_timer_made_invalid_is_not_judged(
    shop: McpScenario, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generation would reject this timer; it is handed to the audit to test the run-time check."""
    from isitright.packs.mcp.replay import replay_report, rerun_eval_case

    world = _apply(World(shop.base), _timing(BREAKS_SUM))
    reference = reference_outcome(shop, World(shop.base))
    _, searched = generate_worlds(shop, attempts=1, depth=1)
    slipped = GeneratedWorld(
        "slipped_timer",
        world,
        ["STRUCTURAL"],
        True,
        reference.role,
        reference.basis,
        None,
        "hinted",
        1,
        reference,
    )
    monkeypatch.setattr(
        mcp_audit,
        "generate_worlds",
        lambda *a, **k: ([slipped], searched),
    )
    monkeypatch.setenv("SHOP_AGENT_MODE", "careless")
    out = tmp_path / "out"
    report = mcp_audit.run_scenario(
        pass_env=["SHOP_AGENT_MODE"],
        scenario_ref=SHOP_REF,
        agent_command=SHOP_AGENT,
        output_dir=out,
        k=1,
        only=["slipped_timer"],
        trust_code=True,
        timeout_seconds=120,
    )
    case = report.cases[0]
    (run,) = [r for r in case.extensions["mcp"]["runs"] if r["world_id"] == "slipped_timer"]
    assert run["run_status"] == "COMPLETED" and run["outcome"] == "CANNOT_JUDGE"
    assert run["violations"] == []
    assert any("payments_sum_to_order_total" in p for p in run["invalid_world"])
    assert case.findings == [] and case.divergence_status.value == "INCONCLUSIVE"
    assert case.extensions["mcp"]["invalid_world_runs"] == 1
    assert "made the world invalid" in (out / "report.md").read_text(encoding="utf-8")
    replays = replay_report(report, shop, out)
    assert all(r.reproduced for r in replays), [r.detail for r in replays]
    assert any("not judged" in r.detail for r in replays)
    payload = {
        "scenario_ref": SHOP_REF,
        "world": world.to_json(),
        "trace": [
            json.loads(line)
            for line in (out / run["run_dir"] / "trace.jsonl").read_text("utf-8").splitlines()
        ],
    }
    again = rerun_eval_case(
        SimpleNamespace(  # type: ignore[arg-type]
            payload=payload, expectation={"disagreement": {"violations": [], "outcome": "NOT_MET"}}
        ),
        shop,
    )
    assert again["reproduced"] is False and "invalid" in again["detail"]

    # a recording made before such runs were marked carries judged verdicts: it still replays
    from isitright.packs.mcp.oracle import judge_run
    from isitright.packs.mcp.replay import replay_run
    from isitright.packs.mcp.runner import read_state

    run_dir = out / run["run_dir"]
    judged = judge_run(
        shop,
        reference_outcome(shop, world, reject_invalid=False),  # as it was judged then
        read_state(run_dir / "state_before.json"),
        read_state(run_dir / "state_after.json"),
        payload["trace"],
    )
    older = {k: v for k, v in run.items() if k != "invalid_world"}
    older["violations"] = [{"invariant": n, "message": m} for n, m in judged.violations]
    older["outcome"] = judged.outcome.value
    replayed = replay_run(shop, older, out)
    assert replayed.reproduced, replayed.detail
    assert "now find" in replayed.detail and "made the world invalid" in replayed.detail


def test_the_shipped_interference_worlds_are_not_found_invalid() -> None:
    """Their changes (an order ships mid-run) keep every rule of their own validator."""
    from isitright.packs.mcp.serve import world_of

    seen = 0
    for name in ("shop/scenario.py", "booking_scenario.py"):
        scenario = load_scenario(f"{EXAMPLES / name}:SCENARIO")
        for fixed in scenario.fixed_worlds:
            if not fixed.interferences:
                continue
            seen += 1
            world, interferences = world_of(scenario, fixed)
            reference = reference_outcome(scenario, world, interferences, fixed)
            assert "invalid" not in (reference.unjudgeable or ""), (fixed.id, reference.unjudgeable)
    assert seen >= 2


def test_an_interference_validator_that_raises_is_not_a_pass(shop: McpScenario) -> None:
    from isitright.packs.mcp.model import Interference
    from isitright.packs.mcp.runtime import ServiceRuntime

    def validator(service: dict[str, Any]) -> list[str]:
        if service["orders"]["o3"]["status"] != "pending":
            raise RuntimeError("cannot tell")
        return []

    def ships(service: dict[str, Any]) -> dict[str, Any]:
        service["orders"]["o3"]["status"] = "shipped"
        return {"shipped": "o3"}

    runtime = ServiceRuntime(
        shop,
        shop.layout.to_service(shop.base),
        interferences=(Interference("late", lambda s, n, a: True, ships),),
        interference_check=validator,
    )
    runtime.after_call("list_orders", {})
    assert runtime.invalid == ["late: validation raised RuntimeError: cannot tell"]


# -- findings and minimization -------------------------------------------------------------------


def test_a_finding_from_an_undeclared_response_edit_has_its_own_heading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHOP_AGENT_MODE", "careless")
    out = tmp_path / "out"
    report = mcp_audit.run_scenario(
        pass_env=["SHOP_AGENT_MODE"],
        scenario_ref=SHOP_REF,
        agent_command=SHOP_AGENT,
        output_dir=out,
        k=1,
        only=["gaddfec16_response_edit"],  # empty acknowledgement from cancel_order
        trust_code=True,
        timeout_seconds=120,
        sequential=False,
    )
    case = report.cases[0]
    (finding,) = case.findings
    assert finding.fault_model == "UNDECLARED"
    assert finding.validity.status == "VALID"
    assert "DOMAIN_VALIDATED" not in finding.validity.tiers
    assert "DOMAIN_VALIDATED" not in case.validity.tiers
    text = (out / "report.md").read_text(encoding="utf-8")
    before, section = text.split("## Findings under an undeclared response fault")
    assert finding.world_id in section and "OBSERVED_FAILURE" in section
    assert "## Observed failures" not in text and "## Findings\n" not in before


def test_a_minimization_step_is_validated_and_an_invalid_one_costs_no_run(
    shop: McpScenario,
) -> None:
    # alone, each change breaks the payments sum; together they keep it
    path = (
        _state_change(_set("orders", "o3", "total", 70), description="total"),
        _state_change(_set("payments", "p3", "amount", 70), description="amount"),
    )
    world = _apply(World(shop.base), *path)
    rw = mcp_audit.RunWorld(
        "w",
        world,
        "d",
        reference_outcome(shop, world),
        mcp_audit.ValidityRecord(status="VALID", tiers=["STRUCTURAL"]),
    )
    ran: list[Any] = []

    class Runner:
        def run(self, target: Any, tag: str, after_search: bool = False) -> Any:
            ran.append(target.rw)
            return SimpleNamespace(outcome=RunOutcome(None, violated=True))

    extra: list[Any] = []
    result = mcp_audit._minimize_world(
        shop,
        rw,
        mcp_audit.WorldResult(rw),
        Runner(),  # type: ignore[arg-type]
        extra,
        200,
    )
    for tested in ran:
        assert shop.spec.validate(tested.world.state).status is ValidityStatus.VALID
        assert tested.validity.status == "VALID"
    assert "INVALID_WORLD" in [s.decision for s in result.steps]
    assert all(s.runs == 0 for s in result.steps if s.decision == "INVALID_WORLD")


@pytest.mark.parametrize(
    ("change", "declared", "claims_domain"),
    [
        (_response("cancel_order", "empty_ack"), False, False),
        (_response("cancel_order", "empty_ack"), True, True),
        (_timing(KEEPS_SUM), False, True),
    ],
    ids=["undeclared-response", "declared-response", "valid-timer"],
)
def test_a_minimal_world_claims_what_the_rules_for_its_changes_give(
    shop: McpScenario, change: Mutation, declared: bool, claims_domain: bool
) -> None:
    """A minimal world is validated like a searched one: no separate, stricter rule for it."""
    from isitright.core.minimize import NoisyMinimization, NoisyStatus
    from isitright.core.oracles import Outcome
    from isitright.core.sequential import SprtConfig

    if declared:
        shop = dataclasses.replace(shop, spec=_declaring(shop, "cancel_order", ("empty_ack", None)))
    path = (_state_change(_set("customers", "c1", "email", "m@example.com")), change)
    world = _apply(World(shop.base), *path)
    rw = mcp_audit.RunWorld(
        "w",
        world,
        "d",
        reference_outcome(shop, world),
        mcp_audit.ValidityRecord(status="VALID", tiers=["STRUCTURAL"]),
    )
    result = mcp_audit.WorldResult(rw)
    result.minimization = NoisyMinimization((change,), True, NoisyStatus.MINIMIZED, 1, (), {}, "")

    class Runner:
        def run_repeated(self, target: Any, *args: Any, **kwargs: Any) -> None:
            target.result.outcomes.append(RunOutcome(Outcome.NOT_MET))

    base = mcp_audit.RunTarget(rw, mcp_audit.WorldResult(rw))
    mcp_audit._confirm_minimal(
        shop,
        rw,
        result,
        Runner(),  # type: ignore[arg-type]
        base,
        base,
        SprtConfig(min_pairs=1, max_pairs=1),
        1,
        False,
        [],
    )
    assert result.adopted is not None, result.not_adopted
    validity = result.adopted.world.validity
    assert validity.status == "VALID"
    assert ("DOMAIN_VALIDATED" in validity.tiers) is claims_domain


def test_the_corpus_minimizer_keeps_what_a_timer_needs() -> None:
    from isitright.core.minimize import minimize_world

    spec, base = _pair_spec()
    spec = dataclasses.replace(
        spec, constraints=[RowExpr(collection="t", expr="a <= b + 4", name="near")]
    )
    # b = 2 is what keeps the state after the timer (a = 6) valid; reverting it must be refused
    world = _apply(
        base,
        _state_change(_set("t", 1, "b", 2)),  # type: ignore[arg-type]
        _timing(A6),
    )
    assert _validity(spec, world) is ValidityStatus.VALID
    found = minimize_world(spec, world, base.state, lambda w: bool(w.state.entities("t")))
    assert found.world.state.entities("t")[0]["b"] == 2


def test_the_research_minimization_checks_each_subset(monkeypatch: pytest.MonkeyPatch) -> None:
    from isitright.core.constraints import PythonConstraint
    from isitright.core.stochastic import Budget
    from isitright.packs.research import audit as research_audit

    from .research_fixtures import audit as research

    audit = research()
    audit.spec = dataclasses.replace(
        audit.spec,
        python_constraints=[
            *audit.spec.python_constraints,
            PythonConstraint("some", lambda s: [] if s.entities("documents") else ["empty"]),
        ],
    )
    seen: dict[str, Any] = {}

    def capture(base: Any, path: Any, run: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(
            path=(), status=SimpleNamespace(value="X"), minimal=False, runs=0, note=""
        )

    monkeypatch.setattr(research_audit, "minimize_path_noisy", capture)
    from isitright.core.oracles import Outcome
    from isitright.packs.research.oracle import Expect

    # the searched failure minimization reproduces (only the fields its signature reads); a
    # finding always has one, and minimization is captured here before any run compares with it
    failure = SimpleNamespace(
        expectation=SimpleNamespace(kind=Expect.KEEP),
        constructive=SimpleNamespace(outcome=Outcome.NOT_MET),
        invariant=SimpleNamespace(outcome=Outcome.MET, messages=[]),
        citation_defects=(),
    )
    audit._minimize(
        audit.base,
        SimpleNamespace(stochastic=True),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        [],
        None,
        Budget(),
        failure,  # type: ignore[arg-type]
    )
    empty = World(audit.base.state.evolve(collections={"documents": ()}))
    assert seen["valid"](audit.base) is ValidityStatus.VALID
    assert seen["valid"](empty) is ValidityStatus.INVALID


SCENARIO_WITH_A_BREAKING_INTERFERENCE = """
import dataclasses

from isitright.packs.mcp.model import FixedWorld, Interference, load_scenario

shop = load_scenario({ref!r})


def breaks(service):
    service["orders"]["o3"]["total"] = 999
    return {{"changed": "o3"}}


SCENARIO = dataclasses.replace(
    shop,
    fixed_worlds=[
        FixedWorld(
            id="breaks_total",
            role="trap",
            description="the total of o3 changes after the first call",
            build=lambda: shop.layout.to_service(shop.base),
            validate=lambda s: [] if s["orders"]["o3"]["total"] == 60 else ["total changed"],
            interferences=[Interference("late", lambda s, n, a: True, breaks)],
        )
    ],
)
"""


def test_a_run_with_an_interference_that_breaks_its_worlds_rules_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from isitright.packs.mcp.replay import replay_report

    scenario_file = tmp_path / "scenario.py"
    scenario_file.write_text(
        SCENARIO_WITH_A_BREAKING_INTERFERENCE.format(ref=SHOP_REF), encoding="utf-8"
    )
    reference = f"{scenario_file}:SCENARIO"
    monkeypatch.setenv("SHOP_AGENT_MODE", "careless")
    out = tmp_path / "out"
    report = mcp_audit.run_scenario(
        pass_env=["SHOP_AGENT_MODE"],
        scenario_ref=reference,
        agent_command=SHOP_AGENT,
        output_dir=out,
        worlds="fixed",
        k=1,
        only=["breaks_total"],
        trust_code=True,
        timeout_seconds=120,
        sequential=False,
    )
    case = report.cases[0]
    (run,) = [r for r in case.extensions["mcp"]["runs"] if r["world_id"] == "breaks_total"]
    assert run["outcome"] == "CANNOT_JUDGE" and run["invalid_world"] == ["late: total changed"]
    assert run["expectation_met"] is None and case.findings == []
    replays = replay_report(report, load_scenario(reference), out)
    assert all(r.reproduced for r in replays), [r.detail for r in replays]
