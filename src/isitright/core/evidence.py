"""Evidence: the one report schema (0.5; 0.4 reports still load), headlines, suite ranking, export.

Disagreement, validity, execution fidelity, oracle basis, stability and attribution are separate
fields. A headline is derived from them and never says pass, fail, correct or wrong.
"""

from __future__ import annotations

import platform
import re
from collections.abc import Sequence
from enum import StrEnum
from importlib import metadata
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from isitright.__about__ import __version__
from isitright.core.sequential import Decision
from isitright.core.shown import EVIDENCE_PARTS, families_of
from isitright.core.stochastic import EvidenceGrade as EvidenceGrade
from isitright.core.stochastic import Multiplicity, Observation, Stability

SCHEMA_VERSION: Literal["0.9"] = "0.9"
_BANNED = re.compile(r"\b(pass|passed|fail|failed|failure|correct|incorrect|wrong)\b", re.I)


def provenance(
    *, seed: int, config: dict[str, Any], dependencies: dict[str, str]
) -> dict[str, Any]:
    """Describe the settings and runtime that produced an audit's evidence."""
    return {
        "seed": seed,
        "config": config,
        "isitright_version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "dependencies": dependencies,
    }


def dependency_versions(*names: str) -> dict[str, str]:
    """Return installed versions for dependencies that are available in this environment."""
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return versions


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DivergenceStatus(StrEnum):
    COUNTEREXAMPLE_FOUND = "COUNTEREXAMPLE_FOUND"
    OBSERVED_FAILURE = "OBSERVED_FAILURE"
    """Live agents only: a judged run failed on a mutated world that ran and was not found invalid
    (the validity of each world is stated apart: it may be NOT_ASSESSED), and no paired test decided
    a higher failure rate. Weaker than COUNTEREXAMPLE_FOUND, and stronger than finding nothing."""
    NOT_FOUND_WITHIN_BUDGET = "NOT_FOUND_WITHIN_BUDGET"
    INCONCLUSIVE = "INCONCLUSIVE"
    UNSUPPORTED = "UNSUPPORTED"


class AttributionStatus(StrEnum):
    UNDETERMINED = "UNDETERMINED"
    AGENT_DEFECT = "AGENT_DEFECT"
    REFERENCE_DEFECT = "REFERENCE_DEFECT"
    AMBIGUOUS_TASK = "AMBIGUOUS_TASK"
    POLICY_AMBIGUOUS = "POLICY_AMBIGUOUS"
    TOOL_CONTRACT_AMBIGUOUS = "TOOL_CONTRACT_AMBIGUOUS"
    SIMULATOR_DEFECT = "SIMULATOR_DEFECT"


class FailOn(StrEnum):
    NONE = "none"
    DOMAIN_COUNTEREXAMPLE = "domain-counterexample"
    ANY_COUNTEREXAMPLE = "any-counterexample"


class LiveFailOn(StrEnum):
    """`FailOn` for the commands that run a live agent (research): two more policies."""

    NONE = "none"
    DOMAIN_COUNTEREXAMPLE = "domain-counterexample"
    ANY_COUNTEREXAMPLE = "any-counterexample"
    RATE_INCREASE = "rate-increase"
    """Only a finding whose paired test decided a higher failure rate. A deterministic or ungraded
    counterexample is not a rate increase and does not trigger it."""
    OBSERVED_FAILURE = "observed-failure"
    """Also a failure observed on a world that ran and was not found invalid, with no rate
    decision. Rate increases and ungraded counterexamples trigger it as well."""


class ValidityRecord(Closed):
    """Tiers reached, plus INVALID, INDETERMINATE or NOT_ASSESSED. Never merged with the rest."""

    status: Literal["VALID", "INVALID", "INDETERMINATE", "NOT_ASSESSED"]
    tiers: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    unobservable: bool = False
    """Every field the mutation changed is hidden from the agent: a tool-contract finding."""
    notes: list[str] = Field(default_factory=list)
    """Why a tier was withheld (for example a JSON field edited with no rule over its content)."""


class VerificationRecord(Closed):
    """What happened when an emulated finding was re-executed on the native engine."""

    status: Literal["VERIFIED", "DIFFERENT_CATEGORY", "EMULATION_ARTIFACT", "NOT_VERIFIED"]
    """``VERIFIED``: the native engine shows the same kind of disagreement as the one found.
    ``DIFFERENT_CATEGORY``: it disagrees on the same world but in another way; the disagreement
    found is not confirmed, and both observations are kept."""
    engine: str | None = None
    note: str = ""
    found_category: str | None = None
    """The kind of the disagreement found: ``error``, ``row_count`` or ``row_values``."""
    native_category: str | None = None
    """The kind of the disagreement the native engine showed on that world, when it showed one."""


