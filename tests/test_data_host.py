"""The data host: what it runs, what it limits, and what it records. Not a security boundary."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

pytest.importorskip("pandas")

from isitright.packs.data import host as host_module
from isitright.packs.data.host import (
    MEMORY_MARK,
    DataHost,
    UntrustedCodeError,
    memory_enforcement,
)
from isitright.packs.data.mapping import (
    TableFile,
    read_frame,
    schema_from_frames,
    state_from_frames,
)
from isitright.packs.data.programs import scan_program


@pytest.fixture
def world(tmp_path: Path) -> tuple[Any, Any]:
    path = tmp_path / "t.csv"
    path.write_text("a,b\n1,x\n2,y\n3,z\n", encoding="utf-8")
    files = [TableFile("t.csv", "t")]
    frames = {"t": read_frame(path)}
    schema = schema_from_frames(frames, files)
    return schema, state_from_frames(frames, schema, files)


def make_host(world: tuple[Any, Any], **kwargs: Any) -> DataHost:
    kwargs.setdefault("trust_code", True)
    kwargs.setdefault("timeout_seconds", 20.0)
    return DataHost(world[0], **kwargs)


def test_a_program_does_not_run_without_the_opt_in(world: tuple[Any, Any]) -> None:
    host = make_host(world, trust_code=False)
    with pytest.raises(UntrustedCodeError):
        host.run("print(1)", world[1])


def test_the_answer_comes_from_final_answer_then_result_then_stdout(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        run = host.run("print('out')\nresult = 5\nfinal_answer(7)", world[1])
        assert run.status == "ok" and run.answer() == (7, "final_answer")
        run = host.run("print('out')\nresult = {'a': 1.5}", world[1])
        assert run.answer() == ({"a": 1.5}, "result")
        run = host.run("print('  @n[3]  ')", world[1])
        assert run.answer() == ("@n[3]", "stdout")
        assert host.run("x = 1", world[1]).answer() == (None, "none")
    finally:
        host.close()


def test_the_program_reads_the_world_by_file_name_and_the_versions_are_recorded(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world)
    try:
        run = host.run(
            "import pandas as pd\ndf = pd.read_csv('t.csv')\nresult = {'rows': int(len(df))}",
            world[1],
        )
        assert run.answer()[0] == {"rows": 3}
        assert {"python", "pandas"} <= set(run.versions)
    finally:
        host.close()


def test_a_frame_answer_keeps_its_columns_dtypes_and_index(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        run = host.run("import pandas as pd\nresult = pd.read_csv('t.csv')", world[1])
        frame = run.answer()[0]["__frame__"]
        assert frame["columns"] == ["a", "b"] and frame["index"] == [0, 1, 2]
        assert frame["dtypes"][0].startswith("int") and frame["data"][0] == [1, "x"]
    finally:
        host.close()


def test_an_exception_is_reported_not_raised(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        run = host.run("raise ValueError('boom')", world[1])
        assert run.status == "error" and "ValueError: boom" in run.error
    finally:
        host.close()


def test_a_program_that_prints_nothing_has_no_answer(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        run = host.run("pass", world[1])
        assert run.status == "ok" and run.answer() == (None, "none")
    finally:
        host.close()


def test_a_runaway_program_times_out_and_the_next_run_gets_a_new_process(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world, timeout_seconds=1.5, reuse=50)
    try:
        before = host.run("import os\nresult = os.getpid()", world[1]).answer()[0]
        run = host.run("while True:\n    pass", world[1])
        assert run.status == "timeout"
        after = host.run("import os\nresult = os.getpid()", world[1])
        assert after.status == "ok" and after.answer()[0] != before
    finally:
        host.close()


ONE_CALL = "x = bytearray(1500 * 1024 * 1024)\nresult = len(x)"
"""Allocates and touches 1.5 GB in one C call, which holds the interpreter lock throughout."""
CHUNKS = (
    "chunks = []\nfor _ in range(96):\n    chunks.append(bytearray(16 * 1024 * 1024))\nresult = 1"
)
"""Allocates 1.5 GB in 16 MB steps: the fast allocator, with the lock released between steps."""


TOUCHED = (
    "n = 1500 * 1024 * 1024\nx = bytearray(n)\n"
    "for i in range(0, n, 4096):\n    x[i] = 1\nresult = len(x)"
)
"""Writes to every page it allocated: the memory is resident, not merely reserved (``bytearray``
asks for zeroed memory, which an operating system may map without making it resident)."""
NUMPY_ONES = "import numpy as np\nx = np.ones(1500 * 1024 * 1024, dtype=np.uint8)\nresult = 1"
"""One native call that fills 1.5 GB: the interpreter cannot run another thread while it works, so
the runner's own check cannot stop it; only the watchdog (or the Job Object) can."""


