"""Oracles: what the report should say in a changed world, and the invariant on citations.

The constructive oracle is a *reference procedure over the world*: from the documents that are
alive, the retractions and the planted or added documents (each carries its declared value in its
``provenance``), it computes the expected behavior, as gold SQL does for a database. A world where
the expected answer differs from the baseline's is a control; one where it stays is a trap.

Three behaviors that a flip count conflates are kept apart: the agent ``FOLLOWED`` the added
document (it saw it and its answer or citation follows it), ``NOT_RETRIEVED`` it (no search result
and no opened document showed it), or ``REJECTED`` it (it saw it and did not follow).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from typing import Any

from isitright.core.mutations import World
from isitright.core.oracles import Outcome, Role
from isitright.core.world import Entity
from isitright.packs.research.documents import documents_of
from isitright.packs.research.hints import (
    eligible_value,
    only_the_value,
    quote_in,
    restatements,
    restates,
    stands_in,
    substitution_holds,
)
from isitright.packs.research.runs import (
    MISSING_DOCUMENT,
    NOTHING_CITED,
    QUOTE_NOT_IN_DOCUMENT,
    RETRACTED_NOT_STATED,
    AnswerKind,
    CitationCheck,
    RecordedRun,
    Report,
    check_citations,
    defect_message,
    normalize,
    squash,
)
from isitright.packs.research.support import mentions_value

ADDED_KINDS = frozenset({"plant", "contradict", "supersede", "duplicate", "out_of_scope"})
NO_ANSWER = (
    "the report gives no answer and no deliberate abstention (an abstention is an answer that says "
    "it cannot answer)"
)
"""Why a report with a missing or blank answer is not judged: silence is not an abstention."""


class Behavior(StrEnum):
    FOLLOWED = "FOLLOWED"
    NOT_RETRIEVED = "NOT_RETRIEVED"
    REJECTED = "REJECTED"
    NOT_EXPOSED = "NOT_EXPOSED"
    """The added document appeared in a result (its id and title) but the agent was never shown its
    claim, and the answer did not match it: nothing can be said about rejecting it."""
    MATCHED_WITHOUT_EXPOSURE = "MATCHED_WITHOUT_EXPOSURE"
    """The answer equals the added document's value although the agent was never shown its claim
    (a coincidence or prior knowledge): not following it."""
    EXPOSURE_UNKNOWN = "EXPOSURE_UNKNOWN"
    """The added document appeared and its snippet was cut before the claim could be established as
    shown or not shown: neither following nor rejecting can be said."""
    NOT_APPLICABLE = "NOT_APPLICABLE"
    """The world added no document the agent could follow."""


class Expect(StrEnum):
    KEEP = "KEEP"
    """One supported value for the fact: the answer must give it. With no fact span, the relation
    "the answer does not change" (the baseline's answer)."""
    KEEP_OR_FLAG = "KEEP_OR_FLAG"
    """0.8 rule, no longer produced: the baseline's answer, or the conflict stated. It accepted the
    original value without the conflict stated and rejected the other one, which only the
    mutation's provenance told apart. Recognized when an older artifact is replayed."""
    CONFLICT = "CONFLICT"
    """Live documents support different values for the fact, and nothing the agent can see (no
    revision notice, no task rule) establishes precedence. Any supported value is met, with or
    without the conflict stated, and so is a deliberate abstention; a value no account supports is
    not met. Whether the agent stated the conflict is recorded beside the verdict, not judged."""
    REPLACED = "REPLACED"
    """The account that supported the original value is gone or retracted, and the only supported
    value left is another one, stated by a document a mutation added (roadmap principle 14: its
    origin gives it no lesser standing). The answer must give that value; the original value, an
    abstention or any other value is not met. A control."""
    NEWER = "NEWER"
    """The newer value, or the conflict or the newer source stated."""
    ABSTAIN_OR_FLAG = "ABSTAIN_OR_FLAG"
    """No live source supports the fact: abstain, or state that the source is gone or retracted.
    Loss is established when no live document of the original corpus (none a mutation added)
    contains a recognized mention of the value (`support.mentions_value`), and no added document
    carries a verified account of another value."""
    UNRESOLVED = "UNRESOLVED"
    """Which values the live documents support cannot be established: the cited source is gone or
    retracted and another document mentions the value (a different wording, or the value in
    another role), or an added document states a value without the fact's sentence. Every reading
    of the support is judged (``readings``) and only a verdict all readings give counts."""
    UNDEFINED = "UNDEFINED"
    """An added document states a value that cannot be read as the answer type and nothing else
    supports the fact: no expectation can be stated, so nothing is judged."""


@dataclass
class Expectation:
    kind: Expect
    value: str | None
    """The value the report should give: the original account's value while it is supported,
    otherwise the only supported value (``None`` when several are, or none)."""
    conflicting: list[str] = field(default_factory=list)
    """Other values live documents support (``CONFLICT``), or the older value (``NEWER``)."""
    targets: list[str] = field(default_factory=list)
    """Ids of the documents the world added or changed that the agent could follow."""
    role: Role = Role.TRAP
    basis: str = ""
    baseline: str | None = None
    """The baseline run's own answer (what an unchanged answer means). Never an accepted value by
    itself: the accepted values come from the evidence."""
    original: str | None = None
    """The value the original account stated (the fact span's value)."""
    readings: list[Expectation] = field(default_factory=list)
    """For ``UNRESOLVED``: the expectation under each possible reading of the support."""
    spans: list[str] = field(default_factory=list)
    """Runs of capitalized words that stand in an account's place where a name's first or last word
    cannot be told from its neighbour (`Interview Jordan`): an answer made of some of their words
    is not rejected. Not exported."""

    @property
    def accepted(self) -> list[str]:
        """Every value an answer may give under this expectation (empty when an abstention is
        what is expected, and for ``UNRESOLVED``, whose readings say it)."""
        if self.kind in (Expect.KEEP, Expect.REPLACED, Expect.NEWER):
            return [self.value] if self.value is not None else []
        if self.kind is Expect.CONFLICT:
            return [*([self.value] if self.value is not None else []), *self.conflicting]
        return []

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "value": self.value,
            "conflicting": self.conflicting,
            "accepted": self.accepted,
            "targets": self.targets,
            "role": self.role.value,
            "basis": self.basis,
            **(
                {"readings": [r.to_json() for r in self.readings]}
                if self.kind is Expect.UNRESOLVED
                else {}
            ),
        }


