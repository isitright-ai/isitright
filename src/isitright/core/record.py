"""An audit record: what an audit found, in numbers, without the audit.

A report holds the cases themselves: queries, schemas, data, questions, case ids, error messages.
A record holds counts only, so it can sit in the repository of an eval set ("this suite was audited
with isitright; no counterexample was found in 91% of its cases") without publishing the set or
giving anyone what they need to repeat the audit.

What makes that safe is the shape of the model, not a list of things to remove. Every field is a
number, a member of a fixed set of words, a version, a date, or a digest; the settings of a
comparison are a closed model with a fixed set of values each. No field can hold text from a report,
the model refuses any other field, and the published JSON schema says the same. ``publish_record``
validates a record against this model and regenerates its page, so a file that merely has the right
name is never copied. What the record leaves out is listed in ``NOT_RECORDED``.

Checking. The record carries a keyed digest (HMAC-SHA-256) of the audited cases. The key is a salt
that is written next to the full report and never into the record. Whoever holds the report and the
salt can run ``isitright record verify`` and learn that the record was made from that report with
that secret key (the salt); nobody else can confirm a guess of the eval set, even from a public
benchmark, because without the salt the digest cannot be recomputed. A record is not signed, and it
does not prove that the audit was run honestly.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from isitright.__about__ import __version__
from isitright.core.evidence import AuditReport, CaseReport, Closed, DivergenceStatus

RECORD_VERSION: Literal["1"] = "1"
RECORD_JSON = "audit-record.json"
RECORD_MARKDOWN = "audit-record.md"
RECORD_SALT = "audit-record.salt"

NOT_RECORDED = (
    "case ids",
    "questions",
    "queries, programs and agent code",
    "table and column names",
    "data and worlds",
    "explicit per-case outcomes",
    "findings, headlines and error messages",
    "the random seed",
    "paths and the names of databases and files",
)
NOTE = (
    "This record holds counts only. It does not contain the cases, and it cannot be used to repeat "
    "the audit."
)
INFERENCE = (
    "The record contains no explicit per-case outcomes. However, aggregate counts may reveal "
    "individual outcomes when combined with other information about the suite: with one case, or "
    "when every case has the same outcome, they do."
)
COMMITMENT_OVER = "case id, task and inputs of every audited case, sorted by case id"

# a release, with an optional pre-release, post-release and development part (PEP 440)
_VERSION = r"^[0-9]+\.[0-9]+\.[0-9]+((a|b|rc)[0-9]+)?(\.post[0-9]+)?(\.dev[0-9]+)?$"


class Pack(StrEnum):
    """The packs a record names. Any other report is recorded as ``other``."""

    SQL = "sql"
    MCP = "mcp"
    DATA = "data"
    RESEARCH = "research"
    OTHER = "other"


class ComparisonSettings(Closed):
    """The settings of a comparison that a reader needs, each with its fixed set of values. The
    policy of a case holds more (sort keys, column names, the collation of a table): none of that
    is taken. A setting left out is unknown: not disabled, and not at its default."""

    model_config = ConfigDict(extra="forbid", strict=True)

    columns: Literal["positional", "by_name", "names_and_positions", "contained"] | None = None
    ordering: Literal["auto", "ordered", "unordered"] | None = None
    float_mode: Literal["exact", "isclose"] | None = None
    float_relative_tolerance: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    float_absolute_tolerance: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    numeric_policy: Literal["strict", "by_value"] | None = None
    column_vectors: bool | None = None
    null_as_zero: bool | None = None
    nan_as_zero: bool | None = None
    booleans_as_numbers: bool | None = None
    rows_as_set: bool | None = None
    vector_tolerance: Literal["absolute", "isclose"] | None = None
    vector_sort: Literal["numeric", "text"] | None = None
    empty_results_ignore_columns: bool | None = None

    def listed(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class Outcomes(Closed):
    no_counterexample_found: int = Field(ge=0)
    counterexample_found: int = Field(ge=0)
    observed_failure: int = Field(ge=0)
    no_verdict: int = Field(ge=0)
    not_supported: int = Field(ge=0)

    def total(self) -> int:
        return (
            self.no_counterexample_found
            + self.counterexample_found
            + self.observed_failure
            + self.no_verdict
            + self.not_supported
        )


_OUTCOME_OF = {
    DivergenceStatus.NOT_FOUND_WITHIN_BUDGET: "no_counterexample_found",
    DivergenceStatus.COUNTEREXAMPLE_FOUND: "counterexample_found",
    DivergenceStatus.OBSERVED_FAILURE: "observed_failure",
    DivergenceStatus.INCONCLUSIVE: "no_verdict",
    DivergenceStatus.UNSUPPORTED: "not_supported",
}


class Attempts(Closed):
    """How many attempts the search made on a case: the fewest and the most. This is what was
    done, not the budget that was configured."""

    minimum: int = Field(ge=0)
    maximum: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.minimum > self.maximum:
            raise ValueError("the fewest attempts exceed the most")
        return self


class Commitment(Closed):
    method: Literal["HMAC-SHA-256"] = "HMAC-SHA-256"
    over: Annotated[str, Field(json_schema_extra={"const": COMMITMENT_OVER})] = COMMITMENT_OVER
    value: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("over")
    @classmethod
    def _fixed(cls, value: str) -> str:
        if value != COMMITMENT_OVER:
            raise ValueError("the commitment says what it is over, in fixed words")
        return value


class AuditRecord(Closed):
    record_version: Literal["1"] = RECORD_VERSION
    isitright_version: str = Field(pattern=_VERSION)
    report_schema_version: Literal["0.4", "0.5", "0.6", "0.8", "0.9"]
    created: date
    """The day, not the time of day."""
    pack: Pack
    kind: Literal["case", "suite", "scenario"]
    cases_audited: int = Field(ge=0)
    outcomes: Outcomes
    share_without_counterexample_percent: float | None = Field(default=None, ge=0, le=100)
    """Cases with no counterexample found, as a percentage of the cases audited, to one decimal.
    Not a share of cases that are correct: see ``Outcomes``."""
    attempts_per_case: Attempts | None = None
    engine: Literal["sqlite", "postgres", "duckdb"] | None = None
    """DuckDB runs other databases as a labeled emulation: its findings are emulated evidence."""
    comparison: ComparisonSettings = Field(default_factory=ComparisonSettings)
    """The settings every case states and agrees on. Not all settings."""
    commitment: Commitment
    note: Annotated[str, Field(json_schema_extra={"const": NOTE})] = NOTE

    @field_validator("note")
    @classmethod
    def _fixed_note(cls, value: str) -> str:
        if value != NOTE:
            raise ValueError("the note is fixed text")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.outcomes.total() != self.cases_audited:
            raise ValueError("the outcomes do not add up to the cases audited")
        expected = (
            round(100 * self.outcomes.no_counterexample_found / self.cases_audited, 1)
            if self.cases_audited
            else None
        )
        if self.share_without_counterexample_percent != expected:
            raise ValueError("the percentage does not agree with the counts")
        if self.cases_audited == 0 and self.attempts_per_case is not None:
            raise ValueError("an audit of no cases has no attempts")
        return self


def commitment_value(report: AuditReport, salt: bytes) -> str:
    """The keyed digest of the audited cases (see the module docstring)."""
    cases = []
    for case in report.cases:
        data = case.model_dump(mode="json")
        cases.append({"case_id": data["case_id"], "task": data["task"], "inputs": data["inputs"]})
    cases.sort(key=lambda c: (c["case_id"], json.dumps(c, sort_keys=True)))
    message = json.dumps(cases, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac.new(salt, message.encode("ascii"), hashlib.sha256).hexdigest()


def _agreed_comparison(cases: list[CaseReport]) -> ComparisonSettings:
    """The comparison settings that every case states, agrees on and states in a permitted value.
    A value that is not one of the permitted ones (any other text, a wrong type) is left out."""
    agreed: dict[str, Any] = {}
    if not cases:
        return ComparisonSettings()
    for key in ComparisonSettings.model_fields:
        values = [c.comparison_policy.get(key) for c in cases]
        try:
            # every case's value must be a permitted one before the cases are compared: Python
            # considers True equal to 1, so equality alone would let a wrong type through
            checked = [getattr(ComparisonSettings.model_validate({key: v}), key) for v in values]
        except ValidationError:
            continue
        if checked[0] is None or any(v != checked[0] for v in checked):
            continue
        agreed[key] = checked[0]
    return ComparisonSettings.model_validate(agreed)


def build_record(
    report: AuditReport, salt: bytes, *, created: date | None = None, version: str | None = None
) -> AuditRecord:
    counts = dict.fromkeys(_OUTCOME_OF.values(), 0)
    for case in report.cases:
        counts[_OUTCOME_OF[case.divergence_status]] += 1
    outcomes = Outcomes(**counts)
    total = len(report.cases)
    attempts = [case.search.attempts for case in report.cases]
    engine = report.metadata.get("engine")
    known = {pack.value for pack in Pack}
    return AuditRecord(
        isitright_version=version or __version__,
        report_schema_version=report.schema_version,
        created=created or datetime.now(UTC).date(),
        pack=Pack(report.pack) if report.pack in known else Pack.OTHER,
        kind=report.kind,
        cases_audited=total,
        outcomes=outcomes,
        share_without_counterexample_percent=(
            round(100 * outcomes.no_counterexample_found / total, 1) if total else None
        ),
        attempts_per_case=(
            Attempts(minimum=min(attempts), maximum=max(attempts)) if attempts else None
        ),
        engine=engine if engine in ("sqlite", "postgres", "duckdb") else None,
        comparison=_agreed_comparison(report.cases),
        commitment=Commitment(value=commitment_value(report, salt)),
    )


def record_json(record: AuditRecord) -> str:
    data = record.model_dump(mode="json", exclude_none=True)
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


def render_markdown(record: AuditRecord) -> str:
    """The record as a page a reader can follow without knowing the project. Every word that is not
    a number or a version is fixed text."""
    o = record.outcomes
    total = record.cases_audited
    lines = [
        "# isitright audit record",
        "",
        f"On {record.created.isoformat()}, isitright {record.isitright_version} audited {total} "
        f"case{'' if total == 1 else 's'} of an eval set ({record.pack.value}, {record.kind}). "
        "The cases are not published.",
        "",
    ]
    if record.share_without_counterexample_percent is not None:
        lines += [
            "**No counterexample was found in "
            f"{record.share_without_counterexample_percent:.1f}% of the cases "
            f"({o.no_counterexample_found} of {total}).** That is not proof that those cases are "
            "correct: the search is bounded.",
            "",
        ]
    lines += [
        "| Outcome | Cases | What it means |",
        "| --- | --- | --- |",
        f"| No counterexample found | {o.no_counterexample_found} | isitright searched and "
        "found no situation in which the case breaks. The search is bounded, so this is not "
        "proof. |",
        f"| Counterexample found | {o.counterexample_found} | isitright built a situation (a "
        "database state, or an environment for an agent) in which the case breaks. |",
        f"| Observed failure | {o.observed_failure} | A run of an agent failed in a changed "
        "environment, but no counterexample was established. |",
        f"| No verdict | {o.no_verdict} | isitright could not settle the case, for example because "
        "the query is ambiguous, a run timed out, or the case depends on something isitright "
        "could not pin down. |",
        f"| Not supported | {o.not_supported} | The case uses something isitright cannot run "
        "yet. |",
        "",
    ]
    if record.attempts_per_case is not None:
        a = record.attempts_per_case
        lines += [
            f"Attempts made per case: {a.minimum} to {a.maximum}. This is what the search did, "
            "not necessarily the budget that was configured.",
            "",
        ]
    if record.engine == "duckdb":
        lines += [
            "Engine: duckdb. DuckDB runs other databases as an emulation, so counterexamples "
            "found there are emulated evidence, not confirmed on the real engine.",
            "",
        ]
    elif record.engine is not None:
        lines += [f"Engine: {record.engine}.", ""]
    settings = record.comparison.listed()
    if settings:
        listed = ", ".join(
            f"{key} = {str(value).lower() if isinstance(value, bool) else value}"
            for key, value in sorted(settings.items())
        )
        lines += [
            "Shared comparison settings only (a setting is listed when every case states it with "
            "the same value; a setting that is not listed is unknown, not disabled and not at "
            f"its default): {listed}.",
            "",
        ]
    lines += [
        "## What this record is",
        "",
        NOTE + " Not recorded: " + "; ".join(NOT_RECORDED) + ".",
        "",
        INFERENCE,
        "",
        "The record carries a keyed digest of the audited cases "
        f"(`{record.commitment.method}`, over the {COMMITMENT_OVER}):",
        "",
        f"`{record.commitment.value}`",
        "",
        "The key is a secret kept by the owner of the eval set. With the full report and the key, "
        "`isitright record verify` confirms that this record was made from that report with that "
        "secret key (the salt). Without the key, nobody can confirm a guess of the eval set. The "
        "record is not signed, and it gives the day it was made, not the time.",
        "",
    ]
    return "\n".join(lines)


def _write_private(path: Path, data: bytes) -> None:
    """Write the file readable by its owner only, and make it so before the secret is written: a
    file that existed keeps its old mode when it is opened, so the mode is set on the open file and
    only then is the file emptied and written. Windows does not apply the mode."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        else:
            with contextlib.suppress(OSError):
                os.chmod(path, 0o600)
        os.ftruncate(descriptor, 0)
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(data)
    finally:
        os.close(descriptor)


