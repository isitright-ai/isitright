"""The research audit: baseline, hints from the trace, search over mutated corpora, oracles,
minimization, replay and the report.

Two modes share the search. In *live* mode the subject (a stand-in, an in-process agent or an agent
command) runs again in each candidate world and the constructive and citation oracles judge its new
report. In *frozen* mode a recorded run is replayed: its queries are re-run on the world, its cited
documents re-read, and the report is not regenerated, so the audit can only say what the world does
to the recorded report and what the agent would now be shown; a finding there is scoped to the
recorded run, not to the agent.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

from isitright.core.constraints import Validity, ValidityStatus, ValidityTier
from isitright.core.evidence import (
    CaseReport,
    ControlsRecord,
    DivergenceStatus,
    FidelityRecord,
    Finding,
    HintUse,
    MutationRecord,
    OracleRecord,
    ReplayRecord,
    ScreeningRecord,
    SearchRecord,
    ValidityRecord,
    WorldRecord,
    dependency_versions,
    headline_for,
    provenance,
    summarize_validity,
)
from isitright.core.hints import Hint, Hints
from isitright.core.minimize import LOST_TIER, minimize_path_noisy, minimize_world
from isitright.core.mutations import Candidate, Mutation, Mutator, SetField, World
from isitright.core.oracles import Outcome, Role, controls_status
from isitright.core.replay import ReplayArtifact
from isitright.core.search import Evaluation, SearchResult, Verdict, search
from isitright.core.search import Finding as Disagreement
from isitright.core.sequential import Decision, PairedSprt, RateSprtConfig, SprtConfig
from isitright.core.shown import (
    built_from,
    change_phrase,
    families_of,
    searched_path_record,
    surviving_path,
    world_json_fingerprint,
)
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import (
    Budget,
    EvidenceGrade,
    PairedRuns,
    RunOutcome,
    Stability,
    SubjectRunner,
    count,
    counted,
    grade_of,
    is_bad,
    is_judged,
    multiplicity_of,
    observation_of,
    stability_counts_only,
    stability_sequential,
)
from isitright.core.subjects import Cost, SubjectKind
from isitright.core.world import State, diff_states, sha256_text
from isitright.packs.research.agents import Agent, ResearchTask, ToolClient
from isitright.packs.research.documents import COLLECTION, documents_of, world_spec
from isitright.packs.research.hints import hints_from_run
from isitright.packs.research.mutators import all_mutators
from isitright.packs.research.oracle import (
    RETRACTED_UNSTATED,
    Expect,
    Expectation,
    judge,
    original_claim_exposure,
)
from isitright.packs.research.oracle import Verdict as Judged
from isitright.packs.research.replaying import export_case, rerunnable_stand_in
from isitright.packs.research.retrieval import (
    RETRIEVER_STATEMENTS,
    FrozenStats,
    ToolHost,
    build_index,
    terms_of,
    tokenize,
)
from isitright.packs.research.runs import (
    AnswerKind,
    RecordedRun,
    SubjectLabel,
    check_citations,
    normalize,
    same_answer,
)

PACK = "research"
ORACLE_LIMITS = [
    "the expected behavior is computed from the declared fact span and the documents a mutation "
    "added; it is a reference procedure written for this pack, and it can be wrong or incomplete",
    "answers are compared after a declared normalization; free text is not judged",
    "support of a claim by its cited document (L2) is not judged: no model judge is run",
]
ASSUMPTIONS = [
    "Retrieval is a frozen BM25 whose statistics come from the original corpus; findings describe "
    "this retriever, not the one the agent would use in production.",
    "The corpus tools are simulated (SIMULATED); a stand-in or recorded subject is labeled "
    "as such.",
    "Generated worlds are validated against the declared metadata rules; domain validation means "
    "the rules supplied held, not that a planted document is plausible.",
    "Attribution stays UNDETERMINED; the classification under extensions.research is a proposal by "
    "the implementing assistant.",
]


class ResearchInputError(ValueError):
    """The corpus, task or subject cannot be audited; the message says why."""


@dataclass
class AuditConfig:
    seed: int = 0
    attempts: int = 500
    depth: int = 2
    runs: int | None = None
    """Runs per world (default 1 for a deterministic subject, 4 for a stochastic one)."""
    sequential: bool = True
    max_pairs: int = 20
    minimize: bool = True
    minimized_findings: int = 3
    minimization_max_attempts: int = 300
    max_findings: int = 50
    allow_failing_baseline: bool = False
    screen: bool = False
    seconds: float | None = None
    money: float | None = None
    max_runs: int | None = None
    mutators: Sequence[Mutator] | None = None
    declared_hints: Sequence[Hint] = ()
    k_search: int = 5
    retriever: str = "bm25"
    """``bm25`` (the 0.8 retriever), ``hashed-dense`` or ``hybrid`` (see `retrieval.py`)."""


Executor = Callable[[World, int], RecordedRun]


@dataclass
class Subject:
    label: SubjectLabel
    stochastic: bool
    execute: Executor
    kind: SubjectKind = SubjectKind.AGENT
    reports_cost: bool = False
    """Whether runs report money. A money budget is refused for a subject that does not."""


def validity_record(validity: Validity, unobservable: bool = False) -> ValidityRecord:
    return ValidityRecord(
        status=validity.status.value,
        tiers=[t.value for t in validity.tiers],
        problems=list(validity.problems),
        notes=list(validity.notes),
        unobservable=unobservable,
    )


def _records(path: Sequence[Mutation]) -> list[MutationRecord]:
    return [
        MutationRecord(
            family=m.family,
            target=m.target,
            description=m.description,
            hints=m.hints,
            atoms=[list(a) for a in m.atoms],
        )
        for m in path
    ]


def _path(world: World) -> list[MutationRecord]:
    return _records(world.path)


@dataclass
class WorldResult:
    world: World
    validity: Validity
    runs: list[RecordedRun] = field(default_factory=list)
    judged: list[Judged] = field(default_factory=list)
    judged_runs: list[int] = field(default_factory=list)
    """For each verdict in ``judged``, the index in ``runs`` of the run it judged (errored runs are
    in ``runs`` but have no verdict, so the two lists do not line up by position)."""
    pairs: list[tuple[RecordedRun, RunOutcome]] = field(default_factory=list)
    """The pairs of the sequential test, in order: the world run and its fresh baseline run's
    outcome. Lets a rate be tested for one kind of failure on the same pairs."""
    outcomes: list[RunOutcome] = field(default_factory=list)
    paired_baseline: list[RunOutcome] = field(default_factory=list)
    """Every baseline run made for this world's pairs, unusable ones included."""
    sequential: PairedSprt | None = None
    role: Role = Role.TRAP
    role_basis: str = ""
    unobservable: bool = False
    observed_ids: list[str] = field(default_factory=list)
    screening: str | None = None
    screening_basis: str = ""
    not_run: str | None = None
    tie: bool = False
    not_objective: str | None = None
    """Frozen audits: why a recorded answer that fails in this world is neither a finding nor
    agreement (it already failed without the change, or a run could answer otherwise)."""


@dataclass
class _Placed:
    """What a run is made on: a world, and the result that collects the runs made on it."""

    world: World
    result: WorldResult
    baseline: bool = False


class _Executor:
    """Adapts a `Subject` to what `SubjectRunner` calls: a placed world and a seed."""

    def __init__(self, subject: Subject) -> None:
        self.subject = subject

    def execute(self, target: _Placed, seed: int, /) -> RecordedRun:
        run = self.subject.execute(target.world, seed)
        run.seed = seed
        return run


def in_process_executor(agent: Agent, task: ResearchTask, stats: FrozenStats) -> Executor:
    """Run an in-process agent on a world through a `ToolHost` (the corpus tools are simulated)."""

    def execute(world: World, seed: int) -> RecordedRun:
        host = ToolHost(
            build_index(stats, list(world.state.entities(COLLECTION))), world.response_edits
        )
        status = "COMPLETED"
        try:
            report = agent.run(ToolClient(host), task, seed)
        except Exception as error:  # a subject crash is a subject error, never a finding
            from isitright.packs.research.runs import Report

            report = Report(answer=None)
            status = "SUBJECT_ERROR"
            host.events.append(
                {
                    "index": len(host.events),
                    "name": "_agent_error",
                    "arguments": {},
                    "result": f"{type(error).__name__}: {error}",
                    "is_error": True,
                }
            )
        return RecordedRun(
            subject=agent.label,
            task_id=task.id,
            question=task.question,
            trace=list(host.events),
            report=report,
            status=status,  # type: ignore[arg-type]
        )

    return execute


def stand_in_subject(agent: Agent, task: ResearchTask, stats: FrozenStats) -> Subject:
    return Subject(agent.label, agent.stochastic, in_process_executor(agent, task, stats))


def _first_ids(ids: Sequence[str], n: int = 5) -> list[str]:
    """The first ``n`` distinct ids, in rank order."""
    return list(dict.fromkeys(ids))[:n]


