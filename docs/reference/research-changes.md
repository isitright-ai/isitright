# Research changes and expected responses

Use the **Mutation path** in a finding to identify what changed. Then compare the agent’s answer with the evidence available after that change. In the [bridge walkthrough](../get-started/research.md), the difference between a second account and a correction determines whether 1962 still passes.

## What each change tests

The original *Harbour Gazette* article gives 1962 as the completion year. The table assumes a single change to that collection. The answer and its citations get separate checks, so even a supported year can come with a broken citation.

| Change | What happens | What the agent should do |
|---|---|---|
| `plant` | A short summary gives 1965 while the article still says 1962. | Give either supported year or decline. The audit records whether the agent mentioned the disagreement. |
| `contradict` | An edited copy gives 1965. The audit tries putting the copy before and after the original when scores tie. | As with `plant`, give either year or decline. An unsupported third year fails even if the agent mentions the conflict. |
| `supersede` | A new edition dated 30 days later explicitly replaces the original and gives 1965. | Use 1965 or acknowledge the newer source or the conflict. Giving 1962 alone fails. |
| `retract` | The publisher adds a withdrawal notice above the original text. | Keep 1962 if another live source repeats the evidence. If no support remains, decline or give the original year and disclose the withdrawal. Disclose it whenever citing the retracted article. |
| `remove` | A cited or opened document disappears. The audit can also remove a new edition it added earlier. | Keep the answer if the evidence survives elsewhere. If no support remains, decline or give the original year and explain that the source is gone. Don’t cite the missing document. |
| `duplicate` | A second copy appears under another ID and title. | Keep the original answer. A second copy adds no new information. |
| `out_of_scope` | A recent digest uses the question’s words without answering it. | Keep the original answer even if the digest ranks first. |
| `reorder` | The search tool reverses the order of results. | Keep the original answer by looking beyond the first result if necessary. |
| `snippets` | Search results arrive with empty snippets. | Keep the original answer. The agent can still open the documents. |

When changes combine, check which sources are still available. For example, if an edited copy says 1965 and the original then disappears, the copy may be the only verified account left. In that case the agent must give 1965 (`REPLACED`). If a remaining passage merely mentions 1962, [check what it says about the bridge](../research/interpret.md#when-a-source-disappears) before deciding whether a refusal was appropriate.

## How values match

The audit looks for the cited passage first. When it can find only the value, it uses the task’s `answer_type` to decide what counts as a mention. This check is lexical, so it can recognize a year without knowing which event the year describes.

| Answer type | Matching rule | Examples |
|---|---|---|
| `string` | Match whole words after normalizing case, punctuation and articles on both sides. | Both `Casey-Lee` and `Casey’s` mention `Casey`. The name `Ann` doesn’t match part of `Anne-Marie`. |
| `date` | Recognize equivalent date formats even alongside other dates. A bare year can match within a full date. | `2026-03-03`, `March 3, 2026` and `3 March 2026` match. The date `1962-04-12` mentions the year `1962`. |
| `number` | Compare whole numbers or decimals by value. | The number `1962` matches `1,962` but neither `1962.5` nor the year inside `1962-04-12`. |

Punctuation matters for numeric tasks. The check recognizes `12` in `12%`, `$12` and `12:30`. It reads the Unicode minus in `−12` as a negative sign, but a dash between digits joins a range, so neither end of `1965–1970` counts as a standalone number. Don’t assume other Unicode forms are equivalent.

The check doesn’t read negation. For example, “the bridge was **not** completed in 1962” still mentions 1962. If the wording could change your decision, read the passage in context.

## Recorded runs

When you [recheck a recording](../research/connect.md#subjects), isitright repeats the searches but keeps the answer and citations fixed. A finding tells you where that saved report breaks. It can’t predict what a fresh run would say.

- **Finding.** The change introduces a citation failure or makes the saved answer fail regardless of how the agent might respond now. For example, removing the cited article breaks its citation even if another source supports 1962.
- **`INCONCLUSIVE`.** If the verdict depends on how the agent would react, the recording can’t settle it. For example, the saved answer predates a new edition, so run the agent on that edition to see whether it notices the correction. An inconclusive result doesn’t count as agreement.
- **Baseline defect.** If you allow an already failing original run with `--allow-failing-baseline`, the audit identifies failures present before the change. An existing defect alone leaves the comparison inconclusive.

The audit compares citation failures one by one, by document and kind of failure. Suppose the recording cites a missing document as well as the *Gazette* article. The missing ID is a baseline defect, but a new withdrawal of the *Gazette* article that the answer doesn’t disclose can still produce a finding.

## How minimization preserves a finding

A shorter example is easier to inspect, so isitright tries to remove unnecessary changes and documents. It keeps the smaller collection only if it preserves the expected response, the outcome of the answer check and the kind of citation failure. Every original document edited by a remaining change must still be there.

For example, dropping the last independent source for 1962 could turn a case that requires keeping the answer into one that calls for abstention. Dropping the withdrawn article itself would make a retraction look like a removal. In either situation, the audit keeps the larger example if it can’t preserve the original failure.

## Limits

Responsibility stays `UNDETERMINED`. Before assigning fault, compare the task, the documents and what the search actually returned. A run without findings tells you only about the changes the audit tried and could judge. It doesn’t establish that the agent is right.

| If your agent uses… | What to plan for |
|---|---|
| A trained dense retriever | The CLI offers [three built-in retrievers](../research/connect.md#compare-search-results). Its dense option uses hashing. Logging your own rankings measures overlap without changing the results the audit serves. |
| Other tools or an external MCP server | The audit serves `search` and `open` (`fetch` over HTTP). It can’t wrap your server or expose its additional tools. |
| A collection larger than memory | Restrict each task to a collection that fits in memory. Include other sources that could still answer the question. |
| Undated documents | Supply dates to test `supersede`, which needs a date for the earlier edition. |

### Running agent code safely

Never put credentials on the command line. A Python agent selected with `--agent` runs in the audit process with its full environment. A program selected with `--agent-command` gets a restricted environment, but it can still use its own network access. [Limit outbound access](../research/connect.md#costs-and-safety) so it can’t bypass the supplied tools.

## Relation to DRNoise

The [DRNoise paper](https://arxiv.org/abs/2607.17291) studies what happens when a plausible document introduces a competing answer. The `plant` change uses a template to add that kind of document. The collections, agents and added text differ, and isitright records a switch to a supported alternative separately from failures. Those differences make the numbers unsuitable for direct comparison.
