# Proposed fixture: pending owner review
"""The audit record: counts only, safe to commit, checkable by whoever holds the full report and
the salt, written next to the report of every pack."""

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from isitright import SuiteCase, check_suite
from isitright.core.evidence import AuditReport
from isitright.core.record import (
    NOT_RECORDED,
    RECORD_JSON,
    RECORD_MARKDOWN,
    RECORD_SALT,
    AuditRecord,
    build_record,
    commitment_value,
    publish_record,
    read_salt,
    render_markdown,
    verify_record,
    write_audit_record,
)
from isitright.packs.sql.reports import write_suite_report

ROOT = Path(__file__).resolve().parents[1]
SECRETS = [
    "zz_secret_orders",
    "zz_secret_amount",
    "zz-case-id",
    "zz secret question",
    "zz_missing_table",
    "zz_secret_value",
]
SALT = bytes(range(32))


def _database(path: Path) -> Path:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TABLE zz_secret_orders (id INTEGER PRIMARY KEY, zz_secret_amount INTEGER, "
            "note TEXT)"
        )
        connection.executemany(
            "INSERT INTO zz_secret_orders VALUES (?, ?, ?)",
            [(1, 10, "zz_secret_value"), (2, 20, "zz_secret_value")],
        )
        connection.commit()
    return path


def _cases() -> list[SuiteCase]:
    count = "SELECT COUNT(*) FROM zz_secret_orders"
    return [
        SuiteCase(
            case_id="zz-case-id-1",
            question="zz secret question one",
            reference_sql=count,
            candidate_sql="SELECT COUNT(zz_secret_amount) FROM zz_secret_orders",
        ),
        SuiteCase(
            case_id="zz-case-id-2",
            question="zz secret question two",
            reference_sql=count,
            candidate_sql=count,
        ),
        SuiteCase(
            case_id="zz-case-id-5",
            question="zz secret question five",
            reference_sql=count,
            candidate_sql=count,
        ),
        SuiteCase(
            case_id="zz-case-id-3",
            question="zz secret question three",
            reference_sql="SELECT zz_secret_amount FROM zz_missing_table",
            candidate_sql=count,
        ),
        SuiteCase(
            case_id="zz-case-id-6",
            question="zz secret question six",
            reference_sql="SELECT random() FROM zz_secret_orders",
            candidate_sql=count,
        ),
        SuiteCase(
            case_id="zz-case-id-4",
            question="zz secret question four",
            reference_sql="SELECT random() FROM zz_secret_orders",
            candidate_sql=count,
        ),
    ]


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> AuditReport:
    database = _database(tmp_path_factory.mktemp("record") / "d.sqlite")
    from isitright import CheckConfig

    return check_suite(
        database=database,
        cases=_cases(),
        config=CheckConfig(max_attempts=30, minimization_max_attempts=10),
    )


@pytest.fixture(scope="module")
def written(report: AuditReport, tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("out")
    write_suite_report(report, output)
    return output


# --- what is in it and what is not ---------------------------------------------------------------


def test_the_suite_report_holds_what_the_record_must_not(written: Path) -> None:
    """The control: the markers are really in the full report."""
    text = (written / "suite_report.json").read_text("utf-8")
    assert all(marker in text for marker in SECRETS)


@pytest.mark.parametrize("name", [RECORD_JSON, RECORD_MARKDOWN])
def test_a_record_holds_none_of_the_suite(written: Path, name: str) -> None:
    text = (written / name).read_text("utf-8").lower()
    assert not [marker for marker in SECRETS if marker.lower() in text]
    assert "select" not in text and ".sqlite" not in text


def test_the_record_counts_what_the_report_holds(report: AuditReport, written: Path) -> None:
    record = AuditRecord.model_validate_json((written / RECORD_JSON).read_text("utf-8"))
    by_status = {
        s: 0
        for s in (
            "NOT_FOUND_WITHIN_BUDGET",
            "COUNTEREXAMPLE_FOUND",
            "OBSERVED_FAILURE",
            "INCONCLUSIVE",
            "UNSUPPORTED",
        )
    }
    for case in report.cases:
        by_status[case.divergence_status.value] += 1
    assert len([v for v in by_status.values() if v]) >= 3  # the fixture shows several outcomes
    o = record.outcomes
    assert (
        o.no_counterexample_found,
        o.counterexample_found,
        o.observed_failure,
        o.no_verdict,
        o.not_supported,
    ) == tuple(by_status.values())
    assert record.cases_audited == len(report.cases) == o.total()
    assert record.share_without_counterexample_percent == round(
        100 * by_status["NOT_FOUND_WITHIN_BUDGET"] / len(report.cases), 1
    )
    assert (record.pack, record.kind, record.engine) == ("sql", "suite", "sqlite")


def test_the_fields_of_a_record_are_these_and_no_others() -> None:
    """A new field needs a decision about what it could leak: change this test with it."""
    assert tuple(AuditRecord.model_fields) == (
        "record_version",
        "isitright_version",
        "report_schema_version",
        "created",
        "pack",
        "kind",
        "cases_audited",
        "outcomes",
        "share_without_counterexample_percent",
        "attempts_per_case",
        "engine",
        "comparison",
        "commitment",
        "note",
    )


def test_every_string_of_a_record_is_a_fixed_word_a_version_a_date_or_a_digest(
    report: AuditReport,
) -> None:
    record = build_record(report, SALT, created=date(2026, 12, 15))
    strings: list[tuple[str, str]] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, str):
            strings.append((path, value))

    walk(record.model_dump(mode="json"), "")
    fixed = {
        ".record_version": r"1",
        ".isitright_version": r"[0-9][0-9A-Za-z.+-]*",
        ".report_schema_version": r"[0-9.]+",
        ".created": r"\d{4}-\d{2}-\d{2}",
        ".pack": r"[a-z][a-z0-9_]*",
        ".kind": r"case|suite|scenario",
        ".engine": r"sqlite|postgres|duckdb",
        ".commitment.method": r"HMAC-SHA-256",
        ".commitment.over": r"[a-z, ]+",
        ".commitment.value": r"[0-9a-f]{64}",
        ".note": r"This record holds counts only\..*",
    }
    for path, value in strings:
        pattern = fixed.get(path) or (path.startswith(".comparison.") and r"[a-z_]+")
        assert pattern and re.fullmatch(pattern, value, re.S), (path, value)


