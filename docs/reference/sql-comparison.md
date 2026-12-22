# SQL result comparison

isitright compares the rows returned by the reference query with those returned by the agent’s query. The **comparison policy** determines which differences matter. For example, two lists of customers can contain the same names in different orders. That’s fine for a mailing list, but it can change the answer to “Who owes the most?”

For the rules used in a particular run, open `case_report.json` and find `cases[0].comparison_policy`. Check `effective_ordering` first. It tells you how isitright compared rows after resolving `--ordering auto`.

## Rows and columns

By default, isitright compares whole rows, counts duplicates and matches columns by position. An outer `ORDER BY` in the reference makes row order matter. You can [choose a different ordering rule](../sql/index.md#when-two-results-count-as-the-same-answer) if the question calls for one.

Suppose the expected rows are `(North, 10)` and `(South, 20)`. The agent returns `(North, 20)` and `(South, 10)`. Both amounts appear, but each is assigned to the wrong region.

| Option | What changes |
|---|---|
| `--column-vectors` | A **column vector** is the list of values in one column. In an unordered comparison, each column is sorted separately. The swapped amounts above can pass because the two lists of amounts match. |
| `--column-policy contained` | Each reference column must match some column in the candidate. These **contained columns** can appear in any position, and the candidate can have extra columns. |
| `--reference-columns 0,2` | A **projection** selects columns before comparing them. Here only the first and third reference columns are used. The first column is numbered zero. |

Choose a column comparison only if the question allows it. If you need to know how much customers in each region owe, keep whole rows together.

## How ties limit what can be judged

In `ORDER BY balance DESC`, the balance is the **sort key**. Customers with identical balances form a **tie group**. The candidate can change their order within that group. It must preserve the order between groups.

| Customer | Balance | Position allowed by the reference |
|---|---:|---|
| Alex | 120 | First |
| Bao | 90 | Second or third |
| Casey | 90 | Second or third |

With `LIMIT 2`, Alex must appear, but either Bao or Casey can take the second place. A different second name alone is inconclusive. A missing Alex is still a difference.

A **cut** is the boundary where `LIMIT` stops returning rows or `OFFSET` starts skipping them. To see whether that boundary splits a tie, isitright runs the reference again without the limit or offset. If it can’t read the boundary, it treats it as a possible tie. The same check runs during replay.

- **The reference hides a sort key.** With `SELECT name FROM customers ORDER BY balance`, the results don’t show which customers have equal balances. An order difference alone can be inconclusive. Return the balance in both queries if the task permits it.
- **The reference leaves out rows without specifying an order.** With `LIMIT 1` and no `ORDER BY`, the engine can choose any one of several customers. Ignoring order during comparison won’t tell you which customer belongs in the result.
- **The comparison uses individual columns.** If two customers are tied, a mismatch at position two in a column could be due to their order. With ordered vectors or contained columns, isitright reports `INCONCLUSIVE` if a tie or an unknown key could explain the mismatch.

A different number of rows or columns can still establish a disagreement when the policy requires matching counts. The boundary check also applies to unordered comparisons and benchmark presets. Under **set comparison**, duplicate rows count only once. If a tie changes which duplicates survive a limit, even the number of distinct rows can be uncertain.

### How sort keys are identified

A key can be a column position, an unambiguous output alias or an expression that matches a returned expression. For example, `SELECT balance AS due FROM bills ORDER BY due` returns the key needed to check ties.

- A qualified name like `b.due` refers to a source column. It can match an unqualified source column in a single-table query, but it never refers to an output alias.
- Quoted identifiers and string literals retain their case. For plain `SELECT *`, isitright matches unqualified key names using ASCII case folding for SQLite and BigQuery and exact spelling for PostgreSQL, Trino and PrestoDB. For example, ASCII folding matches `A` with `a` but keeps `Ä` and `ä` distinct.
- With a modified star such as `* EXCEPT`, `* REPLACE`, `* EXCLUDE` or `* RENAME`, the output name may no longer identify the source. isitright treats all sort keys as unresolved.

## Text ordering and collations

A **collation** determines how a database orders text and which strings it treats as equal. For example, if a database ignores case, `North` and `north` can tie. The same two values can sort separately on another engine.

When the collation is unknown, isitright can still compare the rows without using their order. If only the order differs, the result is inconclusive. If a limit depends on that order, the choice of rows can also be uncertain. Numeric keys are unaffected.

An **emulated** audit runs translated queries on another engine, such as DuckDB. **Confirmation** runs the example on the intended engine. Each engine checks ties using its own results. When confirmation runs on BigQuery, Trino or PrestoDB, or through a connection you supply, isitright treats text ordering as unknown, even if the local engine used exact text equality.

### Engine defaults

The table records the vendor documentation checked on December 12, 2026. The last column explains when isitright can rely on those defaults.

| Engine | Vendor documentation | What isitright does |
| --- | --- | --- |
| SQLite | "If no collating function is explicitly defined, then the collating function defaults to BINARY." and, for NOCASE, "only ASCII characters are case folded" ([datatype3](https://www.sqlite.org/datatype3.html)). A COLLATE inside a subquery or on an alias carrying into an outer ORDER BY is not described there | Any declared collation in the schema or reference query makes the rule unknown, even explicit `BINARY` |
| PostgreSQL | "A deterministic collation ... considers strings to be equal only if they consist of the same byte sequence"; a nondeterministic one is created explicitly with `deterministic = false`; "All standard and predefined collations are deterministic" ([collation](https://www.postgresql.org/docs/current/collation.html)) | The disposable server's database collation is deterministic; a declared `COLLATE` makes it unknown |
| DuckDB | "By default, the `BINARY` collation is used", and `default_collation` "can be used to specify the global default collator" ([collations](https://duckdb.org/docs/2.0/sql/expressions/collations.html)) | Every connection isitright opens runs `RESET default_collation` and checks the setting before a query |
| BigQuery | "By default, GoogleSQL sorts strings case-sensitively"; a column inherits its table's default collation and a table the dataset's ([collation concepts](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/collation-concepts)) | isitright can’t see the dataset or table defaults, so it treats the collation as unknown during confirmation. |
| Trino, PrestoDB | The [Trino type documentation](https://trino.io/docs/current/language/types.html) and PrestoDB’s `types.rst` don’t specify how the engines sort strings or which collations they use. | isitright treats the collation as unknown during confirmation. |

## Numbers and missing values

By default, `--numeric-policy strict` distinguishes integer `1` from floating-point `1.0`. Use `--numeric-policy by_value` to accept equal values across numeric types.

| Values being compared | How isitright decides |
|---|---|
| Integers and decimals | Under `by_value` the comparison is exact. Even `9007199254740992` and `9007199254740993` remain distinct. |
| Two floating-point values | The default relative tolerance is `1e-9` and the absolute tolerance is `1e-12`. With `--float-mode exact`, the stored binary value matters. A float representing `0.1` differs from the exact decimal `0.1`. |
| Exact and floating-point values in one column | isitright first tries an exact comparison. If only a comparison using floating-point tolerance would match, the result is `INCONCLUSIVE` with the reason `mixed exact and floating-point numbers`. |
| NaN or infinity | Matching NaNs or infinities of the same sign in the same position don’t produce a difference. |

Ordinary numeric comparisons keep text and booleans separate from numbers. Column vector comparisons, including contained columns, can read numeric text as floating-point values and use absolute tolerance by default.

Use `--null-as-zero` or `--nan-as-zero` only if the task treats those values as zero. These flags affect output values. They don’t change which rows are tied for sorting. For example, a missing balance and a zero balance remain different sort keys. Numeric sort keys must match exactly, even if the comparison allows a small rounding difference.

## Benchmark presets

A **preset** chooses a set of comparison rules based on a benchmark evaluator. A preset adopts the evaluator’s idea of equivalence, which can itself be wrong for your question. For example, a comparison that ignores duplicates can miss a join that lists a customer twice.

| Preset | What to watch for |
|---|---|
| `--preset bird` | Compares whole rows as a set. It ignores order and duplicates and can match two empty results with different column counts. |
| `--preset spider2` | Compares columns separately, sorts unordered vectors by the text of each value and uses relative tolerance. It treats NaN and nulls as zero and booleans as numbers. |

A preset sets the column, ordering, numeric, floating-point, null and vector options together. Combining one with individual overrides gives an error. Set comparison requires unordered whole rows and can’t be combined with contained columns, column vectors or a column projection.

Check the preset against examples you care about before using it to compare scores.

??? note "How closely do the presets match BIRD and Spider 2.0?"

    `--reference-columns 0,2` selects the first and third reference columns. With `--column-vectors`, unordered columns are sorted and compared independently, so a value can match even when it belongs to the wrong row. `--float-atol 0.01` allows an absolute difference of 0.01. Each preset combines several rules.

    | Preset | Sets | Derived from |
    | --- | --- | --- |
    | `bird` | unordered rows compared as a **set** (duplicates collapse), positional columns, `numeric_policy: by_value`, exact floats, NULL equals NULL and not 0, `empty_results_ignore_columns` | `calculate_ex` in `bird-bench/mini_dev` (commit `1c49a375`, `evaluation/evaluation_ex.py`) and `execute_sql` in `AlibabaResearch/DAMO-ConvAI` (commit `faf75467`, `bird/llm/src/evaluation.py`): `set(predicted_res) == set(ground_truth_res)` on the rows `fetchall()` returns |
    | `spider2` | `column_policy: contained`, unordered, `column_vectors`, `null_as_zero`, `nan_as_zero`, `booleans_as_numbers`, `vector_sort: text`, `vector_tolerance: isclose` with `float_relative_tolerance: 1e-9` and `float_absolute_tolerance: 0.01`, `numeric_policy: by_value` | `compare_pandas_table` in `xlang-ai/Spider2` (commit `cafb8673`, `spider2-lite/evaluation_suite/evaluate.py`; the snow suite has the same function) |

    | Rule | Under the preset | Regular isitright |
    | --- | --- | --- |
    | `vector_tolerance: isclose` (`spider2`) | numbers in column vectors use `math.isclose` with both tolerances, so 1000000000000 and 1000000000500 match | column vectors apply the absolute tolerance only |
    | `vector_sort: text` (`spider2`) | an unordered column is sorted by the text of each value, so `[5, 10.001]` is compared as `[10.001, 5]` and differs from `[5, 9.999]` | columns are sorted by value |
    | `nan_as_zero` (`spider2`) | a numeric NaN is 0; text is never read as NaN | NaN is not 0 |
    | `booleans_as_numbers` (`spider2`) | true is 1 and false is 0 | a boolean is not a number |
    | `empty_results_ignore_columns` (`bird`) | two results without rows match whatever their columns | the columns must agree |

    On December 13, 2026, the project ran the evaluator functions above on 37 synthetic cases. The results matched the initial reading of the rules. After adjusting five rules, the presets matched 35 of the 37 results. Spider’s CSV reader treated `NA` as missing and `true` as a boolean. isitright preserved both as text. Other CSV conversions can also affect results.

    For Spider tasks, supply `condition_cols` with `--reference-columns`. The preset ignores row order. For BIRD, the two implementations above agreed on the rule. Only the DAMO-ConvAI function was run. The check didn’t cover the other connector in `mini_dev` or official scores on real tasks.

    See `benchmarks/preset_harness/cases.json`, the original observations in `results/`, the rerun in `results-3864fca49b78/` and the expected outcomes in `tests/preset_conformance_cases.json`.
