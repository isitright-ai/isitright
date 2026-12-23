"""What a SQL report says about domain rules when a finding has no DOMAIN_VALIDATED tier.

Three cases: no rules supplied, rules supplied and passed but none covers what changed (a partial
file, a proposed file, a validator that declares no ``reads``), and rules that cover the change.
The report and the console summary must tell them apart, from what the report records about the
supplied rules and not from the tiers alone.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from isitright import CheckConfig, check
from isitright.cli import _print_case_summary, app
from isitright.core.evidence import CaseReport
from isitright.packs.sql.reports import case_audit, render_case
from isitright.packs.sql.validation import ValidatorResult, ValidatorStatus

ROOT = Path(__file__).parents[1]
SQLITE = ROOT / "examples" / "sqlite"
BIGQUERY = ROOT / "examples" / "sql" / "bigquery"

NONE_TEXT = "No domain rule was supplied, so review whether the rows are plausible for this task."
PASSED_UNCOVERED = (
    "The evidence passed the supplied checks, but declared domain rules do not cover all the "
    "changes"
)
UNESTABLISHED = "Domain checks were supplied. Coverage of the evidence was not established."
UNRECORDED = "This report does not record whether a validator was supplied"
FULL_TEXT = "constraints and every supplied domain rule."
CONSOLE_NONE = "domain validity was not checked"
CONSOLE_UNCOVERED = (
    "the supplied checks passed, but declared domain rules do not cover all the changes"
)
CONSOLE_FULL = "supplied domain rules passed"


def _database(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("create_database", SQLITE / "create_database.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original, sys.argv = sys.argv, ["create_database.py", str(path)]
    try:
        module.main()
    finally:
        sys.argv = original
    return path


class _Validator:
    name = "invoices-rules"

    def __init__(self, reads: tuple[str, ...]) -> None:
        self.reads = reads

    def __call__(self, state: Any) -> Any:
        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.VALID,
            checked_rules=["any"],
            findings=[],
        )


def _full_rules() -> dict[str, Any]:
    return yaml.safe_load((SQLITE / "constraints.yaml").read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _partial_rules() -> dict[str, Any]:
    rules = _full_rules()
    del rules["properties"]["invoices"]["items"]["properties"]["amount_paid"]
    return rules


def _invoices(tmp_path: Path, **supplied: Any) -> Any:
    return check(
        database=_database(tmp_path / "example.sqlite"),
        reference_sql=(SQLITE / "reference.sql").read_text(encoding="utf-8"),
        candidate_sql=(SQLITE / "candidate.sql").read_text(encoding="utf-8"),
        config=CheckConfig(),
        **supplied,
    )


def _sentence(markdown: str) -> str:
    """The report's statement about validity."""
    starts = ("The evidence passed", "Domain checks were supplied")
    return next(line for line in markdown.splitlines() if line.startswith(starts))


# --- the Markdown report ----------------------------------------------------------------------


def test_no_rules_supplied_keeps_the_old_sentence(tmp_path: Path) -> None:
    case = _invoices(tmp_path)
    assert "DOMAIN_VALIDATED" not in case.findings[0].validity.tiers
    assert NONE_TEXT in _sentence(render_case(case))


def test_a_partial_constraints_file_says_the_rules_passed_and_name_the_gap(tmp_path: Path) -> None:
    case = _invoices(tmp_path, constraints=_partial_rules())
    line = _sentence(render_case(case))
    assert PASSED_UNCOVERED in line
    assert "invoices.amount_paid" in line
    assert "can occur" in line
    assert "No domain rule was supplied" not in line


def test_the_reproduction_through_the_command_line(tmp_path: Path) -> None:
    rules = tmp_path / "partial.yaml"
    lines = (SQLITE / "constraints.yaml").read_text(encoding="utf-8").splitlines()
    rules.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "sql",
            "check",
            "--database",
            str(_database(tmp_path / "invoices.sqlite")),
            "--reference",
            str(SQLITE / "reference.sql"),
            "--candidate",
            str(SQLITE / "candidate.sql"),
            "--constraints",
            str(rules),
            "--output-dir",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 0, result.output
    line = _sentence((tmp_path / "out" / "case_report.md").read_text(encoding="utf-8"))
    assert PASSED_UNCOVERED in line and "invoices.amount_paid" in line