def test_a_record_refuses_a_field_it_does_not_know(report: AuditReport) -> None:
    data = build_record(report, SALT).model_dump(mode="json")
    for extra in ({"case_ids": ["a"]}, {"questions": []}, {"seed": 0}):
        with pytest.raises(ValidationError):
            AuditRecord.model_validate({**data, **extra})
    with pytest.raises(ValidationError):
        AuditRecord.model_validate({**data, "note": "something else"})
    with pytest.raises(ValidationError):
        AuditRecord.model_validate({**data, "pack": "orders table"})


def test_the_comparison_settings_are_named_and_only_those(report: AuditReport) -> None:
    record = build_record(report, SALT)
    assert set(record.comparison) <= {
        "columns", "ordering", "float_mode", "float_relative_tolerance",
        "float_absolute_tolerance", "numeric_policy", "column_vectors", "null_as_zero",
        "nan_as_zero", "booleans_as_numbers", "rows_as_set", "vector_tolerance", "vector_sort",
        "empty_results_ignore_columns",
    }  # fmt: skip
    assert record.comparison["columns"] == "positional"
    assert "order_keys" not in record.comparison and "collation_unknown" not in record.comparison


def test_settings_the_cases_disagree_on_are_left_out(report: AuditReport) -> None:
    changed = report.model_copy(deep=True)
    changed.cases[0].comparison_policy["numeric_policy"] = "by_value"
    assert "numeric_policy" in build_record(report, SALT).comparison
    assert "numeric_policy" not in build_record(changed, SALT).comparison


def test_an_engine_or_pack_name_that_is_not_a_known_word_is_not_copied(
    report: AuditReport,
) -> None:
    odd = report.model_copy(deep=True)
    odd.pack = "Orders Pack!"
    odd.metadata["engine"] = "my_private_host"
    record = build_record(odd, SALT)
    assert record.pack == "other" and record.engine is None


def test_an_empty_report_has_no_share(report: AuditReport) -> None:
    empty = report.model_copy(update={"cases": []})
    record = build_record(empty, SALT)
    assert record.cases_audited == 0 and record.share_without_counterexample_percent is None
    assert record.attempts_per_case is None
    assert "No counterexample was found in" not in render_markdown(record)


# --- the words ------------------------------------------------------------------------------------


def test_the_page_says_what_each_outcome_means_in_plain_words(report: AuditReport) -> None:
    page = render_markdown(build_record(report, SALT, created=date(2026, 12, 15)))
    assert "# isitright audit record" in page
    assert "That is not proof that those cases are correct" in page
    assert "| No verdict |" in page and "isitright could not settle the case, for example" in page
    assert "| Not supported |" in page and "cannot run yet" in page
    for kept_out in NOT_RECORDED:
        assert kept_out in page
    assert not re.search(r"\bpass(es|ed)?\b", page, re.I)