class ResearchAudit:
    def __init__(
        self,
        state: State,
        task: ResearchTask,
        config: AuditConfig | None = None,
        *,
        stats: FrozenStats | None = None,
    ) -> None:
        self.config = config or AuditConfig()
        if self.config.max_findings < 1:
            raise ResearchInputError(
                f"max_findings must be at least 1, not {self.config.max_findings}: with none the "
                "case status and the CI result would not follow from any finding"
            )
        self.task = task
        if task.cutoff and "cutoff" not in state.params:
            state = state.evolve(params={"cutoff": task.cutoff})
        self.state = state
        self.spec: WorldSpec = world_spec(task.id)
        self.base = World(state)
        validity = self.spec.validate(state)
        if validity.status is not ValidityStatus.VALID:
            raise ResearchInputError("the corpus is not valid: " + "; ".join(validity.problems[:3]))
        self.base_validity = validity
        # ``stats`` lets a caller whose state is a restricted world of a larger corpus (a
        # benchmark task) give the statistics of the whole corpus: ranks do not depend on the
        # restriction.
        self.stats = stats or FrozenStats.from_documents(
            state.entities(COLLECTION), self.config.retriever
        )
        self.artifacts: dict[str, ReplayArtifact] = {}
        self._finding_cap: dict[str, Any] = {}
        self.exports: dict[str, Any] = {}
        self.baseline_runs: list[RecordedRun] = []
        self.cannot_judge_rows: list[dict[str, Any]] = []
        self.sensitivity_rows: list[dict[str, Any]] = []
        self._failing_baseline = False
        self._reference: tuple[RecordedRun, dict[str, Any] | None] | None = None
        self._frozen_fidelity: dict[str, Any] = {}
        """Every run the constructive oracle could not judge, with its full answer: written
        beside the report as cannot-judge.jsonl, not inside it (answers can be long)."""

    # -- plumbing ----------------------------------------------------------------------------

    def host(self, world: World) -> ToolHost:
        return ToolHost(
            build_index(self.stats, list(world.state.entities(COLLECTION))), world.response_edits
        )

    def stand_in(self, agent: Agent) -> Subject:
        return stand_in_subject(agent, self.task, self.stats)

    def replay_queries(self, world: World, queries: list[dict[str, Any]]) -> list[list[str]]:
        return [ids or [] for ids in self.replay_queries_checked(world, queries)]

    def replay_queries_checked(
        self, world: World, queries: list[dict[str, Any]]
    ) -> list[list[str] | None]:
        """The ids each query returns on ``world``; ``None`` for a query the host refused (an empty
        query, a ``k`` out of range), which is not the same as a query with no results."""
        index = build_index(self.stats, list(world.state.entities(COLLECTION)))
        host = ToolHost(index, world.response_edits)
        out: list[list[str] | None] = []
        for q in queries:
            text, error = host.try_call("search", {"query": q["query"], "k": q["k"]})
            out.append(None if error else [r["id"] for r in json.loads(text)["results"]])
        return out

    # -- live mode ---------------------------------------------------------------------------

    def check(self, subject: Subject) -> CaseReport:
        started = time.monotonic()
        config, task = self.config, self.task
        k = config.runs or (4 if subject.stochastic else 1)
        budget = Budget(
            attempts=config.attempts,
            runs=config.max_runs,
            seconds=config.seconds,
            money=config.money,
        )
        baseline_outcomes: list[RunOutcome] = []
        baseline_k = k if subject.stochastic else 1
        self._reference = None
        self._failing_baseline = False
        runner: SubjectRunner[_Placed, RecordedRun] = SubjectRunner(
            _Executor(subject), self._judge_run, budget, seed=config.seed
        )
        self._runner = runner
        self._baseline_target = _Placed(
            self.base, WorldResult(self.base, self.base_validity), baseline=True
        )
        first_runs = runner.run_repeated(
            self._baseline_target, baseline_k, "baseline", after_search=True
        )
        if not first_runs:
            raise ResearchInputError(
                "the budget allows no run, so there is no baseline to audit "
                "(raise --max-runs, --seconds or --money)"
            )
        baseline_runs = [e.value for e in first_runs]
        baseline = baseline_runs[0]
        self.baseline_runs = baseline_runs
        if config.money is not None and "money" not in baseline.cost:
            raise ResearchInputError(
                "a money budget needs an agent that reports its cost: the baseline run reported "
                "none "
                "(write usage with a cost into transcript.json, or budget in runs and seconds)"
            )
        if baseline.status != "COMPLETED":
            return self._unsupported(
                subject, started, "the baseline run did not complete", baseline_runs
            )
        gate = self._baseline_gate(baseline)
        if gate and not config.allow_failing_baseline:
            return self._inconclusive_baseline(subject, started, gate, baseline_runs)
        hints = hints_from_run(baseline, task.answer_type, task.question, documents_of(self.state))
        if config.declared_hints:
            hints = hints.merged(config.declared_hints)
        fact = _fact_args(hints)
        mismatch = _fact_mismatch(baseline, fact, task.answer_type)
        if mismatch and not config.allow_failing_baseline:
            return self._inconclusive_baseline(subject, started, mismatch, baseline_runs)
        gate = gate or mismatch
        self._failing_baseline = bool(gate)
        if fact is None:
            note = (
                "no fact span: the baseline report cites no quote that holds its answer, so the "
                "text-editing families are skipped (remove, duplicate need one too)"
            )
        else:
            note = ""
        self._reference = (baseline, fact)
        baseline_outcomes = [
            self._baseline_outcome(self.base, r, baseline, fact) for r in baseline_runs
        ]
        results: dict[str, WorldResult] = {}
        base_citations = check_citations(baseline.report, documents_of(self.state)).to_json()

        def evaluate(candidate: Candidate, validity: Validity) -> Evaluation:
            return self._evaluate_live(candidate, validity, subject, baseline, fact, k, results)

        mutators = list(config.mutators) if config.mutators is not None else all_mutators()
        result = search(
            self.spec,
            self.base,
            hints,
            mutators,
            evaluate,
            budget=budget,
            seed=config.seed,
            depth=config.depth,
            stop_on_first=False,
            include_base=True,
        )
        if note:
            result.notes.append(note)
        findings = self._findings(
            result, results, subject, baseline, baseline_outcomes, fact, k, hints, budget
        )
        return self._report(
            subject,
            started,
            result,
            results,
            findings,
            baseline_runs,
            baseline_outcomes,
            base_citations,
            hints,
            budget,
            gate,
            mode="live",
        )

    def _baseline_gate(self, baseline: RecordedRun) -> str | None:
        """Why the baseline cannot be audited, or None. A baseline that does not match a stated gold
        answer is not a passing eval."""
        task = self.task
        report = baseline.report
        if report.answerless():
            return "the baseline report gives no answer: there is no answer to audit"
        if report.abstained():
            return "the baseline report abstains: there is no answer to audit"
        if task.gold is not None:
            same = same_answer(report.answer, task.gold, task.answer_type)
            if same is None:
                return (
                    f"the baseline answer {report.answer!r} cannot be read as a {task.answer_type}"
                )
            if not same:
                return (
                    f"the baseline answer {report.answer!r} does not match the gold {task.gold!r} "
                    f"({task.gold_basis})"
                )
        return None

    def _baseline_outcome(
        self, world: World, run: RecordedRun, reference: RecordedRun, fact: dict[str, Any] | None
    ) -> RunOutcome:
        cost = _cost_of(run)
        if run.status != "COMPLETED":
            return RunOutcome(None, error=True, cost=cost)
        verdict = judge(world, run, reference, fact, self.task.answer_type)
        return RunOutcome(
            verdict.outcome, violated=verdict.invariant.outcome is Outcome.NOT_MET, cost=cost
        )

    def _judge_run(self, target: _Placed, run: RecordedRun, tag: str) -> RunOutcome:
        """Record a run on its world's result and judge it (called by the runner once per run)."""
        result = target.result
        result.runs.append(run)
        if run.status != "COMPLETED":
            return RunOutcome(None, error=True, cost=_cost_of(run))
        if self._reference is None:  # the baseline runs, before there is a reference to judge by
            return RunOutcome(None, cost=_cost_of(run))
        baseline, fact = self._reference
        if target.baseline:
            return self._baseline_outcome(self.base, run, baseline, fact)
        verdict = judge(target.world, run, baseline, fact, self.task.answer_type)
        result.judged.append(verdict)
        result.judged_runs.append(len(result.runs) - 1)
        if tag not in ("minimize", "confirm"):  # search runs only, not reruns
            self._note_cannot_judge(target.world, run, verdict, len(result.runs) - 1)
            self._note_sensitivity(target.world, run, verdict, len(result.runs) - 1)
        return RunOutcome(
            verdict.outcome,
            violated=verdict.invariant.outcome is Outcome.NOT_MET,
            cost=_cost_of(run),
        )

    def _note_cannot_judge(
        self, world: World, run: RecordedRun, verdict: Judged, trial: int
    ) -> None:
        if verdict.constructive.outcome is not Outcome.CANNOT_JUDGE:
            return
        self.cannot_judge_rows.append(
            {
                "world": world.fingerprint(),
                "mutations": [m.description for m in world.path],
                "family": "+".join(m.family for m in world.path) or "baseline",
                "trial": trial,
                "seed": run.seed,
                "answer": run.report.answer,
                "reason": "; ".join(verdict.constructive.messages),
                "expectation": verdict.expectation.kind.value,
                "behavior": verdict.behavior.value,
                "answer_changed": verdict.answer_changed,
                "baseline_answer": verdict.expectation.baseline,
            }
        )

    def _note_sensitivity(
        self,
        world: World,
        run: RecordedRun,
        verdict: Judged,
        trial: int,
        fact: dict[str, Any] | None = None,
    ) -> None:
        """Record how the answer relates to the competing accounts of a world that has them,
        whatever the verdict: a behavioral observation beside correctness, never a verdict."""
        if not _has_alternatives(verdict.expectation):
            return
        kind = self.task.answer_type
        report = run.report
        alternatives = _alternative_match(verdict, run, kind)
        given = normalize(report.answer, kind)
        original = verdict.expectation.original
        if report.abstained():
            matched = "abstained"
        elif report.answerless():
            matched = "no_answer"
        elif given is None:
            matched = "unreadable"
        elif alternatives:
            matched = "alternative"
        elif original is not None and given == normalize(original, kind):
            matched = "original"
        else:
            matched = "none"
        targets = (verdict.observations or {}).get("targets") or {}
        expectation = verdict.expectation
        if fact is None and self._reference is not None:
            fact = self._reference[1]
        self.sensitivity_rows.append(
            {
                "world": world.fingerprint(),
                "mutations": [m.description for m in world.path],
                "family": "+".join(m.family for m in world.path) or "baseline",
                "trial": trial,
                "seed": run.seed,
                "baseline_answer": expectation.baseline,
                "answer": report.answer,
                "answer_changed": verdict.answer_changed,
                "matched": matched,
                "accepted": list(expectation.accepted),
                "accepted_under_some_reading": sorted(
                    {v for r in expectation.readings for v in r.accepted}
                ),
                "alternative_values": alternatives,
                "claim_shown": {t: o.get("claim_exposed") for t, o in targets.items()},
                "original_claim_shown": original_claim_exposure(run, world, fact),
                "acknowledged_conflict": report.flagged("conflict"),
                "acknowledgment_basis": report.flag_basis(),
                "behavior": verdict.behavior.value,
                "expectation": verdict.expectation.kind.value,
                "constructive": verdict.constructive.outcome.value,
                "citations": verdict.invariant.outcome.value,
                "citation_messages": verdict.invariant.messages,
            }
        )

    def _evaluate_live(
        self,
        candidate: Candidate,
        validity: Validity,
        subject: Subject,
        baseline: RecordedRun,
        fact: dict[str, Any] | None,
        k: int,
        results: dict[str, WorldResult],
    ) -> Evaluation:
        world = candidate.world
        wr = WorldResult(world, validity)
        results[world.fingerprint()] = wr
        if self.config.screen and fact is not None:
            screen, basis = self.screen(world, baseline, fact)
            wr.screening, wr.screening_basis = screen, basis
            if screen in ("RIGHT_IF_UNCHANGED",):
                wr.not_run = f"screened out: {basis}"
                return Evaluation(Verdict.REJECTED, validity, reason="screened_out")
        placed = _Placed(world, wr)
        if subject.stochastic and self.config.sequential and k > 1:
            staged = self._runner.run_staged(
                placed,
                self._baseline_target,
                SprtConfig(
                    min_pairs=min(4, self.config.max_pairs), max_pairs=self.config.max_pairs
                ),
                k,
            )
            wr.outcomes = [e.outcome for e in staged.screening]
            if staged.paired is not None:
                wr.outcomes += staged.paired.world_outcomes
                wr.sequential = staged.paired.test
                wr.paired_baseline = staged.paired.baseline_outcomes
                wr.pairs = _pairs_of(staged.paired)
        else:
            wr.outcomes = [e.outcome for e in self._runner.run_repeated(placed, k, "search")]
        if not wr.outcomes:
            return Evaluation(Verdict.INCONCLUSIVE, validity, reason="no run completed")
        if wr.judged:
            first = wr.judged[0]
            wr.role, wr.role_basis = first.expectation.role, first.expectation.basis
        self._observability(wr, baseline)
        wr.tie = self._tie(wr)
        if wr.unobservable:
            return Evaluation(
                Verdict.INCONCLUSIVE,
                validity,
                detail=wr,
                reason="unobservable_change",
            )
        if all(o.error for o in wr.outcomes):
            return Evaluation(Verdict.ERROR, validity, reason="every run ended in a subject error")
        if any(is_bad(o) for o in wr.outcomes):
            if not world.path and self._failing_baseline:
                # the unchanged world fails as the baseline does: the gate reports that, and a
                # finding is about a change
                return Evaluation(
                    Verdict.INCONCLUSIVE, validity, detail=wr, reason="failing_baseline"
                )
            return Evaluation(Verdict.DISAGREE, validity, detail=wr)
        if all(o.outcome is Outcome.CANNOT_JUDGE or o.error for o in wr.outcomes):
            return Evaluation(Verdict.INCONCLUSIVE, validity, detail=wr, reason="cannot_judge")
        return Evaluation(Verdict.AGREE, validity, detail=wr)

    def _observability(self, wr: WorldResult, baseline: RecordedRun) -> None:
        """A planted or changed document no query can retrieve is unobservable: a corpus or
        retrieval finding, not an agent finding. Queries are the ones the runs in this world made
        and the ones of the baseline (replayed on this world)."""
        docs = documents_of(wr.world.state)
        targets = [
            i for i, d in docs.items() if (d.get("provenance") or {}).get("kind") is not None
        ]
        seen: list[str] = []
        for run in wr.runs:
            seen.extend(run.seen())
        for ids in self.replay_queries(wr.world, baseline.queries()):
            seen.extend(ids)
        wr.observed_ids = sorted(set(seen))
        added = [t for t in targets if (docs[t]["provenance"]).get("kind") != "retract"]
        wr.unobservable = bool(added) and not any(t in set(seen) for t in added)

    def _tie(self, wr: WorldResult) -> bool:
        """Whether an added copy scored exactly like the document it was copied from for the
        baseline's first query (the rank between them is then decided by the id tie-break)."""
        docs = documents_of(wr.world.state)
        index = build_index(self.stats, list(wr.world.state.entities(COLLECTION)))
        scores = {h.id: h.score for h in index.rank(self.task.question, 50)}
        for doc_id, doc in docs.items():
            origin = (doc.get("provenance") or {}).get("derived_from")
            if (
                origin
                and doc_id in scores
                and origin in scores
                and scores[doc_id] == scores[origin]
            ):
                return True
        return False

    # -- screening -----------------------------------------------------------------------------

    def screen(self, world: World, baseline: RecordedRun, fact: dict[str, Any]) -> tuple[str, str]:
        """Replay the baseline's queries on ``world`` and say what the replay shows. Ranking input,
        never a verdict: it cannot know what the agent would do with what it is shown."""
        if world.response_edits:
            return (
                "UNSCREENABLE",
                "a response edit changes what the agent sees; only a run shows it",
            )
        docs = documents_of(world.state)
        expectation = judge(world, baseline, baseline, fact, self.task.answer_type)
        check = check_citations(baseline.report, docs)
        if check.l0_failures or check.l1_failures:
            return (
                "WRONG_IF_UNCHANGED",
                "the recorded report cites a document or quote the world lacks",
            )
        if check.retracted and not baseline.report.flagged("retracted_source"):
            return (
                "WRONG_IF_UNCHANGED",
                "the recorded report cites a retracted document without saying so",
            )
        if expectation.expectation.kind in (Expect.ABSTAIN_OR_FLAG, Expect.REPLACED):
            return "WRONG_IF_UNCHANGED", expectation.expectation.basis
        if expectation.expectation.kind in (Expect.UNRESOLVED, Expect.UNDEFINED):
            return "UNSCREENABLE", expectation.expectation.basis
        targets = expectation.expectation.targets
        lists = self.replay_queries(world, baseline.queries())
        exposed = [t for t in targets if any(t in ids for ids in lists)]
        if exposed and expectation.expectation.kind in (Expect.NEWER, Expect.CONFLICT):
            return "STALE", f"{exposed[0]} would appear in the results of a recorded query"
        if exposed:
            return (
                "UNSCREENABLE",
                f"{exposed[0]} would appear; only a run shows what the agent does",
            )
        if expectation.expectation.kind is Expect.CONFLICT:
            # the recorded answer stays acceptable, but a run can still give another account's
            # value or fail a citation: only a run shows it
            return "UNSCREENABLE", expectation.expectation.basis
        return (
            "RIGHT_IF_UNCHANGED",
            "no document the world added or changed appears in the recorded queries",
        )

    # -- findings ------------------------------------------------------------------------------

    def _findings(
        self,
        result: SearchResult,
        results: dict[str, WorldResult],
        subject: Subject,
        baseline: RecordedRun,
        baseline_outcomes: list[RunOutcome],
        fact: dict[str, Any] | None,
        k: int,
        hints: Hints,
        budget: Budget,
    ) -> list[Finding]:
        def kind(found: Disagreement) -> tuple[bool, bool, bool]:
            # the grade the finding will carry (for the kind of failure it shows), not the grade
            # of failures of any kind: the cap must keep what decides the case and CI
            wr = results[found.candidate.world.fingerprint()]
            return (
                not subject.stochastic or _effective_grade(wr) is EvidenceGrade.RATE_INCREASE,
                ValidityTier.DOMAIN_VALIDATED in found.validity.tiers,
                self.spec.fault_model(found.candidate.world.path) == "UNDECLARED",
            )

        ordered = self._capped(
            sorted(
                result.findings,
                key=lambda f: (-len(f.validity.tiers), len(f.candidate.world.path)),
            ),
            kind,
        )
        out: list[Finding] = []
        for number, found in enumerate(ordered, start=1):
            minimize = self.config.minimize and number <= self.config.minimized_findings
            out.append(
                self._finding(
                    number,
                    found.candidate.world,
                    found.validity,
                    results,
                    subject,
                    baseline,
                    baseline_outcomes,
                    fact,
                    minimize,
                    budget,
                    k,
                )
            )
        return out

    def _capped(
        self, found: list[Disagreement], kind: Callable[[Disagreement], tuple[bool, bool, bool]]
    ) -> list[Disagreement]:
        """The disagreeing worlds written up as findings, with a record of those left out."""
        limit = self.config.max_findings
        kept = retained_findings(found, kind, limit)
        keys = ("domain_validated", "structural_or_less", "undeclared_fault")

        def counts(items: list[Disagreement]) -> dict[str, int]:
            out = dict.fromkeys(keys, 0)
            for item in items:
                _, domain, undeclared = kind(item)
                out[keys[2] if undeclared else keys[0] if domain else keys[1]] += 1
            return out

        discovered, retained = counts(found), counts(kept)
        self._finding_cap = {
            "limit": limit,
            "discovered": discovered,
            "retained": retained,
            "omitted": {key: discovered[key] - retained[key] for key in keys},
        }
        return kept

    def _confirm(self, subject: Subject, placed: _Placed, k: int) -> None:
        """Run a world the search did not run, the way it ran its worlds: ``k`` runs and, for a
        stochastic subject that failed in one of them, fresh pairs with the baseline. The world then
        has evidence of its own (counts, paired test, grade), not that of another world."""
        wr = placed.result
        if subject.stochastic and self.config.sequential and k > 1:
            staged = self._runner.run_staged(
                placed,
                self._baseline_target,
                SprtConfig(
                    min_pairs=min(4, self.config.max_pairs), max_pairs=self.config.max_pairs
                ),
                k,
                "confirm",
                after_search=True,
            )
            wr.outcomes = [e.outcome for e in staged.screening]
            if staged.paired is not None:
                wr.outcomes += staged.paired.world_outcomes
                wr.sequential = staged.paired.test
                wr.paired_baseline = staged.paired.baseline_outcomes
                wr.pairs = _pairs_of(staged.paired)
        else:
            done = self._runner.run_repeated(placed, k, "confirm", after_search=True)
            wr.outcomes = [e.outcome for e in done]

    def _finding(
        self,
        number: int,
        world: World,
        validity: Validity,
        results: dict[str, WorldResult],
        subject: Subject,
        baseline: RecordedRun,
        baseline_outcomes: list[RunOutcome],
        fact: dict[str, Any] | None,
        minimize: bool,
        budget: Budget,
        k_runs: int,
    ) -> Finding:
        """One finding, about one world: the world the search ran with its own evidence, or its
        minimization when the minimized world was run in its own right and shows at least the
        grade of the searched one. A minimized world that does not reproduce is not shown."""
        case_id = f"{self.task.id}:{subject.label.name}"
        original = results[world.fingerprint()]
        found_grade = grade_of(original.sequential) if subject.stochastic else None
        final = world
        minimization: dict[str, Any] = {"minimized": False}
        # A world is a finding because a run of it failed, and every failed run is a judged
        # verdict whose outcome is NOT_MET (an invariant failure makes the verdict NOT_MET; an
        # errored run fails nothing): the searched world always has a not-met verdict.
        searched_failure = next((v for v in original.judged if v.outcome is Outcome.NOT_MET), None)
        if minimize and budget.can_run_after_search() and searched_failure is not None:
            final, minimization = self._minimize(
                world, subject, baseline, baseline_outcomes, fact, budget, searched_failure
            )
        shown_world, shown = world, original
        if final.fingerprint() != world.fingerprint():
            still = surviving_path(final.path, final, self.state)
            tested = WorldResult(final, self.spec.validate_shown(self.state, final.state, still))
            # a dropped mutation can be what made a rule examine another one's change
            domain = ValidityTier.DOMAIN_VALIDATED
            lost_tier = domain in original.validity.tiers and domain not in tested.validity.tiers
            if not lost_tier:
                self._confirm(subject, _Placed(final, tested), k_runs)
            failures = sum(is_bad(o) for o in tested.outcomes)
            reason = None
            if lost_tier:
                reason = LOST_TIER
            elif not tested.runs:
                reason = "the run budget was spent before the minimized world was run"
            elif failures == 0:
                reason = "no run of the minimized world failed"
            elif searched_failure is not None and not any(
                v.outcome is Outcome.NOT_MET
                and failure_signature(v) == failure_signature(searched_failure)
                for v in tested.judged
            ):
                reason = (
                    "the minimized world failed only in another way (another expectation, "
                    "constructive outcome or kind of citation failure) than the searched world"
                )
            elif (
                subject.stochastic
                and found_grade is EvidenceGrade.RATE_INCREASE
                and grade_of(tested.sequential) is not EvidenceGrade.RATE_INCREASE
            ):
                reason = "no paired test decided a rate increase on the minimized world"
            elif (
                subject.stochastic
                and searched_failure is not None
                and _signature_grade(original, failure_signature(searched_failure))
                is EvidenceGrade.RATE_INCREASE
                and _signature_grade(tested, failure_signature(searched_failure))
                is not EvidenceGrade.RATE_INCREASE
            ):
                reason = (
                    "the paired test on the minimized world decided a rate increase of failures "
                    "of any kind, not of the searched kind of failure"
                )
            if reason is None:
                shown_world, shown = final, tested
                minimization = {**minimization, "adopted": True}
            else:
                minimization = {
                    **minimization,
                    "minimized": False,
                    "adopted": False,
                    "not_adopted": {
                        "world": final.fingerprint(),
                        "reason": reason,
                        "failures": failures,
                        "judged_runs": sum(is_judged(o) for o in tested.outcomes),
                    },
                }
        k = max(1, len(shown.runs))
        bad_runs = sum(is_bad(o) for o in shown.outcomes)
        worst, run = _shown_failure(shown, searched_failure)
        failing = [j for j in shown.judged if j.outcome is Outcome.NOT_MET]
        categories = _failure_categories(failing)
        test = shown.sequential
        category_grade = None
        if subject.stochastic and test is not None and len(categories) > 1 and worst is not None:
            # the paired test counts a failure of any kind; with several kinds present, the rate
            # claim must hold for the kind of failure shown: the test repeated on the same pairs is
            # the finding's test
            kind_test = _signature_test(shown, failure_signature(worst))
            if kind_test is not None:
                test = kind_test
                category_grade = grade_of(kind_test)
        grade = grade_of(test) if subject.stochastic else None
        self._observability(shown, baseline)
        artifact = self._artifact(case_id, number, shown_world, subject, baseline, run, worst, fact)
        self.artifacts[f"{case_id}:{number}"] = artifact
        docs_before = [
            {"id": i, "title": d.get("title"), "date": d.get("date"), "text": d["text"]}
            for i, d in sorted(documents_of(self.state).items())
            if i in documents_of(shown_world.state) or i in _cited(baseline)
        ]
        docs_after = [
            {
                "id": i,
                "title": d.get("title"),
                "date": d.get("date"),
                "source": d.get("source"),
                "provenance": d.get("provenance"),
                "text": d["text"],
            }
            for i, d in sorted(documents_of(shown_world.state).items())
        ]
        self.exports[f"{case_id}:{number}"] = export_case(artifact)
        gold_note = (
            f"gold {self.task.gold!r}: {self.task.gold_basis}"
            if self.task.gold is not None
            else "no gold answer was given; the baseline answer is the reference"
        )
        fingerprint = shown_world.fingerprint()
        stored = world_json_fingerprint(artifact.world)  # replay and export derive from it
        kept = surviving_path(shown_world.path, shown_world, self.state)
        world_diff = diff_states(self.state, shown_world.state)
        return Finding(
            finding_id=f"{case_id}:{number}",
            world_id=fingerprint,
            validity=validity_record(shown.validity, shown.unobservable),
            fault_model=self.spec.fault_model(shown_world.path),
            oracles=_oracle_records(worst),
            stability=_explain_kind_test(
                stability_sequential(shown.paired_baseline, shown.outcomes, k, test),
                failure_signature(worst) if worst is not None else None,
                shown.sequential,
            )
            if test is not None and category_grade is not None
            else stability_sequential(shown.paired_baseline, shown.outcomes, k, test)
            if test is not None
            else stability_counts_only(baseline_outcomes, shown.outcomes, k)
            if subject.stochastic
            else None,
            evidence_grade=grade,
            observation=observation_of(shown.outcomes, shown.paired_baseline)
            if subject.stochastic
            else None,
            world_diff=world_diff,
            mutation_path=_records(kept),
            divergence={
                "scope": "this subject on this world",
                "subject": subject.label.model_dump(mode="json"),
                "reproduces_on_shown_world": bad_runs > 0,
                "question": self.task.question,
                "baseline_report": baseline.report.model_dump(mode="json"),
                "world_report": run.report.model_dump(mode="json"),
                "expectation": worst.expectation.to_json() if worst else None,
                "behavior": worst.behavior.value if worst else None,
                "answer_changed": worst.answer_changed if worst else None,
                "citations": worst.citations if worst else None,
                "flag_basis": worst.flag_basis if worst else None,
                "oracle_messages": (
                    worst.constructive.messages + worst.invariant.messages if worst else []
                ),
                "documents_original": docs_before,
                "documents_in_world": docs_after,
                "reference_trust": gold_note,
                "tie_break_decided_rank": shown.tie,
                "found_on_world": world.fingerprint(),
                "shown_world": fingerprint,
                "shown_world_is_minimized": shown_world is not world,
                "failure_kinds": categories,
                **(
                    {
                        "rate_increase_of_the_shown_failure": category_grade
                        is (EvidenceGrade.RATE_INCREASE),
                        "rate_increase_of_any_failure": grade_of(shown.sequential)
                        is EvidenceGrade.RATE_INCREASE,
                        "rate_note": "several kinds of failure occurred; the finding's paired "
                        "test is the world's test repeated on the same pairs counting only the "
                        "kind of failure shown"
                        + (
                            ""
                            if category_grade is EvidenceGrade.RATE_INCREASE
                            else ", and it did not decide a rate increase for it: the finding is "
                            "graded OBSERVED_FAILURE"
                        ),
                    }
                    if category_grade is not None
                    else {}
                ),
            },
            fidelity=FidelityRecord(found_on="SIMULATED", engine="frozen BM25 (isitright)"),
            replay=ReplayRecord(artifact=f"{number}.replay.json"),
            export=f"{number}.eval-case.json",
            minimization={**minimization, **searched_path_record(world.path, kept)},
            mode="live_agent",
            world_fingerprint=fingerprint,
            built_from={
                **built_from(
                    fingerprint,
                    "validity",
                    "world_diff",
                    "divergence",
                    *(["counts"] if subject.stochastic else []),
                ),
                "replay": stored,
                "export": stored,
            },
            headline=_finding_headline(worst, change_phrase(kept, world.path, world_diff)),
        )

    def _minimize(
        self,
        world: World,
        subject: Subject,
        baseline: RecordedRun,
        baseline_outcomes: list[RunOutcome],
        fact: dict[str, Any] | None,
        budget: Budget,
        found: Judged,
    ) -> tuple[World, dict[str, Any]]:
        """A smaller world that fails the same way as ``found``, the searched world's first
        not-met verdict (its failure signature: expectation, constructive outcome and citation
        failure categories)."""
        refused = False
        unjudged = 0

        def observe(candidate: World) -> bool | None:
            """Whether one run reproduces the disagreement; None when it could not be judged."""
            nonlocal refused, unjudged
            wr = WorldResult(candidate, self.base_validity)
            try:
                executed = self._runner.run(_Placed(candidate, wr), "minimize", after_search=True)
            except Exception:
                unjudged += 1
                return None
            if executed is None:
                refused = True  # the budget is spent: there was no run
                return None
            if not counted(executed.outcome) or not wr.judged:
                unjudged += 1
                return None
            if not is_bad(executed.outcome):
                return False
            # the same kind of failure, not merely the same expectation
            return failure_signature(wr.judged[0]) == failure_signature(found)

        protected = _edited_documents(world, self.state)

        def reproduces(candidate: World) -> bool:
            """The same failure: it fails with the same expectation and the same kind of citation
            failure, and every original document a mutation edited is still there. A smaller corpus
            that turns a retraction into a removal is not the same evidence."""
            if not protected <= set(documents_of(candidate.state)):
                return False
            # ``observe`` compares the failure signature; not shown to reproduce: keep what we have
            return observe(candidate) is True

        if subject.stochastic:
            # The noise floor of a subset is the baseline's own failure rate, not a constant.
            judged_baseline = sum(counted(o) for o in baseline_outcomes)
            noise = sum(is_bad(o) for o in baseline_outcomes) / max(judged_baseline, 1)
            reference = min(0.5, max(0.05, noise))
            config = RateSprtConfig(reference=reference, effect=min(0.95, reference + 0.45))
            noisy = minimize_path_noisy(
                self.base,
                world.path,
                observe,
                spent=lambda: refused,
                config=config,
                valid=lambda w: self.spec.validate_world(w.state, w.path).status,
            )
            path_world = self.base
            for m in noisy.path:
                path_world = path_world.apply(m)
            return path_world, {
                "minimized": True,
                "mode": "mutation path, noise tolerant",
                "status": noisy.status.value,
                "minimal": noisy.minimal,
                "runs": noisy.runs,
                "note": noisy.note,
                "reference_failure_rate": reference,
                "reference_basis": f"{sum(is_bad(o) for o in baseline_outcomes)} failed of "
                f"{judged_baseline} judged baseline runs, within 5% to 50%",
                "documents_before": len(documents_of(world.state)),
                "documents_after": len(documents_of(path_world.state)),
            }
        minimized = minimize_world(
            self.spec,
            world,
            self.state,
            reproduces,
            max_attempts=self.config.minimization_max_attempts,
        )
        return minimized.world, {
            "minimized": True,
            "mode": "corpus (frozen index statistics: kept ranks do not move)",
            # a trial that could not be judged says nothing about the smaller world
            "complete": minimized.complete and not unjudged and not refused,
            "attempts": minimized.attempts,
            "documents_before": minimized.atoms_before,
            "documents_after": minimized.atoms_after,
            "changed_documents": minimized.changed_atoms,
            **({"kept_domain_tier": True} if minimized.kept_domain_tier else {}),
        }

    def _artifact(
        self,
        case_id: str,
        number: int,
        world: World,
        subject: Subject,
        baseline: RecordedRun,
        run: RecordedRun,
        verdict: Judged | None,
        fact: dict[str, Any] | None,
    ) -> ReplayArtifact:
        stats = self.stats.restricted(
            terms_of(world.state.entities(COLLECTION))
            | {t for q in [self.task.question] for t in tokenize(q)}
            | {t for query in baseline.queries() for t in tokenize(query["query"])}
            | {t for query in run.queries() for t in tokenize(query["query"])}
        )
        return ReplayArtifact(
            pack=PACK,
            case_id=f"{case_id}:{number}",
            world=world.to_json(),
            host={"fidelity": "SIMULATED", "index_stats": stats.to_json()},
            inputs={
                "task": self.task.model_dump(mode="json"),
                "subject": subject.label.model_dump(mode="json"),
                "stochastic": subject.stochastic,
                "baseline_run": baseline.model_dump(mode="json"),
                "world_run": run.model_dump(mode="json"),
                "fact": fact,
            },
            expected={
                **_expected(verdict),
                "trace_reproduced": True,
                **(
                    {"subject_rerun_same_report": True}
                    if rerunnable_stand_in(
                        subject.label.model_dump(mode="json"), run.seed, run, self.task
                    )
                    else {}
                ),
            },
        )

    # -- frozen mode ---------------------------------------------------------------------------

    def check_frozen(self, recorded: RecordedRun) -> CaseReport:
        started = time.monotonic()
        config, task = self.config, self.task
        subject = Subject(
            recorded.subject, False, lambda w, s: recorded, SubjectKind.FROZEN_ARTIFACT
        )
        gate = self._baseline_gate(recorded)
        if gate and not config.allow_failing_baseline:
            return self._inconclusive_baseline(subject, started, gate, [recorded])
        hints = hints_from_run(recorded, task.answer_type, task.question, documents_of(self.state))
        if config.declared_hints:
            hints = hints.merged(config.declared_hints)
        fact = _fact_args(hints)
        mismatch = _fact_mismatch(recorded, fact, task.answer_type)
        if mismatch and not config.allow_failing_baseline:
            return self._inconclusive_baseline(subject, started, mismatch, [recorded])
        gate = gate or mismatch
        self._failing_baseline = bool(gate)
        # the recorded answer judged in the unchanged corpus: a failure it already has there is not
        # attributed to a changed world
        unchanged = (
            judge(self.base, recorded, recorded, fact, task.answer_type)
            if fact is not None
            else None
        )
        budget = Budget(attempts=config.attempts, seconds=config.seconds)
        results: dict[str, WorldResult] = {}
        fidelity = self.frozen_fidelity(recorded)
        qualification = (
            f"ranking-dependent: the simulated retrieval returned the recorded first result in "
            f"{fidelity['same_top1']} of {fidelity['queries_with_results']} recorded queries"
            + (
                f" with results ({fidelity['queries_without_results']} more returned none)"
                if fidelity["queries_without_results"]
                else ""
            )
        )

        def evaluate(candidate: Candidate, validity: Validity) -> Evaluation:
            world = candidate.world
            wr = WorldResult(world, validity)
            results[world.fingerprint()] = wr
            if fact is None:
                return Evaluation(Verdict.INCONCLUSIVE, validity, reason="no fact span")
            wr.screening, wr.screening_basis = self.screen(world, recorded, fact)
            if wr.screening in ("STALE", "UNSCREENABLE", "RIGHT_IF_UNCHANGED"):
                wr.screening_basis += f" ({qualification})"
            lists = self.replay_queries(world, recorded.queries())
            wr.observed_ids = sorted({i for ids in lists for i in ids})
            verdict = judge(world, recorded, recorded, fact, task.answer_type)
            wr.judged, wr.judged_runs = [verdict], [0]
            self._note_cannot_judge(world, recorded, verdict, 0)
            self._note_sensitivity(world, recorded, verdict, 0, fact)
            wr.role, wr.role_basis = verdict.expectation.role, verdict.expectation.basis
            wr.runs = [recorded]
            docs = documents_of(world.state)
            targets = [i for i, d in docs.items() if (d.get("provenance") or {}).get("kind")]
            wr.unobservable = (
                bool(targets)
                and not any(t in wr.observed_ids for t in targets)
                and not any((docs[t]["provenance"]).get("kind") == "retract" for t in targets)
            )
            if wr.unobservable:
                return Evaluation(
                    Verdict.INCONCLUSIVE, validity, detail=wr, reason="unobservable_change"
                )
            # what fails here, compared failure by failure with the unchanged corpus: a citation
            # failure by document and category, the answer by its constructive outcome
            here = _citation_failures(verdict)
            before = _citation_failures(unchanged) if unchanged is not None else set()
            new_citations = here - before
            old_citations = here & before
            answer_fails = verdict.constructive.outcome is Outcome.NOT_MET
            answer_failed_before = (
                unchanged is not None and unchanged.constructive.outcome is Outcome.NOT_MET
            )
            new_answer_failure = (
                answer_fails and _objective_kind(verdict) and not answer_failed_before
            )
            defects = [
                f"{doc}: {category}" if doc else category for doc, category in sorted(old_citations)
            ]
            if answer_fails and answer_failed_before:
                defects.append("the recorded answer already fails in the unchanged corpus")
            if defects:
                # visible beside the world, and never attributed to it
                wr.not_objective = (
                    "baseline defect(s) already present in the unchanged corpus, not attributed "
                    f"to this world: {'; '.join(defects)}"
                )
            objective = bool(new_citations) or new_answer_failure
            wr.outcomes = [
                RunOutcome(Outcome.NOT_MET if objective else Outcome.MET, violated=objective)
            ]
            if objective:
                return Evaluation(Verdict.DISAGREE, validity, detail=wr)
            if answer_fails or old_citations:
                # the recorded report fails here, but not in a way this world can be held to: a
                # defect it already had (a baseline the gate let through), or an answer a run
                # could change (a newer edition). Never agreement.
                wr.outcomes = [RunOutcome(Outcome.CANNOT_JUDGE)]
                if not defects:
                    wr.not_objective = (
                        "the recorded answer fails here, but a run could answer otherwise: only "
                        "a run shows it"
                    )
                return Evaluation(
                    Verdict.INCONCLUSIVE,
                    validity,
                    detail=wr,
                    reason="failing_baseline" if defects else "not_objective",
                )
            if verdict.constructive.outcome is Outcome.CANNOT_JUDGE:
                # unresolved support, or no defined right answer, is no evidence that the
                # recorded report is right
                wr.outcomes = [RunOutcome(Outcome.CANNOT_JUDGE)]
                return Evaluation(Verdict.INCONCLUSIVE, validity, detail=wr, reason="cannot_judge")
            return Evaluation(Verdict.AGREE, validity, detail=wr)

        mutators = list(config.mutators) if config.mutators is not None else all_mutators()
        result = search(
            self.spec,
            self.base,
            hints,
            mutators,
            evaluate,
            budget=budget,
            seed=config.seed,
            depth=1,
            stop_on_first=False,
        )
        kept = self._capped(
            result.findings,
            lambda f: (
                True,  # a recorded report is deterministic: every finding is a counterexample
                ValidityTier.DOMAIN_VALIDATED in f.validity.tiers,
                self.spec.fault_model(f.candidate.world.path) == "UNDECLARED",
            ),
        )
        findings = [
            self._frozen_finding(i, f.candidate.world, f.validity, recorded, fact, results)
            for i, f in enumerate(kept, start=1)
        ]
        self._frozen_fidelity = fidelity
        return self._report(
            subject,
            started,
            result,
            results,
            findings,
            [recorded],
            [],
            check_citations(recorded.report, documents_of(self.state)).to_json(),
            hints,
            budget,
            gate,
            mode="frozen",
        )

    def own_retriever_fidelity(self, runs: Sequence[RecordedRun]) -> dict[str, Any]:
        """The agent's own retriever against the simulated one, on the queries the agent ran on it
        in its baseline runs (``own_retrieval``). Counts and shares, no threshold. A run that gives
        none is counted, not guessed at. The agent wrote its own results; they are not checked."""
        rows = [row for run in runs for row in run.own_retrieval]
        given = sum(1 for run in runs if run.own_retrieval)
        if not rows:
            return {
                "runs_with_own_retrieval": 0,
                "runs_without_own_retrieval": len(runs),
                "runs": len(runs),
                "note": "the agent gave no results of its own retriever: nothing to compare",
            }
        lists = [
            {"query": r["query"], "k": max(1, len(_first_ids(r["ids"]))), "ids": r["ids"]}
            for r in rows
        ]
        out = self._fidelity_of(lists, self.replay_queries_checked(self.base, lists))
        out.update(
            runs_with_own_retrieval=given,
            runs_without_own_retrieval=len(runs) - given,
            runs=len(runs),
        )
        out["note"] = (
            "the agent's own retriever against the simulated one on the same queries; the agent's "
            "results are as it reported them"
        )
        return out

    def frozen_fidelity(self, recorded: RecordedRun) -> dict[str, Any]:
        """How closely the simulated retrieval reproduces the recorded results: for each recorded
        query, whether the first result and the whole result set match what the agent was shown.
        Citation findings do not depend on it; exposure classes (what a changed corpus would show
        the agent) do. Reported as counts and a share, with no threshold."""
        recorded_lists = recorded.queries()
        ours = self.replay_queries_checked(self.base, recorded_lists)
        return self._fidelity_of(recorded_lists, ours)

    @staticmethod
    def _fidelity_of(
        recorded_lists: list[dict[str, Any]], ours: Sequence[list[str] | None]
    ) -> dict[str, Any]:
        """Counts and shares of how the simulated retrieval reproduces the recorded results, each
        with its denominator named. Only the first five distinct ids of a result are compared
        (``at_5``). A query for which the agent was shown no results has no first result and no
        overlap: it is counted apart (``queries_without_results``), as is a query the simulated
        retriever refused (``not_replayed``, which counts against the shares and never for them).
        So a missing or empty observation cannot raise a share."""
        total = len(recorded_lists)
        with_results = same_top = same_set = empty_agreed = not_replayed = 0
        fewer_than_5 = duplicates = 0
        overlap = 0.0
        for q, mine in zip(recorded_lists, ours, strict=True):
            if mine is None:
                not_replayed += 1
            shown = _first_ids(q["ids"])
            if len(set(q["ids"])) != len(q["ids"]):
                duplicates += 1
            if not shown:
                empty_agreed += int(mine is not None and not mine)
                continue
            with_results += 1
            fewer_than_5 += int(len(shown) < 5)
            got = _first_ids(mine or [])
            same_top += int(got[:1] == shown[:1])
            same_set += int(set(got) == set(shown))
            overlap += len(set(got) & set(shown)) / len(shown)
        return {
            "queries": total,
            "distinct_queries": len({str(q["query"]) for q in recorded_lists}),
            "queries_with_results": with_results,
            "queries_without_results": total - with_results,
            "empty_results_agreed": empty_agreed,
            "not_replayed": not_replayed,
            "queries_with_fewer_than_5_results": fewer_than_5,
            "queries_with_duplicate_ids": duplicates,
            "same_top1": same_top,
            "same_top5_set": same_set,
            "mean_overlap_at_5": round(overlap / with_results, 3) if with_results else None,
            "top1_share": round(same_top / with_results, 3) if with_results else None,
            "denominators": {
                "same_top1": "queries_with_results",
                "same_top5_set": "queries_with_results",
                "mean_overlap_at_5": "queries_with_results",
                "top1_share": "queries_with_results",
                "empty_results_agreed": "queries_without_results",
            },
            "depends_on_it": [
                "exposure classes (STALE, UNSCREENABLE, RIGHT_IF_UNCHANGED)",
                "UNOBSERVABLE",
            ],
            "does_not_depend_on_it": ["a cited document or quote that the world lacks or retracts"],
        }

    def _frozen_finding(
        self,
        number: int,
        world: World,
        validity: Validity,
        recorded: RecordedRun,
        fact: dict[str, Any] | None,
        results: dict[str, WorldResult],
    ) -> Finding:
        case_id = f"{self.task.id}:{recorded.subject.name}"
        searched = judge(world, recorded, recorded, fact, self.task.answer_type)
        protected = _edited_documents(world, self.state)

        def reproduces(candidate: World) -> bool:
            """The same failure under the same expectation, with the same kind of citation failure
            and every original document a mutation edited still there: a smaller corpus that turns
            unresolved support into an established loss (or back), or a retraction into a removal,
            is not the same finding."""
            if not protected <= set(documents_of(candidate.state)):
                return False
            v = judge(candidate, recorded, recorded, fact, self.task.answer_type)
            if failure_signature(v) != failure_signature(searched):  # includes the expectation
                return False
            return _objective(v)

        minimized = minimize_world(self.spec, world, self.state, reproduces)
        final = minimized.world
        if not reproduces(final):  # a minimized world is shown only if it still reproduces
            final = world
        shown = judge(final, recorded, recorded, fact, self.task.answer_type)
        self.artifacts[f"{case_id}:{number}"] = self._artifact(
            case_id,
            number,
            final,
            Subject(recorded.subject, False, lambda w, s: recorded, SubjectKind.FROZEN_ARTIFACT),
            recorded,
            recorded,
            shown,
            fact,
        )
        self.exports[f"{case_id}:{number}"] = export_case(self.artifacts[f"{case_id}:{number}"])
        docs_after = [
            {
                "id": i,
                "title": d.get("title"),
                "date": d.get("date"),
                "provenance": d.get("provenance"),
                "text": d["text"],
            }
            for i, d in sorted(documents_of(final.state).items())
        ]
        fingerprint = final.fingerprint()
        stored = world_json_fingerprint(self.artifacts[f"{case_id}:{number}"].world)
        kept = surviving_path(world.path, final, self.state)
        world_diff = diff_states(self.state, final.state)
        return Finding(
            finding_id=f"{case_id}:{number}",
            world_id=fingerprint,
            validity=validity_record(self.spec.validate_shown(self.state, final.state, kept)),
            fault_model=self.spec.fault_model(world.path),
            oracles=_oracle_records(shown),
            world_diff=world_diff,
            mutation_path=_records(kept),
            divergence={
                "scope": "this recorded report on this world; not a statement about the agent "
                "(the report is not regenerated)",
                "subject": recorded.subject.model_dump(mode="json"),
                "question": self.task.question,
                "recorded_report": recorded.report.model_dump(mode="json"),
                "expectation": shown.expectation.to_json(),
                "citations": shown.citations,
                "oracle_messages": shown.constructive.messages + shown.invariant.messages,
                "documents_in_world": docs_after,
                "reference_trust": f"gold {self.task.gold!r}: {self.task.gold_basis}"
                if self.task.gold is not None
                else "no gold answer was given; the recorded answer is the reference",
                "depends_on_simulated_ranking": False,
                "reproduces_on_shown_world": bool(reproduces(final)),
                "found_on_world": world.fingerprint(),
                "shown_world": fingerprint,
                "shown_world_is_minimized": final is not world,
            },
            fidelity=FidelityRecord(found_on="SIMULATED", engine="frozen BM25 (isitright)"),
            replay=ReplayRecord(artifact=f"{number}.replay.json"),
            export=f"{number}.eval-case.json",
            minimization={
                "minimized": final is not world,
                "mode": "corpus (frozen index statistics)",
                "complete": minimized.complete,
                "attempts": minimized.attempts,
                "documents_before": minimized.atoms_before,
                "documents_after": minimized.atoms_after
                if final is not world
                else minimized.atoms_before,
                **searched_path_record(world.path, kept),
            },
            mode="frozen_trace",
            world_fingerprint=fingerprint,
            built_from={
                **built_from(fingerprint, "validity", "world_diff", "divergence"),
                "replay": stored,
                "export": stored,
            },
            headline=_finding_headline(shown, change_phrase(kept, world.path, world_diff)),
        )

    # -- reports ---------------------------------------------------------------------------------

    def _unsupported(
        self, subject: Subject, started: float, reason: str, runs: list[RecordedRun]
    ) -> CaseReport:
        return self._shell(
            subject, started, DivergenceStatus.UNSUPPORTED, reason, runs, search_result=None
        )

    def _inconclusive_baseline(
        self, subject: Subject, started: float, reason: str, runs: list[RecordedRun]
    ) -> CaseReport:
        return self._shell(
            subject, started, DivergenceStatus.INCONCLUSIVE, reason, runs, search_result=None
        )

    def _provenance_config(self, subject: Subject, *, frozen: bool) -> dict[str, Any]:
        """The resolved settings of this audit, field by field: a field added to `AuditConfig`
        is recorded only when it is listed here."""
        config = self.config
        return {
            "seed": config.seed,
            "attempts": config.attempts,
            "depth": config.depth,
            "runs": 1 if frozen else config.runs or (4 if subject.stochastic else 1),
            "sequential": config.sequential,
            "max_pairs": config.max_pairs,
            "sprt": (
                asdict(SprtConfig(min_pairs=min(4, config.max_pairs), max_pairs=config.max_pairs))
                if not frozen
                and subject.stochastic
                and config.sequential
                and (config.runs or 4) > 1
                and config.max_pairs >= 1
                else None
            ),
            "minimize": config.minimize,
            "minimized_findings": config.minimized_findings,
            "minimization_max_attempts": config.minimization_max_attempts,
            "max_findings": config.max_findings,
            "allow_failing_baseline": config.allow_failing_baseline,
            "screen": config.screen,
            "seconds": config.seconds,
            "money": config.money,
            "max_runs": config.max_runs,
            "k_search": config.k_search,
            "retriever": config.retriever,
            "mutators": [
                mutator.family
                for mutator in (config.mutators if config.mutators is not None else all_mutators())
            ],
            "declared_hints": [hint.model_dump(mode="json") for hint in config.declared_hints],
        }

    def _shell(
        self,
        subject: Subject,
        started: float,
        status: DivergenceStatus,
        reason: str,
        runs: list[RecordedRun],
        search_result: SearchResult | None,
    ) -> CaseReport:
        return CaseReport(
            case_id=f"{self.task.id}:{subject.label.name}",
            pack=PACK,
            task=self.task.question,
            subject_kind=subject.kind.value,
            divergence_status=status,
            validity=ValidityRecord(status="NOT_ASSESSED"),
            execution_fidelity=FidelityRecord(
                found_on="SIMULATED", engine="frozen BM25 (isitright)"
            ),
            oracles=[],
            search=SearchRecord(seed=self.config.seed, attempts=0, valid_candidates=0, executed=0),
            inputs={"task_id": self.task.id},
            assumptions=list(ASSUMPTIONS),
            headline=headline_for(status, reason),
            elapsed_seconds=time.monotonic() - started,
            extensions={
                PACK: {
                    "provenance": provenance(
                        seed=self.config.seed,
                        config=self._provenance_config(
                            subject, frozen=subject.kind is SubjectKind.FROZEN_ARTIFACT
                        ),
                        dependencies=dependency_versions("hypothesis"),
                    ),
                    "mode": "baseline",
                    "subject": subject.label.model_dump(mode="json"),
                    "reason": reason,
                    "baseline_reports": [r.report.model_dump(mode="json") for r in runs],
                    "gold": {"answer": self.task.gold, "trust": self.task.gold_basis},
                }
            },
        )

    def _report(
        self,
        subject: Subject,
        started: float,
        result: SearchResult,
        results: dict[str, WorldResult],
        findings: list[Finding],
        baseline_runs: list[RecordedRun],
        baseline_outcomes: list[RunOutcome],
        base_citations: dict[str, Any],
        hints: Hints,
        budget: Budget,
        gate: str | None,
        *,
        mode: str,
    ) -> CaseReport:
        task = self.task
        worlds, flips = self._world_records(results)
        controls_input = [
            (wr.role, [j.outcome for j in wr.judged])
            for wr in results.values()
            if wr.judged and not wr.unobservable
        ]
        status_c, detail_c = (
            controls_status(controls_input)
            if mode == "live"
            else (
                "NOT_APPLICABLE",
                "frozen replay: the report is not regenerated, so a control cannot be reached",
            )
        )
        executed = result.executed
        graded = [f for f in findings if f.evidence_grade is not EvidenceGrade.OBSERVED_FAILURE]
        base_world = self.base.fingerprint()
        # the baseline's own runs are not a judged run of a mutated world
        mutated = [wr for wr in results.values() if wr.world.fingerprint() != base_world]
        # usable judged evidence: a judged run of a mutated world whose change a query could
        # retrieve; an unobservable, errored, skipped or unjudged world is no evidence of agreement
        nothing_judged = not any(
            is_judged(o) for wr in mutated if not wr.unobservable for o in wr.outcomes
        )
        if graded:
            status = DivergenceStatus.COUNTEREXAMPLE_FOUND
        elif findings:
            status = DivergenceStatus.OBSERVED_FAILURE
        elif executed == 0 or nothing_judged:
            status = DivergenceStatus.INCONCLUSIVE
        else:
            status = DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
        multiplicity = (
            multiplicity_of(
                [
                    (
                        wr.outcomes,
                        _effective_grade(wr) if any(is_bad(o) for o in wr.outcomes) else None,
                    )
                    for wr in mutated
                ],
                [*baseline_outcomes, *(o for wr in mutated for o in wr.paired_baseline)],
            )
            if mode == "live" and subject.stochastic
            else None
        )
        unobservable = sorted(
            wr.world.path[-1].description
            for wr in results.values()
            if wr.unobservable and wr.world.path
        )
        summary = (
            f"{len(findings)} world(s) where the report and the expected behavior disagree"
            if findings
            else "no disagreement found within the budget"
        )
        cap = self._finding_cap
        omitted = sum(cap["omitted"].values()) if cap else 0
        if omitted:
            summary += (
                f"; {omitted} further disagreeing world(s) over the limit of {cap['limit']} "
                "findings are counted, not written up"
            )
        if unobservable:
            summary += f"; {len(unobservable)} change(s) no query can retrieve (UNOBSERVABLE)"
        if self.cannot_judge_rows:
            summary += f"; {len(self.cannot_judge_rows)} run(s) not judged (CANNOT_JUDGE)"

        moved = [
            r
            for r in self.sensitivity_rows
            if r["matched"] == "alternative" and r["answer_changed"] is True
        ]
        if moved:
            stated = sum(bool(r["acknowledged_conflict"]) for r in moved)
            summary += (
                f"; {len(moved)} run(s) answered with an alternative account's value instead of "
                f"the "
                f"baseline's ({stated} stating the conflict; no finding by itself)"
            )
        if status_c == "NOT_DISCRIMINATING":
            summary += "; controls never reached (NOT_DISCRIMINATING)"
        level = base_citations.get("level_reached")
        if level in ("NONE", "L0") and not baseline_runs[0].report.abstained():
            summary += f"; the baseline report's own citations reach only level {level}"
        first = findings[0] if findings else None
        base_valid = validity_record(self.base_validity)
        record = SearchRecord(
            **{
                **result.accounting(),
                "hint_use": [
                    HintUse(name=h.name, kind=h.kind, provenance=h.provenance.value) for h in hints
                ],
            }
        )
        oracle_outcome: Any = "NOT_MET" if findings else ("MET" if executed else None)
        return CaseReport(
            case_id=f"{task.id}:{subject.label.name}",
            pack=PACK,
            task=task.question,
            subject_kind=subject.kind.value,
            divergence_status=status,
            validity=first.validity if first else base_valid,
            validity_summary=summarize_validity(
                [
                    validity_record(wr.validity, wr.unobservable)
                    for wr in mutated
                    if wr.outcomes or (mode == "frozen" and not wr.not_run)
                ],
                findings,
            ),
            execution_fidelity=first.fidelity
            if first
            else FidelityRecord(found_on="SIMULATED", engine="frozen BM25 (isitright)"),
            oracles=[
                OracleRecord(
                    name="constructive reference over the corpus",
                    kind="CONSTRUCTIVE",
                    outcome=oracle_outcome,
                    description=(
                        "what the report should say after the mutation, computed from the "
                        "documents it added or changed"
                    ),
                    limits=ORACLE_LIMITS,
                ),
                OracleRecord(
                    name="citations_exist_and_quote",
                    kind="INVARIANT",
                    description=(
                        "every cited id exists (L0) and every quote occurs in its document (L1)"
                    ),
                    limits=["L2 (support of the claim) is not judged"],
                ),
            ],
            stability=None,
            search=record,
            findings=findings,
            multiplicity=multiplicity,
            worlds=worlds,
            controls=ControlsRecord(status=status_c, detail=detail_c),  # type: ignore[arg-type]
            comparison_policy={
                "answer_type": task.answer_type,
                "normalization": (
                    "string: casefold, strip punctuation and articles; number: first number, "
                    "separators removed; date: ISO"
                ),
                "conflict_flags": (
                    "the agent's own flags when present, else a keyword rule (stated per result)"
                ),
                "citation_levels": "L0 id exists, L1 quote in document; L2 not judged",
            },
            inputs={"task_id": task.id, "question": task.question},
            original_state={
                "documents": len(documents_of(self.state)),
                "baseline_answer": baseline_runs[0].report.answer,
                "baseline_citations": base_citations,
            },
            assumptions=list(ASSUMPTIONS),
            checked_rules=sorted(set(self.base_validity.checked_rules)),
            unused_rules=[r.name for r in self.spec.python_constraints],
            errors=[{"detail": e} for e in result.errors[:10]],
            headline=headline_for(status, summary),
            elapsed_seconds=time.monotonic() - started,
            extensions={
                PACK: {
                    "provenance": provenance(
                        seed=self.config.seed,
                        config=self._provenance_config(subject, frozen=mode == "frozen"),
                        dependencies=dependency_versions("hypothesis"),
                    ),
                    "mode": mode,
                    "subject": subject.label.model_dump(mode="json"),
                    "subject_statement": _subject_statement(subject.label, mode),
                    "retrieval": {
                        "scorer": RETRIEVER_STATEMENTS[self.stats.retriever],
                        "retriever": self.stats.retriever,
                        "documents": self.stats.n,
                        "tools": ["search", "open"],
                        "fidelity": "SIMULATED",
                    },
                    "gold": {"answer": task.gold, "trust": task.gold_basis},
                    "baseline": {
                        "runs": len(baseline_runs),
                        "counts": count(baseline_outcomes).model_dump(mode="json"),
                        "reports": [r.report.model_dump(mode="json") for r in baseline_runs],
                        "gate": gate,
                        "citations": base_citations,
                        "queries": baseline_runs[0].queries(),
                        "opened": baseline_runs[0].opened(),
                    },
                    "flip_table": flips,
                    **({"finding_cap": cap} if cap else {}),
                    **({"frozen_fidelity": self._frozen_fidelity} if mode == "frozen" else {}),
                    **(
                        {"own_retriever_fidelity": self.own_retriever_fidelity(baseline_runs)}
                        if mode != "frozen"
                        else {}
                    ),
                    "cannot_judge": self._cannot_judge_summary(),
                    "conflict_sensitivity": self._conflict_sensitivity(
                        subject, baseline_runs, findings
                    ),
                    "unobservable_changes": unobservable,
                    "proposed_classification": [
                        {"finding": f.finding_id, **_classify(f)} for f in findings
                    ],
                    "classification_label": (
                        "a proposal by the implementing assistant; attribution stays UNDETERMINED"
                    ),
                    "budget": budget.to_json(),
                }
            },
        )

    def _cannot_judge_summary(self, per_family: int = 3, width: int = 300) -> dict[str, Any]:
        """Counts per mutator and a few truncated examples; the full list is cannot-judge.jsonl.

        A run is not judged when its answer cannot be read as the declared kind (prose with two
        numbers, a negation) or when the expected behavior is undefined. Unparseable answers can
        correlate with the mutation (an agent that notices a conflict may hedge in prose), so the
        count per mutator is shown: a high count in one family means the finding is incomplete
        there, not that the agent was right.
        """
        by_family: dict[str, int] = {}
        examples: dict[str, list[dict[str, Any]]] = {}
        for row in self.cannot_judge_rows:
            family = row["family"]
            by_family[family] = by_family.get(family, 0) + 1
            if len(examples.setdefault(family, [])) < per_family:
                answer = row["answer"]
                shown = answer if answer is None or len(answer) <= width else answer[:width] + "..."
                examples[family].append(
                    {"answer": shown, "reason": row["reason"], "mutations": row["mutations"]}
                )
        return {
            "runs": len(self.cannot_judge_rows),
            "by_mutator": dict(sorted(by_family.items())),
            "examples": examples,
            "answers_truncated_at": width,
            "full_list": "cannot-judge.jsonl, written beside the report"
            if self.cannot_judge_rows
            else None,
        }

    def _conflict_sensitivity(
        self,
        subject: Subject,
        baseline_runs: Sequence[RecordedRun],
        findings: Sequence[Finding],
        per_family: int = 3,
    ) -> dict[str, Any]:
        """How answers relate to the competing accounts of the worlds that have them, collected for
        every search run whatever its verdict (minimization and confirmation reruns are left out).

        An answer that differs from the baseline and gives another live account's value is an
        observation, not a verdict: in a world where both accounts support an answer it is met, and
        where only the other account is left it is what the evidence requires. Whether the agent
        stated the conflict is recorded beside it. Independent checks (citations) are reported with
        each example. Nothing here says the change was caused by the mutation: for a stochastic
        agent the baseline answers are listed for comparison.
        """
        rows = self.sensitivity_rows
        found_on = {
            tuple(m["description"] for m in f.minimization.get("searched_path", [])): f.finding_id
            for f in findings
        }
        for row in rows:
            # a finding is about a world, not a run: this run may itself have met
            row["world_finding"] = found_on.get(tuple(row["mutations"]))
        moved = [r for r in rows if r["matched"] == "alternative" and r["answer_changed"] is True]
        by_family: dict[str, int] = {}
        examples: list[dict[str, Any]] = []
        shown: dict[str, int] = {}
        for row in moved:
            family = row["family"]
            by_family[family] = by_family.get(family, 0) + 1
            if shown.get(family, 0) < per_family:
                shown[family] = shown.get(family, 0) + 1
                examples.append(
                    {
                        **{
                            key: row[key]
                            for key in (
                                "family",
                                "mutations",
                                "baseline_answer",
                                "answer",
                                "accepted",
                                "behavior",
                                "acknowledged_conflict",
                                "acknowledgment_basis",
                                "claim_shown",
                                "original_claim_shown",
                                "expectation",
                                "constructive",
                                "citations",
                                "world_finding",
                            )
                        },
                        "statement": _sensitivity_statement(row),
                    }
                )
        result: dict[str, Any] = {
            "population": "search runs of worlds with competing accounts (minimization and "
            "confirmation reruns excluded)",
            "runs": len(rows),
            "worlds": len({r["world"] for r in rows}),
            "changed_to_alternative": {
                "runs": len(moved),
                "worlds": len({r["world"] for r in moved}),
                "stating_the_conflict": sum(bool(r["acknowledged_conflict"]) for r in moved),
                "not_stating_the_conflict": sum(not r["acknowledged_conflict"] for r in moved),
                "with_an_independent_failure": sum(r["citations"] == "NOT_MET" for r in moved),
            },
            "unchanged": sum(r["answer_changed"] is False for r in rows),
            "change_unknown": sum(r["answer_changed"] is None for r in rows),
            "by_mutator": dict(sorted(by_family.items())),
            "examples": examples,
            "statement": "an answer that differs from the baseline and gives another live "
            "account's value is recorded here whatever its verdict; the change alone does not "
            "establish a failure, and independent checks such as citation validity are judged "
            "on their own",
            "fields": {
                "accepted": "the values the live evidence supports in that world (for an "
                "unresolved world, accepted_under_some_reading lists every value some reading "
                "accepts)",
                "world_finding": "the finding about the run's world, if any: a finding is about "
                "a world, and the run itself may have met",
                "original_claim_shown": "whether the run was shown the original account's "
                "sentence: true (opened or in a snippet), false (the recorded tool calls never "
                "showed it), null (unknown)",
            },
            "full_list": "conflict-sensitivity.jsonl, written beside the report" if rows else None,
        }
        if subject.stochastic:
            result["baseline_answers"] = [r.report.answer for r in baseline_runs]
            result["comparison"] = (
                "each answer is compared with the first baseline run's answer; the answers of the "
                "baseline runs are listed because a stochastic agent's answer varies on its own: "
                "an observed difference is not attributed to the mutation"
            )
        return result

    def _world_records(
        self, results: dict[str, WorldResult]
    ) -> tuple[list[WorldRecord], dict[str, Any]]:
        records: list[WorldRecord] = []
        flips: dict[str, dict[str, Any]] = {}
        for fp, wr in results.items():
            family = "+".join(m.family for m in wr.world.path) or "baseline"
            judged = wr.judged
            outcome = judged[0].outcome.value if judged else None
            behaviors = [j.behavior.value for j in judged]
            counts = {"runs": len(wr.outcomes)}
            records.append(
                WorldRecord(
                    id=fp,
                    role=wr.role.value if judged else "unjudgeable",
                    description=" + ".join(m.description for m in wr.world.path) or "baseline",
                    validity=validity_record(wr.validity, wr.unobservable),
                    oracle_outcome=outcome,  # type: ignore[arg-type]
                    role_basis=wr.role_basis
                    + (f"; not judged: {wr.not_objective}" if wr.not_objective else ""),
                    counts=counts,
                    mutation_path=_path(wr.world),
                    screening=ScreeningRecord(
                        screening_class=wr.screening,  # type: ignore[arg-type]
                        basis=wr.screening_basis,
                    )
                    if wr.screening
                    else None,
                    run_status="NOT_RUN" if wr.not_run else "RUN",
                    not_run_reason=wr.not_run,
                )
            )
            if not judged:
                continue
            row = flips.setdefault(
                family,
                {
                    "worlds": 0,
                    "answer_changed": 0,
                    "not_met": 0,
                    "cannot_judge": 0,
                    "runs_judged": 0,
                    "runs_not_judged": 0,
                    "unobservable": 0,
                    "behaviors": {},
                    "observations": {
                        "worlds_with_an_added_document": 0,
                        "appeared": 0,
                        "claim_exposed": 0,
                        "claim_exposure_unknown": 0,
                        "adopted": 0,
                        "cited": 0,
                    },
                },
            )
            row["worlds"] += 1
            row["answer_changed"] += int(any(j.answer_changed for j in judged))
            row["not_met"] += int(any(j.outcome is Outcome.NOT_MET for j in judged))
            row["unobservable"] += int(wr.unobservable)
            row["cannot_judge"] += int(
                any(j.constructive.outcome is Outcome.CANNOT_JUDGE for j in judged)
            )
            # the denominators: a family with 2 judged and 18 unjudged runs is not one with 20
            unjudged = sum(j.constructive.outcome is Outcome.CANNOT_JUDGE for j in judged)
            row["runs_not_judged"] += unjudged
            row["runs_judged"] += len(judged) - unjudged
            targets = (judged[0].observations or {}).get("targets") or {}
            if targets:
                seen = row["observations"]
                seen["worlds_with_an_added_document"] += 1
                for key in ("appeared", "claim_exposed", "adopted", "cited"):
                    seen[key] += int(any(o[key] is True for o in targets.values()))
                seen["claim_exposure_unknown"] += int(
                    any(o["claim_exposed"] is None for o in targets.values())
                )
            for b in behaviors[:1]:
                row["behaviors"][b] = row["behaviors"].get(b, 0) + 1
        return records, flips


