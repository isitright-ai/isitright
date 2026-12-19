# Proposed fixture: pending owner review
"""CI exit codes: a run that audited nothing is not a clean run, and the failure policy treats
equivalent evidence alike in every pack (N10: C1, C2, C3, C4, Q7).

Exit 0 is a clean run or no policy hit, 3 a policy hit, 4 an audit that checked no case.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from isitright.cli import EXIT_POLICY_TRIGGERED, app
from isitright.core.evidence import (
    EXIT_UNAUDITED,
    DivergenceStatus,
    EvidenceGrade,
    FailOn,
    LiveFailOn,
    ci_exit_code,
    emulated_exclusion_notice,
    policy_triggered,
)
from tests.factories import make_audit, make_case

runner = CliRunner()

VOLATILE = "SELECT random() FROM item"
PLAIN = "SELECT value FROM item"


def _database(path: Path) -> Path:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE item(value INTEGER)")
    connection.close()
    return path


def _cases(path: Path, *pairs: tuple[str, str]) -> Path:
    lines = [
        json.dumps({"case_id": f"q{i}", "reference_sql": ref, "candidate_sql": cand})
        for i, (ref, cand) in enumerate(pairs, start=1)
    ]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def _suite(tmp_path: Path, *pairs: tuple[str, str], extra: list[str] | None = None) -> Any:
    return runner.invoke(
        app,
        [
            "sql",
            "suite",
            "--database",
            str(_database(tmp_path / "db.sqlite")),
            "--cases",
            str(_cases(tmp_path / "cases.jsonl", *pairs)),
            "--max-attempts",
            "2",
            "--output-dir",
            str(tmp_path / "out"),
            *(extra or []),
        ],
    )


# --- C1: a suite or a check that audited no case ------------------------------------------------


@pytest.mark.parametrize("policy", ["none", "domain-counterexample", "any-counterexample"])
def test_a_suite_of_two_unsupported_cases_exits_4_under_every_policy(
    tmp_path: Path, policy: str
) -> None:
    result = _suite(tmp_path, (VOLATILE, VOLATILE), (VOLATILE, PLAIN), extra=["--fail-on", policy])
    assert result.exit_code == EXIT_UNAUDITED == 4, result.output
    assert "no case was audited" in result.output
    assert "--allow-unaudited" in result.output


def test_allow_unaudited_restores_the_previous_exit_code(tmp_path: Path) -> None:
    result = _suite(
        tmp_path,
        (VOLATILE, VOLATILE),
        (VOLATILE, PLAIN),
        extra=["--fail-on", "any-counterexample", "--allow-unaudited"],
    )
    assert result.exit_code == 0, result.output
    assert "2 unsupported" in result.output


def test_a_suite_with_one_audited_case_keeps_its_policy_result(tmp_path: Path) -> None:
    result = _suite(tmp_path, (PLAIN, PLAIN), (VOLATILE, VOLATILE))
    assert result.exit_code == 0, result.output
    assert "no case was audited" not in result.output


def test_an_empty_suite_is_unaudited(tmp_path: Path) -> None:
    result = _suite(tmp_path)
    assert result.exit_code == EXIT_UNAUDITED, result.output


def _check(tmp_path: Path, sql: str, *extra: str, engine: str = "sqlite") -> Any:
    tmp_path.mkdir(parents=True, exist_ok=True)
    reference = tmp_path / "ref.sql"
    reference.write_text(sql, encoding="utf-8")
    args = ["sql", "check", "--reference", str(reference), "--candidate", str(reference)]
    if engine == "sqlite":
        args += ["--database", str(_database(tmp_path / "db.sqlite"))]
    else:
        schema = tmp_path / "schema.sql"
        schema.write_text(
            "CREATE TABLE item(id INTEGER PRIMARY KEY, value INTEGER);", encoding="utf-8"
        )
        args += ["--engine", engine, "--schema", str(schema), "--no-verify-native"]
    return runner.invoke(
        app, [*args, "--max-attempts", "2", "--output-dir", str(tmp_path / "out"), *extra]
    )


def test_a_check_of_an_unsupported_query_exits_4(tmp_path: Path) -> None:
    refused = _check(tmp_path, VOLATILE)
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    assert "no case was audited" in refused.output


def test_a_check_with_the_override_exits_0(tmp_path: Path) -> None:
    result = _check(tmp_path, VOLATILE, "--allow-unaudited")
    assert result.exit_code == 0, result.output
    assert "Unsupported SQL" in result.output


# --- Q7: one rule on every engine ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("dialect", "valid", "unsupported"),
    [
        ("postgres", "SELECT value FROM item", "SELECT random() FROM item"),
        ("bigquery", "SELECT value FROM d.item", "SELECT RAND() FROM d.item"),
    ],
)
def test_an_unsupported_case_reports_its_own_configuration_and_nothing_a_case_before_it_ran(
    dialect: str, valid: str, unsupported: str
) -> None:
    """After a valid case, an unsupported one must not carry the executed SQL or the rewrite
    counts of the first, and records the caller's seed and ordering policy, not the defaults."""
    pytest.importorskip("duckdb")
    from isitright import CheckConfig
    from isitright.packs.sql import OrderingPolicy
    from isitright.packs.sql.audit import SqlAudit, SqlCase

    table = "d.item" if dialect == "bigquery" else "item"
    ddl = f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, value INTEGER)"
    if dialect == "bigquery":
        ddl = "CREATE TABLE d.item (id INT64, value INT64)"
    config = CheckConfig(seed=7, max_attempts=3, ordering_policy=OrderingPolicy.UNORDERED)
    with SqlAudit(engine="duckdb", dialect=dialect, ddl=ddl, verify_native=False) as audit:
        first = audit.check(SqlCase(valid, valid), config)
        second = audit.check(SqlCase(unsupported, unsupported), config)
        state = (audit._executed, audit._translation_notes_data)
    assert first.extensions["sql"]["executed_reference_sql"] != ""
    sql = second.extensions["sql"]
    assert second.divergence_status.value == "UNSUPPORTED"
    assert sql["executed_reference_sql"] == "" and sql["executed_candidate_sql"] == ""
    assert sql["translation_status"] == "NOT_RUN"
    assert "rewrites" not in sql and "integer_division" not in sql
    assert second.search.seed == 7
    assert sql["ordering_policy"] == "unordered"
    # the audit itself keeps nothing of the case before it
    assert state == (("", ""), {})


