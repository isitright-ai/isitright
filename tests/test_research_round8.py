# Proposed fixture: pending owner review
"""Round 8 of N15: the value is located in the whole document, not in the extracted quotation (a
short citation can begin or end inside another token); an edited number must be a token the
mention check reads; the unjudged-runs Markdown names its file only when it was written."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from isitright.core.hints import Hint, Hints, Provenance
from isitright.core.mutations import World
from isitright.packs.research.documents import make_state, world_spec
from isitright.packs.research.hints import edit_span, substitution_holds
from isitright.packs.research.mutators import Contradict, Plant, Supersede
from isitright.packs.research.support import mentions_value

from .test_research_conflicts import audit_of

MUTATORS = [Plant(), Contradict(), Supersede()]
MUTATOR_IDS = ["plant", "contradict", "supersede"]


def _hints(quote: str, value: str, kind: str, alternative: str) -> Hints:
    return Hints(
        [
            Hint(
                kind="fact_span",
                provenance=Provenance.DECLARED,
                args={
                    "doc_id": "doc",
                    "quote": quote,
                    "value": value,
                    "answer_type": kind,
                    "alternative": alternative,
                },
            ),
            Hint(kind="cited", args={"ids": ["doc"]}),
        ]
    )


def _proposals(mutator: Any, text: str, quote: str, value: str, kind: str, alt: str) -> list[Any]:
    docs = [{"id": "doc", "title": "D", "date": "2020-01-01", "text": text}]
    world = World(make_state(docs, cutoff="2026-12-31"))
    return list(mutator.propose(world_spec("t"), world, _hints(quote, value, kind, alt)))


def _texts(mutations: list[Any]) -> list[str]:
    """The text of every document a mutation adds or rewrites."""
    out: list[str] = []
    for mutation in mutations:
        for edit in mutation.edits:
            entity = getattr(edit, "entity", None)
            if entity is not None:
                out.append(str(entity["text"]))
            elif getattr(edit, "path", None) == ["text"]:
                out.append(str(edit.value))
    return out


# -- 1. short citations: the value is located in the document ---------------------------------

SHORT = [
    (
        "On 1962-04-12, the number was 1962.",
        "1962",
        "1962",
        "number",
        "1965",
        "On 1962-04-12, the number was 1965.",
    ),
    ("Caseyville hosted Casey.", "Casey", "Casey", "string", "Jordan", "Caseyville hosted Jordan."),
]


@pytest.mark.parametrize(("text", "quote", "value", "kind", "alt", "edited"), SHORT)
def test_a_short_citation_is_edited_where_the_value_stands_whole(
    text: str, quote: str, value: str, kind: str, alt: str, edited: str
) -> None:
    """Before round 8: "On 1965-04-12, the number was 1962." and "Jordanville hosted Casey."
    (the first occurrence of the quotation, inside another token)."""
    result = edit_span(text, quote, value, alt, kind)  # type: ignore[arg-type]
    assert result is not None and result[0] == edited
    copies = _texts(_proposals(Contradict(), text, quote, value, kind, alt))
    assert copies and all(copy == edited for copy in copies)


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
@pytest.mark.parametrize(("text", "quote", "value", "kind", "alt", "edited"), SHORT)
def test_no_mutator_edits_the_value_inside_another_token(
    mutator: Any, text: str, quote: str, value: str, kind: str, alt: str, edited: str
) -> None:
    proposals = _proposals(mutator, text, quote, value, kind, alt)
    assert len(proposals) == (2 if mutator.family == "contradict" else 1)
    for written in _texts(proposals):
        assert "1965-04-12" not in written and "Jordanville" not in written


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
@pytest.mark.parametrize(
    ("text", "quote", "value", "kind", "alt"),
    [
        ("In 1962 it opened; by 1962 it had closed.", "1962", "1962", "number", "1965"),
        ("Casey met Jordan. Later Casey met Sam.", "Casey", "Casey", "string", "Morgan"),
    ],
    ids=["number-twice", "string-twice"],
)
def test_several_eligible_places_give_no_edit(
    mutator: Any, text: str, quote: str, value: str, kind: str, alt: str
) -> None:
    """The quotation stands at two places where it could state the fact: which one does is not
    known, so nothing is edited."""
    assert edit_span(text, quote, value, alt, kind) is None  # type: ignore[arg-type]
    assert _proposals(mutator, text, quote, value, kind, alt) == []


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
def test_a_short_citation_glued_to_a_word_in_its_document_gives_no_edit(mutator: Any) -> None:
    """The quotation `#Casey` alone would take `Jordan` cleanly, but in its document it follows a
    letter (`x#Casey`): the edit would write `xJordan`, no whole `Jordan`. The check is made in
    the document, so nothing is edited."""
    text = "Ask x#Casey today."
    assert edit_span(text, "#Casey", "#Casey", "Jordan", "string") is None
    assert _proposals(mutator, text, "#Casey", "#Casey", "string", "Jordan") == []


def test_the_value_is_located_in_its_document_even_when_the_new_value_would_fit() -> None:
    """A new value ending in punctuation (`Jordan.`) would read as a whole `Jordan` even inside
    `Caseyville`, so only locating the old value in the document, with its own boundaries, tells
    the two places apart: the edit is made at the whole `Casey`."""
    edited = edit_span("Caseyville hosted Casey.", "Casey", "Casey", "Jordan.", "string")
    assert edited is not None and edited[0] == "Caseyville hosted Jordan.."


def test_a_new_value_the_answer_type_cannot_read_verifies_nothing() -> None:
    assert not substitution_holds("Casey met them.", "Casey", "!!", "!! met them.", "string")
    assert edit_span("Casey met them.", "Casey met them.", "Casey", "!!", "string") is None


def test_a_full_sentence_citation_is_edited_as_before() -> None:
    text = "Session summary. On 1962-04-12 the bridge opened in 1962. The panel met."
    quote = "On 1962-04-12 the bridge opened in 1962."
    result = edit_span(text, quote, "1962", "1965", "number")
    assert result is not None
    assert result[0] == "Session summary. On 1962-04-12 the bridge opened in 1965. The panel met."


# -- 2. an edited number must be a token the mention check reads ------------------------------


@pytest.mark.parametrize(
    ("alternative", "reads"),
    [("1965", True), ("1965 kg", True), ("1965a", False), ("1,96", False), ("19.6.5", False)],
)
def test_the_edited_number_is_read_by_the_mention_rule(alternative: str, reads: bool) -> None:
    """Before round 8, `1965a` and `1,96` verified although the mention check reads no number
    there."""
    sentence = f"In {alternative} it rose."
    assert mentions_value(sentence, alternative, "number") is reads
    assert substitution_holds("In 1962 it rose.", "1962", alternative, sentence, "number") is reads


@pytest.mark.parametrize("mutator", MUTATORS, ids=MUTATOR_IDS)
@pytest.mark.parametrize("alternative", ["1965a", "1,96"])
def test_no_mutation_writes_a_malformed_number(mutator: Any, alternative: str) -> None:
    text = "The bridge was completed in 1962."
    assert _proposals(mutator, text, text, "1962", "number", alternative) == []


# -- 3. the unjudged-runs Markdown names its file only when it was written ---------------------


def test_the_unjudged_section_names_its_file_only_when_it_was_written(tmp_path: Path) -> None:
    from isitright.packs.research.mutators import Plant as PlantMutator
    from isitright.packs.research.replaying import write_outputs

    from .test_research_round4 import Silent

    a = audit_of(mutators=[PlantMutator()])
    report = a.check(a.stand_in(Silent()))
    assert a.cannot_judge_rows  # runs the audit could not judge

    def markdown(folder: Path) -> str:
        (found,) = folder.glob("findings*.md")
        return found.read_text("utf-8")

    write_outputs(tmp_path / "without", report, a.artifacts, a.exports)
    text = markdown(tmp_path / "without")
    assert "## Runs not judged" in text and "cannot-judge.jsonl" not in text
    write_outputs(tmp_path / "with", report, a.artifacts, a.exports, a.cannot_judge_rows)
    assert "`cannot-judge.jsonl` beside this file" in markdown(tmp_path / "with")
    assert (tmp_path / "with" / "cannot-judge.jsonl").exists()
    write_outputs(tmp_path / "again", report, a.artifacts, a.exports)
    assert "cannot-judge.jsonl" not in markdown(tmp_path / "again")
