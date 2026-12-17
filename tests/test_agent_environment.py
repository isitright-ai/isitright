# Proposed fixture: pending owner review
"""An agent command sees a scrubbed environment: the allowlist, the run variables and --pass-env.

The agent here is a plain Python file that writes the names of every variable it received into its
run directory; it imports nothing from isitright, so what it sees does not depend on how the test
was started.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from isitright.cli import app
from isitright.packs.mcp.runner import (
    AGENT_ENVIRONMENT,
    COMMON_ENVIRONMENT,
    THREAD_LIMITS,
    WINDOWS_ENVIRONMENT,
    AgentsInputError,
    agent_environment,
    allowlist,
    run_agent,
)

RUN_VARIABLES = {
    "ISITRIGHT_MCP_CONFIG",
    "ISITRIGHT_TASK_FILE",
    "ISITRIGHT_RUN_DIR",
    "ISITRIGHT_WORLD",
}

DUMP = """\
import json, os
names = sorted(os.environ)
passed = {name: os.environ.get(name) for name in ("ISITRIGHT_TEST_PASSED",)}
target = os.environ.get("ISITRIGHT_TEST_DUMP") or os.path.join(
    os.environ["ISITRIGHT_RUN_DIR"], "env.json"
)
with open(target, "w") as handle:
    json.dump({"names": names, "passed": passed}, handle)
"""


def _norm(name: str) -> str:
    return name.upper() if sys.platform == "win32" else name


@functools.cache
def _set_by_the_interpreter() -> frozenset[str]:
    """Names this interpreter has when started with no inherited variable (the Microsoft Store
    build sets PYTHONUSERBASE in its own process): not inherited, so not the runner's doing."""
    # Windows writes shell caches under a literal %SystemDrive% folder of the working directory
    # when SYSTEMDRIVE is missing: keep both system variables, and run in a scratch folder.
    names = ("SYSTEMROOT", "SYSTEMDRIVE") if sys.platform == "win32" else ()
    minimal = {name: os.environ[name] for name in names if name in os.environ}
    shown = subprocess.run(
        [sys.executable, "-c", "import os; print('\\n'.join(os.environ))"],
        env=minimal,
        cwd=tempfile.gettempdir(),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return frozenset(_norm(n) for n in shown)


def _allowed(*extra: str) -> set[str]:
    names = (*AGENT_ENVIRONMENT, *THREAD_LIMITS, *RUN_VARIABLES, *extra)
    return {_norm(n) for n in names} | _set_by_the_interpreter()


def _dump_agent(tmp_path: Path) -> Path:
    script = tmp_path / "dump_env.py"
    script.write_text(DUMP, encoding="utf-8")
    return script


def _run(tmp_path: Path, pass_env: tuple[str, ...] = ()) -> dict[str, object]:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "task.txt").write_text("task", encoding="utf-8")
    (run_dir / "mcp.json").write_text("{}", encoding="utf-8")
    status, code = run_agent(
        [sys.executable, str(_dump_agent(tmp_path))],
        run_dir,
        run_dir / "mcp.json",
        run_dir / "task.txt",
        "w0",
        60,
        pass_env=pass_env,
    )
    assert (status, code) == ("COMPLETED", 0)
    data: dict[str, object] = json.loads((run_dir / "env.json").read_text(encoding="utf-8"))
    return data


