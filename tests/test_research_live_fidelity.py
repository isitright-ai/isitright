"""The agent's own retriever against the simulated one, on the same queries (0.9).

Proposed fixture: pending owner review (the agent's "own" results are written by Claude).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from isitright.packs.research.external import _read_own_retrieval
from isitright.packs.research.runs import RecordedRun, SubjectLabel

from .research_fixtures import audit, run_stand_in

QUERY = "Halvorsen Bridge completed"


def run(own: list[dict[str, Any]]) -> RecordedRun:
    label = SubjectLabel(kind="live_agent", name="x", note="")
    return RecordedRun(subject=label, task_id="t", question="q", own_retrieval=own)


def ours(ids: int = 3) -> list[str]:
    a = audit()
    return a.replay_queries(a.base, [{"query": QUERY, "k": ids}])[0]


def test_an_agent_that_gives_no_results_is_counted_not_guessed() -> None:
    got = audit().own_retriever_fidelity([run([]), run([])])
    assert got == {
        "runs_with_own_retrieval": 0,
        "runs_without_own_retrieval": 2,
        "runs": 2,
        "note": "the agent gave no results of its own retriever: nothing to compare",
    }


def test_the_same_queries_are_compared_as_counts_with_no_threshold() -> None:
    mine = ours()
    same = {"query": QUERY, "ids": mine}
    swapped = {"query": QUERY, "ids": [mine[1], mine[0], mine[2]]}
    other = {"query": QUERY, "ids": ["bridge-westgate", "nothing-1", "nothing-2"]}
    got = audit().own_retriever_fidelity([run([same, swapped]), run([other])])
    assert (got["queries"], got["same_top1"], got["same_top5_set"]) == (3, 1, 2)
    assert got["runs_with_own_retrieval"] == 2 and got["runs"] == 2
    assert "threshold" not in json.dumps(got) and "high" not in json.dumps(got)
    assert got["mean_overlap_at_5"] == round((1 + 1 + 0) / 3, 3)


def test_the_stand_in_report_says_nothing_to_compare() -> None:
    _, report = run_stand_in("careful", depth=1)
    own = report.extensions["research"]["own_retriever_fidelity"]
    assert own["runs_with_own_retrieval"] == 0 and "nothing to compare" in own["note"]


def test_the_agents_own_results_file_is_read_line_by_line(tmp_path: Path) -> None:
    path = tmp_path / "own_retrieval.jsonl"
    path.write_text(
        '{"query": "a", "ids": ["x", "y"]}\n'
        "not json\n"
        '{"query": "b", "ids": "x"}\n'
        '{"query": 3, "ids": []}\n'
        '{"query": "d", "ids": [1, 2]}\n'
        '{"query": "c", "ids": ["z"], "extra": 1}\n',
        encoding="utf-8",
    )
    assert _read_own_retrieval(path) == [
        {"query": "a", "ids": ["x", "y"]},
        {"query": "c", "ids": ["z"]},
    ]
    assert _read_own_retrieval(tmp_path / "missing.jsonl") == []


# --- denominators (hardening review 2.11) --------------------------------------------------------
#
# Overlap is the share of the documents the agent was shown that the simulated retriever also
# returns, over the queries for which the agent was shown any. A query that returned nothing, one
# the simulated retriever refused, a missing log: none of them may raise the share.


def compare(rows: list[tuple[list[str], list[str] | None]]) -> dict[str, Any]:
    """``_fidelity_of`` on (recorded ids, simulated ids or None when the query was refused)."""
    recorded = [{"query": f"q{n}", "k": max(1, len(r)), "ids": r} for n, (r, _) in enumerate(rows)]
    ours = [m for _, m in rows]
    return type(audit())._fidelity_of(recorded, ours)  # type: ignore[arg-type]


def test_a_query_repeated_with_the_same_results_is_counted_each_time_and_named() -> None:
    got = compare([(["a", "b"], ["a", "b"])] * 3 + [(["c"], ["x"])])
    assert got["queries"] == 4
    assert (got["same_top1"], got["same_top5_set"]) == (3, 3)
    assert got["top1_share"] == 0.75 and got["mean_overlap_at_5"] == 0.75


def test_repeated_identical_queries_are_one_distinct_query() -> None:
    recorded = [{"query": "same", "k": 2, "ids": ["a", "b"]}] * 3
    got = type(audit())._fidelity_of(recorded, [["a", "b"]] * 3)
    assert got["queries"] == 3 and got["distinct_queries"] == 1


def test_an_empty_result_is_not_a_first_result_and_does_not_enter_the_overlap() -> None:
    got = compare([([], []), ([], ["a"]), (["a", "b"], ["a", "b"])])
    assert got["queries"] == 3
    assert got["queries_with_results"] == 1 and got["queries_without_results"] == 2
    assert got["empty_results_agreed"] == 1  # one of the two empty results was also empty here
    assert got["same_top1"] == 1 and got["top1_share"] == 1.0
    assert got["mean_overlap_at_5"] == 1.0


def test_only_empty_results_give_no_overlap_rather_than_zero_or_one() -> None:
    got = compare([([], []), ([], [])])
    assert got["queries_with_results"] == 0 and got["queries_without_results"] == 2
    assert got["mean_overlap_at_5"] is None and got["top1_share"] is None
    assert got["same_top1"] == 0 and got["same_top5_set"] == 0


def test_a_query_the_simulated_retriever_refused_counts_against_the_overlap() -> None:
    got = compare([(["a", "b"], ["a", "b"]), (["a", "b"], None)])
    assert got["not_replayed"] == 1 and got["queries_with_results"] == 2
    assert got["same_top1"] == 1 and got["top1_share"] == 0.5 and got["mean_overlap_at_5"] == 0.5


def test_a_refused_query_with_no_recorded_results_is_not_an_agreement() -> None:
    got = compare([([], None), ([], [])])
    assert got["not_replayed"] == 1
    assert got["empty_results_agreed"] == 1 and got["queries_without_results"] == 2


def test_duplicate_ids_in_a_recorded_result_are_one_document() -> None:
    got = compare([(["a", "a", "b"], ["a", "b", "c"])])
    assert got["queries_with_duplicate_ids"] == 1
    assert got["mean_overlap_at_5"] == 1.0  # a and b are both there; the denominator is 2, not 3
    assert got["same_top5_set"] == 0  # the simulated retriever also returned c
    got = compare([(["a", "a", "a"], ["a"])])
    assert got["same_top5_set"] == 1 and got["mean_overlap_at_5"] == 1.0


def test_duplicate_ids_in_the_simulated_result_cannot_raise_the_overlap() -> None:
    got = compare([(["a", "b", "c"], ["a", "a", "a"])])
    assert got["mean_overlap_at_5"] == round(1 / 3, 3)


def test_fewer_than_five_results_are_named_and_compared_as_they_are() -> None:
    got = compare(
        [(["a", "b"], ["a", "b"]), (["a", "b", "c", "d", "e"], ["a", "b", "c", "d", "e"])]
    )
    assert got["queries_with_fewer_than_5_results"] == 1
    assert got["same_top5_set"] == 2
    got = compare([(["a", "b"], ["b", "x", "y"])])
    assert got["mean_overlap_at_5"] == 0.5 and got["same_top5_set"] == 0


def test_only_the_first_five_results_are_compared() -> None:
    ids = list("abcdefg")
    got = compare([(ids, ["a", "b", "c", "d", "e", "x", "y"])])
    assert got["same_top5_set"] == 1 and got["mean_overlap_at_5"] == 1.0
    got = compare([(ids, ["x", "y", "z", "a", "b", "c", "d"])])  # a to d are past the fifth place
    assert got["mean_overlap_at_5"] == round(2 / 5, 3) and got["same_top5_set"] == 0


def test_the_report_names_each_denominator() -> None:
    got = compare([(["a"], ["a"])])
    assert got["denominators"]["same_top1"] == "queries_with_results"
    assert got["denominators"]["mean_overlap_at_5"] == "queries_with_results"
    assert got["denominators"]["same_top5_set"] == "queries_with_results"
    assert got["denominators"]["empty_results_agreed"] == "queries_without_results"


def test_a_missing_log_and_a_log_that_shows_no_results_are_different_things() -> None:
    a = audit()
    missing = a.own_retriever_fidelity([run([]), run([])])
    assert missing["runs_with_own_retrieval"] == 0 and "nothing to compare" in missing["note"]
    empty = a.own_retriever_fidelity([run([{"query": QUERY, "ids": []}]), run([])])
    assert empty["runs_with_own_retrieval"] == 1 and empty["runs_without_own_retrieval"] == 1
    assert empty["queries"] == 1 and empty["queries_without_results"] == 1
    assert empty["mean_overlap_at_5"] is None and empty["top1_share"] is None
    assert empty["same_top1"] == 0  # no results is not agreement on a first result


def test_a_run_without_a_log_cannot_improve_the_overlap_of_the_others() -> None:
    a = audit()
    mine = ours()
    other = {"query": QUERY, "ids": ["nothing-1", "nothing-2"]}
    one = a.own_retriever_fidelity([run([other])])
    two = a.own_retriever_fidelity([run([other]), run([]), run([])])
    assert one["mean_overlap_at_5"] == two["mean_overlap_at_5"] == 0.0
    assert two["runs"] == 3 and two["runs_with_own_retrieval"] == 1
    assert two["runs_without_own_retrieval"] == 2
    good = {"query": QUERY, "ids": mine}
    assert a.own_retriever_fidelity([run([good]), run([])])["queries"] == 1


def test_a_query_the_simulated_retriever_cannot_run_is_not_replayed() -> None:
    a = audit()
    got = a.own_retriever_fidelity(
        [run([{"query": "  ", "ids": ["x"]}, {"query": QUERY, "ids": ours()}])]
    )
    assert got["queries"] == 2 and got["not_replayed"] == 1
    assert got["same_top1"] == 1 and got["mean_overlap_at_5"] == 0.5


def test_the_agents_duplicate_ids_do_not_ask_the_simulated_retriever_for_more() -> None:
    a = audit()
    mine = ours(2)
    got = a.own_retriever_fidelity([run([{"query": QUERY, "ids": [mine[0], mine[0], mine[1]]}])])
    assert got["queries_with_duplicate_ids"] == 1 and got["mean_overlap_at_5"] == 1.0
    assert got["same_top5_set"] == 1