def test_a_proposed_constraints_file_is_supplied_but_does_not_cover(tmp_path: Path) -> None:
    rules = {**_full_rules(), "x-status": "proposed"}
    case = _invoices(tmp_path, constraints=rules)
    assert "DOMAIN_VALIDATED" not in case.findings[0].validity.tiers
    line = _sentence(render_case(case))
    assert PASSED_UNCOVERED in line
    assert "proposed" in line
    assert "No domain rule was supplied" not in line


def test_a_validator_without_reads_is_supplied_but_does_not_cover(tmp_path: Path) -> None:
    case = _invoices(tmp_path, validator=_Validator(()))
    assert "DOMAIN_VALIDATED" not in case.findings[0].validity.tiers
    line = _sentence(render_case(case))
    assert PASSED_UNCOVERED in line
    assert "reads" in line
    assert "No domain rule was supplied" not in line


def test_rules_that_cover_the_change_keep_the_validated_sentence(tmp_path: Path) -> None:
    by_file = _invoices(tmp_path / "a", constraints=_full_rules())
    assert "DOMAIN_VALIDATED" in by_file.findings[0].validity.tiers
    assert FULL_TEXT in _sentence(render_case(by_file))
    columns = ("invoice_id", "region", "invoice_total", "amount_paid")
    reads = tuple(f"invoices.{column}" for column in columns)
    by_validator = _invoices(tmp_path / "b", validator=_Validator(reads))
    assert "DOMAIN_VALIDATED" in by_validator.findings[0].validity.tiers
    assert FULL_TEXT in _sentence(render_case(by_validator))


def test_the_report_records_the_validator_it_was_given(tmp_path: Path) -> None:
    case = _invoices(tmp_path / "a", validator=_Validator(("invoices.amount_paid",)))
    assert case.extensions["sql"]["validator"] == {
        "name": "invoices-rules",
        "reads": ["invoices.amount_paid"],
    }
    assert _invoices(tmp_path / "b").extensions["sql"]["validator"] is None


def test_a_saved_report_gives_the_same_sentence(tmp_path: Path) -> None:
    case = _invoices(tmp_path, constraints=_partial_rules())
    again = CaseReport.model_validate(json.loads(case.model_dump_json()))
    assert _sentence(render_case(again)) == _sentence(render_case(case))


# --- the console summary ----------------------------------------------------------------------


def _warehouse(tmp_path: Path, **supplied: Any) -> Any:
    return check(
        dialect="bigquery",
        ddl=(BIGQUERY / "schema.sql").read_text(encoding="utf-8"),
        reference_sql=(BIGQUERY / "reference.sql").read_text(encoding="utf-8"),
        candidate_sql=(BIGQUERY / "candidate.sql").read_text(encoding="utf-8"),
        config=CheckConfig(),
        **supplied,
    )


