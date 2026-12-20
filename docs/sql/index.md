# SQL pack

The SQL pack audits evals for text-to-SQL agents, such as an analytics assistant that answers questions using data from your database.

Your **reference query** calculates the expected answer. If your eval compares query results, the agent passes when its answer matches yours.

That match can be an accident of the test data. isitright looks for a small change to the data that makes the two queries disagree. You can then inspect the rows that exposed the difference.

Suppose you work for a midsize equipment manufacturer. Your billing team asks, “What’s the total outstanding balance across all regions?”

Each row in `invoices` shows the invoice total and how much the customer has paid so far. Your query adds up the unpaid balances. The agent adds up the invoice totals, then subtracts all payments.

```sql
-- Reference query
SELECT SUM(invoice_total - amount_paid) FROM invoices;

-- Agent’s query
SELECT SUM(invoice_total) - SUM(amount_paid) FROM invoices;
```

Both queries return **130** on your test data. Would they still agree if a payment amount were missing (`NULL`)?

## Quick start

This runs the same example as the [SQLite walkthrough](../get-started/sql.md), which takes you through it step by step. [Install isitright from the repository](../get-started/index.md#the-examples-live-in-the-repository), then run these commands from the repository’s root directory. Create the database only if you don’t already have `example.sqlite` with the `invoices` table from the walkthrough.

```console
python examples/sqlite/create_database.py example.sqlite
```

Now ask isitright to look for data that makes the two queries disagree.

```console
isitright sql check --database example.sqlite \
  --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql \
  --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/balances
```

Open `artifacts/balances/case_report.md`. Under **Observed difference**, the reference gives **70** and the agent’s query, called the **candidate**, gives **170**. You can explain the entire difference with the two rows in `artifacts/balances/counterexample.sql`.

| Invoice total | Amount paid | What happens to this row? |
|---:|---:|---|
| 80 | 10 | Both queries count a balance of 70. |
| 100 | `NULL` | Only the candidate includes the invoice for 100. |

The reference calculates `100 - NULL`, which gives `NULL`. SQL’s `SUM` skips it. The candidate counts the 100 when it adds up the invoice totals, even though there’s no corresponding payment amount to subtract.

**Should a missing amount count as zero?** If the team wants balances only for records with both amounts known, the candidate overstates the total. If your billing system uses `NULL` (a blank payment amount) to mean the customer paid nothing, check the reference instead.

This small database is a **counterexample**. It shows where the queries disagree.

Check **Validity** in the case report. `STRUCTURAL` means the rows satisfy the database schema. Here you’ll also see `DOMAIN_VALIDATED` because the rules you supplied cover the change and the rows pass them. A result with only `STRUCTURAL` leaves you to check whether the change makes sense for your business.

The [walkthrough](../get-started/sql.md#step-4-replay-and-export) shows how to reproduce the finding and save it for review.

## What you provide

For one question, replace the database and the two SQL files in the command above. Point `--constraints` at your own rules file or omit the option. The example rules apply only to `invoices`.

For several questions about the same database, [prepare a suite](audit-a-suite.md). Each case in the suite pairs a reference query with the query your agent generated.

| Input | What to use |
|---|---|
| Starting data | A SQLite file, or a file of `CREATE TABLE` statements if you want isitright to generate rows. |
| Reference query | The read-only query your eval uses to work out the expected answer on each version of the data. |
| Candidate query | The read-only query your agent produced for the same question. |
| Optional rules | A [domain constraints file](domain-constraints.md) describing which values or combinations make sense for your task. Omit `--constraints` if you only want to check the database structure. |

For example, if a missing payment amount is impossible in your billing system, rule it out in the constraints file. Otherwise a perfectly legal database row could give you a finding you would never see in practice.

## How isitright finds a counterexample

First, isitright looks for changes to the data that could expose a mistake. It runs both queries on each changed database, then checks whether the results count as the same answer. In the billing example, the search found a missing payment amount. Comparing the totals revealed a difference of 100.

### What the search tries

If a query asks for balances above 100, isitright tries a balance of exactly 100. That’s where `>` and `>=` disagree. The threshold of 100 is a [hint](../concepts/hints.md) that tells isitright which values to try.

isitright automatically extracts hints from both SQL queries and, if you include a `question` in a suite case, also looks for numbers, quoted text and dates such as `2026-01-01` in that question.

| Clue in a query | What isitright tries |
|---|---|
| A number, date or timestamp | The boundary itself and values on either side. |
| `ORDER BY`, including inside a window function | Two rows with the same sort key. |
| `LIMIT` or `HAVING COUNT` | The requested number of rows and one more, within a group for `HAVING`. |
| A join | A parent without children, repeated children or a missing foreign key where allowed. |

Each change is called a [mutation](../glossary.md#mutation){.ir-term}. Related changes form a **family**. For example, the headline `queries diverge after a missing mutation` means the queries disagreed after isitright replaced a value with `NULL`. The search can also duplicate rows and combine two changes.

Use `--max-attempts` to limit how many changes isitright tries. To repeat the same random choices, keep the inputs, settings, software versions and `--seed` value the same. Try a different seed to explore other possibilities.

In the billing example, look at the **Search coverage by family** section in `case_report.md`. The `missing` family found the disagreement, so the search stopped. Fix the first difference and rerun to look for another.

A result of `NOT_FOUND_WITHIN_BUDGET` means the queries agreed on the inputs the search tried. Other inputs could still reveal a difference.

??? note "Why a family didn’t run"

    Read the columns in **Search coverage by family** from left to right. Each version of the database is called a **world**.

    | Column | What it counts |
    |---|---|
    | Worlds made | Versions the family generated. |
    | Visited | Versions the search reached before it stopped. |
    | Admitted | Versions that passed the checks for inclusion in the audit. |
    | Executed | Versions on which isitright ran the queries. |

    In the billing example the `missing` row reads **6, 1, 1, 1**. The first version the search tried exposed a difference, so it didn’t need the other five.

    If none were admitted, read **Not run because**. The JSON report stores the counts and errors in `search.family_coverage` and the reasons in `search.families_skipped`.

    | Reason | What to check |
    |---|---|
    | `no hint` | Did the queries supply a clue, such as an ordering column for a tie? |
    | `not applicable` | Was there anything to change? The schema or your rules may also have ruled out every attempt. |
    | `not reached` | Did the search find a difference earlier or run out of budget? If your original data already makes the queries disagree, the search stops before trying any change. |
    | `error` | Check the report for the family that failed. |

??? note "Boundaries, dates and count thresholds"

    For a declared `NUMERIC(12,7)` column, the step is `0.0000001`. Without a declared scale, the search can go one digit finer than the literal. It retains distinct numeric literals up to 38 digits even if converting them to floats would lose the difference. It also keeps `1` and `1.0` bound to their respective columns.

    The search recognizes date and timestamp strings, typed literals such as `DATE '2026-01-01'` and casts such as `'2026-01-01'::date`. At the first or last possible date, it uses the neighbor that exists.

    A `HAVING COUNT` threshold applies to its own query’s `GROUP BY`, even in a nested query. Its hint is `threshold:<table>:having=<n>:by=<columns>`. If reaching the count would require adding more than 500 items to one database version, including rows copied along with related rows, the search skips it. See `search.notes` for the total. Increasing the search budget won’t change that limit.

<span id="how-comparison-works"></span>

### When two results count as the same answer

The comparison rules determine which differences get reported. Imagine asking for a list of customers with overdue payments. Would the same names in a different order count as a correct answer? What if a customer appears twice?

By default, **duplicates count**. Row order matters when the reference query has a top-level `ORDER BY`. Columns match by position, so the first column of one result is compared with the first column of the other.

| If the question asks for… | What to check |
|---|---|
| All customers with an overdue payment | If the reference sorts just for display, use `--ordering unordered` to accept any row order. |
| Customers ranked by balance | Include `ORDER BY` in the reference. With `--ordering auto`, isitright checks the order. Use `--ordering ordered` to require order explicitly. |
| The single customer who owes the most | Decide what to do if two customers tie. If the question requires one specific customer, give the reference a second sort key that settles the tie. |

#### When two rows tie

Suppose two customers owe 100 each. If the reference sorts only by balance, either customer can come first. A candidate that breaks the tie by name can still pass. But if the reference adds `LIMIT 1`, either customer could be the only one returned.

In that case, a different name alone can’t tell you whether the agent made a mistake. Look for `reference is underdetermined on this world` in the report. A [world](../glossary.md#world){.ir-term} here is one version of the database. The search can try another version. If it can’t judge any of them, you’ll see `INCONCLUSIVE`.

#### When numbers look the same

If one query returns the integer `1` and the other returns the floating-point value `1.0`, the default `--numeric-policy strict` treats them as different. Choose `--numeric-policy by_value` if your eval accepts either representation. Two floating-point results normally use a relative tolerance of `1e-9` and an absolute tolerance of `1e-12`.

Every SQL case report records the comparison policy used for that run. For a single pair, open `case_report.json` and look at `cases[0].comparison_policy`. For example, `effective_ordering` tells you whether the comparison took row order into account.

See [SQL result comparison](../reference/sql-comparison.md) for the full rules on ties, text ordering, numeric precision and benchmark settings.

<span id="engines"></span>

## Choose where the queries run

Suppose your queries usually run on BigQuery, but you want to audit them locally. Use `--dialect bigquery --engine duckdb`.

- **`--dialect bigquery`** tells isitright to interpret the queries using BigQuery’s SQL syntax and functions.
- **`--engine duckdb`** tells isitright to run the translated queries on your computer using DuckDB.

Running translated SQL this way is called **emulation**. If the queries disagree, you can run them on BigQuery to check whether the difference holds there too. That second check is called **confirmation**.

Install the [`duckdb` extra](../get-started/index.md#install-from-pypi) to run queries on DuckDB. For a local PostgreSQL server, install the `postgres` extra.

| Your SQL | Where to run it |
|---|---|
| SQLite | Use the default engine with `--database` or `--schema`. |
| PostgreSQL | Use `--engine postgres` with a schema for a temporary server. With `--engine duckdb`, isitright can recheck a finding on PostgreSQL if you also installed the `postgres` extra. |
| BigQuery, Presto or Trino | Use `--engine duckdb` with the corresponding dialect and schema. See [how to confirm a finding](data-warehouses.md#confirming-a-finding) on your own service. |

Check [execution fidelity](../glossary.md#fidelity){.ir-term} in the report to see whether the query ran on an isolated instance of the intended engine (`NATIVE_ISOLATED`), on a substitute (`EMULATED`) or directly on your service (`NATIVE_INLINE`).

<span id="limits-that-matter-when-you-start"></span>

## Which queries and databases can I audit?

- Use one read-only `SELECT` per query. You can use common table expressions (`WITH`). Check [supported SQL](supported-sql.md) before using engine-specific syntax. Multiple statements, writes, schema changes, `PRAGMA` and `ATTACH` are rejected.
- With only a schema, isitright starts by generating a row per table. It marks the comparison on original data as skipped.
- isitright loads the entire SQLite database into memory. If it’s too large, [create a slice](engines.md#large-databases) for each reference query and audit each pair separately on its own slice.

??? note "What if the same query gives different answers?"

    Known sources of changing results such as `random()`, current time, UUID generators and sequences are `UNSUPPORTED`. SQLite date functions with no time argument, `'now'` or a time built entirely from constants are also rejected. The detector recognizes known function names. Passing this check doesn’t guarantee repeatable results. For example, `date(col)` can read the current date if a row contains `'now'` in `col`.

    With original rows available, isitright runs the reference twice. It compares whole rows, counting duplicates and ignoring row order, with the audit’s numeric policy. This check ignores benchmark shortcuts such as treating nulls as zero or comparing selected columns. If the second run fails or returns different results, the case is `INCONCLUSIVE`.

## Commands

| To… | Use |
|---|---|
| Compare a single pair | `isitright sql check` |
| Rank findings across questions | `isitright sql suite` |
| Reproduce the first finding | `isitright sql replay` |
| Save findings for an eval set | `isitright sql export` |
| Extract rows used by a reference query | `isitright sql slice` |

## Where to go next

[Audit your own suite](audit-a-suite.md) to find out which passing cases deserve a closer look. If you need help preparing the files, try the [SQL setup prompts](../onboarding/sql.md). The [CLI reference](../reference/cli.md) lists the full command options.