# --- the digest -----------------------------------------------------------------------------------


def test_the_salt_is_in_the_private_file_only(written: Path) -> None:
    salt = (written / RECORD_SALT).read_text("ascii").strip()
    assert re.fullmatch(r"[0-9a-f]{64}", salt)
    for name in (RECORD_JSON, RECORD_MARKDOWN, "suite_report.json"):
        assert salt not in (written / name).read_text("utf-8")


def test_the_digest_is_keyed_and_deterministic(report: AuditReport) -> None:
    first = commitment_value(report, SALT)
    assert first == commitment_value(report, SALT)
    assert first != commitment_value(report, bytes(32))
    # not a plain hash of the cases: someone with a guess of the set could not confirm it
    plain = hashlib.sha256(json.dumps(_cases_view(report), sort_keys=True).encode()).hexdigest()
    assert first != plain


def _cases_view(report: AuditReport) -> list[dict[str, Any]]:
    return [
        {"case_id": c.case_id, "task": c.task, "inputs": c.model_dump(mode="json")["inputs"]}
        for c in report.cases
    ]


def test_every_write_uses_a_new_salt(report: AuditReport, tmp_path: Path) -> None:
    write_audit_record(report, tmp_path / "a")
    write_audit_record(report, tmp_path / "b")
    assert (tmp_path / "a" / RECORD_SALT).read_text() != (tmp_path / "b" / RECORD_SALT).read_text()


def test_the_digest_does_not_depend_on_the_order_of_the_cases(report: AuditReport) -> None:
    reversed_report = report.model_copy(update={"cases": list(reversed(report.cases))})
    assert commitment_value(report, SALT) == commitment_value(reversed_report, SALT)


# --- checking -------------------------------------------------------------------------------------


def _parsed(directory: Path) -> tuple[AuditRecord, AuditReport, bytes]:
    return (
        AuditRecord.model_validate_json((directory / RECORD_JSON).read_text("utf-8")),
        AuditReport.model_validate_json((directory / "suite_report.json").read_text("utf-8")),
        read_salt(directory / RECORD_SALT),
    )


def test_a_record_describes_the_report_it_was_written_with(written: Path) -> None:
    record, audit, salt = _parsed(written)
    assert verify_record(record, audit, salt) == []


def test_a_wrong_salt_is_caught_without_printing_a_digest(written: Path) -> None:
    record, audit, _ = _parsed(written)
    problems = verify_record(record, audit, bytes(32))
    assert [p.split(":")[0] for p in problems] == ["commitment"]
    assert record.commitment.value not in " ".join(problems)


def test_an_edited_count_is_caught(written: Path) -> None:
    record, audit, salt = _parsed(written)
    outcomes = record.outcomes.model_copy(
        update={
            "no_counterexample_found": record.outcomes.no_counterexample_found + 1,
            "counterexample_found": max(0, record.outcomes.counterexample_found - 1),
        }
    )
    problems = verify_record(record.model_copy(update={"outcomes": outcomes}), audit, salt)
    assert any(p.startswith("outcomes:") for p in problems)


def test_a_different_set_of_cases_is_caught(written: Path) -> None:
    record, audit, salt = _parsed(written)
    changed = audit.model_copy(deep=True)
    changed.cases[0].inputs["reference_sql"] = "SELECT 1"
    problems = verify_record(record, changed, salt)
    assert [p.split(":")[0] for p in problems] == ["commitment"]
    fewer = audit.model_copy(update={"cases": audit.cases[:-1]})
    assert any(p.startswith("cases_audited:") for p in verify_record(record, fewer, salt))


def _cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "from isitright.cli import app; app()", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )


def test_the_verify_command_exits_zero_or_one(written: Path) -> None:
    arguments = ["record", "verify", str(written / RECORD_JSON), str(written / "suite_report.json")]
    ok = _cli(*arguments, "--salt-file", str(written / RECORD_SALT))
    assert ok.returncode == 0, ok.stderr
    assert "The record describes this report" in ok.stdout
    wrong = written.parent / "wrong.salt"
    wrong.write_text("ab" * 32, encoding="ascii")
    bad = _cli(*arguments, "--salt-file", str(wrong))
    assert bad.returncode == 1 and "does not describe this report" in bad.stdout
    broken = written.parent / "broken.salt"
    broken.write_text("not hex", encoding="ascii")
    assert _cli(*arguments, "--salt-file", str(broken)).returncode == 2


# --- publishing -----------------------------------------------------------------------------------


