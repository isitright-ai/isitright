# Proposed fixture: pending owner review
"""The psutil failure helper fails the starting thread's first open, and nothing else."""

from __future__ import annotations

import os
import threading

import pytest

pytest.importorskip("psutil")

import psutil

from tests.psutil_faults import fail_first_open


def _open_in_another_thread() -> tuple[int, list[object]]:
    """The identity of a thread this test starts, and what it saw."""
    seen: list[object] = []
    ident: list[int] = []

    def work() -> None:
        ident.append(threading.get_ident())
        try:
            seen.append(psutil.Process(os.getpid()).pid)
        except BaseException as error:  # the test asserts on what happened
            seen.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    return ident[0], seen


def test_the_first_open_of_the_starting_thread_fails_and_the_next_ones_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fault = fail_first_open(monkeypatch, lambda pid: RuntimeError(f"broken {pid}"))
    with pytest.raises(RuntimeError, match=f"broken {os.getpid()}"):
        psutil.Process(os.getpid())
    assert psutil.Process(os.getpid()).pid == os.getpid()  # the second call goes to psutil
    assert psutil.Process(os.getpid()).pid == os.getpid()
    assert fault.calls == [os.getpid()] * 3  # only this thread's calls are in the list
    assert threading.get_ident() not in fault.other_threads


def test_another_threads_open_passes_through_and_does_not_use_up_the_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fault = fail_first_open(monkeypatch, lambda pid: RuntimeError("broken"))
    ident, seen = _open_in_another_thread()
    assert seen == [os.getpid()]  # no error, a real Process
    # judged by the thread this test started: another thread of the process (a watchdog that an
    # earlier test left alive) may call as well, and is no concern of this test
    assert fault.other_threads[ident] == [os.getpid()]
    assert fault.calls == []
    with pytest.raises(RuntimeError, match="broken"):  # the failure is still to come
        psutil.Process(os.getpid())
    assert fault.calls == [os.getpid()]


def test_the_error_is_built_from_the_pid_and_the_original_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = psutil.Process._init
    fault = fail_first_open(monkeypatch, psutil.AccessDenied)
    assert fault.original is before and psutil.Process._init is not before
    with pytest.raises(psutil.AccessDenied):
        psutil.Process(os.getpid())
    monkeypatch.setattr(psutil.Process, "_init", fault.original)
    assert psutil.Process(os.getpid()).pid == os.getpid()