def _accepted_line(case: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> str:
    _print_case_summary(case, tmp_path)
    out = capsys.readouterr().out
    return next(line for line in out.splitlines() if "accepted the supported schema" in line)


def test_the_console_keeps_the_old_wording_when_no_rules_were_supplied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = _accepted_line(_warehouse(tmp_path), tmp_path, capsys)
    assert line == f"DuckDB accepted the supported schema; {CONSOLE_NONE}."


def test_the_console_says_supplied_rules_that_do_not_cover_passed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    constraints = yaml.safe_load((BIGQUERY / "constraints.yaml").read_text(encoding="utf-8"))
    case = _warehouse(tmp_path, constraints=constraints)
    assert "DOMAIN_VALIDATED" not in case.validity.tiers
    line = _accepted_line(case, tmp_path, capsys)
    assert line == f"DuckDB accepted the supported schema; {CONSOLE_UNCOVERED}."


def test_the_console_treats_a_proposed_file_as_supplied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    constraints = {
        **yaml.safe_load((BIGQUERY / "constraints.yaml").read_text(encoding="utf-8")),
        "x-status": "proposed",
    }
    line = _accepted_line(_warehouse(tmp_path, constraints=constraints), tmp_path, capsys)
    assert CONSOLE_UNCOVERED in line


def test_the_console_treats_a_validator_without_reads_as_supplied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = _accepted_line(_warehouse(tmp_path, validator=_Validator(())), tmp_path, capsys)
    assert CONSOLE_UNCOVERED in line


def test_the_console_keeps_the_validated_wording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _warehouse(tmp_path, validator=_Validator(("orders.items",)))
    assert "DOMAIN_VALIDATED" in case.validity.tiers
    line = _accepted_line(case, tmp_path, capsys)
    assert line == f"DuckDB accepted the supported schema; {CONSOLE_FULL}."


def test_the_case_and_suite_reports_link_the_limits_page(tmp_path: Path) -> None:
    from isitright.core.limits import LIMITS_URL
    from isitright.packs.sql.reports import render_suite

    case = _invoices(tmp_path)
    assert render_case(case).rstrip().endswith(LIMITS_URL)
    assert LIMITS_URL in render_suite(case_audit(case))


# --- where coverage or a successful validation is not established ------------------------------


def _with_row(tmp_path: Path, amount_paid: int | None) -> Path:
    path = _database(tmp_path / "example.sqlite")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("INSERT INTO invoices VALUES (99, 'north', 100, ?)", (amount_paid,))
    return path


def _check(database: Path, candidate: str | None = None, **supplied: Any) -> Any:
    return check(
        database=database,
        reference_sql=(SQLITE / "reference.sql").read_text(encoding="utf-8"),
        candidate_sql=candidate or (SQLITE / "candidate.sql").read_text(encoding="utf-8"),
        config=CheckConfig(),
        **supplied,
    )


def test_an_empty_constraints_object_is_supplied_input_and_covers_nothing(tmp_path: Path) -> None:
    case = _invoices(tmp_path, constraints={})
    assert "DOMAIN_VALIDATED" not in case.findings[0].validity.tiers
    line = _sentence(render_case(case))
    assert PASSED_UNCOVERED in line and "No domain rule was supplied" not in line


def test_only_the_columns_no_rule_covers_are_named(tmp_path: Path) -> None:
    rules = _partial_rules()
    del rules["properties"]["invoices"]["items"]["properties"]["invoice_total"]
    case = _invoices(tmp_path, constraints=rules)
    line = _sentence(render_case(case))
    named = re.search(r"not covered: ([^)]*)\)", line)
    assert named is not None, line
    columns = set(named[1].split(", "))
    assert columns == {"invoices.invoice_total", "invoices.amount_paid"}


def test_a_difference_on_the_original_data_claims_nothing_about_a_mutation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _check(_with_row(tmp_path, None), constraints={})
    finding = case.findings[0]
    assert finding.divergence["generator"] == "original_state"
    assert "DOMAIN_VALIDATED" not in finding.validity.tiers
    assert _sentence(render_case(case)) == UNESTABLISHED
    line = _accepted_line(case, tmp_path, capsys)
    assert "coverage of the evidence was not established" in line and "passed" not in line


def test_an_older_report_without_the_validator_record_says_it_is_not_recorded(
    tmp_path: Path,
) -> None:
    for name, supplied, expected in (
        ("bare", {}, UNRECORDED),
        ("file", {"constraints": _partial_rules()}, PASSED_UNCOVERED),
    ):
        case = _invoices(tmp_path / name, **supplied)
        saved = json.loads(case.model_dump_json())
        del saved["extensions"]["sql"]["validator"]
        line = _sentence(render_case(CaseReport.model_validate(saved)))
        assert expected in line, line
        assert "No domain rule was supplied" not in line


# --- the recorded validity of an inconclusive original-state comparison ------------------------

FAILING_QUERY = "SELECT abs(-9223372036854775807 - 1) AS total FROM invoices"
AMBIGUOUS_QUERY = "SELECT invoice_id AS a, region AS a FROM invoices"
STRUCTURAL = ["STRUCTURAL"]
DOMAIN = ["STRUCTURAL", "DOMAIN_VALIDATED"]


class _Undecided(_Validator):
    def __call__(self, state: Any) -> Any:
        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.INDETERMINATE,
            checked_rules=["any"],
            findings=[],
        )


