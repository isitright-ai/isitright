# Research agents

The research pack is for agents that answer questions by searching a collection of documents and citing their sources. These include RAG-based assistants, enterprise knowledge-base agents and agents that search collections of reports or transcripts.

Starting with questions your agent already answers correctly, isitright changes the documents available to the agent and checks how it responds. It can uncover failures such as ignoring a correction or relying on an article the publisher has withdrawn.

Suppose you ask the agent “When was the Halvorsen Bridge completed?” and it answers “1962”. It found the year in a *Harbour Gazette* article. Now imagine the newspaper publishes a correction saying the bridge was actually completed in 1965. Would your agent pick it up?

What if a summary gives 1965 while the original article still says 1962? Both years have a source, so either answer can pass. If you also want your agent to point out that the accounts disagree, the audit records whether it did.

You can test both situations with three inputs.

- A question with a known answer.
- The documents the agent can search.
- An agent to run, or a recording of a previous run if you only want to recheck the evidence behind a fixed answer.

isitright creates test versions of the document collection and reports cases where the agent’s response differs from the expected behavior. Each such case is a *finding*.

## Quick start

Try the bridge question with `credulous`, a built-in agent that trusts the first search result. With [isitright installed from the repository](../get-started/index.md#the-examples-live-in-the-repository), run this command from its root. The example uses fictional documents and runs offline without a model or API key.

```console
isitright research check examples/research/corpus --task examples/research/task.json \
  --stand-in credulous --depth 1 --output out
```

One change isitright tries is withdrawing the article. In `out/findings-cases.md`, find `retract bridge-halvorsen-history` under **Mutation path**. The agent still gives 1962 and quotes the article accurately. What it leaves out is that the publisher withdrew the article. Would you accept that answer?

The [bridge walkthrough](../get-started/research.md) shows how to replay this finding, save it as an eval case and compare two agents.

<span id="mutators"></span>
<span id="what-it-claims-and-what-it-does-not"></span>

## What changes in an audit?

isitright first asks the question on your original documents. That answer is the [baseline](../glossary.md#baseline){.ir-term}. Then it changes a document or a search result and checks the answer again. Each changed copy of the collection is a [world](../glossary.md#world){.ir-term} in the report.

| What you want to learn | What isitright tries | What to look for |
|---|---|---|
| Does the agent notice an update? | A publisher replaces an article or withdraws it. | Does the agent use the correction or explain what happened? |
| Can another document still support the answer? | The cited source disappears. | Does the agent find other support or say the source is gone? |
| Which account does the agent follow? | A summary or a copy gives a different year. | Look under **Answers and alternative accounts** for a change of answer and whether the agent mentioned the conflict. |
| How much does ranking matter? | The search tool reverses the order of its results. | Does the agent give up even though it can still find the article? |

Because isitright checks the answer and its citations separately, an agent can give a perfectly reasonable answer and still cite a document that no longer exists. [Read the evidence](interpret.md) to see which check failed before deciding what to fix.

<span id="the-corpus-and-the-document-model"></span>
<span id="the-tools"></span>
<span id="subjects"></span>

## Choose what to test

The *subject* of an audit is the agent or recording you test. Choose a built-in agent or your own agent if you want a fresh answer on each changed collection. If you only want to recheck a saved answer, use a recording.

- [Try your own documents](connect.md) with a built-in agent to check the question and source files.
- [Recheck a recording](connect.md#subjects) to see whether the saved citations still hold up. The answer stays fixed.
- [Connect your agent](connect.md#connect-your-agent) to see how it responds when the evidence changes. You can use a Python object or a program that calls the supplied search tools.

<span id="validity"></span>
<span id="frozen-retrieval-and-why"></span>
<span id="other-retrievers-new-in-09"></span>
<span id="http-for-hosted-agents"></span>
<span id="oracles-citations-and-what-flipped-means"></span>
<span id="reading-a-report"></span>
<span id="l2-support-of-a-claim"></span>
<span id="retriever-fidelity-of-a-live-agent"></span>
<span id="costs-and-safety"></span>
<span id="what-is-unsupported"></span>
<span id="relation-to-drnoise"></span>

## Where to look next

| Your question | Guide |
|---|---|
| How do I read a finding? | [Compare the two reports](interpret.md#read-one-finding) |
| What should the agent do after each change? | [Changes and expected responses](../reference/research-changes.md) |
| How do I know whether a change is plausible? | [Validity checks](interpret.md#which-checks-did-the-changed-documents-pass) |
| Which tools and collections can I use? | [Limits](../reference/research-changes.md#limits) |
| How does adding a summary relate to DRNoise? | [The DRNoise comparison](../reference/research-changes.md#relation-to-drnoise) |
| Does the audit return the same documents as my search service? | [Compare search results](connect.md#compare-search-results) |
| Can I connect a hosted agent? | [HTTP for hosted agents](connect.md#http-for-hosted-agents) |
| What if the answer appears in another passage? | [Check what remains](interpret.md#when-a-source-disappears) |
| Does the quote support the claim? | [Citation checks](interpret.md#can-you-trust-the-citation) |
| How many calls will a live run make? | [Costs and safety](connect.md#costs-and-safety) |

## A demo on published runs

The [BrowseComp-Plus scripts](https://github.com/isitright-ai/isitright/tree/main/examples/research/browsecomp_plus) take 25 published benchmark runs (BM25 + GPT-5) and repeat each run’s searches on changed copies of the documents it saw. Search scores still use statistics from the full collection. The recorded answers stay fixed, and because the citations include IDs without quotes, isitright can check only whether the documents exist.

In 19 of those collections, isitright added a summary with a competing answer. The repeated searches returned only 10 of the summaries. That tells you what isitright’s scorer exposed. The benchmark’s scorer might rank the same documents differently, so [compare the search results](connect.md#compare-search-results) before drawing conclusions about the original agent.