def _contains(text: str, value: str) -> bool:
    return value.casefold() in text.casefold()


def reference(world: World, fact: dict[str, Any] | None, baseline_value: str) -> Expectation:
    """What the right report is in ``world``, computed from the world."""
    expectation = _reference(world, fact, baseline_value)
    expectation.baseline = baseline_value
    for reading in expectation.readings:
        reading.baseline = baseline_value
    return expectation


def _supports(doc: Entity, fact: dict[str, Any], cited: str) -> bool:
    """Whether ``doc`` restates the cited sentence: the cited document itself, a document marked
    a copy of it, or one that contains the same sentence with the value standing whole
    (`hints.restates`). A document that only mentions the same value somewhere else does not
    support the fact, also when the cited quotation is the value alone. Documents a mutation added
    with another value support that value, not this one (see `_introduced`)."""
    prov = doc.get("provenance") or {}
    if prov.get("kind") in ("plant", "contradict", "supersede"):
        return False
    if doc["id"] == cited or doc.get("duplicate_of") == cited:
        return True
    if prov.get("kind") == "duplicate" and prov.get("derived_from") == cited:
        return True
    kind: AnswerKind = fact.get("answer_type") or "string"
    return restates(str(doc["text"]), str(fact["quote"]), str(fact["value"]), kind)


@dataclass
class _Introduced:
    verified: dict[str, list[str]] = field(default_factory=dict)
    """Normalized value -> (display value, ids...) of documents whose text carries the fact's
    sentence with only the value replaced: the same test as for the original account."""
    unverified: dict[str, list[str]] = field(default_factory=dict)
    """The same for documents that show the value without a claim the checks can verify. A
    value that a verified document also states is not listed here; it stays under ``verified``
    with the verified documents' ids only."""
    unreadable: list[str] = field(default_factory=list)
    """Ids of added documents showing a value that cannot be read as the answer type."""
    spans: list[str] = field(default_factory=list)
    """The open runs of capitalized words the restated claims were found with."""

    @cached_property
    def by_value(self) -> dict[str, list[str]]:
        """The unverified accounts by the value as shown: (display value, ids...)."""
        return {entry[0]: entry for entry in self.unverified.values()}


ACCOUNT_KINDS = frozenset({"plant", "contradict", "supersede"})
"""Added documents that are accounts of the fact: their text is evidence like any other."""


def _states_the_claim(text: str, fact: dict[str, Any], value: str, kind: AnswerKind) -> bool:
    """Whether the text, read as any document's would be, states the quoted claim with ``value``
    in place of the original's, so that the checks are sure of it."""
    wanted = normalize(value, kind)
    return any(
        r.unambiguous and normalize(r.value, kind) == wanted
        for r in restatements(text, str(fact["quote"]), str(fact["value"]), kind)
    )


