# Glossary

Follow the link at the end of each entry for a fuller explanation.

## Baseline

The result on the original inputs, before isitright changes anything.

For example, suppose two SQL queries both return a total of 130 on the original database. That total is the baseline for both queries.

[How an audit works](concepts/how-it-works.md)

## Control

A test in which the agent should change its response when the inputs change.

For example, suppose an agent says a bridge was completed in 1962. If the newspaper withdraws the only article supporting that date, the agent should mention the withdrawal or decline to answer.

[How controls differ from traps](concepts/oracles-and-roles.md#roles-controls-and-traps)

## Fidelity

How closely the test environment matches the system you want to evaluate.

For example, isitright first tests queries written for BigQuery by running them on DuckDB. If the queries give different results there, run them on BigQuery to check whether they still disagree.

[How to interpret execution fidelity](concepts/validity-and-fidelity.md#execution-fidelity)

## Hint

A detail that helps isitright choose which data to try during an audit.

For example, a query that filters on `customer = 'ann'` gives isitright a reason to generate an order for Ann.

[How hints guide the search](concepts/hints.md)

## Mutation

One change isitright makes to test an eval case.

For example, isitright can add a row with a missing payment amount to test how a query handles incomplete data.

[How mutations work](concepts/worlds-and-mutations.md#mutations)

## Oracle

The rule or procedure that determines which result is acceptable for a test case.

For example, in a SQL audit, the reference query acts as the oracle. Its result on the changed database tells you what the candidate query should return.

[How expected results are determined](concepts/oracles-and-roles.md)

## Replay

A check that uses a saved test case to see whether a finding can be reproduced.

For example, if an agent relied on a withdrawn article, you can replay that finding to see whether the same check flags the response again.

[How to replay a finding](guides/replay-and-export.md#replay)

## Validity

Which checks the changed inputs passed.

A database row can fit the schema even if it breaks a business rule. Check which rules covered the change before relying on the result.

[Which rules cover a change](concepts/validity-and-fidelity.md#what-covers-a-change)

## World

One version of the data and environment your agent sees.

A collection with the original article and a collection with a withdrawal notice represent two different worlds.

[What makes up a world](concepts/worlds-and-mutations.md#world-state-atoms)
