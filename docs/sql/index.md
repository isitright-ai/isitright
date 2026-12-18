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
and tries each literal, its neighbors and its type edges. It also reads the columns a query orders by
(`ORDER BY`, window orderings included), the row counts in `LIMIT` and `HAVING COUNT`,
and date and timestamp literals, written as strings, `DATE '...'`, `TIMESTAMP '...'`, casts or
`'...'::date` (new in 0.9). A number's neighbors are one unit of the column's declared scale
(`NUMERIC(12,7)` steps by 0.0000001), or one digit finer than the literal, so a boundary at
`0.000123` or at `1e17` is crossed; a declared `NUMERIC(p, s)` keeps every digit (a
neighbor of `1000000000000` in `NUMERIC(20,7)` is `1000000000000.0000001`). A date at the
end of the range (`9999-12-31`, `0001-01-01`) keeps the neighbor that exists. A `HAVING
COUNT` threshold grows one group, keeping the `GROUP BY` columns of its own query level (its
hint is named `threshold:<table>:having=<n>:by=<columns>`). A count that would add more than
500 entities to one world, rows that exist only because of a copied row included (`LIMIT
1000000`), is not built; `search.notes` names it with the exact total. The generation-limit
check examines each required source cluster at most once per threshold, so even a count of a
trillion can be refused without iterating over the requested rows. Two number literals stay two even when
they are one float (`1000000000000.0000003` and `1000000000000.0000008`), up to `NUMERIC(38,
s)`, and `1` and `1.0` are two literals, each bound to its own column. A `HAVING COUNT` inside
the `HAVING` of an outer query is the inner query's threshold, with the inner `GROUP BY`.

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

**Ties under `ORDER BY`.** With an ordered comparison, the reference's sort keys split its rows
into groups of equal keys. The groups are read from the reference as the engine returned it, so
A NaN or an infinity that both queries return in the same place is no disagreement (results are
compared, not the SQL expression `NaN = NaN`).

`--null-as-zero`, `--nan-as-zero` or `--numeric-policy by_value` change how the output is compared, never which
sort keys tie (NULL and 0 are different keys). A key is resolved to a result column only when it is certainly that
column: a column number, an unambiguous output alias, or an expression that is, structurally, one
of the returned expressions (a string literal or a quoted identifier keeps its case; a qualified
and an unqualified column are one only when the query reads a single table). Otherwise it is
unresolved. A qualified column (`t.x`) is a source column and is never read as an output alias `x`.
Keys tie when they are exactly equal (numbers by exact value, never within a tolerance; text by
its exact characters). That is each engine's documented default (below), assumed only where
isitright controls or can read the engine's collation.

A modified star (`SELECT * EXCEPT (a)`, `* REPLACE (0 AS a)`, `* EXCLUDE`, `* RENAME`) leaves every
sort key unresolved: a returned name no longer says which source column it is. Identifier names
of an unqualified `SELECT *` key are matched to the result's columns with the dialect's rule:
ASCII-only case folding for SQLite and BigQuery (a non-ASCII name matches only its exact
spelling), exact for PostgreSQL, Trino and PrestoDB.

**Where the default collation is established.**

