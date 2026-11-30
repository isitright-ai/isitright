# Proposed fixture: pending owner review.
"""Compare isitright's assessment with Spider's own evaluator on small synthetic result files.

    python compare_evaluator.py CASES.json --spider2 <Spider2 checkout> --python <python> [--write]

This runs ``spider2-lite/evaluation_suite/evaluate.py`` of your checkout, which is third-party code:
read it first. ``--python`` is an interpreter that has its imports (pandas, google-cloud-bigquery,
tqdm), best in an environment of its own. The evaluator runs in ``exec_result`` mode on files made
here, in a temporary directory, with an environment that holds no credentials. Nothing is sent
anywhere. Without ``--spider2`` only isitright's side is computed and printed.

Each case of ``CASES.json`` has the candidate's result (``columns``, ``rows``), Spider's settings
(``condition_cols``, ``ignore_order``) and the result files by name suffix (``""`` for
``<id>.csv``, ``"_a"`` and so on) as CSV text. ``--write`` records both sides in the file.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bigquery_steps  # noqa: E402


def instance_id(index: int) -> str:
    return f"bq{9000 + index}"


class _Runner:
    """Stands in for BigQuery: the candidate query of each case returns the case's result."""

    dry_run_only = False

    def __init__(self, cases: list[dict[str, Any]]) -> None:
        self.cases = {instance_id(i): case for i, case in enumerate(cases)}

    def run(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        case = self.cases[sql.split()[1]]
        return list(case["columns"]), [tuple(row) for row in case["rows"]]

    def summary(self) -> dict[str, Any]:
        return {}


def isitright_side(cases: list[dict[str, Any]], work: Path) -> list[str]:
    """Write the cases' files under ``work`` and return isitright's verdict per case. The baseline
    also saves each candidate result under ``work/pred``, which is what the evaluator reads."""
    gold = work / "spider2-lite" / "evaluation_suite" / "gold"
    (gold / "exec_result").mkdir(parents=True)
    demo = work / "demo"
    for side in ("gold", "candidate"):
        (demo / "original" / side).mkdir(parents=True)
    tasks, standards = [], []
    for index, case in enumerate(cases):
        name = instance_id(index)
        for suffix, text in case["files"].items():
            (gold / "exec_result" / f"{name}{suffix}.csv").write_bytes(text.encode("utf-8"))
        settings = {"condition_cols": case["condition_cols"], "ignore_order": case["ignore_order"]}
        tasks.append({"id": name, **settings})
        standards.append({"instance_id": name, **settings})
        for side in ("gold", "candidate"):
            (demo / "original" / side / f"{name}.sql").write_text(
                f"-- {name} {side}\nSELECT 1", encoding="utf-8"
            )
    (demo / "tasks.jsonl").write_text(
        "".join(json.dumps(t) + "\n" for t in tasks), encoding="utf-8"
    )
    (gold / "spider2lite_eval.jsonl").write_text(
        "".join(json.dumps(s) + "\n" for s in standards), encoding="utf-8"
    )
    report = bigquery_steps.baseline(
        _Runner(cases),  # type: ignore[arg-type]
        work,
        demo=demo,
        write_results=work / "pred",
    )
    return [entry["benchmark_verdict"] for entry in report["tasks"]]


def official_side(spider2: Path, python: str, work: Path, count: int) -> list[int]:
    """Spider's score per case, from its evaluator run on the files under ``work``."""
    suite = spider2.resolve() / "spider2-lite" / "evaluation_suite"
    home = work / "home"
    home.mkdir()
    keep = ("SystemRoot", "SYSTEMROOT", "PATH", "LANG")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env.update({name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
    env.update({name: str(home) for name in ("TEMP", "TMP", "TMPDIR")})
    done = subprocess.run(
        [
            python,
            "-I",
            str(suite / "evaluate.py"),
            "--mode",
            "exec_result",
            "--result_dir",
            str(work / "pred"),
            "--gold_dir",
            str(work / "spider2-lite" / "evaluation_suite" / "gold"),
            "--max_workers",
            "1",
        ],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("{'bq9")]
    if done.returncode or not lines:
        raise SystemExit(f"the evaluator failed:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")
    scores = ast.literal_eval(lines[-1])
    return [int(scores[instance_id(i)]) for i in range(count)]


def disagrees(score: int, verdict: str) -> bool:
    """Spider's 1 against ``accepted``; its 0 covers both ``rejected`` and ``unresolved``."""
    return (score == 1) != (verdict == "accepted")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cases", type=Path)
    parser.add_argument("--spider2", type=Path, help="Spider2 checkout; its evaluator is run")
    parser.add_argument("--python", default=sys.executable, help="interpreter for the evaluator")
    parser.add_argument("--write", action="store_true", help="record both sides in CASES.json")
    args = parser.parse_args(argv)
    book = json.loads(args.cases.read_text(encoding="utf-8"))
    cases = book["cases"]
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        verdicts = isitright_side(cases, work)
        scores = (
            official_side(args.spider2, args.python, work, len(cases)) if args.spider2 else None
        )
    for index, case in enumerate(cases):
        score = None if scores is None else scores[index]
        mark = "" if score is None or not disagrees(score, verdicts[index]) else "  DIFFERS"
        print(f"{case['name']}: spider={score} isitright={verdicts[index]}{mark}")
        if args.write:
            case["isitright"] = verdicts[index]
            if score is not None:
                case["spider_score"] = score
    if args.write:
        args.cases.write_text(json.dumps(book, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