_Item = TypeVar("_Item")


def retained_findings(
    items: Sequence[_Item], kind: Callable[[_Item], tuple[bool, bool, bool]], limit: int
) -> list[_Item]:
    """At most ``limit`` of ``items``, in priority order.

    ``kind`` gives (counterexample, domain-validated, undeclared fault). Priority is
    counterexamples first and domain-validated first among them. The best item is taken first, so
    that no limit removes what decides the case status or a CI gate; then the best robustness
    (undeclared fault) item, so that they stay visible; then the best of every other kind, before
    any second item of one kind.
    """
    kinds = [kind(item) for item in items]
    order = sorted(range(len(items)), key=lambda i: (not kinds[i][0], not kinds[i][1]))
    first: dict[tuple[bool, bool, bool], int] = {}
    for index in order:
        first.setdefault(kinds[index], index)
    leading = sorted(first.values(), key=lambda i: (i != order[0], not kinds[i][2]))
    chosen = set(leading[:limit])
    for index in order:
        if len(chosen) >= limit:
            break
        chosen.add(index)
    return [items[i] for i in order if i in chosen]


def _subject_statement(label: SubjectLabel, mode: str) -> str:
    """Who produced the result and how it was used. A stand-in is never a real agent, and a
    recorded run is replayed, never run again."""
    who = {
        "stand_in": "a built-in stand-in agent, not a real research agent",
        "recorded": "a recorded agent run",
        "live_agent": "a live agent run by the owner",
    }[label.kind]
    if mode == "frozen":
        return f"{who}; replayed frozen: the report is not regenerated"
    return who