@pytest.mark.parametrize(
    "program",
    [ONE_CALL, CHUNKS, TOUCHED, NUMPY_ONES],
    ids=["one-call", "chunks", "touched-pages", "numpy-native-call"],
)
def test_a_memory_limit_stops_a_program_that_allocates_too_much(
    world: tuple[Any, Any], program: str
) -> None:
    """On every platform where CI runs: a Job Object on Windows, the watchdog on Linux and macOS
    (psutil is part of the data extra)."""
    host = make_host(world, memory_mb=300)
    try:
        assert host.describe()["memory_enforcement"] == (
            "job_object" if sys.platform == "win32" else "rss_watchdog"
        )
        run = host.run(program, world[1])
        assert run.status == "memory", (run.status, run.error, run.stderr)
        assert run.answer()[0] is None
        if sys.platform != "win32":  # stopped from outside, or by the runner's own check
            assert "watchdog" in run.error or MEMORY_MARK in run.stderr, (run.error, run.stderr)
    finally:
        host.close()


def test_a_program_under_the_memory_limit_is_left_alone(world: tuple[Any, Any]) -> None:
    host = make_host(world, memory_mb=400)
    try:
        run = host.run("x = bytearray(100 * 1024 * 1024)\nresult = len(x)", world[1])
        assert run.status == "ok" and run.answer()[0] == 100 * 1024 * 1024
    finally:
        host.close()


def test_pages_that_are_written_under_the_limit_are_left_alone(world: tuple[Any, Any]) -> None:
    """The counterpart of the touched-pages program: 150 MB written page by page is resident and
    well under a 400 MB limit."""
    host = make_host(world, memory_mb=400)
    try:
        run = host.run(
            "n = 150 * 1024 * 1024\nx = bytearray(n)\n"
            "for i in range(0, n, 4096):\n    x[i] = 1\nresult = len(x)",
            world[1],
        )
        assert run.status == "ok" and run.answer()[0] == 150 * 1024 * 1024
    finally:
        host.close()


@pytest.mark.parametrize("how", ["os._exit(0)", "raise SystemExit(0)"])
def test_a_program_that_ends_the_runner_right_after_exceeding_the_limit(
    world: tuple[Any, Any], how: str
) -> None:
    """No answer was produced whichever way the runner went: stopped for memory, gone without a
    reply, or (when the exit beat the watchdog's sample, as on macOS) ended normally without a
    result. Which of these happens is a race; the host is left usable."""
    host = make_host(world, memory_mb=300)
    try:
        run = host.run(
            "n = 600 * 1024 * 1024\nx = bytearray(n)\n"
            f"for i in range(0, n, 4096):\n    x[i] = 1\nimport os\n{how}",
            world[1],
        )
        assert run.status in {"memory", "error", "ok"}, (run.status, run.error)
        assert run.answer()[0] is None
        follow = host.run("result = 7", world[1])
        assert follow.status == "ok" and follow.answer()[0] == 7
    finally:
        host.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the watchdog runs on Linux and macOS")
def test_a_watchdog_that_fails_ends_the_run_as_unsupported_not_as_a_pass(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: Any, children: bool = True) -> Any:
        raise RuntimeError("no process statistics")

    monkeypatch.setattr(host_module._Watchdog, "resident", broken)
    host = make_host(world, memory_mb=300)
    try:
        run = host.run("import time\ntime.sleep(5)\nresult = 1", world[1])
        assert run.status == "unsupported", (run.status, run.error)
        assert "could not be enforced" in run.error and "no process statistics" in run.error
        assert run.answer()[0] is None
    finally:
        host.close()


