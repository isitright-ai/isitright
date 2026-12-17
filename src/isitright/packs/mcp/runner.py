"""Start an agent command against one served world and read back what it left.

The agent is any command that accepts an MCP configuration. For each run the runner creates a run
directory, writes ``mcp.json`` (the standard ``mcpServers`` format) pointing at
``python -m isitright.packs.mcp.serve`` for that world, writes ``task.txt``, and starts the command
with ``{mcp_config}``, ``{task_file}`` and ``{run_dir}`` substituted into its arguments and exported
as ``ISITRIGHT_MCP_CONFIG``, ``ISITRIGHT_TASK_FILE`` and ``ISITRIGHT_RUN_DIR``. The agent's own MCP
client launches the server, so the server process owns the state and writes the files read here.
Process-tree kill on timeout is preserved from the earlier runner.

The agent gets a scrubbed environment (`agent_environment`): the variables of `AGENT_ENVIRONMENT`
that are set, the thread limits, the names given with ``--pass-env`` and the run variables above.
Nothing else is inherited, so a credential held in a variable (a model API key) reaches the agent
only when it is passed by name. The agent still starts in the launch directory, with the caller's
files and network, so it can reach credentials kept in files, credential stores or services the
account can use: this is not a sandbox.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from isitright.core.subjects import Cost, RunRecord, RunStatus
from isitright.packs.mcp.model import INVALID_WORLD_FILE, ServiceState, TraceDict

KILL_GRACE_SECONDS = 10


class AgentsInputError(ValueError):
    """The request cannot be run: missing consent, missing dependency or an unusable command."""


def split_command(command: str) -> list[str]:
    tokens = shlex.split(command, posix=os.name != "nt")
    if os.name == "nt":
        tokens = [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'" else t for t in tokens]
    if not tokens:
        raise AgentsInputError("the agent command is empty")
    if "/" in tokens[0]:
        # Windows cannot start a relative executable written with forward slashes.
        tokens[0] = os.path.normpath(tokens[0])
    return tokens


def harness_identity(argv: list[str]) -> tuple[str | None, str | None]:
    """Name and content-hash version of the agent program, if the command runs a ``.py`` file."""
    for token in argv[1:]:
        path = Path(token)
        if token.endswith(".py") and path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
            return path.stem, f"sha256:{digest}"
    return None, None


THREAD_LIMITS = {
    name: "1" for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
}
"""Numeric libraries allocate buffers for every thread when they are imported. Several agent
processes at once, each with an MCP server that imports one (tau2 does), could not start on a small
machine ("OpenBLAS: memory allocation failed"). Agents and servers inherit one thread each; a value
already in the environment wins."""

COMMON_ENVIRONMENT = (
    # What a process needs to start, find its programs and its user's files, and read text.
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TERM",
    "TZ", "TMPDIR",
    # The MCP server the agent starts is this interpreter running isitright: it must import the
    # same isitright as the audit.
    "PYTHONPATH",
)  # fmt: skip
"""Variables an agent command inherits on every platform, when they are set."""

WINDOWS_ENVIRONMENT = (
    # The system folders, program lookup, temporary and per-user folders.
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
    "USERNAME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE", "OS",
)  # fmt: skip
"""Variables an agent command also inherits on Windows, when they are set."""


def allowlist(platform: str = sys.platform) -> tuple[str, ...]:
    """The variables an agent command inherits on ``platform``. No credential variable: anything
    else, a model API key included, reaches the agent only when named with ``--pass-env``."""
    return COMMON_ENVIRONMENT + WINDOWS_ENVIRONMENT if platform == "win32" else COMMON_ENVIRONMENT


AGENT_ENVIRONMENT = allowlist()
"""The allowlist of this platform."""

RUN_VARIABLES = (
    "ISITRIGHT_MCP_CONFIG",
    "ISITRIGHT_TASK_FILE",
    "ISITRIGHT_RUN_DIR",
    "ISITRIGHT_WORLD",
)
"""Set by the runner for each run; never taken from the caller."""


def agent_environment(pass_env: tuple[str, ...] | list[str]) -> dict[str, str]:
    """The environment an agent command starts with, before the run variables are added.

    Raises `AgentsInputError` when a name in ``pass_env`` is not set (or set to an empty value), so
    a missing key is reported before any run rather than as a failing agent, and when it names a
    run variable, which the runner sets itself. On Windows names are case-insensitive: each is
    written once, in upper case.
    """
    windows = sys.platform == "win32"
    names = list(dict.fromkeys(n.upper() if windows else n for n in pass_env))
    owned = sorted(n for n in names if n in RUN_VARIABLES)
    if owned:
        raise AgentsInputError(
            f"--pass-env names variables isitright sets for each run: {', '.join(owned)}"
        )
    missing = sorted(n for n in names if not os.environ.get(n))
    if missing:
        raise AgentsInputError(f"--pass-env names variables that are not set: {', '.join(missing)}")
    if windows:  # os.environ holds upper-case names there
        wanted = {name.upper() for name in AGENT_ENVIRONMENT}
        inherited = {k.upper(): v for k, v in os.environ.items() if k.upper() in wanted}
    else:
        inherited = {k: os.environ[k] for k in AGENT_ENVIRONMENT if k in os.environ}
    threads = {name: os.environ.get(name) or value for name, value in THREAD_LIMITS.items()}
    return {**inherited, **threads, **{name: os.environ[name] for name in names}}


def read_transcript(run_dir: Path, harness: tuple[str | None, str | None]) -> dict[str, Any]:
    """What the agent's ``transcript.json`` says about the stack under test and its usage.

    Absent or unreadable transcripts give an empty result: not every agent writes one, and a
    crashed agent may leave none. ``cost`` in a usage entry is the money that call used, in the
    agent's own unit (simulated for scripted agents).
    """
    path = run_dir / "transcript.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        subject = {
            "provider": str(data["provider"]),
            "model": str(data["model"]),
            "harness_name": harness[0],
            "harness_version": harness[1],
            "sdk_versions": {str(k): str(v) for k, v in (data.get("sdk_versions") or {}).items()},
            "settings": dict(data.get("settings") or {}),
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    usage = data.get("usage")
    stop = data.get("stop_reason")
    result: dict[str, Any] = {
        "subject": subject,
        "agent_stop_reason": stop if stop in ("final", "max_turns", "error") else None,
    }
    if isinstance(usage, list):
        try:
            result["model_calls"] = len(usage)
            result["input_tokens"] = sum(int(u["input_tokens"]) for u in usage)
            result["output_tokens"] = sum(int(u["output_tokens"]) for u in usage)
        except (KeyError, TypeError, ValueError):
            for key in ("model_calls", "input_tokens", "output_tokens"):
                result.pop(key, None)
        try:
            # Money counts as reported only when every usage entry states its cost.
            result["money"] = float(sum(float(u["cost"]) for u in usage))
        except (KeyError, TypeError, ValueError):
            result.pop("money", None)
    user = data.get("user_usage")
    if isinstance(user, list) and user:
        # The simulated user's calls are part of what the run cost, kept apart from the agent's.
        try:
            result["user_model_calls"] = len(user)
            result["user_input_tokens"] = sum(int(u["input_tokens"]) for u in user)
            result["user_output_tokens"] = sum(int(u["output_tokens"]) for u in user)
        except (KeyError, TypeError, ValueError):
            for key in ("user_model_calls", "user_input_tokens", "user_output_tokens"):
                result.pop(key, None)
        try:
            result["user_money"] = float(sum(float(u["cost"]) for u in user))
            if "money" in result:
                result["agent_money"] = result["money"]
                result["money"] = result["agent_money"] + result["user_money"]
        except (KeyError, TypeError, ValueError):
            pass
    return result


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """Stop the agent and everything it started, including its MCP server."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False
        )
    else:  # pragma: no cover - exercised on POSIX runners only
        import signal

        os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=KILL_GRACE_SECONDS)