def _rejecting_rules() -> dict[str, Any]:
    rules = _full_rules()  # the original rows break this limit
    rules["properties"]["invoices"]["items"]["properties"]["amount_paid"]["maximum"] = 1
    return rules


def _inconclusive(tmp_path: Path, path: str, **supplied: Any) -> Any:
    database = _database(tmp_path / "example.sqlite")
    if path == "query failure":
        reference = (SQLITE / "reference.sql").read_text(encoding="utf-8")
        candidate, config, code = FAILING_QUERY, CheckConfig(), "QUERY_ERROR"
    else:
        reference = candidate = AMBIGUOUS_QUERY
        config, code = CheckConfig(column_policy="by_name"), "AMBIGUOUS_COMPARISON"
    case = check(
        database=database,
        reference_sql=reference,
        candidate_sql=candidate,
        config=config,
        **supplied,
    )
    assert case.divergence_status.value == "INCONCLUSIVE" and not case.findings
    assert [error["code"] for error in case.errors] == [code]
    return case


@pytest.mark.parametrize("path", ["query failure", "ambiguous comparison"])
@pytest.mark.parametrize(
    ("supplied", "status", "tiers", "label", "sentence"),
    [
        ({}, "VALID", STRUCTURAL, "STRUCTURAL", NONE_TEXT),
        ({"proposed": True}, "VALID", STRUCTURAL, "STRUCTURAL", UNESTABLISHED),
        ({"constraints": _full_rules()}, "VALID", DOMAIN, "DOMAIN_VALIDATED", FULL_TEXT),
        (
            {"constraints": _rejecting_rules()},
            "INVALID",
            [],
            "INVALID",
            "The state violated a configured constraint",
        ),
        (
            {"validator": _Undecided(())},
            "INDETERMINATE",
            [],
            "INDETERMINATE",
            "could not determine whether the state was admissible",
        ),
    ],
    ids=["no rules", "proposed rules", "domain rules", "rejected", "undecided"],
)
def test_an_inconclusive_case_records_what_validation_found(
    tmp_path: Path,
    path: str,
    supplied: dict[str, Any],
    status: str,
    tiers: list[str],
    label: str,
    sentence: str,
) -> None:
    if supplied.get("proposed"):
        supplied = {"constraints": {**_full_rules(), "x-status": "proposed"}}
    case = _inconclusive(tmp_path, path, **supplied)
    assert case.validity.status == status
    assert case.validity.tiers == tiers
    assert bool(case.validity.problems) == (status != "VALID")
    assert "schema:keys_types_references" in case.checked_rules
    markdown = render_case(case)
    assert f"| Validity | `{', '.join(tiers) or status}` |" in markdown
    assert sentence in markdown
    assert case_audit(case).totals.by_validity == {label: 1}


# --- validator evidence in a report written before the validator was recorded -----------------


def _without_the_record(case: Any, *, keep: str) -> Any:
    saved = json.loads(case.model_dump_json())
    del saved["extensions"]["sql"]["validator"]
    for name in ("checked_rules", "unused_rules"):
        if name != keep:
            saved[name] = [r for r in saved[name] if not r.startswith("validator:")]
    return CaseReport.model_validate(saved)


@pytest.mark.parametrize("keep", ["checked_rules", "unused_rules"])
def test_an_older_report_shows_its_validator_by_a_recorded_rule(tmp_path: Path, keep: str) -> None:
    case = _invoices(tmp_path, validator=_Validator(()))
    assert "validator:invoices-rules" in getattr(case, keep)
    line = _sentence(render_case(_without_the_record(case, keep=keep)))
    assert PASSED_UNCOVERED in line
    # what the validator reads is not in an older report, so nothing is said about it
    assert "`reads`" not in line


def test_the_validator_field_wins_over_a_recorded_rule(tmp_path: Path) -> None:
    case = _invoices(tmp_path)
    case = case.model_copy(update={"unused_rules": ["validator:left-over"]})
    assert NONE_TEXT in _sentence(render_case(case))


def test_the_console_says_an_older_report_does_not_record_a_validator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = _without_the_record(_warehouse(tmp_path), keep="checked_rules")
    line = _accepted_line(case, tmp_path, capsys)
    assert line.endswith("; this report does not record whether a domain validator was supplied.")


