# Proposed fixture: pending owner review
# Expected values written by the author of the implementation.
"""What was not judged is not evidence: minimization, gates, caps, attribution, replay, bounds."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from isitright.core.constraints import PythonConstraint, Range, RowExpr, ValidityStatus
from isitright.core.entities import CollectionSpec, EntitySchema, FieldSpec
from isitright.core.evidence import (
    DivergenceStatus,
    FailOn,
    LiveFailOn,
    ValidityRecord,
    evidence_strength,
    policy_triggered,
)
from isitright.core.minimize import NoisyStatus, minimize_path_noisy
from isitright.core.mutations import (
    AddEntity,
    Mutation,
    ResponseEdit,
    SetField,
    Trigger,
    World,
)
from isitright.core.oracles import Outcome
from isitright.core.spec import ResponseFault, WorldSpec
from isitright.core.stochastic import RunOutcome, rate_claim, stability_counts_only
from isitright.core.world import State
from isitright.packs.mcp import audit as mcp_audit
from isitright.packs.mcp.model import McpScenario, load_scenario
from isitright.packs.mcp.oracle import judge_run, reference_outcome
from isitright.packs.mcp.replay import replay_run, rerun_eval_case
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime

EXAMPLES = Path(__file__).parents[1] / "examples" / "agents"
SHOP_REF = f"{EXAMPLES / 'shop' / 'scenario.py'}:SCENARIO"

BAD, GOOD, UNJUDGED = (
    RunOutcome(Outcome.NOT_MET),
    RunOutcome(Outcome.MET),
    RunOutcome(Outcome.CANNOT_JUDGE),
)
ERRORED = RunOutcome(None, error=True)


@pytest.fixture(scope="module")
def shop() -> McpScenario:
    return load_scenario(SHOP_REF)


def _set(collection: str, key: Any, field: str, value: Any) -> SetField:
    return SetField(collection=collection, key=key, path=[field], value=value)


def _change(*edits: Any, name: str = "change") -> Mutation:
    return Mutation(family="boundary", description=name, edits=list(edits))


def _timing(*edits: Any, tool: str = "list_orders") -> Mutation:
    return Mutation(
        family="timing",
        target="timing",
        description="late",
        edits=list(edits),
        trigger=Trigger(tool=tool),
    )


def _apply(base: World, *path: Mutation) -> World:
    for mutation in path:
        base = base.apply(mutation)
    return base


# -- noisy minimization ---------------------------------------------------------------------------


def _two_step_path() -> tuple[World, list[Mutation]]:
    base = World(State({"t": ({"id": 1, "a": 0, "b": 0},)}, {"t": "id"}, {}))
    return base, [_change(_set("t", 1, "a", 1), name="a"), _change(_set("t", 1, "b", 1), name="b")]


def test_a_subset_that_is_never_judged_is_not_evidence_of_non_failure() -> None:
    base, path = _two_step_path()

    def run(world: World) -> bool | None:
        return True if len(world.path) == 2 else None  # every smaller world: unjudged

    result = minimize_path_noisy(base, path, run)
    assert result.status is NoisyStatus.INCONSISTENT and not result.minimal
    assert len(result.path) == 2 and "judged" in result.note
    stalled = result.steps[-1]
    assert (stalled.decision, stalled.runs, stalled.bad) == ("INSUFFICIENT_JUDGED", 0, 0)
    assert stalled.unjudged == 5
    # the unjudged runs used the execution budget
    assert result.runs == result.steps[0].runs + 5


def test_unjudged_runs_use_the_budget_and_are_not_observations() -> None:
    base, path = _two_step_path()
    calls: list[int] = []

    def run(world: World) -> bool | None:
        calls.append(1)
        return None if len(calls) % 3 == 0 else True

    result = minimize_path_noisy(base, path, run, max_runs=100)
    assert result.runs == len(calls)
    assert sum(s.runs + s.unjudged for s in result.steps) == len(calls)
    assert all(s.bad == s.runs for s in result.steps if s.runs)


def _rw(shop: McpScenario, world: World) -> Any:
    return mcp_audit.RunWorld(
        "w", world, "d", reference_outcome(shop, world), ValidityRecord(status="VALID")
    )


def _shop_path() -> tuple[Mutation, Mutation]:
    return (
        _change(_set("customers", "c1", "email", "a@example.com"), name="one"),
        _change(_set("customers", "c1", "email", "b@example.com"), name="two"),
    )


@pytest.mark.parametrize("outcome", [UNJUDGED, ERRORED], ids=["cannot-judge", "errored"])
def test_agents_minimization_does_not_count_an_unjudged_run_as_passing(
    shop: McpScenario, outcome: RunOutcome
) -> None:
    rw = _rw(shop, _apply(World(shop.base), *_shop_path()))

    class Runner:
        def run(self, target: Any, tag: str, after_search: bool = False) -> Any:
            full = len(target.rw.world.path) == 2
            return SimpleNamespace(outcome=BAD if full else outcome)

    result = mcp_audit._minimize_world(
        shop,
        rw,
        mcp_audit.WorldResult(rw),
        Runner(),  # type: ignore[arg-type]
        [],
        200,
    )
    assert result.status is NoisyStatus.INCONSISTENT and not result.minimal
    assert all(s.decision != "NOT_ABOVE" for s in result.steps)


def test_agents_minimization_stops_when_the_budget_refuses_a_run(shop: McpScenario) -> None:
    rw = _rw(shop, _apply(World(shop.base), *_shop_path()))

    class Runner:
        def run(self, target: Any, tag: str, after_search: bool = False) -> Any:
            return None  # the budget is spent

    result = mcp_audit._minimize_world(
        shop,
        rw,
        mcp_audit.WorldResult(rw),
        Runner(),  # type: ignore[arg-type]
        [],
        200,
    )
    assert result.status is NoisyStatus.OUT_OF_RUNS and result.runs == 0


def test_research_minimization_does_not_count_an_errored_run_as_passing() -> None:
    from isitright.core.stochastic import Budget

    from .research_fixtures import audit as research

    audit = research()
    doc = next(iter(audit.base.state.entities("documents")))["id"]
    world = _apply(
        audit.base,
        _change(_set("documents", doc, "title", "one"), name="one"),
        _change(_set("documents", doc, "title", "two"), name="two"),
    )

    from isitright.core.oracles import Outcome
    from isitright.packs.research.oracle import Expect

    # the failure minimization must reproduce (only the fields its signature reads)
    failure = SimpleNamespace(
        expectation=SimpleNamespace(kind=Expect.KEEP),
        constructive=SimpleNamespace(outcome=Outcome.NOT_MET),
        invariant=SimpleNamespace(outcome=Outcome.MET, messages=[]),
        citation_defects=(),
    )

    class Runner:
        def run(self, target: Any, tag: str, after_search: bool = False) -> Any:
            if len(target.world.path) == 2:
                target.result.judged.append(failure)
                return SimpleNamespace(outcome=BAD)
            return SimpleNamespace(outcome=ERRORED)

    audit._runner = Runner()  # type: ignore[assignment]
    final, record = audit._minimize(
        world,
        SimpleNamespace(stochastic=True),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        [GOOD, ERRORED],
        None,
        Budget(),
        failure,  # type: ignore[arg-type]
    )
    assert record["status"] == "INCONSISTENT" and len(final.path) == 2
    assert record["reference_basis"].startswith("0 failed of 1 judged baseline runs")


# -- denominators ---------------------------------------------------------------------------------


def test_an_unjudged_baseline_run_does_not_make_the_baseline_flaky() -> None:
    assert "flaky" not in stability_counts_only([BAD, UNJUDGED, BAD], [BAD], 3).note
    assert "flaky" not in stability_counts_only([GOOD, ERRORED], [BAD], 2).note
    assert "flaky" in stability_counts_only([GOOD, BAD, ERRORED], [BAD], 3).note


def test_a_pair_with_an_unjudged_run_is_not_a_pair_of_the_rate_comparison() -> None:
    baseline = [GOOD] * 12
    world = [BAD] * 6 + [UNJUDGED] * 6
    claim = rate_claim(baseline, world)
    assert claim is None or claim.paired_runs == 6
    full = rate_claim(baseline, [BAD] * 12)
    assert full is not None and full.paired_runs == 12


def test_a_finding_counts_failures_out_of_judged_runs(shop: McpScenario) -> None:
    from isitright.core.stochastic import Budget

    base_rw = mcp_audit.RunWorld(
        "baseline",
        World(shop.base),
        "base",
        reference_outcome(shop, World(shop.base)),
        ValidityRecord(status="VALID", tiers=["STRUCTURAL", "DOMAIN_VALIDATED"]),
        baseline=True,
    )
    rw = _rw(shop, _apply(World(shop.base), _shop_path()[0]))
    result = mcp_audit.WorldResult(rw)
    result.outcomes = [BAD, UNJUDGED, ERRORED]
    run = {"violations": [], "outcome": "NOT_MET", "run_dir": "runs/w/1", "world_id": "w"}
    result.runs = [run]
    result.example = SimpleNamespace(trace=[])  # type: ignore[assignment]
    report = mcp_audit.build_report(
        shop, SHOP_REF, "agent", 3, [mcp_audit.WorldResult(base_rw), result], {}, Budget(), 0.0
    )
    (finding,) = report.cases[0].findings
    assert "in 1 of 1 runs" in finding.headline
    assert finding.divergence["runs_evaluated"] == 1


# -- case-wide validity and the evidence found ----------------------------------------------------


def _mixed_case(case_tiers: list[str], finding_tiers: list[str]) -> Any:
    from .test_finding_grades import _rate_case

    case = _rate_case()
    case.validity = ValidityRecord(status="VALID", tiers=case_tiers)
    case.findings[0].validity = ValidityRecord(status="VALID", tiers=finding_tiers)
    return case


DOMAIN = ["STRUCTURAL", "DOMAIN_VALIDATED"]


@pytest.mark.parametrize("policy", [FailOn.DOMAIN_COUNTEREXAMPLE, LiveFailOn.DOMAIN_COUNTEREXAMPLE])
def test_the_domain_gate_looks_at_the_findings_not_at_the_case(policy: Any) -> None:
    assert policy_triggered(_mixed_case(["STRUCTURAL"], DOMAIN), policy)
    assert not policy_triggered(_mixed_case(DOMAIN, ["STRUCTURAL"]), policy)


def test_a_case_is_ranked_by_its_strongest_finding() -> None:
    assert evidence_strength(_mixed_case(["STRUCTURAL"], DOMAIN)) == 0
    assert evidence_strength(_mixed_case(["STRUCTURAL"], ["STRUCTURAL"])) == 1


def test_a_report_says_how_valid_the_worlds_and_the_findings_were() -> None:
    from .research_fixtures import run_stand_in

    _, report = run_stand_in("snippet_reader", depth=1)
    summary = report.validity_summary
    assert summary is not None
    undeclared = [f for f in report.findings if f.fault_model == "UNDECLARED"]
    assert summary.findings_undeclared_fault == len(undeclared) > 0
    domain = [f for f in report.findings if "DOMAIN_VALIDATED" in f.validity.tiers]
    assert summary.findings.domain_validated == len(domain)
    assert summary.findings.structural_only == len(report.findings) - len(domain)
    assert summary.worlds_run.domain_validated > 0 and summary.worlds_run.structural_only > 0


# -- the research finding cap ---------------------------------------------------------------------


def test_the_finding_cap_changes_neither_status_nor_gate_and_counts_what_it_left_out(
    tmp_path: Path,
) -> None:
    from isitright.packs.research.replaying import write_outputs

    from .research_fixtures import run_stand_in

    _, full = run_stand_in("snippet_reader", depth=1)
    audit, capped = run_stand_in("snippet_reader", depth=1, max_findings=1)
    _, two = run_stand_in("snippet_reader", depth=1, max_findings=2)
    assert len(full.findings) > 2
    assert capped.divergence_status is full.divergence_status
    for policy in LiveFailOn:
        assert policy_triggered(capped, policy) == policy_triggered(full, policy), policy
    # with room for two, a robustness finding is still among them
    assert any(f.fault_model == "UNDECLARED" for f in two.findings)
    cap = capped.extensions["research"]["finding_cap"]
    assert cap["limit"] == 1 and sum(cap["retained"].values()) == 1
    assert cap["discovered"]["undeclared_fault"] > 0
    for key, total in cap["discovered"].items():
        assert total == cap["retained"][key] + cap["omitted"][key]
    omitted = sum(cap["omitted"].values())
    assert omitted == len(full.findings) - 1
    assert f"{omitted} further" in capped.headline
    write_outputs(tmp_path, capped, audit.artifacts, audit.exports)
    text = "\n".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.md"))
    assert "left out by the limit" in text


def test_the_cap_keeps_the_only_rate_increase() -> None:
    from isitright.packs.research.audit import retained_findings

    # (counterexample, domain-validated, undeclared), strongest priority order not assumed
    items = [(False, True, False)] * 3 + [(True, False, True)]
    kept = retained_findings(items, lambda item: item, 1)
    assert kept == [(True, False, True)]
    kept = retained_findings([*items, (True, True, False)], lambda item: item, 1)
    assert kept == [(True, True, False)]


# -- runtime attribution --------------------------------------------------------------------------


def _ranged(shop: McpScenario, *python: PythonConstraint) -> McpScenario:
    spec = dataclasses.replace(
        shop.spec,
        constraints=[Range(path="orders.total", max=100, name="cap")],
        python_constraints=list(python),
    )
    return dataclasses.replace(shop, spec=spec)


def _after(scenario: McpScenario, broken: dict[str, int], *edits: Any) -> list[str]:
    runtime = ServiceRuntime.for_world(scenario, _apply(World(scenario.base), _timing(*edits)))
    for order, total in broken.items():  # as a write of the agent's might
        runtime.service["orders"][order]["total"] = total
    runtime.after_call("list_orders", {})
    return runtime.invalid


STATUS = _set("orders", "o3", "status", "shipped")


def test_a_violation_that_persists_is_not_put_on_the_timer(shop: McpScenario) -> None:
    assert _after(_ranged(shop), {"o3": 200}, STATUS) == []


def test_a_violation_the_timer_changes_marks_the_run_as_ambiguous(shop: McpScenario) -> None:
    (problem,) = _after(_ranged(shop), {"o3": 200}, _set("orders", "o3", "total", 300))
    assert "cannot be attributed" in problem and "o3" in problem


def test_a_violation_that_moves_to_another_entity_marks_the_run(shop: McpScenario) -> None:
    problems = _after(
        _ranged(shop),
        {"o3": 200},
        _set("orders", "o3", "total", 60),
        _set("orders", "o2", "total", 200),
    )
    assert len(problems) == 1 and "o2" in problems[0]


def test_a_rule_of_strings_already_broken_cannot_attribute(shop: McpScenario) -> None:
    same_words = PythonConstraint(
        "some_total",
        lambda s: (
            ["a total is high"] if any(o["total"] > 100 for o in s.entities("orders")) else []
        ),
    )
    (problem,) = _after(
        _ranged(shop, same_words),
        {"o3": 200},
        _set("orders", "o3", "total", 60),
        _set("orders", "o3", "total", 60),
    ) or [""]
    assert problem == ""  # repaired: nothing to attribute
    problems = _after(_ranged(shop, same_words), {"o3": 200}, STATUS)
    assert any("cannot be attributed" in p and "some_total" in p for p in problems)


def test_a_rule_that_cannot_decide_after_the_change_marks_the_run(shop: McpScenario) -> None:
    def raises(state: State) -> list[str]:
        raise RuntimeError("cannot tell")

    problems = _after(_ranged(shop, PythonConstraint("unsure", raises)), {}, STATUS)
    assert problems and "unsure raised RuntimeError" in problems[0]


# -- replay of recordings made before runs were marked --------------------------------------------


def _recorded(shop: McpScenario, out: Path) -> tuple[McpScenario, World, dict[str, Any]]:
    """A recording, in the earlier form, of a run whose timer left an invalid state."""
    shop = dataclasses.replace(
        shop, oracle=dataclasses.replace(shop.oracle, judgeable=lambda world: None)
    )
    world = _apply(
        World(shop.base), _timing(_set("orders", "o3", "total", 999), tool="find_customer")
    )
    runtime = ServiceRuntime.for_world(shop, world)
    before = json.loads(json.dumps(runtime.service))
    caller = RuntimeCaller(runtime)
    caller("find_customer", name="Maria Lopez", zip="10027")
    run_dir = out / "runs" / "w" / "1"
    run_dir.mkdir(parents=True)
    (run_dir / "state_before.json").write_text(json.dumps(before), encoding="utf-8")
    (run_dir / "state_after.json").write_text(json.dumps(runtime.service), encoding="utf-8")
    (run_dir / "world.json").write_text(json.dumps(world.to_json()), encoding="utf-8")
    (run_dir / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in caller.trace), encoding="utf-8"
    )
    reference = reference_outcome(shop, world, reject_invalid=False)
    judged = judge_run(shop, reference, before, runtime.service, caller.trace)
    run = {
        "world_id": "w",
        "trial": 1,
        "run_dir": "runs/w/1",
        "run_status": "COMPLETED",
        "violations": [{"invariant": n, "message": m} for n, m in judged.violations],
        "outcome": judged.outcome.value,
    }
    return shop, world, run


def test_a_legacy_recording_reproduces_only_with_its_verdict(
    shop: McpScenario, tmp_path: Path
) -> None:
    shop, _, run = _recorded(shop, tmp_path)
    same = replay_run(shop, run, tmp_path)
    assert same.reproduced and same.trace_reproduced and same.verdict_reproduced
    assert same.invalid_world and "made the world invalid" in same.detail
    other = replay_run(
        shop, {**run, "outcome": "MET" if run["outcome"] != "MET" else "NOT_MET"}, tmp_path
    )
    assert other.trace_reproduced and not other.verdict_reproduced and not other.reproduced
    assert other.invalid_world and "verdict differs" in other.detail


def test_an_exported_case_on_an_invalid_world_says_why_in_a_field(
    shop: McpScenario, tmp_path: Path
) -> None:
    shop, world, run = _recorded(shop, tmp_path)
    trace = [
        json.loads(line)
        for line in (tmp_path / run["run_dir"] / "trace.jsonl").read_text("utf-8").splitlines()
    ]
    case = SimpleNamespace(
        payload={"scenario_ref": SHOP_REF, "world": world.to_json(), "trace": trace},
        expectation={"disagreement": {"violations": [], "outcome": "NOT_MET"}},
    )
    result = rerun_eval_case(case, shop)  # type: ignore[arg-type]
    assert result["reproduced"] is False and result["reason"] == "INVALID_WORLD"


# -- timer orders ---------------------------------------------------------------------------------


def _spec(expr: str) -> tuple[WorldSpec, World]:
    fields = [FieldSpec(name="id", type="int"), FieldSpec(name="b", type="int")]
    schema = EntitySchema(collections=[CollectionSpec(name="t", key="id", fields=fields)])
    spec = WorldSpec(
        id="s", schema=schema, constraints=[RowExpr(collection="t", expr=expr, name="rule")]
    )
    return spec, World(State({"t": ({"id": 1, "b": 0},)}, {"t": "id"}, {}))


def test_one_of_two_firing_orders_being_invalid_rejects_the_world() -> None:
    spec, base = _spec("b <= 5")
    add = _timing(AddEntity(collection="t", entity={"id": 2, "b": 1}), tool="a")
    raise_it = _timing(_set("t", 2, "b", 9), tool="b")  # nothing to change until row 2 exists
    for alone in (add, raise_it):
        world = _apply(base, alone)
        assert spec.validate_world(world.state, world.path).status is ValidityStatus.VALID
    for path in ((add, raise_it), (raise_it, add)):
        world = _apply(base, *path)
        assert spec.validate_world(world.state, world.path).status is ValidityStatus.INVALID


def test_too_many_timer_orders_are_indeterminate_not_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    spec, base = _spec("b <= 1000000")
    path = [_timing(_set("t", 1, "b", i + 1), tool=f"t{i}") for i in range(12)]
    world = _apply(base, *path)
    checked: list[int] = []
    real = type(spec).validate
    monkeypatch.setattr(
        type(spec), "validate", lambda self, state: checked.append(1) or real(self, state)
    )
    validity = spec.validate_world(world.state, world.path)
    assert validity.status is ValidityStatus.INDETERMINATE and not validity.tiers
    assert "not all" in validity.problems[0]
    assert len(checked) <= 501


# -- error response faults ------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [False, True])
def test_a_hand_built_error_fault_is_judged_by_its_declaration(
    shop: McpScenario, declared: bool
) -> None:
    faults = [ResponseFault(op="error")] if declared else []
    tools = [
        t.model_copy(update={"response_faults": faults}) if t.name == "get_order" else t
        for t in shop.spec.tools
    ]
    spec = dataclasses.replace(shop.spec, tools=tools)
    edit = Mutation(
        family="response_edit",
        target="response",
        description="get_order errors",
        response=ResponseEdit(tool="get_order", op="error", declares="the service is down"),
    )
    world = _apply(World(shop.base), edit)
    tiers = [t.value for t in spec.validate_world(world.state, world.path).tiers]
    assert ("DOMAIN_VALIDATED" in tiers) is declared
    assert spec.fault_model(world.path) == ("DECLARED" if declared else "UNDECLARED")
    runtime = ServiceRuntime.for_world(dataclasses.replace(shop, spec=spec), world)
    with pytest.raises(ValueError, match="the service is down"):
        runtime.call("get_order", {"order_id": "o3"})


def test_status_of_a_capped_case_follows_its_findings() -> None:
    from .research_fixtures import run_stand_in

    _, capped = run_stand_in("snippet_reader", depth=1, max_findings=1)
    assert capped.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
