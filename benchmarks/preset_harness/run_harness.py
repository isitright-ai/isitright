"""Differential harness: isitright's benchmark-inspired presets against the pinned evaluators.

Run it in an isolated environment (see README.md). It compares, for each case in cases.json:

* ``source_reading``: what the evaluator's source says, read by hand (a prediction);
* ``observed``: what the extracted evaluator function returned on the case (``--dry-run`` skips it);
* ``isitright``: what ``isitright.packs.sql.comparison.compare_results`` returns under the preset.

Nothing here updates a case or calls a difference intended. The results are written to
``results/results.json`` and ``results/summary.md`` for someone to read.

The extracted evaluator code is third-party code. This script does not import it with
``--dry-run``. Without it, run the script only after reading ``extracted/*.py`` and only in an
environment that has no network and no credentials (see README.md); the script also refuses to
start with credentials in the environment, blocks sockets, and works in a temporary directory.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NAN_MARKER = "__nan__"
SOURCE: dict[str, str | None] = {"commit": None, "tree_changes": None}
CREDENTIAL_HINTS = ("GOOGLE", "AWS_", "AZURE", "OPENAI", "ANTHROPIC", "API_KEY", "TOKEN", "SECRET")


def verify_reviewed_hashes() -> None:
    """Refuse to import an extracted evaluator file whose hash is not the reviewed one."""
    reviewed = json.loads((HERE / "reviewed_sha256.json").read_text("utf-8"))["extracted"]
    for name, expected in reviewed.items():
        actual = hashlib.sha256((HERE / "extracted" / name).read_bytes()).hexdigest()
        if actual != expected:
            sys.exit(f"refusing to run: extracted/{name} is not the reviewed file ({actual})")
    present = {p.name for p in (HERE / "extracted").glob("*.py")}
    if present != set(reviewed):
        sys.exit(f"refusing to run: extracted files {sorted(present)} differ from the reviewed set")


def refuse_credentials() -> None:
    found = sorted(k for k in os.environ if any(h in k.upper() for h in CREDENTIAL_HINTS))
    if found:
        sys.exit("refusing to run with credentials in the environment: " + ", ".join(found))


def block_network() -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the harness blocks network access")

    socket.socket = blocked  # type: ignore[misc,assignment]
    socket.create_connection = blocked  # type: ignore[assignment]
    socket.getaddrinfo = blocked  # type: ignore[assignment]


def decode(value: Any) -> Any:
    return float("nan") if value == NAN_MARKER else value


def table(case: dict[str, Any], side: str) -> tuple[list[str], list[list[Any]]]:
    columns = case.get("candidate_columns", case["columns"]) if side == "candidate" else case["columns"]
    rows = [[decode(v) for v in row] for row in case[side]]
    return columns, rows


# --- what ran ------------------------------------------------------------------------------------


def environment(data: dict[str, Any]) -> dict[str, Any]:
    """Where and with what the harness ran, so that the results can be read on their own."""

    def version(package: str) -> str | None:
        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            return None

    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", str(HERE), *args], capture_output=True, text=True, timeout=30
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    # Where the isitright source came from. The caller can state it (a checkout copied into a
    # directory without .git); otherwise git is asked about the whole checkout; otherwise the
    # record says the metadata was unavailable. Unavailable is not the same as clean.
    if SOURCE["commit"] is not None:
        commit = SOURCE["commit"]
        changes: str | None = SOURCE["tree_changes"]
        source = "given on the command line"
    else:
        commit = git("rev-parse", "HEAD")
        changes = git("status", "--porcelain") if commit is not None else None
        source = "git" if commit is not None else "unavailable"

    files = [HERE / "run_harness.py", HERE / "cases.json", *sorted((HERE / "extracted").glob("*.py"))]
    return {
        "python": sys.version,
        "platform": platform.platform(),
        "sqlite": sqlite3.sqlite_version,
        "installed_packages": sorted(
            f"{d.metadata['Name']}=={d.version}" for d in importlib.metadata.distributions()
        ),
        "dependencies": {
            name: version(name)
            for name in ("pandas", "numpy", "python-dateutil", "pytz", "six", "tzdata", "isitright")
        },
        "isitright_source": source,
        "isitright_commit": commit,
        "isitright_tree_changes": changes,  # None: unknown; "": no changes; else the porcelain list
        "evaluator_sources": data["evaluators"],
        "file_sha256": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
    }


# --- isitright's side -------------------------------------------------------------------------


def isitright_side(case: dict[str, Any], rows_from_sqlite: bool) -> str:
    from isitright.packs.sql.comparison import ComparisonError, compare_results
    from isitright.packs.sql.models import (
        CanonicalValue,
        CanonicalValueKind,
        ComparisonPolicy,
        QueryResult,
        ResultColumn,
    )
    from isitright.packs.sql.presets import preset_fields

    def cell(value: Any) -> CanonicalValue:
        kind = CanonicalValueKind
        if value is None:
            return CanonicalValue(kind=kind.NULL, value=None)
        if isinstance(value, bool):
            return CanonicalValue(kind=kind.BOOLEAN, value=value)
        if isinstance(value, int):
            return CanonicalValue(kind=kind.INTEGER, value=value)
        if isinstance(value, float):
            return CanonicalValue(kind=kind.FLOAT, value=value)
        return CanonicalValue(kind=kind.TEXT, value=value)

    def result(columns: list[str], rows: list[list[Any]]) -> QueryResult:
        return QueryResult(
            columns=[ResultColumn(name=n) for n in columns], rows=[[cell(v) for v in r] for r in rows]
        )

    fields = preset_fields(case["preset"])
    fields.update(case.get("isitright_options", {}))
    policy = ComparisonPolicy(
        columns=fields["column_policy"],
        ordering=fields["ordering_policy"],
        numeric_policy=fields["numeric_policy"],
        float_mode=fields["float_mode"],
        float_relative_tolerance=fields["float_relative_tolerance"],
        float_absolute_tolerance=fields["float_absolute_tolerance"],
        null_as_zero=fields["null_as_zero"],
        column_vectors=fields["column_vectors"],
        reference_columns=fields.get("reference_columns"),
        rows_as_set=fields["rows_as_set"],
    )
    sides = {}
    for side in ("reference", "candidate"):
        columns, rows = table(case, side)
        if rows_from_sqlite:  # BIRD reads what sqlite3 returns: NaN becomes NULL, booleans integers
            rows = sqlite_roundtrip(columns, rows)
        sides[side] = result(columns, rows)
    try:
        matches = compare_results(
            sides["reference"],
            sides["candidate"],
            policy=policy,
            reference_has_order_by=fields["ordering_policy"] == "ordered",
        ).matches
    except ComparisonError as error:
        return f"inconclusive: {error}"
    return "match" if matches else "differ"


def sqlite_roundtrip(columns: list[str], rows: list[list[Any]]) -> list[list[Any]]:
    connection = sqlite3.connect(":memory:")
    try:
        names = ", ".join(f"c{i}" for i in range(len(columns)))
        connection.execute(f"CREATE TABLE t ({names})")
        marks = ", ".join("?" for _ in columns)
        connection.executemany(f"INSERT INTO t VALUES ({marks})", rows)
        return [list(r) for r in connection.execute("SELECT * FROM t").fetchall()]
    finally:
        connection.close()


# --- the evaluators' side ------------------------------------------------------------------------


def load_extracted(name: str) -> Any:
    path = HERE / "extracted" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"extracted_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_bird(case: dict[str, Any], workdir: Path, module: Any) -> str:
    """The BIRD evaluator's execute_sql on a synthetic SQLite file holding both result tables."""
    database = workdir / f"{case['id']}.sqlite"
    connection = sqlite3.connect(database)
    try:
        for side, name in (("candidate", "pred"), ("reference", "gold")):
            columns, rows = table(case, side)
            names = ", ".join(f"c{i}" for i in range(len(columns)))
            connection.execute(f"CREATE TABLE {name} ({names})")
            marks = ", ".join("?" for _ in columns)
            connection.executemany(f"INSERT INTO {name} VALUES ({marks})", rows)
        connection.commit()
    finally:
        connection.close()
    score = module.execute_sql("SELECT * FROM pred", "SELECT * FROM gold", str(database))
    return "match" if score == 1 else "differ"