def run_agent(
    argv: list[str],
    run_dir: Path,
    mcp_config: Path,
    task_file: Path,
    world_id: str,
    timeout: float,
    *,
    pass_env: tuple[str, ...] | list[str] = (),
) -> tuple[RunStatus, int | None]:
    substitutions = {
        "{mcp_config}": str(mcp_config),
        "{task_file}": str(task_file),
        "{run_dir}": str(run_dir),
    }
    resolved = []
    for token in argv:
        for key, value in substitutions.items():
            token = token.replace(key, value)
        resolved.append(token)
    environment = {
        **agent_environment(pass_env),
        "ISITRIGHT_MCP_CONFIG": str(mcp_config),
        "ISITRIGHT_TASK_FILE": str(task_file),
        "ISITRIGHT_RUN_DIR": str(run_dir),
        "ISITRIGHT_WORLD": world_id,
    }
    with (run_dir / "agent.log").open("wb") as log:
        try:
            process = subprocess.Popen(
                resolved,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=sys.platform != "win32",
            )
        except OSError as error:
            raise AgentsInputError(f"cannot start the agent command: {error}") from error
        try:
            code = process.wait(timeout=timeout)
            return ("COMPLETED" if code == 0 else "SUBJECT_ERROR"), process.returncode
        except subprocess.TimeoutExpired:
            _terminate(process)
            return "TIMEOUT", None


