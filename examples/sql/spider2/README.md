# Compare SQL queries on Spider 2.0-lite tasks

This demo audits 73 BigQuery tasks using both isitright’s default comparison and rules based on the Spider 2.0 evaluator. It looks for changes to the data that make two queries disagree. Only the official evaluator can give you a benchmark score.

## How the tasks were selected

`prepare.py` copies the selected tasks from two local clones. The demo selects tasks whose reference SQL passed in a published run of schemagate. See `selection.json` for the rule and commits, and `licenses/` for the source licenses.

## How to read the results

- `bigquery_steps.py baseline` compares the candidate with published result files (`kept_against_spider_files`). Missing files or mappings can give `benchmark_unresolved`. The script separately checks agreement with the reference SQL (`kept_with_gold_sql_as_reference`) and whether that SQL reproduces a published file (`gold_trusted`).
- `run_demo.py` compares the queries on generated inputs. A published answer applies only to the original data. For the 17 tasks with several accepted column selections, each selection gets its own search budget. A counterexample must fail every selection on the same input. Each search stops at its first difference, so it can miss a later example that fails them all.
- `ACCEPTED` means at least one selection accepted each observed result. `INCONCLUSIVE` covers incomplete comparisons or failed searches. `NOT_FOUND_WITHIN_BUDGET` means no search found a difference.
- `clean_cases.py` checks hand-built examples for `bq402`, `bq025` and `bq398` and writes inline SQL for confirmation. Treat `bq398` with care. DuckDB supplied its expected result, `LIMIT 3` lacks an outer sort and one column selection can’t be evaluated.

## Check the comparison

Use `compare_evaluator.py` and `tests/spider_evaluator_observations.json` to inspect differences in tolerance, text sorting, missing values, booleans and file mapping. For example, `bq060` has four column selections but five files. `--write-results DIR` saves results for the official evaluator. The project hasn’t run that evaluator on the 73 tasks.

`bigquery_steps.py smoke-detected` sends unsupported examples such as geography and `LIMIT` inside `ARRAY_AGG` to BigQuery. The wildcard-table example requires real tables and is excluded.