def run_spider2(case: dict[str, Any], workdir: Path, module: Any) -> str:
    """Spider 2.0's exec_result steps: write both tables as CSV (``to_csv(index=False)``), read
    them back (``pd.read_csv``) and call ``compare_pandas_table``."""
    import pandas as pd

    options = case.get("evaluator_options", {"condition_cols": None, "ignore_order": True})
    frames = {}
    for side in ("reference", "candidate"):
        columns, rows = table(case, side)
        path = workdir / f"{case['id']}-{side}.csv"
        pd.DataFrame(rows, columns=columns).to_csv(path, index=False)
        frames[side] = pd.read_csv(path)
    score = module.compare_pandas_table(
        frames["candidate"], frames["reference"], options.get("condition_cols"), options.get("ignore_order", True)
    )
    return "match" if score == 1 else "differ"


# --- the run -------------------------------------------------------------------------------------


def verdict_of(reading: bool | None) -> str | None:
    return None if reading is None else ("match" if reading else "differ")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="isitright's side only; no evaluator code is imported")
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument(
        "--source-commit",
        help="the isitright commit that was copied into this environment (when there is no .git)",
    )
    parser.add_argument(
        "--source-tree-changes",
        default="",
        help="'' if the copied tree had no uncommitted changes, else a description of them",
    )
    parser.add_argument("--out", type=Path, default=HERE / "results")
    args = parser.parse_args()

    data = json.loads(args.cases.read_text("utf-8"))
    SOURCE["commit"] = args.source_commit
    SOURCE["tree_changes"] = args.source_tree_changes if args.source_commit else None
    modules: dict[str, Any] = {}
    if not args.dry_run:
        refuse_credentials()
        verify_reviewed_hashes()
        block_network()
        modules = {"bird": load_extracted("bird_compare"), "spider2": load_extracted("spider2_compare")}

    records = []
    # A plain mkdir: tempfile.mkdtemp restricts the new directory's ACL to the creating user,
    # which an AppContainer cannot satisfy (it then retries forever).
    workdir = Path(tempfile.gettempdir()) / f"preset-harness-{os.getpid()}"
    workdir.mkdir()
    try:
        cwd = os.getcwd()
        os.chdir(workdir)
        try:
            for case in data["cases"]:
                preset = case["preset"]
                observed: str | None = None
                error: str | None = None
                if not args.dry_run:
                    try:
                        runner = run_bird if preset == "bird" else run_spider2
                        observed = runner(case, workdir, modules[preset])
                    except Exception as exc:  # recorded, never hidden
                        error = f"{type(exc).__name__}: {exc}"
                mine = isitright_side(case, rows_from_sqlite=preset == "bird")
                reading = verdict_of(case.get("source_reading"))
                records.append(
                    {
                        "id": case["id"],
                        "preset": preset,
                        "source_reading": reading,
                        "observed": observed,
                        "evaluator_error": error,
                        "isitright": mine,
                        "reading_differs_from_observed": None
                        if observed is None or reading is None
                        else reading != observed,
                        "isitright_differs_from_observed": None if observed is None else mine != observed,
                        "isitright_differs_from_reading": None if reading is None else mine != reading,
                        "note": case.get("reading_note", ""),
                    }
                )
        finally:
            os.chdir(cwd)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    counts = {
        "cases": len(records),
        "evaluator_compared": sum(r["observed"] is not None for r in records),
        "evaluator_errors": sum(r["evaluator_error"] is not None for r in records),
        "isitright_inconclusive": sum(r["isitright"].startswith("inconclusive") for r in records),
        "isitright_differs_from_observed": sum(
            bool(r["isitright_differs_from_observed"]) for r in records
        ),
        "reading_differs_from_observed": sum(
            bool(r["reading_differs_from_observed"]) for r in records
        ),
        "isitright_differs_from_reading": sum(
            bool(r["isitright_differs_from_reading"]) for r in records
        ),
    }
    env = environment(data)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(
        json.dumps(
            {
                "dry_run": args.dry_run,
                "counts": counts,
                "environment": env,
                "cases": records,
            },
            indent=2,
            default=lambda o: None if isinstance(o, float) and math.isnan(o) else str(o),
        )
        + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Preset harness results",
        "",
        "dry run (no evaluator was run)" if args.dry_run else "evaluator functions were run",
        "",
        "**This run does not establish conformance.** It covers the cases in `cases.json` only.",
        "",
        "## Execution",
        "",
        f"- cases: {counts['cases']}",
        f"- compared with the evaluator: {counts['evaluator_compared']}",
        f"- evaluator errors (no verdict): {counts['evaluator_errors']}",
        f"- cases isitright declined to decide: {counts['isitright_inconclusive']}",
        f"- isitright differs from the observed evaluator result: "
        f"{counts['isitright_differs_from_observed']}",
        f"- the hand reading differs from the observed result: "
        f"{counts['reading_differs_from_observed']}",
        "",
        "A count of zero differences means nothing for a case the evaluator did not run on: "
        "compare the first lines.",
        "",
        "## Environment",
        "",
        f"- python: {env['python'].splitlines()[0]}; platform: {env['platform']}; "
        f"sqlite: {env['sqlite']}",
        f"- isitright commit: {env['isitright_commit']} (source: {env['isitright_source']}; "
        f"uncommitted changes: "
        + (
            "unknown"
            if env["isitright_tree_changes"] is None
            else ("yes" if env["isitright_tree_changes"] else "no")
        )
        + ")",
        f"- installed packages: {len(env['installed_packages'])} (listed in results.json)",
        f"- dependencies: {', '.join(f'{k} {v}' for k, v in env['dependencies'].items())}",
        "",
        "## Cases",
        "",
        "| case | reading | observed | isitright | isitright vs observed | isitright vs reading |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in records:
        gap = r["isitright_differs_from_observed"]
        lines.append(
            f"| {r['id']} | {r['source_reading']} | {r['observed'] or r['evaluator_error'] or '-'} "
            f"| {r['isitright']} | {'DIFFERS' if gap else ('same' if gap is False else '-')} "
            f"| {'DIFFERS' if r['isitright_differs_from_reading'] else 'same'} |"
        )
    differing = [r["id"] for r in records if r["isitright_differs_from_observed"]]
    lines += ["", f"Cases where isitright differs from the observed evaluator result: {len(differing)}"]
    lines += [f"- {name}" for name in differing]
    read = [r["id"] for r in records if r["isitright_differs_from_reading"]]
    lines += ["", f"Cases where isitright differs from the hand reading of the source: {len(read)}"]
    lines += [f"- {name}" for name in read]
    (args.out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