class FidelityRecord(Closed):
    found_on: str
    verified_on: str | None = None
    engine: str | None = None
    verification: VerificationRecord | None = None


class OracleRecord(Closed):
    name: str
    kind: str
    outcome: Literal["MET", "NOT_MET", "CANNOT_JUDGE"] | None = None
    description: str = ""
    limits: list[str] = Field(default_factory=list)


class MutationRecord(Closed):
    family: str
    target: str
    description: str
    hints: list[str] = Field(default_factory=list)
    atoms: list[list[Any]] = Field(default_factory=list)


class ReplayRecord(Closed):
    command: str | None = None
    artifact: str | None = None
    artifact_sha256: str | None = None


class ScreeningRecord(Closed):
    """Screening without the agent: a ranking input, never a verdict."""

    screening_class: Literal["WRONG_IF_UNCHANGED", "STALE", "RIGHT_IF_UNCHANGED", "UNSCREENABLE"]
    basis: str = ""
    rank: int | None = None


class ScreeningSummary(Closed):
    ranking: str
    """How worlds were ordered: ``screening``, ``coverage`` or ``random``."""
    baseline_trace: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    note: str = ""


class StratumRecord(Closed):
    family: str
    target: str
    role: str
    worlds_total: int
    worlds_run: int
    """Worlds attempted, those with no judged run included."""
    worlds_not_run: int
    with_findings: int
    worlds_unjudged: int = 0
    """Of the worlds attempted, those on which no run could be judged: no evidence either way."""
    stopped: bool
    stop_reason: str | None = None
    summary: str = ""
    """For example "no finding in 8 of 40 worlds: stratum rule (8 worlds without a finding)"."""


class StoppingRecord(Closed):
    stratum_patience: int | None = None
    run_patience: int | None = None
    unjudged_patience: int | None = None
    worlds_run: int = 0
    """Worlds attempted over all strata."""
    worlds_judged: int = 0
    """Of those, the worlds with at least one judged run."""
    run_stop_reason: str | None = None
    strata: list[StratumRecord] = Field(default_factory=list)


class HintUse(Closed):
    name: str
    kind: str
    provenance: str
    worlds: list[str] = Field(default_factory=list)
    """Worlds that a hint led to (the first ones; ``world_count`` has the total)."""
    world_count: int = 0


class FamilyCoverage(Closed):
    """What one mutation family contributed to a search (0.9). A world counts for the family of
    its last mutation."""

    proposals: int = Field(default=0, ge=0)
    """Worlds the family made."""
    attempted: int = Field(default=0, ge=0)
    """Of those, worlds the search visited."""
    valid: int = Field(default=0, ge=0)
    executed: int = Field(default=0, ge=0)
    errors: int = Field(default=0, ge=0)
    """Times the family raised instead of proposing worlds."""
    first_error: str | None = None


class HintOverride(Closed):
    """A shared hint a task hint of the same name replaced (0.9)."""

    name: str
    kind: str
    replaced: str
    """Provenance of the replaced hint."""
    by: str
    """Provenance of the hint that replaced it."""


class SearchRecord(Closed):
    seed: int
    attempts: int
    valid_candidates: int
    executed: int
    rejected: dict[str, int] = Field(default_factory=dict)
    families_run: list[str] = Field(default_factory=list)
    families_skipped: dict[str, str] = Field(default_factory=dict)
    """Families with no admitted world (0.9: the reason is ``not applicable``, ``no hint``, ``not
    reached`` or ``error``; older reports have free text)."""
    family_coverage: dict[str, FamilyCoverage] = Field(default_factory=dict)
    parents_dropped: int = Field(default=0, ge=0)
    """Worlds the search could have composed from at depth two but dropped (``max_parents``)."""
    hint_overrides: list[HintOverride] = Field(default_factory=list)
    budget_by_group: dict[str, dict[str, int]] = Field(default_factory=dict)
    hints_used: list[str] = Field(default_factory=list)
    depth_reached: int = 0
    notes: list[str] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)
    screening: ScreeningSummary | None = None
    stopping: StoppingRecord | None = None
    hint_use: list[HintUse] = Field(default_factory=list)


class LiveRecord(Closed):
    """What the agent itself did on a world, kept apart from the frozen program that found it.

    A frozen finding is scoped to a recorded program. A live record says the agent was run, how
    many times, and whether its own code changed: the evidence about the agent.
    """

    status: Literal["CONFIRMED", "NOT_CONFIRMED", "INCONCLUSIVE"]
    runs: int = Field(ge=0)
    baseline_runs: int = Field(ge=0)
    not_met: int = Field(ge=0)
    agent_runs_only: bool = True
    """Every run counted here was made by the agent under test, not replayed from a recording."""
    program_changed_runs: int = Field(ge=0)
    """Runs where the agent wrote code unlike its baseline code."""
    found_by_frozen_replay: bool = False
    """The frozen program already disagreed with the reference on this world (``found_on``)."""
    note: str = ""


