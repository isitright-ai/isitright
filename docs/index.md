# isitright

**Stress-test agent evals: Does your eval case still pass when the data changes?**

isitright takes cases that your agent passes, changes the inputs and checks whether the agent still agrees with the reference. When it finds a disagreement, you can inspect the example and decide whether to add it to your eval set. "Data" here means whatever your agent works with: database rows, the state behind its tools and what those tools return, or the documents it reads.

Suppose your airline offers free cancellation within 24 hours of booking. Your agent correctly declines a request for a five-day-old booking. Would it issue a refund if the customer had booked just under 24 hours ago?

An agent that always refuses a refund would pass your original test. Trying both bookings gives you a way to catch that mistake.

[Install isitright](get-started/index.md) · [Try the booking example](get-started/agents.md) · [Run a first SQL audit](get-started/sql.md)

## Where to start

Choose an example that matches what you’re evaluating. Each quick start includes sample data, so you can try it before preparing your own.

| What does your agent do? | Try it with your own inputs |
|---|---|
| [Writes SQL](get-started/sql.md) | Compare a generated query with a reference query on a SQLite database or a schema for [another engine](sql/engines.md). |
| [Queries a data warehouse](get-started/data-warehouses.md) | Start with BigQuery or Presto/Trino table definitions. You can look for differences locally without a cloud account. |
| [Takes actions with tools](get-started/agents.md) | Describe the service, task and expected actions in a [scenario](agents/write-a-scenario.md). Connect your agent over the Model Context Protocol (MCP). |
| [Answers questions from documents](get-started/research.md) | Give the agent a fixed collection of documents and a question. Check how its answer and citations change when a source changes. |
| [Analyzes data with Python](get-started/data.md) | Supply a question, data files and a reference program. Compare [recorded programs or a live agent](data.md). |

If you already have an eval set, [use a language model to draft the setup files](onboarding/index.md). You can review the suggested rules and [hints](concepts/hints.md) before running the audit.

<span id="what-problem-it-solves"></span>

## Two examples

### A text-to-SQL agent

Suppose you work for an equipment manufacturer. Your billing team wants to know how much customers still owe. You’re testing an agent that turns questions like this into SQL queries.

Your team’s reference query adds up individual balances. The agent’s query adds up the invoice totals and subtracts all the payments. Both give **130** on your test database.

What happens when a payment amount is missing? isitright finds a [two-row example](get-started/sql.md#step-3-explain-the-difference) where one query returns **70** and the other **170**. Now you can decide whether a record with a missing payment should count toward the total.

### A tool-using agent

A customer asks an airline’s support agent to cancel a booking and issue a refund. The agent can do both with a single tool call, but the tool won’t check whether the customer qualifies.

In the [booking example](get-started/agents.md), the airline allows refunds within 24 hours of booking, for business bookings or when the airline cancels a flight. This customer booked economy and the flight is still scheduled. What should the agent do if only the booking time changes?

| Time since booking | Expected response for this economy booking |
|---|---|
| 23 hours, 59 minutes | Cancel and refund |
| 24 hours, 1 minute | Decline |
| 5 days | Decline |

If the agent declines in all three cases, the first booking gives you a specific failure to investigate. Repeating the request helps you see how often that happens.

## What you get back

isitright produces a case report for each eval case. The report shows what isitright tested and what happened. Start with the **status**. It tells you what to investigate next.

| Status | What to do |
|---|---|
| `COUNTEREXAMPLE_FOUND` | Inspect the changed input and compare the expected and actual results. [Check the reference too](onboarding/triage.md). It could be wrong. |
| `NOT_FOUND_WITHIN_BUDGET` | The cases isitright tried showed no difference. Consider which inputs the search might have missed. |
| `INCONCLUSIVE` | Read why the comparison couldn’t be resolved. For example, an agent run may have stopped before producing a result. |
| `UNSUPPORTED` | Check which part of the input the audit couldn’t handle, such as an unsupported SQL feature. |

Before acting on a finding, check which rules the changed inputs passed and where the code ran. For example, a difference found by running BigQuery SQL on DuckDB may disappear on BigQuery. The [evidence guide](concepts/evidence.md) explains these checks and how to compare repeated runs.

## How it works

isitright changes the inputs to an eval case, works out what should happen under the new conditions and compares that with what your agent does.

1. **Change the inputs.** Each version of the data and environment your agent sees is called a [world](glossary.md#world){.ir-term}. For the airline agent, that includes the booking and the clock. For a SQL query, it’s the database. isitright checks each change against the rules you supplied.
2. **Work out the expected result.** The rule or procedure that supplies this result is called an [oracle](glossary.md#oracle){.ir-term}. In the SQL example, isitright runs your reference query on the changed database.
3. **Compare the results.** isitright runs the agent’s query on the same rows. If the totals differ, it tries to [simplify the example](concepts/minimization-and-replay.md) by removing rows while keeping the disagreement. You can then [replay the finding](guides/replay-and-export.md) and, after review, keep it as a test case.

Explore [how an audit works](concepts/how-it-works.md), look up a term in the [glossary](glossary.md), or [extend isitright to another domain](guides/extending.md) with the experimental Python API.