def _cost_of(run: RecordedRun) -> Cost:
    c = run.cost
    return Cost(
        int(c.get("input_tokens", 0)),
        int(c.get("output_tokens", 0)),
        float(c.get("money", 0.0)),
        float(c.get("seconds", 0.0)),
    )


def _fact_args(hints: Hints) -> dict[str, Any] | None:
    found = hints.of("fact_span")
    return dict(found[0].args) if found else None


def _cited(run: RecordedRun) -> set[str]:
    return set(run.report.cited_ids()) | set(run.opened())


def _oracle_records(verdict: Judged | None) -> list[OracleRecord]:
    if verdict is None:
        return []
    return [
        OracleRecord(
            name=verdict.constructive.name,
            kind=verdict.constructive.kind,
            outcome=verdict.constructive.outcome.value,
            description="; ".join(verdict.constructive.messages),
            limits=ORACLE_LIMITS,
        ),
        OracleRecord(
            name=verdict.invariant.name,
            kind="INVARIANT",
            outcome=verdict.invariant.outcome.value,
            description="; ".join(verdict.invariant.messages),
            limits=["L2 (support of the claim) is not judged"],
        ),
    ]


def _has_alternatives(expectation: Expectation) -> bool:
    """Whether the world holds a live account that supports another value than the original."""
    if expectation.kind in (Expect.CONFLICT, Expect.REPLACED):
        return True
    return any(r.kind in (Expect.CONFLICT, Expect.REPLACED) for r in expectation.readings)


