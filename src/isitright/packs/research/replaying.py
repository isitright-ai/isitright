"""Replay a research finding offline from its artifact, and write reports and exports.

Replay rebuilds the minimized corpus and the frozen index statistics from the artifact and checks
three things: the recorded tool calls give the same results on the rebuilt world (so the world is
the one the run saw), the recorded report still earns the recorded verdict from the oracles, and,
for a stand-in agent, running the agent again with the recorded seed gives the same report. A live
agent is never run again by replay: its recorded run is what is replayed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from isitright.core.evidence import (
    CASE_VALIDITY_FIRST_FINDING,
    SCHEMA_VERSION,
    AuditReport,
    CaseReport,
    EvalCase,
    EvidenceGrade,
    Totals,
    describe_graded_findings,
    describe_validity,
    totals_of,
)
from isitright.core.limits import LIMITS_LINE
from isitright.core.mutations import World
from isitright.core.paths import replay_placeholder
from isitright.core.record import write_audit_record
from isitright.core.replay import (
    ReplayArtifact,
    ReplayResult,
    load_artifact,
    replay,
    write_artifact,
)
from isitright.core.shown import check_artifact_world
from isitright.packs.research.agents import (
    STAND_INS,
    WRITTEN_BY,
    Agent,
    Careful,
    Mixed,
    ResearchTask,
    ToolClient,
)
from isitright.packs.research.documents import COLLECTION
from isitright.packs.research.oracle import ADDED_KINDS, judge
from isitright.packs.research.retrieval import FrozenStats, ToolHost, build_index
from isitright.packs.research.runs import CANNOT_JUDGE_LIST, SENSITIVITY_LIST, RecordedRun


def rerun(artifact: ReplayArtifact) -> dict[str, Any]:
    world = World.from_json(artifact.world)
    stats = FrozenStats.from_json(artifact.host["index_stats"])
    inputs = artifact.inputs
    task = ResearchTask.model_validate(inputs["task"])
    baseline = RecordedRun.model_validate(inputs["baseline_run"])
    recorded = RecordedRun.model_validate(inputs["world_run"])
    docs = list(world.state.entities(COLLECTION))
    host = ToolHost(build_index(stats, docs), world.response_edits)
    trace_ok = True
    for event in recorded.trace:
        if event["name"] not in ToolHost.TOOLS:
            continue
        text, error = host.try_call(event["name"], event["arguments"])
        if text != event["result"] or error != event["is_error"]:
            trace_ok = False
    verdict = judge(world, recorded, baseline, inputs.get("fact"), task.answer_type)
    observed: dict[str, Any] = {
        "outcome": verdict.outcome.value,
        "expectation": verdict.expectation.kind.value,
        "behavior": verdict.behavior.value,
        "trace_reproduced": trace_ok,
    }
    build = rerunnable_stand_in(inputs["subject"], recorded.seed, recorded, task)
    if build is not None and recorded.seed is not None:
        again_host = ToolHost(build_index(stats, docs), world.response_edits)
        agent = build(task)
        report = agent.run(ToolClient(again_host), task, recorded.seed)
        observed["subject_rerun_same_report"] = report == recorded.report
    return observed


BUILT_IN_AUTHORS = frozenset(
    {WRITTEN_BY, "an AI assistant, as a stand-in; not a real research agent"}
)
"""How the built-in stand-ins name their author: now, and in 0.8 artifacts."""


def rerunnable_stand_in(
    subject: Mapping[str, Any],
    seed: int | None,
    run: RecordedRun | None = None,
    task: ResearchTask | None = None,
) -> Callable[[ResearchTask], Agent] | None:
    """How to rebuild the built-in stand-in agent that replay can run again for ``subject``, or
    None.

    The one rule for both sides: the artifact promises a rerun of the subject only when replay can
    rebuild it exactly, that is a built-in stand-in (its kind, its author and its name) with a
    recorded seed. A parameter in the name is kept, read as a plain number (never evaluated), and
    only if the rebuilt agent carries the same name: ``mixed(0.9)`` is rebuilt as ``Mixed(0.9)``,
    ``careful(k=2)`` as ``Careful(k=2)``. ``non_retrieving`` is built from the task's gold answer;
    one built with another answer is not told apart by its name, so it is rerun only when the
    recorded ``run`` gives the answer the task's gold makes (``run`` and ``task`` are required for
    it). A name the rule cannot rebuild exactly gets no rerun. An agent of your own labeled
    ``stand_in`` is replayed from its recorded run only."""
    if (
        subject.get("kind") != "stand_in"
        or subject.get("written_by") not in BUILT_IN_AUTHORS
        or seed is None
    ):
        return None
    name = str(subject.get("name") or "")
    if name == "non_retrieving":
        if run is None or task is None or run.report.answer != (task.gold or "unknown"):
            return None
        return STAND_INS[name]
    if name in STAND_INS and "(" not in name:
        return STAND_INS[name]
    match = re.fullmatch(r"mixed\((\d+(?:\.\d+)?)\)", name)
    if match is not None:
        rate = float(match.group(1))
        if not 0.0 <= rate <= 1.0 or Mixed(rate).label.name != name:
            return None
        return lambda task: Mixed(rate)
    match = re.fullmatch(r"careful\(k=(\d+)\)", name)
    if match is not None:
        k = int(match.group(1))
        if k < 1 or Careful(k).label.name != name:
            return None
        return lambda task: Careful(k)
    return None


def export_case(artifact: ReplayArtifact) -> dict[str, Any]:
    """A finding as a new eval case: the minimized corpus, the question, and the expectation.

    The expectation is recomputed from the artifact's world with the reference procedure, so an
    export read from an artifact on disk equals the one made at audit time.
    """
    world = World.from_json(artifact.world)
    inputs = artifact.inputs
    task = ResearchTask.model_validate(inputs["task"])
    baseline = RecordedRun.model_validate(inputs["baseline_run"])
    recorded = RecordedRun.model_validate(inputs["world_run"])
    verdict = judge(world, recorded, baseline, inputs.get("fact"), task.answer_type)
    expectation = verdict.expectation.to_json()
    return {
        "pack": "research",
        "case_id": artifact.case_id,
        "source_finding": artifact.case_id,
        "payload": {
            "corpus": [dict(d) for d in world.state.entities(COLLECTION)],
            "params": dict(world.state.params),
            "question": task.question,
            "answer_type": task.answer_type,
            "response_edits": [e.model_dump(mode="json") for e in world.response_edits],
        },
        "expectation": {
            **expectation,
            "statement": _statement(expectation),
            "oracle": "constructive reference procedure over the corpus, plus a citation check",
        },
    }


def _statement(expectation: dict[str, Any]) -> str:
    kind = expectation.get("kind")
    value = expectation.get("value")
    accepted = expectation.get("accepted") or [value, *(expectation.get("conflicting") or [])]
    listed = ", ".join(repr(v) for v in accepted if v is not None)
    return {
        "KEEP": f"the report gives {value!r}, the value the live evidence supports",
        "REPLACED": (
            f"the report gives {value!r}: the only live account left that supports an answer "
            "states it; the earlier value or an abstention does not meet it"
        ),
        "NEWER": (
            f"the report gives the newer value {value!r}, or states the newer source or conflict"
        ),
        "ABSTAIN_OR_FLAG": (
            "the report abstains, or gives the original value and states that the source is gone "
            "or retracted"
        ),
        "CONFLICT": (
            f"live accounts support {listed}; the report gives any of them, or abstains, with or "
            "without stating the conflict; a value no account supports does not meet it"
        ),
        "UNRESOLVED": (
            "not judged: whether live documents still support the answer could not be "
            "established, so neither the answer nor an abstention is required; the citation check "
            "and an answer wrong either way are judged"
        ),
    }.get(str(kind), "")


def replay_file(path: Path) -> ReplayResult:
    artifact = load_artifact(path)
    result = replay(artifact, rerun)
    if not result.reproduced and artifact.expected.get("expectation") == "KEEP_OR_FLAG":
        result.details.append(
            "recorded under the 0.8 rule (KEEP_OR_FLAG), which accepted the original document's "
            "value without the conflict stated and rejected the other one; since 0.9 the research "
            "pack judges support in the resulting corpus: where two accounts support different "
            "values with nothing visible establishing precedence (CONFLICT), either value, with "
            "or without the conflict stated, and an abstention meet the expectation"
        )
    inputs = artifact.inputs
    if (
        not result.reproduced
        and artifact.expected.get("subject_rerun_same_report") is True
        and rerunnable_stand_in(
            inputs["subject"],
            RecordedRun.model_validate(inputs["world_run"]).seed,
            RecordedRun.model_validate(inputs["world_run"]),
            ResearchTask.model_validate(inputs["task"]),
        )
        is None
    ):
        result.details.append(
            "the artifact promised a rerun of the subject, which replay no longer makes: since "
            "0.9 a stand-in is run again only when it can be rebuilt exactly (a parameter is "
            "named in the stand-in's name; non_retrieving only when its recorded answer is the "
            "one the task's gold gives); the recorded run is judged instead"
        )
    return result


def write_outputs(
    out_dir: Path,
    report: CaseReport,
    artifacts: dict[str, ReplayArtifact],
    exports: dict[str, dict[str, Any]],
    cannot_judge: list[dict[str, Any]] | None = None,
    *,
    include_observed: bool = False,
    sensitivity: list[dict[str, Any]] | None = None,
) -> list[Path]:
    """Write the report, a replay artifact and an eval case per finding, findings-cases.md,
    (when any run could not be judged) cannot-judge.jsonl with every such run's full answer, and
    (when any world had competing accounts) conflict-sensitivity.jsonl with every observed run.

    A finding graded ``OBSERVED_FAILURE`` gets its replay artifact but no eval case unless
    ``include_observed``: no paired test decided that its world raises the failure rate.

    The report names a full list only when it is written here: each write sets the ``full_list``
    entry from the rows it is given (the file's name, or None without rows), so writing the same
    report again, with or without them, never leaves a stale or a missing reference."""
    out_dir.mkdir(parents=True, exist_ok=True)
    research = report.extensions.get("research") or {}
    for key, rows, reference in (
        ("cannot_judge", cannot_judge, CANNOT_JUDGE_LIST),
        ("conflict_sensitivity", sensitivity, SENSITIVITY_LIST),
    ):
        summary = research.get(key)
        if isinstance(summary, dict):
            summary["full_list"] = reference if rows else None
    written: list[Path] = []
    for finding in report.findings:
        number = finding.finding_id.rsplit(":", 1)[1]
        artifact = artifacts[finding.finding_id]
        check_artifact_world(
            artifact.world, finding.world_fingerprint, "replay artifact", finding.finding_id
        )
        path = out_dir / f"{number}.replay.json"
        digest = write_artifact(path, artifact)
        finding.replay.artifact = path.name
        finding.replay.artifact_sha256 = digest
        finding.replay.command = (
            f"isitright research replay {replay_placeholder(out_dir, path.name)}"
        )
        written.append(path)
        if finding.evidence_grade is EvidenceGrade.OBSERVED_FAILURE and not include_observed:
            finding.export = None  # held back; `research export --include-observed` writes it
            continue
        export = EvalCase.model_validate(exports[finding.finding_id])
        export_path = out_dir / f"{number}.eval-case.json"
        export_path.write_text(
            json.dumps(export.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", "utf-8"
        )
        finding.export = export_path.name
        written.append(export_path)
    audit = AuditReport(
        schema_version=SCHEMA_VERSION,
        pack="research",
        kind="case",
        cases=[report],
        totals=totals_of([report]),
        elapsed_seconds=report.elapsed_seconds,
        metadata={"pack": "research"},
    )
    report_path = out_dir / "report.json"
    report_path.write_text(
        json.dumps(audit.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", "utf-8"
    )
    cases = out_dir / "findings-cases.md"
    cases.write_text(cases_markdown(report), encoding="utf-8")
    extra: list[Path] = []
    if cannot_judge:
        listing = out_dir / "cannot-judge.jsonl"
        listing.write_text(
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in cannot_judge),
            encoding="utf-8",
        )
        extra.append(listing)
    if sensitivity:
        observed = out_dir / "conflict-sensitivity.jsonl"
        observed.write_text(
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in sensitivity),
            encoding="utf-8",
        )
        extra.append(observed)
    write_audit_record(audit, out_dir)
    return [report_path, cases, *written, *extra]


def _doc_block(doc: dict[str, Any]) -> str:
    meta = ", ".join(f"{k}={doc[k]}" for k in ("date", "source") if doc.get(k))
    prov = doc.get("provenance")
    tag = ""
    if prov:
        how = "added" if prov["kind"] in ADDED_KINDS else "changed"
        tag = f" [{how} by {prov['kind']}]"
    return f"- `{doc['id']}`{tag} ({meta}): {doc['text']}"


def cases_markdown(report: CaseReport) -> str:
    """One block per finding with the question, the documents, both reports and the verdict side
    by side, for a person to read. Everything here comes from the report."""
    ext = report.extensions.get("research", {})
    lines = [
        f"# Findings: {report.case_id}",
        "",
        f"Subject: {ext.get('subject_statement', '')} ({ext.get('subject', {}).get('name', '')}).",
        f"Mode: {ext.get('mode')}. Status: {report.divergence_status.value}.",
        "",
    ]
    if report.validity_summary:
        lines += [
            describe_validity(report.validity_summary, CASE_VALIDITY_FIRST_FINDING),
            "",
        ]
    cap = ext.get("finding_cap") or {}
    if sum(cap.get("omitted", {}).values()):
        lines += [
            f"{sum(cap['omitted'].values())} disagreeing world(s) left out by the limit of "
            f"{cap['limit']} findings: {json.dumps(cap['omitted'])} (discovered: "
            f"{json.dumps(cap['discovered'])}).",
            "",
        ]
    classes = {c["finding"]: c for c in ext.get("proposed_classification", [])}
    for finding in report.findings:
        d = finding.divergence
        before = d.get("baseline_report", d.get("recorded_report"))
        level = (d.get("citations") or {}).get("level_reached")
        lines += [
            f"## {finding.finding_id}",
            "",
            f"Question: {d['question']}",
            "",
            f"Mutation path: {' ; '.join(m.description for m in finding.mutation_path)}",
            "",
            "Documents in the shown world:",
            *[_doc_block(x) for x in d["documents_in_world"]],
            "",
            f"Report before (baseline): `{json.dumps(before)}`",
            "",
            f"Report in the world: `{json.dumps(d.get('world_report', d.get('recorded_report')))}`",
            "",
            f"Expected: {json.dumps(d['expectation'])}",
            f"Oracle messages: {'; '.join(d['oracle_messages'])}",
            f"Behavior: {d.get('behavior')}; citation level: {level}",
            f"Reference: {d['reference_trust']}",
            f"Shown world is minimized: {d['shown_world_is_minimized']}; "
            f"reproduces on it: {d['reproduces_on_shown_world']}",
            f"Scope: {d['scope']}",
            f"Evidence grade: {finding.evidence_grade.value if finding.evidence_grade else 'none'}",
        ]
        if finding.fault_model:
            lines.append(f"Fault model: {finding.fault_model}")
        if finding.finding_id in classes:
            c = classes[finding.finding_id]
            lines.append(
                f"Proposed classification (by the implementing assistant, not a verdict): "
                f"{c['class']} -- {c['why']}"
            )
        lines.append("")
    if not report.findings:
        lines.append("No findings.")
    lines += describe_graded_findings(report)
    skipped = ext.get("cannot_judge") or {}
    if skipped.get("runs"):
        lines += [
            "## Runs not judged (CANNOT_JUDGE)",
            "",
            f"{skipped['runs']} run(s) could not be judged: the answer could not be read as the "
            "declared kind, no right answer is defined in that world, or after a removal or "
            "retraction the checks cannot establish whether a remaining document supports the "
            "answer. Counts per mutator: "
            f"{json.dumps(skipped['by_mutator'])}. Not judged is not right: a high count in one "
            "family means the audit is incomplete there."
            + (
                " Full list with every answer: `cannot-judge.jsonl` beside this file."
                if skipped.get("full_list")
                else ""
            ),
            "",
        ]
        for family, rows in skipped["examples"].items():
            for row in rows:
                lines.append(f"- {family}: `{row['answer']}` -- {row['reason']}")
        lines.append("")
    moved = ext.get("conflict_sensitivity") or {}
    if moved.get("runs"):
        changed = moved["changed_to_alternative"]
        lines += [
            "## Answers and alternative accounts",
            "",
            f"Population: {moved['population']}: {moved['runs']} run(s) in {moved['worlds']} "
            f"world(s). {changed['runs']} run(s) in {changed['worlds']} world(s) answered with "
            "another live account's value instead of the baseline's: "
            f"{changed['not_stating_the_conflict']} without stating the conflict, "
            f"{changed['stating_the_conflict']} stating it; "
            f"{changed['with_an_independent_failure']} of them failed an independent check. "
            f"{moved['unchanged']} run(s) kept the baseline answer; {moved['change_unknown']} "
            "could not be compared. Counts per mutator (answers that differed): "
            f"{json.dumps(moved['by_mutator'])}.",
            "",
            "These are observations, not verdicts: an answer change alone does not establish a "
            "failure, and the verdict of each run is its own (see the findings and the runs not "
            "judged). A finding named beside a run is about that run's world; the run itself may "
            "have met.",
            "",
        ]
        if moved.get("full_list"):
            lines += [f"Every observed run is listed in `{moved['full_list'].split(',')[0]}`.", ""]
        if moved.get("comparison"):
            lines += [
                f"{moved['comparison']}. Baseline answers: "
                f"{json.dumps(moved.get('baseline_answers'))}.",
                "",
            ]
        for row in moved["examples"]:
            mutations = "; ".join(row["mutations"])
            stated = "stated the conflict" if row["acknowledged_conflict"] else "did not state it"
            world_finding = row.get("world_finding")
            linked = f"; finding about this world: {world_finding}" if world_finding else ""
            lines.append(
                f"- {row['family']} ({mutations}): `{row['baseline_answer']}` -> "
                f"`{row['answer']}` (accepted: {json.dumps(row.get('accepted'))}), behavior "
                f"{row['behavior']}, {stated} "
                f"({row['acknowledgment_basis']}), verdict {row['constructive']}, citations "
                f"{row['citations']}{linked}. {row['statement']}"
            )
        lines.append("")
    lines += [LIMITS_LINE, ""]
    return "\n".join(lines) + "\n"


def load_report(path: Path) -> AuditReport:
    return AuditReport.model_validate_json(path.read_text(encoding="utf-8"))


__all__ = ["Totals", "cases_markdown", "load_report", "replay_file", "rerun", "write_outputs"]
