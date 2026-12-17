"""Subjects that are not built in: an agent command, an agent given as code, a recorded run.

An *agent command* is any program that can use an MCP server. For each run the audit writes a run
directory with ``world.json`` and ``stats.json``, an ``mcp.json`` that starts
``python -m isitright.packs.research.serve`` on that world, and ``task.txt`` with the question; it
starts the command with ``{mcp_config}``, ``{task_file}`` and ``{run_dir}`` substituted into its
arguments and exported as ``ISITRIGHT_MCP_CONFIG``, ``ISITRIGHT_TASK_FILE`` and
``ISITRIGHT_RUN_DIR``. The agent writes ``report.json`` (a `Report`) into the run directory and may
write ``transcript.json`` (provider, model, usage with token counts and an optional cost). The
serving process writes ``trace.jsonl``. A run without a ``report.json`` is a subject error.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import json
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any

from isitright.core.mutations import World
from isitright.packs.research.agents import Agent, ResearchTask
from isitright.packs.research.audit import Executor, Subject
from isitright.packs.research.retrieval import FrozenStats
from isitright.packs.research.runs import RecordedRun, Report, SubjectLabel


class ExternalError(ValueError):
    """The agent cannot be started or loaded: missing consent, a bad reference or command."""


_IMPORT_SUFFIXES = tuple(sorted(importlib.machinery.all_suffixes(), key=len, reverse=True))
"""File suffixes Python imports (``.py``, ``.pyc``, extension suffixes), longest first."""


def _module_name(filename: str) -> str | None:
    """The module a file of that name is imported as, or None: the longest import suffix is
    removed and the rest must be one identifier (``yaml.backup.py`` is no module)."""
    for suffix in _IMPORT_SUFFIXES:
        if filename.endswith(suffix):
            name = filename[: -len(suffix)]
            return name if name.isidentifier() else None
    return None


def _has_python(folder: Path) -> bool:
    return any(p.name.endswith(_IMPORT_SUFFIXES) and p.is_file() for p in folder.rglob("*"))


def _siblings(folder: Path, own: str) -> tuple[set[str], set[str]]:
    """What a file in ``folder`` can import from its folder: the module files and regular packages
    (with an ``__init__.py``) next to it, and the namespace packages next to it (folders without an
    ``__init__.py`` that hold Python code). A folder with no Python code in it is not a package of
    the file, so a module of that name stays the one the process has. Only folders whose names
    can be imported are searched for Python code."""
    modules, namespaces = set(), set()
    for entry in folder.iterdir():
        if entry.is_file():
            name = _module_name(entry.name)
            if name is not None:
                modules.add(name)
        elif entry.is_dir() and entry.name.isidentifier() and entry.name != "__pycache__":
            if (entry / "__init__.py").is_file():
                modules.add(entry.name)
            elif _has_python(entry):
                namespaces.add(entry.name)
    modules.discard(own)
    namespaces.discard(own)
    return modules, namespaces


def _top(name: str) -> str:
    return name.split(".", 1)[0]


def _refuse_shadowed_namespaces(namespaces: set[str], folder: Path) -> None:
    """A namespace package loses to a regular package or a module of the same name anywhere on
    ``sys.path``, whatever the order (Python's rule): refuse rather than load the other one."""
    elsewhere = [p for p in sys.path if Path(p or ".").resolve() != folder]
    for name in sorted(namespaces):
        spec = importlib.machinery.PathFinder.find_spec(name, elsewhere)
        if spec is not None and spec.origin not in (None, "namespace"):
            raise ImportError(
                f"the folder {name!r} next to the file has no __init__.py, so it is a namespace "
                f"package, and Python would import the package or module {name!r} from "
                f"{spec.origin} instead; add an __init__.py to {folder / name} or rename it"
            )


def _import(where: str, label: str) -> ModuleType:
    """A module by name, or a ``.py`` file by its path under a name no other file can have.

    Loading by path means a file named like an installed module (``json.py``) is the file, and two
    files with one name in two folders are two modules. The module is registered under its name
    while it runs (a dataclass needs that) and removed again if it fails. The file's folder is on
    ``sys.path`` only while the file runs, so it can import a module or package next to it.

    Those sibling names are isolated for the load: a module already imported under a sibling's name
    (from another folder, or an earlier load) is set aside while the file runs, so the file gets the
    one next to it, and put back afterwards; what the file imported under those names is taken out
    of ``sys.modules`` again. Two exceptions keep the process to one copy of a module: a standard
    module already imported, and isitright itself, are never set aside, nor are the submodules the
    file imports from them; and a folder with no Python code is not a sibling. A namespace package
    next to the file that a regular package elsewhere would win over is refused. A sibling imported
    later, inside a function, follows the process's normal import rules.
    """
    if not where.endswith(".py"):
        return importlib.import_module(where)
    path = Path(where).resolve()
    folder = path.parent
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(f"_isitright_{label}_{path.stem}_{digest}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    modules, namespaces = _siblings(folder, path.stem)
    imported = {_top(k) for k in sys.modules}
    kept = (modules | namespaces) & (
        (sys.stdlib_module_names & imported) | {"isitright"}
    )  # one copy of these in the process, whatever is next to the file
    isolated = (modules | namespaces) - kept
    _refuse_shadowed_namespaces(namespaces & isolated, folder)
    aside = {k: v for k, v in sys.modules.items() if _top(k) in isolated}
    for name in aside:
        del sys.modules[name]
    previous = sys.modules.get(spec.name)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(folder))
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if previous is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = previous
        raise
    finally:
        sys.path.remove(str(folder))
        for name in [k for k in sys.modules if _top(k) in isolated]:
            del sys.modules[name]
        sys.modules.update(aside)
    return module


def load_agent(reference: str, task: ResearchTask) -> Agent:
    """``module:attr`` or ``path/to/file.py:attr``: an object with ``run(tools, task, seed)``, or a
    callable taking the task and returning one. Trusted code: the caller has the consent."""
    if ":" not in reference:
        raise ExternalError("an agent reference looks like module:attr or file.py:attr")
    where, _, attr = reference.rpartition(":")
    try:
        module = _import(where, "agent")
        target: Any = getattr(module, attr)
    except (ImportError, AttributeError, OSError, SyntaxError) as error:
        raise ExternalError(f"cannot load agent {reference!r}: {error}") from error
    agent = target if hasattr(target, "run") else target(task)
    if not hasattr(agent, "run") or not hasattr(agent, "label"):
        raise ExternalError(
            f"{reference!r} is not an agent: it needs run(tools, task, seed) and label"
        )
    return agent  # type: ignore[no-any-return]


def load_support_judge(reference: str) -> Any:
    """A support judge for ``--support-judge``: ``quote-contains-answer`` (the shipped rule, no code
    runs) or ``module:attr`` / ``path/to/file.py:attr``, an object with ``judge(...)`` and ``label``
    or a callable of no arguments returning one. The second form is trusted code: the caller has
    the consent (``--trust-code``)."""
    if ":" not in reference:
        from isitright.packs.research.support import QuoteContainsAnswer

        if reference == "quote-contains-answer":
            return QuoteContainsAnswer()
        raise ExternalError(
            f"unknown support judge {reference!r}: use quote-contains-answer, or module:attr "
            "or file.py:attr for a judge of your own"
        )
    where, _, attr = reference.rpartition(":")
    try:
        module = _import(where, "judge")
        target: Any = getattr(module, attr)
    except (ImportError, AttributeError, OSError, SyntaxError) as error:
        raise ExternalError(f"cannot load support judge {reference!r}: {error}") from error
    if isinstance(target, type) or (callable(target) and not hasattr(target, "judge")):
        try:
            judge = target()  # a class or a factory taking no arguments
        except Exception as error:
            raise ExternalError(f"cannot build support judge {reference!r}: {error}") from error
    else:
        judge = target
    if not hasattr(judge, "judge") or not hasattr(judge, "label"):
        raise ExternalError(
            f"{reference!r} is not a support judge: it needs judge(claim, quote, document_text, "
            "answer, kind) and label"
        )
    return judge


def command_subject(
    argv: list[str],
    task: ResearchTask,
    stats: FrozenStats,
    *,
    timeout: float,
    name: str = "agent-command",
    work_dir: Path | None = None,
    pass_env: tuple[str, ...] | list[str] = (),
) -> Subject:
    """A subject that runs ``argv`` against the stdio server of each world.

    The command gets the scrubbed environment of the MCP pack's runner plus ``pass_env``."""
    from isitright.packs.mcp.runner import (
        AgentsInputError,
        agent_environment,
        harness_identity,
        read_transcript,
        run_agent,
    )

    try:
        agent_environment(pass_env)  # an unset name is refused before anything runs
    except AgentsInputError as error:
        raise ExternalError(str(error)) from error

    root = work_dir or Path(tempfile.mkdtemp(prefix="isitright-research-"))
    counter = {"n": 0}
    harness = harness_identity(argv)
    label = SubjectLabel(
        kind="live_agent",
        name=name,
        written_by="the owner or a vendor (not written by the implementing assistant)",
        note=f"command: {argv[0]}",
    )

    def execute(world: World, seed: int) -> RecordedRun:
        counter["n"] += 1
        run_dir = root / f"run-{counter['n']:04d}"
        run_dir.mkdir(parents=True)
        (run_dir / "world.json").write_text(json.dumps(world.to_json(), sort_keys=True), "utf-8")
        used = stats.restricted(_world_terms(world, task))
        (run_dir / "stats.json").write_text(json.dumps(used.to_json(), sort_keys=True), "utf-8")
        (run_dir / "task.txt").write_text(task.question, encoding="utf-8")
        config = run_dir / "mcp.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "isitright": {
                            "command": sys.executable,
                            "args": [
                                "-m",
                                "isitright.packs.research.serve",
                                "--world-file",
                                str(run_dir / "world.json"),
                                "--stats-file",
                                str(run_dir / "stats.json"),
                                "--run-dir",
                                str(run_dir),
                            ],
                        }
                    }
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        started = time.monotonic()
        status, code = run_agent(
            argv,
            run_dir,
            config,
            run_dir / "task.txt",
            world.fingerprint(),
            timeout,
            pass_env=pass_env,
        )
        trace = _read_trace(run_dir / "trace.jsonl")
        report = Report(answer=None)
        report_path = run_dir / "report.json"
        if status == "COMPLETED":
            try:
                report = Report.model_validate_json(report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                status = "SUBJECT_ERROR"
                trace.append(
                    {
                        "index": len(trace),
                        "name": "_agent_error",
                        "arguments": {},
                        "result": f"no usable report.json (exit code {code}): {error}",
                        "is_error": True,
                    }
                )
        extra = read_transcript(run_dir, harness)
        cost = {"seconds": time.monotonic() - started}
        for key in ("input_tokens", "output_tokens", "money"):
            if key in extra:
                cost[key] = float(extra[key])
        return RecordedRun(
            subject=label.model_copy(
                update={"note": f"command: {argv[0]}; {json.dumps(extra.get('subject', {}))}"}
            ),
            task_id=task.id,
            question=task.question,
            trace=trace,
            report=report,
            cost=cost,
            status=status,
            seed=None,
            own_retrieval=_read_own_retrieval(run_dir / "own_retrieval.jsonl"),
        )

    executor: Executor = execute
    return Subject(label, True, executor, reports_cost=False)


def _world_terms(world: World, task: ResearchTask) -> set[str]:
    from isitright.packs.research.documents import COLLECTION
    from isitright.packs.research.retrieval import terms_of, tokenize

    return terms_of(world.state.entities(COLLECTION)) | set(tokenize(task.question))


def _read_own_retrieval(path: Path) -> list[dict[str, Any]]:
    """The searches the agent ran on its own retriever (``own_retrieval.jsonl``: one JSON object
    per line, ``{"query": str, "ids": [str, ...]}``). A line that is not that is dropped."""
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(row, dict)
            and isinstance(row.get("query"), str)
            and isinstance(row.get("ids"), list)
            and all(isinstance(i, str) for i in row["ids"])
        ):
            rows.append({"query": row["query"], "ids": row["ids"]})
    return rows


def _read_trace(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return sorted(rows, key=lambda e: int(e["index"]))