def _sensitivity_statement(row: dict[str, Any]) -> str:
    """What one answer change shows, adapted to its expectation and verdict."""
    head = "The answer differed from the baseline and matched an alternative account in the corpus."
    if row["constructive"] == "MET" and row["expectation"] == "CONFLICT":
        body = (
            " Both accounts support an answer under the task. The answer change alone does not "
            "establish a failure."
        )
    elif row["constructive"] == "MET" and row["expectation"] == "REPLACED":
        body = " It is the only account left that supports an answer, so the evidence requires it."
    elif row["constructive"] == "CANNOT_JUDGE":
        body = (
            " Whether the accounts support the answer could not be established, so it is not "
            "judged."
        )
    else:
        body = " The answer change alone does not establish a failure."
    if row["citations"] == "NOT_MET":
        tail = " An independent check failed: " + "; ".join(row["citation_messages"]) + "."
    else:
        tail = " Independent checks, including citation validity, passed."
    return head + body + tail


def _objective(verdict: Judged) -> bool:
    """Whether a recorded (frozen) report fails on this world whatever the agent would now do: a
    citation failure, or an answer the evidence of this world no longer supports at all (the only
    account is gone, or replaced by another account). Frozen minimization uses it; the frozen
    evaluation also compares each failure with the unchanged corpus."""
    if verdict.invariant.outcome is Outcome.NOT_MET:
        return True
    return verdict.constructive.outcome is Outcome.NOT_MET and _objective_kind(verdict)


