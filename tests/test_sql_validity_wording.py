"""What a SQL report says about domain rules when a finding has no DOMAIN_VALIDATED tier.

Three cases: no rules supplied, rules supplied and passed but none covers what changed (a partial
file, a proposed file, a validator that declares no ``reads``), and rules that cover the change.
The report and the console summary must tell them apart, from what the report records about the
supplied rules and not from the tiers alone.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from isitright import CheckConfig, check
from isitright.cli import _print_case_summary, app
from isitright.packs.sql.reports import render_case
from isitright.packs.sql.validation import ValidatorResult, ValidatorStatus

ROOT = Path(__file__).parents[1]
SQLITE = ROOT / "examples" / "sqlite"
BIGQUERY = ROOT / "examples" / "sql" / "bigquery"

NONE_TEXT = "No domain rule was supplied, so review whether the rows are plausible for this task."
PASSED_UNCOVERED = "the supplied rules, but no declared domain rule covers what changed"
FULL_TEXT = "constraints and every supplied domain rule."
CONSOLE_NONE = "domain validity was not checked"
CONSOLE_UNCOVERED = "the supplied rules passed, but none covers what changed"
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
    """The line the report puts under the observed difference."""
    return next(line for line in markdown.splitlines() if "The evidence passed" in line)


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
    assert "validator" not in _invoices(tmp_path / "b").extensions["sql"]


def test_a_saved_report_gives_the_same_sentence(tmp_path: Path) -> None:
    case = _invoices(tmp_path, constraints=_partial_rules())
    from isitright.core.evidence import CaseReport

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
    from isitright.packs.sql.reports import case_audit, render_suite

    case = _invoices(tmp_path)
    assert render_case(case).rstrip().endswith(LIMITS_URL)
    assert LIMITS_URL in render_suite(case_audit(case))
