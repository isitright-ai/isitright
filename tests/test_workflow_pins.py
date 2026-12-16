"""Every GitHub Action is pinned to a commit, and CI audits the locked dependencies."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)(.*)$")


def _uses() -> list[tuple[str, str, str]]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = USES.match(line)
            if match:
                found.append((path.name, match.group(1), match.group(2)))
    return found


def test_the_workflows_use_actions() -> None:
    assert len(_uses()) >= 10


def test_every_action_is_pinned_to_a_full_commit_with_its_version_named() -> None:
    for name, ref, rest in _uses():
        action, _, commit = ref.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", commit), f"{name}: {ref} is not pinned to a commit"
        assert re.search(r"#\s*v\d+(\.\d+)*\s*$", rest), f"{name}: {action} names no version"


def test_ci_audits_the_locked_dependencies_on_ready_pull_requests() -> None:
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    job = text.split("\n  dependency-audit:\n", 1)
    assert len(job) == 2, "ci.yml has no dependency-audit job"
    body = job[1]
    assert "if: github.event_name == 'push' || !github.event.pull_request.draft" in body
    assert "uv export --locked" in body
    assert "pip-audit" in body and "--require-hashes" in body and "--strict" in body