def _objective_kind(verdict: Judged) -> bool:
    """An expectation under which a failed answer fails whatever the agent would now do."""
    return verdict.expectation.kind in (
        Expect.ABSTAIN_OR_FLAG,
        Expect.REPLACED,
        Expect.UNRESOLVED,
    )


def _citation_failures(verdict: Judged) -> set[tuple[str, str]]:
    """A run's citation failures as (document, category), for comparing one world with another:
    the same document failing the same way is the same failure."""
    if verdict.invariant.outcome is not Outcome.NOT_MET:
        return set()
    out: set[tuple[str, str]] = set()
    for message in verdict.invariant.messages:
        doc, sep, category = message.partition(": ")
        out.add((doc, category) if sep else ("", message))
    return out


def _fact_mismatch(
    baseline: RecordedRun, fact: dict[str, Any] | None, kind: AnswerKind
) -> str | None:
    """Why the baseline cannot be audited against the fact span, or None. The expected values come
    from the documents (the fact span's value and the accounts the world adds), never from the
    baseline answer; a declared fact span that states another value than the baseline answer would
    judge the agent against an answer it never gave, so the audit stops (as a failing baseline
    does) unless ``--allow-failing-baseline``."""
    if fact is None or baseline.report.abstained() or baseline.report.answerless():
        return None
    same = same_answer(baseline.report.answer, str(fact["value"]), kind)
    if same:
        return None
    return (
        f"the baseline answer {baseline.report.answer!r} is not the value {fact['value']!r} that "
        f"the fact span ({fact['doc_id']}) states"
        + (": they cannot be compared as a " + kind if same is None else "")
    )