@pytest.fixture
def planted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Variables a caller typically holds that the agent must not see unless passed."""
    monkeypatch.setenv("ISITRIGHT_TEST_SECRET", "must-not-leak")
    monkeypatch.setenv("SOME_PROVIDER_API_KEY", "must-not-leak")
    monkeypatch.setenv("ISITRIGHT_TEST_PASSED", "passed-value")
    monkeypatch.setenv("ISITRIGHT_SEED", "inherited isitright variables are not copied either")


def test_the_allowlist_is_the_documented_one_on_each_platform() -> None:
    """Widening the list is a change to review, not a side effect. The Windows names belong to
    Windows only."""
    assert set(COMMON_ENVIRONMENT) == {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE",
        "TERM", "TZ", "TMPDIR", "PYTHONPATH",
    }  # fmt: skip
    assert set(WINDOWS_ENVIRONMENT) == {
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
        "USERNAME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
    }  # fmt: skip
    assert set(allowlist("linux")) == set(allowlist("darwin")) == set(COMMON_ENVIRONMENT)
    assert set(allowlist("win32")) == set(COMMON_ENVIRONMENT) | set(WINDOWS_ENVIRONMENT)
    assert allowlist(sys.platform) == AGENT_ENVIRONMENT


@pytest.mark.usefixtures("planted")
def test_an_agent_sees_no_variable_beyond_the_allowlist(tmp_path: Path) -> None:
    data = _run(tmp_path)
    names = {_norm(n) for n in data["names"]}  # type: ignore[attr-defined]
    allowed = _allowed()
    assert names <= allowed, sorted(names - allowed)
    assert names >= RUN_VARIABLES
    for leaked in ("ISITRIGHT_TEST_SECRET", "SOME_PROVIDER_API_KEY", "ISITRIGHT_SEED"):
        assert leaked not in names
    assert data["passed"] == {"ISITRIGHT_TEST_PASSED": None}


@pytest.mark.usefixtures("planted")
def test_a_passed_variable_reaches_the_agent_and_nothing_else_does(tmp_path: Path) -> None:
    data = _run(tmp_path, pass_env=("ISITRIGHT_TEST_PASSED",))
    names = {_norm(n) for n in data["names"]}  # type: ignore[attr-defined]
    allowed = _allowed("ISITRIGHT_TEST_PASSED")
    assert names <= allowed, sorted(names - allowed)
    assert data["passed"] == {"ISITRIGHT_TEST_PASSED": "passed-value"}
    assert "ISITRIGHT_TEST_SECRET" not in names


def test_thread_limits_default_to_one_and_a_callers_value_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setenv("MKL_NUM_THREADS", "4")
    environment = agent_environment(())
    assert environment["OMP_NUM_THREADS"] == "1"
    assert environment["MKL_NUM_THREADS"] == "4"


def test_a_pass_env_name_that_is_not_set_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ISITRIGHT_TEST_UNSET", raising=False)
    monkeypatch.setenv("ISITRIGHT_TEST_EMPTY", "")
    with pytest.raises(AgentsInputError, match=r"ISITRIGHT_TEST_EMPTY, ISITRIGHT_TEST_UNSET"):
        agent_environment(("ISITRIGHT_TEST_UNSET", "ISITRIGHT_TEST_EMPTY"))


def test_agents_run_refuses_an_unset_pass_env_name_before_any_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ISITRIGHT_TEST_UNSET", raising=False)
    result = CliRunner().invoke(
        app,
        [
            "agents",
            "run",
            "--scenario",
            "examples/agents/booking_scenario.py:SCENARIO",
            "--agent-command",
            f"{sys.executable} {_dump_agent(tmp_path)}",
            "--output-dir",
            str(tmp_path / "out"),
            "--trust-code",
            "--pass-env",
            "ISITRIGHT_TEST_UNSET",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "--pass-env names variables that are not set: ISITRIGHT_TEST_UNSET" in result.output
    assert not (tmp_path / "out").exists()


@pytest.mark.usefixtures("planted")
def test_a_research_agent_command_sees_the_same_scrubbed_environment(tmp_path: Path) -> None:
    from isitright.core.mutations import World
    from isitright.packs.research.external import command_subject

    from .research_fixtures import audit

    research = audit()
    subject = command_subject(
        [sys.executable, str(_dump_agent(tmp_path))],
        research.task,
        research.stats,
        timeout=60,
        work_dir=tmp_path / "runs",
        pass_env=("ISITRIGHT_TEST_PASSED",),
    )
    subject.execute(World(research.state), 0)  # no report.json: a subject error, not our concern
    data = json.loads((tmp_path / "runs" / "run-0001" / "env.json").read_text(encoding="utf-8"))
    names = {_norm(n) for n in data["names"]}
    allowed = _allowed("ISITRIGHT_TEST_PASSED")
    assert names <= allowed, sorted(names - allowed)
    assert "SOME_PROVIDER_API_KEY" not in names
    assert data["passed"] == {"ISITRIGHT_TEST_PASSED": "passed-value"}


def test_research_pass_env_applies_only_to_an_agent_command(tmp_path: Path) -> None:
    from .research_fixtures import ROOT

    args = ["research", "check", str(ROOT / "corpus"), "--task", str(ROOT / "task.json")]
    result = CliRunner().invoke(
        app,
        [*args, "--output", str(tmp_path / "o"), "--stand-in", "careful", "--pass-env", "PATH"],
    )
    assert result.exit_code == 2, result.output
    assert "--pass-env applies to --agent-command only" in result.output
    assert not (tmp_path / "o").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the Windows names are inherited on Windows")
@pytest.mark.usefixtures("planted")
def test_windows_names_are_not_inherited_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APPDATA", "/somewhere/appdata")
    monkeypatch.setenv("SYSTEMROOT", "/somewhere/windows")
    names = set(_run(tmp_path)["names"])  # type: ignore[call-overload]
    assert "APPDATA" not in names and "SYSTEMROOT" not in names


@pytest.mark.skipif(sys.platform != "win32", reason="names are case-insensitive on Windows only")
def test_on_windows_a_passed_name_is_written_once_in_upper_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ISITRIGHT_TEST_PASSED", "passed-value")
    environment = agent_environment(("isitright_test_passed", "ISITRIGHT_TEST_PASSED"))
    keys = [k for k in environment if k.upper() == "ISITRIGHT_TEST_PASSED"]
    assert keys == ["ISITRIGHT_TEST_PASSED"]
    assert environment["ISITRIGHT_TEST_PASSED"] == "passed-value"


@pytest.mark.parametrize("name", sorted(RUN_VARIABLES))
def test_a_run_variable_cannot_be_passed(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "from the caller")
    with pytest.raises(AgentsInputError, match=f"variables isitright sets for each run: {name}"):
        agent_environment((name,))


@pytest.mark.usefixtures("planted")
def test_agents_run_passes_only_the_allowlist_and_the_named_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the command line: --pass-env reaches the agent, a planted secret does not."""
    dump = tmp_path / "seen.json"
    monkeypatch.setenv("ISITRIGHT_TEST_DUMP", str(dump))
    result = CliRunner().invoke(
        app,
        [
            "agents", "run", "--scenario", "examples/agents/booking_scenario.py:SCENARIO",
            "--agent-command", f'"{sys.executable}" "{_dump_agent(tmp_path)}"',
            "--output-dir", str(tmp_path / "out"), "--trust-code", "--worlds", "fixed",
            "--world", "original", "--trials", "1", "--timeout", "60",
            "--pass-env", "ISITRIGHT_TEST_PASSED", "--pass-env", "ISITRIGHT_TEST_DUMP",
        ],
    )  # fmt: skip
    assert result.exit_code in (0, 1), result.output  # the dump agent is no MCP agent
    data = json.loads(dump.read_text(encoding="utf-8"))
    names = {_norm(n) for n in data["names"]}
    allowed = _allowed("ISITRIGHT_TEST_PASSED", "ISITRIGHT_TEST_DUMP")
    assert names <= allowed, sorted(names - allowed)
    assert "SOME_PROVIDER_API_KEY" not in names and "ISITRIGHT_TEST_SECRET" not in names
    assert data["passed"] == {"ISITRIGHT_TEST_PASSED": "passed-value"}