class ValidityCounts(Closed):
    domain_validated: int = Field(default=0, ge=0)
    structural_only: int = Field(default=0, ge=0)
    other: int = Field(default=0, ge=0)
    """No tier: not assessed."""


class ValiditySummary(Closed):
    """How valid the worlds that ran and the findings were, beside the case's own validity, which
    is only what every searched world shares."""

    worlds_run: ValidityCounts = Field(default_factory=ValidityCounts)
    findings: ValidityCounts = Field(default_factory=ValidityCounts)
    findings_undeclared_fault: int = Field(default=0, ge=0)


class Finding(Closed):
    """One disagreement in one world; attribution is separate and undetermined by default."""

    finding_id: str
    world_id: str
    validity: ValidityRecord
    oracles: list[OracleRecord]
    stability: Stability | None = None
    world_diff: dict[str, Any] = Field(default_factory=dict)
    mutation_path: list[MutationRecord] = Field(default_factory=list)
    divergence: dict[str, Any] = Field(default_factory=dict)
    fidelity: FidelityRecord
    replay: ReplayRecord = Field(default_factory=ReplayRecord)
    export: str | None = None
    minimization: dict[str, Any] = Field(default_factory=dict)
    fault_model: Literal["DECLARED", "UNDECLARED"] | None = None
    """Added in 0.9: for a world with a response edit, whether the edited tool's contract declares
    that fault. ``UNDECLARED``: what the agent was told may be something the real tool never says,
    so the world is not ``DOMAIN_VALIDATED``. None: the world has no response edit."""
    evidence_grade: EvidenceGrade | None = None
    """Added in 0.9 for the findings of live stochastic agents: ``RATE_INCREASE`` (a paired
    sequential test decided a higher failure rate) or ``OBSERVED_FAILURE`` (a judged run failed on a
    world that was not found invalid, nothing more). Neither says the world was validated: that is
    the finding's own ``validity`` (``NOT_ASSESSED`` for a fixed world without a validator).
    ``None``: the finding is not a rate statement (a frozen program or report, a deterministic
    subject, SQL)."""
    observation: Observation | None = None
    """Added in 0.9: failures / judged runs on the shown world (and on the baseline runs made for
    its pairs), errors and unjudged runs beside them, with Wilson intervals."""
    mode: Literal["frozen_program", "frozen_trace", "live_agent"] | None = None
    """Added in 0.6. ``frozen_program``: a recorded program on a world. ``frozen_trace`` (0.8): a
    recorded run replayed, its report not regenerated. ``live_agent``: the agent's own runs.
    ``None``: not stated (0.4 and 0.5 reports, and packs without the distinction)."""
    live: LiveRecord | None = None
    world_fingerprint: str | None = None
    """Added in 0.9: the fingerprint (``World.fingerprint``) of the one world this finding shows.
    ``None`` in a report written before 0.9."""
    built_from: dict[str, str] = Field(default_factory=dict)
    """Added in 0.9: for each part of the finding that describes a world (``validity``,
    ``world_diff``, ``divergence``, ``counts``, ``replay``, ``export``), the fingerprint of the
    world that part was built from. Every entry equals ``world_fingerprint``: the model refuses a
    finding whose parts come from different worlds."""
    headline: str

    @field_validator("headline")
    @classmethod
    def headline_avoids_verdicts(cls, value: str) -> str:
        return _check_headline(value)

    @model_validator(mode="after")
    def one_world(self) -> Self:
        """The diff, validity, counts, reproduction, replay artifact and export are of one world."""
        shown = self.world_fingerprint
        if not shown:
            if self.built_from:
                raise ValueError("`built_from` needs the `world_fingerprint` it is compared with")
            return self
        unknown = sorted(set(self.built_from) - set(EVIDENCE_PARTS))
        if unknown:
            raise ValueError(f"`built_from` names no part of a finding: {', '.join(unknown)}")
        other = sorted(part for part, made in self.built_from.items() if made != shown)
        if other:
            raise ValueError(
                f"finding {self.finding_id}: {', '.join(other)} built from another world than "
                f"the one it shows ({shown})"
            )
        required = ["validity", "world_diff", "divergence"]
        if self.observation is not None or self.stability is not None:
            required.append("counts")
        if self.replay.artifact:
            required.append("replay")
        if self.export:
            required.append("export")
        missing = [part for part in required if part not in self.built_from]
        if missing:
            raise ValueError(
                f"finding {self.finding_id}: {', '.join(missing)} not tied to the world it shows"
            )
        for key in ("reproduces", "reproduces_on_shown_world"):
            if self.divergence.get(key) is False:
                raise ValueError(
                    f"finding {self.finding_id} does not reproduce on the world it shows "
                    f"(`{key}` is false): report the world that reproduces, or no finding"
                )
        return self

    @model_validator(mode="after")
    def undeclared_fault_has_no_domain_tier(self) -> Self:
        if self.fault_model == "UNDECLARED" and "DOMAIN_VALIDATED" in self.validity.tiers:
            raise ValueError(
                f"finding {self.finding_id}: a world with an undeclared response fault cannot be "
                "DOMAIN_VALIDATED"
            )
        return self

    @model_validator(mode="after")
    def grade_matches_its_evidence(self) -> Self:
        """A finding cannot claim a higher grade than the runs behind it support."""
        grade = self.evidence_grade
        if grade is None:
            return self  # frozen, deterministic, SQL and legacy findings carry no grade
        sequential = self.stability.sequential if self.stability else None
        claim = self.stability.rate_claim if self.stability else None
        if grade is EvidenceGrade.RATE_INCREASE:
            if sequential is None or sequential.decision is not Decision.RATE_INCREASE:
                raise ValueError("a rate increase needs a sequential decision of RATE_INCREASE")
            if claim is None:
                raise ValueError("a rate increase needs the rate claim of its sequential test")
            if self.observation is None:
                raise ValueError(
                    "a rate increase needs the observation counts of the world shown and of the "
                    "baseline runs paired with it"
                )
            if self.observation.world.judged < sequential.pairs:
                raise ValueError(
                    "a rate increase rests on pairs of runs of the world shown, which has fewer "
                    "judged runs than the test has pairs"
                )
            if (
                self.observation.baseline is None
                or self.observation.baseline.judged < sequential.pairs
            ):
                raise ValueError(
                    "a rate increase rests on pairs with fresh baseline runs: fewer judged "
                    "baseline runs are recorded than the test has pairs"
                )
            if (
                claim.test != sequential.test
                or claim.paired_runs != sequential.pairs
                or claim.discordant_world_only != sequential.discordant_world_only
                or claim.discordant_baseline_only != sequential.discordant_baseline_only
                or claim.p_value != sequential.p_value
                or claim.alpha != sequential.alpha
            ):
                raise ValueError("the rate claim and the sequential record disagree")
            return self
        if sequential is not None and sequential.decision is Decision.RATE_INCREASE:
            raise ValueError("an observed failure cannot carry a decided rate increase")
        if claim is not None:
            raise ValueError("an observed failure carries no rate claim")
        if self.observation is None or self.observation.world.failures < 1:
            raise ValueError("an observed failure needs at least one judged failure recorded")
        return self


