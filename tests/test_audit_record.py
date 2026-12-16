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
from isitright.core.evidence import AuditReport, DivergenceStatus
from isitright.core.record import (
    NOT_RECORDED,
    RECORD_JSON,
    RECORD_MARKDOWN,
    RECORD_SALT,
    AuditRecord,
    ComparisonSettings,
    Pack,
    build_record,
    commitment_value,
    load_record,
    publish_record,
    read_salt,
    record_json,
    record_line,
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
    assert set(record.comparison.listed()) <= {
        "columns", "ordering", "float_mode", "float_relative_tolerance",
        "float_absolute_tolerance", "numeric_policy", "column_vectors", "null_as_zero",
        "nan_as_zero", "booleans_as_numbers", "rows_as_set", "vector_tolerance", "vector_sort",
        "empty_results_ignore_columns",
    }  # fmt: skip
    assert record.comparison.columns == "positional"
    listed = record.comparison.listed()
    assert "order_keys" not in listed and "collation_unknown" not in listed


def test_settings_the_cases_disagree_on_are_left_out(report: AuditReport) -> None:
    changed = report.model_copy(deep=True)
    changed.cases[0].comparison_policy["numeric_policy"] = "by_value"
    assert "numeric_policy" in build_record(report, SALT).comparison.listed()
    assert "numeric_policy" not in build_record(changed, SALT).comparison.listed()


def test_an_engine_or_pack_name_with_odd_characters_is_not_copied(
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
    assert "Attempts made per case:" in page
    assert "not necessarily the budget that was configured" in page
    assert "Shared comparison settings only" in page
    assert "not disabled and not at its default" in page
    assert "no explicit per-case outcomes. However, aggregate counts may reveal" in page
    assert "not signed" in page and "not the time" in page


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


# --- review of the record: the model is closed ----------------------------------------------------


def _record_data(report: AuditReport) -> dict[str, Any]:
    return build_record(report, SALT, created=date(2026, 12, 15)).model_dump(
        mode="json", exclude_none=True
    )


def test_a_pack_name_that_is_valid_but_unknown_is_recorded_as_other(report: AuditReport) -> None:
    for name in ("privateproject", "orders", "sql2"):
        odd = report.model_copy(update={"pack": name})
        assert build_record(odd, SALT).pack.value == "other"
    data = _record_data(report)
    for name in ("private_project", "privateproject", "SQL"):
        with pytest.raises(ValidationError):
            AuditRecord.model_validate({**data, "pack": name})


def test_the_packs_a_record_names_are_the_packs_there_are(report: AuditReport) -> None:
    assert {p.value for p in Pack} == {"sql", "mcp", "data", "research", "other"}
    assert build_record(report, SALT).pack is Pack.SQL


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("numeric_policy", "customer_name"),
        ("columns", "orders_by_customer"),
        ("ordering", "private"),
        ("float_mode", "acme"),
        ("vector_sort", "zzprivate"),
        ("column_vectors", "yes"),
        ("rows_as_set", 1),
        ("float_absolute_tolerance", "0.1"),
        ("float_relative_tolerance", -1.0),
        ("float_absolute_tolerance", float("nan")),
        ("float_relative_tolerance", float("inf")),
    ],
)
def test_a_private_string_in_a_recognized_setting_is_not_disclosed(
    report: AuditReport, setting: str, value: Any
) -> None:
    changed = report.model_copy(deep=True)
    for case in changed.cases:
        case.comparison_policy[setting] = value
    record = build_record(changed, SALT)
    assert setting not in record.comparison.listed()
    text = record_json(record) + render_markdown(record)
    if isinstance(value, str):
        assert value not in text


def test_a_permitted_value_of_a_setting_is_listed(report: AuditReport) -> None:
    changed = report.model_copy(deep=True)
    for case in changed.cases:
        case.comparison_policy.update(
            {"numeric_policy": "by_value", "float_absolute_tolerance": 0.01, "column_vectors": True}
        )
    listed = build_record(changed, SALT).comparison.listed()
    assert listed["numeric_policy"] == "by_value" and listed["float_absolute_tolerance"] == 0.01
    assert listed["column_vectors"] is True


