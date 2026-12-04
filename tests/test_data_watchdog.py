"""The memory watchdog on its own: descendants, a runner that disappears, a watchdog that cannot
read or fails.

No test here asserts how fast or how far past the limit the watchdog acts: those are measurements
that depend on the machine and its load (``tools/measure_memory.py``, ``docs/data.md``). The tests
assert what must hold whatever the timing: memory held by several processes adds up, every
descendant is ended, a runner that is gone ends the watchdog quietly, and a watchdog that cannot do
its job says so and ends the runner instead of leaving the limit silently off.

The watchdog runs only on Linux and macOS, where it ends a process group. Elsewhere these tests
substitute a function that ends the process tree, so the reading and adding up is still exercised;
on Linux and macOS the real group kill runs.

Proposed fixture: pending owner review (constructed programs and limits)."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

pytest.importorskip("psutil")

import psutil

from isitright.packs.data import host as host_module
from isitright.packs.data.host import MB, _Watchdog

LIMIT = 300 * MB
HOLD = (
    "import sys, time\n"
    "x = bytearray(int(sys.argv[1]) * 1024 * 1024)\n"
    "for i in range(0, len(x), 4096):\n"  # write to every page: they are resident, not reserved
    "    x[i] = 1\n"
    "print('held', flush=True)\n"
    "time.sleep(120)\n"
)
HOLD_AND_EXIT = HOLD.replace("time.sleep(120)\n", "")
PARENT = (
    "import subprocess, sys\n"
    "mb, count = int(sys.argv[1]), int(sys.argv[2])\n"
    f"code = {HOLD!r}\n"
    "command = [sys._base_executable, '-c', code]\n"
    "kids = [subprocess.Popen([*command, str(mb)], stdout=subprocess.PIPE) for _ in range(count)]\n"
    "for kid in kids:\n"
    "    kid.stdout.readline()\n"  # every child has written to its pages
    "print('ready', flush=True)\n"
    "import time\n"
    "time.sleep(120)\n"
)
SLEEPER = "import time\ntime.sleep(120)\n"


def _kill_tree(pid: int) -> None:
    try:
        root = psutil.Process(pid)
    except psutil.Error:
        return
    try:
        family = root.children(recursive=True)
    except psutil.Error:
        family = []
    for process in [*family, root]:
        with contextlib.suppress(psutil.Error):
            process.kill()


@pytest.fixture(autouse=True)
def _group_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":  # the host ends the tree with a Job Object here; the watchdog is POSIX
        monkeypatch.setattr(host_module, "_kill_group", _kill_tree)


@pytest.fixture
def started() -> Iterator[Callable[..., subprocess.Popen[bytes]]]:
    """Start a process the way the host starts its runner (its own session on POSIX)."""
    processes: list[subprocess.Popen[bytes]] = []

    def start(code: str, *args: str) -> subprocess.Popen[bytes]:
        extra: dict[str, Any] = {} if os.name == "nt" else {"start_new_session": True}
        process = subprocess.Popen(
            [sys._base_executable, "-c", code, *args], stdout=subprocess.PIPE, **extra
        )
        processes.append(process)
        return process

    yield start
    for process in processes:
        _kill_tree(process.pid)
        process.wait(timeout=20)
        if process.stdout is not None:
            process.stdout.close()


def _wait_for(condition: Callable[[], bool], seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _ready(process: subprocess.Popen[bytes]) -> None:
    assert process.stdout is not None
    assert process.stdout.readline().strip() == b"ready"


@pytest.mark.parametrize(
    ("megabytes", "count"), [(500, 1), (120, 3)], ids=["one-child", "three-children-together"]
)
def test_memory_held_by_descendants_counts_and_every_descendant_is_ended(
    started: Callable[..., subprocess.Popen[bytes]], megabytes: int, count: int
) -> None:
    """Three children of 120 MB are each far under 300 MB and together over it."""
    parent = started(PARENT, str(megabytes), str(count))
    watchdog = _Watchdog(parent.pid, LIMIT)
    seen: set[int] = {parent.pid}

    def exceeded() -> bool:
        with contextlib.suppress(psutil.NoSuchProcess):
            seen.update(p.pid for p in psutil.Process(parent.pid).children(recursive=True))
        return watchdog.exceeded is not None or watchdog.failure is not None

    assert _wait_for(exceeded), "the limit was never passed"
    assert watchdog.failure is None
    assert watchdog.exceeded is not None and watchdog.exceeded > LIMIT
    assert len(seen) >= count + 1  # the parent and every child were seen before they were ended
    assert _wait_for(lambda: all(_gone(pid) for pid in seen), 20), [
        pid for pid in seen if not _gone(pid)
    ]


def test_descendants_are_read_separately_from_the_runner(
    started: Callable[..., subprocess.Popen[bytes]],
) -> None:
    parent = started(PARENT, "120", "3")
    _ready(parent)
    watchdog = _Watchdog(parent.pid, 10 * 1024 * MB)  # a limit that is never passed
    try:
        runner_only = watchdog.resident(children=False)
        with_children = watchdog.resident(children=True)
        assert runner_only is not None and with_children is not None
        assert runner_only < 100 * MB  # the runner holds nothing itself
        assert with_children - runner_only > 3 * 100 * MB  # the children hold 3 x 120 MB
    finally:
        watchdog.stop()


def test_several_descendants_under_the_limit_together_are_left_alone(
    started: Callable[..., subprocess.Popen[bytes]],
) -> None:
    parent = started(PARENT, "100", "1")
    _ready(parent)
    watchdog = _Watchdog(parent.pid, LIMIT)
    try:
        time.sleep(1.5)  # many readings of the runner and of its descendants
        assert watchdog.exceeded is None and watchdog.failure is None
        assert parent.poll() is None
    finally:
        watchdog.stop()


def test_a_runner_that_ends_right_after_holding_the_memory_ends_the_watchdog_quietly(
    started: Callable[..., subprocess.Popen[bytes]],
) -> None:
    """Whether the watchdog caught the peak before the exit is a race; neither outcome is an
    error."""
    runner = started(HOLD_AND_EXIT, "500")
    watchdog = _Watchdog(runner.pid, LIMIT)
    runner.wait(timeout=60)
    assert _wait_for(lambda: not watchdog._thread.is_alive(), 20)
    assert watchdog.failure is None
    assert watchdog.exceeded is None or watchdog.exceeded > LIMIT


def test_a_runner_that_is_gone_before_the_watchdog_starts_is_not_a_failure(
    started: Callable[..., subprocess.Popen[bytes]],
) -> None:
    runner = started("pass")
    runner.wait(timeout=60)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert watchdog.failure is None and watchdog.exceeded is None
    assert watchdog.resident() is None


def test_a_runner_whose_memory_cannot_be_read_is_ended_and_the_failure_is_recorded(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing would be limited: the run must not go on as if it were."""
    runner = started(SLEEPER)

    def denied(self: Any) -> Any:
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "memory_info", denied)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert _wait_for(lambda: watchdog.failure is not None, 20)
    assert watchdog.failure is not None and "AccessDenied" in watchdog.failure
    assert watchdog.exceeded is None
    assert _wait_for(lambda: _gone(runner.pid), 20)