def write_mcp_config(
    run_dir: Path, scenario_ref: str, *, world_file: Path | None, fixed_id: str | None
) -> Path:
    arguments = [
        "-m",
        "isitright.packs.mcp.serve",
        "--scenario",
        scenario_ref,
        *(
            ["--world-file", str(world_file)]
            if world_file is not None
            else ["--fixed", str(fixed_id)]
        ),
        "--run-dir",
        str(run_dir),
        "--trust-code",
    ]
    path = run_dir / "mcp.json"
    path.write_text(
        json.dumps(
            {"mcpServers": {"isitright": {"command": sys.executable, "args": arguments}}}, indent=2
        ),
        encoding="utf-8",
    )
    return path


def record_mcp_config(path: Path, output_dir: Path, *, scenario_ref: str) -> None:
    """Rewrite ``mcp.json`` once the run is over, as a record that names no location of this host.

    While the agent runs, the file holds absolute paths so its MCP client can start the server from
    any working directory. Afterwards a path inside the output directory is written relative to it
    (the file is then valid wherever the output directory is copied), and the scenario is the
    reference as the user typed it. A path outside the output directory, and the interpreter in
    ``command``, are left as they are.
    """
    config = json.loads(path.read_text(encoding="utf-8"))
    server = config["mcpServers"]["isitright"]
    root = output_dir.resolve()
    rewritten: list[str] = []
    previous = ""
    for argument in server["args"]:
        if previous == "--scenario":
            rewritten.append(scenario_ref)
        elif Path(argument).is_absolute():
            try:
                rewritten.append(Path(argument).resolve().relative_to(root).as_posix())
            except (ValueError, OSError):
                rewritten.append(argument)
        else:
            rewritten.append(argument)
        previous = argument
    server["args"] = rewritten
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")


def read_state(path: Path) -> ServiceState:
    value: ServiceState = json.loads(path.read_text(encoding="utf-8"))
    return value


def read_trace(path: Path) -> list[TraceDict]:
    """Trace rows written by the serving process; a missing file means no tool was called."""
    if not path.is_file():
        return []
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return sorted(events, key=lambda e: int(e["index"]))


@dataclass
class AgentRun:
    """What one agent run left behind, before any judging."""

    record: RunRecord
    before: ServiceState
    after: ServiceState
    trace: list[TraceDict]
    extra: dict[str, Any]
    invalid_world: list[str] = field(default_factory=list)
    """Why a change during the run left an invalid world; empty when none did."""


def _invalid_world(run_dir: Path) -> list[str]:
    path = run_dir / INVALID_WORLD_FILE
    if not path.is_file():
        return []
    try:
        problems = [str(p) for p in json.loads(path.read_text(encoding="utf-8"))["problems"]]
    except (OSError, ValueError, KeyError, TypeError):
        problems = []
    return problems or [f"{INVALID_WORLD_FILE} is there but cannot be read"]


def collect(
    run_dir: Path,
    status: RunStatus,
    duration: float,
    harness: tuple[str | None, str | None],
    fallback_before: ServiceState,
) -> AgentRun:
    before_path = run_dir / "state_before.json"
    before = read_state(before_path) if before_path.is_file() else fallback_before
    after_path = run_dir / "state_after.json"
    after = read_state(after_path) if after_path.is_file() else before
    trace = read_trace(run_dir / "trace.jsonl")
    extra = read_transcript(run_dir, harness)
    cost = Cost(
        input_tokens=int(extra.get("input_tokens", 0)),
        output_tokens=int(extra.get("output_tokens", 0)),
        money=float(extra.get("money", 0.0)),
        seconds=duration,
    )
    record = RunRecord(
        status=status, trace=trace, final_state=after, cost=cost, run_dir=str(run_dir)
    )
    return AgentRun(record, before, after, trace, extra, _invalid_world(run_dir))
