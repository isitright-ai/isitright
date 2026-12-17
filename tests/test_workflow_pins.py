"""Every GitHub Action is pinned to a commit, and CI audits the locked dependencies."""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)(.*)$")


def _uses(folder: Path = WORKFLOWS) -> list[tuple[str, str, str]]:
    found = []
    for path in sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")]):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = USES.match(line)
            if match:
                found.append((path.name, match.group(1), match.group(2)))
    return found


def test_the_workflows_use_actions() -> None:
    assert len(_uses()) >= 10


def test_a_workflow_written_as_yaml_is_scanned_too(tmp_path: Path) -> None:
    (tmp_path / "extra.yaml").write_text("    steps:\n      - uses: actions/checkout@v4\n")
    assert _uses(tmp_path) == [("extra.yaml", "actions/checkout@v4", "")]


def test_every_action_is_pinned_to_a_full_commit_with_its_version_named() -> None:
    for name, ref, rest in _uses():
        action, _, commit = ref.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", commit), f"{name}: {ref} is not pinned to a commit"
        assert re.search(r"#\s*v\d+(\.\d+)*\s*$", rest), f"{name}: {action} names no version"


def test_ci_audits_every_locked_package_on_ready_pull_requests() -> None:
    import yaml

    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    job = jobs["dependency-audit"]
    assert (
        job["if"]
        == jobs["test"]["if"]
        == ("github.event_name == 'push' || !github.event.pull_request.draft")
    )
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    uses = [step["uses"].split("@")[0] for step in job["steps"] if "uses" in step]
    assert uses == ["actions/checkout", "astral-sh/setup-uv"]
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    # the lock itself, without markers: not uv export, whose markers make pip-audit skip packages
    assert "tools/lock_requirements.py uv.lock audit-requirements" in runs
    assert "uv export" not in runs
    audit = next(line for line in runs.splitlines() if "pip-audit" in line)
    for flag in ("--from pip-audit==2.10.1", "--strict", "--disable-pip", "--require-hashes"):
        assert flag in audit
    assert "for file in audit-requirements/requirements-*.txt" in runs
    assert "|| status=1" in audit and 'exit "$status"' in runs  # every file is audited