def test_a_runner_whose_process_cannot_be_opened_is_ended_and_the_failure_is_recorded(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = started(SLEEPER)

    original = psutil.Process._init
    calls: list[int] = []

    def denied_once(self: Any, pid: int, _ignore_nsp: bool = False) -> None:
        calls.append(pid)
        if len(calls) == 1:  # the watchdog's own attempt; ending the runner works as usual
            raise psutil.AccessDenied(pid)
        original(self, pid, _ignore_nsp)

    monkeypatch.setattr(psutil.Process, "_init", denied_once)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert watchdog.failure is not None and "cannot be read" in watchdog.failure
    assert _wait_for(lambda: _gone(runner.pid), 20)


def test_a_watchdog_that_fails_ends_the_runner_and_says_why(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = started(SLEEPER)

    def broken(self: Any, children: bool = True) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(_Watchdog, "resident", broken)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert _wait_for(lambda: watchdog.failure is not None, 20)
    assert watchdog.failure == "the watchdog failed: RuntimeError: boom"
    assert _wait_for(lambda: _gone(runner.pid), 20)


def test_descendants_that_cannot_be_enumerated_fail_closed(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A watchdog that cannot see the process tree is not limiting it: the run must not go on."""
    runner = started(HOLD, "500")

    def denied(self: Any, recursive: bool = False) -> Any:
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "children", denied)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert _wait_for(lambda: watchdog.failure is not None or watchdog.exceeded is not None, 30)
    assert watchdog.failure is not None and "AccessDenied" in watchdog.failure
    assert "descendants" in watchdog.failure
    assert _wait_for(lambda: _gone(runner.pid), 20)


def test_a_live_descendant_whose_memory_cannot_be_read_fails_closed(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three children hold 360 MB together and none can be read: the watchdog is blind to them,
    which is not the same as seeing nothing wrong."""
    parent = started(PARENT, "120", "3")
    _ready(parent)
    original = psutil.Process.memory_info

    def only_the_runner(self: Any) -> Any:
        if self.pid != parent.pid:
            raise psutil.AccessDenied(self.pid)
        return original(self)

    monkeypatch.setattr(psutil.Process, "memory_info", only_the_runner)
    watchdog = _Watchdog(parent.pid, LIMIT)
    assert _wait_for(lambda: watchdog.failure is not None or watchdog.exceeded is not None, 30)
    assert watchdog.exceeded is None
    assert watchdog.failure is not None and "AccessDenied" in watchdog.failure
    assert "descendant" in watchdog.failure
    assert _wait_for(lambda: _gone(parent.pid), 20)


def test_a_descendant_that_exits_before_it_is_read_is_ignored(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A descendant that is gone when its memory is read has no memory to count: no failure."""
    parent = started(PARENT, "120", "3")
    _ready(parent)
    original = psutil.Process.memory_info

    def children_vanish(self: Any) -> Any:
        if self.pid != parent.pid:
            raise psutil.NoSuchProcess(self.pid)
        return original(self)

    monkeypatch.setattr(psutil.Process, "memory_info", children_vanish)
    watchdog = _Watchdog(parent.pid, LIMIT)
    try:
        assert watchdog.resident() is not None
        time.sleep(1.5)
        assert watchdog.failure is None and watchdog.exceeded is None
        assert parent.poll() is None
    finally:
        watchdog.stop()


def test_a_runner_that_vanishes_while_its_descendants_are_listed_ends_the_watchdog_quietly(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = started(SLEEPER)

    def gone(self: Any, recursive: bool = False) -> Any:
        raise psutil.NoSuchProcess(self.pid)

    monkeypatch.setattr(psutil.Process, "children", gone)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert _wait_for(lambda: not watchdog._thread.is_alive(), 20)
    assert watchdog.failure is None and watchdog.exceeded is None


def test_a_process_that_cannot_be_opened_for_an_unexpected_reason_is_a_recorded_failure(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any error while the watchdog starts, not only psutil's, ends the runner and is recorded;
    nothing escapes into the code that is starting the worker."""
    runner = started(SLEEPER)
    original = psutil.Process._init
    calls: list[int] = []

    def broken_once(self: Any, pid: int, _ignore_nsp: bool = False) -> None:
        calls.append(pid)
        if len(calls) == 1:
            raise RuntimeError("psutil is broken")
        original(self, pid, _ignore_nsp)

    monkeypatch.setattr(psutil.Process, "_init", broken_once)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert watchdog.failure is not None and "RuntimeError: psutil is broken" in watchdog.failure
    assert _wait_for(lambda: _gone(runner.pid), 20)


def test_a_thread_that_cannot_be_started_is_a_recorded_failure(
    started: Callable[..., subprocess.Popen[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = started(SLEEPER)

    class NoThreads(host_module.threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(host_module.threading, "Thread", NoThreads)
    watchdog = _Watchdog(runner.pid, LIMIT)
    assert watchdog.failure is not None and "can't start new thread" in watchdog.failure
    assert _wait_for(lambda: _gone(runner.pid), 20)