def test_an_unfilled_placeholder_after_a_filled_one_inherits_no_evidence_of_the_case_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second case fails while its template is filled, before anything of it is prepared:
    its report must hold nothing of the first (its template and parameters, the emulation
    artifacts and the native evidence a finding of the first case would have left)."""
    pytest.importorskip("duckdb")
    from isitright import CheckConfig
    from isitright.packs.sql.audit import SqlAudit
    from isitright.packs.sql.models import SuiteCase

    original = SqlAudit.check

    def leaves_evidence(self: Any, case: Any, config: Any = None, progress: Any = None) -> Any:
        report = original(self, case, config, progress)
        if "<A>" in case.reference_sql:  # as if the first case had found something
            self.emulation_artifacts = [{"stale": "artifact of the first case"}]
            self.unreconciled_native = [{"stale": "native evidence of the first case"}]
        return report

    monkeypatch.setattr(SqlAudit, "check", leaves_evidence)
    ddl = "CREATE TABLE item (id INTEGER PRIMARY KEY, value INTEGER)"
    cases = [
        SuiteCase(
            case_id="filled",
            reference_sql="SELECT value FROM item WHERE value = <A>",
            candidate_sql="SELECT value FROM item WHERE value = <A>",
            params={"A": "1"},
        ),
        SuiteCase(
            case_id="unfilled",
            reference_sql="SELECT value FROM item WHERE value = <B>",
            candidate_sql="SELECT value FROM item WHERE value = <B>",
        ),
    ]
    with SqlAudit(engine="duckdb", dialect="postgres", ddl=ddl, verify_native=False) as audit:
        suite = audit.check_suite(cases, CheckConfig(seed=5, max_attempts=3))
    by_id = {case.case_id: case for case in suite.cases}  # the suite ranks its cases
    first, second = by_id["filled"], by_id["unfilled"]
    assert first.extensions["sql"]["template"]["params"] == {"A": "1"}
    assert second.divergence_status.value == "UNSUPPORTED"
    assert "UNFILLED_PLACEHOLDER" in second.errors[0]["message"]
    sql = second.extensions["sql"]
    assert "template" not in sql
    assert sql["emulation_artifacts"] == [] and sql["emulation_artifact_count"] == 0
    assert "unreconciled_native_evidence" not in sql
    assert sql["executed_reference_sql"] == "" and sql["translation_status"] == "NOT_RUN"
    assert second.search.seed == 5


def test_a_volatile_query_gets_an_unsupported_report_on_a_non_sqlite_engine(
    tmp_path: Path,
) -> None:
    pytest.importorskip("duckdb")
    result = _check(tmp_path, VOLATILE, "--allow-unaudited", engine="duckdb")
    assert result.exit_code == 0, result.output
    assert "Unsupported SQL" in result.output and "random" in result.output.lower()
    report = json.loads((tmp_path / "out" / "case_report.json").read_text(encoding="utf-8"))
    report = report.get("cases", [report])[0]
    assert report["divergence_status"] == "UNSUPPORTED"
    assert report["errors"][0]["code"] == "UNSUPPORTED_SQL"
    default = _check(tmp_path / "default", VOLATILE, engine="duckdb")
    assert default.exit_code == EXIT_UNAUDITED, default.output


def test_a_malformed_input_stays_an_input_error(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "sql",
            "check",
            "--reference",
            str(tmp_path / "nope.sql"),
            "--candidate",
            str(tmp_path / "nope.sql"),
            "--database",
            str(tmp_path / "missing.sqlite"),
        ],
    )
    assert result.exit_code == 2


# --- C4: emulated findings --------------------------------------------------------------------


def _emulated_check(tmp_path: Path, *extra: str) -> Any:
    tmp_path.mkdir(parents=True, exist_ok=True)
    reference = tmp_path / "ref.sql"
    candidate = tmp_path / "cand.sql"
    reference.write_text("SELECT value FROM item", encoding="utf-8")
    candidate.write_text("SELECT value FROM item WHERE value > 0", encoding="utf-8")
    schema = tmp_path / "schema.sql"
    schema.write_text("CREATE TABLE item(id INTEGER PRIMARY KEY, value INTEGER);", encoding="utf-8")
    return runner.invoke(
        app,
        [
            "sql",
            "check",
            "--reference",
            str(reference),
            "--candidate",
            str(candidate),
            "--engine",
            "duckdb",
            "--schema",
            str(schema),
            "--no-verify-native",
            "--output-dir",
            str(tmp_path / "out"),
            *extra,
        ],
    )


def test_an_excluded_emulated_finding_is_announced_and_can_be_opted_in(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    default = _emulated_check(tmp_path / "a", "--fail-on", "any-counterexample")
    assert default.exit_code == 0, default.output
    assert "emulated" in default.output.lower() and "--fail-on-emulated" in default.output
    opted = _emulated_check(tmp_path / "b", "--fail-on", "any-counterexample", "--fail-on-emulated")
    assert opted.exit_code == EXIT_POLICY_TRIGGERED, opted.output
    silent = _emulated_check(tmp_path / "c")
    assert silent.exit_code == 0 and "--fail-on-emulated" not in silent.output


def test_the_domain_gate_names_an_emulated_domain_validated_finding_it_ignored() -> None:
    from isitright.core.evidence import ci_outcome, domain_gate_warning

    emulated = make_case(
        "e",
        DivergenceStatus.COUNTEREXAMPLE_FOUND,
        ("STRUCTURAL", "DOMAIN_VALIDATED"),
        execution_fidelity=EMULATED,
    )
    assert domain_gate_warning([emulated], FailOn.DOMAIN_COUNTEREXAMPLE) is None
    code, notes = ci_outcome([emulated], FailOn.DOMAIN_COUNTEREXAMPLE)
    assert code == 0 and len(notes) == 1 and "emulated" in notes[0]
    code, notes = ci_outcome([emulated], FailOn.DOMAIN_COUNTEREXAMPLE, include_emulated=True)
    assert code == EXIT_POLICY_TRIGGERED and notes == []
    verified = make_case(
        "v",
        DivergenceStatus.COUNTEREXAMPLE_FOUND,
        ("STRUCTURAL", "DOMAIN_VALIDATED"),
        execution_fidelity=VERIFIED,
    )
    assert ci_outcome([verified], FailOn.DOMAIN_COUNTEREXAMPLE) == (EXIT_POLICY_TRIGGERED, [])


# --- the table: pack by status by policy ---------------------------------------------------------

EMULATED = {"found_on": "EMULATED", "engine": "duckdb"}
VERIFIED = {"found_on": "EMULATED", "engine": "duckdb", "verified_on": "postgres 16"}

# (status, fidelity, policy, include_emulated) -> exit code of the shared decision
TABLE = [
    (DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, None, "any-counterexample", False, 0),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, None, "none", False, 0),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, None, "any-counterexample", False, 3),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, None, "rate-increase", False, 0),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, EMULATED, "any-counterexample", False, 0),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, EMULATED, "any-counterexample", True, 3),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, EMULATED, "none", True, 0),
    (DivergenceStatus.COUNTEREXAMPLE_FOUND, VERIFIED, "any-counterexample", False, 3),
    (DivergenceStatus.UNSUPPORTED, None, "any-counterexample", False, 4),
    (DivergenceStatus.INCONCLUSIVE, None, "any-counterexample", False, 4),
    (DivergenceStatus.UNSUPPORTED, None, "none", True, 4),
]


@pytest.mark.parametrize(("status", "fidelity", "policy", "include", "code"), TABLE)
def test_the_shared_decision_by_status_fidelity_and_policy(
    status: DivergenceStatus,
    fidelity: dict[str, str] | None,
    policy: str,
    include: bool,
    code: int,
) -> None:
    updates: dict[str, Any] = {}
    if fidelity is not None:
        updates["execution_fidelity"] = fidelity
    case = make_case("x", status, ("STRUCTURAL",), **updates)
    assert (
        ci_exit_code([case], LiveFailOn(policy), allow_unaudited=False, include_emulated=include)
        == code
    )


def test_one_unaudited_case_does_not_hide_a_policy_hit_and_zero_cases_are_unaudited() -> None:
    hit = make_case("a", DivergenceStatus.COUNTEREXAMPLE_FOUND)
    unsupported = make_case("b", DivergenceStatus.UNSUPPORTED)
    both = ci_exit_code([hit, unsupported], FailOn.ANY_COUNTEREXAMPLE, allow_unaudited=False)
    assert both == EXIT_POLICY_TRIGGERED
    assert ci_exit_code([], FailOn.NONE, allow_unaudited=False) == EXIT_UNAUDITED
    assert ci_exit_code([], FailOn.NONE, allow_unaudited=True) == 0


def test_the_emulated_notice_counts_what_the_policy_held_back() -> None:
    emulated = make_case(
        "e", DivergenceStatus.COUNTEREXAMPLE_FOUND, ("STRUCTURAL",), execution_fidelity=EMULATED
    )
    native = make_case("n", DivergenceStatus.COUNTEREXAMPLE_FOUND)
    notice = emulated_exclusion_notice([emulated, native], FailOn.ANY_COUNTEREXAMPLE, False)
    assert notice is not None and "1 emulated" in notice and "--fail-on-emulated" in notice
    assert emulated_exclusion_notice([emulated], FailOn.ANY_COUNTEREXAMPLE, True) is None
    assert emulated_exclusion_notice([emulated], FailOn.NONE, False) is None
    assert emulated_exclusion_notice([native], FailOn.ANY_COUNTEREXAMPLE, False) is None
    assert not policy_triggered(emulated, FailOn.ANY_COUNTEREXAMPLE)
    assert policy_triggered(emulated, FailOn.ANY_COUNTEREXAMPLE, include_emulated=True)


# --- the other packs ----------------------------------------------------------------------------


def test_a_data_check_that_checked_no_program_exits_4(tmp_path: Path) -> None:
    pytest.importorskip("pandas")
    from isitright.packs.data.programs import write_programs
    from tests.data_factories import CORRECT, make_task, program

    task = make_task(tmp_path / "bad")
    (task / "data" / "orders.csv").write_bytes(b"\xff\xfe\x00 not utf-8")
    programs = tmp_path / "p.jsonl"
    write_programs(programs, [program(CORRECT, "correct")])
    args = ["data", "check", str(task), "--programs", str(programs), "--trust-code"]
    refused = runner.invoke(app, [*args, "--output", str(tmp_path / "a"), "--attempts", "5"])
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    allowed = runner.invoke(
        app, [*args, "--output", str(tmp_path / "b"), "--attempts", "5", "--allow-unaudited"]
    )
    assert allowed.exit_code == 0, allowed.output


def test_a_research_check_whose_agent_never_ran_exits_4(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from tests.research_fixtures import ROOT

    command = f'"{sys.executable}" -c "import sys; sys.exit(1)"'
    args = [
        "research",
        "check",
        str(ROOT / "corpus"),
        "--task",
        str(ROOT / "task.json"),
        "--agent-command",
        command,
        "--trust-code",
        "--depth",
        "1",
        "--attempts",
        "2",
        "--no-minimize",
        "--timeout",
        "30",
    ]
    refused = runner.invoke(app, [*args, "--output", str(tmp_path / "a")])
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    allowed = runner.invoke(app, [*args, "--output", str(tmp_path / "b"), "--allow-unaudited"])
    assert allowed.exit_code == 0, allowed.output


def test_a_data_audit_whose_agent_never_produced_a_judged_run_exits_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pandas")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[1]))
    from tests.data_factories import make_task

    task = make_task(tmp_path / "orders")
    args = [
        "data",
        "audit",
        str(task),
        "--agent",
        "tests.data_agents:failing",
        "--trust-code",
        "--pass-env",
        "PYTHONPATH",
        "--baseline-runs",
        "1",
        "--max-trials",
        "1",
        "--max-worlds",
        "2",
        "--attempts",
        "8",
        "--max-runs",
        "6",
        "--allow-failing-baseline",
    ]
    refused = runner.invoke(app, [*args, "--output", str(tmp_path / "a")])
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    allowed = runner.invoke(app, [*args, "--output", str(tmp_path / "b"), "--allow-unaudited"])
    assert allowed.exit_code == 0, allowed.output


# --- agents run: its own exits are kept and now pinned ------------------------------------------


@pytest.mark.parametrize(
    ("status", "policy", "code"),
    [
        (DivergenceStatus.NOT_FOUND_WITHIN_BUDGET, "any-finding", 0),
        (DivergenceStatus.COUNTEREXAMPLE_FOUND, "none", 0),
        (DivergenceStatus.COUNTEREXAMPLE_FOUND, "any-finding", 3),
        (DivergenceStatus.UNSUPPORTED, "none", 2),
        (DivergenceStatus.INCONCLUSIVE, "none", 1),
    ],
)
def test_agents_run_exit_codes_by_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: DivergenceStatus,
    policy: str,
    code: int,
) -> None:
    from tests.factories import make_audit

    monkeypatch.setattr(
        "isitright.packs.mcp.audit.run_scenario",
        lambda **_: make_audit(make_case("c", status)),
    )
    result = runner.invoke(
        app,
        [
            "agents",
            "run",
            "--trust-code",
            "--scenario",
            "x:y",
            "--agent-command",
            "echo",
            "--output-dir",
            str(tmp_path / "o"),
            "--fail-on",
            policy,
        ],
    )
    assert result.exit_code == code, result.output


# --- the matrix through each command: pack by status by policy, the audit boundary mocked --------
#
# The shared decision above cannot see a command that forwards the wrong argument or overrides its
# result. These run each command and mock only the audit that produces the report, so no engine,
# warehouse connection or key is needed.


def _with_finding(
    case_id: str,
    status: DivergenceStatus,
    grade: EvidenceGrade | None,
    fidelity: dict[str, str] | None = None,
) -> Any:
    """A case whose one finding carries ``grade`` (None: an ungraded counterexample)."""
    base = make_case(case_id, DivergenceStatus.COUNTEREXAMPLE_FOUND)
    finding = base.findings[0].model_copy(
        update={"evidence_grade": grade, "divergence": {"reproducer_sql": "SELECT 1"}}
    )
    updates: dict[str, Any] = {"findings": [finding]}
    if fidelity is not None:
        updates["execution_fidelity"] = fidelity
    return make_case(case_id, status, **updates)


SQL_SETUPS = {
    "sqlite": ("sqlite", []),
    "postgres": ("postgres", ["--engine", "postgres"]),
    "duckdb": ("duckdb", ["--engine", "duckdb"]),
    "duckdb-bigquery": ("duckdb", ["--dialect", "bigquery"]),
    "duckdb-presto": ("duckdb", ["--dialect", "presto"]),
    "duckdb-trino": ("duckdb", ["--dialect", "trino"]),
}


def _sql_args(tmp_path: Path, setup: str, command: str) -> list[str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    kind, extra = SQL_SETUPS[setup]
    args = ["sql", command, *extra, "--output-dir", str(tmp_path / "out")]
    if kind == "sqlite":
        args += ["--database", str(_database(tmp_path / "db.sqlite"))]
    else:
        schema = tmp_path / "schema.sql"
        schema.write_text("CREATE TABLE item(id INTEGER PRIMARY KEY, value INTEGER);", "utf-8")
        args += ["--schema", str(schema)]
    if command == "check":
        sql = tmp_path / "q.sql"
        sql.write_text("SELECT value FROM item", encoding="utf-8")
        args += ["--reference", str(sql), "--candidate", str(sql)]
    else:
        args += ["--cases", str(_cases(tmp_path / "cases.jsonl", (PLAIN, PLAIN)))]
    return args


def _mock_sql(monkeypatch: pytest.MonkeyPatch, *cases: Any) -> None:
    """The audit, the report writers and the summary printer are replaced: they need a
    counterexample with a full divergence, and what is under test is the exit code."""
    monkeypatch.setattr("isitright.cli.check", lambda **_: cases[0])
    monkeypatch.setattr("isitright.cli.check_suite", lambda **_: make_audit(*cases))
    monkeypatch.setattr("isitright.cli.write_case_report", lambda *a, **k: [])
    monkeypatch.setattr("isitright.cli.write_suite_report", lambda *a, **k: [])
    monkeypatch.setattr("isitright.cli._print_case_summary", lambda *a, **k: None)


@pytest.mark.parametrize("setup", sorted(SQL_SETUPS))
@pytest.mark.parametrize("status", [DivergenceStatus.INCONCLUSIVE, DivergenceStatus.UNSUPPORTED])
def test_sql_check_that_audited_nothing_exits_4_on_every_engine_and_dialect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: str, status: DivergenceStatus
) -> None:
    _mock_sql(monkeypatch, make_case("c", status))
    refused = runner.invoke(app, _sql_args(tmp_path / "a", setup, "check"))
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    allowed = runner.invoke(app, [*_sql_args(tmp_path / "b", setup, "check"), "--allow-unaudited"])
    assert allowed.exit_code == 0, allowed.output


def test_sql_suite_of_unsupported_and_inconclusive_cases_exits_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = (
        make_case("u", DivergenceStatus.UNSUPPORTED),
        make_case("i", DivergenceStatus.INCONCLUSIVE),
    )
    _mock_sql(monkeypatch, *cases)
    refused = runner.invoke(app, _sql_args(tmp_path / "a", "sqlite", "suite"))
    assert refused.exit_code == EXIT_UNAUDITED, refused.output
    allowed = runner.invoke(
        app, [*_sql_args(tmp_path / "b", "sqlite", "suite"), "--allow-unaudited"]
    )
    assert allowed.exit_code == 0, allowed.output


@pytest.mark.parametrize("command", ["check", "suite"])
def test_an_eligible_policy_hit_keeps_exit_3_with_the_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    hit = _with_finding("hit", DivergenceStatus.COUNTEREXAMPLE_FOUND, None)
    _mock_sql(monkeypatch, hit, make_case("u", DivergenceStatus.UNSUPPORTED))
    args = [*_sql_args(tmp_path, "sqlite", command), "--fail-on", "any-counterexample"]
    assert runner.invoke(app, args).exit_code == EXIT_POLICY_TRIGGERED
    allowed = runner.invoke(app, [*args, "--allow-unaudited"])
    assert allowed.exit_code == EXIT_POLICY_TRIGGERED, allowed.output


@pytest.mark.parametrize("command", ["check", "suite"])
@pytest.mark.parametrize(
    ("fidelity", "policy", "opt_in", "code"),
    [
        (EMULATED, "any-counterexample", False, 0),
        (EMULATED, "any-counterexample", True, 3),
        (EMULATED, "none", True, 0),  # the opt-in alone selects no policy
        (EMULATED, "domain-counterexample", True, 0),  # the finding is not domain-validated
        (VERIFIED, "any-counterexample", False, 3),
        (VERIFIED, "none", False, 0),
    ],
)
def test_sql_emulated_findings_need_both_the_opt_in_and_a_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    fidelity: dict[str, str],
    policy: str,
    opt_in: bool,
    code: int,
) -> None:
    case = _with_finding("e", DivergenceStatus.COUNTEREXAMPLE_FOUND, None, fidelity)
    _mock_sql(monkeypatch, case)
    args = [*_sql_args(tmp_path, "duckdb", command), "--fail-on", policy]
    if opt_in:
        args.append("--fail-on-emulated")
    result = runner.invoke(app, args)
    assert result.exit_code == code, result.output
    held_back = code == 0 and policy == "any-counterexample" and fidelity is EMULATED
    assert ("--fail-on-emulated" in result.output) is (held_back and not opt_in)


LIVE_TABLE = [
    ("rate", "rate-increase", 3),
    ("rate", "observed-failure", 3),
    ("rate", "any-counterexample", 3),
    ("observed", "rate-increase", 0),
    ("observed", "any-counterexample", 0),
    ("observed", "observed-failure", 3),
    ("observed", "none", 0),
]


def _live_case(kind: str) -> Any:
    """A case with a decided rate increase, or with one observed failure and no decision (the
    two honest cases of tests/test_finding_grades.py, which the report model validates)."""
    from tests.test_finding_grades import _observed_case, _rate_case

    return _rate_case() if kind == "rate" else _observed_case()


@pytest.mark.parametrize(("kind", "policy", "code"), LIVE_TABLE)
def test_data_audit_by_grade_and_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    policy: str,
    code: int,
) -> None:
    pytest.importorskip("pandas")
    from tests.data_factories import make_task

    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[1]))
    monkeypatch.setattr("isitright.packs.data.live.run_live", lambda *a, **k: _live_case(kind))
    result = runner.invoke(
        app,
        [
            "data",
            "audit",
            str(make_task(tmp_path / "orders")),
            "--agent",
            "tests.data_agents:csv_agent",
            "--trust-code",
            "--pass-env",
            "PYTHONPATH",
            "--output",
            str(tmp_path / "out"),
            "--fail-on",
            policy,
        ],
    )
    assert result.exit_code == code, result.output


@pytest.mark.parametrize(("kind", "policy", "code"), LIVE_TABLE)
def test_research_check_by_grade_and_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    policy: str,
    code: int,
) -> None:
    from tests.research_fixtures import ROOT

    monkeypatch.setattr(
        "isitright.packs.research.audit.ResearchAudit.check", lambda self, subject: _live_case(kind)
    )
    # the writer needs a replay artifact for every finding; the exit code is what is under test
    monkeypatch.setattr("isitright.packs.research.replaying.write_outputs", lambda *a, **k: [])
    result = runner.invoke(
        app,
        [
            "research",
            "check",
            str(ROOT / "corpus"),
            "--task",
            str(ROOT / "task.json"),
            "--output",
            str(tmp_path / "out"),
            "--stand-in",
            "careful",
            "--depth",
            "1",
            "--fail-on",
            policy,
        ],
    )
    assert result.exit_code == code, result.output


@pytest.mark.parametrize(
    ("kind", "policy", "code"),
    [
        ("rate", "any-finding", 3),
        ("rate", "rate-increase", 3),
        ("rate", "observed-failure", 3),
        ("observed", "any-finding", 0),
        ("observed", "rate-increase", 0),
        ("observed", "observed-failure", 3),
        ("observed", "none", 0),
    ],
)
def test_agents_run_by_grade_and_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, policy: str, code: int
) -> None:
    monkeypatch.setattr(
        "isitright.packs.mcp.audit.run_scenario",
        lambda **_: make_audit(_live_case(kind)),
    )
    result = runner.invoke(
        app,
        [
            "agents",
            "run",
            "--trust-code",
            "--scenario",
            "x:y",
            "--agent-command",
            "echo",
            "--output-dir",
            str(tmp_path / "o"),
            "--fail-on",
            policy,
        ],
    )
    assert result.exit_code == code, result.output


# --- what the CLI says about DuckDB's emulation follows the verification records -----------------


NOT_VERIFIED_NOTES = {
    "failed": "the native comparison failed after the finding was re-executed",
    "unavailable": "no native host is configured",
}


def _emulated_case(
    case_id: str, kind: str, engine: str = "postgres 16", dialect: str = "postgres"
) -> Any:
    """An emulated counterexample whose finding carries the verification evidence of ``kind``:
    ``confirmed``, ``different`` (another kind of disagreement), ``failed`` (a native attempt that
    failed: ``NOT_VERIFIED``), ``unavailable`` (no native host: ``NOT_VERIFIED``) or ``none`` (no
    record at all)."""
    from isitright.core.evidence import FidelityRecord, VerificationRecord

    base = make_case(case_id, DivergenceStatus.COUNTEREXAMPLE_FOUND)
    record = None
    if kind == "confirmed":
        record = VerificationRecord(status="VERIFIED", engine=engine)
    elif kind == "different":
        record = VerificationRecord(status="DIFFERENT_CATEGORY", engine=engine)
    elif kind in NOT_VERIFIED_NOTES:
        record = VerificationRecord(status="NOT_VERIFIED", note=NOT_VERIFIED_NOTES[kind])
    fidelity = FidelityRecord(
        found_on="EMULATED",
        verified_on="NATIVE_ISOLATED" if kind == "confirmed" else None,
        verification=record,
    )
    divergence = {
        "generator": "boundary",
        "candidate_state": {"item": [{"id": 1}]},
        "reference_result": {"rows": []},
        "candidate_result": {"rows": []},
    }
    finding = base.findings[0].model_copy(update={"fidelity": fidelity, "divergence": divergence})
    return make_case(
        case_id,
        base.divergence_status,
        findings=[finding],
        execution_fidelity=fidelity,
        extensions={"sql": {"target_dialect": dialect}},
    )


NOT_CONFIRMED = ["failed", "unavailable", "none"]  # three origins, one meaning to the reader


@pytest.mark.parametrize("kind", NOT_CONFIRMED)
@pytest.mark.parametrize(
    ("dialect", "label", "hint"),
    [("postgres", "PostgreSQL", ""), ("bigquery", "BigQuery", " (use --confirm)")],
)
def test_a_finding_that_was_not_confirmed_says_so_whatever_the_reason(
    dialect: str, label: str, hint: str, kind: str
) -> None:
    from isitright.cli import _emulation_line

    line = _emulation_line([_emulated_case("c", kind, dialect=dialect)], dialect)
    assert f"1 finding(s) were not confirmed on {label}{hint}." in line
    assert "checked" not in line and "never" not in line  # no claim about an attempt


@pytest.mark.parametrize(
    ("dialect", "kinds", "says"),
    [
        ("postgres", ["confirmed"] * 2, "all 2 finding(s) were confirmed on PostgreSQL"),
        (
            "postgres",
            ["different"],
            "1 finding(s) were checked on PostgreSQL, which disagrees in a different way",
        ),
        (
            "postgres",
            ["confirmed", "failed", "unavailable", "none"],
            "1 finding(s) were confirmed on PostgreSQL and 3 were not confirmed there",
        ),
        (
            "postgres",
            ["confirmed", "different", "failed", "none"],
            "1 finding(s) were confirmed on PostgreSQL and 1 were checked there, which "
            "disagrees in a different way (not confirmed) and 2 were not confirmed there",
        ),
        ("bigquery", ["confirmed"], "all 1 finding(s) were confirmed on BigQuery"),
        (
            "bigquery",
            ["different", "unavailable"],
            "1 finding(s) were checked on BigQuery, which disagrees in a different way "
            "(not confirmed) and 1 were not confirmed there (use --confirm)",
        ),
    ],
)
def test_the_suite_emulation_line_counts_the_three_states(
    dialect: str, kinds: list[str], says: str
) -> None:
    from isitright.cli import _emulation_line

    cases = [_emulated_case(f"c{i}", kind, dialect=dialect) for i, kind in enumerate(kinds)]
    cases.append(make_case("n", DivergenceStatus.NOT_FOUND_WITHIN_BUDGET))
    line = _emulation_line(cases, dialect)
    assert says in line
    assert "not been checked" not in line and "never" not in line


@pytest.mark.parametrize("kind", NOT_CONFIRMED)
@pytest.mark.parametrize(
    ("dialect", "label", "hint"),
    [("postgres", "PostgreSQL", ""), ("bigquery", "BigQuery", " (use --confirm)")],
)
def test_a_single_check_does_not_claim_an_unconfirmed_finding_was_never_checked(
    capsys: pytest.CaptureFixture[str], dialect: str, label: str, hint: str, kind: str
) -> None:
    from isitright.cli import _print_case_summary

    _print_case_summary(_emulated_case("c", kind, dialect=dialect), Path("out"))
    out = capsys.readouterr().out
    assert f"this difference has not been confirmed on {label}" in out
    assert ("(use --confirm)" in out) is bool(hint)
    assert "not been checked" not in out and "Confirmed on" not in out


@pytest.mark.parametrize(
    ("dialect", "kind", "says"),
    [
        ("postgres", "confirmed", "Confirmed on postgres 16."),
        ("bigquery", "confirmed", "Confirmed on postgres 16 with the state inlined."),
        ("postgres", "different", "also disagrees on this world, but in another way"),
        ("bigquery", "different", "also disagrees on this world, but in another way"),
    ],
)
def test_a_single_check_keeps_confirmed_and_different_category_apart(
    capsys: pytest.CaptureFixture[str], dialect: str, kind: str, says: str
) -> None:
    from isitright.cli import _print_case_summary

    _print_case_summary(_emulated_case("c", kind, dialect=dialect), Path("out"))
    out = capsys.readouterr().out
    assert says in out and "has not been confirmed" not in out and "not been checked" not in out


def test_a_suite_with_no_finding_does_not_say_a_comparison_succeeded() -> None:
    from isitright.cli import _emulation_line

    audited = [make_case("n", DivergenceStatus.NOT_FOUND_WITHIN_BUDGET)]
    assert "no difference was found to check there" in _emulation_line(audited, "postgres")
    unaudited = [
        make_case("u", DivergenceStatus.UNSUPPORTED),
        make_case("i", DivergenceStatus.INCONCLUSIVE),
    ]
    line = _emulation_line(unaudited, "postgres")
    assert "no findings were available for native confirmation" in line
    assert "no difference was found" not in line
    assert "no findings were available" in _emulation_line([], "bigquery")


def test_an_unaudited_duckdb_suite_through_the_cli_does_not_claim_a_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_sql(
        monkeypatch,
        make_case("u", DivergenceStatus.UNSUPPORTED),
        make_case("i", DivergenceStatus.INCONCLUSIVE),
    )
    result = runner.invoke(app, _sql_args(tmp_path, "duckdb", "suite"))
    assert result.exit_code == EXIT_UNAUDITED, result.output
    assert "no findings were available for native confirmation" in result.output
    assert "no difference was found" not in result.output


def _verified_suite(tmp_path: Path, *extra: str) -> Any:
    tmp_path.mkdir(parents=True, exist_ok=True)
    schema = tmp_path / "schema.sql"
    schema.write_text("CREATE TABLE item(id INTEGER PRIMARY KEY, value INTEGER);", "utf-8")
    cases = _cases(
        tmp_path / "cases.jsonl",
        ("SELECT value FROM item", "SELECT value FROM item WHERE value > 0"),
    )
    return runner.invoke(
        app,
        [
            "sql",
            "suite",
            "--engine",
            "duckdb",
            "--schema",
            str(schema),
            "--cases",
            str(cases),
            "--max-attempts",
            "40",
            "--output-dir",
            str(tmp_path / "out"),
            *extra,
        ],
    )


@pytest.mark.bundled_postgres
@pytest.mark.skipif(
    not all(importlib.util.find_spec(name) for name in ("embedded_postgres", "psycopg", "duckdb")),
    reason="PostgreSQL not installed",
)
def test_a_finding_that_postgresql_confirmed_is_not_called_unchecked_and_fails_ci(
    tmp_path: Path,
) -> None:
    """A real run: DuckDB finds the difference and the bundled PostgreSQL confirms it. The summary
    says so, the exit code is 3 without any opt-in, and no line claims it was never checked."""
    suite = _verified_suite(tmp_path / "suite", "--fail-on", "any-counterexample")
    assert suite.exit_code == EXIT_POLICY_TRIGGERED, suite.output
    assert "were confirmed on PostgreSQL" in suite.output
    assert "not been checked" not in suite.output and "--fail-on-emulated" not in suite.output
    reference = tmp_path / "ref.sql"
    candidate = tmp_path / "cand.sql"
    reference.write_text("SELECT value FROM item", encoding="utf-8")
    candidate.write_text("SELECT value FROM item WHERE value > 0", encoding="utf-8")
    schema = tmp_path / "suite" / "schema.sql"
    single = runner.invoke(
        app,
        [
            "sql",
            "check",
            "--engine",
            "duckdb",
            "--schema",
            str(schema),
            "--reference",
            str(reference),
            "--candidate",
            str(candidate),
            "--output-dir",
            str(tmp_path / "single"),
            "--fail-on",
            "any-counterexample",
        ],
    )
    assert single.exit_code == EXIT_POLICY_TRIGGERED, single.output
    assert "Confirmed on" in single.output
    assert "has not been checked on PostgreSQL" not in single.output
