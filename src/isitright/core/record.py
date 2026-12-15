"""An audit record: what an audit found, in numbers, without the audit.

A report holds the cases themselves: queries, schemas, data, questions, case ids, error messages.
A record holds counts only, so it can sit in the repository of an eval set ("this suite was audited
with isitright; no counterexample was found in 91% of its cases") without publishing the set or
giving anyone what they need to repeat the audit.

What makes that safe is the shape of the model, not a list of things to remove: every field is a
number, a fixed word, a version, a date, a setting taken from a short list, or a digest. No field
can hold text from a report, and the model refuses any other field. What the record leaves out is
listed in ``NOT_RECORDED``.

Checking. The record carries a keyed digest (HMAC-SHA-256) of the audited cases. The key is a salt
that is written next to the full report and never into the record. Whoever holds the report and the
salt can run ``isitright record verify`` and learn that the record describes that report; nobody
else can confirm a guess of the eval set, even from a public benchmark, because without the salt
the digest cannot be recomputed.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator

from isitright.__about__ import __version__
from isitright.core.evidence import AuditReport, CaseReport, Closed, DivergenceStatus

RECORD_VERSION: Literal["1"] = "1"
RECORD_JSON = "audit-record.json"
RECORD_MARKDOWN = "audit-record.md"
RECORD_SALT = "audit-record.salt"
PUBLIC_FILES = (RECORD_JSON, RECORD_MARKDOWN)
"""What may be committed. The salt never is."""

NOT_RECORDED = (
    "case ids",
    "questions",
    "queries, programs and agent code",
    "table and column names",
    "data and worlds",
    "the outcome of any single case",
    "findings, headlines and error messages",
    "the random seed",
    "paths and the names of databases and files",
)
NOTE = (
    "This record holds counts only. It does not contain the cases, and it cannot be used to repeat "
    "the audit."
)
COMMITMENT_OVER = "case id, task and inputs of every audited case, sorted by case id"

_VERSION = r"^[0-9][0-9A-Za-z.+-]{0,31}$"
_WORD = r"^[a-z][a-z0-9_]{0,31}$"
_ENGINES = frozenset({"sqlite", "postgres", "duckdb"})
# The settings of a comparison that a reader needs, by name. A policy holds more (sort keys,
# column names, the collation of a table): none of that is taken.
_COMPARISON_KEYS = (
    "columns",
    "ordering",
    "float_mode",
    "float_relative_tolerance",
    "float_absolute_tolerance",
    "numeric_policy",
    "column_vectors",
    "null_as_zero",
    "nan_as_zero",
    "booleans_as_numbers",
    "rows_as_set",
    "vector_tolerance",
    "vector_sort",
    "empty_results_ignore_columns",
)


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
    minimum: int = Field(ge=0)
    maximum: int = Field(ge=0)


class Commitment(Closed):
    method: Literal["HMAC-SHA-256"] = "HMAC-SHA-256"
    over: str = COMMITMENT_OVER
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
    report_schema_version: str = Field(pattern=_VERSION)
    created: date
    pack: str = Field(pattern=_WORD)
    kind: Literal["case", "suite", "scenario"]
    cases_audited: int = Field(ge=0)
    outcomes: Outcomes
    share_without_counterexample_percent: float | None = Field(default=None, ge=0, le=100)
    """Cases with no counterexample found, as a percentage of the cases audited, to one decimal.
    Not a share of cases that are correct: see ``Outcomes``."""
    attempts_per_case: Attempts | None = None
    engine: Literal["sqlite", "postgres", "duckdb"] | None = None
    comparison: dict[str, bool | int | float | str] = Field(default_factory=dict)
    commitment: Commitment
    note: str = NOTE

    @field_validator("note")
    @classmethod
    def _fixed_note(cls, value: str) -> str:
        if value != NOTE:
            raise ValueError("the note is fixed text")
        return value


def commitment_value(report: AuditReport, salt: bytes) -> str:
    """The keyed digest of the audited cases (see the module docstring)."""
    cases = []
    for case in report.cases:
        data = case.model_dump(mode="json")
        cases.append({"case_id": data["case_id"], "task": data["task"], "inputs": data["inputs"]})
    cases.sort(key=lambda c: (c["case_id"], json.dumps(c, sort_keys=True)))
    message = json.dumps(cases, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac.new(salt, message.encode("ascii"), hashlib.sha256).hexdigest()


def _agreed_comparison(cases: list[CaseReport]) -> dict[str, bool | int | float | str]:
    """The comparison settings that every case states and agrees on, from the whitelist."""
    agreed: dict[str, bool | int | float | str] = {}
    if not cases:
        return agreed
    for key in _COMPARISON_KEYS:
        values = [c.comparison_policy.get(key) for c in cases]
        first = values[0]
        if first is None or any(v != first for v in values):
            continue
        if isinstance(first, bool | int | float):
            agreed[key] = first
        elif isinstance(first, str) and len(first) <= 32 and first.replace("_", "").isalnum():
            agreed[key] = first  # an enum word such as "positional"
    return agreed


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
    pack = report.pack.lower() if re.fullmatch(_WORD, report.pack.lower()) else "other"
    return AuditRecord(
        isitright_version=version or __version__,
        report_schema_version=report.schema_version,
        created=created or datetime.now(UTC).date(),
        pack=pack,
        kind=report.kind,
        cases_audited=total,
        outcomes=outcomes,
        share_without_counterexample_percent=(
            round(100 * outcomes.no_counterexample_found / total, 1) if total else None
        ),
        attempts_per_case=(
            Attempts(minimum=min(attempts), maximum=max(attempts)) if attempts else None
        ),
        engine=engine if engine in _ENGINES else None,
        comparison=_agreed_comparison(report.cases),
        commitment=Commitment(value=commitment_value(report, salt)),
    )


def render_markdown(record: AuditRecord) -> str:
    """The record as a page a reader can follow without knowing the project. Every word that is not
    a number or a version is fixed text."""
    o = record.outcomes
    total = record.cases_audited
    lines = [
        "# isitright audit record",
        "",
        f"On {record.created.isoformat()}, isitright {record.isitright_version} audited {total} "
        f"case{'' if total == 1 else 's'} of an eval set ({record.pack}, {record.kind}). "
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
        lines += [f"Search per case: {a.minimum} to {a.maximum} attempts.", ""]
    if record.engine is not None:
        lines += [f"Engine: {record.engine}.", ""]
    if record.comparison:
        settings = ", ".join(f"{k} = {v}" for k, v in sorted(record.comparison.items()))
        lines += [f"Comparison: {settings}.", ""]
    lines += [
        "## What this record is",
        "",
        NOTE + " Not recorded: " + "; ".join(NOT_RECORDED) + ".",
        "",
        "The record carries a keyed digest of the audited cases "
        f"(`{record.commitment.method}`, over the {COMMITMENT_OVER}):",
        "",
        f"`{record.commitment.value}`",
        "",
        "The key is a secret kept by the owner of the eval set. With the full report and the key, "
        "`isitright record verify` confirms that this record describes that report. Without the "
        "key, nobody can confirm a guess of the eval set.",
        "",
    ]
    return "\n".join(lines)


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
    paths[0].write_text(
        json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    paths[1].write_text(render_markdown(record), encoding="utf-8")
    paths[2].write_text(salt.hex() + "\n", encoding="ascii")
    with contextlib.suppress(OSError):
        os.chmod(paths[2], 0o600)  # where the platform has the notion
    return paths


def record_line(directory: Path) -> str:
    """The line a command prints so that nobody has to know the record exists."""
    return (
        f"Audit record: {directory / RECORD_MARKDOWN} (counts only; keep {RECORD_SALT} and the "
        "full report private)"
    )


def read_salt(path: Path) -> bytes:
    text = path.read_text(encoding="ascii").strip()
    try:
        salt = bytes.fromhex(text)
    except ValueError as error:
        raise ValueError(f"{path} does not hold a salt (hexadecimal digits)") from error
    if len(salt) < 16:
        raise ValueError(f"{path} holds too short a salt")
    return salt


def verify_record(record: AuditRecord, report: AuditReport, salt: bytes) -> list[str]:
    """What differs between the record and the numbers recomputed from the report and the salt:
    an empty list means it describes that report. A value of the digest is never printed."""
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
        return json.dumps(value.model_dump(mode="json"), sort_keys=True)
    return str(value)


def publish_record(source: Path, destination: Path) -> list[Path]:
    """Copy the two publishable files into ``destination`` (for example ``.isitright``). The salt
    stays where it is, and a salt found in ``destination`` is an error: it would be committed."""
    for name in PUBLIC_FILES:
        if not (source / name).is_file():
            raise FileNotFoundError(f"{source / name} does not exist")
    destination.mkdir(parents=True, exist_ok=True)
    stray = list(destination.glob("*.salt"))
    if stray:
        raise ValueError(f"{stray[0]} is a salt: take it out of {destination} before publishing")
    copied = []
    for name in PUBLIC_FILES:
        target = destination / name
        target.write_bytes((source / name).read_bytes())
        copied.append(target)
    return copied