| Engine | What the vendor documents (fetched 2026-12-12) | What isitright does |
| --- | --- | --- |
| SQLite | "If no collating function is explicitly defined, then the collating function defaults to BINARY." and, for NOCASE, "only ASCII characters are case folded" ([datatype3](https://www.sqlite.org/datatype3.html)). A COLLATE inside a subquery or on an alias carrying into an outer ORDER BY is not described there | A collation declared in a table or named anywhere in the query makes the collation unknown |
| PostgreSQL | "A deterministic collation ... considers strings to be equal only if they consist of the same byte sequence"; a nondeterministic one is created explicitly with `deterministic = false`; "All standard and predefined collations are deterministic" ([collation](https://www.postgresql.org/docs/current/collation.html)) | The disposable server's database collation is deterministic; a declared `COLLATE` makes it unknown |
| DuckDB | "By default, the `BINARY` collation is used", and `default_collation` "can be used to specify the global default collator" ([collations](https://duckdb.org/docs/2.0/sql/expressions/collations.html)) | Every connection isitright opens runs `RESET default_collation` and checks the setting before a query |
| BigQuery | "By default, GoogleSQL sorts strings case-sensitively"; a column inherits its table's default collation and a table the dataset's ([collation concepts](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/collation-concepts)) | A confirmation on your BigQuery is compared as if its collation were unknown: the dataset and table defaults are not visible |
| Trino, PrestoDB | The type pages read do not describe collations or the ordering of strings ([Trino types](https://trino.io/docs/current/language/types.html), PrestoDB `types.rst`) | A confirmation on your engine is compared as if its collation were unknown |

Any confirmation on an engine isitright does not control (BigQuery, Trino, PrestoDB, a
`--connection` function) is compared under an unknown collation, whatever the emulating engine
assumed: a text order difference it shows is not a verified counterexample.

Identifier rules read: BigQuery column names are not case-sensitive (non-ASCII not stated) and
Trino "identifiers are not treated as case sensitive" ([lexical](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/lexical),
[Trino reserved words](https://trino.io/docs/current/language/reserved.html)); PostgreSQL folds
unquoted names to lower case and keeps the case of quoted ones ([lexical structure](https://www.postgresql.org/docs/current/sql-syntax-lexical.html));
DuckDB compares identifiers case-insensitively "using an ASCII-based comparison"
([identifiers](https://duckdb.org/docs/2.0/sql/dialect/keywords_and_identifiers.html)). The
SQLite pages read do not state the rule for identifiers; SQLite 3.49.1 was observed to accept
the columns `"A"` and `"a"` as one name and `"Ä"` and `"ä"` as two.

**Collations.** When the reference names a collation anywhere (`ORDER BY name COLLATE NOCASE`, or
`SELECT name COLLATE NOCASE AS k ... ORDER BY k`) or a table is declared with one, the text sort
keys are ordered and tied under rules isitright does not know, and it does not guess them: when a
sort key of the result is text, rows that differ in order only are `INCONCLUSIVE`; rows that
differ as a multiset are still a difference (unless a `LIMIT` kept them by that order, which is
`INCONCLUSIVE`); the boundary of a `LIMIT` cannot be read; ordered column vectors are undecided.
Numeric sort keys are not affected. No collation is emulated, including the exact ones
(`BINARY`).

The candidate's rows must come in the same order across groups and may come in any
order within a group, so `ORDER BY amount_owed` against `ORDER BY amount_owed, province DESC` is
not a counterexample when two rows owe the same amount, and `ORDER BY score ASC` against
`ORDER BY score DESC` still is. Two cases are not decided by the reference, and a difference in
them is `INCONCLUSIVE` with the note "reference is underdetermined on this world", never a
counterexample:

- the reference's `LIMIT` or `OFFSET` cuts through a tie group (`ORDER BY score DESC LIMIT 1` when
  two rows share the top score), found by running the reference once more without the cut, on
  the engine whose results are being compared (the emulating engine for the search, and the
  native engine when a finding is confirmed there, which can disagree about what ties); a
  boundary that cannot be read counts as a cut tie, never as clean;
- the reference's sort keys are not among its result columns (`SELECT name ... ORDER BY score`),
  so the groups cannot be read;
- the reference has a `LIMIT` or `OFFSET` and no `ORDER BY` and leaves rows out
  (`SELECT id FROM customers LIMIT 1` on a world of several customers): which rows come back is
  the engine's choice, so another choice is not a disagreement.

A different row count (or output width) is still a counterexample, and so is a difference in a group
the cut does not touch. This holds for every comparison mode: `--ordering unordered`, `ordered`,
column vectors and the benchmark presets all ask whether the cut leaves the rows open, because
ignoring the order of the rows is not ignoring which rows come back. With set semantics (the
`bird` preset) the number of distinct rows is not decided while the cut leaves the rows open
either. A world in which the reference is
underdetermined is skipped by the search; a search with no other world to judge is `INCONCLUSIVE`.
A report written by 0.8 holds no sort keys and replays with the positional comparison it used.
`isitright sql replay` reads the boundary again on the recorded engine; if the cut falls in a tie
or cannot be read, the replay is inconclusive, not a counterexample. With `--column-vectors` or
`--column-policy contained` and an ordered comparison, a positional difference that ties or
unresolved sort keys could explain is also `INCONCLUSIVE`.

**Queries that differ from themselves.** A query that calls a volatile function (`random`,
`randomblob`, `now`, `current_timestamp` and the other current-time functions, `uuid` and its
spellings, sequence functions; and in SQLite `'now'` or no time value in a date function) is
`UNSUPPORTED`, and the message names the function. On the original data the reference is also run a
second time and compared with the first as whole rows in their positions, as a multiset
(duplicates count, order does not), with the audit's numeric policy; no benchmark option (column
vectors, set semantics, NULL as 0, a column projection) applies to it. If the two results differ,
or the second run fails, the case is `INCONCLUSIVE`. This check needs your data, so a schema-only
run skips it. The list of volatile functions is a detector of known names, not a guarantee that
accepted SQL is deterministic. In SQLite a date or time call is refused when its time value is
`'now'`, missing, or built from constants alone (`datetime('n' || 'ow')`); one that reads a column
is accepted, and a generated world can put the text `'now'` in that column, so `date(col)` would
then read the current date: the detector does not look at the data.

**Numbers.** `--numeric-policy strict` (the default) compares a number with a number of the same
kind: the integer `1` and the float `1.0` differ. `--numeric-policy by_value` compares integers,
decimals and floats by value: integers and decimals exactly (`9007199254740992` differs from
`9007199254740993`, `1.000000000000000001` from `1.0`), a float exactly under `--float-mode exact`
(the float's exact value, so `0.1` is not the decimal `0.1`), and under the float tolerance
otherwise, between floats. A column that holds both floats and exact numbers is compared exactly
first (the float as the exact value of its bits); if that differs and a float comparison under the
tolerance would match, the result is `INCONCLUSIVE` ("mixed exact and floating-point numbers"),
never a match through lost precision. The benchmark-style vector comparison
(`--column-vectors`, `--column-policy contained`) has its own numeric rule: it reads numbers (and
text that reads as one) as floats under the absolute tolerance. Booleans and text are never numbers.

**Benchmark-inspired presets.** `--preset bird` and `--preset spider2` set the comparison in the
manner of that benchmark's evaluator. A preset adopts that evaluator's idea of equivalence, which
can itself be wrong; without one, the rules on this page apply. Spider's preset sorts unordered
column vectors by the text of each value, applies a relative tolerance to them, and counts NaN as 0
and booleans as numbers; BIRD's matches two empty results of different widths. The presets are not
shown to conform: on 37 synthetic cases run against the pinned evaluators they agree on 35, and
the other two differences are kept; that says nothing about other inputs. A
preset sets the column, ordering, numeric, float, NULL and vector options, so combining it with one
of those options is an error. Set semantics (`rows_as_set`, used by
`bird`) needs an unordered comparison of whole rows: it is refused with ordering, contained
columns, column vectors or a column projection. See [Comparing the way a benchmark does](warehouses.md#comparing-the-way-a-benchmark-does)
for what each rule was derived from.

## What the search tries

Starting from your rows (or one generated row per table, for a schema-only run), the generic
families apply to depth two: boundary values around harvested literals and dates, NULL copies,
duplicates, ties on an ordering column, a table at a `LIMIT` or `HAVING COUNT` row count and one
more, a parent without children, repeated children, nullable foreign keys, and edge values.
Schema-only runs have no original-data comparison; the report marks it skipped, not matched.

The report's `search.family_coverage` counts, for each family, the worlds it made, those the search
visited, those admitted and those executed, and how often the family raised. A family with no
admitted world is listed in `search.families_skipped` with one reason: `no hint` (the queries gave
nothing it reads, such as `tie` without an `ORDER BY`), `not applicable` (there was nothing for it
to act on, such as `dangling` without a foreign key, or every world it made was refused), `not
reached` (the search stopped first: the budget, also while the family was building its worlds,
or the first counterexample, possibly on the starting world before any family was asked) or
`error`. The
families that act on a live agent's service (`prior_operation`, `service_parameter`,
`response_edit`, `timing`) do not run on SQL and are not listed. The Markdown report has the same
table under "Search coverage by family". The search stops at the first counterexample: a second
disagreement of the same pair is only found after fixing the first.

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
