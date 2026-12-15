# ruff: noqa: F811
# Proposed fixture: pending owner review
# Expected values written by the author of the implementation.
"""A world nothing could be judged on is no evidence that nothing is wrong there.

Stopping rules, minimization that met a world it could not validate or ran out of budget, the
research finding limit, the wording of case validity, and legacy replay where only the reference
meets an invalid world.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from isitright.core.constraints import PythonConstraint, ValidityStatus
from isitright.core.minimize import NoisyStatus, minimize_path_noisy, minimize_world
from isitright.core.mutations import Mutation, SetField, World
from isitright.core.oracles import Role
from isitright.core.selection import StoppingRules, StopState, stratum_of
from isitright.core.world import State
from isitright.packs.mcp.model import McpScenario, load_scenario
from isitright.packs.mcp.oracle import judge_run, reference_outcome
from isitright.packs.mcp.replay import replay_run
from isitright.packs.mcp.runtime import RuntimeCaller, ServiceRuntime

from .test_finding_grades import (  # noqa: F401
    WORLDS,
    _agents_audit,
    _artifacts,
    _ErrorsOnWorlds,
    _live,
    _scripted_agent,
    data_audit,
    shop_root,
)
from .test_unjudged_evidence import SHOP_REF, _apply, _set, _timing, _two_step_path
from .test_validate_run_world import _pair_spec

# -- stopping rules: the state --------------------------------------------------------------------


def _world(family: str, number: int) -> Any:
    mutation = Mutation(
        family=family,
        description=f"{family}{number}",
        edits=[SetField(collection="t", key=1, path=["a"], value=number)],
    )
    state = State({"t": ({"id": 1, "a": 0},)}, {"t": "id"}, {})
    world = World(state).apply(mutation)
    return SimpleNamespace(id=f"{family}{number}", world=world, role=Role.CONTROL, observable=True)


def _rules(**kwargs: Any) -> StoppingRules:
    return StoppingRules(
        **{
            "stratum_patience": None,
            "run_patience": None,
            "run_patience_share": None,
            "unjudged_patience": None,
            **kwargs,
        }
    )


def _state(rules: StoppingRules, *families: tuple[str, int]) -> tuple[StopState, list[Any]]:
    worlds = [_world(f, n) for f, count in families for n in range(count)]
    return StopState(rules, worlds), worlds


def test_worlds_with_no_judged_run_do_not_count_toward_a_strata_patience() -> None:
    state, worlds = _state(_rules(stratum_patience=2), ("a", 8))
    for world in worlds[:3]:
        state.record(world, None)
    assert state.skip_reason(worlds[3]) is None  # three attempts, no evidence of anything
    for world in worlds[3:5]:
        state.record(world, False)  # judged, nothing found: this is evidence
    assert "stratum stopped" in (state.skip_reason(worlds[5]) or "")


def test_a_judged_world_without_a_finding_still_counts_toward_it() -> None:
    state, worlds = _state(_rules(stratum_patience=2), ("a", 8))
    state.record(worlds[0], False)
    assert state.skip_reason(worlds[1]) is None
    state.record(worlds[1], False)
    assert state.skip_reason(worlds[2]) is not None
    state.record(_world("b", 0), True)  # a finding in another stratum changes nothing here
    assert state.skip_reason(worlds[2]) is not None


def test_worlds_with_no_judged_run_do_not_advance_the_runs_quiet_count() -> None:
    state, worlds = _state(_rules(run_patience=2), ("a", 8))
    state.record(worlds[0], False)  # new features
    for world in worlds[1:4]:
        state.record(world, None)
    assert state.run_stopped is None
    for world in worlds[4:6]:
        state.record(world, False)  # judged, nothing new, nothing found
    assert state.run_stopped is not None


def test_a_world_with_no_judged_run_covers_none_of_its_features() -> None:
    state, worlds = _state(_rules(run_patience=1), ("a", 3), ("b", 3))
    state.record(worlds[0], False)
    state.record(worlds[3], None)  # family b: attempted, not tested
    state.record(worlds[4], False)  # so family b is still new here
    assert state.run_stopped is None


def test_unjudged_worlds_in_a_row_are_bounded_for_a_stratum_and_for_the_run() -> None:
    state, worlds = _state(_rules(unjudged_patience=3), ("a", 6), ("c", 6))
    a, c = worlds[:6], worlds[6:]
    state.record(a[0], None)
    state.record(c[0], False)  # a judged world resets the run's count, not the stratum's
    state.record(a[1], None)
    state.record(c[1], False)
    state.record(a[2], None)
    assert state.run_stopped is None
    reason = state.skip_reason(a[3]) or ""
    assert "stratum stopped" in reason and "no judged run" in reason
    assert state.skip_reason(c[2]) is None
    state.record(c[2], None)
    state.record(c[3], None)
    state.record(c[4], None)
    assert "no judged run" in (state.run_stopped or "")


def test_the_record_keeps_attempted_and_judged_worlds_apart() -> None:
    state, worlds = _state(StoppingRules(), ("a", 4))
    state.record(worlds[0], None)
    state.record(worlds[1], False)
    state.record(worlds[2], True)
    record = state.to_record(None)
    (stratum,) = record.strata
    assert (stratum.worlds_run, stratum.worlds_unjudged, stratum.with_findings) == (3, 1, 1)
    assert "1 more had no judged run" in stratum.summary
    assert (record.worlds_run, record.worlds_judged, record.unjudged_patience) == (3, 2, 10)


# -- stopping rules: through the audits -----------------------------------------------------------


def _strata(artifacts: dict[str, Any]) -> dict[tuple[str, str, str], list[str]]:
    worlds, _ = artifacts["prepared"]
    out: dict[tuple[str, str, str], list[str]] = {}
    for rw in worlds:
        if rw.generated is not None and rw.id in artifacts["worlds"]:
            out.setdefault(stratum_of(rw.generated), []).append(rw.id)
    return out


def _stratum_row(case: Any, key: tuple[str, str, str]) -> Any:
    (row,) = [s for s in case.search.stopping.strata if (s.family, s.target, s.role) == key]
    return row


def test_unjudged_worlds_cannot_prematurely_stop_a_stratum_in_an_audit(
    shop_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = _artifacts(WORLDS["small"], shop_root)
    groups = _strata(artifacts)
    key = max(groups, key=lambda k: len(groups[k]))
    ids = set(groups[key])
    assert len(ids) >= 3, "the fixture needs a stratum of at least three worlds"
    calls = _scripted_agent(
        monkeypatch, artifacts, lambda world: "error" if world in ids else "bad"
    )
    rules = StoppingRules(stratum_patience=2, run_patience=None, run_patience_share=None)
    case = _agents_audit(tmp_path, artifacts, 1, rules=rules).cases[0]
    assert ids <= set(calls), "every world of the stratum was attempted"
    row = _stratum_row(case, key)
    assert (row.worlds_run, row.worlds_unjudged, row.stopped) == (len(ids), len(ids), False)


def test_unjudged_worlds_cannot_prematurely_stop_the_audit(
    shop_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = _artifacts(WORLDS["small"], shop_root)
    calls = _scripted_agent(
        monkeypatch, artifacts, lambda world: "good" if world == "baseline" else "error"
    )
    rules = StoppingRules(stratum_patience=None, run_patience=1, run_patience_share=None)
    case = _agents_audit(tmp_path, artifacts, 2, rules=rules).cases[0]
    assert set(artifacts["worlds"]) <= set(calls)
    stopping = case.search.stopping
    assert stopping.run_stop_reason is None
    assert (stopping.worlds_run, stopping.worlds_judged) == (len(artifacts["worlds"]), 0)
    assert case.divergence_status.value == "INCONCLUSIVE"


def test_a_run_of_worlds_with_no_judged_run_is_bounded(
    shop_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = _artifacts(WORLDS["small"], shop_root)
    calls = _scripted_agent(
        monkeypatch, artifacts, lambda world: "good" if world == "baseline" else "error"
    )
    rules = dataclasses.replace(
        StoppingRules(stratum_patience=None, run_patience=None, run_patience_share=None),
        unjudged_patience=3,
    )
    case = _agents_audit(tmp_path, artifacts, 3, rules=rules).cases[0]
    assert len({c for c in calls if c != "baseline"}) == 3
    stopping = case.search.stopping
    assert "no judged run" in (stopping.run_stop_reason or "")
    assert (stopping.worlds_run, stopping.worlds_judged) == (3, 0)


def test_judged_worlds_without_findings_still_stop_a_stratum_in_an_audit(
    shop_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = _artifacts(WORLDS["small"], shop_root)
    groups = _strata(artifacts)
    key = max(groups, key=lambda k: len(groups[k]))
    ids = set(groups[key])
    calls = _scripted_agent(monkeypatch, artifacts, lambda world: "good")
    rules = StoppingRules(stratum_patience=2, run_patience=None, run_patience_share=None)
    case = _agents_audit(tmp_path, artifacts, 4, rules=rules).cases[0]
    assert len(ids & set(calls)) == 2
    row = _stratum_row(case, key)
    assert (row.worlds_run, row.worlds_unjudged, row.stopped) == (2, 0, True)


def test_unjudged_worlds_cannot_prematurely_stop_a_data_audit(
    data_audit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool | None] = []
    record = StopState.record
    monkeypatch.setattr(
        StopState,
        "record",
        lambda self, world, found: (seen.append(found), record(self, world, found))[1],
    )
    case = _live(
        data_audit,
        _ErrorsOnWorlds(),
        run_patience=1,
        run_patience_share=None,
        stratum_patience=None,
        max_worlds=4,
    )
    assert seen == [None] * 4, "a world with no judged run is not a world with no finding"
    stopping = case.search.stopping
    assert stopping.run_stop_reason is None
    assert (stopping.worlds_run, stopping.worlds_judged) == (4, 0)


def test_a_recorded_world_with_no_judged_run_gives_the_stopping_rules_no_observation() -> None:
    from isitright.packs.mcp.ordering import world_observation

    assert world_observation({"n": 4, "met": 0, "cannot_judge": 2, "errors": 2}) is None
    assert world_observation({"n": 4, "met": 3, "errors": 1}) is False
    assert world_observation({"n": 4, "met": 3, "not_met": 1}) is True
    assert world_observation({"n": 1, "violated": 1}) is True


# -- minimization: validity that could not be established -----------------------------------------


def test_an_indeterminate_world_is_not_run_and_withholds_minimality() -> None:
    base, path = _two_step_path()

    def run(world: World) -> bool | None:
        return any(m.description == "b" for m in world.path)

    def validity(world: World) -> ValidityStatus:
        undecided = [m.description for m in world.path] == ["b"]
        return ValidityStatus.INDETERMINATE if undecided else ValidityStatus.VALID

    sure = minimize_path_noisy(base, path, run, valid=lambda w: ValidityStatus.VALID)
    assert sure.status is NoisyStatus.MINIMIZED and sure.minimal
    unsure = minimize_path_noisy(base, path, run, valid=validity)
    assert unsure.status is NoisyStatus.MINIMIZED and not unsure.minimal
    assert [m.description for m in unsure.path] == ["a", "b"]  # the smaller world was not run
    undecided_steps = [s for s in unsure.steps if s.decision == "INDETERMINATE_WORLD"]
    assert undecided_steps and all(s.runs == s.unjudged == 0 for s in undecided_steps)
    assert "could not be established" in unsure.note


def test_an_invalid_world_is_recorded_apart_from_an_indeterminate_one() -> None:
    base, path = _two_step_path()
    result = minimize_path_noisy(
        base,
        path,
        lambda world: any(m.description == "b" for m in world.path),
        valid=lambda w: ValidityStatus.INVALID if len(w.path) == 1 else ValidityStatus.VALID,
    )
    assert {s.decision for s in result.steps} >= {"INVALID_WORLD"}
    assert "INDETERMINATE_WORLD" not in {s.decision for s in result.steps}


def test_the_corpus_minimizer_is_not_complete_after_a_world_it_could_not_validate() -> None:
    def undecided_when_one_row(state: State) -> list[str]:
        if len(state.entities("t")) < 2:
            raise RuntimeError("cannot tell")
        return []

    spec, base = _pair_spec(PythonConstraint("needs_two", undecided_when_one_row))
    world = World(
        State({"t": ({"id": 1, "a": 0, "b": 0}, {"id": 2, "a": 0, "b": 0})}, {"t": "id"}, {})
    )
    assert spec.validate(world.state).status is ValidityStatus.VALID
    result = minimize_world(spec, world, base.state, lambda w: True)
    assert result.complete is False
    sure, _ = _pair_spec()
    assert minimize_world(sure, world, base.state, lambda w: True).complete is True


# -- minimization: a step the budget interrupts ---------------------------------------------------


def test_a_step_interrupted_by_the_run_limit_keeps_its_counts() -> None:
    base, path = _two_step_path()
    calls: list[int] = []

    def run(world: World) -> bool | None:
        calls.append(1)
        return None if len(calls) % 2 == 0 else True

    result = minimize_path_noisy(base, path, run, max_runs=4)
    assert result.status is NoisyStatus.OUT_OF_RUNS
    assert result.runs == len(calls) == 4
    (step,) = result.steps
    assert (step.decision, step.runs, step.bad, step.unjudged) == ("OUT_OF_RUNS", 2, 2, 2)
    assert result.runs == sum(s.runs + s.unjudged for s in result.steps)


def test_a_step_interrupted_by_the_budget_keeps_its_counts() -> None:
    base, path = _two_step_path()
    calls: list[int] = []

    def run(world: World) -> bool | None:
        calls.append(1)
        return True

    result = minimize_path_noisy(base, path, run, spent=lambda: len(calls) >= 3)
    assert result.status is NoisyStatus.OUT_OF_RUNS
    assert result.runs == 2  # the third was refused: it did not happen
    assert result.runs == sum(s.runs + s.unjudged for s in result.steps)
    assert result.steps[-1].decision == "OUT_OF_RUNS"


@pytest.mark.parametrize("max_runs", [1, 3, 7, 12, 30])
def test_the_run_count_always_equals_the_steps_counts(max_runs: int) -> None:
    base, path = _two_step_path()
    calls: list[int] = []

    def run(world: World) -> bool | None:
        calls.append(1)
        return None if len(calls) % 3 == 0 else len(world.path) == 2 or len(calls) % 2 == 0

    result = minimize_path_noisy(base, path, run, max_runs=max_runs)
    assert result.runs == len(calls) == sum(s.runs + s.unjudged for s in result.steps)


# -- the research finding limit -------------------------------------------------------------------


@pytest.mark.parametrize("limit", [0, -1])
def test_a_research_finding_limit_below_one_is_refused(limit: int) -> None:
    from isitright.packs.research.audit import ResearchInputError

    from .research_fixtures import audit

    with pytest.raises(ResearchInputError, match="max_findings must be at least 1"):
        audit(max_findings=limit)
    assert audit(max_findings=1).config.max_findings == 1


# -- what a case's validity says depends on the pack ----------------------------------------------


def test_the_research_report_says_its_case_validity_is_that_of_its_first_finding(
    tmp_path: Path,
) -> None:
    from isitright.packs.research.replaying import write_outputs

    from .research_fixtures import run_stand_in

    audit, report = run_stand_in("snippet_reader", depth=1)
    write_outputs(tmp_path, report, audit.artifacts, audit.exports)
    text = "\n".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.md"))
    assert "validity is that of its first finding" in text
    assert "every searched world shares" not in text


def test_the_agents_report_says_its_case_validity_is_what_every_world_shares(
    tmp_path: Path,
) -> None:
    from isitright.core.evidence import (
        CASE_VALIDITY_ALL_WORLDS,
        ValidityCounts,
        ValiditySummary,
        describe_validity,
    )

    text = describe_validity(
        ValiditySummary(worlds_run=ValidityCounts(domain_validated=2)), CASE_VALIDITY_ALL_WORLDS
    )
    assert "validity is what every searched world shares" in text
    assert "first finding" not in text


def test_the_agents_report_text_says_its_case_validity_is_what_every_world_shares(
    tmp_path: Path,
) -> None:
    from isitright.core.evidence import ValidityRecord
    from isitright.core.oracles import Outcome
    from isitright.core.stochastic import Budget, RunOutcome
    from isitright.packs.mcp import audit as mcp_audit

    shop = load_scenario(SHOP_REF)
    base = World(shop.base)
    base_rw = mcp_audit.RunWorld(
        "baseline",
        base,
        "base",
        reference_outcome(shop, base),
        ValidityRecord(status="VALID", tiers=["STRUCTURAL", "DOMAIN_VALIDATED"]),
        baseline=True,
    )
    world = _apply(base, Mutation(family="boundary", description="c", edits=[]))
    rw = mcp_audit.RunWorld(
        "w", world, "d", reference_outcome(shop, world), ValidityRecord(status="VALID")
    )
    result = mcp_audit.WorldResult(rw)
    result.outcomes = [RunOutcome(Outcome.NOT_MET)]
    result.runs = [{"violations": [], "outcome": "NOT_MET", "run_dir": "runs/w/1", "world_id": "w"}]
    result.example = SimpleNamespace(trace=[])  # type: ignore[assignment]
    report = mcp_audit.build_report(
        shop, SHOP_REF, "agent", 1, [mcp_audit.WorldResult(base_rw), result], {}, Budget(), 0.0
    )
    mcp_audit.write_report(report, tmp_path)
    text = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "validity is what every searched world shares" in text
    assert "first finding" not in text


# -- legacy replay where only the reference meets an invalid world --------------------------------


def _recorded_reference_only(shop: McpScenario, out: Path) -> dict[str, Any]:
    """An earlier recording: the agent never reaches a timer's trigger; the reference does."""
    shop = dataclasses.replace(
        shop, oracle=dataclasses.replace(shop.oracle, judgeable=lambda world: None)
    )
    world = _apply(World(shop.base), _timing(_set("orders", "o3", "total", 999), tool="get_order"))
    runtime = ServiceRuntime.for_world(shop, world)
    before = json.loads(json.dumps(runtime.service))
    caller = RuntimeCaller(runtime)
    caller("find_customer", name="Maria Lopez", zip="10027")
    assert runtime.invalid == []  # the agent's own run meets no invalid world
    run_dir = out / "runs" / "w" / "1"
    run_dir.mkdir(parents=True)
    (run_dir / "state_before.json").write_text(json.dumps(before), encoding="utf-8")
    (run_dir / "state_after.json").write_text(json.dumps(runtime.service), encoding="utf-8")
    (run_dir / "world.json").write_text(json.dumps(world.to_json()), encoding="utf-8")
    (run_dir / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in caller.trace), encoding="utf-8"
    )
    now = reference_outcome(shop, world)
    then = reference_outcome(shop, world, reject_invalid=False)
    assert now.invalid_world and not then.invalid_world and then.after is not None
    judged = judge_run(shop, then, before, runtime.service, caller.trace)
    return {
        "scenario": shop,
        "run": {
            "world_id": "w",
            "trial": 1,
            "run_dir": "runs/w/1",
            "run_status": "COMPLETED",
            "violations": [{"invariant": n, "message": m} for n, m in judged.violations],
            "outcome": judged.outcome.value,
        },
    }