def write_audit_record(
    report: AuditReport, directory: Path, *, created: date | None = None
) -> list[Path]:
    """Write ``audit-record.json`` and ``audit-record.md`` (publishable) and ``audit-record.salt``
    (private) beside the full report. A new salt each time."""
    directory.mkdir(parents=True, exist_ok=True)
    # as read back from the report file, which is what ``verify`` will compare with
    normalized = AuditReport.model_validate(report.model_dump(mode="json"))
    salt = secrets.token_bytes(32)
    record = build_record(normalized, salt, created=created)
    paths = [directory / RECORD_JSON, directory / RECORD_MARKDOWN, directory / RECORD_SALT]
    paths[0].write_text(record_json(record), encoding="utf-8")
    paths[1].write_text(render_markdown(record), encoding="utf-8")
    _write_private(paths[2], (salt.hex() + "\n").encode("ascii"))
    return paths


def record_line(directory: Path, report: str = "report.json") -> str:
    """The line a command prints so that nobody has to know the record exists. ``report`` is the
    full JSON report beside it: without that file the record cannot be verified later."""
    line = (
        f"Audit record: {directory / RECORD_MARKDOWN} (counts only; keep {RECORD_SALT} and the "
        "full report private)"
    )
    if not (directory / report).is_file():
        line += (
            f". {report} was not written, so this record cannot be verified later: `record "
            "verify` needs the full JSON report"
        )
    return line


