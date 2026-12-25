# Engines and large databases

Choose where isitright should run the queries. If you give isitright a populated SQLite file, it runs both queries on a copy of your data, then changes the copy to look for a disagreement. If you have only table definitions, isitright can generate rows for you. For PostgreSQL, you can also search locally with DuckDB and check a finding on PostgreSQL.

## Choosing an engine

Replace `<file>` with the path to your SQLite database, for example `invoices.sqlite`. For `--schema`, supply a file containing the SQL that creates your tables.

| Your SQL | What to pass to `isitright sql check` | What runs |
|---|---|---|
| SQLite | `--database <file>` or `--schema schema.sql` | SQLite in memory. The original file stays read-only. |
| PostgreSQL | `--engine postgres --schema schema.sql` | A temporary local PostgreSQL server that isitright starts and stops |
| PostgreSQL, for a faster first pass | `--engine duckdb --schema schema.sql` | DuckDB interprets the PostgreSQL queries. [Check the result](#emulation-and-native-verification) before relying on it. |
| BigQuery, Presto or Trino | `--schema schema.sql` with `--dialect bigquery`, `--dialect presto` or `--dialect trino` | DuckDB searches locally. You can [confirm the result on your data warehouse](confirm.md). |

SQLite comes with the base install. Install `isitright[postgres]` for local PostgreSQL or `isitright[duckdb]` for DuckDB. To try both together, run

```console
python -m pip install "isitright[duckdb,postgres]"
```

For example, suppose you want items worth **more than 100**. Your reference uses `amount > 100`. The agent uses `amount >= 100`. From the repository root, run the PostgreSQL example with DuckDB to see which row exposes the difference.

```console
isitright sql check --engine duckdb --schema examples/postgres/schema.sql \
  --reference examples/postgres/reference.sql --candidate examples/postgres/candidate.sql \
  --output-dir artifacts/duckdb-example
```

In this run, isitright tried an item worth exactly 100. The reference left it out. The agent returned its ID.

```text
Reference returned: []
Candidate returned: [[2]]
```

To search directly on PostgreSQL, use the same files with a different engine.

```console
isitright sql check --engine postgres --schema examples/postgres/schema.sql \
  --reference examples/postgres/reference.sql --candidate examples/postgres/candidate.sql \
  --output-dir artifacts/postgres-example
```

A full 500 attempts on PostgreSQL can take about 40 seconds on a typical laptop. A case that exposes a difference early can finish sooner.

<span id="getting-ddl"></span>

### Export your PostgreSQL table definitions

SQL’s data definition language (DDL) describes tables, types and keys. To export those definitions without the rows, replace `mydb` with your database name.

```console
pg_dump --schema-only --no-owner --no-privileges mydb > schema.sql
```

The dump can include objects outside the [supported subset](supported-sql.md#schemas). If the error names a view, trigger or composite key, [review a trimmed copy](../onboarding/sql.md#step-3-fit-a-schema-to-the-supported-subset) before using it. The audit uses that copy to create tables locally.

## Schema-only runs

With just table definitions, isitright starts with one generated row per table and matches foreign keys. It tries individual changes and combinations of two. The report marks the original-data comparison as skipped because there were no original answers to compare.

A SQLite file with all tables empty works the same way. If any table contains rows, the search starts with your data.

## Emulation and native verification

DuckDB can run a translation of your PostgreSQL queries. The translation can change what a query returns. If you installed both `isitright[duckdb]` and `isitright[postgres]`, isitright reruns a disagreement on a temporary PostgreSQL server by default. Use `--no-verify-native` to skip that step.

In `case_report.json`, look under `cases[0].execution_fidelity` for the first case. [Execution fidelity](../glossary.md#fidelity){.ir-term} tells you where the queries ran. If DuckDB found the difference, `found_on` stays `EMULATED`. Read `verification.status` to see what happened on PostgreSQL.

| `verification.status` | What happened | What to check |
|---|---|---|
| `VERIFIED` | PostgreSQL reproduced the same kind of disagreement. | Look for `verified_on: NATIVE_ISOLATED`. This finding can trigger `--fail-on`. |
| `EMULATION_ARTIFACT` | The queries agreed on PostgreSQL. | Inspect the excluded example in `extensions.sql.emulation_artifacts`. The count appears in `search.rejected.emulation_artifact`. |
| `DIFFERENT_CATEGORY` | PostgreSQL found a different kind of disagreement. | Compare both results. The original finding remains unconfirmed and `verified_on` stays empty. |
| `NOT_VERIFIED` | PostgreSQL was unavailable or the check failed. | Read the reason and rerun the check. An unverified finding won’t trigger a counterexample failure in CI. |

For the item example, look for a difference in row counts on both engines. [Data warehouse confirmation](confirm.md#read-the-result) uses the same four statuses. A verified result there shows `NATIVE_INLINE` because the queries run on your service.

For example, a query error on PostgreSQL doesn’t confirm a row-count difference on DuckDB. The three categories are a candidate error, different row counts and different values with equal counts. The headline describes DuckDB’s result. Look in `divergence.native_results` for PostgreSQL’s answers. [Minimization](../concepts/minimization-and-replay.md) preserves a confirmed disagreement as the example gets smaller.

??? note "Why integer division can change the answer"

    PostgreSQL evaluates `5 / 2` as 2. Run the same expression directly in DuckDB and you get 2.5. When the declared types or literals show that both operands are integers, isitright translates the division to drop the fraction and raise an error for a zero divisor.

    If it can’t identify the types, it keeps the expression and records it under `extensions.sql.integer_division.uncertain`. It leaves `numeric / integer` unchanged. Floating-point division by zero gives an inconclusive result. DuckDB can also reject PostgreSQL features such as identity columns.

### NaN and infinity

SQLite stores NaN as `NULL` and returns infinities. PostgreSQL can return both NaN and infinity. During emulation, DuckDB can produce these values where the target engine would raise an error.

If you see `non-finite numeric result is unsupported`, the audit couldn’t establish whether the target would return that value. Check the original query on the target engine. This can happen even when the target would accept the expression, for example `v / 0.0` on Trino.

??? note "When can isitright compare a non-finite value?"

    A query can read or select an existing value, including one inside an array, struct or map. If an operation could have produced NaN or infinity, the result is `INCONCLUSIVE`.

    Conversions to types that can’t hold these values are safe here. For a numeric literal, the magnitude must be at most `1e38`, or the spelling must appear below. DuckDB can convert strings implicitly, so the same checks apply without an explicit cast. A string that stays text has no effect.

    | Emulated | Spellings of NaN and infinity taken from a `CAST` | Basis (read 2026-12-14) |
    | --- | --- | --- |
    | BigQuery | `nan`, `inf`, `infinity`, with an optional sign, in any case | [conversion functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/conversion_functions): casts from `"[+,-]inf"`, `"[+,-]infinity"` and `"[+,-]nan"`; "Conversions are case-insensitive." |
    | PostgreSQL | `nan`, `inf`, `-inf`, `infinity`, `-infinity`, in any case | [numeric types](https://www.postgresql.org/docs/current/datatype-numeric.html): "these strings are recognized in a case-insensitive manner" and "Values that are too large or too small will cause an error." |
    | Trino, PrestoDB | `NaN`, `Infinity`, with an optional sign, exactly | both parse with Java (`NumberParser.parseDouble` in `trinodb/trino`, `VarcharOperators.castToDouble` in `prestodb/presto`). [`Double.valueOf`](https://docs.oracle.com/en/java/javase/17/docs/api/java.base/java/lang/Double.html) lists `NaN` and `Infinity` |

    For example, Java converts `'1e400'` to infinity. Trino and PrestoDB may therefore return infinity for `CAST('1e400' AS DOUBLE)`. The audit still treats this as inconclusive.

### Known limitation: `mod` by zero under Trino and PrestoDB

DuckDB 1.5.6 returns `NULL` for integer `mod(n, 0)`. Trino and PrestoDB are expected to raise an error. Check `verification.status` and [confirm the finding](confirm.md) on your engine.

## How SQLite and PostgreSQL handle query errors

If the reference succeeds but the candidate fails because of a value in a row, isitright reports a candidate error. If the reference fails on that value, the audit skips that input.

SQLite recognizes integer overflow, malformed JSON and a BLOB in a JSON result. Division by zero returns `NULL`. Other query errors skip the input.

PostgreSQL recognizes SQLSTATE classes 22 (data exceptions) and 21 (cardinality violations). By default, PostgreSQL has 30 seconds to run each query. To allow a minute per query, add `--timeout 60` to `isitright sql check` or `isitright sql suite`. If either query times out, isitright skips that input. Other query failures, including other cancellations with code 57014, stop the audit as inconclusive. DuckDB’s PostgreSQL emulation recognizes conversion, range and invalid input errors. A difference found locally can be checked again on PostgreSQL.

## Large databases

isitright loads the whole SQLite database into memory. For a large file, use `sql slice` to extract rows for one reference query. For example, try this on the small [invoices database](../get-started/sql.md) before using your own file.

```console
python examples/sqlite/create_database.py invoices.sqlite
isitright sql slice --database invoices.sqlite --reference examples/sqlite/reference.sql --output slice.sqlite
```

```text
Wrote slice.sqlite: 3 rows, 3 joined tuples.
```

Here the reference sums balances across all three invoices, so all three remain. For a join, `--cap` limits the combinations of rows selected from the join (25 by default). isitright also includes rows needed by foreign keys and up to `--pad` rows per table used only in a subquery (5 by default).

```console
isitright sql check --database slice.sqlite --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql --output-dir artifacts/slice
```

Check that the queries still agree on the slice before interpreting any changes. Keep the slice with the report. For a [suite](audit-a-suite.md), make a separate slice for each reference query and run each pair against its own file.

<span id="known-sqlite-limitation"></span>

## Fix a SQLite foreign key mismatch

If SQLite reports `foreign key mismatch`, check whether the referenced columns form a primary key or have a matching unique constraint. SQLite must be able to enforce the reference before isitright can audit the file.
