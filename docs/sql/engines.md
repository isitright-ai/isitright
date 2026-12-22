# Engines and large databases

## Choosing an engine

Use the engine your queries target. Perturbed worlds run there, so the SQL semantics are the real
ones.

| Your queries target | Use | Input | Notes |
|---|---|---|---|
| SQLite | `--engine sqlite` | `--database FILE`, or `--schema DDL` | In-memory copies; your file is never opened for writing |
| PostgreSQL | `--engine postgres` | `--schema DDL` | Needs `isitright[postgres]`; a disposable local server is started and stopped for you. About 40 s per case when all 500 attempts are used |
| PostgreSQL, fast screening | `--engine duckdb` | `--schema DDL` (PostgreSQL) | Needs `isitright[duckdb]`. Emulation: see below |
| BigQuery, Presto, Trino | `--dialect bigquery\|presto\|trino` (runs on DuckDB) | `--schema DDL` | Emulation, confirmed on your engine with the state inlined: see [BigQuery and Presto/Trino](data-warehouses.md) |

SQLite takes either a database or DDL. PostgreSQL and DuckDB take DDL only: isitright does not
connect to your production PostgreSQL, and never modifies your data or systems.

```console
isitright sql check --engine postgres --schema examples/postgres/schema.sql \
  --reference examples/postgres/reference.sql --candidate examples/postgres/candidate.sql \
  --output-dir artifacts/postgres-example
```

### Getting DDL

Use your database's own schema dump, then check the result fits the
[supported subset](supported-sql.md): single-column primary keys, simple foreign keys, literal
defaults, and the listed types.

```console
pg_dump --schema-only --no-owner --no-privileges mydb > schema.sql
```

If the dump has features outside the subset (composite keys, `GENERATED ALWAYS` identity, views,
triggers), the run fails with an error that names the construct. You can edit a copy of the DDL down
to the tables the queries use. This changes the world the audit covers, so keep that copy with the
report.

## Schema-only runs

With DDL and no rows, isitright synthesizes a starting state: one generated row per table, with
references matched. It then applies the families to depth two. There is no original-data comparison;
the report marks that skipped, not matched. A SQLite file whose tables are all empty is treated the
same way. A database with any rows is perturbed from its own rows.

## Emulation and native verification

DuckDB is a candidate generator, not evidence. When the PostgreSQL extra is installed, every state
on which DuckDB reports a divergence is re-executed on a disposable PostgreSQL instance
(`--verify-native`, on by default; `--no-verify-native` turns it off):

