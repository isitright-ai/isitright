# Proposed fixture: pending owner review
"""Evidence accounting regressions for N6 and N7."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from isitright.cli import app
from isitright.core.entities import CollectionSpec, EntitySchema, FieldSpec
from isitright.core.minimize import minimize_world
from isitright.core.mutations import World
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import Budget, derive_seed
from isitright.core.world import State
from isitright.packs.mcp import audit as mcp_audit
from isitright.packs.mcp.audit import ReportContext, build_report
from isitright.packs.mcp.model import McpScenario
from isitright.packs.mcp.runner import AgentsInputError
from tests.test_mcp_unit import MET, _results, booking  # noqa: F401
from tests.test_reports import _counterexample_case


def test_minimization_counts_each_attempt_once() -> None:
    schema = EntitySchema(
        collections=[
            CollectionSpec(name="items", key="id", fields=[FieldSpec(name="id", type="int")])
        ]
    )
    state = State({"items": ({"id": 1},)}, {"items": "id"})
    spec = WorldSpec(id="single", schema=schema, constraints=[])
    tried: list[int] = []

    def does_not_reproduce(world: World) -> bool:
        tried.append(world.state.size())
        return False

    result = minimize_world(spec, World(state), None, does_not_reproduce)

    assert tried == [0]
    assert result.attempts == 1


def test_agents_run_passes_the_requested_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[int] = []

    def capture(**kwargs: object) -> None:
        received.append(kwargs["seed"])  # type: ignore[arg-type]
        raise AgentsInputError("seed captured")

    monkeypatch.setattr(mcp_audit, "run_scenario", capture)
    result = CliRunner().invoke(
        app,
        ["agents", "run", "--scenario", "x:y", "--agent-command", "agent", "--seed", "37"],
    )
    assert received == [37]
    assert "seed captured" in result.output


def test_mcp_report_records_seed_for_fixed_worlds(
    booking: McpScenario,  # noqa: F811
    tmp_path: Path,
) -> None:
    report = build_report(
        booking,
        "x:y",
        "agent",
        1,
        _results(booking, {"*": MET}),
        {},
        Budget(),
        0.1,
        context=ReportContext(seed=37, settings={"trials": 1}),
    )
    assert report.metadata["seed"] == 37
    assert report.cases[0].search.seed == 37
    mcp_audit.write_report(report, tmp_path)
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["metadata"][
        "provenance"
    ]
    assert saved["seed"] == 37
    assert saved["config"]["trials"] == 1
    assert saved["python_version"] and saved["platform"] and saved["isitright_version"]


def test_mcp_nonzero_seed_survives_a_real_run(tmp_path_factory: pytest.TempPathFactory) -> None:
    from tests.test_mcp_e2e import BOTH, _run

    report, output = _run(tmp_path_factory, "careful", BOTH, seed=37)
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report.metadata["seed"] == 37
    assert saved["metadata"]["provenance"]["seed"] == 37
    assert saved["metadata"]["provenance"]["config"]["worlds"] == "fixed"
    assert saved["metadata"]["provenance"]["config"]["trials"] == 1
    assert saved["cases"][0]["search"]["seed"] == 37
    runs = saved["cases"][0]["extensions"]["mcp"]["runs"]
    assert runs[0]["seed"] == derive_seed(37, 0)
    assert [run["seed"] for run in runs] == [derive_seed(37, call) for call in range(len(runs))]
    assert len({run["seed"] for run in runs}) == len(runs)
    for run in runs:
        directory = output / run["run_dir"]
        assert directory.is_dir()
        assert (directory / "world.json").is_file()
        assert (directory / "task.txt").is_file()


def test_mcp_generated_worlds_record_the_requested_seed(tmp_path: Path) -> None:
    import subprocess
    import sys

    from tests.test_mcp_e2e import SCENARIO_REF

    command = subprocess.list2cmdline([sys.executable, "-c", "raise SystemExit(1)"])
    output = tmp_path / "out"
    mcp_audit.run_scenario(
        scenario_ref=SCENARIO_REF,
        agent_command=command,
        output_dir=output,
        worlds="generated",
        k=1,
        max_trials=1,
        trust_code=True,
        seed=37,
    )
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert saved["metadata"]["seed"] == 37
    assert saved["metadata"]["provenance"]["seed"] == 37
    assert saved["metadata"]["provenance"]["config"]["worlds"] == "generated"
    assert saved["cases"][0]["search"]["seed"] == 37
    runs = saved["cases"][0]["extensions"]["mcp"]["runs"]
    assert runs and [run["seed"] for run in runs] == [
        derive_seed(37, call) for call in range(len(runs))
    ]


def test_mcp_errored_run_names_files_it_wrote(tmp_path: Path) -> None:
    import subprocess
    import sys

    from tests.test_mcp_e2e import SCENARIO_REF, TRAP

    output = tmp_path / "out"
    command = subprocess.list2cmdline([sys.executable, "-c", "raise SystemExit(1)"])
    mcp_audit.run_scenario(
        scenario_ref=SCENARIO_REF,
        agent_command=command,
        output_dir=output,
        worlds="fixed",
        only=TRAP,
        k=1,
        max_trials=1,
        trust_code=True,
        seed=37,
    )
    saved = json.loads((output / "report.json").read_text(encoding="utf-8"))
    runs = saved["cases"][0]["extensions"]["mcp"]["runs"]
    assert runs and any(run["run_status"] != "COMPLETED" for run in runs)
    for run in runs:
        directory = output / run["run_dir"]
        assert directory.is_dir()
        assert (directory / "world.json").is_file()
        assert (directory / "task.txt").is_file()


def test_provenance_records_settings_and_runtime() -> None:
    import platform

    from isitright import __version__
    from isitright.core import evidence

    record = evidence.provenance(seed=37, config={"attempts": 5}, dependencies={"engine": "1"})
    assert record["seed"] == 37
    assert record["config"] == {"attempts": 5}
    assert record["dependencies"]["engine"] == "1"
    assert record["isitright_version"] == __version__
    assert record["python_version"] == platform.python_version()
    assert record["platform"] == platform.platform()


def test_data_writer_clears_stale_replay_when_no_artifact(tmp_path: Path) -> None:
    from isitright.packs.data.reports import build_report, write_report

    case = _counterexample_case("case", generated=False)
    case.pack = "data"
    case.findings[0].replay.artifact = "missing.json"
    case.findings[0].replay.command = "replay missing.json"
    case.findings[0].replay.artifact_sha256 = "old-digest"
    write_report(build_report([case], 0.0), tmp_path, {})
    payload = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    replay = payload["cases"][0]["findings"][0]["replay"]
    assert replay["artifact"] is None
    assert replay["command"] is None
    assert replay["artifact_sha256"] is None


def test_data_writer_records_digest_of_written_artifact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from isitright.packs.data import reports

    case = _counterexample_case("case", generated=False)
    case.pack = "data"
    finding = case.findings[0]
    finding.replay.artifact_sha256 = "stale"

    def write(path: Path, artifact: object) -> str:
        path.write_text("recorded", encoding="utf-8")
        return "written-digest"

    monkeypatch.setattr(reports, "check_artifact_world", lambda *args: None)
    monkeypatch.setattr(reports, "write_artifact", write)
    reports.write_report(
        reports.build_report([case], 0.0),
        tmp_path,
        {finding.finding_id: SimpleNamespace(world={})},
    )
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    replay = saved["cases"][0]["findings"][0]["replay"]
    assert replay["artifact_sha256"] == "written-digest"
    assert (tmp_path / replay["artifact"]).read_text(encoding="utf-8") == "recorded"


def test_live_data_markdown_shows_recorded_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    from tests.data_factories import make_task

    root = Path(__file__).parents[1]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join((str(root / "src"), str(root))))
    out = tmp_path / "out"
    task_dir = make_task(tmp_path / "orders")
    task_file = task_dir / "task.yaml"
    task_file.write_text(
        task_file.read_text(encoding="utf-8") + "max_rows: 500\n", encoding="utf-8"
    )
    result = CliRunner().invoke(
        app,
        [
            "data", "audit", str(task_dir),
            "--agent", "tests.data_agents:answer_only", "--output", str(out),
            "--trust-code", "--pass-env", "PYTHONPATH", "--baseline-runs", "2",
            "--max-trials", "3", "--max-worlds", "2", "--attempts", "40",
            "--agent-timeout", "123",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    payload = json.loads((out / "report.json").read_text(encoding="utf-8"))
    findings = payload["cases"][0]["findings"]
    assert findings
    provenance_record = payload["cases"][0]["extensions"]["data"]["provenance"]
    assert provenance_record["seed"] == 0
    assert provenance_record["config"]["live"]["baseline_runs"] == 2
    assert provenance_record["config"]["live"]["sprt"]["min_pairs"] == 2
    assert provenance_record["config"]["live"]["sprt"]["max_pairs"] == 3
    assert provenance_record["python_version"] and provenance_record["isitright_version"]
    assert provenance_record["config"]["agent"] == {
        "name": "tests.data_agents:answer_only",
        "timeout_seconds": 123.0,
        "pass_env": ["PYTHONPATH"],
    }
    assert provenance_record["config"]["audit"]["max_rows"] == 500
    assert str(root) not in json.dumps(provenance_record["config"]["agent"])
    markdown = (out / "report.md").read_text(encoding="utf-8")
    for finding in findings:
        answers = [run["answer"] for run in finding["divergence"]["agent_runs"]]
        gold = finding["divergence"]["gold_answer"]
        assert f"Gold answer: {gold!r}; agent answers: {answers!r}." in markdown


def test_sql_writer_records_runtime_provenance(tmp_path: Path) -> None:
    from isitright.packs.sql.audit import SqlAudit, SqlCase
    from isitright.packs.sql.models import CheckConfig
    from isitright.packs.sql.reports import write_case_report

    with SqlAudit(engine="sqlite", ddl="CREATE TABLE t (id INTEGER PRIMARY KEY);") as audit:
        case = audit.check(
            SqlCase("SELECT id FROM t", "SELECT id FROM t"), CheckConfig(seed=37, max_attempts=1)
        )
    write_case_report(case, tmp_path)
    report = json.loads((tmp_path / "case_report.json").read_text(encoding="utf-8"))
    saved = report["cases"][0]["extensions"]["sql"]["provenance"]
    assert saved["seed"] == 37
    assert saved["config"]["seed"] == 37
    assert saved["config"]["max_attempts"] == 1
    assert saved["python_version"] and saved["platform"] and saved["isitright_version"]
    assert "sqlite" in saved["dependencies"]["engine"]


def test_frozen_data_writer_records_runtime_provenance(tmp_path: Path) -> None:
    from isitright.packs.data.audit import AuditConfig, DataAudit
    from isitright.packs.data.reports import build_report, write_report
    from isitright.packs.data.task import load_task
    from tests.data_factories import CORRECT, make_task, program

    task = load_task(make_task(tmp_path / "task"))
    config = AuditConfig(seed=37, attempts=1, trust_code=True)
    with DataAudit(task, config) as audit:
        case = audit.check_frozen(program(CORRECT, "correct"))
        output = tmp_path / "out"
        write_report(build_report([case], 0.0), output, audit.artifacts)
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    saved = report["cases"][0]["extensions"]["data"]["provenance"]
    assert saved["seed"] == 37
    assert saved["config"]["attempts"] == 1
    assert saved["python_version"] and saved["platform"] and saved["isitright_version"]


def test_research_writer_records_runtime_provenance(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import write_outputs
    from tests.research_fixtures import run_stand_in

    audit, case = run_stand_in("careful", seed=37, attempts=1)
    write_outputs(tmp_path, case, audit.artifacts, audit.exports)
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    saved = report["cases"][0]["extensions"]["research"]["provenance"]
    assert saved["seed"] == 37
    assert saved["config"]["seed"] == 37
    assert saved["python_version"] and saved["platform"] and saved["isitright_version"]


def test_research_baseline_refusal_keeps_provenance(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import write_outputs
    from tests.research_fixtures import run_stand_in

    audit, case = run_stand_in("refusing", seed=37, attempts=1)
    assert case.extensions["research"]["mode"] == "baseline"
    write_outputs(tmp_path, case, audit.artifacts, audit.exports)
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    saved = report["cases"][0]["extensions"]["research"]["provenance"]
    assert saved["seed"] == 37


def test_research_provenance_records_resolved_paired_test() -> None:
    from tests.research_fixtures import run_stand_in

    _, case = run_stand_in(
        "mixed", seed=37, attempts=1, runs=2, max_pairs=3, allow_failing_baseline=True
    )
    settings = case.extensions["research"]["provenance"]["config"]
    assert settings["runs"] == 2
    assert settings["sprt"]["min_pairs"] == 3
    assert settings["sprt"]["max_pairs"] == 3


def test_unsupported_data_case_keeps_requested_seed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from isitright.packs.data import audit as data_audit
    from isitright.packs.data.audit import AuditConfig, AuditInputError
    from isitright.packs.data.cli import _check_task
    from tests.data_factories import CORRECT, program

    def unsupported(*args: object, **kwargs: object) -> None:
        raise AuditInputError("unsupported")

    monkeypatch.setattr(data_audit, "DataAudit", unsupported)
    cases, _ = _check_task(
        SimpleNamespace(id="task"), [program(CORRECT, "recorded")], AuditConfig(seed=37), tmp_path
    )
    case = cases[0]
    assert case.search.seed == 37
    assert case.extensions["data"]["provenance"]["seed"] == 37


def _sha256_of(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_sql_suite_report_names_artifacts_relative_to_the_suite_report(tmp_path: Path) -> None:
    from isitright.packs.sql.reports import write_suite_report
    from tests.factories import make_audit

    first = _counterexample_case("first", generated=False)
    second = _counterexample_case("second", generated=False)
    write_suite_report(make_audit(first, second), tmp_path)
    suite = json.loads((tmp_path / "suite_report.json").read_text(encoding="utf-8"))
    artifacts = []
    for case in suite["cases"]:
        replay = case["findings"][0]["replay"]
        artifact = tmp_path / replay["artifact"]
        assert artifact.is_file(), replay["artifact"]
        assert replay["artifact_sha256"] == _sha256_of(artifact)
        assert json.loads(artifact.read_text(encoding="utf-8"))["case_id"] == case["case_id"]
        artifacts.append(replay["artifact"])
    assert artifacts[0] != artifacts[1]
    assert all(name.startswith("cases/") for name in artifacts)
    for folder in sorted((tmp_path / "cases").iterdir()):
        case_report = json.loads((folder / "case_report.json").read_text(encoding="utf-8"))
        replay = case_report["cases"][0]["findings"][0]["replay"]
        assert replay["artifact"] == "replay.json"
        assert replay["artifact_sha256"] == _sha256_of(folder / "replay.json")


def test_artifact_digest_is_the_digest_of_the_file_bytes(tmp_path: Path) -> None:
    from isitright.packs.sql.reports import write_case_report

    write_case_report(_counterexample_case("one", generated=False), tmp_path)
    payload = json.loads((tmp_path / "case_report.json").read_text(encoding="utf-8"))
    replay = payload["cases"][0]["findings"][0]["replay"]
    data = (tmp_path / "replay.json").read_bytes()
    assert b"\r\n" not in data
    assert replay["artifact_sha256"] == _sha256_of(tmp_path / "replay.json")


def test_research_frozen_subject_records_one_run_and_no_paired_test() -> None:
    from dataclasses import replace

    from isitright.packs.research.audit import SubjectKind
    from tests.research_fixtures import STAND_INS, audit

    a = audit(seed=37)
    subject = a.stand_in(STAND_INS["careful"](a.task))
    live = a._provenance_config(replace(subject, stochastic=True), frozen=False)
    frozen = a._provenance_config(
        replace(subject, stochastic=True, kind=SubjectKind.FROZEN_ARTIFACT), frozen=True
    )
    assert live["runs"] == 4 and live["sprt"] is not None
    assert frozen["runs"] == 1 and frozen["sprt"] is None


def test_sql_writer_refuses_a_case_with_several_findings(tmp_path: Path) -> None:
    from isitright.packs.sql.reports import write_case_report, write_suite_report
    from tests.factories import make_audit

    case = _counterexample_case("many", generated=False)
    case.findings.append(case.findings[0].model_copy(update={"finding_id": "many:2"}))
    with pytest.raises(ValueError, match="one finding per case"):
        write_case_report(case, tmp_path / "case")
    with pytest.raises(ValueError, match="one finding per case"):
        write_suite_report(make_audit(case), tmp_path / "suite")
    assert not (tmp_path / "case").exists() and not (tmp_path / "suite").exists()


def test_live_data_agent_provenance_reads_only_the_subprocess_adapter() -> None:
    from isitright.packs.data.adapters import SubprocessAgent
    from isitright.packs.data.live import _agent_provenance

    class Custom:
        name = "custom"
        model = ""
        pass_env = ("API_KEY=secret",)
        timeout_seconds = 5

    class Broken(Custom):
        pass_env = None  # type: ignore[assignment]

    assert _agent_provenance(Custom()) == {  # type: ignore[arg-type]
        "name": "custom",
        "timeout_seconds": None,
        "pass_env": [],
    }
    assert _agent_provenance(Broken())["pass_env"] == []  # type: ignore[arg-type]
    known = SubprocessAgent("m:f", pass_env=("B", "A"), timeout_seconds=7.0, name="n")
    assert _agent_provenance(known) == {"name": "n", "timeout_seconds": 7.0, "pass_env": ["A", "B"]}


def test_agents_run_seed_help_states_the_seed_boundary() -> None:
    import typer.main

    group = typer.main.get_command(app)
    option = next(p for p in group.commands["agents"].commands["run"].params if p.name == "seed")  # type: ignore[attr-defined]
    assert option.help is not None
    assert "Not passed to the external agent" in option.help