@pytest.mark.usefixtures("planted")
def test_research_check_passes_only_the_allowlist_and_the_named_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .research_fixtures import ROOT

    dump = tmp_path / "seen.json"
    monkeypatch.setenv("ISITRIGHT_TEST_DUMP", str(dump))
    result = CliRunner().invoke(
        app,
        [
            "research", "check", str(ROOT / "corpus"), "--task", str(ROOT / "task.json"),
            "--output", str(tmp_path / "o"), "--trust-code", "--depth", "1", "--attempts", "1",
            "--no-minimize", "--timeout", "60",
            "--agent-command", f'"{sys.executable}" "{_dump_agent(tmp_path)}"',
            "--pass-env", "ISITRIGHT_TEST_PASSED", "--pass-env", "ISITRIGHT_TEST_DUMP",
        ],
    )  # fmt: skip
    assert dump.is_file(), result.output
    data = json.loads(dump.read_text(encoding="utf-8"))
    names = {_norm(n) for n in data["names"]}
    allowed = _allowed("ISITRIGHT_TEST_PASSED", "ISITRIGHT_TEST_DUMP")
    assert names <= allowed, sorted(names - allowed)
    assert "SOME_PROVIDER_API_KEY" not in names
    assert data["passed"] == {"ISITRIGHT_TEST_PASSED": "passed-value"}


@pytest.mark.parametrize("subject", ["--agent", "--recorded-run"])
def test_research_pass_env_is_refused_with_an_agent_as_code_or_a_recorded_run(
    tmp_path: Path, subject: str
) -> None:
    from .research_fixtures import ROOT

    value = "my_agent.py:make" if subject == "--agent" else str(ROOT / "task.json")
    result = CliRunner().invoke(
        app,
        [
            "research", "check", str(ROOT / "corpus"), "--task", str(ROOT / "task.json"),
            "--output", str(tmp_path / "o"), subject, value, "--trust-code", "--pass-env", "PATH",
        ],
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    assert "--pass-env applies to --agent-command only" in result.output
    assert not (tmp_path / "o").exists()


@pytest.mark.parametrize("value", [None, ""])
def test_research_check_refuses_an_unset_or_empty_pass_env_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    from .research_fixtures import ROOT

    if value is None:
        monkeypatch.delenv("ISITRIGHT_TEST_UNSET", raising=False)
    else:
        monkeypatch.setenv("ISITRIGHT_TEST_UNSET", value)
    result = CliRunner().invoke(
        app,
        [
            "research", "check", str(ROOT / "corpus"), "--task", str(ROOT / "task.json"),
            "--output", str(tmp_path / "o"), "--trust-code",
            "--agent-command", f'"{sys.executable}" "{_dump_agent(tmp_path)}"',
            "--pass-env", "ISITRIGHT_TEST_UNSET",
        ],
    )  # fmt: skip
    assert result.exit_code == 2, result.output
    assert "--pass-env names variables that are not set: ISITRIGHT_TEST_UNSET" in result.output
    assert not (tmp_path / "o").exists()