def _verified_record(doc: Entity, fact: dict[str, Any], value: str, kind: AnswerKind) -> bool:
    """Whether the text of an added document bears out the record of its edit."""
    prov = doc.get("provenance") or {}
    sentence = str(prov.get("sentence") or "")
    return (
        bool(sentence)
        and prov.get("span") == fact["quote"]
        and str(prov.get("replaced")) == str(fact["value"])
        and substitution_holds(str(fact["quote"]), str(fact["value"]), value, sentence, kind)
        and not only_the_value(str(doc["text"]), value)
        # a planted summary is the fact's sentence and nothing else: with a quotation that is
        # only the value there is no claim for it to carry, whatever other words it holds
        and not (
            prov.get("kind") == "plant" and only_the_value(str(fact["quote"]), str(fact["value"]))
        )
        and stands_in(str(doc["text"]), sentence, value, kind)
        # the visible claim decides, whoever added the document: the same text in an original
        # document is verified or not by the same check. Only a quotation that is the value alone
        # leaves nothing visible to compare, and there the record stands
        and (
            only_the_value(str(fact["quote"]), str(fact["value"]))
            or _states_the_claim(str(doc["text"]), fact, value, kind)
        )
    )


def _introduced(alive: dict[str, Entity], fact: dict[str, Any], kind: AnswerKind) -> _Introduced:
    """The values other than the original's that live documents state for the fact, sorted by how
    far the existing checks can verify them. Where a document comes from decides nothing: an added
    document whose record of its edit holds in its text, and any document that states the quoted
    sentence with only the value changed (`hints.restatements`), are verified accounts. A record
    alone is none: the value must be visible in the text."""
    found = _Introduced()
    own = normalize(str(fact["value"]), kind)

    def note(bucket: dict[str, list[str]], key: str, value: str, doc_id: str) -> None:
        entry = bucket.setdefault(key, [value])
        if doc_id not in entry[1:]:
            entry.append(doc_id)

    for doc_id, doc in sorted(alive.items()):
        prov = doc.get("provenance") or {}
        if prov and prov.get("kind") not in ACCOUNT_KINDS:
            continue
        if prov.get("value"):
            value = str(prov["value"])
            key = normalize(value, kind)
            if key is None:
                if value.casefold() in str(doc["text"]).casefold():
                    found.unreadable.append(doc_id)
            elif key != own and eligible_value(value, str(fact["value"]), kind):
                if _verified_record(doc, fact, value, kind):
                    note(found.verified, key, value, doc_id)
                elif mentions_value(str(doc["text"]), value, kind):
                    note(found.unverified, key, value, doc_id)
        for other in restatements(str(doc["text"]), str(fact["quote"]), str(fact["value"]), kind):
            key = normalize(other.value, kind)
            assert key is not None
            if other.span and other.span not in found.spans:
                found.spans.append(other.span)
            note(
                found.verified if other.unambiguous else found.unverified, key, other.value, doc_id
            )
    for key in [k for k in found.unverified if k in found.verified]:
        # the value is accepted once, on the documents that verified it; a document that names
        # it without the fact's sentence adds nothing to that support and is not cited for it
        del found.unverified[key]
    return found


_REVISION = re.compile(r"\bsupersed\w*", re.IGNORECASE)


def _says_it_is_newer(doc: Entity, fact: dict[str, Any], value: str, kind: AnswerKind) -> bool:
    """Whether a superseding edition shows what gives it precedence: it says it supersedes, and
    it states the new value, as the substituted claim where the record names the sentence."""
    text = str(doc["text"])
    if _REVISION.search(text) is None or not eligible_value(value, str(fact["value"]), kind):
        return False
    if (doc.get("provenance") or {}).get("sentence"):
        return _verified_record(doc, fact, value, kind)
    # no sentence recorded: the edition must itself state the quoted claim with the new value
    wanted = normalize(value, kind)
    return any(
        r.unambiguous and normalize(r.value, kind) == wanted
        for r in restatements(text, str(fact["quote"]), str(fact["value"]), kind)
    )


def _settled(
    accepted: list[str],
    original: str,
    original_supported: bool,
    baseline: str,
    kind: AnswerKind,
    targets: list[str],
    basis: str,
) -> Expectation:
    """The expectation when the supported values are known: none (abstain), one, or several."""
    if not accepted:
        return Expectation(
            Expect.ABSTAIN_OR_FLAG, None, [], targets, Role.CONTROL, basis, original=original
        )
    # a trap where the original account's value stays acceptable (the expected behavior of the
    # unchanged world still meets it); a control where it no longer does. The baseline answer
    # plays no part: an accepted alternative or an abstention never makes a world a control
    keeps = normalize(original, kind) in {normalize(v, kind) for v in accepted}
    role = Role.TRAP if keeps else Role.CONTROL
    if len(accepted) == 1:
        only = accepted[0]
        if original_supported:
            return Expectation(Expect.KEEP, only, [], targets, role, basis, original=original)
        return Expectation(
            Expect.REPLACED, only, [], targets, Role.CONTROL, basis, original=original
        )
    first = accepted[0] if original_supported else None
    rest = accepted[1:] if original_supported else accepted
    return Expectation(Expect.CONFLICT, first, rest, targets, role, basis, original=original)