def test_a_legacy_recording_replays_when_only_the_reference_meets_an_invalid_world(
    tmp_path: Path,
) -> None:
    shop = load_scenario(SHOP_REF)
    recording = _recorded_reference_only(shop, tmp_path)
    scenario, run = recording["scenario"], recording["run"]
    same = replay_run(scenario, run, tmp_path)
    assert same.reproduced and same.trace_reproduced and same.verdict_reproduced
    assert same.invalid_world and "reference procedure" in same.detail
    assert "during the run made" not in same.detail
    other = replay_run(
        scenario, {**run, "outcome": "MET" if run["outcome"] != "MET" else "NOT_MET"}, tmp_path
    )
    assert other.trace_reproduced and other.verdict_reproduced is False
    assert not other.reproduced and other.invalid_world


# -- a full path that could not be run ------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "decision", "words"),
    [
        (ValidityStatus.INDETERMINATE, "INDETERMINATE_WORLD", "could not be established"),
        (ValidityStatus.INVALID, "INVALID_WORLD", "not a valid world"),
    ],
)
def test_a_full_path_that_was_not_run_is_inconclusive_not_not_reproduced(
    status: ValidityStatus, decision: str, words: str
) -> None:
    base, path = _two_step_path()
    calls: list[int] = []

    def run(world: World) -> bool | None:
        calls.append(1)
        return True

    result = minimize_path_noisy(base, path, run, valid=lambda world: status)
    assert calls == [], "nothing was executed"
    assert result.status is NoisyStatus.INCONSISTENT and not result.minimal
    assert result.path == tuple(path) and result.runs == 0
    assert [(s.kept, s.decision, s.runs, s.unjudged) for s in result.steps] == [
        ((0, 1), decision, 0, 0)
    ]
    assert words in result.note and "nothing was run" in result.note