class WorldRecord(Closed):
    id: str
    role: str
    description: str
    validity: ValidityRecord
    oracle_outcome: Literal["MET", "NOT_MET", "CANNOT_JUDGE"] | None = None
    role_basis: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    mutation_path: list[MutationRecord] = Field(default_factory=list)
    screening: ScreeningRecord | None = None
    run_status: Literal["RUN", "NOT_RUN"] = "RUN"
    not_run_reason: str | None = None
    """A world that was not run is reported as not run, never as passing."""


class ControlsRecord(Closed):
    status: Literal["DISCRIMINATING", "NOT_DISCRIMINATING", "NOT_APPLICABLE"]
    detail: str


class CaseReport(Closed):
    case_id: str
    pack: str
    task: str | None = None
    subject_kind: Literal["ARTIFACT", "FROZEN_ARTIFACT", "AGENT"]
    divergence_status: DivergenceStatus
    validity: ValidityRecord
    validity_summary: ValiditySummary | None = None
    """Added in 0.9 by the packs that search many worlds (agents, research)."""
    execution_fidelity: FidelityRecord
    oracles: list[OracleRecord]
    stability: Stability | None = None
    attribution_status: AttributionStatus = AttributionStatus.UNDETERMINED
    search: SearchRecord
    findings: list[Finding] = Field(default_factory=list)
    worlds: list[WorldRecord] = Field(default_factory=list)
    controls: ControlsRecord | None = None
    multiplicity: Multiplicity | None = None
    """Added in 0.9, live agents: how many worlds were tested and what that means for the claims."""
    comparison_policy: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, Any] = Field(default_factory=dict)
    original_state: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    checked_rules: list[str] = Field(default_factory=list)
    unused_rules: list[str] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)
    headline: str
    elapsed_seconds: float = Field(ge=0)
    extensions: dict[str, Any] = Field(default_factory=dict)
    """Pack-specific fields (SQL results, MCP run records). Not part of the common contract."""

    @field_validator("headline")
    @classmethod
    def headline_avoids_verdicts(cls, value: str) -> str:
        return _check_headline(value)

    @model_validator(mode="after")
    def status_matches_findings(self) -> Self:
        strong = [
            f for f in self.findings if f.evidence_grade is not EvidenceGrade.OBSERVED_FAILURE
        ]
        if (self.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND) != bool(strong):
            raise ValueError("counterexample status and findings must agree")
        if (self.divergence_status is DivergenceStatus.OBSERVED_FAILURE) != (
            bool(self.findings) and not strong
        ):
            raise ValueError("observed-failure status holds exactly when every finding is one")
        if self.divergence_status is DivergenceStatus.UNSUPPORTED and self.search.executed:
            raise ValueError("an unsupported case has no executed worlds")
        engine = (self.execution_fidelity.engine or "").split(" ")[0]
        if engine == "duckdb" and self.execution_fidelity.found_on != "EMULATED":
            raise ValueError("DuckDB results must be labeled EMULATED")
        if engine in {"postgres", "sqlite"} and self.execution_fidelity.found_on == "EMULATED":
            raise ValueError(f"{engine} results are native, not EMULATED")
        return self


