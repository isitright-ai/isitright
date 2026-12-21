# Confirm a data warehouse finding

DuckDB found an order that disappears from your agent’s sales report. Would it disappear on BigQuery too? **Confirmation** runs the two queries on your chosen engine with the rows that exposed the difference.

In the [quick start](../get-started/data-warehouses.md), order 10 has no items. The reference returns one row and the agent returns none. A local [replay](../glossary.md#replay){.ir-term} repeats that test on DuckDB. To check BigQuery’s behavior, run the audit again with `--confirm bigquery`.

## Before you run it

The search stays on your computer. When it finds a difference, isitright puts the generated rows directly in the SQL and sends that SQL to the engine you select. The engine sees the query text, including any literal values or parameters. You don’t need to create a table or upload an export of your orders.

| Where you want to check | What you need |
|---|---|
| [BigQuery](#bigquery) | A project where you can run query jobs and the `bigquery` extra |
| [Trino](#trino) | A server and the `trino` extra. You can run the example server locally. |
| [PrestoDB](#prestodb) or [an internal service](#your-own-engine) | A Python function that runs one SQL statement and returns the column names and rows |

### Costs and safety

Allow for **up to four query executions per finding**. Each example takes two queries. If the smallest example gives matching answers on your engine, isitright can also check the larger example it found first. BigQuery estimates each query’s cost in bytes before execution.

Even a query over a few rows can be expensive. Check your engine’s resource limits. A connection function runs with your permissions, so use code you trust.

??? note "How does isitright avoid reading production tables?"

    isitright replaces each table with typed rows, including types for empty arrays and empty tables. For example, the BigQuery version of a table with one row can look like this.

    ```sql
    SELECT * FROM UNNEST([STRUCT<id INT64, tags ARRAY<INT64>>(1, [1, 2])])
    ```

    The equivalent Presto or Trino expression uses `VALUES`.

    ```sql
    SELECT * FROM (VALUES (CAST(1 AS BIGINT), CAST(ARRAY[1, 2] AS ARRAY(BIGINT)))) AS v(id, tags)
    ```

    Before calling the client, isitright parses the final statement again. It refuses writes, multiple statements and any remaining table reference, even in a subquery. Otherwise a query could combine generated rows with real data and incur a scan charge. If you see a refusal, check that the schema covers every table and that the names match.

## BigQuery

Replace `MY_PROJECT` with the ID of a Google Cloud project where you can run queries. BigQuery bills that project for any charges.

??? note "Set up BigQuery access on your computer"

    1. In the Google Cloud console, select the project and copy its **Project ID**. Check that the BigQuery API is enabled.
    2. Make sure your account can [run query jobs](https://cloud.google.com/bigquery/docs/running-queries#required_permissions) in that project. The BigQuery Job User role (`roles/bigquery.jobUser`) grants this permission.
    3. If you haven’t already set up [Application Default Credentials](https://cloud.google.com/docs/authentication/set-up-adc-local-dev-environment), install the Google Cloud CLI and run the following command. Sign in with the account that has access to the project.

        ```console
        gcloud auth application-default login
        ```

    4. Run the audit below from the same environment. If you use `GOOGLE_APPLICATION_CREDENTIALS` instead, you can pass `--env-file` to load that variable from a file.

Install DuckDB for the local search and the BigQuery client for confirmation. For your own files, install from PyPI with `python -m pip install "isitright[duckdb,bigquery]"`. For the bundled example, run this from the repository root.

```console
python -m pip install -e ".[duckdb,bigquery]"
```

Run the same pair as in the quick start. This command lowers the default billing cap from 100 MiB to 10 MiB per query and writes a separate report so you can compare the two runs.

```console
isitright sql check --dialect bigquery --schema examples/sql/bigquery/schema.sql \
  --reference examples/sql/bigquery/reference.sql \
  --candidate examples/sql/bigquery/candidate.sql \
  --confirm bigquery --bq-project MY_PROJECT --max-bytes-billed 10485760 \
  --output-dir artifacts/orders-bigquery
```

Open `artifacts/orders-bigquery/case_report.json`. [Read the verification status](#read-the-result) to see whether BigQuery also returned different row counts.

??? note "What can stop a BigQuery job?"

    isitright refuses SQL longer than 900,000 characters. It also stops before executing a query if the dry run estimates more than 10 MiB. An inline query should scan almost nothing. Raising `--max-bytes-billed` won’t override the dry-run check.

    To locate the jobs, filter by the labels `isitright=1` and `isitright_phase=confirm`.

## Trino

You can try the same orders example on a local Trino server. The files in `examples/sql/trino/orders/` use Trino’s syntax for an array of items. You don’t need to create the table on the server.

### Step 1. Install the Trino client

For your own queries, install from PyPI with `python -m pip install "isitright[duckdb,trino]"`. For the example, run this from the repository root. The `all` extra leaves out both the BigQuery and Trino clients.

```console
python -m pip install -e ".[duckdb,trino]"
```

### Step 2. Find the missing order locally

Run the Trino queries on DuckDB first. You can do this step without a server.

```console
isitright sql check --dialect trino --schema examples/sql/trino/orders/schema.sql \
  --reference examples/sql/trino/orders/reference.sql \
  --candidate examples/sql/trino/orders/candidate.sql \
  --output-dir artifacts/orders-trino-local
```

```text
Found a difference on a nested_edit state:
  Data: {"orders": [{"order_id": 10, "customer": null, "items": []}]}
  Reference returned: [[10, null]]
  Candidate returned: []
```

The reference keeps order 10. The agent’s query drops it. The next step checks whether Trino agrees with DuckDB.

### Step 3. Start Trino and confirm the finding

With Docker running, start the supplied Trino 484 service on `127.0.0.1:8080`. It uses the `memory` catalog.

```console
docker compose -f examples/sql/trino/docker-compose.yml up -d --wait
```

Repeat the audit with `--confirm trino` and a new output directory. If you already have a server, skip the Docker command and set `--trino-host`, `--trino-port`, `--trino-catalog` and `--trino-schema` as needed.

```console
isitright sql check --dialect trino --schema examples/sql/trino/orders/schema.sql \
  --reference examples/sql/trino/orders/reference.sql \
  --candidate examples/sql/trino/orders/candidate.sql \
  --confirm trino --output-dir artifacts/orders-trino
```

Open `artifacts/orders-trino/case_report.json` and [check the verification status](#read-the-result). If Trino also returns one row for the reference and none for the candidate, look for `VERIFIED`.

For Presto SQL, use `--dialect presto` with your own schema and queries. `--confirm trino` still checks the result on Trino. For PrestoDB, use [your own connection](#your-own-engine).

??? note "Check the local Trino server against the bundled examples"

    While the server is running, run the smoke test from the repository root. It compares Trino’s answers to the recorded results for the Presto queries and saves the comparison in `trino-results.json`.

    ```console
    python examples/sql/trino/smoke.py trino-results.json
    ```

If you started the local service, stop it when you’re done.

```console
docker compose -f examples/sql/trino/docker-compose.yml down
```

??? note "Run Trino without Compose"

    Start the same image directly. It usually takes 30 to 60 seconds to start. Look for `"starting":false` in the response before running the audit.

    ```console
    docker run --rm -d --name isitright-trino -p 127.0.0.1:8080:8080 trinodb/trino:484
    curl http://127.0.0.1:8080/v1/info
    ```

    Stop the container with `docker stop isitright-trino`.

## Your own engine

If your team uses an internal client for Presto or Trino, provide a function that accepts one SQL statement. Return the column names in order and a list of rows. Replace `my_company.client` with your client in this example and save it as `my_engine.py`.

```python title="my_engine.py"
from contextlib import closing
from my_company import client


def run(sql: str) -> tuple[list[str], list[list[object]]]:
    """Execute the SQL in `sql` and return column names and rows."""
    with closing(client.connect()) as connection:
        with closing(connection.cursor()) as cursor:
            cursor.execute(sql)
            columns = [column[0] for column in cursor.description]
            return columns, [list(row) for row in cursor.fetchall()]
```

Make the module importable in the Python environment running isitright. The `--trust-code` flag allows isitright to load and call your function.

```console
isitright sql check --dialect presto --schema schema.sql \
  --reference reference.sql --candidate candidate.sql \
  --confirm connection --connection my_engine:run --trust-code \
  --output-dir artifacts/orders-presto
```

If the input data causes an error, raise `isitright.packs.sql.QueryDataError` or let a recognized client exception propagate. If the connection fails, raise `OSError` or a subclass such as `ConnectionError`. [How errors affect confirmation](#candidate-errors) explains why the distinction matters.

### PrestoDB

Use the connection command above to check a finding on PrestoDB. For an example using `presto-python-client`, see `examples/sql/prestodb/connection_example.py`. The repository’s Trino observations don’t establish how PrestoDB handles the same examples.

??? note "Check the repository examples on a PrestoDB server"

    The smoke test compares the server’s answers with the recorded examples. Replace `SERVER_VERSION` with your version. The command writes the results to `out.json`. Add `--observations tests/warehouse_native_observations.json` only if you want to merge those results into the repository’s test file.

    ```console
    python examples/sql/prestodb/smoke.py out.json --connection my_engine:run --trust-code \
      --engine-version SERVER_VERSION
    ```

    A recognized data error can match an expected error. Other errors appear as `UNRECOGNIZED_ERROR`. A connection failure stops the run. Record a verified difference from Trino in the example’s `extra["native_prestodb"]` field. The project has tested the client path with a simulated connection.

## Read the result

In `case_report.json`, look under `cases[0].execution_fidelity` for the first case. `found_on` tells you where the search found the problem. It stays `EMULATED` even when the second engine confirms it. Read `verification.status` for the outcome.

| Status | What to do |
|---|---|
| `VERIFIED` | Your engine showed the same kind of disagreement. `verified_on` is `NATIVE_INLINE`. Inspect the reported rows and decide which answer is correct. |
| `DIFFERENT_CATEGORY` | Both engines found a difference, but of different kinds. Compare `found_category` and `native_category` under `verification` and inspect `divergence.native_results`. |
| `EMULATION_ARTIFACT` | The queries agreed on your engine. The case is `INCONCLUSIVE`. Look for the excluded example in `extensions.sql.emulation_artifacts`. Check the translation before changing your agent. |
| `NOT_VERIFIED` | Read `verification.note`. Confirmation may have been omitted or the engine may have been unreachable. The local result alone can’t answer the question about your engine. |

If the only case is inconclusive, the command exits with code `4` unless you pass `--allow-unaudited`. The report is still available. Check the status before retrying.

For example, if BigQuery also returns one row for the reference and none for the candidate, that confirms a row-count difference. If both queries return a row but the product codes differ, that’s a different category. Even the same category can have different causes. Check the rows before deciding what to fix.

If only the larger example reproduces the difference, the report shows that example. Look in `divergence.native_confirmation` for the attempts and `divergence.minimized_world` for the smaller example that worked only on DuckDB.

For text ordering, isitright treats the engine’s collation as unknown during confirmation. If the only difference is row order, see [how text ordering affects comparison](../reference/sql-comparison.md#text-ordering-and-collations).

## Candidate errors

If the reference returns a result but the candidate fails, check whether a particular value caused the failure. For example, converting `'abc'` to an integer can fail. A network interruption tells you nothing about how the query handles that value.

Only a recognized data error during execution can confirm a [candidate error](data-warehouses.md#candidate-errors). A BigQuery dry-run failure can’t confirm it. Trino and Presto may report a bad constant in the SQL the same way as a bad value in a row.

??? note "Which errors can confirm a finding?"

    | Engine | Recognized data errors |
    |---|---|
    | Trino and Presto | `USER_ERROR` with `DIVISION_BY_ZERO`, `INVALID_CAST_ARGUMENT`, `NUMERIC_VALUE_OUT_OF_RANGE`, `SUBQUERY_MULTIPLE_ROWS` or `INVALID_FUNCTION_ARGUMENT` for an array subscript or map key |
    | BigQuery | HTTP 400 `invalidQuery` with a recognized message about division by zero, an array index out of bounds, integer overflow, a null array element or `Bad int64 value` |
    | Your connection | `QueryDataError` or a recognized client error |

    Syntax and type errors, unknown names, timeouts, cancellations, permission failures and resource limits leave the finding unverified. Other errors, including unrecognized BigQuery date conversions, also leave it unverified. Inspect the verification note before retrying.