| Native result | Status |
|---|---|
| The results differ there too | [`COUNTEREXAMPLE_FOUND`](../concepts/evidence.md#divergence_status), `found_on: EMULATED`, `verified_on: NATIVE_ISOLATED`. May fail CI under `--fail-on` |
| The results agree there | An **emulation artifact**: not a counterexample, counted under `search.rejected.emulation_artifact`, listed in `extensions.sql.emulation_artifacts` |
| PostgreSQL is unavailable or the rerun fails | Stays emulated and `NOT_VERIFIED`, with the reason. Never fails CI |

[Minimization](../concepts/minimization-and-replay.md) keeps the native disagreement, so a minimized world is verified too.

**What native verification confirms.** It confirms that the native engine disagrees on the world
shown **in the same way** the emulating engine did: the candidate errors, the row counts differ, or
the counts agree and the values differ. If the native engine disagrees in another way, the
verification is `DIFFERENT_CATEGORY`: the disagreement found is not confirmed, `verified_on` stays
empty and both observations are kept. The headline and the outputs of an emulated finding describe
what the emulating engine showed; `divergence.native_results` holds what the native engine returned.

**Integer division.** PostgreSQL divides two integers with truncation (`5 / 2` is 2); DuckDB gives
2.5. The translation rewrites every `/` whose operands are both integers, by declared column types
and literals, to a truncating division, guarded so a zero divisor is an error as in PostgreSQL. A
division whose types cannot be read is left as written and counted under
`extensions.sql.integer_division.uncertain`. `numeric / integer` is not translated (it is exact in
PostgreSQL), and floating-point division by zero is reported inconclusive.

DuckDB may reject or behave differently on some supported PostgreSQL features, such as identity
columns. Its findings remain labeled emulated.

### NaN and infinity

SQLite stores a NaN as NULL and returns infinities. A PostgreSQL server returns both, and they are results like any other. DuckDB, where it emulates PostgreSQL, BigQuery, Trino or PrestoDB, returns an infinity or a NaN for some things those databases reject (a division by zero, a numeric overflow, an oversized number). There a non-finite number, on its own or inside an array, struct or map, is a result only when nothing in the query could have made it: the query reads, picks and safely converts values. Otherwise the case is `INCONCLUSIVE` ("non-finite numeric result is unsupported"). That says isitright cannot tell what the database would return, not that the query fails there, and it also happens where the database would have returned the value (for example `v / 0.0` under Trino).

Safe conversions are those to a type without NaN or infinity, and those of a literal that is a number of ordinary size (magnitude at most 1e38) or one of these spellings. The same two tests apply to any string in the query, because DuckDB may convert it without a `CAST`: a string holding a larger number, or a spelling the emulated database does not read, refuses a non-finite result. A string that stays text changes nothing.

| Emulated | Spellings of NaN and infinity taken from a `CAST` | Basis (read 2026-12-14) |
| --- | --- | --- |
| BigQuery | `nan`, `inf`, `infinity`, with an optional sign, in any case | [conversion functions](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/conversion_functions): casts from `"[+,-]inf"`, `"[+,-]infinity"` and `"[+,-]nan"`; "Conversions are case-insensitive." |
| PostgreSQL | `nan`, `inf`, `-inf`, `infinity`, `-infinity`, in any case | [numeric types](https://www.postgresql.org/docs/current/datatype-numeric.html): "these strings are recognized in a case-insensitive manner"; "Values that are too large or too small will cause an error." |
| Trino, PrestoDB | `NaN`, `Infinity`, with an optional sign, exactly | both parse with Java (`NumberParser.parseDouble` in `trinodb/trino`, `VarcharOperators.castToDouble` in `prestodb/presto`); [`Double.valueOf`](https://docs.oracle.com/en/java/javase/17/docs/api/java.base/java/lang/Double.html) lists `NaN` and `Infinity` |

Java turns an oversized numeric string into an infinity, so Trino and PrestoDB may return one for `CAST('1e400' AS DOUBLE)`; isitright declines it all the same.

### Known limitation: `mod` by zero under Trino and PrestoDB

With integer operands, the DuckDB emulation (1.5.6) returns NULL for `mod(n, 0)`, where Trino and PrestoDB are expected to raise an error. A finding that rests on it is emulated evidence: check `verification.status`, and confirm it on your engine before relying on it.

## How SQLite and PostgreSQL handle query errors

If the reference succeeds but the candidate fails because of a value in a row, isitright reports a candidate error. If the reference fails on that value, the audit skips that input.

SQLite recognizes integer overflow, malformed JSON and a BLOB in a JSON result. Division by zero returns `NULL`. Other query errors skip the input.

PostgreSQL recognizes SQLSTATE classes 22 (data exceptions) and 21 (cardinality violations). By default, PostgreSQL has 30 seconds to run each query. To allow a minute per query, add `--timeout 60` to `isitright sql check` or `isitright sql suite`. If either query times out, isitright skips that input. Other query failures, including other cancellations with code 57014, stop the audit as inconclusive. DuckDB’s PostgreSQL emulation recognizes conversion, range and invalid input errors. A difference found locally can be checked again on PostgreSQL.

## Large databases

The whole database is the base world, read into memory once, so a database with many rows makes each
case slow. Cut a small database from it:

```console
isitright sql slice --database big.sqlite --reference ref.sql --output slice.sqlite
isitright sql check --database slice.sqlite --reference ref.sql --candidate cand.sql
```

```text
Wrote slice.sqlite: 3 rows, 3 joined tuples.
```

The slice holds the rows the reference query used: up to `--cap` joined tuples (default 25), closed
under foreign keys, plus `--pad` rows (default 5) of each table that only a subquery names.

!!! warning "The audit then covers worlds near the slice"
    [Mutations](../concepts/worlds-and-mutations.md#mutations) apply to the slice, not to the original database. Keep the slice with the report and say
    so when you share a finding. A slice is for a query-by-query audit, so cut one per reference query
    in a suite (a loop over your cases).

## Known SQLite limitation

A database whose foreign keys reference columns that are not the parent's primary key or unique
(SQLite reports `foreign key mismatch`) cannot be opened, because SQLite cannot enforce them.
