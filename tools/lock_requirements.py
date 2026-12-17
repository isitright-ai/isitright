"""Write every registry package of ``uv.lock`` as hashed requirement files, ignoring markers.

The dependency audit in CI reads these files. ``uv export`` writes requirements with environment
markers, and pip-audit skips a requirement whose marker does not match the interpreter it runs on,
so an audit on Linux would never look at a Windows-only package (``pywin32``). This script reads
the lock file itself: each locked package from a registry becomes ``name==version`` with the hash
of every wheel and source distribution the lock records, and no marker. A name locked at two
versions (one per Python version, say) goes into two files, because one requirements file cannot
pin a name twice.

Only the project itself (an editable or virtual source at ``.``) is left out without a word. Any
other package that is not from a registry (a git, path or URL source) has no published version to
audit: the script then fails, unless the package is named with ``--allow-unaudited NAME``, an
exception the owner adds in the workflow with the reason.

Usage: python tools/lock_requirements.py uv.lock OUTPUT_DIR [--allow-unaudited NAME ...]
Prints the files written, one per line. Exit code 1 when a package cannot be audited.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT_SOURCES = ({"editable": "."}, {"virtual": "."})
"""The project's own entry in the lock: nothing published to audit."""


def requirement(package: dict[str, Any]) -> str:
    hashes = [package["sdist"]["hash"]] if "sdist" in package else []
    hashes += [wheel["hash"] for wheel in package.get("wheels", [])]
    if not hashes:
        raise ValueError(f"{package['name']} {package['version']}: the lock records no hash")
    lines = [f"{package['name']}=={package['version']}"]
    lines += [f"    --hash={value}" for value in sorted(set(hashes))]
    return " \\\n".join(lines)


def split(lock: dict[str, Any]) -> tuple[list[list[str]], list[str]]:
    """Requirement groups (no name twice in a group), and the packages that are neither from a
    registry nor the project itself, each with its source."""
    groups: list[list[str]] = []
    names: list[set[str]] = []
    unaudited: list[str] = []
    for package in sorted(lock["package"], key=lambda p: (p["name"], p.get("version", ""))):
        source = package.get("source", {})
        if source in ROOT_SOURCES:
            continue
        if "registry" not in source:
            unaudited.append(f"{package['name']}: source {source}")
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
    return groups, unaudited


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Hashed requirements of every locked package.")
    parser.add_argument("lock", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--allow-unaudited", action="append", default=[], metavar="NAME")
    args = parser.parse_args(argv[1:])
    lock = tomllib.loads(args.lock.read_text(encoding="utf-8"))
    groups, unaudited = split(lock)
    refused = [u for u in unaudited if u.split(":", 1)[0] not in args.allow_unaudited]
    for line in unaudited:
        if line not in refused:
            print(f"not audited (allowed with --allow-unaudited): {line}", file=sys.stderr)
    if refused:
        for line in refused:
            print(f"cannot be audited (not from a registry): {line}", file=sys.stderr)
        print(
            "add --allow-unaudited NAME in the workflow, with the reason, to accept it",
            file=sys.stderr,
        )
        return 1
    args.output.mkdir(parents=True, exist_ok=True)
    for number, group in enumerate(groups, start=1):
        path = args.output / f"requirements-{number}.txt"
        path.write_text("\n".join(group) + "\n", encoding="utf-8")
        print(path.as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
