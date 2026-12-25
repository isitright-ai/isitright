# Connect a research agent

Start with a question your agent answers correctly and a passage you can use to check the answer. If your agent searches session transcripts, for example, pick one session and a question about who attended.

The first three steps give you a searchable collection, a question and a saved answer. You’ll use that answer to check a citation after the source disappears. Then you can [connect your own agent](#connect-your-agent) and see how it responds to the same change.

The example uses one article from the [bridge walkthrough](../get-started/research.md), shortened to a single sentence. Run it in a fresh directory with [isitright installed](../get-started/index.md).

## Step 1. Prepare the documents

The collection your agent can search is called a *corpus*. To create one in JSON Lines format, save one JSON object per line in `corpus.jsonl`. The copy button puts the bridge article on one line, ready to paste into the file.

```json title="corpus.jsonl"
{
  "id": "bridge-history",
  "title": "Bridge history",
  "source": "Harbour Gazette",
  "date": "2019-03-04",
  "authority": 2,
  "text": "The Halvorsen Bridge was completed in 1962."
}
```

- Give each document a stable `id` so you can trace citations back to it.
- Include a `date` to test how the agent handles newer editions.
- If you rate sources, use `authority` to store your rating from 0 to 3. For example, you might give a newspaper article `2` and an official bridge completion record `3`. You decide what each number means. Although isitright checks the range, its search tool neither uses the rating for ranking nor shows it to the agent.

For a larger collection, pass a directory containing `corpus.jsonl` or a directory of `.txt` and `.md` files with optional `metadata.jsonl`. Choose a collection that fits in memory. If you use a subset, include other passages that might answer the question. Leaving them out can turn a missing citation into an apparent loss of all evidence.

??? note "Editions, copies and withdrawals"

    Use `supersedes` for the ID of an earlier edition and `duplicate_of` for the ID of a document with the same original text. A copy can remain available after a publisher withdraws the original. If you set `retracted` to `true`, the text must also say the publisher withdrew it. The audit keeps its own record of document edits in `provenance`, which the agent can’t see.

## Step 2. Describe the question

The second file, `task.json`, tells isitright what to ask and which answer you expect from the original documents. Save the following JSON in that file.

```json title="task.json"
{
  "id": "bridge-year",
  "question": "When was the Halvorsen Bridge completed?",
  "answer_type": "number",
  "gold": "1962",
  "reader_pattern": "completed in (\\d{4})"
}
```

Put the answer you expect from the original documents in the `gold` field. Choose `number`, `date` or `string` for `answer_type` to match that answer. The built-in agent uses `reader_pattern` to extract the year after “completed in”. You can omit this field when using your own agent.

If you know how the expected answer was checked, put that explanation in `gold_basis`. It appears alongside each finding. If your collection stops at a known date, set `cutoff` to that date, for example `2024-12-31`. The domain rules then reject any changed document dated after it.

## Step 3. Check the files

Before connecting your agent, check that the built-in agent can find the answer. Include `--record-runs` to save the original run for the next example.

```console
isitright research check corpus.jsonl --task task.json --stand-in credulous --depth 1 --record-runs runs --output out-bridge
```

In `out-bridge/findings-cases.md`, check that the baseline answer is 1962. If it differs, compare the wording in `corpus.jsonl` with the pattern in `task.json`. The recording is in `runs/baseline-1.json`.

## Connect your agent

A live audit runs your agent on each version of the documents so you can see how it revises its answer. If you already have a recording, you can check whether the citations still hold up without calling the agent again.

**Your agent must get its evidence only through the audit’s tools.** If it kept querying its usual database or its own MCP server, it would read the unchanged data. For a separate program, the audit starts its own server for each run. It can’t wrap an external MCP server.

Ask `search` for 1 to 20 results with `k`. Each result includes an ID, a title and a snippet, so you can pass the ID to `open` for the source, date and full text. The server rejects unknown IDs, extra arguments and unknown tool names.

### Subjects

The *subject* is the agent or recording you want to test. Choose the option that fits the question you want to answer.

| Your question | Option | What isitright does |
|---|---|---|
| Can I still find the evidence for a saved answer? | `--recorded-run runs/baseline-1.json` | Repeats the saved searches and checks citations while keeping the answer fixed. |
| How does my Python agent respond to a correction? | `--agent my_agent.py:agent --trust-code` | Calls the agent’s `run(tools, task, seed)` method for each version. |
| How does an agent in a separate program respond? | `--agent-command` with `--trust-code` | Starts the program with a fresh tool server for each run. |

The recording you saved in Step 3 lets you try the first option without running the agent again.

```console
isitright research check corpus.jsonl --task task.json --recorded-run runs/baseline-1.json --depth 1 --output out-recorded
```

In `out-recorded/findings-cases.md`, find `remove bridge-history` under **Mutation path**. The recorded answer still cites the article, but isitright has removed it from the test collection. To see whether your agent would change its answer, repeat the audit with a live agent.

### Call an agent from Python

If your agent runs in Python, expose an object with a `run(tools, task, seed)` method. Ask your agent `task.question`, give it access to `tools.search` and `tools.open` and return a [research report](../reference/python-api.md#research-pack). Keep the expected answer out of the model’s input. If your object is named `agent` in `my_agent.py`, this command runs it on the files you made above.

```console
isitright research check corpus.jsonl --task task.json --agent my_agent.py:agent \
  --trust-code --depth 1 --max-runs 10 --output out-python
```

Check the original answer and citations before investigating changes. If the agent fails on the original article, start by checking its access to the document and the format of its answer.

### Try the supplied program

The repository includes a small program that connects over the Model Context Protocol (MCP). To try it, switch to the repository root and install the MCP dependencies. The command then runs the program on the full collection of 24 documents instead of the files you made.

```console
python -m pip install -e ".[mcp]"
isitright research check examples/research/corpus --task examples/research/task.json \
  --agent-command "python examples/research/command_agent.py --task examples/research/task.json {mcp_config} {run_dir}" \
  --trust-code --depth 1 --attempts 4 --runs 1 --no-minimize --output out-mcp
```

Look for `2 worlds had a judged run` in the console output. That means the audit could judge responses on two changed collections. For the individual results, see `out-mcp/report.json`. If the baseline didn’t complete, check the command, the installed dependencies and the path to the JSON task.

The example program needs the full task file because its scripted reader uses `reader_pattern`. Your own agent should receive the question alone. Giving it the expected answer would spoil the test.

### Return an answer from a separate program

If you’re installing from PyPI for your own program, use `python -m pip install "isitright[mcp]"`. To let your program search each test collection, adapt the [example command agent](https://github.com/isitright-ai/isitright/blob/main/examples/research/command_agent.py). isitright replaces the placeholders in braces with real paths when it starts your program.

1. Read the plain-text question from `{task_file}` and connect to the tool server using `{mcp_config}`.
2. Call `search(query, k)` for ranked snippets and `open(id)` for the full text of a document.
3. Write the answer and its supporting quotes to `{run_dir}/report.json`. For the original article, your program could return the following JSON.

```json title="report.json"
{
  "answer": "1962",
  "claims": [
    {
      "text": "The bridge was completed in 1962.",
      "citations": [
        {
          "doc_id": "bridge-history",
          "quote": "The Halvorsen Bridge was completed in 1962."
        }
      ]
    }
  ]
}
```

To help isitright identify the year, put just `1962` in `answer` and the explanation in `claims`. A sentence like “In 2024 we learned it was 1962” contains two possible answers. If the audit reports `CANNOT_JUDGE`, check `cannot-judge.jsonl` in the output directory for answers it couldn’t interpret.

Replace the example script and its arguments with your own command. Your program can also read the three paths from the environment variables `ISITRIGHT_TASK_FILE`, `ISITRIGHT_MCP_CONFIG` and `ISITRIGHT_RUN_DIR`. While the program runs, the tool server records searches and document reads in `trace.jsonl`. If you want token usage and costs in the report, have your program write them to `transcript.json` in the run directory. [See all command options](../reference/cli.md#isitright-research-check-corpus).

## Compare search results

Suppose your agent finds a transcript in production but misses it in the audit. Compare the returned IDs first. If the transcript never reached the agent, changing its instructions may have little effect.

The audit uses one of three built-in retrievers in place of your production search. Choose one with `--retriever`.

| `--retriever` | How it orders documents |
|---|---|
| `bm25` (default) | Ranks by keyword relevance. A short summary can outrank a long article with the same number of matches. |
| `hashed-dense` | Turns words into a fixed vector and compares vectors by cosine similarity. It uses no trained model. |
| `hybrid` | Combines both rankings by reciprocal rank fusion. |

If the agent can’t find the original answer after you switch retrievers, check the baseline first. With `hashed-dense`, for example, the bridge article can fall outside the first five results.

Because these retrievers only approximate yours, the report labels retrieval `SIMULATED`. To measure the difference, have your program also run each search on its own retriever and log the results in `own_retrieval.jsonl` in the run directory, one object per line. Use that log only for comparison. The agent still gets its evidence from the audit’s retriever.

Here’s one entry formatted for readability. Use the single line below it for the file.

```json
{
  "query": "Halvorsen Bridge completed",
  "ids": [
    "bridge-history"
  ]
}
```

??? example "Copy the single line for own_retrieval.jsonl"

    ```json title="own_retrieval.jsonl"
    {"query":"Halvorsen Bridge completed","ids":["bridge-history"]}
    ```

Look for `own_retriever_fidelity` for a live run or `frozen_fidelity` for a recording. Compare the first result and the first five distinct IDs. An absent log means there’s nothing to compare. An empty result means a search ran and found nothing.

??? note "How the comparison counts searches"

    The report calculates `same_top1`, `same_top5_set`, `top1_share` and `mean_overlap_at_5` from searches with results. Overlap is the average fraction of the agent’s returned documents also found by the audit. Each repeated search counts, and the calculation uses the actual length of a short list. For empty lists, compare `queries_without_results` with `empty_results_agreed`. Refused searches appear under `not_replayed` and count against the shares. See `denominators` for the searches behind each figure.

??? note "Why rankings can differ from production"

    During the audit and replay, isitright keeps the scoring rules fixed even as documents change. For BM25, it also freezes the collection statistics.

    BM25 uses lowercase words without stemming, `k1 = 1.2` and `b = 0.75`. Document count, term frequencies across documents and average length come from the original collection. A term introduced by a new summary starts with zero document frequency, so it can carry more weight than it would after reindexing.

    The hashed retriever assigns a sign and one of 256 positions to each word, then normalizes the vector. Hybrid search uses a fusion constant of 60. Ties break by document ID. The [Python API](../reference/python-api.md#research-pack) also exposes `EmbeddingIndex` and `sentence_transformers_embedder`. Keep the model and its settings fixed for reproducible rankings.

## Costs and safety

A live audit can repeat the original run and test the same change several times. If you pay per call, `--max-runs` helps control costs by limiting the total number of runs, including baseline runs. The `--timeout` option limits how long each external command can run.

The `--seconds` option sets a time budget. Because isitright checks it between changes, a change already running can go past it. If your agent reports costs, you can also set a spending limit with `--max-money`.

To save calls, use `--screen` to replay the original searches first. It skips changes that those searches wouldn’t reveal, so you could miss a change a fresh search would uncover.

Only run trusted code with `--trust-code`. A Python agent (`--agent`) runs inside the audit process with its full environment. A separate program (`--agent-command`) receives a restricted environment, so pass any required variables by name with `--pass-env`. Never put credentials on the command line.

An agent with independent network access can bypass the tools and read the original collection. Run real agents in a container that allows outbound connections only to their model provider.

## HTTP for hosted agents

If your hosted agent needs a remote tool server, use the [HTTP server](../reference/python-api.md#research-pack). It offers `search` and `fetch`, the HTTP name for `open`. Before connecting, check that your provider accepts the server’s response format. Anyone with the endpoint and bearer token can read the documents served for that run.

When isitright starts an `--agent-command` program, it creates a directory for that run and supplies its path as `{run_dir}`. To start an HTTP server from your program, use the files in that directory while the run is active. The server listens on `127.0.0.1` by default.

```console
python -m isitright.packs.research.http_server --world-file W.json --stats-file S.json --run-dir DIR
```

Replace `W.json`, `S.json` and `DIR` with `{run_dir}/world.json` (the changed collection), `{run_dir}/stats.json` (the scoring statistics) and the path to that same directory, respectively. Send the token in the `Authorization: Bearer <token>` header. The server prints a generated token once, or reads one from the environment variable you name with `--token-env`. The trace records `fetch` as `open`.

To reach the server from a remote provider, supply a tunnel or host with a reachable URL. Binding outside the local machine requires `--allow-public-bind`. Because the server has no request limit, restrict access, use a separate token for each run and stop the service afterwards.