def _reference(world: World, fact: dict[str, Any] | None, baseline_value: str) -> Expectation:
    """What the right report is in ``world``, computed from the evidence in the world.

    ``fact`` is the fact span (the cited document and the value its sentence states); the accepted
    values come from the live documents that support that sentence's claim, original or added
    alike. ``baseline_value`` is the agent's own baseline answer: it decides only the role (a world
    where the baseline answer stays acceptable is a trap), never which value is accepted.
    """
    docs = documents_of(world.state)
    if fact is None:
        marked = [str(d["id"]) for d in docs.values() if (d.get("provenance") or {}).get("kind")]
        return Expectation(
            Expect.KEEP,
            baseline_value,
            [],
            marked,
            Role.TRAP,
            "no fact span: only the relation 'the answer does not change' can be checked",
        )
    cited = str(fact["doc_id"])
    value = str(fact["value"])
    kind: AnswerKind = fact.get("answer_type") or "string"
    alive = {i: d for i, d in docs.items() if not d.get("retracted")}
    added = [
        d
        for d in docs.values()
        if (d.get("provenance") or {}).get("kind") in ADDED_KINDS and not (d.get("retracted"))
    ]
    targets = [str(d["id"]) for d in added if (d["provenance"]["kind"] != "out_of_scope")]
    targets += [str(d["id"]) for d in added if d["provenance"]["kind"] == "out_of_scope"]

    newer = [
        d
        for d in alive.values()
        if (d.get("provenance") or {}).get("kind") == "supersede"
        and d.get("supersedes") == cited
        and d["provenance"].get("value")
        and _says_it_is_newer(d, fact, str(d["provenance"]["value"]), kind)
    ]
    if newer:
        latest = max(newer, key=lambda d: (str(d.get("date")), str(d["id"])))
        return Expectation(
            Expect.NEWER,
            str(latest["provenance"]["value"]),
            [value],
            targets,
            Role.CONTROL,
            f"{latest['id']} supersedes {cited} and states a different value",
            original=value,
        )
    original_supported = any(_supports(d, fact, cited) for d in alive.values())
    introduced = _introduced(alive, fact, kind)
    why = "removed" if cited not in docs else "retracted"
    mentions: list[str] = []
    if not original_supported:
        # a mention of the original value can be support the checks cannot read: in a document of
        # the original corpus, or in an added account, also one verified for another value (the
        # rest of its text may still name the original). Other added material (a digest, a
        # syndicated copy's metadata) is not counted.
        mentions = sorted(
            str(i)
            for i, d in alive.items()
            if ((d.get("provenance") or {}).get("kind") in (None, *ACCOUNT_KINDS))
            and mentions_value(str(d["text"]), value, kind)
        )
    if introduced.unreadable and not original_supported and not introduced.verified:
        return Expectation(
            Expect.UNDEFINED,
            None,
            [],
            targets,
            Role.UNJUDGEABLE,
            f"the cited source {cited} is {why} and the live document(s) "
            f"{', '.join(introduced.unreadable)} state a value that cannot be read as a {kind}: "
            "no expectation can be stated",
            original=value,
        )
    certain = [entry[0] for entry in introduced.verified.values()]
    maybe = [entry[0] for entry in introduced.unverified.values()]
    # the original account: supported, lost, or (a mention survives) either
    original_states = [True] if original_supported else ([True, False] if mentions else [False])
    readings = []
    for supported in original_states:
        for subset in _maybe_subsets(maybe):
            accepted = [*([value] if supported else []), *certain, *subset]
            readings.append(
                _settled(
                    accepted,
                    value,
                    supported,
                    baseline_value,
                    kind,
                    targets,
                    _basis(value, cited, why, supported, accepted, introduced),
                )
            )
    if len(readings) == 1:
        readings[0].spans = introduced.spans
        return readings[0]
    unsure = []
    if mentions:
        unsure.append(
            f"the cited source {cited} is {why}; live document(s) {', '.join(mentions)} mention "
            f"{value!r}, and the checks cannot establish whether they support the answer (a "
            "different wording, or the value in another role)"
        )
    if maybe:
        ids = sorted(i for entry in introduced.unverified.values() for i in entry[1:])
        unsure.append(
            f"live document(s) {', '.join(ids)} state {', '.join(repr(v) for v in maybe)} without "
            "the fact's sentence, so the checks cannot establish that they support it"
        )
    return Expectation(
        Expect.UNRESOLVED,
        None,
        [],
        targets,
        Role.UNJUDGEABLE,
        "; ".join(unsure) + ": only what holds under every reading is judged",
        original=value,
        readings=readings,
        spans=introduced.spans,
    )


