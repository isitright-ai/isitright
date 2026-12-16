"""Write every package of ``uv.lock`` as hashed requirement files, ignoring environment markers.

The dependency audit in CI reads these files. ``uv export`` writes requirements with environment
markers, and pip-audit skips a requirement whose marker does not match the interpreter it runs on,
so an audit on Linux would never look at a Windows-only package (``pywin32``). This script reads
the lock file itself: each locked package from a registry becomes ``name==version`` with the hash
of every wheel and source distribution the lock records, and no marker. A name locked at two
versions (one per Python version, say) goes into two files, because one requirements file cannot
pin a name twice. A package that is not from a registry (the project itself, a path or a git
source) has no published version to audit and is listed on standard error.

Usage: python tools/lock_requirements.py uv.lock OUTPUT_DIR
Prints the files written, one per line.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path
from typing import Any


def requirement(package: dict[str, Any]) -> str:
    hashes = [package["sdist"]["hash"]] if "sdist" in package else []
    hashes += [wheel["hash"] for wheel in package.get("wheels", [])]
    if not hashes:
        raise ValueError(f"{package['name']} {package['version']}: the lock records no hash")
    lines = [f"{package['name']}=={package['version']}"]
    lines += [f"    --hash={value}" for value in sorted(set(hashes))]
    return " \\\n".join(lines)


def split(lock: dict[str, Any]) -> tuple[list[list[str]], list[str]]:
    """Requirement groups (no name twice in a group) and the packages left out, with the reason."""
    groups: list[list[str]] = []
    names: list[set[str]] = []
    skipped: list[str] = []
    for package in sorted(lock["package"], key=lambda p: (p["name"], p.get("version", ""))):
        if "registry" not in package.get("source", {}):
            skipped.append(f"{package['name']}: source {package.get('source')} (not a registry)")
            continue
        line = requirement(package)
        for group, seen in zip(groups, names, strict=True):
            if package["name"] not in seen:
                group.append(line)
                seen.add(package["name"])
                break
        else:
            groups.append([line])
            names.append({package["name"]})
    return groups, skipped


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-2], file=sys.stderr)
        return 2
    lock = tomllib.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out = Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    groups, skipped = split(lock)
    for reason in skipped:
        print(f"not audited: {reason}", file=sys.stderr)
    for number, group in enumerate(groups, start=1):
        path = out / f"requirements-{number}.txt"
        path.write_text("\n".join(group) + "\n", encoding="utf-8")
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
