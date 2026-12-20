# Audit a suite

You have a set of questions your SQL agent answered correctly. Which answers would still be correct if the data changed?

A **suite** is a collection of query pairs you can check against the same database. isitright runs each pair on changed data and ranks the findings so you can decide what to review first.

Suppose you work for an equipment manufacturer. Your billing team asks, “How many invoices are there in each region?” The reference query, which supplies the expected answer, counts rows. The agent counts only invoices with a value in `invoice_total`. Should an invoice count if the amount hasn’t been entered yet?

<span id="1-pick-the-cases"></span>

## Step 1. Pick the cases

Start with questions that pass your current evaluation. (A failing case already shows you a problem.) For a passing case, changing the data can reveal a mistake your original test missed.

For each question, take the query you use to calculate the expected answer and the one your agent generated. Group them by database. You’ll run a separate suite for each database.

You can follow along offline with the [SQLite example](../get-started/sql.md). From the root of the [repository](../get-started/index.md#the-examples-live-in-the-repository), create the example database unless you already have a copy with the `invoices` table.

```console
python examples/sqlite/create_database.py example.sqlite
```

The `invoices` table lists three invoices by sales region (`region`), two for the north and one for the south. All three have a recorded total, so both queries below give the right counts.

| Query | What it counts for each region |
|---|---|
| `SELECT region, COUNT(*) FROM invoices GROUP BY region` | Every invoice |
| `SELECT region, COUNT(invoice_total) FROM invoices GROUP BY region` | Invoices with a recorded total, including zero |

<span id="2-write-the-suite-file"></span>

## Step 2. Put the pairs in a file

Open `examples/sqlite/cases.jsonl`. It contains three questions, one per line. Here’s the second case, with line breaks added for readability.

```json
{
  "case_id": "invoices-by-region",
  "question": "How many invoices are there in each region?",
  "reference_sql": "SELECT region, COUNT(*) FROM invoices GROUP BY region",
  "candidate_sql": "SELECT region, COUNT(invoice_total) FROM invoices GROUP BY region"
}
```

For your own suite, save one JSON object per line in a UTF-8 text file with the extension `.jsonl`. Keep each query in the same object as its question.

| Field | What to put in it |
|---|---|
| `case_id` | A unique name you’ll recognize in the report, such as `invoices-by-region`. Keep it stable across runs. |
| `reference_sql` | The query that supplies the expected answer. |
| `candidate_sql` | The query your agent generated. |
| `question` (optional) | The original wording. It helps you review the result and can give the search [extra hints](index.md#what-the-search-tries). |

You can keep extra fields, such as a benchmark’s `evidence` field, as metadata. If a line is invalid or an ID appears twice, fix the line named in the error before running the suite again.

??? note "What if I’m unsure about the reference?"

    Some eval sets call the reference query the **gold query**. Two optional fields let you tell reviewers how much to rely on it. Use `gold_trusted` for your assessment (`true` or `false`) and `gold_trust_basis` for the reason. If you haven’t checked the reference, leave both out. For example, a reference written for an earlier snapshot might now give a different answer.

    ```json
    {
      "gold_trusted": false,
      "gold_trust_basis": "The reference no longer reproduces the published total on this snapshot."
    }
    ```

    Add these fields to the existing case object. With `false`, the report flags the reference as a possible source of the difference. With `true`, it records your confidence. The label doesn’t change either query or decide which answer is correct. For a single pair, `sql check --gold-untrusted` flags the same concern.

??? note "How do I convert BIRD predictions?"

    [BIRD](https://bird-bench.github.io/) is a benchmark for text-to-SQL agents. This example reads a BIRD-style `dev.json` list and a `predict_dev.json` object keyed by the question’s zero-based position as a string. Each prediction starts with SQL and may include the BIRD separator followed by a database name. Check that the predictions follow the same order as the questions.

    To keep only passing cases, put one question ID per line in `ex_passing.txt`. Without that file, the script keeps every case. It writes one suite per database, such as `suites/shop.jsonl` for database `shop`.

    ```python
    import json
    from collections import defaultdict
    from pathlib import Path

    questions = json.loads(Path("dev.json").read_text(encoding="utf-8"))
    predictions = json.loads(Path("predict_dev.json").read_text(encoding="utf-8"))
    keep = Path("ex_passing.txt")
    passing = set(keep.read_text(encoding="utf-8").split()) if keep.exists() else None

    suites = defaultdict(list)
    for index, item in enumerate(questions):
        question_id = str(item.get("question_id", index))
        if passing is not None and question_id not in passing:
            continue
        db = item["db_id"]
        query = predictions[str(index)].split("\t----- bird -----\t")[0]
        suites[db].append({
            "case_id": f"{db}-{question_id}",
            "question": item["question"],
            "reference_sql": item["SQL"],
            "candidate_sql": query,
            "evidence": item.get("evidence", ""),
        })

    Path("suites").mkdir(exist_ok=True)
    for db, cases in suites.items():
        lines = (json.dumps(case, ensure_ascii=False) for case in cases)
        Path("suites", f"{db}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    ```

<span id="3-run"></span>

## Step 3. Run the audit

Run all three example questions against `example.sqlite`. The rules in `constraints.yaml` allow a missing amount, so isitright can test the question you started with.

```console
isitright sql suite --database example.sqlite \
  --cases examples/sqlite/cases.jsonl \
  --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/first-suite
```

Look for this summary near the end of the output.

```text
3 cases | 1 agreement | 2 counterexamples | 0 inconclusive | 0 unsupported
```

A **counterexample** is a set of rows on which the queries disagree. Open `artifacts/first-suite/suite_report.md` to see which two questions produced one.

<span id="4-read-the-ranking"></span>

## Step 4. Read the ranking

Look for **Cases, strongest evidence first** in `suite_report.md`. Disagreements that passed your domain rules appear above those checked only against the database structure. Cases the audit couldn’t judge come next, followed by pairs for which it found no difference.

Read the [Validity](../glossary.md#validity){.ir-term} column alongside the result. Both counterexamples here show `STRUCTURAL, DOMAIN_VALIDATED`.

- **`STRUCTURAL`** means the changed rows satisfy the database schema.
- **`DOMAIN_VALIDATED`** means your domain rules cover the change and the rows pass those rules. Here the rules allow an invoice with an unknown amount.

| Example case | What to review |
|---|---|
| `null-shortfall` | Does a blank payment mean nothing was paid? The [SQLite walkthrough](../get-started/sql.md#step-3-explain-the-difference) explains why the totals differ by 100. |
| `invoices-by-region` | Should an invoice count even when its amount is missing? |
| `equivalent` | The queries agreed on the inputs tried. Try a different input if you suspect a gap in the search. |

For the invoice count by region, open `artifacts/first-suite/cases/0002-invoices-by-region/case_report.md`. Under **Observed difference**, the reference counts **1** invoice for the north. The candidate counts **0**.

Open `counterexample.sql` in the same folder. isitright shrank the example to one row by removing records the queries didn’t need to show the difference.

| Invoice | Region | Invoice total | Amount paid |
|---|---|---:|---:|
| 4 | north | `NULL` | 40 |

The invoice exists, so `COUNT(*)` counts it. The invoice total is missing, so `COUNT(invoice_total)` skips it. The **40** in `amount_paid` tells you how much the customer has paid.

!!! note "Which answer should pass?"
    The billing team asked for the number of invoices. If records like this one are allowed, the answer is **1**. If your team wanted a count of records with a known amount, the candidate already answers that question. Clarify the question and check the reference before changing the agent.

For your own run, find the folder under `cases/` by its case ID. The number reflects the ranking. It can change on the next run. Use `suite_report.json` if you want to process the results in code.

<span id="5-make-evidence-stronger"></span>

## Step 5. Decide what to change

| What you find | What to do next |
|---|---|
| The example could occur and the candidate is wrong. | Keep the example and test the corrected query against it. |
| The reference gives the wrong answer. | [Review the finding](../onboarding/triage.md) and correct the reference before grading the agent again. |
| The changed data couldn’t occur in your system. | Add the missing rule and run the audit again. For example, require an invoice total only if every invoice in your system must have one. |
| Most findings show only `STRUCTURAL`. | Check which [domain constraints](domain-constraints.md) cover the changed fields. `DOMAIN_VALIDATED` means those rules also passed. |

## Run it on your own data

Replace `example.sqlite` with your database and `examples/sqlite/cases.jsonl` with the file you prepared. Give the run a fresh output directory. Replace the example rules with [your own rules](domain-constraints.md) or omit `--constraints`. The example rules refer specifically to the `invoices` table.

For PostgreSQL, install the [`postgres` extra](../get-started/index.md#install-from-pypi) and pass the table definitions instead of a database file. For example, if you have `schema.sql` and `suites/shop.jsonl`, this command starts a [temporary PostgreSQL server](engines.md) for the audit.

```console
isitright sql suite --engine postgres --schema schema.sql \
  --cases suites/shop.jsonl --output-dir artifacts/shop-suite
```

With only a schema, isitright generates the starting rows. It can’t tell whether the queries agreed on your original data.

??? note "Set the search budget for a larger suite"

    The search budget applies to each pair separately. By default, `--max-attempts` allows 500 attempts to find a difference. Once it finds one, `--minimization-attempts` allows another 500 attempts to simplify the example. One unsupported query won’t stop the remaining cases.

    On a typical laptop, budget roughly **0.2 seconds per case on SQLite**, **17 seconds on DuckDB** and **40 seconds on PostgreSQL** if each case uses all 500 search attempts. Time a small sample on your own machine. A case that exposes a difference early can finish much sooner.

    Use `-q` for totals and the report location or `-v` to see each case and its files.

**Large SQLite database?** isitright loads the whole database into memory. If that’s impractical, [use `sql slice`](engines.md#large-databases) once per reference query and run `sql check` on each pair with its own slice. A slice contains rows selected for one query and can leave out rows another case needs.

For DuckDB and other options, see [where queries run](index.md#choose-where-the-queries-run).

<span id="6-grow-your-eval-set"></span>

## Save a finding for your eval set

If the missing amount is a case you want to keep, export the **individual case report** for `invoices-by-region`.

```console
isitright sql export artifacts/first-suite/cases/0002-invoices-by-region/case_report.json \
  --output evals/invoices-by-region.jsonl
```

Each run appends one line to `evals/invoices-by-region.jsonl`. Export the same finding twice and you’ll have two copies. Each copy contains the rows, the original queries and the expected disagreement.

[Replaying that export](../guides/replay-and-export.md#export) checks whether the saved queries still disagree. The [next section](#test-a-fix-on-the-same-invoice) shows how to test a corrected query using `counterexample.sql` from the case folder.

## Test a fix on the same invoice

Suppose you change `COUNT(invoice_total)` to `COUNT(invoice_id)`. Every invoice has an ID, even if the amount is missing. This Python example rebuilds the one-row database from Step 4 in memory and runs the reference, the original candidate and the fix side by side.

```python
import sqlite3
from pathlib import Path

case = Path("artifacts/first-suite/cases/0002-invoices-by-region")
db = sqlite3.connect(":memory:")
try:
    db.executescript((case / "counterexample.sql").read_text(encoding="utf-8"))
    rows = db.execute("""
        SELECT region, COUNT(*), COUNT(invoice_total), COUNT(invoice_id)
        FROM invoices GROUP BY region
    """).fetchall()
    print(rows)
    assert rows == [("north", 1, 0, 1)]
finally:
    db.close()
```

For `north`, the reference returns **1**, the original returns **0** and the fix returns **1**. The fix works on the row that exposed the problem. To look for other failures, put the corrected query in `candidate_sql` in a copy of your Step 2 file and rerun Step 3 with that file and a fresh output directory.

<span id="7-gate-ci"></span>

## Use the result in CI (continuous integration)

If your build should fail when the queries disagree on data that passes your domain rules, add `--fail-on domain-counterexample` to the suite command.

```console
isitright sql suite --database example.sqlite \
  --cases examples/sqlite/cases.jsonl \
  --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/ci-suite --fail-on domain-counterexample
```

For this example, expect exit code **3**. The report is still available in `artifacts/ci-suite`.

| Exit code | What it means for this policy |
|---|---|
| `0` | At least one case was audited and no finding triggered the policy. |
| `3` | A counterexample passed the applicable domain rules and triggered the policy. |
| `4` | No case was audited. The suite was empty or every case was unsupported or inconclusive. Use `--allow-unaudited` only if that outcome is acceptable. |

If you use DuckDB to test SQL for another engine, the policy normally leaves out findings that haven’t been confirmed on the target engine. See [failure policies](../guides/ci.md) for `--fail-on-emulated`, `--fail-on any-counterexample` and other exit codes.
