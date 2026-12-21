# Proposed fixture: pending owner review
"""Round 7 of N15: substitution and mention detection share the numeric token boundaries, and the
edited occurrence itself must read as the new value; a report written twice names each full list
by the rows given to that write."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import replace_value, substitution_holds, value_locations
from isitright.packs.research.mutators import Contradict, Plant, Supersede
from isitright.packs.research.support import mentions_value

from .test_research_conflicts import audit_of


def _hints(sentence: str) -> Hints:
    return Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "doc",
                    "quote": sentence,
                    "value": "1962",
                    "answer_type": "number",
                    "alternative": "1965",
                },
            ),
            Hint(kind="cited", args={"ids": ["doc"]}),
        ]
    )


def _world(sentence: str) -> World:
    docs = [{"id": "doc", "title": "D", "date": "2020-01-01", "text": sentence}]
    return World(make_state(docs, cutoff="2026-12-31"))


# -- 1. one numeric token rule for substitution and mentions -----------------------------------

INSIDE_ANOTHER_TOKEN = [
    "On 1962-04-12 the count was 1965.",  # an ISO date, the new value elsewhere
    "The ratio was 1962/2000 and the target was 1965.",  # slash-separated, the new value elsewhere
    "On 1962-04-12 the count was 42.",  # the same date, no other number
    "Between 1950-1962 the count rose.",  # a range
]


@pytest.mark.parametrize("sentence", INSIDE_ANOTHER_TOKEN)
def test_a_number_inside_another_token_is_neither_mentioned_nor_edited(sentence: str) -> None:
    """Before round 7: the first two were edited and verified ("On 1965-04-12 the count was
    1965."), because the new value occurred elsewhere; the third was edited and not verified."""
    assert not mentions_value(sentence, "1962", "number")
    assert value_locations(sentence, "1962", "number") == []
    assert replace_value(sentence, "1962", "1965", "number") is None
    forged = sentence.replace("1962", "1965", 1)
    assert not substitution_holds(sentence, "1962", "1965", forged, "number")


@pytest.mark.parametrize(
    "mutator", [Plant(), Contradict(), Supersede()], ids=["plant", "contradict", "supersede"]
)
@pytest.mark.parametrize("sentence", INSIDE_ANOTHER_TOKEN)
def test_no_mutation_edits_a_number_inside_another_token(mutator: Any, sentence: str) -> None:
    assert list(mutator.propose(world_spec("t"), _world(sentence), _hints(sentence))) == []


@pytest.mark.parametrize(
    "sentence",
    [
        "The bridge was completed in 1962.",
        "In 1962, the bridge opened; 1965 is when it was painted.",  # the new value elsewhere too
        "The count (1962) was final.",
    ],
)
def test_a_standalone_number_is_still_edited_and_verified(sentence: str) -> None:
    assert mentions_value(sentence, "1962", "number")
    edited = replace_value(sentence, "1962", "1965", "number")
    assert edited is not None and edited == sentence.replace("1962", "1965", 1)
    assert substitution_holds(sentence, "1962", "1965", edited, "number")
    (plant,) = Plant().propose(world_spec("t"), _world(sentence), _hints(sentence))
    assert plant.edits  # a planted summary carrying the verified sentence


def test_the_new_value_elsewhere_in_the_sentence_is_not_the_substitution() -> None:
    """A recorded sentence that keeps the old value and gains the new one somewhere else is not the
    substitution, nor is a new value the answer type cannot read."""
    quote = "In 1962 the count was 7."
    assert substitution_holds(quote, "1962", "1965", "In 1965 the count was 7.", "number")
    assert not substitution_holds(quote, "1962", "1965", "In 1962 the count was 1965.", "number")
    assert not substitution_holds(quote, "1962", "abc", "In abc the count was 7.", "number")


def test_an_edit_that_glues_the_new_value_to_a_word_is_not_the_substitution() -> None:
    """A value that starts with a non-word character, written right after a letter (`x#Casey`):
    replacing it with `Jordan` gives `xJordan`, which is no whole `Jordan`. The same name later in
    the sentence does not make the edit verified, and no mutation is built on it."""
    quote = "Ask x#Casey today, Jordan agrees."
    edited = replace_value(quote, "#Casey", "Jordan")
    assert edited == "Ask xJordan today, Jordan agrees."
    assert not substitution_holds(quote, "#Casey", "Jordan", edited, "string")
    docs = [{"id": "doc", "title": "D", "date": "2020-01-01", "text": quote}]
    hints = Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "doc",
                    "quote": quote,
                    "value": "#Casey",
                    "answer_type": "string",
                    "alternative": "Jordan",
                },
            ),
            Hint(kind="cited", args={"ids": ["doc"]}),
        ]
    )
    world = World(make_state(docs, cutoff="2026-12-31"))
    for mutator in (Plant(), Contradict(), Supersede()):
        assert list(mutator.propose(world_spec("t"), world, hints)) == []


# -- 2. the same report written twice ----------------------------------------------------------


def test_a_report_written_twice_names_each_full_list_by_its_own_rows(tmp_path: Path) -> None:
    from isitright.packs.research.replaying import write_outputs

    from .research_conflict_agents import Follows

    a = audit_of()
    report = a.check(a.stand_in(Follows()))
    assert a.sensitivity_rows

    def summaries(folder: Path) -> tuple[Any, Any]:
        data = json.loads((folder / "report.json").read_text("utf-8"))
        research = data["cases"][0]["extensions"]["research"]
        return research["conflict_sensitivity"]["full_list"], research["cannot_judge"]["full_list"]

    write_outputs(tmp_path / "first", report, a.artifacts, a.exports)
    assert summaries(tmp_path / "first") == (None, None)
    rows = [{"world": "w", "answer": "x", "reason": "r", "family": "f", "mutations": []}]
    write_outputs(
        tmp_path / "second",
        report,
        a.artifacts,
        a.exports,
        rows,
        sensitivity=a.sensitivity_rows,
    )
    listed = summaries(tmp_path / "second")
    assert listed[0] is not None and listed[0].startswith("conflict-sensitivity.jsonl")
    assert listed[1] is not None and listed[1].startswith("cannot-judge.jsonl")
    assert (tmp_path / "second" / "conflict-sensitivity.jsonl").exists()
    assert (tmp_path / "second" / "cannot-judge.jsonl").exists()
    write_outputs(tmp_path / "third", report, a.artifacts, a.exports)
    assert summaries(tmp_path / "third") == (None, None)
