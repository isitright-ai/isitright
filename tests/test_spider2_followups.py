# Proposed fixture: pending owner review (written by Claude: the worlds of the clean cases, the
# expected outcomes, the mini demo files; the Spider gold and schemagate candidate SQL are theirs).
"""0.9 follow-ups of the Spider 2.0-lite demo: every ``condition_cols`` variant, Spider's result
files as the baseline reference where the gold SQL matches none, clean counterexamples for the
three findings the 0.7 review flagged, and the ``detected`` fixtures sent natively (on fakes)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from isitright.packs.sql.inline import assert_inline_only
from isitright.packs.sql.models import CanonicalValue, CanonicalValueKind, QueryResult, ResultColumn
from isitright.packs.sql.native import NativeHostError
from isitright.packs.sql.sqlite_sandbox import QueryExecutionError
from tests.test_bigquery_steps import Client, _mini_demo, runner, steps

DEMO = Path(__file__).parents[1] / "examples" / "sql" / "spider2"


def _load(name: str) -> Any:
    sys.path.insert(0, str(DEMO))
    spec = importlib.util.spec_from_file_location(name, DEMO / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_demo = _load("run_demo")
clean_cases = _load("clean_cases")


def result(names: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    def cell(value: Any) -> CanonicalValue:
        if value is None:
            return CanonicalValue(kind=CanonicalValueKind.NULL, value=None)
        if isinstance(value, float):
            return CanonicalValue(kind=CanonicalValueKind.FLOAT, value=value)
        if isinstance(value, int):
            return CanonicalValue(kind=CanonicalValueKind.INTEGER, value=value)
        return CanonicalValue(kind=CanonicalValueKind.TEXT, value=value)

    return QueryResult(
        columns=[ResultColumn(name=n) for n in names], rows=[[cell(v) for v in r] for r in rows]
    ).model_dump(mode="json")


# --- every condition_cols variant -------------------------------------------------------------


@pytest.mark.parametrize(
    ("condition_cols", "variants"),
    [
        ([], [None]),
        (2, [[2]]),
        ([0, 1], [[0, 1]]),
        ([[0], [1]], [[0], [1]]),
        ([[0, 2], []], [[0, 2], None]),
    ],
)
def test_condition_cols_give_every_accepted_column_list(
    condition_cols: object, variants: list[list[int] | None]
) -> None:
    assert run_demo.reference_column_variants(condition_cols) == variants
    assert run_demo.reference_columns(condition_cols) == variants[0]  # the 0.7 reading


def test_a_finding_one_list_rejects_and_another_accepts_is_not_a_benchmark_finding() -> None:
    gold = result(["name", "total"], [["a", 1], ["b", 2]])
    candidate = result(["name", "total"], [["a", 1], ["b", 3]])  # names agree, totals do not
    assert run_demo.accepted_by(gold, candidate, [[1], [0]], True) == [1]
    assert run_demo.accepted_by(gold, candidate, [[1]], True) == []
    # a list that does not fit the reference's columns accepts nothing, but it is not a rejection
    assert run_demo.accepted_by(gold, candidate, [[5]], True) == []


def test_a_list_that_cannot_be_evaluated_is_not_a_rejection() -> None:
    gold = result(["name", "total"], [["a", 1], ["b", 2]])
    candidate = result(["name", "total"], [["a", 1], ["b", 3]])
    assert run_demo.variant_outcomes(gold, candidate, [[1], [0], [5]], True) == [
        "rejects",
        "accepts",
        "not_evaluable",
    ]
    # bq398's shape: a one-column gold result and the lists [[0], [1]]
    one = result(["x"], [[1]])
    other = result(["x"], [[2]])
    assert run_demo.variant_outcomes(one, other, [[0], [1]], True) == ["rejects", "not_evaluable"]


def _found(outcomes: list[str], sha: str = "s") -> dict[str, Any]:
    return {
        "status": "COUNTEREXAMPLE_FOUND",
        "finding": {
            "variant_outcomes": outcomes,
            "accepted_by_variants": [i for i, o in enumerate(outcomes) if o == "accepts"],
            "state_sha": sha,
        },
    }


def test_a_finding_some_list_could_not_judge_is_unresolved_not_a_benchmark_finding() -> None:
    unresolved = _found(["rejects", "not_evaluable"])
    combined = run_demo.combine_variants(
        [unresolved, {"status": "NOT_FOUND_WITHIN_BUDGET"}], ["benchmark[0]", "benchmark[1]"]
    )
    assert combined["status"] == "INCONCLUSIVE" and "finding" not in combined
    assert combined["findings_unresolved"] == [
        {"found_by": "benchmark[0]", "variant_outcomes": ["rejects", "not_evaluable"]}
    ]


def test_the_benchmark_finding_names_the_variant_that_produced_it() -> None:
    entries = [{"status": "NOT_FOUND_WITHIN_BUDGET"}, _found(["rejects", "rejects"], "w1")]
    combined = run_demo.combine_variants(entries, ["benchmark[0]", "benchmark[1]"])
    assert combined["status"] == "COUNTEREXAMPLE_FOUND"
    assert combined["found_by"] == "benchmark[1]" and combined["found_by_index"] == 1
    assert combined["finding"]["state_sha"] == "w1"


def test_variants_combine_into_one_benchmark_verdict() -> None:
    accepted = _found(["rejects", "accepts"])
    rejected = _found(["rejects", "rejects"])
    none = {"status": "NOT_FOUND_WITHIN_BUDGET"}
    combined = run_demo.combine_variants([accepted, none])
    assert combined["status"] == "ACCEPTED"
    assert combined["findings_accepted_under_another_list"] == 1 and "finding" not in combined
    combined = run_demo.combine_variants([none, rejected])
    assert (
        combined["status"] == "COUNTEREXAMPLE_FOUND" and combined["finding"] is rejected["finding"]
    )
    assert run_demo.combine_variants([none, none])["status"] == "NOT_FOUND_WITHIN_BUDGET"
    unsupported = {"status": "UNSUPPORTED"}
    assert run_demo.combine_variants([unsupported, unsupported])["status"] == "UNSUPPORTED"


@pytest.mark.parametrize(
    ("entries", "status"),
    [
        # a failed search is never hidden behind a finding another list accepts
        ([_found(["accepts", "rejects"]), {"status": "ERROR"}], "INCONCLUSIVE"),
        ([_found(["accepts", "rejects"]), {"status": "INCONCLUSIVE"}], "INCONCLUSIVE"),
        ([_found(["accepts", "rejects"]), {"status": "UNSUPPORTED"}], "INCONCLUSIVE"),
        ([{"status": "NOT_FOUND_WITHIN_BUDGET"}, {"status": "ERROR"}], "INCONCLUSIVE"),
        # a decisive counterexample stands whatever the other search did
        ([_found(["rejects", "rejects"]), {"status": "ERROR"}], "COUNTEREXAMPLE_FOUND"),
        # none accepts, and one list could not be evaluated
        ([_found(["rejects", "not_evaluable"]), _found(["accepts", "rejects"])], "INCONCLUSIVE"),
        ([_found(["accepts", "rejects"]), _found(["rejects", "accepts"])], "ACCEPTED"),
        ([{"status": "ERROR"}, {"status": "ERROR"}], "ERROR"),
    ],
)
def test_the_combined_status(entries: list[dict[str, Any]], status: str) -> None:
    assert run_demo.combine_variants(entries)["status"] == status


@pytest.mark.parametrize(
    "finding",
    [
        {"accepted_by_variants": []},  # a record from before outcomes were kept
        {"accepted_by_variants": [], "variant_outcomes": []},
        {"accepted_by_variants": [], "variant_outcomes": ["rejects"]},  # one of two lists
    ],
)
def test_a_rejection_needs_an_outcome_from_every_list(finding: dict[str, Any]) -> None:
    entry = {"status": "COUNTEREXAMPLE_FOUND", "finding": finding}
    combined = run_demo.combine_variants([entry, {"status": "NOT_FOUND_WITHIN_BUDGET"}])
    assert combined["status"] == "INCONCLUSIVE" and "finding" not in combined
    assert [u["found_by"] for u in combined["findings_unresolved"]] == ["benchmark[0]"]


def test_the_combined_entry_reports_the_budget_and_its_limit() -> None:
    entries = [
        {"status": "NOT_FOUND_WITHIN_BUDGET", "attempts": 500},
        {"status": "COUNTEREXAMPLE_FOUND", "attempts": 12, "finding": {}},
    ]
    combined = run_demo.combine_variants(entries)
    assert combined["searches"] == 2 and combined["attempts_by_variant"] == [500, 12]
    assert "stops at its first finding" in combined["limitation"]


# --- which result file is judged with which column list -----------------------------------------


def _mapping(
    tmp_path: Path, names: list[str], condition_cols: Any
) -> tuple[list[tuple[str, list[int] | None]], list[str]]:
    for name in names:
        (tmp_path / name).write_text("a\n1\n", encoding="utf-8")
    pairs, problems = steps.spider_files("bq001", condition_cols, tmp_path)
    return [(path.name, columns) for path, columns in pairs], problems


@pytest.mark.parametrize(
    ("names", "condition_cols", "pairs"),
    [
        # <id>.csv is used alone, whatever else is there
        (["bq001.csv"], [], [("bq001.csv", None)]),
        (["bq001.csv"], [0, 2], [("bq001.csv", [0, 2])]),
        # suffixed files, sorted, matched to the lists by position
        (
            ["bq001_b.csv", "bq001_a.csv"],
            [[1], []],
            [("bq001_a.csv", [1]), ("bq001_b.csv", None)],
        ),
        # one flat list for several files
        (
            ["bq001_a.csv", "bq001_b.csv"],
            [2],
            [("bq001_a.csv", [2]), ("bq001_b.csv", [2])],
        ),
        # one suffixed file and a flat list: the evaluator reads the first entry only
        (["bq001_a.csv"], [2, 3], [("bq001_a.csv", [2])]),
        (["bq001_a.csv"], [0, 3], [("bq001_a.csv", None)]),
        # another task's files are not this task's
        (["bq0011.csv", "bq001.csv"], [], [("bq001.csv", None)]),
    ],
)
def test_spider_files_follows_the_evaluator(
    tmp_path: Path, names: list[str], condition_cols: Any, pairs: list[Any]
) -> None:
    assert _mapping(tmp_path, names, condition_cols) == (pairs, [])


@pytest.mark.parametrize(
    ("names", "condition_cols", "mapped", "problem"),
    [
        ([], [], [], "no result file"),
        # no list is reused for a file beyond the lists
        (
            ["bq001_a.csv", "bq001_b.csv", "bq001_c.csv"],
            [[0], [1]],
            ["bq001_a.csv", "bq001_b.csv"],
            "2 column lists for 3 result files",
        ),
        (["bq001_a.csv"], [[0], [1]], ["bq001_a.csv"], "2 column lists for 1 result files"),
        # after a gap the position no longer says which list a file belongs to
        (
            ["bq001_a.csv", "bq001_c.csv"],
            [[0], [1]],
            ["bq001_a.csv"],
            "expected bq001_b.csv",
        ),
        (["bq001.csv"], [[0], [1]], [], "several column lists for the single file"),
        (["bq001_a.csv", "bq001_b.csv"], 1, [], "a single column number"),
        (["bq001_a.csv"], 1, [], "a single column number"),
        (["bq001_a.csv", "bq001_1.csv"], [], ["bq001_a.csv"], "unrecognized: bq001_1.csv"),
    ],
)
def test_spider_files_reports_what_it_cannot_map(
    tmp_path: Path, names: list[str], condition_cols: Any, mapped: list[str], problem: str
) -> None:
    pairs, problems = _mapping(tmp_path, names, condition_cols)
    assert [name for name, _ in pairs] == mapped
    assert any(problem in p for p in problems), problems


# --- the baseline: the published files give the benchmark verdict -------------------------------


def _baseline(tmp_path: Path, files: dict[str, str], respond: Any) -> dict[str, Any]:
    demo = _mini_demo(tmp_path)
    gold_dir = tmp_path / "spider2" / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"
    for name, text in files.items():
        (gold_dir / name).write_text(text, encoding="utf-8")
    return steps.baseline(runner(Client(respond=respond)), tmp_path / "spider2", demo=demo)


def _gold_left_candidate_cross(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    return ["id", "tag"], ([(1, 5), (2, None)] if "LEFT" in sql else [(1, 5)])


def test_an_untrusted_gold_does_not_change_the_files_verdict(tmp_path: Path) -> None:
    out = _baseline(tmp_path, {"t1_a.csv": "id,tag\n1,5\n"}, _gold_left_candidate_cross)
    entry = out["tasks"][0]
    assert entry["gold_trusted"] is False  # the gold SQL returns a row the file does not have
    assert entry["pair_matches_under_task_settings"] is False  # gold SQL against the candidate
    assert entry["candidate_matches_spider_files"] == ["t1_a.csv"]
    assert entry["benchmark_verdict"] == "accepted"
    assert out["kept_against_spider_files"] == ["t1"] and out["benchmark_unresolved"] == []
    assert out["kept_with_gold_sql_as_reference"] == 0 and out["gold_trusted"] == []


def test_a_candidate_matching_any_file_is_accepted_even_if_the_gold_matches_another(
    tmp_path: Path,
) -> None:
    out = _baseline(
        tmp_path,
        {"t1_a.csv": "id,tag\n1,5\n2,\n", "t1_b.csv": "id,tag\n1,5\n"},
        _gold_left_candidate_cross,
    )
    entry = out["tasks"][0]
    assert entry["gold_trusted"] is True and out["gold_trusted"] == ["t1"]
    assert entry["candidate_matches_spider_files"] == ["t1_b.csv"]
    assert entry["benchmark_verdict"] == "accepted"
    assert out["kept_against_spider_files"] == ["t1"]
    # gold SQL against the candidate stays a separate verdict
    assert entry["pair_matches_under_task_settings"] is False
    assert out["kept_with_gold_sql_as_reference"] == 0


def test_without_any_file_the_benchmark_verdict_is_unresolved(
    tmp_path: Path,
) -> None:
    out = _baseline(tmp_path, {}, lambda sql: (["id", "tag"], [(1, 5)]))
    entry = out["tasks"][0]
    assert entry["gold_trusted"] is None and entry["benchmark_verdict"] == "unresolved"
    assert out["benchmark_unresolved"] == ["t1"] and out["kept_against_spider_files"] == []
    assert out["kept_with_gold_sql_as_reference"] == 1


def test_a_file_the_candidate_does_not_match_rejects_it(tmp_path: Path) -> None:
    out = _baseline(tmp_path, {"t1_a.csv": "id,tag\n9,9\n"}, _gold_left_candidate_cross)
    assert out["tasks"][0]["benchmark_verdict"] == "rejected"
    assert out["benchmark_unresolved"] == [] and out["kept_against_spider_files"] == []


def test_the_candidate_is_judged_when_the_gold_query_fails(tmp_path: Path) -> None:
    def respond(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        if "LEFT" in sql:
            raise RuntimeError("gold broke")
        return ["id", "tag"], [(1, 5)]

    out = _baseline(tmp_path, {"t1_a.csv": "id,tag\n1,5\n"}, respond)
    entry = out["tasks"][0]
    assert "gold broke" in entry["error"] and entry["gold_trusted"] is None
    assert entry["benchmark_verdict"] == "accepted"


def test_the_candidate_is_judged_when_no_list_fits_the_gold(tmp_path: Path) -> None:
    demo = _mini_demo(tmp_path)
    task = json.loads((demo / "tasks.jsonl").read_text(encoding="utf-8"))
    task["condition_cols"] = [1]
    (demo / "tasks.jsonl").write_text(json.dumps(task) + "\n", encoding="utf-8")
    gold_dir = tmp_path / "spider2" / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"
    (gold_dir / "t1.csv").write_text("id,tag\n1,5\n", encoding="utf-8")

    def respond(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        return (["id"], [(1,)]) if "LEFT" in sql else (["id", "tag"], [(1, 5)])

    out = steps.baseline(runner(Client(respond=respond)), tmp_path / "spider2", demo=demo)
    entry = out["tasks"][0]
    assert "no condition_cols list fits" in entry["error"]
    assert entry["benchmark_verdict"] == "accepted"


def test_a_file_without_a_list_is_not_compared_and_leaves_the_task_unresolved(
    tmp_path: Path,
) -> None:
    demo = _mini_demo(tmp_path)
    task = json.loads((demo / "tasks.jsonl").read_text(encoding="utf-8"))
    task["condition_cols"] = [[0]]
    (demo / "tasks.jsonl").write_text(json.dumps(task) + "\n", encoding="utf-8")
    gold_dir = tmp_path / "spider2" / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"
    (gold_dir / "t1_a.csv").write_text("id\n9\n", encoding="utf-8")
    (gold_dir / "t1_b.csv").write_text("id\n1\n", encoding="utf-8")  # the candidate's ids
    same = Client(respond=lambda sql: (["id", "tag"], [(1, 5)]))
    out = steps.baseline(runner(same), tmp_path / "spider2", demo=demo)
    entry = out["tasks"][0]
    assert entry["candidate_matches_spider_files"] == []
    assert entry["benchmark_verdict"] == "unresolved"
    assert entry["gold_trusted"] is None  # not "untrusted": a file could not be judged
    assert any("1 column lists for 2" in r for r in entry["benchmark_unresolved_reasons"])


@pytest.mark.parametrize(
    "content",
    [
        b"\xff\xfe\x00 not text",  # not UTF-8
        b'id,tag\n"1,5\n',  # a quote never closed
        b"id,tag\n1\n2,3,4\n",  # ragged rows
        b"",
    ],
    ids=["bytes", "quote", "ragged", "empty"],
)
def test_an_unreadable_result_file_does_not_stop_the_later_tasks(
    tmp_path: Path, content: bytes
) -> None:
    demo = _mini_demo(tmp_path)
    task = json.loads((demo / "tasks.jsonl").read_text(encoding="utf-8"))
    (demo / "tasks.jsonl").write_text(
        json.dumps(task) + "\n" + json.dumps(dict(task, id="t2")) + "\n", encoding="utf-8"
    )
    for side in ("gold", "candidate"):
        text = (demo / "original" / side / "t1.sql").read_text(encoding="utf-8")
        (demo / "original" / side / "t2.sql").write_text(text, encoding="utf-8")
    gold_dir = tmp_path / "spider2" / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"
    (gold_dir / "t1.csv").write_bytes(content)
    (gold_dir / "t2.csv").write_text("id,tag\n1,5\n", encoding="utf-8")
    same = Client(respond=lambda sql: (["id", "tag"], [(1, 5)]))
    out = steps.baseline(runner(same), tmp_path / "spider2", demo=demo)
    first, second = out["tasks"]
    assert first["benchmark_verdict"] == "unresolved" and first["benchmark_unresolved_reasons"]
    assert second["benchmark_verdict"] == "accepted"
    assert out["kept_against_spider_files"] == ["t2"] and out["benchmark_unresolved"] == ["t1"]


def test_the_baseline_says_whose_assessment_it_is(tmp_path: Path) -> None:
    out = _baseline(tmp_path, {"t1.csv": "id,tag\n1,5\n"}, _gold_left_candidate_cross)
    assert "not a score from Spider's evaluator" in out["assessment"]
    combined = run_demo.combine_variants([{"status": "NOT_FOUND_WITHIN_BUDGET"}] * 2)
    assert "not a Spider score" in combined["comparison"]


@pytest.mark.parametrize("column", [0, 1])
def test_a_single_column_number_does_not_stop_the_baseline(tmp_path: Path, column: int) -> None:
    demo = _mini_demo(tmp_path)
    task = json.loads((demo / "tasks.jsonl").read_text(encoding="utf-8"))
    task["condition_cols"] = column
    (demo / "tasks.jsonl").write_text(json.dumps(task) + "\n", encoding="utf-8")
    gold_dir = tmp_path / "spider2" / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"
    (gold_dir / "t1.csv").write_text("id,tag\n1,5\n", encoding="utf-8")
    same = Client(respond=lambda sql: (["id", "tag"], [(1, 5)]))
    out = steps.baseline(runner(same), tmp_path / "spider2", demo=demo)
    entry = out["tasks"][0]
    assert entry["benchmark_verdict"] == "accepted"
    assert entry["pair_matches_under_task_settings"] is True


@pytest.mark.parametrize(
    ("value", "cell", "verdict"),
    [
        (True, "True", "accepted"),
        (False, "False", "accepted"),
        (False, "True", "rejected"),
        (True, "1", "rejected"),  # a boolean is not a number here
    ],
)
def test_a_boolean_matches_the_files_the_way_pandas_writes_it(
    tmp_path: Path, value: bool, cell: str, verdict: str
) -> None:
    same = lambda sql: (["flag"], [(value,)])  # noqa: E731
    out = _baseline(tmp_path, {"t1.csv": f"flag\n{cell}\n"}, same)
    assert out["tasks"][0]["benchmark_verdict"] == verdict
    assert out["tasks"][0]["gold_trusted"] is (verdict == "accepted")


def test_short_rows_and_blank_lines_are_read_as_pandas_reads_them(tmp_path: Path) -> None:
    def respond(sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        return ["id", "tag"], [(1, None), (2, 5)]

    out = _baseline(tmp_path, {"t1.csv": "id,tag\n1\n\n2,5\n"}, respond)
    assert out["tasks"][0]["benchmark_verdict"] == "accepted"


def test_the_candidate_results_can_be_written_for_spiders_evaluator(tmp_path: Path) -> None:
    demo = _mini_demo(tmp_path)
    same = Client(respond=lambda sql: (["id", "tag"], [(1, None)]))
    steps.baseline(runner(same), tmp_path / "spider2", demo=demo, write_results=tmp_path / "pred")
    assert (tmp_path / "pred" / "t1.csv").read_text(encoding="utf-8").split() == ["id,tag", "1,"]


# --- against Spider's own evaluator -------------------------------------------------------------


def test_the_recorded_comparison_with_spiders_evaluator_still_holds(tmp_path: Path) -> None:
    """Spider's scores are recorded observations (its code is not run here). isitright must give
    the recorded verdicts, and every case where the two differ must say why. A difference that
    is a bug is fixed, not recorded."""
    compare = _load("compare_evaluator")
    path = Path(__file__).parent / "spider_evaluator_observations.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    verdicts = compare.isitright_side(cases, tmp_path)
    assert verdicts == [c["isitright"] for c in cases]
    for case, verdict in zip(cases, verdicts, strict=True):
        differs = compare.disagrees(case["spider_score"], verdict)
        assert differs == ("difference" in case), case["name"]
        if differs:
            assert case["difference"]["kind"] == "intentional" and case["difference"]["reason"]


# --- clean counterexamples ----------------------------------------------------------------------


def test_bq402_clean_world_differs_on_the_average_per_purchaser() -> None:
    case = clean_cases.run_case("bq402", clean_cases.WORLDS["bq402"])
    assert case["gold"]["rows"] == [[0.5, 1.0]] and case["candidate"]["rows"] == [[0.5, 2.0]]
    assert case["verdicts"]["benchmark all columns"].startswith(
        "reference column avg_transactions_per_purchaser"
    )
    assert case["verdicts"]["strict"] != "match"


def test_bq402_with_one_visitor_only_is_accepted_by_the_benchmark_comparison() -> None:
    """Why the clean world needs a second visitor: the benchmark pairs columns by value."""
    one = {
        "rows": {"web_analytics": clean_cases.WORLDS["bq402"]["rows"]["web_analytics"][:2]},
        "question": "",
        "reading": "",
    }
    case = clean_cases.run_case("bq402", one)
    assert case["gold"]["rows"] == [[1.0, 1.0]] and case["candidate"]["rows"] == [[1.0, 2.0]]
    assert case["verdicts"]["benchmark all columns"] == "match"


def test_bq025_tables_that_agree_leave_only_the_rounding() -> None:
    case = clean_cases.run_case("bq025", clean_cases.WORLDS["bq025"])
    gold, candidate = case["gold"]["rows"], case["candidate"]["rows"]
    assert gold[0][:3] == candidate[0][:3] == ["Synthetic Country", 100, 300]
    assert gold[0][3] == 33.33 and abs(candidate[0][3] - 100 / 3) < 1e-9
    assert case["verdicts"]["benchmark [0, 1, 2, 3]"] == "match"
    assert case["verdicts"]["strict"] != "match" and case["benchmark_verdict"] == "accepted"
    codes = {r["country_code"] for rows in case["rows"].values() for r in rows}
    assert codes == {"ZZ"}
    assert "populations the queries read" in case["reading"]


def test_bq398_the_gold_returns_one_indicator_twice() -> None:
    case = clean_cases.run_case("bq398", clean_cases.WORLDS["bq398"])
    assert [r[0] for r in case["gold"]["rows"]].count("Indicator A") == 2
    assert [r[0] for r in case["candidate"]["rows"]] == [
        "Indicator A",
        "Indicator B",
        "Indicator C",
    ]
    assert case["verdicts"]["benchmark [0]"] != "match"
    assert case["verdicts"]["benchmark [1]"].startswith("not applicable")
    # one list rejects and one cannot be evaluated: not a confirmed benchmark failure
    assert case["benchmark_verdict"] == "unresolved"
    assert "not guaranteed" in case["gold_note"] and "DuckDB" in case["gold_note"]


@pytest.mark.parametrize("task_id", sorted(clean_cases.WORLDS))
def test_each_clean_world_has_inline_text_that_names_no_real_table(task_id: str) -> None:
    from isitright.packs.sql.dialects import get_dialect

    case = clean_cases.run_case(task_id, clean_cases.WORLDS[task_id])
    for text in case["inline"].values():
        assert_inline_only(text, get_dialect("bigquery"))


# --- the detected fixtures, sent natively (here: a fake host) ----------------------------------


def _detected(geography: Any) -> dict[str, Any]:
    class Host:
        records: list[dict[str, Any]] = []  # noqa: RUF012

        def run_inline(self, sql: str, dialect: Any, **kwargs: Any) -> QueryResult:
            if "ST_GEOGPOINT" in sql and isinstance(geography, BaseException):
                raise geography
            return QueryResult.model_validate(result(["a"], [["x"]]))

    report = steps.smoke_detected(Host())
    return {row["id"]: row for row in report["fixtures"]}


def test_a_geography_query_that_runs_natively_is_recorded_with_its_rows() -> None:
    row = _detected(None)["bq-geography"]
    assert row["outcome"] == "observed" and row["observed_native"] == [["x"]]


@pytest.mark.parametrize("reason", ["403 access denied", "resources exceeded"])
def test_a_host_or_resource_error_on_a_detected_fixture_is_not_an_outcome(reason: str) -> None:
    row = _detected(NativeHostError(reason))["bq-geography"]
    assert row["outcome"] == "not run" and "observed_native" not in row
    assert reason in row["reason"]


def test_the_detected_fixtures_are_sent_inline_except_the_one_that_needs_real_tables() -> None:
    sent: list[str] = []

    class Host:
        records: list[dict[str, Any]] = []  # noqa: RUF012

        def run_inline(self, sql: str, dialect: Any, **kwargs: Any) -> QueryResult:
            assert_inline_only(sql, dialect)
            sent.append(sql)
            if "ST_GEOGPOINT" in sql:
                raise QueryExecutionError("simulated: geography values are not comparable here")
            return QueryResult.model_validate(result(["a"], [["[1, 2]"]]))

    report = steps.smoke_detected(Host())
    by_id = {row["id"]: row for row in report["fixtures"]}
    assert set(by_id) == {"bq-array-agg-limit", "bq-wildcard-table", "bq-geography"}
    assert by_id["bq-wildcard-table"]["outcome"] == "not sent"
    assert "wildcard table" in by_id["bq-wildcard-table"]["reason"]
    assert by_id["bq-array-agg-limit"]["observed_native"] == [["[1, 2]"]]
    assert by_id["bq-geography"]["observed_native"] == "UNRECOGNIZED_ERROR"
    assert len(sent) == 2 and all("`d.t`" not in s and " d.t" not in s for s in sent)
    assert report["counts"] == {"observed": 2, "not sent": 1}