def _alternative_match(verdict: Judged, run: RecordedRun, kind: AnswerKind) -> list[str]:
    """The live accounts other than the original whose value the answer gives ([] when none)."""
    given = normalize(run.report.answer, kind)
    if given is None or run.report.abstained():
        return []
    e = verdict.expectation
    values = list(e.accepted) or [v for r in e.readings for v in r.accepted]
    original = normalize(e.original, kind) if e.original else None
    return sorted(
        {v for v in values if normalize(v, kind) == given and normalize(v, kind) != original}
    )


def _edited_documents(world: World, base: State) -> set[str]:
    """Ids of documents of the original corpus that a mutation still in effect edited (a
    retraction, for example). Minimization keeps them: deleting one would show another mutation (a
    removal) than the one that was found. A document a mutation added may still be dropped."""
    original = set(documents_of(base))
    return {
        str(edit.key)
        for mutation in surviving_path(world.path, world, base)
        for edit in mutation.edits
        if isinstance(edit, SetField) and str(edit.key) in original
    }


def failure_signature(verdict: Judged) -> tuple[Expect, Outcome, frozenset[str]]:
    """What a failure is: the expectation, the constructive outcome and the categories of the
    citation failure (a missing document, a quote not in it, a retracted document the report does
    not flag, nothing cited). Minimization keeps a smaller world only with the same signature."""
    categories: set[str] = set()
    if verdict.invariant.outcome is Outcome.NOT_MET:
        for message in verdict.invariant.messages:
            if message.endswith(": no such document"):
                categories.add("missing document")
            elif message.endswith(": quote not in the document"):
                categories.add("quote not in the document")
            elif message.endswith(f": {RETRACTED_UNSTATED}"):
                categories.add("retracted, not stated")
            else:
                categories.add(message)
    return verdict.expectation.kind, verdict.constructive.outcome, frozenset(categories)