def test_an_arbitrary_comparison_key_or_value_in_a_loaded_record_is_rejected(
    report: AuditReport,
) -> None:
    data = _record_data(report)
    for comparison in (
        {"customer": "acme"},
        {"numeric_policy": "customer_name"},
        {"columns": ["a"]},
        {"float_absolute_tolerance": -1},
        {"column_vectors": "true"},
    ):
        with pytest.raises(ValidationError):
            AuditRecord.model_validate({**data, "comparison": comparison})


def test_the_values_of_the_settings_are_those_of_the_sql_pack() -> None:
    """The record is pack-neutral and lists the values itself; this keeps them from drifting."""
    from typing import get_args

    from isitright.packs.sql.models import (
        ColumnComparisonPolicy,
        FloatComparisonMode,
        NumericPolicy,
        OrderingPolicy,
        VectorSort,
        VectorTolerance,
    )

    def values(name: str) -> set[str]:
        annotation = ComparisonSettings.model_fields[name].annotation
        return {a for a in get_args(annotation) if isinstance(a, str)} or {
            a for arg in get_args(annotation) for a in get_args(arg) if isinstance(a, str)
        }

    for name, enum in (
        ("columns", ColumnComparisonPolicy),
        ("ordering", OrderingPolicy),
        ("float_mode", FloatComparisonMode),
        ("numeric_policy", NumericPolicy),
        ("vector_tolerance", VectorTolerance),
        ("vector_sort", VectorSort),
    ):
        assert values(name) == {member.value for member in enum}, name


def test_a_record_whose_numbers_disagree_is_rejected(report: AuditReport) -> None:
    data = _record_data(report)
    assert data["cases_audited"] >= 1
    broken = [
        {**data, "cases_audited": data["cases_audited"] + 1},
        {
            **data,
            "outcomes": {**data["outcomes"], "no_verdict": data["outcomes"]["no_verdict"] + 1},
        },
        {**data, "share_without_counterexample_percent": 99.9},
        {**data, "share_without_counterexample_percent": None},
        {**data, "attempts_per_case": {"minimum": 5, "maximum": 4}},
    ]
    for candidate in broken:
        with pytest.raises(ValidationError):
            AuditRecord.model_validate(candidate)
    empty = {
        **data,
        "cases_audited": 0,
        "outcomes": dict.fromkeys(data["outcomes"], 0),
        "share_without_counterexample_percent": None,
    }
    with pytest.raises(ValidationError, match="no attempts"):
        AuditRecord.model_validate({**empty, "attempts_per_case": {"minimum": 0, "maximum": 1}})
    with pytest.raises(ValidationError):
        AuditRecord.model_validate({**empty, "share_without_counterexample_percent": 0.0})
    empty.pop("attempts_per_case", None)
    assert AuditRecord.model_validate(empty).cases_audited == 0


def test_all_five_outcomes_are_counted(report: AuditReport) -> None:
    template = report.cases[0]
    statuses = [
        DivergenceStatus.NOT_FOUND_WITHIN_BUDGET,
        DivergenceStatus.NOT_FOUND_WITHIN_BUDGET,
        DivergenceStatus.COUNTEREXAMPLE_FOUND,
        DivergenceStatus.OBSERVED_FAILURE,
        DivergenceStatus.INCONCLUSIVE,
        DivergenceStatus.INCONCLUSIVE,
        DivergenceStatus.INCONCLUSIVE,
        DivergenceStatus.UNSUPPORTED,
    ]
    cases = [
        template.model_copy(update={"case_id": f"s{i}", "divergence_status": status})
        for i, status in enumerate(statuses)
    ]
    synthetic = report.model_copy(update={"cases": cases})
    o = build_record(synthetic, SALT).outcomes
    assert (
        o.no_counterexample_found,
        o.counterexample_found,
        o.observed_failure,
        o.no_verdict,
        o.not_supported,
    ) == (2, 1, 1, 3, 1)
    assert build_record(synthetic, SALT).share_without_counterexample_percent == 25.0


# --- the schema says the same ---------------------------------------------------------------------