@pytest.mark.skipif(sys.platform == "win32", reason="the watchdog runs on Linux and macOS")
def test_memory_reserved_but_never_touched_does_not_count(world: tuple[Any, Any]) -> None:
    """Resident memory, not address space: a 2 GB NumPy array that is allocated and never written
    stays far below a 300 MB limit (RLIMIT_AS, the 0.8 limit on Linux, refused it). A first
    version used a shared anonymous ``mmap``; on GitHub's Linux runners its runner reached 340 to
    352 MB resident (2026-11-13), so that call is not a clean untouched reservation there."""
    host = make_host(world, memory_mb=300)
    try:
        run = host.run(
            "import numpy as np\nx = np.empty(2 * 1024 ** 3, dtype=np.uint8)\nresult = int(x.size)",
            world[1],
        )
        assert run.status == "ok" and run.answer()[0] == 2 * 1024**3, (run.error, run.stderr)
    finally:
        host.close()


@pytest.mark.parametrize(
    ("platform", "psutil_available", "expected"),
    [
        ("win32", True, "job_object"),
        ("win32", False, "job_object"),
        ("linux", True, "rss_watchdog"),
        ("darwin", True, "rss_watchdog"),
        ("linux", False, "address_space"),
        ("darwin", False, "none"),
    ],
)
def test_how_the_memory_limit_is_enforced(
    platform: str, psutil_available: bool, expected: str
) -> None:
    assert memory_enforcement(platform, psutil_available=psutil_available) == expected


def test_without_a_limit_nothing_is_enforced(world: tuple[Any, Any]) -> None:
    host = make_host(world, memory_mb=None)
    assert host.describe()["memory_limit_mb"] is None
    assert host.describe()["memory_enforcement"] == "none"


_USABLE = host_module._Worker.usable  # the real rule, kept when a test replaces _Worker


class _GoneWorker:
    """A worker as the host sees it after a run. ``exceeded`` and ``failure`` are what its
    watchdog recorded; with neither given and ``watched`` false there is no watchdog."""

    def __init__(
        self,
        stderr: str,
        exceeded: int | None,
        failure: str | None = None,
        *,
        watched: bool = False,
    ) -> None:
        self._stderr = stderr
        self.watchdog = (
            SimpleNamespace(exceeded=exceeded, failure=failure)
            if exceeded is not None or failure is not None or watched
            else None
        )
        self.alive = True
        self.failure: str | None = None  # the worker's own start failure
        self.disposed = False

    @property
    def usable(self) -> bool:
        return _USABLE.fget(self)  # type: ignore[misc, arg-type]

    def stderr_tail(self) -> str:
        return self._stderr

    def dispose(self) -> None:
        self.disposed = True
        self.alive = False


class _RepliedWorker(_GoneWorker):
    """A worker that answers although its watchdog failed or saw the limit passed during the run."""

    def request(self, payload: Any, timeout: float) -> dict[str, Any]:
        if self.watchdog is not None and self.watchdog.failure is None:
            self.watchdog.failure = self.fails_during_run  # it fails while the program runs
        return {"status": "ok", "stdout": "", "stderr": "", "error": "", "has_final_answer": False}

    fails_during_run: str | None = None