def test_publish_copies_the_two_public_files_and_never_the_salt(
    written: Path, tmp_path: Path
) -> None:
    destination = tmp_path / ".isitright"
    result = _cli("record", "publish", str(written), str(destination))
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in destination.iterdir()) == ["audit-record.json", "audit-record.md"]
    assert "Keep audit-record.salt" in result.stdout
    for name in ("audit-record.json", "audit-record.md"):
        assert (destination / name).read_bytes() == (written / name).read_bytes()


def test_publish_refuses_a_destination_that_holds_a_salt(written: Path, tmp_path: Path) -> None:
    destination = tmp_path / ".isitright"
    destination.mkdir()
    (destination / "old.salt").write_text("00" * 32)
    with pytest.raises(ValueError, match="is a salt"):
        publish_record(written, destination)
    assert _cli("record", "publish", str(written), str(destination)).returncode == 2


def test_publish_refuses_a_directory_without_a_record(tmp_path: Path) -> None:
    result = _cli("record", "publish", str(tmp_path), str(tmp_path / "out"))
    assert result.returncode == 2 and "does not exist" in result.stderr


# --- every pack -----------------------------------------------------------------------------------


def _check_pack_output(directory: Path, pack: str, report_name: str, kind: str) -> None:
    record = AuditRecord.model_validate_json((directory / RECORD_JSON).read_text("utf-8"))
    assert (record.pack, record.kind) == (pack, kind)
    assert record.cases_audited >= 1 and record.outcomes.total() == record.cases_audited
    assert (directory / RECORD_MARKDOWN).is_file() and (directory / RECORD_SALT).is_file()
    verify = _cli(
        "record", "verify", str(directory / RECORD_JSON), str(directory / report_name),
        "--salt-file", str(directory / RECORD_SALT),
    )  # fmt: skip
    assert verify.returncode == 0, verify.stdout + verify.stderr


def test_the_sql_suite_command_writes_one_record_for_the_suite(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite")
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        "".join(json.dumps(c.model_dump(exclude_none=True)) + "\n" for c in _cases()),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    done = _cli(
        "sql", "suite", "--database", str(database), "--cases", str(cases),
        "--max-attempts", "20", "--output-dir", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    _check_pack_output(out, "sql", "suite_report.json", "suite")
    assert "Audit record:" in done.stdout and "keep audit-record.salt" in done.stdout
    assert not list((out / "cases").glob("*/audit-record*"))  # one record, not one per case
    assert not [m for m in SECRETS if m in (out / RECORD_JSON).read_text("utf-8")]


def test_the_sql_check_command_writes_a_record(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite")
    reference = tmp_path / "ref.sql"
    candidate = tmp_path / "cand.sql"
    reference.write_text("SELECT COUNT(*) FROM zz_secret_orders", encoding="utf-8")
    candidate.write_text("SELECT COUNT(zz_secret_amount) FROM zz_secret_orders", encoding="utf-8")
    out = tmp_path / "out"
    done = _cli(
        "sql", "check", "--database", str(database), "--reference", str(reference),
        "--candidate", str(candidate), "--max-attempts", "20", "--output-dir", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    _check_pack_output(out, "sql", "case_report.json", "case")
    assert "Audit record:" in done.stdout
    assert not [m for m in SECRETS if m in (out / RECORD_MARKDOWN).read_text("utf-8")]


def test_the_agents_command_writes_a_record(tmp_path: Path) -> None:
    out = tmp_path / "out"
    done = _cli(
        "agents", "run", "--trust-code",
        "--scenario", str(ROOT / "examples/agents/booking_scenario.py") + ":SCENARIO",
        "--agent-command", f'"{sys.executable}" "{ROOT / "examples/agents/demo_agent.py"}"',
        "--worlds", "fixed", "--trials", "1", "--output-dir", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    _check_pack_output(out, "mcp", "report.json", "scenario")


def test_the_data_command_writes_a_record(tmp_path: Path) -> None:
    pytest.importorskip("pandas")
    out = tmp_path / "out"
    done = _cli(
        "data", "check", str(ROOT / "examples/data/quickstart/orders"),
        "--programs", str(ROOT / "examples/data/quickstart/programs.jsonl"),
        "--trust-code", "--attempts", "40", "--reuse", "20", "--output", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    _check_pack_output(out, "data", "report.json", "suite")


def test_the_research_command_writes_a_record(tmp_path: Path) -> None:
    out = tmp_path / "out"
    done = _cli(
        "research", "check", str(ROOT / "examples/research/corpus"),
        "--task", str(ROOT / "examples/research/task.json"),
        "--stand-in", "credulous", "--depth", "1", "--output", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    _check_pack_output(out, "research", "report.json", "case")
    assert "Audit record:" in done.stdout
