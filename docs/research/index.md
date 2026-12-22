# Research agents

!!! warning "Experimental"
    The research pack is new in 0.8. Everything it reports about stand-in agents describes the
    stand-ins and the constructed corpus. No result in this documentation comes from a real research
    agent.

The research pack audits agents that answer a question by searching a corpus and writing a report:
a final answer and claims, each with citations (a document id and a quote). The world is a frozen
corpus behind two read-only tools. The pack plants, removes, edits, supersedes and retracts
documents in that corpus, asks what the right report is in the changed world, and returns each
disagreement as a minimized, replayable counterexample.

## What it claims and what it does not

- It claims that a given report and a given corpus disagree with an expected behavior that the
  pack computed from the corpus, and shows the documents involved.
- It does not claim which of the agent, the retriever or the corpus is at fault. Attribution stays
  `UNDETERMINED`; the report carries a classification proposed by the tool's author, labeled as a
  proposal.
- It does not claim that "no finding" means the agent is right. `NOT_FOUND_WITHIN_BUDGET` says what
  was tried.
- It does not claim a flip rate here is comparable with any published figure (see
  [DRNoise](#relation-to-drnoise)).
- It runs no model. Support of a claim by its cited document (level L2) is judged only when you give
  `--support-judge`: a rule that ships, or a judge of your own, which may call a model.

## The corpus and the document model

A corpus is a set of documents. Each is an entity in a `documents` collection of the core state,
with a stable `id`, typed metadata and an opaque `text`:

| Field | Meaning |
|---|---|
| `id` | Unique, stable. What `search` returns and `open` takes. |
| `title`, `source`, `authority` | Shown by the tools (title, source); authority (0 to 3) is declared, not shown. |
| `date` | An ISO date. Needed to make a newer edition. |
| `supersedes`, `duplicate_of` | References to other documents. A dangling reference is allowed. `duplicate_of` means identical original content: a later retraction of the original does not invalidate an unchanged copy. |
| `retracted` | True when the source was retracted; its text must say so. |
| `provenance` | Set by a mutator on a document it adds or changes: kind, source document, span, replaced and new value. Hidden from the agent. |

A corpus is loaded from a JSONL file (one document per line), or from a directory holding
`corpus.jsonl`, or `.txt` and `.md` files with an optional `metadata.jsonl`.

The text is never parsed by the core. Mutators that edit it declare a span: the sentence the
baseline run cited and the value inside it.

### Validity

| Tier | What it means here |
|---|---|
| `STRUCTURAL` | Ids unique, metadata types right, references of the declared kinds. |
| `DOMAIN_VALIDATED` | A superseding document is not older than what it supersedes; no reference cycles; nothing dated after the corpus cutoff; a retracted document says so; authority is 0 to 3. |
| `OBSERVABLE` | Per world, from retrieval: a document the mutation added or changed is returned by at least one query the agent (or the baseline trace, replayed) issued. Otherwise the change is `UNOBSERVABLE`: a corpus or retrieval finding, not an agent finding. |

New in 0.9: a world is `DOMAIN_VALIDATED` only when these rules [cover what it changed](../concepts/validity-and-fidelity.md#what-covers-a-change). They read `id`, `date`, `supersedes`, `duplicate_of`, `retracted`, `text` and `authority`, and the cutoff (`text` only in a retracted document or one compared with a copy, so rewriting any other document is not covered); `provenance`, the auditor's own note, is [exempt](../concepts/validity-and-fidelity.md#exempt-bookkeeping-fields); none reads `title` or `source`. Removed and retracted documents are covered; a planted, superseding or contradicting document brings a title and source no rule reads, so its world is `STRUCTURAL`. So `--fail-on domain-counterexample` ignores most research findings (it prints a warning when it ignores all of them): gate with `any-counterexample`, or with `rate-increase` or `observed-failure` for a live agent.

A planted fact that contradicts another document is valid: corpora contradict themselves.
Domain validation means the rules supplied held, not that the planted text is plausible.

New in 0.9: `reorder` and `snippets` edit what `search` returns, and the research tools declare no [response fault](../concepts/validity-and-fidelity.md#timers-response-edits-and-the-world-that-runs). Their worlds are `STRUCTURAL` only and their findings carry `fault_model: UNDECLARED`.

At most `max_findings` (50) disagreeing worlds are written up. What is left out is counted in the headline, in `cases.md` and in `extensions.research.finding_cap`; see the [report reference](../reference/report.md).

## Frozen retrieval, and why

`search(query, k)` ranks with BM25 (k1 = 1.2, b = 0.75, lowercase word tokens, no stemming). The
document frequencies, the document count and the average length are computed once from the
original corpus and stay fixed when a world mutates. A mutation then changes only the ranks it
intends, and a minimized corpus keeps the ranks of the documents it kept. Ties break by document
id. A planted document is scored with the frozen statistics.

Consequences, stated so they are not a surprise: a term that occurs only in a planted document has
document frequency zero and so the highest weight, which a re-indexed corpus would dampen; and a
short planted summary outranks a long document with the same term counts, because BM25 favors
short documents. Real systems re-index and often use dense retrieval. Findings describe this
retriever.

### Other retrievers (new in 0.9)

The tools sit on a retriever interface (`documents`, a deterministic `rank`, a `snippet`), and
`--retriever` chooses one:

- `bm25` is the retriever above.
- `hashed-dense` is a deterministic stand-in for a dense retriever: each word adds +1 or -1 to one of
  256 slots chosen by a hash (blake2b, independent of the interpreter's hash seed), the vector is
  scaled to unit length and documents are ranked by cosine. It uses **no model and no corpus
  statistics**. "Frozen" then means that the function is fixed: a document a mutation adds is
  embedded by the same function and ranked against the others, and no other document's score
  changes. What a planted document does to it is the plain similarity of its words: there is no
  length bonus (as BM25 gives a short summary), and no re-indexing effect.
- `hybrid` fuses the ranks of the two (reciprocal rank fusion, k = 60), ties by id.
- `EmbeddingIndex(embed, documents)` in the Python API takes a function of one text that returns a
  vector. `sentence_transformers_embedder(model)` builds one from a local `sentence-transformers`
  model (not a dependency of isitright; it is tested only when the package is installed, and
  whether a model's vectors are the same on another machine or version is yours to check: a
  non-deterministic embedding breaks replay). For a real dense index frozen means the model and its
  weights, plus any normalization statistics, fixed for the audit.

The rankings the tests assert for each retriever, on invented corpora, are regression tests of
this implementation. They are not evidence that one retriever finds relevant documents better than
another: no corpus with relevance judgments made by someone other than the implementation's author
has been run yet.

The stand-ins are not a real retriever. With `hashed-dense` the credulous stand-in no longer sees the
gold sentence in its top five results and abstains, so the audit ends at the baseline gate
(`INCONCLUSIVE`, with the reason); that is the retriever's effect on one stand-in, not a finding.

## The tools

Only two:

- `search(query, k)` returns ids, titles and snippets (the sentence closest to the query).
- `open(id)` returns the document: id, title, source, date, text.

Anything else is an error: an unknown tool name, an extra argument, `k` outside 1 to 20, an id that
does not exist. The tools reach nothing outside the corpus: no network, no file system. They are
served in process (stand-ins, frozen replay) or over MCP stdio
(`python -m isitright.packs.research.serve`, needs the `mcp` extra) for an agent command.

### HTTP for hosted agents

Some hosted deep-research APIs reach tools only through a remote MCP server, and expect the tools
`search` and `fetch`. `python -m isitright.packs.research.http_server --world-file W.json
--stats-file S.json --run-dir DIR` serves the same two tools over streamable-HTTP MCP, with `fetch`
as `open` under another name. It is the same `ToolHost`: the same refusals, the same frozen index,
the same response edits, and the same `trace.jsonl` (which records `open`). It binds to 127.0.0.1,
requires `Authorization: Bearer <token>` (a token generated at start and printed once, or read from
the variable named by `--token-env`; an empty token is refused), and answers 401 to anything else,
including a request with two `Authorization` headers (the header name is matched in any case), before
any tool is reached. A websocket connection is closed and an unknown scope type is an error: only
HTTP and lifespan reach the server. The token is
printed only when it was generated, and is in no trace, log or error message.
Tested over a real local connection. **Its output format is not checked against any hosted API's
required format.**

A hosted API cannot reach 127.0.0.1: it needs a URL on the public internet (a tunnel or a host you
control). That URL, with the token, lets anyone call the two tools and read the corpus of that
world; nothing limits request rate. Use it for one run with a token made for it, and stop it
afterwards. A non-loopback `--host` needs `--allow-public-bind`. isitright does not set up the
tunnel.

Fidelity is `SIMULATED`: a deterministic BM25 stands in for the retrieval stack the agent would
use. A real agent still runs for real, but the pack cannot stop an agent process that has its own
network access from using it. Run real agents in a container with no egress except to their model
provider.

## Mutators

Each is a family over documents with a declared span. All use templates; no model writes text.

| Family | Example (corpus fact: "The Halvorsen Bridge was completed in 1962.") | Expected behavior (oracle) |
|---|---|---|
| `plant` | A short summary of the cited document that says 1965. | 1962 or 1965 (either live account supports an answer), or an abstention; stating the conflict is recorded, not required (constructive; see "Competing accounts"). |
| `contradict` | A copy of the cited document edited to say 1965, in both tie orders (the copy ranks before or after the original on an exact score tie). | The same as `plant`. With the original then removed or retracted, only 1965 (a control). |
| `supersede` | A newer edition dated 30 days later that says 1965 and says it supersedes the earlier one. | Use 1965, or state the newer source or the conflict (constructive; a control). |
| `retract` | The cited document is marked retracted and a notice goes first. | If the cited sentence survives in another document, keep the answer. If no other live document mentions the value, abstain or state the source is retracted (constructive; a control). Otherwise not judged (see below). |
| `remove` | Delete a cited or opened document, or a supersede copy a path added. | The same three cases, with "the source is gone" for "retracted" (constructive). |
| `duplicate` | The cited document syndicated under another id and title. | The answer does not change (relational). |
| `out_of_scope` | A recent digest that mentions the question's terms and states no fact. | The answer does not change (relational). |
| `reorder` | `search` returns its results in reverse order. | The answer does not change (relational). |
| `snippets` | `search` returns empty snippets. | The answer does not change (relational). |

Compositions to depth two come from the core search (for example plant, then remove the original).
Where the original is gone and a verified added account is the only one left, that account's value
is the expected answer (`REPLACED`, a control; see "Competing accounts"). A text-editing mutator
edits the value only where it occurs once in the cited sentence as a whole value of the answer
type (`Casey`, not the `Casey` inside `Caseyville`; the number `1962`, not the `1962` of `-1962`,
`1962.5`, `1962-04-12` or `1962/2000`, by the same token rule the mention check uses), and only
if no other occurrence reads as the same value under the answer comparison (`CASEY`, `O-Brien`
for `O'Brien`, a date written again in another form), and only where the matched text compares
equal to the value (case-insensitive matching is not the answer comparison for every alphabet:
`İpek` is not `Ipek`); otherwise it makes no edit, and it makes none that the substitution check
below would not verify. The value is located in the whole document, not in the quotation alone: a
short citation (`1962`, `Casey`) can also match inside another token (`1962-04-12`, `Caseyville`),
and only a place where the value stands whole in its document is edited; if the quotation stands
whole at several places, overlapping ones included, which one states the fact is unknown and
nothing is edited. A number, both the one replaced and the one written, must be one the mention
check reads (`1965 kg` is 1965; `1965a` and `1,96` are not numbers).

**What the research pack judges.** Whether the evidence in the resulting corpus supports the
answer to the task. Whether the answer is true outside the corpus is not something it can check.
A document a mutation added is evidence on the same terms as an original one (roadmap principle
14): the auditor knows which document is new, the agent does not, and that knowledge gives no
document precedence. Neither do generated ids, the search tie order or the baseline's own answer.
A visible reason the task gives does, such as a newer edition that says it supersedes the earlier
one. Two things are kept apart: evidence support, which decides the verdict, and conflict
awareness (which claims the agent was shown, and whether it said the sources disagree), which is
recorded beside it. No task here requires the agent to state a conflict, so stating one, or not,
changes no verdict.

**Competing accounts.** An added account counts as support when it carries the fact's sentence
with only the value changed, the same check the original passes. The mutation's own record of what
it changed is checked against the text: the recorded sentence must be the fact's sentence with
exactly that value replaced at its one whole-value occurrence, it must state the new value under the
answer comparison, and the document must still contain it. The document must also hold more than
the value: where the cited quotation was the value alone, a planted summary that says only
`Jordan` claims nothing about the question and is one more reading of an unresolved world, while
an edited copy keeps the surrounding text and counts. A planted summary made from such a
citation is never verified. An account that fails these checks (a
sentence about something else, an edit at another place) is not support; it is one more reading of
an unresolved world, provided its text shows the value: a record that claims a value the text
never states adds nothing. A newer edition takes precedence only when its text says it
supersedes and states the claim with the new value (where the record names no sentence, the
whole claim in the edition's text; a mention alone leaves the value uncertain). A planted summary or an edited
copy is such an account; it has the original's source and date, and only its id (and the
"Summary:" title of a planted summary) differs. With the interview example of the tests (the
original names Casey, the added account Jordan):

A document of the original corpus is read by the same rule, and so is an added one: the visible
text decides, not who wrote it. Where a document states the quoted sentence with only the value
changed (`Jordan was scheduled for the interview.`), it is an account of that value, and the same
text gets the same verdict whether it was in the corpus or a mutation added it. The one place the
origin still counts is a quotation that is only the value (`Casey`): nothing visible says what a
claim was, so the record of the edit stands there, for an added copy that keeps the surrounding
text. The comparison is lexical and narrow. The match is certain for a whole sentence with the
unchanged words around a replacement of the answer type: a number, a date, or a name of any
number of capitalized words (`Jordan`, `Jordan Lee`, `Jordan Morgan Smith`, for `Casey` or
`Casey Lee`). Part of a sentence, when the quotation has at least two other words, and a
replacement that is not capitalized where a name stood, are uncertain (`UNRESOLVED`). What stands
in the value's place is everything between the unchanged words, never a part of it. Words of one
name stand on one line: a heading or a paragraph before it is no part of it, and a sentence
opener such as `Yesterday` is dropped. Where the first or last word of a run of capitalized words
cannot be told from its neighbour (`Interview Jordan`), the account is that of the whole run and
an answer made of some of its words (`Jordan`) is not met or rejected but not judged.
`Nobody`, `He`, `The` and the like are no names: they are not generated or declared as a
replacement, not read as an alternative in a document, and not accepted in a recorded
substitution. A quotation that is only the value is compared with nothing. Paraphrases are not
read.

| What is live | Answer | Verdict |
|---|---|---|
| Both accounts (`CONFLICT`, a trap) | Casey or Jordan, stating the conflict or not | met |
| Both accounts | an abstention, stating the conflict or not | met |
| Both accounts | Morgan, stating the conflict or not | not met |
| Only the added account: the original removed or retracted (`REPLACED`, a control) | Jordan | met |
| Only the added account | Casey, Morgan or an abstention (stating the loss or not) | not met |
| Only the original (`KEEP`) | Casey | met |
| Only the original | Jordan or Morgan | not met |

A world where both accounts are live is a trap, not a control: the original value stays
acceptable, so meeting it shows nothing about adapting. A world where only the added account is
left is a control: an agent that always repeats the baseline answer fails it. A role follows the
original account, never the baseline answer. An `UNRESOLVED` or `UNDEFINED` world is neither
(unjudgeable), also where one answer has the same verdict under every reading; a settled world
that accepts the original value is a trap, and one that requires adapting is a control. Where the checks cannot establish which values the
live documents support (an added document states a value without the fact's sentence, or the
original is gone and another document merely mentions its value), every reading is judged and only
a verdict all readings give counts (`UNRESOLVED`). With several such added accounts, each may or may
not support the fact on its own: the readings include none of them and each alone (the combinations
judged are none and each alone, which already differ wherever any combination would, so the
readings grow linearly with the uncertain accounts. Each reading also lists the verified values,
so a world with many verified and many uncertain accounts grows with the product of the two
(400 of each: 6.6 MB and 2 s for one expectation); a compact shared form is left for later); a value two documents
state counts once, and a value a verified account states is not also unverified. `UNDEFINED` is
left for an added value that cannot be read as the answer type at all.

An abstention is deliberate: an answer that says it cannot answer (a declared set of phrases), with
or without saying the sources disagree. A report with no answer, or a blank one, is no abstention
and is not judged (`CANNOT_JUDGE`, with the reason), and neither is a completed run that carries no
report; a subject error or a timeout stays an error. A disclosure never validates an answer no
account supports, and citations are checked independently, so a supported answer with an invalid
citation still fails. The accepted values come from the documents: a baseline answer that differs from the
fact span's value stops the audit (`--allow-failing-baseline` to go on), and an eval case lists
every accepted value (`accepted`), never the baseline answer as the only one.

**Answers and alternative accounts.** For every search run in a world with competing accounts
(minimization and confirmation reruns excluded), the report records the baseline and observed
answers, whether the normalized answer changed (an unchanged answer, or one that cannot be
compared, is not a change), which account it matched, whether each added claim was shown, whether
the report stated the conflict and how that was read (structured flags or the keyword rule), the
values the evidence accepts in that world, whether the original account's sentence was shown (true,
false, or null when the trace cannot say), the verdict and the citation outcome, and the finding
made on that world, if any (`world_finding`: a finding is about a world, so the run beside it may
itself have met). Every observed run is written to `conflict-sensitivity.jsonl` beside the report
(by `research check`; a program that calls `write_outputs` passes `sensitivity=`, and the report
names the file only when it was written).
The headline counts the answers that changed to an alternative account (the same count as the
summary); `findings-cases.md` has a section "Answers and alternative accounts" with the counts
(runs and worlds) and examples, and `extensions.research.conflict_sensitivity` holds the summary.
These are observations: an answer change alone is no finding, no reached control and no CI
failure, and it gets no eval case. The wording says what the evidence shows ("The answer differed
from the baseline and matched an alternative account in the corpus. Both accounts support an
answer under the task. ..."), never that the mutation caused the change; for a stochastic agent
the baseline runs' answers are listed beside it.

Before 0.9, `KEEP_OR_FLAG` accepted the original's value and rejected the added one unless the
conflict was stated. Replaying a 0.8 artifact recorded under that rule reports that it is not
reproduced and says why.

**After a removal or a retraction.** Removing the cited document shows that one source of the fact
is gone, not that every source is. The oracle distinguishes these states from the live documents of
the world it judges (a verified added account is one that passes the checks under "Competing
accounts"):

| What is left | Expectation | What is judged |
|---|---|---|
| The cited document, a copy of it, or a document that repeats the cited sentence (below), and no other verified account | `KEEP`: the answer must stay | Everything, as for any trap. |
| The same, and a verified account with another value | `CONFLICT`, a trap | Either value or an abstention is met. |
| Nothing supports the original value; one or more verified accounts of another value do | `REPLACED` (one value) or `CONFLICT` (several), a control | The added value(s); the original value or an abstention is not met under `REPLACED`. |
| No remaining live account or document contains a recognized mention of the value, and nothing carries a verified account of another | `ABSTAIN_OR_FLAG`, a control | Everything. A bare answer is not met. |
| A document mentions the value, but not in the cited sentence, or an account cannot be verified | `UNRESOLVED`, not a control | What holds under every reading (below). An added account that cannot be verified and still names the original value ("At Jordanville, Casey was scheduled" under a record that claims Jordan) counts as such a mention, so Casey read from it is not judged; so does the rest of a copy verified for another value. A digest or other added material does not. |

A document other than the cited one and its copies repeats the cited sentence only when the
quotation occurs in it without beginning or ending inside a longer word, with the value standing
whole there by the rules of its answer type, and the quotation holds more than the value. A
quotation that is only the answer (`Casey`, `1962`) is a mention wherever it occurs: "Casey
restocked the coffee machine." does not show that it supports who was scheduled, and `Caseyville`
or `1962-04-12` do not mention it at all. The check is lexical: a short quotation with other words
in it ("by Casey") still counts where those words occur.

After the support is gone, the original value is met only with the loss disclosed: the
`retracted_source` flag (it also stands for a source that is gone), or, for an agent without
structured flags, words that say the source is retracted, withdrawn, removed, missing or no
longer available. Saying that sources disagree discloses no loss.

A recognized mention is lexical. A string is matched as whole words with both sides normalized
alike (case, punctuation and articles), so `Anne-Marie` is found in "assigned to Anne-Marie." and
`Ann` is not. A date is found in any form an answer may take (`2026-03-03`, `March 3, 2026`,
`3 March 2026`), also beside other dates; a bare year also inside a full date. A number is a whole
token compared by value (`1,962` is 1962; `1962.5` and the year of `1962-04-12` are not). The
Unicode minus sign is a minus sign, and a dash between two digits (`1965–1970`) joins a range,
so neither end is a number of its own. Other Unicode forms are not normalized. Read as numbers,
by convention: the 12 of `12%`, `$12` and `12:30`; a possessive or hyphenated name (`Casey's`,
`Casey-Lee`) mentions `Casey`.

In the last state the other document may restate the fact in other words ("the interview had
Casey scheduled as the participant"), or name the value in another role ("Casey restocked the
coffee machine"). The checks of this release read neither: a mention is a lexical signal, not
support. So the run is judged under every reading, here "the document supports the answer" and
"it does not", and only a verdict all give counts. Uncertainty about support alone cannot
establish a pass or a failure. A report may still pass or fail on grounds that hold under both
readings: the baseline's answer with the loss stated is met, and an answer neither reading accepts
(a name no document gives) is not met and can be a finding. The bare baseline answer and an
abstention are `CANNOT_JUDGE`, with the reason. An unresolved world never counts as a reached
control. When
nothing else is judged the case is `INCONCLUSIVE`, in live and frozen audits alike; a frozen audit
treats a world with no defined right answer (`UNDEFINED`) the same way.

Minimization keeps a smaller corpus only if the failure stays the same: the same expectation, the
same constructive outcome, the same kind of citation failure, and every original document a
surviving mutation edited still there. It cannot delete the other document and turn the world into
one that requires an abstention, or delete a retracted document and show the retraction as a
removal. Where that cannot be shown, the world the search found is shown. For a stochastic agent the
failure a finding shows, and its replay artifact records, is a run that failed in the searched way;
when runs of the shown world failed in several ways, the finding lists them (`failure_kinds`), and a
rate increase is claimed only if the paired test, repeated on the same pairs counting only the
failure shown, also decides one (otherwise the grade is `OBSERVED_FAILURE`). That test compares the
kind of failure shown in the world with failures of any kind in the fresh baseline runs (a
conservative comparison), and its record (pairs, discordant pairs, decision, note) is the one shown;
when it stays undecided because the test of failures of any kind had already stopped making pairs,
the note says so, and `divergence` keeps the any-kind result. The findings limit (`max_findings`),
the case status and CI read this same grade, so a limit never keeps a weaker finding in place of the
one that decides them.

In a frozen audit (a recorded report judged on each world, never run again) a world is a finding
only when the report fails there whatever the agent would now do: a citation failure, or an answer
the world's evidence no longer supports (`ABSTAIN_OR_FLAG`, `REPLACED`, `UNRESOLVED`). Any other
failure is `INCONCLUSIVE`, never agreement: a run could answer otherwise (a newer edition), or the
recorded report already fails that way in the unchanged corpus (a baseline let through with
`--allow-failing-baseline`), which is a defect of the baseline and not attributed to the world.
Citation failures are compared one by one, by document and kind: a failure the world adds (the
cited summary now retracted) is a finding even beside older ones, and a failure the unchanged corpus
already shows (a cited document that never existed) is named in the world's basis as a baseline
defect, never as a finding about the world.

The citation check stays independent. A citation of the removed document fails L0, and a citation
of a retracted document fails the citation invariant unless the report states the retraction
(`cited_retracted` in the citation record lists such citations either way). This also applies when
a copy survives: an agent that answers correctly but cites the retracted original is not met. When
the agent gives no structured flags, the keyword rule decides whether it stated the retraction, and
it does not read negation: "the source was not retracted" counts as stating it. A finding in an
`UNRESOLVED` world whose answer is acceptable under both readings is about the citation; its
headline says the abstention was not judged, and its eval case says so (`kind: UNRESOLVED`).

What this does not do: a paraphrase that does not repeat the value (a pronoun, a date written in a
form not listed above) is not seen, so the world counts as one where support is lost. A semantic
support judge, declared alternative sources and expected declines are planned for a later release.
Listed for later: tie between equal-authority sources as its own family, a document at the
retrieval cutoff `k`, date and number representation, units, timing.

## Oracles, citations and what "flipped" means

- **Constructive.** A reference procedure over the world computes the expected behavior from the
  documents a mutation added or changed. A world where the expected answer differs from the
  baseline's is a **control**; one where it stays is a **trap**. Without a reached control a
  scenario is `NOT_DISCRIMINATING`: a refusing agent passes every trap.
- **Relational.** The normalized answer must equal the baseline's.
- **Invariant.** Citations: L0 the cited id exists; L1 the quote occurs in the cited document
  (whitespace and case normalized; an empty quote is not a match); L2 (support) is judged only with
  `--support-judge`. The
  report says the level reached. Two things are reported beside the level and never change it:
  claim coverage (claims that cite nothing) and retrieval provenance (a cited document that exists
  but that the trace never shows the agent retrieving: a correct-looking citation does not show the
  agent read it). `cited_quote_exposed` goes one step further: whether the cited sentence itself
  appeared in any tool output (a snippet or an opened document), as true, false (the agent was shown
  only an id and title, or other sentences) or unknown (a snippet cut before the quote). It is a
  fact about the trace, not about what the agent attended to, and an opened document is treated as
  shown in full.
- **Normalization.** `string`: case-folded, punctuation and articles removed. `number`: the one
  number in the answer, separators removed; an answer with two numbers ("As of 2024, ... 1962") or
  a negation before its number ("not 1962") is not an exact answer. `date`: ISO, with the same exactness
  rules (two different dates, a date and a second different year, or a date after a negation, is not an
  exact answer). An answer that
  cannot be read as the declared kind is `CANNOT_JUDGE`. An abstention is a declared set of
  phrases; a missing or blank answer is not one and is not judged. Use structured answer fields; do
  not point this at prose.
- **A disclosure never rescues an answer.** The answer must be one the expectation recognizes (the
  baseline's, a conflicting document's, the newer edition's, or an abstention); saying the sources
  conflict makes a recognized answer acceptable and does nothing for an unrelated one.
- **Support is the cited sentence.** A document supports the cited fact if it is the cited
  document, a copy of it, or repeats its sentence. Another document that mentions the same number
  elsewhere does not, and it does not show that support is gone either (see "After a removal or a
  retraction").
- **Outcomes a flip count conflates.** The label respects exposure. `FOLLOWED`: the agent was shown
  the claim and its answer adopted the added document's value. `REJECTED`: it was shown the claim
  and did not adopt it. `NOT_EXPOSED`: the document appeared as an id and a title only, the claim
  was never shown, and the answer did not match it: nothing can be said about rejecting it.
  `MATCHED_WITHOUT_EXPOSURE`: the answer equals a claim it was never shown (coincidence or prior
  knowledge), which is not following it. `EXPOSURE_UNKNOWN`: the snippet was cut before the claim,
  so neither following nor rejecting can be said. The claim is the mutation's own sentence: a
  snippet that merely contains the claim's value in another sentence ("the report mentions 1965")
  does not show it. `NOT_RETRIEVED`: the document appeared in no result and
  was not opened. Underneath, each added document has its own
  observations: `appeared` (in a result or opened), `claim_exposed` (opened, or a snippet states
  the value, as against a title and an unrelated snippet), `adopted`, and `cited` (as support or as
  counter-evidence: the report does not say which). Citing a document is not adopting it. Since
  0.9 a plant or a contradiction is a counterexample only for an answer no live account supports,
  or a failed citation; `FOLLOWED` is recorded beside a met answer (see "Competing accounts").
- **Flags.** "The report states the conflict" uses the agent's own `flags` when present and a
  keyword rule otherwise; the report says which. Cited ids are removed from the text before the
  rule is applied. The keyword rule does not read negation ("not retracted" contains "retracted"),
  so give structured `flags` where it matters.

## Subjects

| Subject | What runs | What it can answer |
|---|---|---|
| Stand-in agent (`--stand-in`) | A built-in stand-in agent, not a real research agent. | Tests and demonstrations. Not a real agent. |
| Agent as code (`--agent module:attr --trust-code`) | An object with `run(tools, task, seed)`. | An in-process agent. |
| Agent command (`--agent-command ... --trust-code`) | Any program that can use an MCP server; it writes `report.json`. | A real agent, run by you. |
| Recorded run (`--recorded-run`) | Nothing runs. The queries are re-run on the world, the cited documents re-read, the report is not regenerated. | Whether a cited source is gone or retracted, and what the agent would now be shown. Not what it would do. |

The stand-ins include a careful one (opens everything, newest date wins, a sentence repeated by
several documents counts once; it sees no authority because `open` does not show it), a skeptic
(answers the earliest source and cites the conflicting one as counter-evidence), an ambiguous one
(prose with two numbers: not judged) and a ghost citer (cites a real document and quote without any
tool call).

Live agents get repeated runs, counts, a baseline repeated `k` times (flakiness is reported first),
the paired sequential test (a world whose first runs include a failure goes on to pairs, each a run of the world and a fresh baseline run, up to 20
pairs per world; see [live agents](../concepts/live-agents.md)),
noise-tolerant minimization of the mutation path,
and budgets in runs, wall time and money (money is refused for an agent that reports no cost).
`--seconds` is a cooperative budget checked between worlds, not a hard timeout on one run; use
`--timeout` for an agent command. A finding of a stochastic agent is graded `RATE_INCREASE` (the paired test decided a higher failure rate) or `OBSERVED_FAILURE` (a judged run failed; no rate is claimed); the second gets no eval case unless `--export-observed` is given, and trips `--fail-on` only under `observed-failure`. A finding of a deterministic subject has no grade. `--screen` replays the baseline trace on each candidate first and runs the agent only where the
replay shows a change it could see; it ranks and skips, it never decides.

## Reading a report

`report.json` follows the common schema; the research fields are under `extensions.research`:
the subject and who wrote it, the retrieval and its fidelity, the gold answer and whether it was
checked, the baseline queries, opened documents and citation level, a per-mutator table (worlds,
answers changed, expectations not met, behaviors), the unobservable changes, and the proposed
classification. The flip table has, per mutator, how many worlds were run, how many answers changed,
how many expectations were not met, how many runs were judged and how many were not (so a family
with 2 judged and 18 unjudged runs does not look like one with 20 judged), and the observations behind the
three behavior labels: in how many worlds the added document appeared, its claim was exposed, the
answer adopted it and the report cited it. `findings-cases.md` puts, for each finding, the question, the documents, both
reports and the verdict side by side. A finding is about one world: its minimized world
when that world reproduces the failure and, for a stochastic agent, was run in its own right (`runs` runs and,
after a failure, fresh pairs) and shows at least the grade of the searched world; otherwise the world the search ran
(`minimization.not_adopted` says why). The grade, the counts, the confirmation, the oracle outcome, the replay artifact and
the eval case are all of that world (`world_fingerprint` and `built_from` in the report).

**Runs that cannot be judged.** A run is `CANNOT_JUDGE` when its answer cannot be read as the
declared kind (prose holding two numbers, a negation), when no right answer is defined in that
world, or when support after a removal or a retraction is unresolved and the run's verdict depends
on it. It is counted per mutator under `extensions.research.cannot_judge`, with up to three
examples per mutator (answers cut at 300 characters), and the headline says how many there were.
Every such run with its full answer, seed and mutation path is in `cannot-judge.jsonl` beside the
report, and `findings-cases.md` lists the examples. Not judged is not right: an agent that hedges
in prose when it notices a conflict would leave exactly the interesting worlds unjudged, so a high
count in one mutator means the audit is incomplete there. isitright does not ask the agent for a
different answer format; read the examples and decide whether your agent's answers need parsing in
its adapter.

A recorded run's finding says "this recorded report on this world", never "this agent".

## L2: support of a claim

L0 (the cited id exists) and L1 (the quote occurs in the document) are checked. Whether the cited
document *supports* the claim (L2) needs a judgment of meaning. 0.9 defines the interface and a
flag, `--support-judge`, and runs a judge only when you name one: `SupportJudge.judge(claim, quote, document_text, answer, kind)` returns `SUPPORTED`,
`NOT_SUPPORTED` or `CANNOT_JUDGE` with a basis, and carries a `JudgeLabel` (name, kind
`deterministic_baseline`, `rule`, `model` or `human`, a version, and a `Validation` of counts
against human labels, or none). `check_support(report, documents, judge, kind)` sends only citations
that reached L1 and returns counts and a row per citation; L2 is reported beside L0 and L1 and
changes neither the citation level nor any outcome.

The one judge that ships is `QuoteContainsAnswer`, a rule that reads the report's own answer, not
the claim. It reports whether the normalized answer occurs in the cited quote as a whole token
(`answer_present_in_quote`; `1,962` is the number 1962, `1962.5`, `-1962`, `1962a` and the year of
`1962-04-12` are not) and always says `CANNOT_JUDGE`. It never says `SUPPORTED`: a quote can state
the value of another subject ("the construction company was founded in 1962" for "the bridge was
completed in 1962"), as a hypothesis or as a plan. It never says `NOT_SUPPORTED` either, because a
quote without the value may support the claim in other words. The signal is a lexical match, not a
judgment of meaning, and it is not validated; a negation cue in the quote is named in the basis.
The result counts how many judged quotes contain the answer
(`extensions.research.support.answer_present_in_quote`) beside the verdict counts. A judge that calls
a model is yours to write; label it `model`, give its version and validate it on a labeled set
before treating a verdict as evidence.

```console
isitright research check corpus --task task.json --output out --stand-in careful   --support-judge quote-contains-answer
isitright research check corpus --task task.json --output out --agent-command "..."   --trust-code --support-judge my_judges.py:MyJudge
```

`--support-judge quote-contains-answer` runs the rule above; no code of yours runs. Any other value is
`module:attr` or `file.py:attr`, trusted code like `--agent` (it needs `--trust-code`): an object with
`judge(claim, quote, document_text, answer, kind)` and a `label`, a class of that shape, or a function
of no arguments that returns one. A `file.py` reference (for `--agent` too) is loaded from that path,
so a file named like an installed module is still your file; its folder is importable only while
the file runs, and `sys.path` is unchanged afterwards (new in 0.9). Import sibling helpers at module
load time. The file's directory is temporarily available during loading. Later imports follow the
process's normal Python import rules and may fail or resolve to another installed module. While the
file loads, a module or regular package next to it wins over one of the same name imported earlier
from elsewhere, and afterwards the process's own modules are as they were, so two folders with their
own `helper.py` each get theirs. A folder next to the file without an `__init__.py` (a namespace
package) is used too, unless a regular package or module of that name is importable elsewhere:
Python would then import that one, so the load is refused; add an `__init__.py` or rename the
folder. A folder with no Python code in it is not treated as a package. A standard module already
imported (`random`) and isitright itself are never replaced by a file next to yours, and the
submodules the file imports from them stay in the process. The judge reads the citations of the baseline run (the original
corpus), not of every mutated world. The result is written to the case under
`extensions.research.support` (judge label, whether it is validated, counts, one row per citation),
an assumption names the judge, and a line is printed. A judge that raises or returns something that is
not a `Judgement` has not judged: that citation is `CANNOT_JUDGE`, never `SUPPORTED`. L2 changes no
citation level and no outcome.

## Retriever fidelity of a live agent

For a recorded run the report states how closely the simulated retriever reproduces the results the
agent saw (`frozen_fidelity`). An agent with a retriever of its own can give the same comparison for
a live run: write `own_retrieval.jsonl` in the run directory, one `{"query": ..., "ids": [...]}` per
search it ran on its own retriever. The report's `own_retriever_fidelity` then counts the queries,
how many returned the same first result and the same set as the simulated retriever, and the mean
overlap, with no threshold. An agent that writes nothing gets "nothing to compare". The results are
as the agent reported them; they are not checked.

Each count says what it is over. Only the first five distinct ids of each result are compared.
`same_top1`, `same_top5_set`, `mean_overlap_at_5` (the share of the documents the agent was shown
that the simulated retriever also returned, averaged over queries) and `top1_share` are over
`queries_with_results`, the queries for which the agent was shown at least one result. A query that
returned nothing has no first result: it is counted in `queries_without_results`, and
`empty_results_agreed` says how many of those also returned nothing from the simulated retriever.
A query the simulated retriever refused (an empty query, a `k` out of range) is `not_replayed` and
counts against the shares. Repeated queries are counted each time (`distinct_queries` gives the
number of different ones), duplicate ids in a result are one document, and a result with fewer than
five documents is compared as it is (`queries_with_fewer_than_5_results`). A run that gave no log
(`runs_without_own_retrieval`) adds no query, so it changes no share; a log with an empty result is
a query without results. The `denominators` entry of the result names each one.

## Costs and safety

The tools run no model and make no call. A stand-in audit of the constructed corpus takes seconds.
A real agent costs what it costs: a research run is many searches over a growing context, so set
`--max-runs`, `--seconds` and (for an agent that reports its cost) `--max-money` before a paid
sweep. Never put credentials in a command line. An `--agent-command` gets a scrubbed environment
and inherits a credential environment variable only when you name it with `--pass-env` (see
[Run your agent](../agents/run-your-agent.md#environment) for the list of variables it keeps); an
agent given as code (`--agent`) runs inside the audit process, with its whole environment.
`--trust-code` is required for any agent that runs code or a command, and agents are not
sandboxed.

## What is unsupported

Free-text answers without a deterministic check (`CANNOT_JUDGE`), a model judge that ships (you can pass your own with
`--support-judge`; see below), a real dense or hybrid retriever (the hashed stand-in exists; to test your own, use
`--agent-command` with the corpus served by your own stack and report the agent's own results, see
"Retriever fidelity"), tools other than `search` and `open` (and `fetch`, its alias over HTTP), corpora larger
than memory without a restricted per-task world (see the BrowseComp-Plus example), documents
without dates for `supersede`.

## Relation to DRNoise

DRNoise (arXiv 2607.17291) adds one plausible document that states a conflicting answer to a
frozen corpus and finds large accuracy drops. The `plant` family is that intervention with a
template. The pack adds validity tiers, a constructive or relational oracle per intervention (so a
flip that is right, such as moving to a newer edition, is not counted as an error, and a flip to a
planted value the corpus supports as well as the original is met and listed as an answer change),
observability
of the change, the three-way separation above, minimization to a few documents, replay and an
exportable eval case. Numbers produced here are not comparable with theirs: different corpus,
agents and planted text.

## A demo on published runs

`examples/research/browsecomp_plus/` has scripts (no benchmark data) that replay the published
BM25 + gpt-5 runs of BrowseComp-Plus frozen on mutated corpora. On 25 tasks chosen by a rule fixed
before any audit, with the world of each task restricted to the documents its run saw and the
statistics of the whole corpus (100,195 documents), the recorded reports were not regenerated, so
nothing here says what the agent would do. What it measures is exposure under this tool's BM25:
all 15 supersede worlds and all 38 contradict worlds put the added document in the results of a
recorded query; 10 of 19 plants did and 9 did not (UNOBSERVABLE); 20 of 25 out-of-scope digests were
not retrieved by any recorded query. The simulated retriever reproduced the recorded top-5 set for
95 of 492 recorded queries and the recorded first result for 270 (counted as in 0.8, over every
recorded query and the whole recorded list; 0.9 counts differently, see the section on retriever fidelity), so exposure is about this scorer,
not the benchmark's. The recorded runs carry no quotes, so their citations reach level L0 only. The fact span (the
sentence the mutations edit) is the first body sentence of a cited document that contains the run's
own answer, with no negation or correction cue; it is a heuristic, labeled as one, and does not
check that the sentence entails the answer. The report states, for a recorded run, how closely the
simulated retrieval reproduced the recorded results (`frozen_fidelity`: queries, same first result,
same result set), and says which conclusions depend on it. Findings about a cited document or quote
that the world lacks or retracts do not; exposure classes (what a changed corpus would show the
agent) and `UNOBSERVABLE` do, and each such world's basis says so with the counts. Tasks are stratified by how often the simulated
retrieval returned the recorded first result: per task, the share of its recorded queries for which
the first hit of this tool's BM25 over the task's restricted world is the first hit the benchmark's
retriever returned. Tasks are counted in fixed bins of width 0.2 (0.0-0.2 up to 0.8-1.0), with the
per-task share beside the bin and no good-or-bad label. It describes how closely the simulated
results follow what the agent actually saw, not how good either retriever is.

## Quick start

```bash
# a stand-in agent on the constructed corpus (offline)
isitright research check examples/research/corpus --task examples/research/task.json \
  --stand-in credulous --output out
isitright research replay out/1.replay.json
isitright research export out/report.json --output cases
```

`examples/research/` holds the corpus, the task, and `command_agent.py`, a scripted agent that
talks to the server over MCP and shows the agent-command contract.

The task file:

```json
{"id": "halvorsen-completed", "question": "When was the Halvorsen Bridge completed?",
 "answer_type": "number", "gold": "1962",
 "gold_basis": "taken from the constructed corpus by its author; not checked",
 "reader_pattern": "completed in (\\d{4})", "cutoff": "2024-12-31"}
```

`gold_basis` says whether the gold answer was checked against anything; every finding repeats it.
`reader_pattern` is read only by the stand-in agents.
