"""What the docs say about evidence they cannot give: each claim is checked as a sentence.

These pin statements that keep the documentation from overclaiming: the memory limit is
approximate, the example uniqueness rule shows how a wrong assumption hides a bug, the Presto
family has four separate levels of support, the 10% stopping share is a heuristic measured on one
scenario, and frozen screening has not been shown to cut live runs without losing findings.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def page(name: str) -> str:
    """A docs page as one line of text, so a sentence may span the lines of the source."""
    return re.sub(r"\s+", " ", (ROOT / "docs" / name).read_text(encoding="utf-8"))


def test_the_data_quick_start_says_the_memory_limit_is_not_a_guaranteed_bound() -> None:
    text = page("get-started/data.md")
    assert "approximate protection, not a guaranteed upper bound on memory" in text


def test_the_bigquery_quick_start_presents_the_uniqueness_rule_as_a_danger_as_well() -> None:
    text = page("get-started/data-warehouses.md")
    assert "shows the danger of a wrong domain assumption" in text
    assert "if any customer in your data has two orders" in text


def test_the_domain_constraints_page_says_a_rule_can_hide_a_real_bug() -> None:
    text = page("sql/domain-constraints.md")
    assert "A rule that does not hold in your data hides a real bug" in text


def test_the_presto_family_has_four_levels_that_are_not_run_together() -> None:
    text = page("sql/data-warehouses.md")
    for level in (
        "Presto-family SQL searched on DuckDB: emulated",
        "Native fidelity: tested on Trino",
        "PrestoDB connection: implemented",
        "PrestoDB native fidelity: not established",
    ):
        assert level in text, level


def test_the_ten_percent_share_is_called_a_heuristic_measured_on_one_scenario() -> None:
    for name in ("concepts/live-agents.md", "agents/run-an-audit.md"):
        text = page(name)
        assert "heuristic" in text and "not established outside the shop" in text, name
    live = page("concepts/live-agents.md")
    assert "run savings against the findings kept" in live


def test_screening_is_not_claimed_to_cut_live_runs_without_losing_findings() -> None:
    text = page("concepts/live-agents.md")
    assert "has not been shown to reduce live runs without losing genuine findings" in text
    assert "frozen findings did not transfer to a live agent that wrote new code" in page("data.md")
