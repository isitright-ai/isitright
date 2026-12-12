# SQL pack

The SQL pack tests two read-only queries, a **reference** (gold) and a **candidate** (generated),
against valid changes to a database. It is the same idea as test-suite accuracy and bounded SQL
equivalence checking: a query pair can agree on today's rows by accident. For example,
`SUM(owed - collected)` and `SUM(owed) - SUM(collected)` agree on complete rows and differ as soon as
one amount is `NULL`.

## What you provide

| Input | Form | Required |
|---|---|---|
| The database | A SQLite file (with or without rows), or DDL for PostgreSQL, BigQuery, Presto/Trino or SQLite | Yes |
| The query pairs | Two `.sql` files for `sql check`, or a JSONL suite for `sql suite` | Yes |
| Domain rules | A JSON Schema file, see [Domain constraints](domain-constraints.md) | No, but without it findings stay [`STRUCTURAL`](../concepts/validity-and-fidelity.md#validity-tiers) |
| Seed and budgets | `--seed`, `--max-attempts` | No |

You do **not** write [hints](../concepts/hints.md). The pack harvests the tables, columns and literals your queries use
and tries each literal, its neighbors and its type edges.

## Commands

| Command | Does |
|---|---|
| `isitright sql check` | Audit one query pair |
| `isitright sql suite` | Audit a JSONL suite, with per-case isolation and ranking |
| `isitright sql replay REPORT` | Rebuild the first counterexample and reproduce both outputs |
| `isitright sql export REPORT --output F.jsonl` | Append counterexamples as new eval cases |
| `isitright sql slice` | Cut a small database holding the rows the reference query used |

All options are in the [CLI reference](../reference/cli.md).

## Engines

`--dialect` is the SQL your queries are written in and `--engine` is where the perturbed worlds
run. For SQLite and PostgreSQL they are the same choice (`--engine` alone keeps its old meaning);
DuckDB runs translated PostgreSQL, BigQuery and Presto/Trino SQL.

| `--engine` | Takes | [Fidelity](../concepts/validity-and-fidelity.md#execution-fidelity) |
|---|---|---|
| `sqlite` (default) | `--database FILE` or `--schema DDL` | `NATIVE_ISOLATED` |
| `postgres` | `--schema DDL` | `NATIVE_ISOLATED`, on a disposable local server |
| `duckdb` | `--schema DDL` (PostgreSQL) | `EMULATED`; re-executed on PostgreSQL when it is installed |
| `duckdb` with `--dialect bigquery\|presto\|trino` | `--schema DDL` | `EMULATED`; confirmed with `--confirm` on `NATIVE_INLINE`, see [BigQuery and Presto/Trino](warehouses.md) |

See [Engines and large databases](engines.md).

## How comparison works

Results compare as **multisets** unless the reference query has a top-level `ORDER BY`
(`--ordering auto`, the default). Columns match by position by default (`--column-policy`).
Floats compare with `isclose` (relative 1e-9, absolute 1e-12). The effective policy is recorded in
every report, so a reviewer can see what "the same" meant.

Set `--ordering unordered` when the question does not care about order even though the reference
sorts, and `--ordering ordered` when it does even though the reference does not sort.

**Ties under `ORDER BY`.** With an ordered comparison, the reference's sort keys (a column, an
output alias, a column number, or an expression the query also returns) split its rows into groups
of equal keys. The candidate's rows must come in the same order across groups and may come in any
order within a group, so `ORDER BY amount_owed` against `ORDER BY amount_owed, province DESC` is
not a counterexample when two rows owe the same amount, and `ORDER BY score ASC` against
`ORDER BY score DESC` still is. Two cases are not decided by the reference, and a difference in
them is `INCONCLUSIVE` with the note "reference is underdetermined on this world", never a
counterexample:

- the reference's `LIMIT` or `OFFSET` cuts through a tie group (`ORDER BY score DESC LIMIT 1` when
  two rows share the top score), found by running the reference once more without the cut;
- the reference's sort keys are not among its result columns (`SELECT name ... ORDER BY score`),
  so the groups cannot be read.

A different row count is still a counterexample. A world in which the reference is
underdetermined is skipped by the search; a search with no other world to judge is `INCONCLUSIVE`.
A report written by 0.8 holds no sort keys and replays with the positional comparison it used.

**Queries that differ from themselves.** A query that calls a volatile function (`random`,
`randomblob`, `now`, `current_timestamp` and the other current-time functions, `uuid` and its
spellings, sequence functions; and in SQLite `'now'` or no time value in a date function) is
`UNSUPPORTED`, and the message names the function. On the original data the reference is also run a
second time; if the two results differ, the case is `INCONCLUSIVE` ("the reference returned
different results on two runs over the same data"). This check needs your data, so a schema-only
run skips it.

**Numbers.** `--numeric-policy strict` (the default) compares a number with a number of the same
kind: the integer `1` and the float `1.0` differ. `--numeric-policy by_value` compares integers,
decimals and floats as numbers, floats under the float tolerance. Booleans and text are never
numbers.

**Benchmark presets.** `--preset bird` and `--preset spider2` set the comparison to what the
evaluator of that benchmark does, as far as isitright can express it. They set the column,
ordering, numeric, float, NULL and vector options, so combining a preset with one of those options
is an error. See [Comparing the way a benchmark does](warehouses.md#comparing-the-way-a-benchmark-does)
for what each rule was derived from.

## What the search tries

Starting from your rows (or one generated row per table, for a schema-only run), the generic
families apply to depth two: boundary values around harvested literals, NULL copies, duplicates, a
parent without children, repeated children, nullable foreign keys, and edge values. Schema-only runs
have no original-data comparison; the report marks it skipped, not matched.

## Limits that matter when you start

- One read-only `SELECT` per query, including CTEs. DDL, DML, `PRAGMA`, `ATTACH` and multiple
  statements are rejected.
- A documented subset of SQL and schemas; unsupported input is rejected rather than weakened. See
  [Supported SQL](supported-sql.md).
- The whole database is the base world and is read into memory once. For a large database, use
  `sql slice`.
- The search is heuristic. [`NOT_FOUND_WITHIN_BUDGET`](../concepts/evidence.md#divergence_status) is not equivalence.

## Where to go next

- [Audit a suite](audit-a-suite.md): from an existing eval set to a ranked report.
- [Domain constraints](domain-constraints.md): move findings from `STRUCTURAL` to `DOMAIN_VALIDATED`.
- [SQL setup with an LLM](../onboarding/sql.md): prompt templates for the manual parts.