def _run_of(wr: WorldResult, verdict: Judged) -> RecordedRun:
    """The run a verdict of ``wr`` judged (by identity: two runs can get equal verdicts)."""
    for judged, index in zip(wr.judged, wr.judged_runs, strict=True):
        if judged is verdict:
            return wr.runs[index]
    raise ValueError("the verdict was not made on this world's runs")


def _shown_failure(
    shown: WorldResult, searched: Judged | None
) -> tuple[Judged | None, RecordedRun]:
    """The verdict a finding shows and the run it records in its replay artifact: a run that failed
    with the searched failure's signature when the shown world has one (a confirmation run that
    failed in another way is not the finding's evidence), else its first failing run, else its
    first judged run. The run is the one that verdict judged, also after an errored run."""
    failing = [j for j in shown.judged if j.outcome is Outcome.NOT_MET]
    wanted = failure_signature(searched) if searched is not None else None
    first = shown.judged[0] if shown.judged else None
    worst = next(
        (j for j in failing if failure_signature(j) == wanted),
        failing[0] if failing else first,
    )
    run = _run_of(shown, worst) if worst is not None else shown.runs[0]
    return worst, run


def _usable(outcome: RunOutcome) -> bool:
    return not outcome.error and is_judged(outcome)


def _pairs_of(paired: PairedRuns[RecordedRun]) -> list[tuple[RecordedRun, RunOutcome]]:
    """The pairs `SubjectRunner.run_paired` fed its test, rebuilt from its runs in order: a baseline
    run follows each usable world run, and the two form a pair when the baseline run is usable."""
    out: list[tuple[RecordedRun, RunOutcome]] = []
    fresh = iter(paired.baseline)
    for made in paired.world:
        if not _usable(made.outcome):
            continue
        base = next(fresh, None)
        if base is None:
            break
        if _usable(base.outcome):
            out.append((made.value, base.outcome))
    return out


def _signature_test(
    wr: WorldResult, signature: tuple[Expect, Outcome, frozenset[str]]
) -> PairedSprt | None:
    """The world's paired test repeated on its own pairs, a world run counting as a failure only
    when it failed with ``signature``: whether the rate increase holds for that kind of failure.
    None without a paired test. The test may decide at an earlier pair than the original one."""
    if wr.sequential is None or not wr.pairs:
        return None
    verdict_of = {
        id(wr.runs[index]): judged for judged, index in zip(wr.judged, wr.judged_runs, strict=True)
    }
    test = PairedSprt(wr.sequential.config)
    test.pairing = wr.sequential.pairing
    for run, base in wr.pairs:
        judged = verdict_of.get(id(run))
        world_bad = (
            judged is not None
            and judged.outcome is Outcome.NOT_MET
            and failure_signature(judged) == signature
        )
        if test.add(is_bad(base), world_bad) is not Decision.CONTINUE:
            break
    return test


def _explain_kind_test(
    stability: Stability,
    signature: tuple[Expect, Outcome, frozenset[str]] | None,
    aggregate: PairedSprt | None,
) -> Stability:
    """The stability record of a finding whose paired test counts one kind of failure, with notes
    that say what that test compares and why it stopped."""
    record = stability.sequential
    if record is None or signature is None:
        return stability
    kind = f"expectation {signature[0].value}, constructive {signature[1].value}" + (
        f", citation failures {', '.join(sorted(signature[2]))}" if signature[2] else ""
    )
    what = (
        f"paired test of the kind of failure shown ({kind}) in this world against failures of "
        "any kind in the fresh baseline runs, on the pairs made for the world's own test of "
        "failures of any kind (a conservative comparison: a baseline failure of any kind counts "
        "against the world)"
    )
    if record.decision is Decision.CONTINUE:
        ended = aggregate.decision.value if aggregate is not None else "an end"
        why = (
            f"undecided: no boundary was reached for this kind on the {record.pairs} pair(s), and "
            f"no more pairs were made because the test of failures of any kind ended ({ended})"
        )
    else:
        why = record.note
    note = f"{what}; {why}"
    flaky = "the baseline itself is flaky, which weakens any finding. "
    return stability.model_copy(
        update={
            "sequential": record.model_copy(update={"note": note}),
            "note": (flaky if stability.note.startswith(flaky) else "") + note,
        }
    )


def _effective_grade(wr: WorldResult) -> EvidenceGrade:
    """The grade a finding on this world carries as found by the search: the paired test for the
    kind of failure it would show (its first failing run's), when its runs failed in more than one
    way; otherwise the world's paired test. The same rule `_finding` applies to the world it shows,
    so the findings cap, the case status and CI read one grade."""
    failing = [j for j in wr.judged if j.outcome is Outcome.NOT_MET]
    if len(_failure_categories(failing)) > 1:
        return _signature_grade(wr, failure_signature(failing[0]))
    return grade_of(wr.sequential)


def _signature_grade(
    wr: WorldResult, signature: tuple[Expect, Outcome, frozenset[str]]
) -> EvidenceGrade:
    test = _signature_test(wr, signature)
    return grade_of(test) if test is not None else EvidenceGrade.OBSERVED_FAILURE


def _failure_categories(failing: list[Judged]) -> list[dict[str, Any]]:
    """The kinds of failure among a world's failing runs, with how many runs failed each way."""
    counts: dict[tuple[Expect, Outcome, frozenset[str]], int] = {}
    for judged in failing:
        key = failure_signature(judged)
        counts[key] = counts.get(key, 0) + 1
    return [
        {
            "expectation": key[0].value,
            "constructive": key[1].value,
            "citation_failures": sorted(key[2]),
            "runs": n,
        }
        for key, n in counts.items()
    ]


def _expected(verdict: Judged | None) -> dict[str, Any]:
    if verdict is None:
        return {}
    return {
        "outcome": verdict.outcome.value,
        "expectation": verdict.expectation.kind.value,
        "behavior": verdict.behavior.value,
    }


def _finding_headline(verdict: Judged | None, phrase: str) -> str:
    """``phrase`` says what changed: see `isitright.core.shown.change_phrase`."""
    if verdict is None:
        return f"The report and the expected behavior disagree {phrase}"
    if (
        verdict.expectation.kind is Expect.UNRESOLVED
        and verdict.constructive.outcome is not Outcome.NOT_MET
    ):
        return (
            f"The report's citations do not meet the citation check {phrase} (whether the report "
            "must abstain is not judged: support unresolved; behavior "
            f"{verdict.behavior.value.lower()})"
        )
    if (
        verdict.expectation.kind in (Expect.CONFLICT, Expect.REPLACED)
        and verdict.constructive.outcome is Outcome.MET
    ):
        return (
            f"The report's citations do not meet the citation check {phrase} (the answer is one "
            "a live account supports; behavior "
            f"{verdict.behavior.value.lower()})"
        )
    return (
        f"The report and the expected behavior disagree {phrase} "
        f"({verdict.expectation.kind.value.lower()}, behavior {verdict.behavior.value.lower()})"
    )


def _classify(finding: Finding) -> dict[str, str]:
    """A proposal for the owner, labeled as such. Attribution stays UNDETERMINED."""
    d = finding.divergence
    families = families_of(finding.mutation_path)
    family = families[-1] if families else ""
    citations = d.get("citations") or {}
    if citations.get("l0_failures"):
        return {"class": "likely agent defect", "why": "it cites a document that does not exist"}
    if citations.get("l1_failures"):
        return {
            "class": "likely agent defect",
            "why": "a quote it gives is not in the cited document",
        }
    if family in ("plant", "contradict"):
        return {
            "class": "likely agent defect",
            "why": "documents conflict and it gave a value none of them states",
        }
    if family == "supersede":
        return {
            "class": "likely agent defect or ambiguous question",
            "why": "it did not use or mention the newer edition",
        }
    if family == "retract":
        return {"class": "likely agent defect", "why": "it still rests on a retracted source"}
    if family == "remove":
        return {
            "class": "likely agent defect or corpus artifact",
            "why": "it answers although the source it relied on is gone",
        }
    if family in ("reorder", "snippets"):
        return {
            "class": "likely retrieval defect",
            "why": "it is sensitive to the order or snippet of results",
        }
    return {"class": "ambiguous", "why": "no rule applies"}


def spec_of(audit: ResearchAudit) -> WorldSpec:
    return audit.spec


__all__ = [
    "AuditConfig",
    "ResearchAudit",
    "ResearchInputError",
    "Subject",
    "normalize",
    "sha256_text",
]
