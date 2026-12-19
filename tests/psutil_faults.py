# Proposed fixture: pending owner review
"""Make psutil fail once, in the thread that asks for it and in no other.

A memory watchdog opens a ``psutil.Process`` when it starts, in the thread that starts it. A test
that wants that one attempt to fail must not count calls from the whole process: every watchdog
thread that is still alive (a worker of an earlier test, a module-scoped host) polls every 10 ms and
asks for the process tree every tenth time, which builds a new ``Process`` as well. Whichever thread
reaches ``Process._init`` first would take the failure meant for the test's own watchdog.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psutil
import pytest


@dataclass
class FirstOpenFault:
    original: Callable[..., None]
    """psutil's own ``Process._init``, for a test that restores it part-way."""
    calls: list[int] = field(default_factory=list)
    """The pids opened by the starting thread, the failing call included."""
    other_calls: list[int] = field(default_factory=list)
    """The pids opened by every other thread, which are passed through untouched."""
    other_threads: dict[int, list[int]] = field(default_factory=dict)
    """The same, by the identity of the thread that opened them (``threading.get_ident()``), for a
    test that must tell the thread it started from the threads of anything else still alive."""


def fail_first_open(
    monkeypatch: pytest.MonkeyPatch, error: Callable[[int], BaseException]
) -> FirstOpenFault:
    """Make the first ``psutil.Process`` that the calling thread opens raise ``error(pid)``.

    Every later call of that thread, and every call of any other thread, goes to psutil. Call it in
    the thread that will start the watchdog.
    """
    starter = threading.get_ident()
    original = psutil.Process._init
    fault = FirstOpenFault(original)

    def patched(self: Any, pid: int, _ignore_nsp: bool = False) -> None:
        thread = threading.get_ident()
        if thread != starter:
            fault.other_calls.append(pid)
            fault.other_threads.setdefault(thread, []).append(pid)
            original(self, pid, _ignore_nsp)
            return
        fault.calls.append(pid)
        if len(fault.calls) == 1:
            raise error(pid)
        original(self, pid, _ignore_nsp)

    monkeypatch.setattr(psutil.Process, "_init", patched)
    return fault
