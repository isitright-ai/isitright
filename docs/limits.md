# What an audit shows and what it does not

An audit answers one question: did isitright find a valid change to your eval's world under which your agent's answer stops matching a reference? This page says what each pack changes, what a clean run establishes, and which parts of the eval isitright does not check. Read it before you act on a finding or on the absence of one.

## What each pack changes

isitright changes the world your agent sees and leaves everything else as you wrote it. Each changed world is validated first; a world that breaks your schema or your declared rules is never run.

| Pack | What isitright changes | What it leaves untouched |
|---|---|---|
| SQL | A copy of your database, or a generated one: duplicated rows, `NULL`s, ties, values next to a literal in your queries, empty groups, dates and numbers at their edges | Both queries, the schema, your real data (never modified) and the comparison policy |
| Agents | The state behind your tools. With declarations in your scenario also service parameters, tool responses and timers | The agent's prompt, model and code, the tools' handlers, the task text and your oracle |
| Data analysis | A copy of the data files: the generic families (duplicates, missing values, ties, boundary values, edge values), applied to tables with one row per entity | The agent's program, the question, the reference program and your data files on disk |
| Research | The corpus: a planted summary, an edited copy, a newer edition, a retraction, a removed document, a syndicated copy, an unrelated digest. Also the order or snippets of `search` results | The question, the agent, the documents that no mutation names, and the retriever's ranking rule. No model writes text |

The families an audit ran, and those it skipped with a reason, are listed in each report. [Worlds and mutations](concepts/worlds-and-mutations.md) describes the families.

## What a clean run establishes

`NOT_FOUND_WITHIN_BUDGET` says that isitright tried a number of worlds, from the families that applied, with this seed, and your subject agreed with the reference on all of them. It does not say the agent is correct. A family that needs a hint you did not give does not run. A rule you declared that is wrong hides worlds. A budget that ran out stops the search where it stands.

Before you rely on a clean result, read the report's counts: worlds proposed, valid and executed, families run and families skipped. If they are small, increase the budget or add hints. To explore other worlds, audit again with a different `--seed`.

For a live agent, one clean audit covers the runs it made. Agents answer differently from run to run, so isitright compares the runs of a changed world with fresh baseline runs and reports counts with their denominators.

## What is not measured

isitright has not measured how often it detects a real defect, or how often a finding turns out to be a false alarm, on a set of known cases. No page, report or number in this documentation is a detection rate or a false-positive rate. Two kinds of numbers are easy to mistake for one:

- The upper bound on false rate-increase claims under live agents is nominal: worlds tested times 0.05, computed on the assumption that no mutation had any effect. It is a property of the test, not a measured rate. [Live agents](concepts/live-agents.md) explains it.
- A count of findings is not a rate. It depends on the budget, the families that applied and the seed.

## What the checks do not cover

isitright compares your agent with a reference. It does not check the reference, or the scorer that decides pass or fail in your eval.

- **The reference is an implementation too.** A disagreement does not say which side is wrong. Attribution stays `UNDETERMINED` until you decide. [Reviewing findings](onboarding/triage.md) shows how.
- **Your scorer is not audited.** A grader that accepts a wrong answer, or an LLM judge that is inconsistent, is outside what isitright tests. isitright finds worlds where the agent and the reference differ under the comparison policy you configured.
- **Validity is as good as your rules.** `DOMAIN_VALIDATED` means a declared rule covers what the change touched. It does not mean the world can occur. [Validity and fidelity](concepts/validity-and-fidelity.md) has the tiers.
- **Citations are checked by text.** The research pack checks that a quoted passage occurs in the cited document, and that a claim's citation is not of a removed or retracted source. It judges whether a passage supports the claim only when you pass `--support-judge`.
- **Statistics are not judged.** The data pack compares answers within a tolerance. It does not judge whether a statistic computed from a handful of rows is meaningful.
- **A final message is not read.** The agents pack compares the final state and the writes. It does not check the last message the agent writes to the user.

## How the agents pack compares writes

An agent run meets the expected behavior only when both of these match the reference run:

1. The normalized final state of the world.
2. The sorted collection of successful writes that are not ignored.

A write is a call to a tool declared with `writes=True` that did not return an error. Each call is reduced by your scenario's `normalize_call` (by default the tool name and all its arguments, so a different free-text `reason` is a different write). The calls are sorted, so their order does not matter, and a duplicate counts: cancelling the same booking twice is not the same as cancelling it once. Failed calls, calls to tools not declared `writes=True` and tools named in `ignored_writes` are left out on both sides.

Two consequences follow. An agent can disagree with the reference even when its final state matches, because it made different writes. And when the reference made no write at all (a trap, such as a booking that must not be cancelled), any successful write by the agent is a disagreement, whatever the final state. The report says only that the expected behavior was not reached, not whether the state or the writes differed. To allow a write the policy permits besides what the reference does, list its tool in `ignored_writes` ([Write a scenario](agents/write-a-scenario.md#6-the-oracle) has the options).

## When evidence is incomplete: a removal in the research pack

Removing the document an agent cited shows that one source of a fact is gone, not that every source is. The research pack separates three cases, and the difference decides what the report may say.

Suppose a corpus says who was scheduled for an interview: "Casey was scheduled as the participant." The agent answers `Casey` and cites that document. isitright removes the document.

- **Another document repeats the sentence.** The answer has support left. If the agent still answers `Casey`, it passes. An agent that now abstains is a counterexample.
- **Nothing in the corpus mentions Casey.** The support is gone. The expected behavior is to abstain or to say the source is missing. An agent that still answers `Casey` has failed.
- **Another document says the same in other words** ("the interview had Casey scheduled as the participant"), or names Casey in another role. isitright cannot tell from the text whether that supports the answer. The expectation is `UNRESOLVED`, and the verdicts that depend on the answer are `CANNOT_JUDGE`, with the reason in the report. This is not a failure, not a pass and not a successful control. A report from such a world can still fail on what holds under every reading, for example an answer that names someone no document names.

The citation check runs on its own. A citation of the removed document fails the citation check, and so does a citation of a retracted one that the report does not call retracted. A supported answer with such a citation still fails. An inconclusive support question does not hide that failure, and a valid citation does not settle the support question. [Research agents](research/index.md#mutators) lists the full table.

## Hold out cases and audit again

Exported counterexamples describe what the audit found on this seed and this budget. If you tune an agent or a prompt until every exported case passes, the cases stop being a test of it. Keep some of them out of what you tune on. Then audit the changed agent again with a different `--seed` and compare. [Replay and export](guides/replay-and-export.md#hold-out-cases-and-audit-again) has the steps.