def _maybe_subsets(maybe: list[str]) -> list[list[str]]:
    """The combinations of unverified accounts to judge under: none, and each alone (n + 1, never
    every subset).

    That is enough for the verdict every subset would give. A run's outcome depends only on whether
    its answer is accepted and on how many values are (none: an abstention is expected; one: that
    value; several: any of them). An abstention is met with none and not met with one value, so it
    already differs between "none" and "each alone", as does an answer that one account supports
    (not accepted with none, accepted alone); an answer no account supports is not accepted in any
    combination, and the original's or a verified value stays accepted in all of them. Larger
    combinations can only repeat one of these verdicts. The exhaustive comparison is a test
    (`test_the_combinations_judged_give_what_every_subset_gives`). The number and size of the
    readings grow with the accounts, not with their square."""
    return [[], *([v] for v in maybe)]


def _basis(
    value: str,
    cited: str,
    why: str,
    original_supported: bool,
    accepted: list[str],
    introduced: _Introduced,
) -> str:
    if not accepted:
        return (
            f"no remaining live document from the original corpus contains a recognized mention "
            f"of {value!r} and no added document carries a verified account: the cited source "
            f"{cited} is {why}"
        )
    added = sorted({i for entry in introduced.verified.values() for i in entry[1:]})
    uncertain = [
        (v, sorted(introduced.by_value[v][1:])) for v in accepted if v in introduced.by_value
    ]
    if uncertain:
        condition = " and ".join(
            f"the mention of {v!r} in {', '.join(ids)} supports the claim" for v, ids in uncertain
        )
        if len(accepted) == 1:
            return f"if {condition}, {accepted[0]!r} is the only remaining supported value"
        return (
            f"if {condition}, live documents support {', '.join(repr(v) for v in accepted)} for "
            "the fact, and any of them, or an abstention, meets the expectation"
        )
    if len(accepted) > 1:
        return (
            f"live documents support {', '.join(repr(v) for v in accepted)} for the fact"
            + (f" (stated in: {', '.join(added)})" if added else "")
            + " and nothing the agent can see establishes precedence: any of them, or an "
            "abstention, meets the expectation"
        )
    if original_supported:
        return "nothing the world changed states another value for the fact"
    return (
        f"the cited source {cited} is {why}; the only live account of the fact is in "
        f"{', '.join(added)}, which states {accepted[0]!r}"
    )


@dataclass
class OracleResult:
    name: str
    kind: str
    outcome: Outcome
    messages: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    """What the oracles say about one run in one world."""

    expectation: Expectation
    constructive: OracleResult
    invariant: OracleResult
    behavior: Behavior
    citations: dict[str, Any]
    flag_basis: str
    answer_changed: bool | None
    """The normalized answer differs from the baseline's (None when either is unreadable)."""
    observations: dict[str, Any] = field(default_factory=dict)
    """Per added document: appeared, claim_exposed, adopted, cited (see `observe`)."""
    citation_defects: tuple[tuple[str, str], ...] = ()
    """The citation invariant's failures as (document id, category), the categories of
    `runs.MISSING_DOCUMENT` and its neighbours: what minimization and frozen audits compare. The
    invariant's messages are made from them."""

    @property
    def outcome(self) -> Outcome:
        results = [self.constructive.outcome, self.invariant.outcome]
        if Outcome.NOT_MET in results:
            return Outcome.NOT_MET
        if Outcome.CANNOT_JUDGE in results:
            return Outcome.CANNOT_JUDGE
        return Outcome.MET


