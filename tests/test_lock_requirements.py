"""The dependency audit reads every package of uv.lock, whatever platform or Python it is for."""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "lock_requirements", ROOT / "tools" / "lock_requirements.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse(text: str) -> list[tuple[str, str, list[str]]]:
    """(name, version, hashes) of each requirement in a written file."""
    entries = []
    current: list[str] = []
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if not line.startswith(" "):
            current = [line]
            blocks.append(current)
        else:
            current.append(line)
    for lines in blocks:
        head = lines[0].removesuffix(" \\")
        name, _, version = head.partition("==")
        hashes = [x.strip().removesuffix(" \\").removeprefix("--hash=") for x in lines[1:]]
        entries.append((name, version, hashes))
    return entries


def test_every_registry_package_of_the_lock_is_written_with_its_hashes(tmp_path: Path) -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    tool = _tool()
    assert tool.main(["lock_requirements.py", str(ROOT / "uv.lock"), str(tmp_path)]) == 0
    files = sorted(tmp_path.glob("requirements-*.txt"))
    written: list[tuple[str, str]] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert ";" not in text  # no environment marker, so no package is skipped on this runner
        entries = _parse(text)
        names = [name for name, _, _ in entries]
        assert len(names) == len(set(names)), f"{path.name} pins a name twice"
        for name, version, hashes in entries:
            assert hashes and all(h.startswith("sha256:") for h in hashes), name
            written.append((name, version))
    expected = {
        (p["name"], p["version"]) for p in lock["package"] if "registry" in p.get("source", {})
    }
    assert sorted(written) == sorted(expected)
    assert {name for name, _ in written} >= {"pywin32", "pywin32-ctypes"}  # Windows-only


def test_a_name_locked_at_two_versions_goes_into_two_files() -> None:
    tool = _tool()
    lock = {
        "package": [
            {"name": "numpy", "version": "1.0", "source": {"registry": "x"},
             "sdist": {"hash": "sha256:aa"}},
            {"name": "numpy", "version": "2.0", "source": {"registry": "x"},
             "wheels": [{"hash": "sha256:bb"}, {"hash": "sha256:cc"}]},
            {"name": "demo", "version": "0.1", "source": {"editable": "."}},
        ]
    }  # fmt: skip
    groups, skipped = tool.split(lock)
    assert groups == [
        ["numpy==1.0 \\\n    --hash=sha256:aa"],
        ["numpy==2.0 \\\n    --hash=sha256:bb \\\n    --hash=sha256:cc"],
    ]
    assert skipped == ["demo: source {'editable': '.'} (not a registry)"]


def test_a_locked_package_without_a_hash_is_refused() -> None:
    tool = _tool()
    lock = {"package": [{"name": "bare", "version": "1.0", "source": {"registry": "x"}}]}
    with pytest.raises(ValueError, match=r"bare 1\.0: the lock records no hash"):
        tool.split(lock)
