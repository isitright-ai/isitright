# Proposed fixture: pending owner review
"""CI exit codes: a run that audited nothing is not a clean run, and the failure policy treats
equivalent evidence alike in every pack (N10: C1, C2, C3, C4, Q7).

Exit 0 is a clean run or no policy hit, 3 a policy hit, 4 an audit that checked no case.
"""

from __future__ import annotations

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
    FailOn,
    LiveFailOn,
    ci_exit_code,
    emulated_exclusion_notice,
    policy_triggered,
)
from tests.factories import make_case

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
