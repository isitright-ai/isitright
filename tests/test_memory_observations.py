"""The recorded CI measurements of the memory watchdog's overshoot, and the places that quote them.

``tests/fixtures/observations/memory_overshoot_ci.json`` holds what ``tools/measure_memory.py``
printed in CI (basis and CI run numbers are in the file). ``docs/data.md`` and the macOS note in
``isitright.packs.data.host`` quote figures from it; these tests fail if a quoted figure drifts from
the record.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from isitright.packs.data.host import MACOS_LIMIT_NOTE

ROOT = Path(__file__).resolve().parents[1]
RECORD = json.loads(
    (ROOT / "tests/fixtures/observations/memory_overshoot_ci.json").read_text(encoding="utf-8")
)
DOC = (ROOT / "docs/data.md").read_text(encoding="utf-8")
PROGRAMS = {
    "`bytearray(1.5 GB)`, one call": "one call (bytearray 1.5 GB)",
    "1.5 GB in 16 MB chunks": "16 MB chunks",
    "`numpy.ones` of 1.5 GB": "numpy ones 1.5 GB",
}
SWITCH = "2026-11-14T00:10:00Z"
"""Between the CI runs of 95b0b15 (the watchdog read descendants every 50 ms) and of 60b5ed8 (it
reads the runner every 10 ms and descendants every tenth reading)."""


def _groups() -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for observation in RECORD["observations"]:
        for row in observation["rows"]:
            key = (observation["platform"], row["program"], observation["period"])
            groups[key].append(row)
    return groups


def _cell(platform: str, program: str, period: str) -> str:
    rows = _groups()[(platform, program, period)]
    medians = [row["overshoot_mb_median"] for row in rows]
    largest = max(row["overshoot_mb_max"] for row in rows)
    return (
        f"{round(statistics.median(medians))} ({round(min(medians))} to {round(max(medians))})"
        f" / {round(largest)}"
    )


def test_the_record_is_complete_and_says_where_it_comes_from() -> None:
    assert "gh run view" in RECORD["basis"] and RECORD["limit_mb"] == 300
    seen = set()
    for observation in RECORD["observations"]:
        key = (observation["ci_run"], observation["platform"])
        assert key not in seen
        seen.add(key)
        assert observation["platform"] in {"linux", "macos"}
        assert observation["period"] == ("before" if observation["date"] < SWITCH else "after")
        assert [row["program"] for row in observation["rows"]] == list(PROGRAMS.values())
        for row in observation["rows"]:
            assert row["runs"] == 5
            assert row["statuses"] == ["memory"] and row["enforcement"] == ["rss_watchdog"]
            assert row["overshoot_mb_min"] <= row["overshoot_mb_median"] <= row["overshoot_mb_max"]


def test_the_table_in_the_data_docs_is_the_record() -> None:
    for label, program in PROGRAMS.items():
        row = (
            f"| {label} | {_cell('linux', program, 'before')} | {_cell('linux', program, 'after')} "
            f"| {_cell('macos', program, 'before')} | {_cell('macos', program, 'after')} |"
        )
        assert row in DOC, row
    total = sum(row["runs"] for o in RECORD["observations"] for row in o["rows"])
    assert f"All {total} runs ended with the status `memory`" in DOC
    for platform, period in (("linux", "before"), ("macos", "before"), ("linux", "after")):
        count = len(
            {
                o["ci_run"]
                for o in RECORD["observations"]
                if (o["platform"], o["period"]) == (platform, period)
            }
        )
        assert f"{count} {platform.capitalize() if platform == 'linux' else 'macOS'}" in DOC


def test_the_macos_note_quotes_the_record() -> None:
    after = [
        row
        for o in RECORD["observations"]
        if (o["platform"], o["period"]) == ("macos", "after")
        for row in o["rows"]
    ]
    medians = [row["overshoot_mb_median"] for row in after]
    largest = max(row["overshoot_mb_max"] for row in after)
    assert f"{round(min(medians))} to {round(max(medians))} MB" in MACOS_LIMIT_NOTE
    assert f"{round(largest)} MB over" in MACOS_LIMIT_NOTE
    assert f"{round(min(medians))} to {round(max(medians))} MB" in DOC
    assert "not a hard cap" in DOC and "not a cap" in MACOS_LIMIT_NOTE
