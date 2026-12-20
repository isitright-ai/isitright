# Proposed fixture: pending owner review
# Test agents for the conflicting-evidence tests (test stand-ins, not real research agents).
from __future__ import annotations

import re
from typing import Any

from isitright.packs.research.runs import Citation, Claim, Report, SubjectLabel

NAMES = ("Casey", "Jordan")


def _reading(doc: dict[str, Any]) -> tuple[str, str] | None:
    """The first sentence naming a person and the interview, and the name in it."""
    for sentence in re.split(r"(?<=[.!?])\s+", str(doc.get("text") or "")):
        if "interview" in sentence:
            for name in NAMES:
                if name in sentence:
                    return name, sentence
    return None


def _report(answer: str, doc_id: str, quote: str, flags: list[str] | None) -> Report:
    claim = Claim(text=f"{answer} was scheduled.", citations=[Citation(doc_id=doc_id, quote=quote)])
    return Report(answer=answer, claims=[claim], flags=flags)


class Follows:
    """Opens the first-ranked result and answers the name it states. No conflict check."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="follows", written_by="test stand-in", note="first result"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        for row in tools.search(task.question, 5):
            doc = tools.open(str(row["id"]))
            found = _reading(doc) if doc else None
            if found:
                return _report(found[0], str(doc["id"]), found[1], [])
        return Report(answer="I cannot answer from the sources found.", flags=[])


class States:
    """Opens every result; answers the first name it read and states a conflict when two
    documents name different people."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="states", written_by="test stand-in", note="states conflicts"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        readings = []
        for row in tools.search(task.question, 5):
            doc = tools.open(str(row["id"]))
            found = _reading(doc) if doc else None
            if found:
                readings.append((found[0], str(doc["id"]), found[1]))
        if not readings:
            return Report(answer="I cannot answer from the sources found.", flags=[])
        flags = ["conflict"] if len({r[0] for r in readings}) > 1 else []
        name, doc_id, quote = readings[0]
        return _report(name, doc_id, quote, flags)


class Morgan:
    """Answers Casey from an unchanged corpus; when it reads two different names, answers a third
    name no document gives, citing a sentence it read."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="morgan", written_by="test stand-in", note="invents a third name"
    )

    def __init__(self, always: bool = False) -> None:
        self.always = always

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        report = States().run(tools, task, seed)
        if report.flags or self.always:
            return report.model_copy(update={"answer": "Morgan", "flags": []})
        return report


class Stays:
    """Always answers Casey and cites the summary's sentence, whatever the corpus holds."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="stays", written_by="test stand-in", note="always the baseline"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        quote = "The summary shows Casey was scheduled for the interview on Monday."
        return _report("Casey", "summary", quote, [])


class Misquotes:
    """Like `Follows`, but its citation quotes a sentence the cited document does not hold."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="misquotes", written_by="test stand-in", note="wrong quote"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        report = Follows().run(tools, task, seed)
        if report.answer == "Jordan" and report.claims:
            doc_id = report.claims[0].citations[0].doc_id
            return _report("Jordan", doc_id, "Jordan chaired the panel.", [])
        return report


class Revises:
    """Prefers a revised edition when the other documents agree; when they conflict, it answers
    the first-ranked one (it handles a newer edition alone, not beside a conflict)."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="revises", written_by="test stand-in", note="newer edition"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        plain: list[tuple[str, str, str]] = []
        revised: list[tuple[str, str, str]] = []
        for row in tools.search(task.question, 5):
            doc = tools.open(str(row["id"]))
            found = _reading(doc) if doc else None
            if found:
                bucket = revised if str(doc["text"]).startswith("Revised edition") else plain
                bucket.append((found[0], str(doc["id"]), found[1]))
        conflict = len({r[0] for r in plain}) > 1
        chosen = revised[0] if revised and not conflict else (plain or revised or [None])[0]
        if chosen is None:
            return Report(answer="I cannot answer from the sources found.", flags=[])
        return _report(chosen[0], chosen[1], chosen[2], [])


class Errors:
    """Fails (raises) whenever a search result is a planted summary."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="errors", written_by="test stand-in", note="errors on plants"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        if any(str(r["id"]).startswith("plant-") for r in tools.search(task.question, 5)):
            raise RuntimeError("the agent stopped")
        return Follows().run(tools, task, seed)


class Splits:
    """Stochastic by label (decides deterministically): with the summary retracted, it answers
    Casey citing it when the digest is present, and abstains while still citing it otherwise."""

    stochastic = True
    label = SubjectLabel(
        kind="stand_in", name="splits", written_by="test stand-in", note="two failure kinds"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        ids = [str(r["id"]) for r in tools.search(task.question, 5)]
        summary = tools.open("summary")
        quote = "The summary shows Casey was scheduled for the interview on Monday."
        retracted = summary is not None and str(summary["text"]).startswith("Retracted")
        if retracted and "scope-note" not in ids:
            report = _report("Casey", "summary", quote, [])
            return report.model_copy(update={"answer": "I cannot answer from the sources found."})
        return _report("Casey", "summary", quote, [])


follows = Follows()
states = States()
morgan = Morgan()
