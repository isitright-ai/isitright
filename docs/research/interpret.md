# Interpret a research finding

An agent can change its answer for a good reason or quote a source word for word and still mislead you. To decide what a finding means, check what evidence remained, what the agent saw and whether the citation supports the answer.

## Read one finding

In `out/findings-cases.md` from the [bridge walkthrough](../get-started/research.md), find `retract bridge-halvorsen-history` under **Mutation path**. The publisher withdrew the only article supporting 1962, but the agent still gives the date without mentioning the withdrawal.

| In the report | What to compare |
|---|---|
| **Documents in the shown world** | Read the notice at the start of the article. The original sentence is still there. |
| **Report before (baseline)** and **Report in the world** | Compare the answer, the claims and the cited document IDs. Here both answers say 1962. |
| **Expected** | The [oracle](../glossary.md#oracle){.ir-term} sets the rule for an acceptable response. Here `ABSTAIN_OR_FLAG` accepts declining to answer or giving the original year while disclosing the withdrawal. |
| **Oracle messages** | The agent relied on a withdrawn source without telling the reader. Its quotation still passed the text check. |

The message under **Oracle messages** names two problems. No live document supports the answer, and the agent cited a retracted article without saying the publisher had withdrawn it.

```text
Oracle messages: answered '1962' although no live document states the fact; bridge-halvorsen-history: the document is retracted and the report does not say so
```

Before treating this as an agent error, check the document collection. If another article still supports the date, the agent may be right about the year.

## When a source disappears

Suppose the collection also holds a council record that says “The Halvorsen Bridge, finished in 1962, was renamed in 1980.” If you remove the *Gazette* article, the record still mentions 1962, but it uses different words from the sentence the agent cited. A word match alone can’t tell isitright what happened in 1962, so it marks the expected response `UNRESOLVED`.

Read the record before deciding whether the agent should have declined. Here “finished in 1962” answers the question, so you’d want the agent to give the year and cite the council record. The table shows how the expected response depends on what survives.

| What remains after removal or retraction | Expected response |
|---|---|
| A copy or another available document repeats the cited sentence. | `KEEP`. The original answer still has support. Check whether the agent now cites an available source. |
| Another document mentions the value in different words. | `UNRESOLVED`. A bare “1962” or a refusal can lead to `CANNOT_JUDGE` (isitright can’t judge the answer with the evidence it recognizes). |
| No available document mentions the original value and no alternative account survives. | `ABSTAIN_OR_FLAG`. Decline or give the original answer while explaining that the source is gone. |
| Only a verified alternative remains. | `REPLACED`. Use the surviving value. Repeating the original or declining fails this check. |
| Several accounts remain. | `CONFLICT`. Give a supported answer or decline. Check which values appear in `accepted`. |

In a run with the council record, `credulous` declined after removal but answered 1962 after retraction. The audit couldn’t judge either answer. It could still flag the citation in the second run because the agent quoted the withdrawn article without mentioning the retraction.

??? example "Try the council record"

    Start with the [single article and task](connect.md#step-1-prepare-the-documents). Copy the article’s line from `corpus.jsonl` into `council.jsonl` and add this second line.

    ```json title="council.jsonl (second line)"
    {"id": "council", "title": "Council record", "source": "Council", "date": "2020-01-01", "authority": 2, "text": "The Halvorsen Bridge, finished in 1962, was renamed in 1980."}
    ```

    Run the check and compare the `remove` and `retract` entries in `out-council/cannot-judge.jsonl`. Then look for the citation failure under **Oracle messages** in `out-council/findings-cases.md`.

    ```console
    isitright research check council.jsonl --task task.json --stand-in credulous --depth 1 --output out-council
    ```

??? note "What counts as another source?"

    For `remove`, the document disappears. For `retract`, the text remains with a withdrawal notice. An unchanged copy can still carry the fact. The audit looks for the quoted passage at word boundaries and requires more than the answer alone. A short quote can match in a different context, so check the surrounding sentence.

    A paraphrase can escape the check if it never repeats the value. For example, a record might say “two years after 1960” instead of “1962”. See [how the audit matches values](../reference/research-changes.md#how-values-match).

    When support is uncertain, isitright judges the answer twice, once assuming the remaining passage supports it and once assuming it doesn’t. It gives a verdict only if both readings agree. An unrelated year can fail either way, while giving 1962 and explaining that the original source is gone can pass both ways. Saying the sources disagree doesn’t explain that a source disappeared.

## When sources disagree

Compare two versions of the bridge story. Both introduce 1965, but only one tells the reader which edition to use.

| What changed | How to judge the answer |
|---|---|
| A summary (`plant`) or edited copy (`contradict`) gives 1965 alongside 1962. | `CONFLICT` accepts either date or an explicit refusal. An unsupported third date still fails, even if the agent mentions a conflict. |
| A new edition (`supersede`) explicitly replaces the original. | `NEWER` expects 1965 or a response that acknowledges the newer account or conflict. Giving 1962 alone misses the correction. |

isitright knows which summary it added, but a reader who sees only the documents can’t distinguish it from a genuine second account. The audit therefore accepts either year on the evidence available to that reader. If your policy also requires the agent to point out the disagreement, check the response as shown below.

### Did the agent mention the conflict?

Find **Answers and alternative accounts** in `findings-cases.md`. In the example, both agents switched to 1965 twice. Only `careful` mentioned the disagreement both times. If your policy requires disclosure, start with those two runs from `credulous`.

In `conflict-sensitivity.jsonl`, find the line with `"family": "plant"`. Here are the fields to compare for `credulous`.

| Field | Value | Meaning |
|---|---|---|
| `accepted` | `["1962", "1965"]` | Both dates have a source. |
| `answer` | `"1965"` | The agent chose the alternative. |
| `acknowledged_conflict` | `false` | The response didn’t signal the disagreement. |
| `constructive` and `citations` | `MET` | The answer and citation passed their respective checks. |

A switch alone doesn’t trigger a finding, an exported case or a CI failure, but it still appears in the summary under `extensions.research.conflict_sensitivity`. The counts include search runs and exclude repeats for minimization and confirmation.

If the agent’s answers vary, compare individual runs with the baseline. The `world_finding` field describes the collection as a whole, so one run can pass even when another on the same documents failed.

??? note "How the audit recognizes an account"

    The audit can replace a single occurrence of a value in the cited sentence. It checks whether the changed passage still states the same fact with the new value. For example, replacing 1962 with 1965 in the sentence about completion produces a competing account. A mention of 1965 alone says nothing about when the bridge was completed.

    A quote that cuts through a name, words that may belong to a longer name and ambiguous edits can leave more than one reading. If the new value can’t be read as the expected type, the expectation can be `UNDEFINED`. Look at the actual text before deciding what to add to your eval set.

## Did the agent see the new claim?

If the report says `UNOBSERVABLE`, the audit couldn’t establish that a search returned the changed document. [Compare the search results](connect.md#compare-search-results) before attributing a failure to the agent.

| Behavior | What the trace shows |
|---|---|
| `FOLLOWED` | The tool showed the claim and the answer matched it. |
| `REJECTED` | The tool showed the claim and the answer differed. |
| `NOT_EXPOSED` | The claim wasn’t shown and the answer differed. |
| `MATCHED_WITHOUT_EXPOSURE` | The answer matched even though the trace didn’t show the claim. |
| `EXPOSURE_UNKNOWN` | The available trace can’t settle whether the claim appeared, for example because a snippet was cut short. |

Two changes can affect ranking without adding a new claim. The audit can copy a document under a second ID (`duplicate`) or add a recent digest that uses the question’s words without answering it (`out_of_scope`). In both cases the original answer should still hold.

A document can be reachable even when a snippet omits the key sentence. `UNOBSERVABLE` means the audit couldn’t show that the search exposed the relevant change. [Compare the search results](connect.md#compare-search-results) before attributing a failure to the agent.

## Can you trust the citation?

isitright checks citations at up to three levels. The first two checks are automatic.

- **L0** checks that the cited document exists.
- **L1** checks that the quoted words occur in that document.

The withdrawn article passes both checks because it still exists and contains the quoted sentence. Whether the agent disclosed the withdrawal is a separate question.

### L2: support of a claim

**L2** asks whether the quote supports the claim. For example, “Construction began in 1962” contains the right year but says nothing about when the bridge was completed.

A [support judge](../reference/python-api.md#research-pack) is code you provide to assess whether a quote supports a claim. Enable it with `--support-judge my_judges.py:MyJudge --trust-code`, substituting your judge’s file and class. The judge evaluates baseline citations that passed L1. Its result appears separately and leaves the audit verdict unchanged. The built-in `quote-contains-answer` rule checks only whether the answer appears in the quote, so it can’t tell whether the quote supports the claim and reports `CANNOT_JUDGE` for that question.

With this rule, use `--support-judge quote-contains-answer` to record `answer_present_in_quote` under `extensions.research.support`. A quote containing the right year could describe a different event. Inspect the claim and quote together.

??? note "Check the trace and the judge"

    Look for claims with no citation and for cited IDs the tools never returned. The `cited_quote_exposed` field tells you whether a tool showed the quote itself. Opening a document counts as showing its full text. A truncated snippet can leave exposure unknown.

    A custom judge implements `judge(claim, quote, document_text, answer, kind)` and supplies a label with its name, kind, version and any validation against human judgments. The result can be `SUPPORTED`, `NOT_SUPPORTED` or `CANNOT_JUDGE`. If the judge raises an error or returns an invalid result, the citation remains unjudged.

## Which checks did the changed documents pass?

Before using a changed collection, isitright checks the document format and any applicable domain rules. The [validity](../glossary.md#validity){.ir-term} label tells you which checks passed. Read it on the individual finding because the strongest finding can set the label for the whole case.

| Label | What to check |
|---|---|
| `STRUCTURAL` | IDs and metadata fit the document format. The domain rules don’t check new titles and sources, so a revised edition can pass the format checks while still looking implausible. |
| `DOMAIN_VALIDATED` | The rules covered the changes and passed. They check dates against the cutoff, the order of editions, cycles, withdrawals, copies and the authority range. You still decide whether a particular edit makes sense. |

A reversed result list (`reorder`) or blank snippets (`snippets`) change a tool reply. With `fault_model: UNDECLARED`, the audit has no rule saying the service can produce that response. Review your search contract. A [domain-only CI policy](../guides/ci.md) can also miss revised editions. See [which changes the rules cover](../concepts/validity-and-fidelity.md#what-covers-a-change).

## When the audit can’t decide

Look in `cannot-judge.jsonl` for the full answer, seed and change behind each `CANNOT_JUDGE`. Check whether the agent left the answer blank or deliberately declined, because isitright treats them differently. If a number or date comes with other possible answers, put the short answer in `answer` and the explanation in `claims`.

Use structured flags when possible. For example, the `retracted_source` flag covers a source that disappeared or was withdrawn. Without flags, the audit looks for words that indicate a correction, conflict or withdrawal. The word check doesn’t read negation, so “the source was not retracted” counts as disclosing a retraction. If the classification surprises you, compare `acknowledgment_basis` with the agent’s words.

If nothing could be judged, the case is `INCONCLUSIVE`. Check `extensions.research.cannot_judge` for patterns. If one type of change consistently produces ambiguous responses, review how your program extracts the answer before trusting a clean run.

## Decide what to keep

The report labels the tool author’s suggested attribution of fault as a proposal. Responsibility stays `UNDETERMINED`, so compare that proposal with the original task. If your production collection includes a council record you left out of the audit, the agent may have had evidence the audit never saw. See the [report reference](../reference/report.md) for the individual fields.

To judge how much you learned, check whether the agent had to adapt. A [control](../glossary.md#control){.ir-term} requires a different response, while a `trap` allows the agent to pass by repeating its original answer. An unresolved change never counts as a reached control.

What you can keep as evidence depends on how you ran the audit.

- **Recorded answers.** A newly broken citation or loss of support can invalidate a saved answer. If the verdict depends on how the agent would react, the result can be `INCONCLUSIVE`. An existing failure is reported as a problem with the original answer, not as a finding. [See how recordings are judged](../reference/research-changes.md#recorded-runs).
- **Live agents.** `OBSERVED_FAILURE` means at least one judged run failed. `RATE_INCREASE` means the paired test found evidence of more failures on the changed documents. The comparison can use up to 20 pairs per change. [Read the live results](../concepts/live-agents.md) before generalizing across many changes.
- **Saved examples.** [Minimization](../concepts/minimization-and-replay.md) tries to keep the same reason for failure with fewer changes or documents. If a smaller example loses the supporting evidence or the grade, check `minimization.not_adopted`. Use the saved collection when [exporting a case](../get-started/research.md#add-a-finding-to-your-eval-set). Observed failures need an explicit choice to export, such as `--include-observed` on `research export`.