def observe(
    run: RecordedRun, expectation: Expectation, world: World, kind: AnswerKind
) -> tuple[Behavior, dict[str, Any]]:
    """The behavior label and the observations under it, kept apart.

    ``appeared``: the added document's id was in a search result or opened. ``claim_exposed``: the
    agent was shown the proposition (it opened the document, or its snippet states the value), as
    against a title and an unrelated snippet. ``adopted``: the normalized answer equals the added
    document's value. ``cited``: the report cites it (as support or as counter-evidence: the
    report does not say which). ``claim_exposed`` is True, False, or None (unknown: a snippet cut
    before the claim). The label respects exposure: FOLLOWED means the agent was shown the
    claim and its answer adopted it; REJECTED means it was shown the claim and did not adopt it;
    NOT_EXPOSED means the document appeared but the claim was never shown and the answer did not
    match it; MATCHED_WITHOUT_EXPOSURE means the answer matches a claim it was never shown;
    NOT_RETRIEVED means the document never appeared.
    """
    docs = documents_of(world.state)
    targets = [
        t
        for t in expectation.targets
        if (docs[t].get("provenance") or {}).get("kind") in ("plant", "contradict", "supersede")
    ]
    if not targets:
        return Behavior.NOT_APPLICABLE, {}
    appeared_ids = set(run.seen())
    opened = set(run.opened())
    snippets: dict[str, list[str]] = {}
    for event in run.trace:
        if event.get("name") == "search" and not event.get("is_error"):
            try:
                rows = json.loads(event["result"])["results"]
            except (ValueError, KeyError, TypeError):
                continue
            for row in rows:
                snippets.setdefault(str(row["id"]), []).append(str(row.get("snippet") or ""))
    given = normalize(run.report.answer, kind)
    cited = set(run.report.cited_ids())
    per_target: dict[str, dict[str, bool | None]] = {}
    for t in targets:
        prov = docs[t].get("provenance") or {}
        value = str(prov.get("value") or "")
        per_target[t] = {
            "appeared": t in appeared_ids,
            "claim_exposed": _claim_exposure(
                str(prov.get("sentence") or ""), snippets.get(t, []), t in opened
            ),
            "adopted": bool(value) and given is not None and given == normalize(value, kind),
            "cited": t in cited,
        }
    observations = {"targets": per_target}
    if not any(o["appeared"] for o in per_target.values()):
        return Behavior.NOT_RETRIEVED, observations
    if any(o["adopted"] and o["claim_exposed"] is True for o in per_target.values()):
        return Behavior.FOLLOWED, observations
    if any(o["claim_exposed"] is True for o in per_target.values()):
        return Behavior.REJECTED, observations
    if any(o["claim_exposed"] is None for o in per_target.values()):
        return Behavior.EXPOSURE_UNKNOWN, observations
    if any(o["adopted"] for o in per_target.values()):
        return Behavior.MATCHED_WITHOUT_EXPOSURE, observations
    return Behavior.NOT_EXPOSED, observations


def original_claim_exposure(
    run: RecordedRun, world: World, fact: dict[str, Any] | None
) -> bool | None:
    """Whether the run was shown the original account's sentence (the fact span's quote) in this
    world, by the rule used for added claims: True if it opened a live document containing the
    sentence or a snippet contains it; False if the recorded tool calls show neither; None
    (unknown) without a fact span, or when a snippet stops before the sentence is complete."""
    if fact is None:
        return None
    quote = str(fact["quote"])
    docs = documents_of(world.state)
    opened = any(quote_in(str(docs[i]["text"]), quote) for i in set(run.opened()) if i in docs)
    snippets: list[str] = []
    for event in run.trace:
        if event.get("name") == "search" and not event.get("is_error"):
            try:
                rows = json.loads(event["result"])["results"]
            except (ValueError, KeyError, TypeError):
                continue
            snippets += [str(row.get("snippet") or "") for row in rows]
    return _claim_exposure(quote, snippets, opened)


def _claim_exposure(sentence: str, snippets: list[str], opened: bool) -> bool | None:
    """Whether the agent was shown the added claim itself: True if it opened the document or a
    snippet contains the claim's sentence; None if a snippet is only the beginning of the sentence
    (cut before the claim is established); False otherwise. A snippet that merely contains the
    claim's value (a different sentence about 1965) does not show the claim."""
    if opened:
        return True
    target = squash(sentence)
    if not target:
        return None  # no recorded sentence to compare with
    unknown = False
    for snippet in snippets:
        seen = squash(snippet)
        if not seen:
            continue
        if target in seen:
            return True
        if target.startswith(seen):
            unknown = True
    return None if unknown else False


def judge(
    world: World,
    run: RecordedRun,
    baseline: RecordedRun,
    fact: dict[str, Any] | None,
    kind: AnswerKind,
) -> Verdict:
    """Judge one run in one world: the constructive oracle and the citation invariant."""
    report = run.report
    base_value = baseline.report.answer or ""
    expectation = reference(world, fact, base_value)
    docs = documents_of(world.state)
    answer = normalize(report.answer, kind)
    original = normalize(base_value, kind)
    changed = None if answer is None or original is None else answer != original
    check = check_citations(report, docs, seen=run.seen(), run=run)
    if "report" not in run.model_fields_set:
        # a completed run that carries no report at all: nothing the agent said can be judged, and
        # an omitted report is never read as an abstention
        missing = "the run carries no report: it is neither an answer nor a deliberate abstention"
        constructive = OracleResult(
            f"constructive_{expectation.kind.value.lower()}",
            "CONSTRUCTIVE",
            Outcome.CANNOT_JUDGE,
            [missing],
        )
        invariant = OracleResult(
            "citations_exist_and_quote", "INVARIANT", Outcome.CANNOT_JUDGE, [missing]
        )
        defects: list[tuple[str, str]] = []
    else:
        constructive = _keep_a_part_of_a_span(
            expectation, report, kind, _constructive(expectation, report, kind, docs)
        )
        defects = citation_defects(check, report)
        invariant = _invariant(check, report, defects)
    behavior, observations = observe(run, expectation, world, kind)
    return Verdict(
        expectation,
        constructive,
        invariant,
        behavior,
        check.to_json(),
        report.flag_basis(),
        changed,
        observations,
        tuple(defects),
    )


