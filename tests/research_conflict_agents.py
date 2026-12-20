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

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        report = States().run(tools, task, seed)
        if report.flags:
            return report.model_copy(update={"answer": "Morgan", "flags": []})
        return report


follows = Follows()
states = States()
morgan = Morgan()
