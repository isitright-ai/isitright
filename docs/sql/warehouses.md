# BigQuery and Presto/Trino

The SQL pack audits queries written for BigQuery and for Presto or Trino (including Presto over
Hive tables). You give it the table definitions, not the data. The search runs on DuckDB; a finding
can then be confirmed on your own engine with the state written into the query text.

!!! note "Every finding starts as emulated"
    DuckDB is not BigQuery and is not Presto. A finding is reported `found_on: EMULATED` until a
    native host re-runs it and the two queries disagree there too (`verified_on: NATIVE_INLINE`;
    [not necessarily in the same way](#confirming-a-finding)). A
    divergence that does not reproduce natively is an emulation artifact: it is counted and
    listed, and it is not a counterexample.

!!! warning "Confirmation needs an extra that `isitright[all]` does not install"
    `pip install "isitright[bigquery]"` or `pip install "isitright[trino]"`, only if you want to
    confirm findings on your own engine. `isitright[all]` leaves both out on purpose (a cloud client
    stack you may never use). Searching and reporting need neither. Without the extra,
    `--confirm bigquery` stops with a message that names the one to install.

## Dialects, engines and confirmation

`--dialect` is the SQL your queries are written in. `--engine` is where generated states run.
`--confirm` names the native host that re-runs findings.

| `--dialect` | Runs on | Confirm with | Notes |
|---|---|---|---|
| `sqlite`, `postgres` | as before | as before | `--engine` alone keeps its old meaning |
| `bigquery` | DuckDB (`EMULATED`) | `--confirm bigquery` | Needs `isitright[bigquery]` for confirmation only |
| `presto` | DuckDB (`EMULATED`) | `--confirm connection` or `--confirm trino` | Hive-style DDL is accepted too |
| `trino` | DuckDB (`EMULATED`) | `--confirm trino` or `--confirm connection` | Same translations as `presto`; no fixture tells the two apart yet |

```console
isitright sql check --dialect bigquery --schema schema.sql \
  --reference gold.sql --candidate candidate.sql --output-dir artifacts/bq
```

A runnable offline example is in `examples/sql/bigquery/`.

### What the Presto family claims rest on

Four statements about Presto, Trino and PrestoDB are different, and none stands for another:

| Level | Status |
|---|---|
| Presto-family SQL searched on DuckDB: emulated | Every `presto` and `trino` finding starts `EMULATED`. DuckDB's behavior is not Presto's. |
| Native fidelity: tested on Trino | The Presto fixtures are confirmed on a local Trino 484 (2026-11-08); a fixture's `confirmed=True` says Trino, not PrestoDB. |
| PrestoDB connection: implemented | `--confirm connection` reaches a PrestoDB through your function, and `examples/sql/prestodb/smoke.py` can record its answers; both are tested against a fake connection only. |
| PrestoDB native fidelity: not established | No PrestoDB server has been run and no fixture states a difference between PrestoDB and Trino. A difference is recorded only after a real run. |

## Table definitions

Give DDL for the tables your queries read: `CREATE TABLE` statements, in any order.

| Engine | Where to get it |
|---|---|
| BigQuery | ``SELECT ddl FROM `project.dataset`.INFORMATION_SCHEMA.TABLES WHERE table_name = 't'`` (nested types and column descriptions included) |
| Presto/Trino | `SHOW CREATE TABLE catalog.schema.t` |
| Hive | `SHOW CREATE TABLE t` |

`bq show --schema` prints JSON, which isitright does not read; use the `INFORMATION_SCHEMA` query.

Names: a table is named by the last part of its qualified name (`project.dataset.table` becomes
`table`). If two tables share it, they become `dataset_table`. A query may write the table with any
trailing part of the full name (`table`, `dataset.table`, `project.dataset.table`); a name that
fits two tables is an error that lists both.

**Keys are optional.** A table without one works in every dialect. Keys a warehouse declares but
does not enforce (BigQuery `PRIMARY KEY (...) NOT ENFORCED`) are imported as keys and reported as
declared, not enforced.

**Partitions are ordinary columns** (BigQuery `PARTITION BY`, Presto `partitioned_by`, Hive
`PARTITIONED BY`). A partition filter's literal becomes a boundary value like any other.

### Why declaring uniqueness matters

Without a declared key the search may build two rows with the same identifier. In a warehouse that
is often impossible in the domain, and it is the main source of false findings. For
`COUNT(DISTINCT user_id)` against `COUNT(user_id)` the search finds two rows with the same
`user_id`, at the `STRUCTURAL` tier, and the report says so:

> the divergence needs equal values in t.user_id, which has no declared key or unique rule: this may
> be a validity gap rather than a query defect

Declare the rule in the [constraints file](domain-constraints.md) and the finding goes away:

```yaml
properties:
  t:
    x-unique: [[user_id]]          # or, on a column: items.properties.user_id.x-unique: true
```

## Query templates

`--param NAME=VALUE` fills `<NAME>` and `{{ NAME }}` placeholders in both queries before they are
parsed (`WHERE ds = '<LATEST_DS>'`, Airflow's `{{ ds }}`). There is no template logic. `<NAME>` is a
placeholder only when NAME is upper case, so `a<b` is untouched. An unfilled placeholder is an
error that names it. The values and the original texts are recorded in
`extensions.sql.template`. In a JSONL suite, a case may carry a `params` object.

## Nested types

`ARRAY` and `STRUCT` (BigQuery), `ARRAY`, `MAP` and `ROW` (Presto), at any depth.

- State values are JSON: a struct is a mapping, an array a list, a map a list of `[key, value]`
  pairs. The declared type stays with the column, so loading into an engine is exact.
- **Generation is scoped to the paths the queries read** (new in 0.9; 0.7 and 0.8 scoped to the
  column). A nested column no query reads is NULL if it can be, else its smallest valid value. In a
  column a query reads, only the fields it reads are generated and mutated: if a query reads only
  `items[].qty`, `sku` and every other field of `items` start as NULL (where the type allows it) and
  no mutation touches them, so a Google Analytics row (hundreds of nested fields) stays small and a
  counterexample shows the fields that matter. An array a query iterates holds one element, so
  emptying it is a change.
- **What counts as read.** A reference is followed through dot access (`s.b.c`), array subscripts
  (`items[OFFSET(0)].qty`), `UNNEST` aliases (BigQuery `UNNEST(items) AS i`, Presto and Trino
  `UNNEST(items) AS u(qty, sku)`, in `FROM`, `CROSS JOIN` and `LEFT JOIN`), an `UNNEST` of an alias
  (arrays inside arrays), and columns a CTE or a derived table passes through, with or without a
  column list. Anything else reads the **whole column**: a `SELECT *`, a map subscript, a value
  passed whole to a function (`ARRAY_LENGTH(items)`), a table, alias, CTE or derived table used as
  a value (`TO_JSON_STRING(t)`), the elements compared in `x IN UNNEST(labels)`, a projection under
  `DISTINCT` or named by position in `GROUP BY` or `ORDER BY` (`GROUP BY 1`, `GROUP BY ALL`) in a
  CTE or derived table, lambdas, and any chain that cannot be followed. A BigQuery `UNNEST`
  exposes its struct fields by name, with or without an alias (`SELECT qty FROM t, UNNEST(items)
  AS i`), which are followed; `COUNT(*)` over it, and `i.qty`, read what they read. A name that is an alias in one subquery
  and a table, a CTE or a column in another stands for every one of them (the scopes are not
  tracked); each column behind a name is followed on its own, and one that lacks the next field
  is dropped without dropping the others. The fallback
  never excludes a path the query reads; it gives up the narrowing, and a wider scope can change
  the order of the search and so spend a finite budget differently.
- **A constraint keeps its column whole.** A column that your domain-constraints document names
  (as a property, in `required` or `dependentRequired`, behind a `$ref` or `allOf`) is generated
  and mutated whole even if no query reads the field the constraint needs; otherwise that field
  would be NULL and no valid world could be built. A document that constrains properties by
  pattern or name cannot be read, and neither can a custom validator, so every nested column a
  query reads stays whole. The report shows these columns as `*`. A constraint on a nested column
  that no query reads is not generated: the column is NULL where it may be, and if the constraint
  needs a value there, no valid world exists and the audit is inconclusive. That holds for both
  scopes.
- **`--nested-scope column`** (or `CheckConfig(nested_scope="column")`) restores the 0.7 behavior.
  The report records which scope ran and the paths per column in `extensions.sql.nested_scope`
  (`[*].qty` is a field of every element; `(column) (array only)` is an array iterated without
  reading its elements; `*` is the whole column). Per-path against per-column is tested on every
  nested fixture of the suite: where the defect is known, both find it with the same validity tier,
  the same change and difference, and a replay that reproduces it.
- **The default changed in 0.9.** Existing warehouse audits can generate different worlds, spend
  different attempts and find different things than under 0.8. Replay never regenerates a world: a
  report from an earlier run reproduces on the states it recorded.
- **Mutations**: an array emptied or set to NULL, an element set to NULL, removed or duplicated,
  elements reversed, a struct field or a struct set to NULL, a map entry removed. Map entries are
  never reordered. Numeric leaves are moved by the JSON family.
- **Validity depends on the dialect.** BigQuery stored tables cannot hold a NULL array (it is stored
  as an empty array) or a NULL array element, so such worlds are not generated for BigQuery.
  Presto allows both. A NULL array and an empty array are different values inside a query.
- **Results**: arrays compare in order, structs by field, maps without order. For BigQuery, a NULL
  array in a result counts as an empty array, and a result containing an array with a NULL element
  is a query error for that world.
- **Minimization** shrinks rows and then the arrays inside them.

The `UNNEST` lead example, `LEFT JOIN UNNEST(t.tags)` against `CROSS JOIN UNNEST(t.tags)`, agrees on
rows whose array has elements and differs on a row whose array is empty (or NULL, in Presto). From
DDL alone isitright finds that world and minimizes it to one row.

## Emulation and its fidelity

Each dialect has fixtures (`tests/warehouse_fixtures.py`): one query, a fixed state, the outcome on
the emulation, the outcome the engine documents, and a status.

| Status | Meaning |
|---|---|
| `agrees` | DuckDB and the documented outcome are the same without any rewrite |
| `translated` | A plain SQLGlot transpile would differ or lose the construct; the pack rewrites it exactly |
| `checked` | A rule applied when results are read (BigQuery's NULL arrays and NULL elements) |
| `detected` | The pack refuses the query and names the construct |
| `listed` | A known divergence, neither translated nor detected (below) |

Translated today: `UNNEST ... WITH OFFSET` (0-based in BigQuery, 1-based in DuckDB), `ARRAY_AGG(x
IGNORE NULLS ...)`, out-of-range `arr[OFFSET(n)]` (an error in BigQuery) and `SAFE_OFFSET` (NULL,
including negative indexes), division by zero (an error in BigQuery), `EXTRACT(DAYOFWEEK ...)`,
`DATE_TRUNC` (its week and its DATE result type), the session time zone (UTC), Presto integer
division and array and map subscripts. SQLGlot's own "unsupported" warnings are errors here. A
silent divergence that nobody listed is found only by a fixture; add one when you find one.

A documented outcome is not a confirmed one. The expected outcomes are confirmed natively by the
BigQuery runbook or on a local Trino. Both have run: the BigQuery smoke test (2026-11-07) and a local Trino 484 in Docker (2026-11-08, `examples/sql/trino/smoke.py`). The 23 BigQuery fixtures it sent and the 15 Presto fixtures say `confirmed=True`; the 3 `detected` BigQuery fixtures were not sent. Trino is not PrestoDB: the Presto fixtures are confirmed on Trino only.

**Listed, not translated**: `numeric / integer` is exact decimal division in Presto and floating
point in DuckDB; floating-point results can differ in the last digits; regular-expression flavors,
collations and string formatting functions follow DuckDB. A query error on one side of a pair on a
generated world skips that world; it is not a finding.

## Confirming a finding

Only the worlds of a finding are sent. First the minimized world; if it does not reproduce, the
unminimized divergent world. Both outcomes are in `native_confirmation`. Each confirmation is two
queries.

The finding shows the world that was confirmed. If the minimized world differs natively, it is the
world shown. If only the larger world differs there, the larger world is shown, `verified_on` and the
`VERIFIED` note describe it, and the minimized world is attached as `divergence.minimized_world`,
labeled `EMULATED` and `verified: false` with its native result (`agree`), so a reader never takes a
reproducer for a world the native engine did not confirm. If neither differs, the divergence is an
emulation artifact and no finding is reported.

`verified_on` means that your engine showed the same **category** of disagreement on the world
shown as DuckDB did: the candidate errors, the row counts differ, or the rows have the same count
and different values (`fidelity.verification.found_category` and `native_category` say which). If
your engine disagrees on that world in another way, the verification is `DIFFERENT_CATEGORY` and
`verified_on` stays empty: the disagreement that was found is not confirmed, and both observations
are kept (the emulated outputs and the headline are what DuckDB showed; `divergence.native_results`
holds what your engine returned). Read both before relying on how the queries differ. The category
is coarse: two disagreements of one category can still have different causes.

The text sent has every table replaced by inline rows, typed so that an empty table and an empty
array are well typed:

- BigQuery: `(SELECT * FROM UNNEST([STRUCT<id INT64, tags ARRAY<INT64>>(1, [1, 2])]))`
- Presto/Trino: `(SELECT * FROM (VALUES (CAST(1 AS BIGINT), CAST(ARRAY[1, 2] AS ARRAY(BIGINT)))) AS v(id, tags))`

### Why the host refuses SQL that still names a table

A reference the rewrite misses (a table in a nested subquery, a second spelling of a name, a view, a
table the schema did not include) would make the engine read the real table for that part of the
query, silently. The result would mix the small world with production rows and could confirm a
finding that does not exist. The scan would be billed. Through a connection you supply, it would
read production data with your permissions. So the final text is parsed again and sent only if every
table it names is an inline one. The check runs on the text to be sent, before any client call.
For BigQuery the dry run's byte estimate, which should be near zero, is a second guard.

### BigQuery

```console
python -m pip install "isitright[bigquery]"
isitright sql check --dialect bigquery --schema schema.sql --reference gold.sql \
  --candidate candidate.sql --confirm bigquery --bq-project MY_PROJECT --max-bytes-billed 10485760
```

Every confirmation query is dry-run first; it is refused if the estimate is above 10 MB and
otherwise run with `maximum_bytes_billed` set to `--max-bytes-billed` and job labels
(`isitright=1`, `isitright_phase=confirm`). A query over about 900,000 characters is not sent.
Credentials are read by Google's client library from application-default credentials
(`gcloud auth application-default login`) or `GOOGLE_APPLICATION_CREDENTIALS`; `--env-file` reads
only that one variable from a file. isitright never prints, logs or writes a credential into a
report. The account needs permission to run query jobs (`roles/bigquery.jobUser`) and nothing else:
inline queries read no tables.

### Your own engine

If isitright cannot reach your engine (an internal Presto, for example), give it a function that
runs SQL and returns rows. It needs `--trust-code` because it is your code.

```python
# my_engine.py
from my_company import client  # your internal client


def run(sql: str):
    cursor = client.connect().cursor()
    cursor.execute(sql)
    columns = [d[0] for d in cursor.description]
    return columns, [list(row) for row in cursor.fetchall()]
```

```console
isitright sql check --dialect presto --schema t.sql --reference gold.sql --candidate cand.sql \
  --confirm connection --connection my_engine:run --trust-code
```

isitright sends only inline text, one query per call. No table has to exist and no data leaves your
network: the search ran offline from DDL, and the engine sees only query text.

### PrestoDB

The Presto fixtures are confirmed on **Trino**, which is not PrestoDB. To run them on PrestoDB
through your own connection (your function, trusted code, your credentials; no table is read):

```console
python examples/sql/prestodb/smoke.py out.json --connection my_module:run --trust-code ^
  --engine-version <server version> --observations tests/warehouse_native_observations.json
```

Each of the Presto fixtures is sent as inline text; the outcome (rows or an error) is compared with
the fixture's recorded outcome and, with `--observations`, stored as a record for the engine
`prestodb` beside the Trino and BigQuery ones. An error counts as the expected one only when it is
a recognized data error (below); otherwise it is recorded as `UNRECOGNIZED_ERROR`. A connection error stops the run instead of being
counted as an outcome. `examples/sql/prestodb/connection_example.py` is a function for the
`presto-python-client` package that reads its settings from environment variables. **Status:** the
script is tested against a fake connection only; no fixture states a difference between PrestoDB and
Trino, because none has been observed (a difference can be recorded in a fixture's
`extra["native_prestodb"]` after a real run).

### Trino

`--confirm trino` uses the `trino` client (`isitright[trino]`, not part of `isitright[all]`)
against `--trino-host`, `--trino-port`, `--trino-catalog` and `--trino-schema`. A local server is
enough, since the query reads no table.

If you have no Trino server, run one in Docker. The repository has a compose file
(`examples/sql/trino/docker-compose.yml`) that starts the version the 0.7 fixtures were confirmed
on, on `127.0.0.1:8080` with the `memory` catalog (the defaults of `--trino-host`, `--trino-port`
and `--trino-catalog`):

```console
docker compose -f examples/sql/trino/docker-compose.yml up -d --wait
python -m pip install "isitright[trino]"
isitright sql check --dialect trino --schema schema.sql --reference gold.sql \
  --candidate candidate.sql --confirm trino
docker compose -f examples/sql/trino/docker-compose.yml down
```

Without the compose file, one command does the same:
`docker run --rm -d --name isitright-trino -p 127.0.0.1:8080:8080 trinodb/trino:484`. The server
needs about 30 to 60 seconds to start; `curl http://127.0.0.1:8080/v1/info` shows
`"starting":false` when it is ready. Stop it with `docker stop isitright-trino`. The container holds
no data of yours: the confirmation queries read no table.

## Costs and safety

- The search never runs on the warehouse.
- Schema-only is the default: no production row leaves the warehouse.
- A confirmation is two queries per world, at most two worlds.
- The host cannot be made to run DDL, DML or a second statement.
- Not protected: a function you supply is trusted code, and a query that is itself expensive on
  inline data is limited only by the bytes cap and your engine's own limits.

## Candidate errors

A candidate that raises an error on a valid world where the reference returns a result is a finding
of its own kind, labeled **candidate errors** (`divergence.kind` is `candidate_errors`; the headline
and the difference say so). Example: the reference uses `SAFE_CAST(s AS INT64)` and the candidate
`CAST(s AS INT64)`; on a row where `s` is `'abc'` BigQuery returns NULL for the first and raises
`Bad int64 value` for the second.

- Only an error that depends on the data counts: a failed conversion, an overflow, a division by
  zero where the engine raises, an array with a NULL element in a BigQuery result. A parse, bind or
  catalog error does not (it would show on every world and means the translation, not the
  candidate, is wrong), and neither does a timeout or a row-limit stop.
- The reference erroring, or both erroring, is still no finding.
- The error is first seen on DuckDB. **Confirm it natively** (`--confirm bigquery` or
  `--confirm trino`): the host then runs both queries with the state inlined, and the finding is
  `VERIFIED` only if the candidate errors there too. If it does not, the finding is an emulation
  artifact and is excluded, as for any other divergence. On BigQuery the error must come from running
  the query: an error at the dry run is a static error and leaves the finding unverified. A Trino
  server reports static and run-time errors alike, so there the check cannot tell them apart.
- This applies to every dialect and engine since 0.9. On **PostgreSQL** (SQLSTATE class 22, data
  exceptions such as an invalid integer, a division by zero, a numeric overflow, and class 21, a
  scalar subquery that returns several rows), on the **DuckDB emulation of PostgreSQL**
  (conversion, out-of-range and invalid-input errors) and on **SQLite** (`integer overflow`,
  `malformed JSON`, `JSON cannot hold BLOB values`; SQLite has few, because a `CAST` never fails and
  division by zero is NULL) a data error of the candidate is the finding, and a data error of the
  reference skips that world. Every other error is as before: a query error on SQLite skips the
  world, and on PostgreSQL it stops the audit as `INCONCLUSIVE`, except a query cancelled by the
  per-query timeout (`--timeout`), which skips the world as on SQLite. SQLSTATE 57014 also covers a
  user request and `pg_cancel_backend`; only a cancellation that names the
  statement timeout counts as a timeout, and any other still stops the audit. A finding found on DuckDB is
  re-run on PostgreSQL like any other.
- **Only a recognized data error confirms.** Natively, an error of the candidate is sorted into
  one of four classes, from the client's structured fields and never from the message of an
  unknown exception alone:

    | Class | Recognized by | Confirms |
    |---|---|---|
    | Data error | Trino and Presto, with `error_type` `USER_ERROR`: `DIVISION_BY_ZERO`, `INVALID_CAST_ARGUMENT`, `NUMERIC_VALUE_OUT_OF_RANGE`, `SUBQUERY_MULTIPLE_ROWS`, and `INVALID_FUNCTION_ARGUMENT` for an array subscript or a map key; BigQuery HTTP 400 `invalidQuery` with a message starting `division by zero`, `Array index ... is out of bounds`, `Integer Overflow`, `Array cannot have a null element` or `Bad int64 value`; a `QueryDataError` your function raises | yes |
    | Static query error | Syntax, unknown column, table or function, type mismatch | no |
    | Host or resource error | Network error or transport timeout; HTTP 401, 403, 407, 408, 429 or 5xx; Trino resource, internal and external errors and cancellations; BigQuery rate limit, quota, backend, internal, resource, timeout and stopped reasons | no |
    | Unknown | Everything else, including HTTP 404, 409, 412, 422 and 499 | no |

    Without a confirmation the emulated finding is still reported, unverified, with the error in the
    verification note. The list is deliberately short: a data error missing from it costs a
    confirmation, not a finding. A function you supply with `--connection` raises
    `isitright.packs.sql.QueryDataError` for an error the data causes (or lets through a client
    exception that carries a recognized `error_name` and `error_type` `USER_ERROR`), and `OSError` (for example
    `ConnectionError`) when it cannot reach the engine. Because the state is inlined as literals,
    a Trino or Presto cast of a constant in the query text that always fails is not told apart from
    one that fails on the data. BigQuery's other data errors (a bad value of another type, an invalid
    date or time, a scalar subquery with several rows, other overflow wordings) stay unknown until
    their message text is observed or documented. `Bad int64 value` is taken from Google's
    documentation, and the Trino overflow and scalar subquery names from Trino's source; neither has
    been observed on a server, and no PrestoDB server has been run.
- In the report the candidate's result is one `query_error` column holding the first line of the
  error message, so a replay and an exported eval case reproduce it.

## Comparing the way a benchmark does

Spider 2.0's evaluator needs options the strict default does not have, all recorded in the report:
`--column-policy contained` (each reference column equals some candidate column, at any position),
`--reference-columns 0,2` (only those reference columns), `--column-vectors`, `--null-as-zero`, `--nan-as-zero`, and
`--float-atol 0.01`. With unordered comparison, columns are compared as independent sorted vectors.

Two benchmark-inspired presets adopt an evaluator's notion of equivalence. That notion can itself be wrong (a relative tolerance accepts large absolute errors; a text sort pairs unlike values), so without a preset every benchmark rule is off and isitright compares as described above. Each rule is a field of `CheckConfig` and of the report's `comparison_policy`, so replay and exported eval cases apply what was recorded.

| Preset | Sets | Derived from |
| --- | --- | --- |
| `bird` | unordered rows compared as a **set** (duplicates collapse), positional columns, `numeric_policy: by_value`, exact floats, NULL equals NULL and not 0, `empty_results_ignore_columns` | `calculate_ex` in `bird-bench/mini_dev` (commit `1c49a375`, `evaluation/evaluation_ex.py`) and `execute_sql` in `AlibabaResearch/DAMO-ConvAI` (commit `faf75467`, `bird/llm/src/evaluation.py`): `set(predicted_res) == set(ground_truth_res)` on the rows `fetchall()` returns |
| `spider2` | `column_policy: contained`, unordered, `column_vectors`, `null_as_zero`, `nan_as_zero`, `booleans_as_numbers`, `vector_sort: text`, `vector_tolerance: isclose` with `float_relative_tolerance: 1e-9` and `float_absolute_tolerance: 0.01`, `numeric_policy: by_value` | `compare_pandas_table` in `xlang-ai/Spider2` (commit `cafb8673`, `spider2-lite/evaluation_suite/evaluate.py`; the snow suite has the same function) |

What each preset rule changes, and what a regular comparison does instead:

| Rule | Under the preset | Regular isitright |
| --- | --- | --- |
| `vector_tolerance: isclose` (`spider2`) | numbers in column vectors use `math.isclose` with both tolerances, so 1000000000000 and 1000000000500 match | column vectors apply the absolute tolerance only |
| `vector_sort: text` (`spider2`) | an unordered column is sorted by the text of each value, so `[5, 10.001]` is compared as `[10.001, 5]` and differs from `[5, 9.999]` | columns are sorted by value |
| `nan_as_zero` (`spider2`) | a numeric NaN is 0; text is never read as NaN | NaN is not 0 |
| `booleans_as_numbers` (`spider2`) | true is 1 and false is 0 | a boolean is not a number |
| `empty_results_ignore_columns` (`bird`) | two results without rows match whatever their columns | the columns must agree |

**Evidence.** Three things are kept apart. The *reading* is what each evaluator's source appears to do, written by hand before any run. The *observation* is what the pinned evaluator functions returned when they were run once, on 2026-12-13, on the 37 synthetic cases of `benchmarks/preset_harness/cases.json` (`benchmarks/preset_harness/results/`); it agreed with the reading on all 37. The presets of that time differed from the evaluators on seven cases, and five of the rules above were added or changed to follow them. The changed presets were then run against the same evaluator functions, once, on 2026-12-13 (commit `3864fca`, `benchmarks/preset_harness/results-3864fca49b78/`): the evaluators answered as before, and the presets agreed with them on 35 of the 37 cases, all but the two below. `tests/preset_conformance_cases.json` records the observed answers and what each preset answers.

**Intentional differences.** `compare_pandas_table` reads results back from CSV, so pandas' type inference is part of what the Spider evaluator scores. The text `NA` becomes a missing value (and then 0), and the text `true` becomes a boolean (and then equals 1). isitright keeps both as text: `NA` can be a real value, for example a region code. The other effects of that round trip are approximated (text that reads as a number is compared as a number; the text sort reads a column as floats when it holds a float, a decimal or a NULL), not reproduced in full. pandas infers a column's type from the whole CSV column and converts types again across columns when the evaluator transposes the table, and isitright does neither in full. So these two are the known differences among the 37 cases, not necessarily the only ones: on other data the `spider2` preset and the evaluator can answer differently.

The presets are benchmark-inspired: 37 synthetic cases do not establish conformance, and neither preset was checked against the benchmark's own score on real tasks. Where isitright cannot express a rule, the preset leaves it out: Spider's per-task `condition_cols` is `--reference-columns`, and its `ignore_order` flag is fixed to "ignore" in the preset (every gold entry shipped with the benchmark sets it). The BIRD evaluator's rule was read in two copies of the code that agree; a third version (a different dialect's connector in `mini_dev`) was not read, and only the `DAMO-ConvAI` function was run.

## Demos

- `examples/sql/bigquery/`: a constructed schema and two queries, offline, a few seconds.
- `examples/sql/spider2/`: the BigQuery tasks of Spider 2.0-lite whose published gold SQL passes in a published schemagate run (73 selected by a rule fixed before any audit ran; the rule and commits are in `selection.json`). Each task is audited from its table definitions only, under Spider's comparison settings and under isitright's strict default. Findings are emulated; none is confirmed on BigQuery unless you run the BigQuery steps. The scripts are `prepare.py` (selects and copies from two local clones), `run_demo.py`, `clean_cases.py` and `bigquery_steps.py`; the third-party licences are in `licenses/`. These are proposed fixtures, not a benchmark result.
  - A task with several accepted `condition_cols` lists (17 of the 73) is audited once per list. A
    benchmark counterexample needs a world on which **every** list was evaluated and rejects the
    candidate. Otherwise the task is `INCONCLUSIVE` if a search failed or a finding could not be
    judged by every list, `ACCEPTED` if some list accepts each finding's result, and
    `NOT_FOUND_WITHIN_BUDGET` if every search found nothing. Each list has its own budget (so such
    a task gets several times the budget of a one-list task), and a search stops at its first
    finding: a later world that every list rejects can be missed.
  - Three results are easy to confuse. **Spider's official score** comes only from Spider's own
    evaluator, which has not been run on these tasks. **isitright's assessment against the published
    files** is what `bigquery_steps.py baseline` reports (`kept_against_spider_files`;
    `benchmark_unresolved` where a file or mapping is missing or unreadable). **The comparison on
    generated worlds** (`run_demo.py`, `clean_cases.py`) uses settings taken from Spider's
    (`condition_cols`, `ignore_order`, NULL as zero, 0.01) and is not a Spider score either.
  - The baseline maps result files to column lists as Spider's evaluator does and judges the
    candidate from those files alone. Separately it reports whether the gold SQL agrees with the
    candidate (`kept_with_gold_sql_as_reference`) and reproduces a published file (`gold_trusted`).
    The files hold answers on the published data, so they are never the reference for a generated
    world.
  - The assessment was compared with the evaluator at the pinned commit on small synthetic files
    (`tests/spider_evaluator_observations.json`; rerun with `compare_evaluator.py`). They differ,
    on purpose, where the evaluator adds a relative tolerance of 1e-9 to the 0.01; sorts unordered
    numbers as strings; reads text such as `NA` or `None` as missing, `true` as a boolean and `True`
    as equal to 1; scores a task 0 because one file cannot be compared; or maps a file after a
    missing letter. `--write-results DIR` saves the candidate's results to run the evaluator on them.
    Of the 73 tasks' published files, one does not match its column lists (`bq060`: four lists, five
    files).
  - `clean_cases.py` runs hand-written worlds for `bq402`, `bq025` and `bq398`, the three findings the 0.7 review found hard to read, under both comparisons, and writes the inline text for confirmation on BigQuery. `bigquery_steps.py smoke-detected` sends the fixtures the pack refuses (`LIMIT` inside `ARRAY_AGG`, geography) so BigQuery's outcome can be recorded; the wildcard-table fixture needs real tables and is not tested. The `bq398` gold result is what DuckDB returned: its `LIMIT 3` has no outer `ORDER BY`, and one of its two column lists cannot be evaluated, so it is not a confirmed benchmark failure.

## Not supported

Wildcard tables (rewritten in the Spider demo copy only), scripting (`DECLARE`, multiple
statements), `MERGE` and other DML, geography types and `ST_` functions, BigQuery `JSON`,
`BIGNUMERIC`, `INTERVAL`, an implicit correlated unnest (`FROM t, t.arr`), `LIMIT` inside
`ARRAY_AGG`, `EXTRACT(WEEK ...)`, `DATE_TRUNC` on an expression whose type cannot be determined,
Snowflake, Spark SQL, BigQuery ML, and running the search on a warehouse.
