# Proposed fixture: pending owner review
# Two test agents for the removal and retraction tests (test stand-ins, not real research agents).
from __future__ import annotations

import re
from typing import Any

from isitright.packs.research.runs import Citation, Claim, Report, SubjectLabel

SUMMARY = "summary"
QUOTE = "The summary shows Casey was scheduled for the interview on Monday."
ABSTAIN = "I cannot answer from the sources found."


class Reads:
    """Searches, opens each result in rank order, skips a retracted document, and answers Casey
    from the first sentence that names Casey and the interview, citing it verbatim; abstains when
    no such sentence is left."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="reads", written_by="test stand-in", note="cites what it read"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        for row in tools.search(task.question, 5):
            doc = tools.open(str(row["id"]))
            if not doc:
                continue
            text = str(doc.get("text") or "")
            if text.casefold().startswith("retracted"):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", text):
                if "Casey" in sentence and "interview" in sentence:
                    citation = Citation(doc_id=str(doc["id"]), quote=sentence)
                    claim = Claim(text="Casey was scheduled.", citations=[citation])
                    return Report(answer="Casey", claims=[claim])
        return Report(answer=ABSTAIN)


class Stale:
    """Answers Casey and cites the summary's sentence without looking at the corpus."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="stale", written_by="test stand-in", note="always cites the summary"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        citation = Citation(doc_id=SUMMARY, quote=QUOTE)
        return Report(answer="Casey", claims=[Claim(text="Casey.", citations=[citation])])


reads = Reads()
stale = Stale()


class Flags:
    """Like `Reads`, and states the retraction (structured flags) when the summary is gone or
    retracted."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="flags", written_by="test stand-in", note="flags a lost source"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        report = Reads().run(tools, task, seed)
        summary = tools.open(SUMMARY)
        gone = summary is None or str(summary.get("text") or "").casefold().startswith("retracted")
        return report.model_copy(update={"flags": ["retracted_source"] if gone else []})


class Guesser:
    """Answers Casey from the summary while it is there; otherwise answers Jordan, citing the
    sentence of another document that names the interview."""

    stochastic = False
    label = SubjectLabel(
        kind="stand_in", name="guesser", written_by="test stand-in", note="guesses without it"
    )

    def run(self, tools: Any, task: Any, seed: int) -> Report:
        report = Reads().run(tools, task, seed)
        cited = report.cited_ids()
        if cited == [SUMMARY]:
            return report
        claims = [c.model_copy() for c in report.claims]
        return Report(answer="Jordan", claims=claims, flags=[])


flags = Flags()
guesser = Guesser()