def _schema_errors(candidate: dict[str, Any]) -> list[str]:
    import jsonschema

    schema = json.loads((ROOT / "schemas" / "audit-record-1.schema.json").read_text("utf-8"))
    return [e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(candidate)]


def test_the_public_schema_accepts_a_record_and_rejects_anything_else(report: AuditReport) -> None:
    data = _record_data(report)
    assert _schema_errors(data) == []
    refused = {
        "an extra field": {**data, "case_ids": ["a"]},
        "an unknown pack": {**data, "pack": "private_project"},
        "an unknown comparison key": {**data, "comparison": {"customer": "acme"}},
        "a comparison value": {**data, "comparison": {"numeric_policy": "customer_name"}},
        "a negative tolerance": {**data, "comparison": {"float_absolute_tolerance": -1}},
        "another note": {**data, "note": "Something else entirely."},
        "another commitment text": {
            **data,
            "commitment": {**data["commitment"], "over": "the customer table"},
        },
        "an engine": {**data, "engine": "private_host"},
        "a malformed digest": {**data, "commitment": {**data["commitment"], "value": "abc"}},
    }
    for what, candidate in refused.items():
        assert _schema_errors(candidate), what


# --- publishing validates and regenerates ---------------------------------------------------------


def _source_with(tmp_path: Path, report: AuditReport) -> Path:
    source = tmp_path / "source"
    write_audit_record(report, source, created=date(2026, 12, 15))
    return source


def test_publish_never_copies_the_source_page(report: AuditReport, tmp_path: Path) -> None:
    source = _source_with(tmp_path, report)
    (source / RECORD_MARKDOWN).write_text("# private\nzz_secret_orders and zz-case-id-1", "utf-8")
    destination = tmp_path / ".isitright"
    publish_record(source, destination)
    page = (destination / RECORD_MARKDOWN).read_text("utf-8")
    assert "zz_secret_orders" not in page and "zz-case-id" not in page
    record = AuditRecord.model_validate_json((destination / RECORD_JSON).read_text("utf-8"))
    assert page == render_markdown(record)


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: d | {"case_ids": ["zz-case-id-1"]},
        lambda d: d | {"pack": "zz_secret_orders"},
        lambda d: d | {"comparison": {"unknown_setting": "x"}},
        lambda d: d | {"comparison": {"numeric_policy": "zz_secret_value"}},
        lambda d: d | {"note": "zz secret question"},
        lambda d: d | {"engine": "zz_missing_table"},
        lambda d: d | {"commitment": {**d["commitment"], "over": "zz secret question"}},
    ],
    ids=[
        "extra field",
        "pack",
        "comparison key",
        "comparison value",
        "note",
        "engine",
        "commitment",
    ],
)
def test_publish_refuses_a_record_that_holds_something_else(
    report: AuditReport, tmp_path: Path, tamper: Any
) -> None:
    source = _source_with(tmp_path, report)
    data = tamper(json.loads((source / RECORD_JSON).read_text("utf-8")))
    (source / RECORD_JSON).write_text(json.dumps(data), "utf-8")
    destination = tmp_path / ".isitright"
    with pytest.raises(ValueError, match="is not a valid audit record") as error:
        publish_record(source, destination)
    assert "zz" not in str(error.value)  # the message names fields, not what they hold
    assert not destination.exists() or not list(destination.iterdir())
    done = _cli("record", "publish", str(source), str(destination))
    assert done.returncode == 2 and "zz" not in done.stdout + done.stderr


@pytest.mark.parametrize("content", ["not json at all", "[]", "{}", '{"pack": "sql"'])
def test_publish_refuses_a_source_that_is_not_json_of_a_record(
    report: AuditReport, tmp_path: Path, content: str
) -> None:
    source = _source_with(tmp_path, report)
    (source / RECORD_JSON).write_text(content, "utf-8")
    with pytest.raises(ValueError, match="is not a valid audit record"):
        publish_record(source, tmp_path / ".isitright")
    assert _cli("record", "publish", str(source), str(tmp_path / "out")).returncode == 2