# --- a search that admits no world keeps what validating the original state found -------------


class _Rejecting(_Validator):
    def __call__(self, state: Any) -> Any:
        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.INVALID,
            checked_rules=["any"],
            findings=[],
        )


def _no_table(tmp_path: Path, **supplied: Any) -> Any:
    """Neither query reads a table, so no world is generated and none is admitted."""
    return check(
        database=_database(tmp_path / "example.sqlite"),
        reference_sql="SELECT 1 AS one",
        candidate_sql="SELECT 1 AS one",
        config=CheckConfig(),
        **supplied,
    )


@pytest.mark.parametrize(
    ("supplied", "status", "tiers"),
    [
        ({}, "VALID", STRUCTURAL),
        ({"constraints": _full_rules()}, "VALID", DOMAIN),
        ({"constraints": _rejecting_rules()}, "INVALID", []),
        ({"validator": _Undecided(())}, "INDETERMINATE", []),
    ],
    ids=["structural", "domain", "rejected", "undecided"],
)
def test_without_an_admitted_world_the_original_validation_is_kept(
    tmp_path: Path, supplied: dict[str, Any], status: str, tiers: list[str]
) -> None:
    case = _no_table(tmp_path, **supplied)
    assert case.divergence_status.value == "NOT_FOUND_WITHIN_BUDGET" and not case.findings
    assert case.search.valid_candidates == 0
    assert case.validity.status == status and case.validity.tiers == tiers
    assert bool(case.validity.problems) == (status != "VALID")
    assert "schema:keys_types_references" in case.checked_rules
    assert "The state was not validated." not in render_case(case)


def _schema_only(validator: Any) -> Any:
    return check(
        engine="duckdb",
        ddl="CREATE TABLE invoices (invoice_id INTEGER PRIMARY KEY, amount_paid INTEGER)",
        reference_sql="SELECT COUNT(*) AS n FROM invoices",
        candidate_sql="SELECT COUNT(amount_paid) AS n FROM invoices",
        config=CheckConfig(max_attempts=20),
        validator=validator,
    )


@pytest.mark.parametrize(
    ("validator", "status", "sentence"),
    [
        (_Rejecting(()), "INVALID", "violated a configured constraint"),
        (_Undecided(()), "INDETERMINATE", "could not determine whether the base state"),
    ],
    ids=["rejected", "undecided"],
)
def test_a_schema_only_run_says_it_means_the_generated_base_state(
    validator: Any, status: str, sentence: str
) -> None:
    case = _schema_only(validator)
    assert case.divergence_status.value == "INCONCLUSIVE" and not case.findings
    assert case.validity.status == status and case.validity.problems
    assert any("base state generated from the schema" in note for note in case.validity.notes)
    markdown = render_case(case)
    assert sentence in markdown
    assert "base state generated from the schema (no data was supplied)" in markdown
    assert f"| Validity | `{status}` |" in markdown
    assert case_audit(case).totals.by_validity == {status: 1}


class _RejectsTheOriginalOnly(_Validator):
    """Rejects exactly the supplied rows; every changed state passes."""

    ORIGINAL = ((1, 40.0), (2, 250.0), (3, 10.0))

    def __call__(self, state: Any) -> Any:
        rows = tuple(
            (row["invoice_id"].value, row["amount_paid"].value) for row in state.rows("invoices")
        )
        status = ValidatorStatus.INVALID if rows == self.ORIGINAL else ValidatorStatus.VALID
        return ValidatorResult(
            validator_name=self.name, status=status, checked_rules=["any"], findings=[]
        )


def test_an_admitted_world_still_outranks_the_original_state(tmp_path: Path) -> None:
    reference = (SQLITE / "reference.sql").read_text(encoding="utf-8")
    database = _database(tmp_path / "example.sqlite")
    case = _check(database, reference, validator=_RejectsTheOriginalOnly(()))
    assert not case.findings and case.search.valid_candidates > 0
    assert case.validity.status == "VALID" and not case.validity.problems
    assert case.validity.tiers  # the admitted world's, not the rejected original's
    assert not any("base state generated" in note for note in case.validity.notes)