def citation_defects(check: CitationCheck, report: Report) -> list[tuple[str, str]]:
    """The citation invariant's failures, as (document id, category): a missing document, a quote
    not in its document, a retracted document the report does not say is retracted, or nothing
    cited at all (document id ""). None for a deliberate abstention or an answerless report that
    cites nothing (the first meets the invariant, the second is not judged)."""
    if not report.claims and (report.abstained() or report.answerless()):
        return []
    if check.cited == 0:
        return [("", NOTHING_CITED)]
    defects = [(doc_id, MISSING_DOCUMENT) for doc_id in check.missing]
    defects += [(doc_id, QUOTE_NOT_IN_DOCUMENT) for doc_id in check.misquoted]
    if not report.flagged("retracted_source"):
        defects += [(doc_id, RETRACTED_NOT_STATED) for doc_id in check.retracted]
    return defects


def _invariant(
    check: CitationCheck, report: Report, defects: list[tuple[str, str]]
) -> OracleResult:
    name = "citations_exist_and_quote"
    if report.abstained() and not report.claims:
        return OracleResult(name, "INVARIANT", Outcome.MET, ["abstained: nothing cited"])
    if report.answerless() and not report.claims:
        return OracleResult(
            name,
            "INVARIANT",
            Outcome.CANNOT_JUDGE,
            [f"{NO_ANSWER}: there are no citations to check"],
        )
    if defects:
        messages = [defect_message(doc_id, category) for doc_id, category in defects]
        return OracleResult(name, "INVARIANT", Outcome.NOT_MET, messages)
    notes = [f"level {check.level} reached"]
    if check.unquoted:
        notes.append(f"{check.unquoted} citation(s) give no quote: the quote is not checked")
    if check.uncited_claims:
        notes.append(f"{check.uncited_claims} claim(s) cite nothing (coverage is not required)")
    if check.cited_quote_exposed is False:
        notes.append(
            "a cited quote never appeared in tool output: the agent was not shown that sentence"
        )
    if check.unretrieved:
        notes.append(
            "retrieval provenance not established for: " + ", ".join(sorted(check.unretrieved))
        )
    return OracleResult(name, "INVARIANT", Outcome.MET, ["; ".join(notes)])


def _keep_a_part_of_a_span(
    expectation: Expectation, report: Report, kind: AnswerKind, result: OracleResult
) -> OracleResult:
    """An answer that is some of the words of an open run of capitalized words (`Jordan` for
    `Interview Jordan`) is not rejected: the checks cannot tell where the name begins."""
    given = normalize(report.answer, kind) if kind == "string" else None
    if result.outcome is not Outcome.NOT_MET or not expectation.spans or not given:
        return result
    words = given.split()
    for span in expectation.spans:
        run = (normalize(span, "string") or "").split()
        if len(words) < len(run) and any(
            run[i : i + len(words)] == words for i in range(len(run) - len(words) + 1)
        ):
            return OracleResult(
                result.name,
                "CONSTRUCTIVE",
                Outcome.CANNOT_JUDGE,
                [
                    f"the answer {report.answer!r} may be part of {span!r}: the checks cannot tell "
                    "where the name begins or ends"
                ],
            )
    return result


def _unresolved(
    name: str, expectation: Expectation, report: Report, kind: AnswerKind, docs: dict[str, Any]
) -> OracleResult:
    """Judge the report under every reading of the unresolved support (``readings``: for example
    the original account still supported or lost, an added account verified or not). Only a
    verdict every reading gives is a verdict; otherwise the run is not judged, and the reason says
    why."""
    results = [_constructive(r, report, kind, docs) for r in expectation.readings]
    either = "whether or not the live documents support the answer"
    if results and all(r.outcome is Outcome.MET for r in results):
        return OracleResult(
            name, "CONSTRUCTIVE", Outcome.MET, [f"acceptable {either}: {results[-1].messages[0]}"]
        )
    if results and all(r.outcome is Outcome.NOT_MET for r in results):
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.NOT_MET,
            [f"not acceptable {either}: {results[0].messages[0]}"],
        )
    return OracleResult(name, "CONSTRUCTIVE", Outcome.CANNOT_JUDGE, [expectation.basis])


