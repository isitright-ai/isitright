# Quick start: research agents

A newspaper says the Halvorsen Bridge was completed in 1962. Later, the publisher withdraws the article. If your agent keeps quoting it, a check for the year alone will still mark the answer correct.

You’ll run two built-in agents on the same question, find the withdrawal in a report and save it as a regression test. Everything runs offline. You’ll need the [base install and the example files](index.md#the-examples-live-in-the-repository). Run the commands from the repository root, using fresh output directories.

<span id="1-the-corpus-and-the-question"></span>

## Step 1. Find the original answer

The **corpus** is the collection the agent can search. The file `examples/research/corpus/corpus.jsonl` holds 24 fictional documents. Find `bridge-halvorsen-history`, a *Harbour Gazette* article that says “The Halvorsen Bridge was completed in 1962.”

In `examples/research/task.json`, the `question` field asks when the bridge was completed, and the `gold` field gives the expected answer, `1962`. That answer comes from the *Gazette* article. The audit tests how the agent uses these documents, so it takes the article’s date as given without checking the historical record.

<span id="2-audit-the-credulous-stand-in"></span>

## Step 2. Run an agent that trusts the first result

The `credulous` agent looks for the answer in the top search result. Use `--depth 1` to try one change at a time so you can see which change led to each finding.

```console
isitright research check examples/research/corpus --task examples/research/task.json \
  --stand-in credulous --depth 1 --output out
```

```text
Counterexample found: 3 world(s) where the report and the expected behavior disagree; 2 run(s) answered with an alternative account's value instead of the baseline's...
Wrote out/report.json
Wrote out/findings-cases.md
```

Start with the three findings. Each one shows a response that broke a rule for the changed collection. The headline also counts two runs in which the agent switched years. A switch alone isn’t a failure, as you’ll see in Step 3.

<span id="3-read-the-findings"></span>

## Step 3. Check what the agent missed

In **`out/findings-cases.md`**, find `retract bridge-halvorsen-history` under **Mutation path**. Compare **Report before (baseline)** with **Report in the world**. The [baseline](../glossary.md#baseline){.ir-term} is the original answer. The second report shows what the agent said after the change.

The file lists three findings, starting with the withdrawal.

| Change in this run | Agent’s answer | Why it was flagged |
|---|---|---|
| The publisher withdrew the only supporting article. | 1962 | It gave the year without mentioning the withdrawal. It could also have declined to answer. |
| A revised edition explicitly replaced the original and said 1965. | 1962 | It missed the correction and didn’t mention the newer source. |
| The tool returned the search results in reverse order. | “I cannot answer from the sources found.” | The article was still available further down the list. |

The third change leaves every document intact but reverses the results the search tool returns. Because the audit has no rule saying your service can do that, the report marks the change `fault_model UNDECLARED`. Check whether your service could ever reorder results this way before treating it as a failure.

In a separate test, isitright added a summary giving 1965 while the original article still said 1962. Look under **Answers and alternative accounts** to see how the agent switched to 1965. Both years had support, so this switch didn’t count as a finding. [See how competing accounts are judged](../research/interpret.md#when-sources-disagree).

<span id="4-replay-and-export"></span>

## Step 4. Replay the withdrawal and save a test case

Each finding has a numbered replay file. The withdrawal is finding 1, so its file is `out/1.replay.json`. [Replay](../glossary.md#replay){.ir-term} repeats the saved check offline. It can rerun a built-in agent but won’t call a live agent again. To test an agent you’ve changed, run `research check` again.

```console
isitright research replay out/1.replay.json
```

```text
every expected outcome reproduced
Reproduced.
```

### Add a finding to your eval set

Once you’ve found a mistake you want to catch in future runs, you can turn it into a regression test. The `research export` command saves each eligible finding as a separate JSON file.

```console
isitright research export out/report.json --output cases
```

```text
Wrote cases/1.eval-case.json
3 eval case(s) exported.
```

The first case, `cases/1.eval-case.json`, tests whether the agent relies on a withdrawn article. If your eval runner uses a different format, use these fields to map the case to your own inputs and expected result.

- Find the question in `payload.question`. It asks when the bridge was completed.
- Use the documents in `payload.corpus` so the agent sees the withdrawal notice.
- Look in `expectation.statement` for the rule the response must meet. The agent should decline to answer or mention that the source was withdrawn.

Add the case to your eval set with its changed documents. Running the question against the original article would miss the very mistake you want to catch.

<span id="5-the-careful-stand-in"></span>

## Step 5. Compare the two agents

An agent that always repeats 1962 can look reliable when the right answer stays the same. A [control](../glossary.md#control){.ir-term} tests whether it can respond differently when it should. Try `careful`, which opens the documents, checks dates and reports conflicts.

```console
isitright research check examples/research/corpus --task examples/research/task.json \
  --stand-in careful --depth 1 --output out-careful
```

```text
Wrote out-careful/report.json
Wrote out-careful/conflict-sensitivity.jsonl
```

In each `report.json`, look at `cases[0].controls.detail`. The first agent missed two of the three controls, so it handled just one.

| Agent | How many controls did it handle? | How often did it mention a conflict when it switched years? |
|---|---|---|
| `credulous` | `the expected behavior was never reached in 2 of 3 control worlds` | Neither time |
| `careful` | `the expected behavior was reached in all 3 control worlds` | Both times |

The first run’s control status is `NOT_DISCRIMINATING` because the agent missed two controls. The second agent handled all three, and the audit found no disagreement in any change it tried (`NOT_FOUND_WITHIN_BUDGET`).

To see how the agents handled competing accounts, find the two switches in each directory’s `conflict-sensitivity.jsonl`. [Compare the fields](../research/interpret.md#did-the-agent-mention-the-conflict) to see how the audit recognized a disclosure.

<span id="6-your-own-agent"></span>

## Try your own question

[Prepare your documents and connect an agent](../research/connect.md), or [interpret a finding](../research/interpret.md) before deciding whether to add it to your eval set.