def read_salt(path: Path) -> bytes:
    text = path.read_text(encoding="ascii").strip()
    try:
        salt = bytes.fromhex(text)
    except ValueError as error:
        raise ValueError(f"{path} does not hold a salt (hexadecimal digits)") from error
    if len(salt) < 16:
        raise ValueError(f"{path} holds too short a salt")
    return salt


def _known_names() -> set[str]:
    names: set[str] = set()
    for model in (AuditRecord, Outcomes, Attempts, ComparisonSettings, Commitment):
        names |= set(model.model_fields)
    return names


def _safe_location(location: tuple[Any, ...]) -> str:
    """The place of an error with only the names that the model has: a field that the model does not
    have can be named after anything, so it is called by what it is."""
    known = _known_names()
    parts = [str(p) if str(p) in known else "(an unrecognized field)" for p in location]
    return ".".join(parts) or "the JSON"


def load_report(path: Path) -> AuditReport:
    """The full report read from a file. The error says that it is not a valid report and how many
    problems there are, never what they are: the messages of the validation hold the inputs."""
    try:
        return AuditReport.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise ValueError(
            f"{path} is not a valid isitright report ({error.error_count()} problems; their "
            "details are not shown, because they would repeat the report)"
        ) from None
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not a valid isitright report (not UTF-8 text)") from None