def test_a_full_path_whose_edits_do_not_apply_is_inconclusive_too() -> None:
    base, _ = _two_step_path()
    path = [Mutation(family="boundary", description="x", edits=[_set("t", 99, "a", 1)])]
    result = minimize_path_noisy(base, path, lambda world: pytest.fail("nothing is run"))
    assert result.status is NoisyStatus.INCONSISTENT and not result.minimal
    assert [s.decision for s in result.steps] == ["NOT_APPLICABLE"]


# -- an exported case: the reference procedure alone may meet the invalid world -------------------


def _exported(scenario: McpScenario, world: World, out: Path, run: dict[str, Any]) -> Any:
    trace = [
        json.loads(line)
        for line in (out / run["run_dir"] / "trace.jsonl").read_text("utf-8").splitlines()
    ]
    return SimpleNamespace(
        payload={"scenario_ref": SHOP_REF, "world": world.to_json(), "trace": trace},
        expectation={"disagreement": {"violations": [], "outcome": "NOT_MET"}},
    )


def test_an_exported_case_whose_reference_alone_meets_an_invalid_world_says_so(
    tmp_path: Path,
) -> None:
    from isitright.packs.mcp.replay import rerun_eval_case

    recording = _recorded_reference_only(load_scenario(SHOP_REF), tmp_path)
    scenario, run = recording["scenario"], recording["run"]
    world = World.from_json(
        json.loads((tmp_path / run["run_dir"] / "world.json").read_text("utf-8"))
    )
    result = rerun_eval_case(_exported(scenario, world, tmp_path, run), scenario)
    assert result["reproduced"] is False and result["reason"] == "INVALID_WORLD"
    assert "reference procedure" in result["detail"]
    assert "during the run" not in result["detail"]


