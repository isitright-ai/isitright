# How an audit works

An isitright audit asks one question about each passing eval case: **does the pass depend on
something about the world that could change?**

It answers by search, in four moves:

1. **Change** the world in a small, described way, keeping it valid (a duplicated customer, a NULL, an
   order exactly at the page size).
2. **Run** your agent or query, and an *[oracle](oracles-and-roles.md)*, in the changed world. The oracle is a reference that
   works out what the right answer is *there*.
3. **Compare** the two. If they agree, move on to another change. If they disagree, you have a
   *divergence*.
4. **Shrink** the divergence to the smallest world that still shows it, and report it with how far to
   trust it.

Property-based testing (QuickCheck, Hypothesis) uses the same loop for functions. isitright applies
it to your own agent and your own passing evals, where the subject can be slow, costly and random, the
worlds must stay valid, and the oracle can itself be wrong. [About](../about.md) lists related work.

## The five inputs

| Input | What it is | SQL pack | Agent pack | Data pack | Research pack |
|---|---|---|---|---|---|
| **World spec** | What states of the world can exist | A schema (DDL or a SQLite file) and a target engine | A scenario's [entity schema](worlds-and-mutations.md#the-entity-model), tools and service parameters | Data files: a table is a collection, a row an entity | A frozen corpus of documents |
| **Constraints** | Which states are valid | Keys, types, foreign keys, plus domain rules you write | The same, plus the service's own validity rules | Types and the rules you declare, or a pandera schema | Document rules (dates, ids, supersession links) |
| **Task** | What the agent was asked | The question | The task text | The question | The question |
| **Subject** | What is under test | The candidate query | Your agent, run live | A recorded program (replayed), or your agent (live) | A stand-in, your agent, or a recorded run |
| **Oracle** | What is right in a changed world | The reference query, re-run on each world | Invariants and a reference procedure, re-run on each world | The gold program, re-run on each world | A reference procedure over the corpus says what the report should be |

A fixed gold *output* is not an oracle for this purpose. It says what was right in the original
world and nothing about a changed one. The oracle has to be a program that recomputes.

## The loop

```mermaid
flowchart TD
    A[Base world] --> B[Propose mutations<br/>generic families, steered by hints]
    B --> C{Valid?}
    C -- no --> X[Reject, count the reason]
    C -- yes --> D[Run subject and oracle]
    D --> E{Disagree?}
    E -- no --> B
    E -- yes --> F[Minimize the world<br/>or the mutation path]
    F --> G[Counterexample:<br/>diff, outputs, replay, export]
```

1. **Propose.** Generic *families* (a duplicated row, a NULL, a status one step off a gate) propose
   changes to the base world. [Hints](hints.md) say which fields and values matter for this task, so
   the budget goes to relevant changes first. Two mutations are composed when one is not enough.
2. **Validate.** A candidate that breaks a structural or domain rule is rejected before it runs.
   Every minimization step re-validates. See [Validity and fidelity](validity-and-fidelity.md).
3. **Run.** The host makes the world available (a database, an MCP server process) and the subject
   and oracle run in it. For a live agent this is expensive and noisy, so the loop is
   budgeted and statistical. See [Live agents](live-agents.md).
4. **Compare** under an explicit policy: multiset rows with column and float options for SQL; final
   state and call comparison for agents; numeric, text and frame comparators with a recorded tolerance
   for data answers; answer, conflict statement and citation checks for research reports.
5. **Minimize.** For deterministic subjects the whole world shrinks to a few rows. For live agents
   the *mutation path* shrinks (usually one to three atoms) because the agent only sees what it
   queries.
6. **Report.** A counterexample carries the minimal world diff, both outputs, validity, [fidelity](validity-and-fidelity.md#execution-fidelity),
   the oracle used, a replay artifact and an export as an eval case.

## What the search guarantees

It is a bounded, heuristic search. The generic families are not exhaustive and the mutators are not
complete the way an SMT-based equivalence checker is within its bound. Results are therefore
asymmetric:

- A counterexample is **evidence** that can be replayed.
- [`NOT_FOUND_WITHIN_BUDGET`](evidence.md#divergence_status) says what was tried and nothing more. The report lists the budget, the
  families run and skipped with the reason, the worlds each family made and ran, and what was
  rejected.

## Core and packs

The **core** knows nothing about SQL or MCP. It owns the world model, constraint language, [hints](hints.md),
mutation families, search, budgets, stochastic evaluation, minimization, replay and the report
schema. A **pack** maps its worlds into the core's entity model, supplies hosts that declare their
fidelity, and provides a comparator or oracle. You can add mutators, constraints, hints, oracles and
hosts without writing a pack; see [Write a mutator or host](../guides/extending.md).

isitright works at three levels:

1. **Core** (`isitright.core`): domain-independent, as above.
2. **Packs** (`isitright.packs.*`): one per kind of thing under test, not per engine or per agent.
   `sql` audits SQL queries, and SQLite, PostgreSQL and DuckDB are hosts inside it. `mcp` audits
   tool-calling agents. `data` audits agents that write and run Python over data files
   ([Data analysis agents](../data.md)). Code that belongs to one framework, such as the smolagents
   and PandasAI adapters of the data pack, lives inside the pack as an adapter.
3. **Tasks and benchmarks** (`examples/`, or your own files): the questions, reference programs,
   constraints and recorded programs an audit runs on. They are not part of the installed library.
   Where a benchmark has a convention the pack must read, the pack carries it: the data pack reads
   the `@name[value]` answer format of InfiAgent-DABench and the number of decimals a question asks
   for, and says so in [its comparison rules](../data.md#comparison).
