"""The documented examples print what they say they print.

Each ``console`` block that starts with ``isitright`` and is followed directly by a ``text``
block is run on the repository's example files, in order, in one temporary directory; every
line of the text block must be a line the command printed, in the same order (a block may leave
lines out, but may not invent or reorder them). A trailing ASCII ellipsis marks a shortened
headline, checked against the start of the printed line. Paths are compared with forward slashes and
non-ASCII characters as ``?``, so the pages read the same on every platform. A page that drifts from
the code fails here.
"""

from __future__ import annotations

import itertools
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pandas")

ROOT = Path(__file__).resolve().parents[1]
FENCE = re.compile(r"```(\w*)\n(.*?)```", re.S)


def pairs(page: Path) -> list[tuple[str, list[str]]]:
    """(command, expected output lines) for each console block followed directly by a text block."""
    text = page.read_text(encoding="utf-8")
    blocks = [(m.group(1), m.group(2), m.start(), m.end()) for m in FENCE.finditer(text)]
    out = []
    for (kind, body, _, end), (next_kind, next_body, next_start, _) in itertools.pairwise(blocks):
        if kind != "console" or next_kind != "text" or text[end:next_start].strip():
            continue
        command = " ".join(line.rstrip("\\").strip() for line in body.strip().splitlines())
        if command.startswith("isitright "):
            out.append((command, [ln.rstrip() for ln in next_body.strip().splitlines()]))
    return out


def normal(line: str) -> str:
    line = line.replace("\\", "/").rstrip()
    return "".join(c if ord(c) < 128 else "?" for c in line)


def run(command: str, cwd: Path) -> list[str]:
    argv = [
        str(ROOT / part) if part.startswith("examples/") else part
        for part in shlex.split(command, posix=True)[1:]
    ]
    done = subprocess.run(
        [sys.executable, "-c", "from isitright.cli import app; app()", *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )
    assert done.returncode in (0, 1), (command, done.stdout, done.stderr)
    return [normal(line) for line in (done.stdout + done.stderr).splitlines()]


def check_page(page: Path, tmp_path: Path) -> int:
    checked = 0
    for command, expected in pairs(page):
        printed = run(command, tmp_path)
        position = 0
        for line in map(normal, expected):
            try:
                if line.startswith("Counterexample found: ") and line.endswith("..."):
                    position = (
                        next(
                            i
                            for i in range(position, len(printed))
                            if printed[i].startswith(line[:-3])
                        )
                        + 1
                    )
                else:
                    position = printed.index(line, position) + 1
            except (ValueError, StopIteration):
                pytest.fail(
                    f"{page.name}: the page shows a line the command did not print, or out of "
                    f"order:\n  {line}\nafter: {command}\nprinted:\n" + "\n".join(printed)
                )
        checked += 1
    return checked


def test_the_data_quick_start_prints_what_the_page_shows(tmp_path: Path) -> None:
    assert check_page(ROOT / "docs" / "get-started" / "data.md", tmp_path) == 3


def test_the_warehouse_examples_print_what_the_pages_show(tmp_path: Path) -> None:
    assert check_page(ROOT / "docs" / "get-started" / "data-warehouses.md", tmp_path) == 2
    assert check_page(ROOT / "docs" / "sql" / "data-warehouses.md", tmp_path) == 6
    assert check_page(ROOT / "docs" / "sql" / "confirm.md", tmp_path) == 1


def test_the_pairs_are_found_and_a_drifted_line_is_caught(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "```console\nisitright --version\n```\n\n```text\nisitright 9.9.9\n```\n", encoding="utf-8"
    )
    assert pairs(page) == [("isitright --version", ["isitright 9.9.9"])]
    with pytest.raises(pytest.fail.Exception, match="the page shows a line the command did not"):
        check_page(page, tmp_path)


def test_a_console_block_with_prose_between_it_and_the_output_is_not_a_pair(
    tmp_path: Path,
) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "```console\nisitright --version\n```\n\nSome words.\n\n```text\nx\n```\n", encoding="utf-8"
    )
    assert pairs(page) == []


def test_invoice_coverage_and_slice_examples(tmp_path: Path) -> None:
    """Run the documented invoice checks and slice in an isolated directory."""
    sql = ROOT / "docs" / "sql"
    rules = (sql / "domain-constraints.md").read_text(encoding="utf-8")
    subprocess.run(
        [sys.executable, str(ROOT / "examples/sqlite/create_database.py"), "invoices.sqlite"],
        cwd=tmp_path,
        check=True,
    )
    yaml = (ROOT / "examples/sqlite/constraints.yaml").read_text(encoding="utf-8")
    assert yaml.rstrip() in rules
    lines = yaml.splitlines()
    assert lines[-1].strip().startswith("amount_paid:")
    (tmp_path / "partial.yaml").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    commands = re.findall(r"^isitright sql check .*?(?=\n```)", rules, re.M | re.S)
    for command, folder, tier in zip(
        commands,
        ("covered", "partial"),
        ("STRUCTURAL, DOMAIN_VALIDATED", "STRUCTURAL"),
        strict=True,
    ):
        run(command.replace("\\\n", " "), tmp_path)
        report = (tmp_path / "artifacts" / folder / "case_report.md").read_text(encoding="utf-8")
        assert f"| Validity | `{tier}` |" in report
        assert f"| `{tier}` |" in rules
        assert "amount_paid)=70.0]" in report and "amount_paid)=170.0]" in report

    engine_page = (sql / "engines.md").read_text(encoding="utf-8")
    match = re.search(r"^(isitright sql slice .+?)\n```\n\n```text\n(.+?)\n```", engine_page, re.M)
    assert match
    assert match[2] in run(match[1], tmp_path)


def test_research_bridge_walkthrough(tmp_path: Path) -> None:
    """Check the bridge commands and distinguish findings from alternative answers."""
    import json

    page = ROOT / "docs" / "get-started" / "research.md"
    assert check_page(page, tmp_path) == 4
    for folder, controls, acknowledged in (
        ("out", "NOT_DISCRIMINATING", False),
        ("out-careful", "DISCRIMINATING", True),
    ):
        output = tmp_path / folder
        case = json.loads((output / "report.json").read_text(encoding="utf-8"))["cases"][0]
        assert case["controls"]["status"] == controls
        records = (output / "conflict-sensitivity.jsonl").read_text(encoding="utf-8").splitlines()
        changes = [row for line in records if (row := json.loads(line))["answer_changed"]]
        assert len(changes) == 2
        assert all(row["acknowledged_conflict"] is acknowledged for row in changes)
    findings = (tmp_path / "out" / "findings-cases.md").read_text(encoding="utf-8")
    paths = re.findall(r"^Mutation path: (.+)$", findings, re.M)
    assert len(paths) == 3
    assert paths[0].startswith("retract bridge-halvorsen-history")
    assert any("revised edition" in path for path in paths)
    assert any("reverse order" in path for path in paths)
    saved = json.loads((tmp_path / "cases" / "1.eval-case.json").read_text(encoding="utf-8"))
    assert saved["expectation"]["kind"] == "ABSTAIN_OR_FLAG"