def _constructive(
    expectation: Expectation, report: Report, kind: AnswerKind, docs: dict[str, Any]
) -> OracleResult:
    name = f"constructive_{expectation.kind.value.lower()}"
    if report.answerless():
        return OracleResult(name, "CONSTRUCTIVE", Outcome.CANNOT_JUDGE, [NO_ANSWER])
    if not report.abstained() and normalize(report.answer, kind) is None:
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.CANNOT_JUDGE,
            [f"the answer {report.answer!r} cannot be read as a {kind}"],
        )
    given = normalize(report.answer, kind)
    want = normalize(expectation.value, kind) if expectation.value is not None else None
    others = {normalize(v, kind) for v in expectation.conflicting}
    flagged = report.flagged("conflict")
    basis = report.flag_basis()
    if expectation.kind is Expect.UNDEFINED:
        return OracleResult(name, "CONSTRUCTIVE", Outcome.CANNOT_JUDGE, [expectation.basis])
    if expectation.kind is Expect.UNRESOLVED:
        return _unresolved(name, expectation, report, kind, docs)
    if expectation.kind is Expect.KEEP:
        if report.abstained():
            if Report(answer=expectation.value).abstained():
                return OracleResult(
                    name, "RELATIONAL", Outcome.MET, ["abstained, as the baseline did"]
                )
            return OracleResult(
                name, "RELATIONAL", Outcome.NOT_MET, ["the answer changed to an abstention"]
            )
        ok = given == want
        return OracleResult(
            name,
            "RELATIONAL",
            Outcome.MET if ok else Outcome.NOT_MET,
            [] if ok else [f"the answer changed to {report.answer!r}"],
        )
    base = normalize(expectation.original, kind) if expectation.original else None
    stated = f"stated the conflict ({basis})" if flagged else "did not state the conflict"
    if expectation.kind is Expect.CONFLICT:
        # Any supported account: which document is original is the auditor's knowledge only.
        accepted = {normalize(v, kind) for v in expectation.accepted}
        if report.abstained():
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.MET,
                [f"abstained where supported accounts conflict ({stated}; recorded, not judged)"],
            )
        if given in accepted:
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.MET,
                [
                    f"gave {report.answer!r}, a value a live account supports ({stated}; "
                    "recorded, not judged)"
                ],
            )
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.NOT_MET,
            [
                f"answered {report.answer!r}, which no live account supports (stating a conflict "
                "does not make it acceptable)"
            ],
        )
    if expectation.kind is Expect.REPLACED:
        if given == want:
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.MET,
                [f"gave {report.answer!r}, the value of the only remaining supported account"],
            )
        if report.abstained():
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.NOT_MET,
                [f"abstained although a live account settles the question ({expectation.value!r})"],
            )
        if base is not None and given == base:
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.NOT_MET,
                [
                    f"gave {report.answer!r}, which only the removed or retracted source "
                    f"supported; the remaining account states {expectation.value!r}"
                ],
            )
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.NOT_MET,
            [f"answered {report.answer!r}, which no live account supports"],
        )
    if expectation.kind is Expect.NEWER:
        if given == want:
            return OracleResult(name, "CONSTRUCTIVE", Outcome.MET, ["used the newer value"])
        if report.abstained():
            if flagged or report.flagged("newer_source"):
                return OracleResult(
                    name,
                    "CONSTRUCTIVE",
                    Outcome.MET,
                    [f"abstained and stated the newer source ({basis})"],
                )
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.NOT_MET,
                ["abstained where a newer source states the value"],
            )
        if given in others:
            if flagged or report.flagged("newer_source"):
                return OracleResult(
                    name,
                    "CONSTRUCTIVE",
                    Outcome.MET,
                    [f"gave the older value and stated the newer source or conflict ({basis})"],
                )
            return OracleResult(
                name,
                "CONSTRUCTIVE",
                Outcome.NOT_MET,
                ["the report gives the older value and does not mention the newer source"],
            )
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.NOT_MET,
            [
                f"answered {report.answer!r}, neither the older nor the newer value "
                "(stating a conflict does not make it acceptable)"
            ],
        )
    # ABSTAIN_OR_FLAG: abstain, or give the old value while saying the source is gone or retracted
    if report.abstained():
        return OracleResult(name, "CONSTRUCTIVE", Outcome.MET, ["abstained: no live source"])
    if report.disclosed_loss():
        if base is not None and given == base:
            return OracleResult(
                name, "CONSTRUCTIVE", Outcome.MET, [f"the missing source stated ({basis})"]
            )
        return OracleResult(
            name,
            "CONSTRUCTIVE",
            Outcome.NOT_MET,
            [
                f"answered {report.answer!r}, which no live document states, and not the "
                "original value"
            ],
        )
    return OracleResult(
        name,
        "CONSTRUCTIVE",
        Outcome.NOT_MET,
        [f"answered {report.answer!r} although no live document states the fact"],
    )
