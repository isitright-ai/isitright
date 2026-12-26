"""The description, the limits page and the line every Markdown report links it with."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import typer.main

import isitright
from isitright.cli import app
from isitright.core.limits import LIMITS_LINE, LIMITS_URL

ROOT = Path(__file__).resolve().parents[1]
TAGLINE = "Stress-test agent evals: Does your eval case still pass when the data changes?"


def _flat(path: Path) -> str:
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


def _page() -> str:
    return _flat(ROOT / "docs" / "limits.md")


# --- one description everywhere ---------------------------------------------------------------


def test_every_surface_uses_the_same_description() -> None:
    assert _flat(ROOT / "README.md").startswith(f"# isitright **{TAGLINE}**")
    assert _flat(ROOT / "docs" / "index.md").startswith(f"# isitright **{TAGLINE}**")
    assert f"> {TAGLINE} " in _flat(ROOT / "docs" / "llms.txt")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["description"] == TAGLINE
    site = tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
    assert site["site_description"] == TAGLINE
    assert typer.main.get_command(app).help is not None
    assert TAGLINE in str(app.info.help)
    assert isitright.__doc__ is not None and "stress-tests agent evals" in isitright.__doc__


def test_the_description_says_what_data_covers() -> None:
    for path in (ROOT / "README.md", ROOT / "docs" / "index.md"):
        assert '"Data" here means whatever your agent works with' in _flat(path), path.name


def test_the_old_wider_description_is_gone() -> None:
    old = "find valid changes to the world under which a pass no longer holds"
    for path in ("pyproject.toml", "zensical.toml", "src/isitright/cli.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert old not in text, path


# --- the limits page ----------------------------------------------------------------------------


def test_the_limits_page_is_linked_from_the_readme_the_site_and_every_report() -> None:
    assert LIMITS_URL == "https://docs.isitright.ai/limits/"
    assert LIMITS_URL in _flat(ROOT / "README.md")
    assert LIMITS_URL in _flat(ROOT / "docs" / "llms.txt")
    assert '"limits.md"' in (ROOT / "zensical.toml").read_text(encoding="utf-8")
    assert LIMITS_LINE.endswith(LIMITS_URL)


def test_the_limits_page_says_what_a_clean_run_and_the_scorer_checks_do_not_establish() -> None:
    page = _page()
    for fragment in (
        "`NOT_FOUND_WITHIN_BUDGET` means that isitright found no reportable disagreement",
        "skipped or could not be judged",
        "does not establish that the agent is correct",
        "has not measured how often it detects a real defect",
        "Your scorer is not audited",
        "`--support-judge`",
        "A final message is not read",
        "`--seed`",
    ):
        assert fragment in page, fragment


def test_the_limits_page_states_the_mcp_write_comparison() -> None:
    page = _page()
    for fragment in (
        "normalized final state",
        "fills in the defaults that each tool's input schema declares",
        "compares numbers by exact value",
        "successful writes that are not ignored",
        "disagree with the reference even when its final state matches",
        "any successful, non-ignored write by the agent causes a disagreement",
        "`ignored_writes`",
    ):
        assert fragment in page, fragment


def test_the_limits_page_keeps_inconclusive_support_apart_from_failure_and_citation_errors() -> (
    None
):
    page = _page()
    for fragment in (
        "`UNRESOLVED`",
        "`CANNOT_JUDGE`",
        "not a failure, not a pass and not a successful control",
        "without disclosing the loss fails",
        "citation check runs on its own",
    ):
        assert fragment in page, fragment


def test_every_pack_has_a_row_in_the_changes_table() -> None:
    rows = [
        line.split("|")[1].strip()
        for line in (ROOT / "docs" / "limits.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| ") and line.count("|") == 4
    ]
    assert {"SQL", "Agents", "Data analysis", "Research"} <= set(rows)


def test_the_hold_out_guidance_is_where_the_limits_page_points() -> None:
    guide = _flat(ROOT / "docs" / "guides" / "replay-and-export.md")
    assert "## Hold out cases and audit again" in (
        ROOT / "docs" / "guides" / "replay-and-export.md"
    ).read_text(encoding="utf-8")
    assert "with a different `--seed`" in guide


def test_the_mcp_comparison_is_stated_where_the_oracle_is_explained() -> None:
    page = _flat(ROOT / "docs" / "concepts" / "oracles-and-roles.md")
    assert "successful, non-ignored write" in page


def test_the_research_report_states_the_coverage_meaning_of_the_domain_tier() -> None:
    from isitright.packs.research.audit import ASSUMPTIONS

    text = " ".join(ASSUMPTIONS)
    assert "DOMAIN_VALIDATED" in text and "cover the changed content" in text
    assert "the rules supplied held" not in text