def test_an_exported_case_invalid_in_the_run_and_the_reference_names_both(
    tmp_path: Path,
) -> None:
    from isitright.packs.mcp.replay import rerun_eval_case

    from .test_unjudged_evidence import _recorded

    scenario, world, run = _recorded(load_scenario(SHOP_REF), tmp_path)
    result = rerun_eval_case(_exported(scenario, world, tmp_path, run), scenario)
    assert result["reason"] == "INVALID_WORLD"
    assert "during the run" in result["detail"] and "reference procedure" in result["detail"]


# -- the bound and exhaustive audits --------------------------------------------------------------


def _stopped_report(run_reason: str | None = None, stratum_reason: str | None = None) -> Any:
    from isitright.core.evidence import StoppingRecord, StratumRecord

    strata = (
        [
            StratumRecord(
                family="boundary",
                target="state",
                role="control",
                worlds_total=5,
                worlds_run=2,
                worlds_not_run=3,
                with_findings=0,
                stopped=True,
                stop_reason=stratum_reason,
            )
        ]
        if stratum_reason
        else []
    )
    stopping = StoppingRecord(run_stop_reason=run_reason, strata=strata)
    search = SimpleNamespace(stopping=stopping, attempts=1, seed=0, screening=None)
    return SimpleNamespace(cases=[SimpleNamespace(search=search, worlds=[])])