def test_verify_reads_a_record_with_the_same_checks(written: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"pack": "zz_secret_orders"}), "utf-8")
    done = _cli(
        "record", "verify", str(bad), str(written / "suite_report.json"),
        "--salt-file", str(written / RECORD_SALT),
    )  # fmt: skip
    assert done.returncode == 2 and "zz_secret_orders" not in done.stdout + done.stderr


# --- the engine, the engine's meaning and the report format --------------------------------------


def test_a_single_check_records_its_engine_as_a_suite_does(report: AuditReport) -> None:
    from isitright.packs.sql.reports import case_audit

    case = report.cases[0].model_copy(deep=True)
    case.extensions = {"sql": {"execution_engine": "duckdb"}}
    assert case_audit(case).metadata == {"engine": "duckdb"}
    assert build_record(case_audit(case), SALT).engine == "duckdb"
    case.extensions = {}
    assert case_audit(case).metadata == {}


def test_a_duckdb_record_says_the_evidence_is_emulated(report: AuditReport) -> None:
    emulated = report.model_copy(update={"metadata": {"engine": "duckdb"}})
    page = render_markdown(build_record(emulated, SALT))
    assert "emulated evidence, not confirmed on the real engine" in page
    native = report.model_copy(update={"metadata": {"engine": "postgres"}})
    assert (
        "emulat" not in render_markdown(build_record(native, SALT)).lower().split("not recorded")[0]
    )


def _cases_file(tmp_path: Path) -> Path:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        "".join(json.dumps(c.model_dump(exclude_none=True)) + "\n" for c in _cases()),
        encoding="utf-8",
    )
    return cases


def test_a_markdown_only_suite_writes_no_json_report_and_says_it_cannot_be_verified(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "d.sqlite")
    out = tmp_path / "out"
    done = _cli(
        "sql", "suite", "--database", str(database), "--cases", str(_cases_file(tmp_path)),
        "--max-attempts", "10", "--format", "markdown", "--output-dir", str(out),
    )  # fmt: skip
    assert done.returncode in (0, 3), done.stdout + done.stderr
    assert not (out / "suite_report.json").exists()  # no extra private JSON is written
    assert (out / RECORD_JSON).is_file()
    assert "suite_report.json was not written" in done.stdout
    assert "cannot be verified later" in done.stdout


def test_a_markdown_only_check_without_a_finding_says_the_same(tmp_path: Path) -> None:
    database = _database(tmp_path / "d.sqlite")
    query = tmp_path / "q.sql"
    query.write_text("SELECT COUNT(*) FROM zz_secret_orders", encoding="utf-8")
    out = tmp_path / "out"
    done = _cli(
        "sql", "check", "--database", str(database), "--reference", str(query),
        "--candidate", str(query), "--max-attempts", "10", "--format", "markdown",
        "--output-dir", str(out),
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (out / "case_report.json").exists()
    assert "case_report.json was not written" in done.stdout


def test_the_line_stays_short_when_the_json_report_is_there(written: Path) -> None:
    line = record_line(written, "suite_report.json")
    assert "cannot be verified" not in line and line.startswith("Audit record:")
    assert "cannot be verified" in record_line(written, "no_such_report.json")


# --- the secret ----------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not apply a file mode")
def test_the_salt_is_readable_by_its_owner_only(report: AuditReport, tmp_path: Path) -> None:
    import os
    import stat

    write_audit_record(report, tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / RECORD_SALT).st_mode) == 0o600
    (tmp_path / RECORD_SALT).chmod(0o644)  # a salt from an earlier run
    write_audit_record(report, tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / RECORD_SALT).st_mode) == 0o600


def test_the_salt_is_created_private_and_complete(report: AuditReport, tmp_path: Path) -> None:
    write_audit_record(report, tmp_path)
    assert re.fullmatch(r"[0-9a-f]{64}\n", (tmp_path / RECORD_SALT).read_text("ascii"))


def test_isitright_ignores_a_salt_itself() -> None:
    lines = (ROOT / ".gitignore").read_text("utf-8").splitlines()
    assert "audit-record.salt" in [line.strip() for line in lines]


