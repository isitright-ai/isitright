# Data warehouses (BigQuery and Presto/Trino)

You can audit a SQL eval even if you can’t copy the data out of your data warehouse. Give isitright the table definitions, the query that calculates the expected answer and the query your agent wrote. It generates small tables locally and looks for rows that make the queries disagree.

For example, a sales report should list every order. One query drops orders with no items. If all the orders in your test data have items, both queries pass. The [quick start](../get-started/data-warehouses.md) shows how an empty list exposes the difference.

| If you have… | Start here |
|---|---|
| Your own SQL files | [Choose a dialect](#dialects-engines-and-confirmation) and [export the table definitions](#table-definitions) |
| A finding that looks impossible | [Check what the data allows](#why-declaring-uniqueness-matters) |
| A query with placeholders | [Supply values](#query-templates) |
| A difference on DuckDB | [Check it on your engine](#confirming-a-finding) |
| A score that differs from a benchmark | [Check how the answers were compared](#comparing-the-way-a-benchmark-does) |

## Dialects, engines and confirmation

Choose `--dialect` for the SQL your agent writes. For all three dialects below, isitright translates the queries and runs them on DuckDB. This is called **emulation**. The report records `found_on: EMULATED`. A second check on the intended engine is called **confirmation**.

| SQL dialect | Local search | Optional confirmation |
|---|---|---|
| BigQuery | `--dialect bigquery` | `--confirm bigquery` |
| Presto, including Hive table definitions | `--dialect presto` | `--confirm connection` for PrestoDB, or `--confirm trino` to check Trino behavior |
| Trino | `--dialect trino` | `--confirm trino` or `--confirm connection` |

Install [isitright with DuckDB](../get-started/index.md#install-from-pypi). Save your table definitions in `schema.sql`, the expected query in `reference.sql` and the agent’s query in `candidate.sql`. For BigQuery SQL, run the following command.

```console
isitright sql check --dialect bigquery --schema schema.sql \
  --reference reference.sql --candidate candidate.sql \
  --output-dir artifacts/bq
```

Read **Observed difference** in `artifacts/bq/case_report.md` if the queries disagree. Check whether the example could occur in your system. With table definitions alone, isitright can’t tell whether the queries agreed on your original rows.

For multiple questions, [audit a suite](audit-a-suite.md) with the same schema and dialect. For SQLite or PostgreSQL, see [Choose where the queries run](index.md#choose-where-the-queries-run).

## Table definitions

Save one `CREATE TABLE` statement for each table the queries read. You can put them in any order in the same file. For example, to get the definition of an `orders` table, replace the project, dataset or catalog names below with yours.

| Source | How to get the definition |
|---|---|
| BigQuery | ``SELECT ddl FROM `project.dataset`.INFORMATION_SCHEMA.TABLES WHERE table_name = 'orders'`` |
| Presto or Trino | `SHOW CREATE TABLE catalog.schema.orders` |
| Hive | `SHOW CREATE TABLE orders` |

For BigQuery, save the SQL in the `ddl` column. The JSON from `bq show --schema` won’t work here.

??? note "What if two tables have the same name?"

    You can use `orders`, `shop.orders` or `project.shop.orders` if the name identifies one table. If two definitions match, the error lists both. Qualify the name in the query. In generated data, isitright uses the last part of the name, adding the dataset when needed, for example `shop_orders`.

    Partition columns behave like ordinary columns. A value used to filter a partition can guide the search. This applies to BigQuery `PARTITION BY`, Presto `partitioned_by` and Hive `PARTITIONED BY`.

### Why declaring uniqueness matters

**Can one customer place two orders?** If so, counting orders with a customer ID can give a different answer from counting distinct customers. The following examples use the [quick start files](../get-started/data-warehouses.md) from the repository root.

The reference counts `DISTINCT customer`. The candidate counts every non-`NULL` customer value, including repeats. Try the pair without a uniqueness rule.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/distinct_reference.sql \
  --candidate examples/sql/bigquery/distinct_candidate.sql \
  --output-dir artifacts/quick-start-distinct
```

```text
Live candidate states: . agreement  C difference  x rejected  ? error
Generated counterexample: queries diverge after a edge_value + duplicate mutation
  Reference returned: [[1]]
  Candidate returned: [[2]]
```

The generated data has two orders for the same customer. The reference counts **1** customer and the candidate counts **2**. The report marks this example `STRUCTURAL`. The rows fit the schema, but you need to decide whether repeated customers are allowed.

Now try a rule that allows each customer only once. The sample `constraints.yaml` declares `x-unique: [[customer]]` on `orders`.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/distinct_reference.sql \
  --candidate examples/sql/bigquery/distinct_candidate.sql \
  --constraints examples/sql/bigquery/constraints.yaml --output-dir artifacts/quick-start-unique
```

```text
No disagreement found in 31 admitted generated states within the budget; this is not evidence of equivalence
Tested 31 generated database states using DuckDB 1.5.6 (emulating BigQuery).
No difference found in the states tested; this does not prove equivalence.
```

The difference disappears because the search can no longer try two orders from the same customer. This shows the danger of a wrong domain assumption. For example, **if any customer in your data has two orders, this rule hides a real bug.**

Use [uniqueness constraints](domain-constraints.md#uniqueness-without-a-key) for identifiers your system actually keeps unique. Check declared keys too. For example, isitright uses a BigQuery `PRIMARY KEY … NOT ENFORCED` as a key during generation even though BigQuery doesn’t enforce it.

## Query templates

Suppose the eval asks for one customer’s orders. Both SQL files contain `WHERE o.customer = '<CUSTOMER>'`. Pass the customer name once to fill both queries.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/template_reference.sql \
  --candidate examples/sql/bigquery/template_candidate.sql \
  --param CUSTOMER=ann --output-dir artifacts/quick-start-template
```

```text
Live candidate states: . agreement  C difference  x rejected  ? error
Generated counterexample: queries diverge after a boundary + nested_edit mutation
Found a difference on a boundary+nested_edit state:
  Data: {"orders": [{"order_id": 10, "customer": "ann", "items": []}]}
  Reference returned: [[10, null]]
  Candidate returned: []
```

isitright uses the value in `customer = 'ann'` as a [hint](../glossary.md#hint){.ir-term}. It generates an order for `ann` so the order passes the filter. With no items on that order, the candidate drops it.

`--param NAME=VALUE` replaces `<NAME>` or `{{ NAME }}` before parsing. Angle brackets require an uppercase name. Braces also work for names such as `{{ ds }}`. Supply every placeholder. An error names any missing value. For a suite, put a `params` object in the case. The report saves the original SQL and values in `extensions.sql.template`.

## Nested types

An order can have hundreds of fields. If the query reads only the quantity of each item, changing every product description would waste search attempts. By default, isitright follows the fields the queries use. For example, it can change `items[].qty` while leaving `sku` empty.

| Type | Changes the search can try | How results compare |
|---|---|---|
| Array | Empty the list, remove or duplicate an element, reverse the order or try missing values where allowed | Element by element, in order |
| BigQuery `STRUCT` or Presto/Trino `ROW` | Clear a field or the entire record where allowed | Field by field |
| Presto/Trino `MAP` | Remove an entry | By key and value, regardless of entry order |

BigQuery stores a missing array as an empty one and disallows `NULL` elements in stored arrays. Presto allows both. Inside a query, a missing array and an empty array can behave differently. In a BigQuery result, a missing array counts as empty and an array containing a `NULL` element causes a query error.

When isitright simplifies a finding, it removes rows first and then shortens arrays. The report stores records as JSON objects, arrays as lists and maps as lists of key-value pairs. It keeps the column types for replay.

??? note "Which fields can the search change?"

    Look at `extensions.sql.nested_scope` in the report. `[*].qty` means the quantity of each item, `(column) (array only)` means the query iterates over the array without reading fields, and `*` means the whole column. To explore every field of a column the queries use, pass `--nested-scope column` or set `CheckConfig(nested_scope="column")`. This can change which examples fit within your budget. Replay still uses the saved rows.

    isitright follows field access, array subscripts, aliases in `UNNEST` and columns passed through subqueries or common table expressions. For example, it can follow `items[OFFSET(0)].qty`. If a name has several possible meanings, it follows each possible source.

    The search keeps the entire column when it can’t identify a narrower set of fields. Examples include `SELECT *`, map lookups, `ARRAY_LENGTH(items)`, passing a row to a function, lambdas, `IN UNNEST` and some uses of `DISTINCT` or positional grouping and ordering in subqueries.

    A rule on a field keeps the whole column available if a query reads it. This includes rules reached through `required`, `dependentRequired`, `$ref` or `allOf`. With a custom validator or a rule that selects properties by name or pattern, all nested columns the queries read stay available in full.

    A nested column neither query reads gets `NULL` if allowed, otherwise the smallest valid value. If a rule requires a different value, neither scope can produce a valid example. Check this when a run is inconclusive.

<span id="emulation-and-its-fidelity"></span>

## How far to trust a DuckDB result

[Fidelity](../glossary.md#fidelity){.ir-term} tells you where a finding was observed. If an eval depends on rounding, a string comparison or a regular expression, the difference you see locally may come from DuckDB’s behavior. [Check the same rows on the intended engine](confirm.md) before changing your eval.

??? note "Which differences does the translation handle?"

    The examples in `tests/warehouse_fixtures.py` compare a query on fixed data with the expected engine behavior. The status tells you how isitright handles it.

    | Status | What it means |
    |---|---|
    | `agrees` | The example works without a special rewrite. |
    | `translated` | A rewrite accounts for a difference in SQL behavior. |
    | `checked` | isitright checks the result, for example for a BigQuery array containing a missing element. |
    | `detected` | The audit stops and names the unsupported construct. |
    | `listed` | A known difference can affect the result without triggering a warning. |

    Rewrites cover BigQuery offsets, `SAFE_OFFSET`, `ARRAY_AGG … IGNORE NULLS`, division by zero, `EXTRACT(DAYOFWEEK …)`, `DATE_TRUNC`, UTC time handling, Presto integer division and array and map subscripts. An unsupported translation warning from SQLGlot stops the query.

    Presto decimal division by an integer can become floating-point division on DuckDB. The last digits of floating-point values, regular expressions, text ordering and string formatting can also differ.

<span id="what-the-presto-family-claims-rest-on"></span>

### How Presto and Trino support was checked

Choose the engine that runs your application. A Trino result alone can’t tell you whether PrestoDB will return the same rows.

| Evidence | What was checked |
|---|---|
| Presto-family SQL searched on DuckDB: emulated | Both `presto` and `trino` use the same local translations. |
| Native fidelity: tested on Trino | The project verified 15 Presto examples on Trino 484 on November 8, 2026. |
| PrestoDB connection: implemented | The connection and smoke test have been exercised with a simulated client. |
| PrestoDB native fidelity: not established | The recorded examples have no results from a real PrestoDB server. [Check your server](confirm.md#prestodb). |

For BigQuery, the project verified 23 examples on November 7, 2026. Three unsupported examples stopped locally. These checks cover the recorded inputs. Your query can still behave differently.

## Confirming a finding

To see whether your engine also drops the order, rerun the audit with `--confirm`. [Confirm a data warehouse finding](confirm.md) explains what leaves your computer, how to limit costs and where to read the result.

- <span id="bigquery"></span>[BigQuery project and billing cap](confirm.md#bigquery)
- <span id="trino"></span>[Local or remote Trino server](confirm.md#trino)
- <span id="prestodb"></span>[PrestoDB checks](confirm.md#prestodb)
- <span id="your-own-engine"></span>[Your own connection function](confirm.md#your-own-engine)
- <span id="costs-and-safety"></span>[Query counts and costs](confirm.md#costs-and-safety)
- <span id="why-the-host-refuses-sql-that-still-names-a-table"></span>[Why a remaining table name stops confirmation](confirm.md#before-you-run-it)

## Candidate errors

What if the agent’s query fails instead of returning a different answer? For example, on the text `'abc'`, BigQuery’s `SAFE_CAST(s AS INT64)` returns `NULL` while `CAST(s AS INT64)` raises an error.

If the reference succeeds and the candidate fails because of a value in a valid row, the report records `divergence.kind` as `candidate_errors`. The `query_error` column holds the first line of the error for replay and export. If the reference also fails, there’s no expected answer for that input.

Timeouts, row limits, syntax errors and missing tables don’t count as data errors. For an emulated finding, [check how your engine classified the error](confirm.md#candidate-errors).

## Comparing the way a benchmark does

Suppose the reference returns `order_id`. The candidate returns `customer, order_id`. Do you want to catch the extra column, or would you accept any result that includes all the expected columns?

Start with the default comparison. Even with no orders, the two results have different numbers of columns.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/contained_reference.sql \
  --candidate examples/sql/bigquery/contained_candidate.sql \
  --output-dir artifacts/quick-start-strict
```

```text
Live candidate states: . agreement  C difference  x rejected  ? error
Candidate states: C
Generated counterexample: queries diverge on the baseline world
Tested 1 generated database state using DuckDB 1.5.6 (emulating BigQuery).
```

Now try two rules from the Spider 2.0 benchmark. `--column-policy contained` allows extra columns as long as all the expected columns are present. `--null-as-zero` treats missing numbers as zero. Here the extra `customer` column is the only difference, so the first rule changes the result.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/contained_reference.sql \
  --candidate examples/sql/bigquery/contained_candidate.sql \
  --column-policy contained --null-as-zero --output-dir artifacts/quick-start-contained
```

```text
No disagreement found in 97 admitted generated states within the budget; this is not evidence of equivalence
Tested 97 generated database states using DuckDB 1.5.6 (emulating BigQuery).
No difference found in the states tested; this does not prove equivalence.
```

The search found no difference in 97 examples under these rules. Look up `comparison_policy` in the report to see which rules produced that result. To approximate an evaluator’s scoring rules, choose `--preset spider2` or `--preset bird`. A scoring rule can accept an answer you consider wrong. See [SQL result comparison](../reference/sql-comparison.md#benchmark-presets) for the settings.

### What if two orders tie?

The reference sorts by customer. The candidate also sorts each customer’s orders by descending order ID. For two orders from the same customer, either ordering is acceptable. The reference doesn’t specify which order should come first.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/ties_reference.sql \
  --candidate examples/sql/bigquery/ties_candidate.sql \
  --output-dir artifacts/quick-start-ties
```

```text
No disagreement found in 98 admitted generated states within the budget; this is not evidence of equivalence
Tested 98 generated database states using DuckDB 1.5.6 (emulating BigQuery).
No difference found in the states tested; this does not prove equivalence.
```

A different order across customers can still be a finding. If `LIMIT 1` selects one of two orders for the same customer, either order could be correct. A difference that depends on this choice is `INCONCLUSIVE`. See [how ties affect comparison](../reference/sql-comparison.md#how-ties-limit-what-can-be-judged).

## Demos

The [Spider 2.0-lite demo](https://github.com/isitright-ai/isitright/blob/main/examples/sql/spider2/README.md) compares 73 BigQuery tasks using both the default rules and Spider’s scoring conventions.

## Not supported

Check [Supported SQL](supported-sql.md) before adapting a query. These constructs need particular attention.

- **BigQuery** — wildcard tables, geography and `ST_` functions, `JSON`, `BIGNUMERIC`, `INTERVAL`, implicit correlated unnesting (`FROM t, t.arr`), `LIMIT` inside `ARRAY_AGG`, `EXTRACT(WEEK …)`, `DATE_TRUNC` when the expression type is unknown and BigQuery ML.
- **Statements** — scripts, `DECLARE`, multiple statements, `MERGE` and other writes.
- **Execution** — Snowflake, Spark SQL and running the search itself on a data warehouse. [Confirmation](confirm.md) runs only the examples that exposed a difference.