@pytest.mark.parametrize(
    ("run_reason", "stratum_reason"),
    [
        ("run stopped: 10 consecutive worlds had no judged run (unjudged rule: 10)", None),
        (None, "unjudged rule: 10 worlds without a judged run"),
    ],
)
def test_the_stopping_replay_refuses_a_run_the_unjudged_bound_ended(
    run_reason: str | None, stratum_reason: str | None
) -> None:
    from isitright.packs.mcp.ordering import OrderingError, compare_stopping

    report = _stopped_report(run_reason, stratum_reason)
    with pytest.raises(OrderingError, match="unjudged-world bound") as raised:
        compare_stopping(report, Path("."), None)  # type: ignore[arg-type]
    assert "unjudged_patience=None" in str(raised.value)


def test_the_stopping_replay_goes_on_for_a_run_ended_by_the_other_rules() -> None:
    from isitright.packs.mcp.ordering import OrderingError, compare_stopping

    report = _stopped_report(
        "run stopped: 30 consecutive worlds added no uncovered feature and no finding"
    )
    with pytest.raises(OrderingError, match="executed no generated world"):
        compare_stopping(report, Path("."), None)  # type: ignore[arg-type]


def test_a_data_audit_can_disable_the_unjudged_bound_or_set_it(data_audit: Any) -> None:
    off = {"run_patience": None, "run_patience_share": None, "stratum_patience": None}
    bound = _live(data_audit, _ErrorsOnWorlds(), unjudged_patience=2, max_worlds=4, **off)
    assert bound.search.stopping.worlds_run == 2
    assert "no judged run" in (bound.search.stopping.run_stop_reason or "")
    free = _live(data_audit, _ErrorsOnWorlds(), unjudged_patience=None, max_worlds=4, **off)
    assert free.search.stopping.worlds_run == 4 and free.search.stopping.run_stop_reason is None