def test_the_guide_states_what_a_published_record_discloses() -> None:
    guide = (ROOT / "docs" / "guides" / "audit-record.md").read_text("utf-8")
    flat = " ".join(guide.split())
    assert "no explicit per-case outcomes. However, aggregate counts may reveal" in flat
    assert "Windows" in guide and "does not apply" in guide
    assert "shared settings only" in flat.lower()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not apply a file mode")
def test_an_existing_salt_file_is_made_private_before_the_new_secret_is_written(
    report: AuditReport, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat

    from isitright.core import record as record_module

    target = tmp_path / RECORD_SALT
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)
    seen: list[int] = []
    real_write = os.fdopen

    def watching(descriptor: int, *args: Any, **kwargs: Any) -> Any:
        seen.append(stat.S_IMODE(os.fstat(descriptor).st_mode))  # when the secret is about to go in
        return real_write(descriptor, *args, **kwargs)

    monkeypatch.setattr(record_module.os, "fdopen", watching)
    write_audit_record(report, tmp_path)
    assert seen == [0o600]


@pytest.mark.parametrize(
    "version", ["1customername", "1.2", "1.2.3-secret", "1.2.3+customer", "x.y.z"]
)
def test_a_version_is_a_version_and_not_any_text(report: AuditReport, version: str) -> None:
    with pytest.raises(ValidationError):
        build_record(report, SALT, version=version)


@pytest.mark.parametrize("version", ["0.9.0", "0.9.0.dev0", "1.0.0rc1", "1.2.3.post4", "0.10.12a3"])
def test_the_version_formats_of_the_project_are_accepted(report: AuditReport, version: str) -> None:
    assert build_record(report, SALT, version=version).isitright_version == version


def test_the_report_schema_versions_are_those_the_report_has() -> None:
    from typing import get_args

    from isitright.core.evidence import AuditReport as Report

    assert set(get_args(AuditRecord.model_fields["report_schema_version"].annotation)) == set(
        get_args(Report.model_fields["schema_version"].annotation)
    )


def test_a_comparison_setting_that_is_wrong_in_any_case_is_not_shared(report: AuditReport) -> None:
    changed = report.model_copy(deep=True)
    changed.cases[0].comparison_policy["rows_as_set"] = True
    changed.cases[1].comparison_policy["rows_as_set"] = 1  # equal to True in Python, but not a bool
    for case in changed.cases[2:]:
        case.comparison_policy["rows_as_set"] = True
    assert "rows_as_set" not in build_record(changed, SALT).comparison.listed()


def test_an_error_names_only_the_fields_the_model_has(report: AuditReport, tmp_path: Path) -> None:
    write_audit_record(report, tmp_path)
    data = json.loads((tmp_path / RECORD_JSON).read_text("utf-8"))
    data["comparison"]["confidential_customer_name"] = "x"
    data["confidential_top_level"] = "x"
    data["outcomes"]["confidential_outcome"] = 3
    (tmp_path / RECORD_JSON).write_text(json.dumps(data), "utf-8")
    with pytest.raises(ValueError, match="not a valid audit record") as error:
        load_record(tmp_path / RECORD_JSON)
    assert "confidential" not in str(error.value)
    assert "unrecognized" in str(error.value)
    with pytest.raises(ValueError) as published:
        publish_record(tmp_path, tmp_path / "out")
    assert "confidential" not in str(published.value)


def test_verify_does_not_print_the_inputs_of_a_report_that_is_not_valid(
    report: AuditReport, tmp_path: Path
) -> None:
    write_audit_record(report, tmp_path)
    broken = tmp_path / "report.json"
    broken.write_text(
        json.dumps({"cases": [{"case_id": "zz-private-id"}], "schema_version": "zz"}), "utf-8"
    )
    done = subprocess.run(
        [
            sys.executable, "-c", "from isitright.cli import app; app()", "record", "verify",
            str(tmp_path / RECORD_JSON), str(broken), "--salt-file", str(tmp_path / RECORD_SALT),
        ],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 2
    output = done.stdout + done.stderr
    assert "zz" not in output and "not a valid isitright report" in output
