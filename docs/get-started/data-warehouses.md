# Quick start: data warehouses (BigQuery and Presto/Trino)

Your sales team wants a report that lists every order and the product codes for its items. Your team already has a SQL query for this report. When you ask your agent to write one, both queries return exactly the same rows on your test data. The agent passes the eval.

Every order in your test data has at least one item. But a sales rep can save a new order before adding any products. The team wants those orders in the report too, with the product code left blank. Does the agent’s query include them?

**In this walkthrough**, you’ll compare the two queries, use isitright to find an order the agent misses and replay the result. The example includes both queries and a table definition. isitright generates the orders and runs both queries locally on DuckDB.

The example uses BigQuery SQL. If you work with Trino, you can also [try the same example in Trino SQL](../sql/confirm.md#trino).

[Clone the repository](index.md#the-examples-live-in-the-repository) and install isitright with DuckDB from the repository root. You can run the rest of this walkthrough offline.

```console
python -m pip install -e ".[duckdb]"
```

<span id="1-the-table-definition"></span>

## Step 1. Check what the queries should return

Open `examples/sql/bigquery/schema.sql`. Each order has a list of items. Each item has a product code (`sku`) and a quantity (`qty`).

```sql
CREATE TABLE `my-project.shop.orders`
(
  order_id INT64 NOT NULL OPTIONS(description="Order identifier"),
  customer STRING,
  items ARRAY<STRUCT<sku STRING, qty INT64>>
);
```

Both queries use `UNNEST` to turn the list into rows. The **reference query** describes the result you expect. The **candidate** is the query you’re testing. Only the join changes.

```sql
-- reference.sql
SELECT o.order_id, i.sku
FROM `my-project.shop.orders` AS o
LEFT JOIN UNNEST(o.items) AS i

-- candidate.sql
SELECT o.order_id, i.sku
FROM `my-project.shop.orders` AS o
CROSS JOIN UNNEST(o.items) AS i
```

| Items on an order | Reference (`LEFT JOIN`) | Candidate (`CROSS JOIN`) |
|---|---|---|
| Two items | Two rows | Two rows |
| No items | One row with a blank product code (`NULL`) | No row |

If every order in your test data has an item, the eval can’t tell the queries apart.

<span id="2-audit-the-pair"></span>

## Step 2. Find the order the agent misses

Run the audit from the repository root. `--dialect bigquery` tells isitright how to read the SQL. `--schema` points to the table definition, so you don’t need an account or a copy of the orders.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/reference.sql --candidate examples/sql/bigquery/candidate.sql \
  --output-dir artifacts/quick-start-warehouse
```

```text
Live candidate states: . agreement  C difference  x rejected  ? error
Candidate states: .....C
Generated counterexample: queries diverge after a nested_edit mutation
Tested 6 generated database states using DuckDB 1.5.6 (emulating BigQuery).
Found a difference on a nested_edit state:
  Data: {"orders": [{"order_id": 10, "customer": null, "items": []}]}
  Reference returned: [[10, null]]
  Candidate returned: []
DuckDB accepted the supported schema; domain validity was not checked.
DuckDB is an approximation; this difference has not been confirmed on BigQuery (use --confirm).
```

Look at the `Data` line. isitright generated a single order, gave it the ID `10` and left its list of items empty (`[]`). The reference returns `[[10, null]]`, one row with the order ID and a blank product code. The candidate returns `[]`, meaning no rows at all. **The agent’s report leaves out the entire order.**

Open `artifacts/quick-start-warehouse/case_report.md`. Under **Outputs on the minimized reproducer**, compare the two results. Then ask two questions.

1. **Can an order have no items?** If so, the candidate misses an order your team asked for. If every saved order must have an item, check your [domain rules](../sql/domain-constraints.md) before treating this as a defect.
2. **Will BigQuery give the same result?** In `case_report.json`, `found_on` is `EMULATED`. DuckDB ran translated SQL. [Confirm the finding on BigQuery](../sql/confirm.md#bigquery) before relying on how BigQuery handles this order.

<span id="3-replay"></span>

## Step 3. Reproduce the difference

[Replay](../glossary.md#replay){.ir-term} runs the two queries again on the saved example. Here’s the output with DuckDB 1.5.6. Your version number may differ.

```console
isitright sql replay artifacts/quick-start-warehouse/case_report.json
```

```text
Reproduced both query outputs on duckdb 1.5.6.
```

A successful replay reproduces both outputs locally. To see exactly what DuckDB ran against, open `counterexample.sql` in the same folder. It rebuilds the small database. Keep `replay.json` beside the report for replay.

<span id="9-your-own-schema-and-queries"></span>

## Try it on your own queries

Save your [table definitions](../sql/data-warehouses.md#table-definitions) in `schema.sql`. Replace the schema and both query paths in Step 2, choose your dialect and use a fresh output directory. For several questions against the same schema, [audit a suite](../sql/audit-a-suite.md).

| What do you want to try next? | Example |
|---|---|
| <span id="4-a-query-template"></span>Run a query that has a placeholder for a customer name | [Supply `ann` to both queries](../sql/data-warehouses.md#query-templates) |
| <span id="5-a-uniqueness-rule"></span>See how a rule about repeat orders changes the result | [Count customers before and after requiring one order per customer](../sql/data-warehouses.md#why-declaring-uniqueness-matters) |
| <span id="6-compare-the-way-a-benchmark-does"></span>Compare answers using a rule from Spider 2.0 | [Check whether an extra column changes the score](../sql/data-warehouses.md#comparing-the-way-a-benchmark-does) |
| <span id="7-ties-under-order-by"></span>Compare rows that have the same sort value | [Sort two orders for the same customer](../sql/data-warehouses.md#what-if-two-orders-tie) |
| <span id="8-confirm-on-your-own-engine-shown-not-run-here"></span>Check whether the difference also occurs on your data warehouse | [Check the missing order on BigQuery](../sql/confirm.md) |