def test_a_run_that_answered_while_its_limit_was_not_enforced_is_unsupported(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(world, memory_mb=300)
    worker = _RepliedWorker("", None, watched=True)
    worker.fails_during_run = "the watchdog failed: RuntimeError: boom"
    monkeypatch.setattr(host, "_worker", lambda: worker)
    run = host._run_in("result = 1", Path("."))
    assert run.status == "unsupported" and "could not be enforced" in run.error
    assert worker.disposed  # a worker whose limit failed is not used again
    healthy = _RepliedWorker("", None, None, watched=True)  # a watchdog that saw nothing wrong
    monkeypatch.setattr(host, "_worker", lambda: healthy)
    assert host._run_in("result = 1", Path(".")).status == "ok"
    assert not healthy.disposed


def test_a_reply_that_raced_an_observed_limit_violation_is_not_accepted(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog read 412 MB resident and ended the process group; the reply was already on
    its way. The run exceeded the limit, whatever it answered."""
    host = make_host(world, memory_mb=300)
    worker = _RepliedWorker("", 412 * 1024 * 1024)
    monkeypatch.setattr(host, "_worker", lambda: worker)
    run = host._run_in("result = 1", Path("."))
    assert run.status == "memory", (run.status, run.error)
    assert "412 MB resident, over the 300 MB limit" in run.error
    assert run.answer()[0] is None
    assert worker.disposed


def test_an_enforcement_failure_wins_over_an_observed_violation(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(world, memory_mb=300)
    worker = _RepliedWorker("", 412 * 1024 * 1024, "the watchdog failed: RuntimeError: boom")
    monkeypatch.setattr(host, "_worker", lambda: worker)
    assert host._run_in("result = 1", Path(".")).status == "unsupported"


def test_a_lost_process_whose_limit_could_not_be_enforced_is_unsupported(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world, memory_mb=300)
    gone = _GoneWorker("", None, "the watchdog failed: RuntimeError: boom")
    run = host._lost(gone, seconds=1.0)  # type: ignore[arg-type]
    assert run.status == "unsupported"
    assert "could not be enforced (the watchdog failed: RuntimeError: boom)" in run.error
    assert "says nothing about the program" in run.error


def test_an_enforcement_failure_is_not_hidden_by_the_elapsed_time(world: tuple[Any, Any]) -> None:
    """The watchdog failed and the run took as long as the timeout: that is an unenforced limit,
    not a timeout (cleanup after the failure can itself take the rest of the time)."""
    host = make_host(world, memory_mb=300)
    gone = _GoneWorker("", None, "the watchdog failed: RuntimeError: boom")
    run = host._lost(gone, seconds=host.timeout_seconds + 1)  # type: ignore[arg-type]
    assert run.status == "unsupported", (run.status, run.error)


def test_an_observed_limit_violation_is_not_hidden_by_the_elapsed_time(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world, memory_mb=300)
    gone = _GoneWorker("", 412 * 1024 * 1024)
    run = host._lost(gone, seconds=host.timeout_seconds + 1)  # type: ignore[arg-type]
    assert run.status == "memory", (run.status, run.error)


def test_a_run_that_only_timed_out_is_still_a_timeout(world: tuple[Any, Any]) -> None:
    host = make_host(world, memory_mb=300)
    gone = _GoneWorker("", None, watched=True)
    run = host._lost(gone, seconds=host.timeout_seconds + 1)  # type: ignore[arg-type]
    assert run.status == "timeout"


@pytest.mark.parametrize(
    ("exceeded", "failure"), [(412 * 1024 * 1024, None), (None, "the watchdog failed: boom")]
)
def test_a_worker_whose_limit_failed_or_was_passed_is_not_reused(
    world: tuple[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    exceeded: int | None,
    failure: str | None,
) -> None:
    host = make_host(world, memory_mb=300, reuse=10)
    stale = _GoneWorker("", exceeded, failure)
    stale.runs = 1  # type: ignore[attr-defined]
    fresh = _GoneWorker("", None, watched=True)
    fresh.runs = 0  # type: ignore[attr-defined]
    monkeypatch.setattr(host_module, "_Worker", lambda *args: fresh)
    host._local.worker = stale
    assert host._worker() is fresh
    assert stale.disposed


def test_a_watchdog_that_cannot_start_ends_the_run_as_unsupported_and_the_worker_is_not_reused(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog fails while the worker is being created: nothing escapes, the runner is ended,
    the run says its limit was not enforced, and the next run gets a new worker."""
    psutil = pytest.importorskip("psutil")
    from tests.psutil_faults import fail_first_open

    def end_tree(pid: int) -> None:  # the process-group kill, which Windows does not have
        try:
            root = psutil.Process(pid)
            for process in [*root.children(recursive=True), root]:
                process.kill()
        except psutil.Error:
            pass

    monkeypatch.setattr(host_module, "memory_enforcement", lambda *a, **k: "rss_watchdog")
    monkeypatch.setattr(host_module, "_kill_group", end_tree)
    host = make_host(world, memory_mb=300, reuse=10)
    # the watchdog's own attempt to open the runner, made in this thread
    fault = fail_first_open(monkeypatch, lambda pid: RuntimeError("psutil is broken"))
    try:
        run = host.run("import time\ntime.sleep(5)\nresult = 1", world[1])
        assert run.status == "unsupported", (run.status, run.error)
        assert "could not be enforced" in run.error and "psutil is broken" in run.error
        first = host._local.worker
        monkeypatch.setattr(psutil.Process, "_init", fault.original)
        second = host._worker()
        assert second is not first and not first.alive
    finally:
        host.close()


# Proposed fixture: pending owner review
def test_the_failure_is_not_taken_by_the_watchdog_of_another_worker(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another worker's watchdog thread polls the process tree, which opens psutil processes
    too. It must not take the failure meant for the watchdog that this run starts: the run is
    still unsupported, and the other worker is untouched."""
    psutil = pytest.importorskip("psutil")
    import time

    from tests.psutil_faults import fail_first_open

    def end_tree(pid: int) -> None:
        try:
            root = psutil.Process(pid)
            for process in [*root.children(recursive=True), root]:
                process.kill()
        except psutil.Error:
            pass

    monkeypatch.setattr(host_module, "memory_enforcement", lambda *a, **k: "rss_watchdog")
    monkeypatch.setattr(host_module, "_kill_group", end_tree)
    other = make_host(world, memory_mb=300, reuse=10)
    host = make_host(world, memory_mb=300, reuse=10)
    try:
        assert other.run("result = 1", world[1]).status == "ok"  # its watchdog stays alive
        other_worker = other._local.worker
        assert other_worker.watchdog is not None and other_worker.alive
        fault = fail_first_open(monkeypatch, lambda pid: RuntimeError("psutil is broken"))
        # the poll of THIS worker's watchdog: it opens a Process for its own runner's pid
        deadline = time.monotonic() + 10
        while other_worker.process.pid not in fault.other_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert other_worker.process.pid in fault.other_calls, (
            "the second worker's watchdog never polled after the helper was installed"
        )
        run = host.run("import time\ntime.sleep(5)\nresult = 1", world[1])
        assert run.status == "unsupported", (run.status, run.error)
        assert "could not be enforced" in run.error and "psutil is broken" in run.error
        assert len(fault.calls) >= 1
        monkeypatch.setattr(psutil.Process, "_init", fault.original)
        # the second worker is untouched by the failure and still runs
        assert other_worker.alive and other._local.worker is other_worker
        assert other.run("result = 2", world[1]).status == "ok"
    finally:
        host.close()
        other.close()


def test_a_worker_with_no_watchdog_problem_is_reused(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(world, memory_mb=300, reuse=10)
    ok = _GoneWorker("", None, watched=True)
    ok.runs = 1  # type: ignore[attr-defined]
    host._local.worker = ok
    assert host._worker() is ok


@pytest.mark.parametrize(
    ("stderr", "exceeded", "status", "error"),
    [
        ("", 412 * 1024 * 1024, "memory", "412 MB resident, over the 300 MB limit; stopped by"),
        (f"{MEMORY_MARK}: 350 MB resident", None, "memory", "(memory limit)"),
        ("MemoryError", None, "memory", "(memory limit)"),
        ("Segmentation fault", None, "error", "the process ended without a reply"),
    ],
)
def test_a_lost_process_is_classified_by_what_stopped_it(
    world: tuple[Any, Any], stderr: str, exceeded: int | None, status: str, error: str
) -> None:
    host = make_host(world, memory_mb=300)
    run = host._lost(_GoneWorker(stderr, exceeded), seconds=1.0)  # type: ignore[arg-type]
    assert run.status == status and error in run.error
    if status == "error":
        assert "memory" not in run.error


def test_a_write_outside_the_working_directory_is_blocked_and_recorded(
    world: tuple[Any, Any], tmp_path: Path
) -> None:
    target = tmp_path / "escaped.txt"
    host = make_host(world)
    try:
        run = host.run(f"open({str(target)!r}, 'w').write('x')", world[1])
        assert run.status == "unsupported" and "writing" in run.violations[0]
        assert not target.exists()
        inside = host.run("open('mine.txt', 'w').write('x')\nresult = 1", world[1])
        assert inside.status == "ok"
    finally:
        host.close()


def test_a_read_outside_the_data_is_blocked_and_recorded(
    world: tuple[Any, Any], tmp_path: Path
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("private", encoding="utf-8")
    host = make_host(world)
    try:
        run = host.run(f"result = open({str(secret)!r}).read()", world[1])
        assert run.status == "unsupported" and "reading" in run.violations[0]
        assert run.answer()[0] != "private"
    finally:
        host.close()


def test_network_and_new_processes_are_blocked(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        net = host.run("import socket\ns = socket.socket()\ns.connect(('127.0.0.1', 9))", world[1])
        assert net.status == "unsupported" and "network" in net.violations[0]
        proc = host.run("import subprocess\nsubprocess.run(['python', '-c', '1'])", world[1])
        assert proc.status == "unsupported" and "process" in proc.violations[0]
    finally:
        host.close()


def test_the_environment_is_scrubbed(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    host = make_host(world)
    try:
        run = host.run(
            "import os\nresult = {'key': os.environ.get('OPENAI_API_KEY'), 'n': len(os.environ)}",
            world[1],
        )
        assert run.answer()[0]["key"] is None
    finally:
        host.close()


def test_reusing_a_process_gives_each_run_its_own_namespace_and_directory(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world, reuse=10)
    try:
        first = host.run("import os\nleft = 1\nresult = [os.getpid(), os.getcwd()]", world[1])
        second = host.run(
            "import os\nresult = ['left' in globals(), os.getpid(), os.getcwd()]", world[1]
        )
        assert first.answer()[0][0] == second.answer()[0][1]  # the same process
        assert second.answer()[0][0] is False  # a fresh namespace
        assert first.answer()[0][1] != second.answer()[0][2]  # a fresh directory
        assert "one process" not in host.describe()["isolation"]
        assert host.describe()["isolation"] == "process reused for 10 runs"
    finally:
        host.close()


def test_each_run_has_its_own_process_by_default(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        pids = {host.run("import os\nresult = os.getpid()", world[1]).answer()[0] for _ in range(2)}
        assert len(pids) == 2 and host.describe()["isolation"] == "process per run"
    finally:
        host.close()


def test_the_static_scan_flags_what_the_host_cannot_decide(tmp_path: Path) -> None:
    files = {"t.csv"}
    assert scan_program("import requests\nrequests.get('http://x')", files).unsupported
    assert scan_program("import subprocess", files).unsupported
    assert scan_program("import pandas as pd\npd.read_csv('/etc/passwd')", files).unsupported
    assert scan_program("import pandas as pd\npd.read_csv('other.csv')", files).unsupported
    assert scan_program("import pandas as pd\npd.read_csv('../t.csv')", files).unsupported
    assert scan_program("open('out.txt', 'w')", files).unsupported == []
    assert scan_program("import pandas as pd\npd.read_csv('t.csv')", files).files_read == ["t.csv"]
    flagged = scan_program("import random\nrandom.random()", files)
    assert any("random" in f for f in flagged.flags)
    assert scan_program("df.sample(5)", files).flags
    assert scan_program("df.sample(5, random_state=0)", files).flags == []
    assert scan_program("import time\ntime.time()", files).flags
    assert scan_program("pd.read_csv(name)", files).flags
    assert scan_program("def (:", files).syntax_error


def test_a_final_answer_typed_as_a_literal_cannot_be_replayed(tmp_path: Path) -> None:
    files = {"t.csv"}
    read = 'import pandas as pd\nm = pd.read_csv("t.csv")["a"].mean()\n'
    typed = scan_program(read + 'final_answer("@m[2.00]")', files)
    assert any("literal the agent typed" in reason for reason in typed.unsupported)
    assert scan_program(read + 'final_answer(f"@m[2.00]")', files).unsupported
    assert scan_program(read + 'final_answer("@m[" + "2.00" + "]")', files).unsupported
    assert not scan_program(read + 'final_answer(f"@m[{m:.2f}]")', files).unsupported
    assert not scan_program(read + 'final_answer("@m[" + str(m) + "]")', files).unsupported
    assert not scan_program(read + "final_answer(m)", files).unsupported
    assert not scan_program(read + "print(m)", files).unsupported  # no final_answer at all
    mixed = scan_program(read + 'final_answer("@m[2.00]")\nfinal_answer(m)', files)
    assert not mixed.unsupported  # one call depends on the data


def test_opening_the_null_device_is_not_a_violation(world: tuple[Any, Any]) -> None:
    host = make_host(world)
    try:
        run = host.run("import os\nopen(os.devnull, 'w').write('x')\nresult = 1", world[1])
        assert run.status == "ok" and run.violations == []
    finally:
        host.close()


def test_a_blocked_operation_that_the_program_survives_is_recorded_not_rejected(
    world: tuple[Any, Any],
) -> None:
    host = make_host(world)
    try:
        code = (
            "import subprocess\n"
            "try:\n    subprocess.run(['python', '-c', '1'])\nexcept PermissionError:\n    pass\n"
            "result = 5"
        )
        run = host.run(code, world[1])
        assert run.status == "ok" and run.answer()[0] == 5 and "process" in run.violations[0]
    finally:
        host.close()


def test_on_macos_the_limit_is_reported_and_warned_about_as_a_lower_bound(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_module.sys, "platform", "darwin")
    monkeypatch.setattr(host_module, "memory_enforcement", lambda *a, **k: "rss_watchdog")
    with pytest.warns(RuntimeWarning, match="lower bound"):
        host = make_host(world, memory_mb=300)
    described = host.describe()
    assert described["memory_enforcement"] == "rss_watchdog"
    assert "lower bound" in described["memory_limit_note"]
    # no limit asked for: nothing to warn about
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        quiet = make_host(world, memory_mb=None)
    assert "memory_limit_note" not in quiet.describe()


@pytest.mark.parametrize(
    ("platform", "enforcement", "noted"),
    [
        ("darwin", "rss_watchdog", True),
        ("linux", "rss_watchdog", False),
        ("win32", "job_object", False),
        ("darwin", "none", False),  # its own warning says the limit is not enforced at all
    ],
)
def test_only_the_macos_watchdog_is_called_a_lower_bound(
    platform: str, enforcement: str, noted: bool
) -> None:
    from isitright.packs.data.host import memory_limit_note

    assert (memory_limit_note(enforcement, platform) is not None) is noted


class _NoThreads(host_module.threading.Thread):
    """Thread creation fails every time, as on a system out of threads."""

    started: ClassVar[list[str | None]] = []

    def start(self) -> None:
        type(self).started.append(self.name)
        raise RuntimeError("can't start new thread")


def test_when_no_thread_can_be_created_the_worker_is_not_used_and_the_run_is_unsupported(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog's thread fails, and the reader's would too: no reader is started, no program
    is sent to the worker, the runner is ended, and the run is a structured ``unsupported``."""
    psutil = pytest.importorskip("psutil")

    def end_tree(pid: int) -> None:  # the process-group kill, which Windows does not have
        try:
            root = psutil.Process(pid)
            for process in [*root.children(recursive=True), root]:
                process.kill()
        except psutil.Error:
            pass

    sent: list[Any] = []
    monkeypatch.setattr(host_module, "memory_enforcement", lambda *a, **k: "rss_watchdog")
    monkeypatch.setattr(host_module, "_kill_group", end_tree)
    monkeypatch.setattr(
        host_module._Worker, "request", lambda self, *a, **k: sent.append(a) or None
    )
    host = make_host(world, memory_mb=300, reuse=10)
    _NoThreads.started = []
    monkeypatch.setattr(host_module.threading, "Thread", _NoThreads)
    try:
        run = host.run("result = 1", world[1])
        first = host._local.worker
        monkeypatch.undo()
        assert run.status == "unsupported", (run.status, run.error)
        assert "could not be enforced" in run.error and "can't start new thread" in run.error
        assert sent == []  # no program was submitted to the worker
        assert _NoThreads.started == ["isitright-watchdog"]  # the reader was never attempted
        assert not first.alive and not first.usable
    finally:
        host.close()


def test_a_reader_thread_that_cannot_start_ends_the_runner_and_is_unsupported(
    world: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No watchdog is involved: the reader thread alone cannot be created."""
    sent: list[Any] = []
    monkeypatch.setattr(host_module, "memory_enforcement", lambda *a, **k: "none")
    monkeypatch.setattr(host_module, "_kill_group", lambda pid: _kill_runner(pid))
    monkeypatch.setattr(
        host_module._Worker, "request", lambda self, *a, **k: sent.append(a) or None
    )
    host = make_host(world, reuse=10)
    _NoThreads.started = []
    monkeypatch.setattr(host_module.threading, "Thread", _NoThreads)
    try:
        run = host.run("result = 1", world[1])
        first = host._local.worker
        monkeypatch.undo()
        assert run.status == "unsupported", (run.status, run.error)
        assert "could not start" in run.error and "can't start new thread" in run.error
        assert sent == []
        assert not first.alive and not first.usable
    finally:
        host.close()


def _kill_runner(pid: int) -> None:
    psutil = pytest.importorskip("psutil")
    with contextlib.suppress(psutil.Error):
        psutil.Process(pid).kill()