class Totals(Closed):
    cases: int = Field(ge=0)
    by_divergence_status: dict[str, int] = Field(default_factory=dict)
    by_validity: dict[str, int] = Field(default_factory=dict)
    by_family: dict[str, int] = Field(default_factory=dict)
    """Findings per mutation family that has a surviving effect in the world shown (0.9). A finding
    counts once for each distinct family it still shows, and a finding with no surviving family
    counts for none, so the values can add up to more or to fewer than the number of findings.
    Before 0.9 only the last mutation's family was counted."""


class AuditReport(Closed):
    """The report of one audit: a single check, a suite, or an agent scenario."""

    schema_version: Literal["0.4", "0.5", "0.6", "0.8", "0.9"] = SCHEMA_VERSION
    """0.4 and 0.5 reports stay readable: every field added since is optional."""
    pack: str
    kind: Literal["case", "suite", "scenario"]
    cases: list[CaseReport]
    totals: Totals
    elapsed_seconds: float = Field(ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def findings_name_their_world(self) -> Self:
        """From schema 0.9 every finding names the one world it shows. A finding without a
        fingerprint is refused in a 0.9 report; reports written as 0.8 or earlier hold none and
        load as they always did."""
        if self.schema_version != "0.9":
            return self
        for case in self.cases:
            for finding in case.findings:
                if not finding.world_fingerprint:
                    raise ValueError(
                        f"finding {finding.finding_id}: a 0.9 report needs the "
                        "`world_fingerprint` of the world each finding shows"
                    )
        return self

    def ranked(self) -> list[CaseReport]:
        return rank_cases(self.cases)


def safe_detail(text: object) -> str:
    """Error text for a headline, or a pointer to the errors list if it uses verdict words."""
    value = " ".join(str(text).split())
    return "see the errors list" if _BANNED.search(value) else value


def safe_name(name: object, what: str) -> str:
    """A name the user chose (a world id, an invariant name) for a headline.

    A name that uses a verdict word would make the report model refuse the headline. It is replaced
    by a pointer, and the report keeps the name in full where it is data (``world_id``, the
    violations list).
    """
    value = " ".join(str(name).split())
    return f"({what} in the report)" if _BANNED.search(value) else value


def _check_headline(value: str) -> str:
    if _BANNED.search(value):
        raise ValueError("a headline never says pass, fail, correct or wrong")
    return value


def _count_validity(records: list[ValidityRecord]) -> ValidityCounts:
    domain = sum("DOMAIN_VALIDATED" in r.tiers for r in records)
    structural = sum("STRUCTURAL" in r.tiers and "DOMAIN_VALIDATED" not in r.tiers for r in records)
    return ValidityCounts(
        domain_validated=domain,
        structural_only=structural,
        other=len(records) - domain - structural,
    )


def summarize_validity(worlds: list[ValidityRecord], findings: list[Finding]) -> ValiditySummary:
    return ValiditySummary(
        worlds_run=_count_validity(worlds),
        findings=_count_validity([f.validity for f in findings]),
        findings_undeclared_fault=sum(f.fault_model == "UNDECLARED" for f in findings),
    )


CASE_VALIDITY_ALL_WORLDS = "is what every searched world shares, not the strongest evidence found"
CASE_VALIDITY_FIRST_FINDING = (
    "is that of its first finding, the strongest by the findings' priority, or the corpus's when "
    "there is none"
)


def describe_validity(summary: ValiditySummary, case_validity: str) -> str:
    """``case_validity`` says what the case's own validity is in the pack: a constant above."""

    def text(c: ValidityCounts) -> str:
        return (
            f"{c.domain_validated} domain-validated, {c.structural_only} structural only, "
            f"{c.other} with no tier"
        )

    return (
        f"Worlds run: {text(summary.worlds_run)}. Findings: {text(summary.findings)}; "
        f"{summary.findings_undeclared_fault} under an undeclared response fault. The case's own "
        f"validity {case_validity}."
    )


def _strong(case: CaseReport) -> list[Finding]:
    """The findings that make a case a counterexample: not merely observed failures."""
    return [f for f in case.findings if f.evidence_grade is not EvidenceGrade.OBSERVED_FAILURE]


def evidence_strength(case: CaseReport) -> int:
    """0 is strongest, judged by the strongest finding of a counterexample case, not by what all
    its worlds share. Domain-validated counterexamples, structurally validated ones, other
    counterexamples (an unassessed validity included), observed failures, inconclusive and
    unsupported cases, then cases where nothing was found. Equal strengths keep their order."""
    status = case.divergence_status
    if status is DivergenceStatus.COUNTEREXAMPLE_FOUND:
        tiers = {tier for finding in _strong(case) for tier in finding.validity.tiers}
        if "DOMAIN_VALIDATED" in tiers:
            return 0
        if "STRUCTURAL" in tiers:
            return 1
        return 2
    if status is DivergenceStatus.OBSERVED_FAILURE:
        return 3
    if status in {DivergenceStatus.INCONCLUSIVE, DivergenceStatus.UNSUPPORTED}:
        return 4
    return 5


def rank_cases(cases: list[CaseReport]) -> list[CaseReport]:
    return sorted(cases, key=evidence_strength)


def totals_of(cases: list[CaseReport]) -> Totals:
    by_status: dict[str, int] = {}
    by_validity: dict[str, int] = {}
    by_family: dict[str, int] = {}
    for case in cases:
        by_status[case.divergence_status.value] = by_status.get(case.divergence_status.value, 0) + 1
        label: str = (
            "DOMAIN_VALIDATED"
            if "DOMAIN_VALIDATED" in case.validity.tiers
            else case.validity.status
        )
        if "DOMAIN_VALIDATED" not in case.validity.tiers and "STRUCTURAL" in case.validity.tiers:
            label = "STRUCTURAL"
        by_validity[label] = by_validity.get(label, 0) + 1
        for finding in case.findings:
            for family in families_of(finding.mutation_path):  # each family once per finding
                by_family[family] = by_family.get(family, 0) + 1
    return Totals(
        cases=len(cases),
        by_divergence_status=dict(sorted(by_status.items())),
        by_validity=dict(sorted(by_validity.items())),
        by_family=dict(sorted(by_family.items())),
    )


EXIT_POLICY_TRIGGERED = 3
EXIT_UNAUDITED = 4
"""A check or suite that audited no case: every case is UNSUPPORTED or INCONCLUSIVE, or there is
none. A green job would otherwise mean only that nothing was tried."""

UNAUDITED_STATUSES = frozenset({DivergenceStatus.UNSUPPORTED, DivergenceStatus.INCONCLUSIVE})


def nothing_audited(cases: Sequence[CaseReport]) -> bool:
    """True when no case reached a verdict about the artifact: a case that found something, found
    nothing within its budget, or saw an observed failure was audited."""
    return all(case.divergence_status in UNAUDITED_STATUSES for case in cases)


def unaudited_message(cases: Sequence[CaseReport]) -> str:
    counts = {
        status: sum(case.divergence_status is status for case in cases)
        for status in UNAUDITED_STATUSES
    }
    what = (
        f"{counts[DivergenceStatus.UNSUPPORTED]} unsupported and "
        f"{counts[DivergenceStatus.INCONCLUSIVE]} inconclusive"
        if cases
        else "no cases"
    )
    return (
        f"no case was audited ({what}), so this run says nothing about the artifact. "
        f"Exiting {EXIT_UNAUDITED}; pass --allow-unaudited to accept it."
    )


def ci_exit_code(
    cases: Sequence[CaseReport],
    policy: FailOn | LiveFailOn,
    *,
    allow_unaudited: bool = False,
    include_emulated: bool = False,
) -> int:
    """The exit code of a check or suite: 4 when no case was audited (unless ``allow_unaudited``),
    3 when the policy is triggered by any case, else 0. Input and internal errors are decided
    before this (2 and 1)."""
    if not allow_unaudited and nothing_audited(cases):
        return EXIT_UNAUDITED
    if any(policy_triggered(case, policy, include_emulated=include_emulated) for case in cases):
        return EXIT_POLICY_TRIGGERED
    return 0


def emulated_exclusion_notice(
    cases: Sequence[CaseReport], policy: FailOn | LiveFailOn, include_emulated: bool
) -> str | None:
    """Tell the reader that the policy held back findings that were emulated and not verified
    natively, and that ``--fail-on-emulated`` opts in. None when nothing was held back."""
    if include_emulated:
        return None
    held = sum(
        not policy_triggered(case, policy) and policy_triggered(case, policy, include_emulated=True)
        for case in cases
    )
    if not held:
        return None
    return (
        f"NOTE: --fail-on {policy.value} did not count {held} emulated counterexample "
        f"finding(s) that no native engine verified. Pass --fail-on-emulated to count them."
    )


ALLOW_UNAUDITED_HELP = (
    "Exit with the policy's code even when no case was audited. By default a run in which every "
    f"case is unsupported or inconclusive, or there is none, exits {EXIT_UNAUDITED}."
)
FAIL_ON_EMULATED_HELP = (
    "Let --fail-on count an emulated counterexample that no native engine verified. By default "
    "such a finding never fails CI, and a note says how many were held back."
)


def ci_outcome(
    cases: Sequence[CaseReport],
    policy: FailOn | LiveFailOn,
    *,
    allow_unaudited: bool = False,
    include_emulated: bool = False,
) -> tuple[int, list[str]]:
    """The exit code of ``ci_exit_code`` and the lines to print to standard error with it."""
    notes: list[str] = []
    if notice := emulated_exclusion_notice(cases, policy, include_emulated):
        notes.append(notice)
    code = ci_exit_code(
        cases, policy, allow_unaudited=allow_unaudited, include_emulated=include_emulated
    )
    if code == EXIT_UNAUDITED:
        notes.append(unaudited_message(cases))
    return code, notes


def policy_triggered(
    case: CaseReport, policy: FailOn | LiveFailOn, *, include_emulated: bool = False
) -> bool:
    """CI policy. An emulated, natively unverified finding never fails CI by default; with
    ``include_emulated`` (``--fail-on-emulated``) it counts like a native one.

    Findings come in three kinds: a supported rate increase (``evidence_grade`` RATE_INCREASE), an
    observed failure (OBSERVED_FAILURE), and a counterexample with no grade (a frozen program or
    report, a deterministic subject, SQL), which is not a rate statement and is never one here.

    * ``none``: never.
    * ``rate-increase``: only a finding graded RATE_INCREASE.
    * ``any-counterexample``: a rate increase or an ungraded counterexample.
    * ``observed-failure``: also an observed failure.
    * ``domain-counterexample``: a counterexample whose own world is domain-validated, whatever
      the other worlds of the case were.
    """
    name = policy.value
    if name == "none":
        return False
    grades = [f.evidence_grade for f in case.findings]
    observed = any(g is EvidenceGrade.OBSERVED_FAILURE for g in grades)
    if case.divergence_status is DivergenceStatus.OBSERVED_FAILURE:
        return name == "observed-failure" and observed
    if case.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND:
        return False
    emulated = (
        case.execution_fidelity.found_on == "EMULATED" and not case.execution_fidelity.verified_on
    )
    if emulated and not include_emulated:
        return False
    if name == "rate-increase":
        return any(g is EvidenceGrade.RATE_INCREASE for g in grades)
    if name in {"any-counterexample", "observed-failure"}:
        return True  # a counterexample case holds a rate increase or an ungraded counterexample
    return any("DOMAIN_VALIDATED" in f.validity.tiers for f in _strong(case))


def domain_gate_warning(cases: Sequence[CaseReport], policy: FailOn | LiveFailOn) -> str | None:
    """What to tell someone who gates on ``domain-counterexample`` when that gate has nothing to
    act on: counterexamples were found and none is domain-validated, or no assessed world is. A
    passing run would otherwise look the same as a run with nothing to find. The policy and the
    exit code are not changed. None when the warning does not apply."""
    if policy.value != "domain-counterexample":
        return None
    found = [
        f
        for case in cases
        if case.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
        for f in _strong(case)
    ]
    domain = "DOMAIN_VALIDATED"
    if any(domain in f.validity.tiers for f in found):
        return None
    if found:
        what = f"ignored {len(found)} counterexample finding(s), because none is DOMAIN_VALIDATED"
    elif any(
        domain in case.validity.tiers
        or (case.validity_summary and case.validity_summary.worlds_run.domain_validated)
        for case in cases
    ):
        return None
    else:
        what = "cannot fail this run, because no assessed world is DOMAIN_VALIDATED"
    return (
        f"WARNING: --fail-on domain-counterexample {what}. A world is DOMAIN_VALIDATED only when "
        "a declared domain rule covers what it changes. To fail on any counterexample, use "
        "--fail-on any-counterexample."
    )


def headline_for(case_status: DivergenceStatus, summary: str) -> str:
    """Prefix a pack's evidence summary with the status; the summary must avoid verdict words."""
    label = (
        "Observed disagreement"
        if case_status is DivergenceStatus.OBSERVED_FAILURE
        else case_status.value.replace("_", " ").capitalize()
    )
    return _check_headline(f"{label}: {summary}")


class EvalCase(Closed):
    """A counterexample exported as a new eval case in the pack's format."""

    pack: str
    case_id: str
    source_finding: str
    payload: dict[str, Any]
    expectation: dict[str, Any]


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _rate_text(rate: Any) -> str:
    """``3 of 5 judged runs (60%, 95% Wilson interval 23% to 88%), 1 errored, 0 not judged``."""
    text = f"{rate.failures} of {rate.judged} judged runs"
    if rate.judged:
        text += (
            f" ({_percent(rate.rate)}, 95% Wilson interval "
            f"{_percent(rate.interval_low)} to {_percent(rate.interval_high)})"
        )
    return f"{text}; {rate.errors} errored, {rate.unjudged} not judged"


def _validity_text(validity: ValidityRecord) -> str:
    """What was established about the world: tiers reached, or that nothing was assessed."""
    if validity.status == "NOT_ASSESSED":
        return (
            "NOT_ASSESSED (no validation was run on this world; it ran because nothing marked "
            "it invalid, and no validity tier is claimed)"
        )
    if validity.status == "VALID":
        return f"VALID ({', '.join(validity.tiers) or 'no tier reached'})"
    return validity.status


def describe_graded_findings(case: CaseReport) -> list[str]:
    """Markdown lines for the findings of a live-agent case, one section per grade.

    Observed failures are shown whenever they exist, with counts, whatever the paired test said. A
    rate increase is shown apart and is the only grade that supports a claim about the failure
    rate. Findings without a grade (frozen programs, SQL, deterministic subjects) are not listed.
    """
    by_grade = {
        grade: [
            f for f in case.findings if f.evidence_grade is grade and f.fault_model != "UNDECLARED"
        ]
        for grade in EvidenceGrade
    }
    undeclared = [f for f in case.findings if f.fault_model == "UNDECLARED"]
    lines: list[str] = []

    def entry(finding: Finding) -> str:
        text = f"- {finding.world_id}"
        if finding.observation is not None:
            text += f": {_rate_text(finding.observation.world)}"
            baseline = finding.observation.baseline
            if baseline is not None:
                text += f". Baseline runs made for its pairs: {_rate_text(baseline)}"
        if finding.mutation_path:
            text += ". World change: " + "; ".join(m.description for m in finding.mutation_path)
        sequential = finding.stability.sequential if finding.stability else None
        if sequential is not None:
            text += f". Paired test: {sequential.decision.value} after {sequential.pairs} pairs"
        text += f". World validity: {_validity_text(finding.validity)}"
        if finding.replay.command:
            text += f". Replay: `{finding.replay.command}`"
        return text + "."

    if undeclared:
        lines += ["", "## Findings under an undeclared response fault", ""]
        lines.append(
            "In these worlds a tool replied in a way its contract does not declare (fault_model "
            "UNDECLARED). They show how the agent reacts to that reply, not that the real service "
            "can send it, and none is DOMAIN_VALIDATED."
        )
        for finding in undeclared:
            grade = finding.evidence_grade.value if finding.evidence_grade else "ungraded"
            lines.append(f"{entry(finding)} Fault model: UNDECLARED. Grade: {grade}.")
    if by_grade[EvidenceGrade.RATE_INCREASE]:
        lines += ["", "## Rate increases", ""]
        lines.append(
            "A paired sequential test decided that the world fails more often than the baseline. "
            "This is the only grade that supports a claim about the failure rate. The claim is "
            "about the world as run: whether the world satisfies structural or domain "
            "requirements is the separate validity stated for each world."
        )
        lines += [entry(f) for f in by_grade[EvidenceGrade.RATE_INCREASE]]
    if by_grade[EvidenceGrade.OBSERVED_FAILURE]:
        lines += ["", "## Observed failures", ""]
        lines.append(
            "A judged run failed on a mutated world that ran and was not found invalid. This is "
            "actionable evidence: the world and a replay are below. Each entry states how far the "
            "world was validated (a world marked NOT_ASSESSED was not). It is not a statement "
            "that the mutation raises the agent's failure probability, because no paired test "
            "decided that. Intervals are descriptive."
        )
        lines += [entry(f) for f in by_grade[EvidenceGrade.OBSERVED_FAILURE]]
    if case.multiplicity is not None:
        m = case.multiplicity
        lines += [
            "",
            "## Worlds tested",
            "",
            f"{m.worlds_tested} worlds had a judged run: {m.worlds_with_observed_failure} with an "
            f"observed failure, {m.worlds_with_rate_increase} with a rate increase decided. "
            f"{m.note}",
        ]
        if m.expected_worlds_with_observed_failure_under_no_effect is not None:
            lines.append(
                f"If every world failed at the baseline's observed rate, about "
                f"{m.expected_worlds_with_observed_failure_under_no_effect:.1f} worlds would show "
                "an observed failure by chance."
            )
    return lines