def load_record(path: Path) -> AuditRecord:
    """A record read from a file and checked against the model. The error names the fields that
    are wrong, never their contents."""
    try:
        return AuditRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        fields = sorted({_safe_location(e["loc"]) for e in error.errors()})
        raise ValueError(f"{path} is not a valid audit record (see: {', '.join(fields)})") from None
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not a valid audit record (not UTF-8 text)") from None


def verify_record(record: AuditRecord, report: AuditReport, salt: bytes) -> list[str]:
    """What differs between the record and the numbers recomputed from the report and the salt:
    an empty list means it was made from that report. A value of the digest is never printed."""
    expected = build_record(report, salt, created=record.created, version=record.isitright_version)
    problems: list[str] = []
    for name in AuditRecord.model_fields:
        if name in ("isitright_version", "created", "commitment"):
            continue
        before, after = getattr(record, name), getattr(expected, name)
        if before != after:
            problems.append(
                f"{name}: the record says {_plain(before)}, the report gives {_plain(after)}"
            )
    if record.commitment != expected.commitment:
        problems.append(
            "commitment: does not match (a different salt, or a different set of cases than the "
            "record describes)"
        )
    return problems


def _plain(value: Any) -> str:
    if hasattr(value, "model_dump"):
        return json.dumps(value.model_dump(mode="json", exclude_none=True), sort_keys=True)
    return str(value)


def publish_record(source: Path, destination: Path) -> list[Path]:
    """Put a record into ``destination`` (for example ``.isitright``): the JSON of ``source`` is
    loaded and checked against the model, written again from the validated record, and the page is
    generated from it. Nothing is copied from the source as it is. The salt stays where it is, and
    a salt found in ``destination`` is an error: it would be committed."""
    if not (source / RECORD_JSON).is_file():
        raise FileNotFoundError(f"{source / RECORD_JSON} does not exist")
    record = load_record(source / RECORD_JSON)
    destination.mkdir(parents=True, exist_ok=True)
    stray = list(destination.glob("*.salt"))
    if stray:
        raise ValueError(f"{stray[0]} is a salt: take it out of {destination} before publishing")
    written = [destination / RECORD_JSON, destination / RECORD_MARKDOWN]
    written[0].write_text(record_json(record), encoding="utf-8")
    written[1].write_text(render_markdown(record), encoding="utf-8")
    return written
