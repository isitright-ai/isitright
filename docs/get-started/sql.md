# Quick start: SQL

Suppose you work for an equipment manufacturer. You ask your agent, “How much do customers owe us for last month’s invoices?” It calculates `SUM(invoice_total) - SUM(amount_paid)` and gets `130`. Your query calculates `SUM(invoice_total - amount_paid)` and also gets `130`. What if someone entered an invoice for 100 and left the payment amount blank? Would the two queries still agree?

You can find out with two rows of data. This example uses SQLite and two ready-made queries, so you can run it offline without connecting an agent.

<span id="1-create-a-database"></span>

## Step 1. Create the database

[Install isitright from the repository](index.md#the-examples-live-in-the-repository), then run the commands from its root directory. The script creates a new file called `example.sqlite`. If you already have the unchanged example database with the `invoices` table, you can reuse it.

```console
python examples/sqlite/create_database.py example.sqlite
```

The `invoices` table contains three invoices from last month. The last column below shows the balance you can calculate from each one.

| Invoice | Invoice total | Amount paid | Still owed |
|---|---:|---:|---:|
| 1 | 100 | 40 | 60 |
| 2 | 250 | 250 | 0 |
| 3 | 80 | 10 | 70 |

Your **reference query** calculates each balance first. The **candidate query**, the one you’re evaluating, adds up each column first.

```sql
-- examples/sqlite/reference.sql
SELECT SUM(invoice_total - amount_paid) FROM invoices;

-- examples/sqlite/candidate.sql
SELECT SUM(invoice_total) - SUM(amount_paid) FROM invoices;
```

The reference adds 60 + 0 + 70. The candidate subtracts 300 from 430. Both give **130**. This result on the original database is the [baseline](../glossary.md#baseline){.ir-term}.

<span id="2-audit-the-pair"></span>

## Step 2. Audit the pair

Can an invoice have a missing payment amount? The rules in `examples/sqlite/constraints.yaml` allow that. They also require any recorded amount to be at least zero.

Run `sql check` to try changes that satisfy those rules and compare the queries on each changed database. Each change is called a [mutation](../glossary.md#mutation){.ir-term}. Your original file stays intact.

```console
isitright sql check --database example.sqlite \
  --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql \
  --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/quick-start
```

Look for `Generated counterexample` in the terminal. A **counterexample** here is a database on which the two queries return different results.

!!! note "What to open"
    In `artifacts/quick-start/case_report.md`, find **Observed difference**. The reference returned **70** and the candidate returned **170**. Where did the extra 100 come from?

<span id="3-read-the-result"></span>

## Step 3. Explain the difference

Open `artifacts/quick-start/counterexample.sql`. You’ll find just two rows.

| Invoice | Invoice total | Amount paid |
|---|---:|---:|
| 3 | 80 | 10 |
| 4 | 100 | `NULL` |

isitright copied the first invoice and left the amount paid unknown (`NULL`) in the copy. That gave it four rows. It then removed the two rows it could do without and checked that the queries still disagreed. Compare the two results on these remaining rows.

- **Reference, 70.** On invoice 4, `100 - NULL` gives `NULL`. SQLite’s `SUM` skips that result, leaving just 80 − 10.
- **Candidate, 170.** The first `SUM` includes both invoice totals, 80 + 100. The second `SUM` skips the missing payment, so it subtracts only 10.

Which total would you want on a report? If the report should include only invoices with both amounts known, the reference gives the answer you want. If a blank means no payment was made, you’d expect 170 here. If your team hasn’t agreed on what a blank means, you’ve found a question to settle before grading the agent.

### What did the audit check?

The technical details in `case_report.md` help you decide whether this example belongs in your eval.

| Report field | What it tells you in this run |
|---|---|
| Divergence status | `COUNTEREXAMPLE_FOUND` means the queries disagreed on a database isitright tested. |
| [Validity](../glossary.md#validity){.ir-term} | `STRUCTURAL, DOMAIN_VALIDATED` means the database passed SQLite’s checks and the supplied rules. Those rules [cover the change](../sql/domain-constraints.md#which-rules-cover-a-change). |
| Execution [fidelity](../glossary.md#fidelity){.ir-term} | `NATIVE_ISOLATED` means SQLite ran the queries on an isolated copy. |
| Review classification | `UNDETERMINED` leaves the choice of the right answer to you. |

If a blank payment is impossible in your data, [add that constraint](../sql/domain-constraints.md) and run the audit again in a fresh output directory.

<span id="4-replay-and-export"></span>

## Step 4. Replay and export

A [replay](../glossary.md#replay){.ir-term} checks whether the same two rows still produce both reported results. Give it the JSON report from Step 2.

```console
isitright sql replay artifacts/quick-start/case_report.json
```

Look for `Reproduced both query outputs`. Replay uses the saved rows, so it can reproduce the difference without searching for it again.

If this case is worth keeping, export it for your [eval suite](../guides/replay-and-export.md#what-to-do-with-an-exported-case).

```console
isitright sql export artifacts/quick-start/case_report.json --output evals/generated.jsonl
```

For this report, each export appends one line to `evals/generated.jsonl`. It contains the data, the queries and the expected disagreement. Once you’ve decided which answer is right, you can use these rows to test future queries.

<span id="5-audit-a-suite"></span>

## Try several questions

A **suite** lets you audit several query pairs against the same starting database. The input file `examples/sqlite/cases.jsonl` has one JSON object per line. Here’s the first case, with line breaks added for readability. It describes the pair you just tried.

```json
{
  "case_id": "null-shortfall",
  "question": "What’s the total outstanding balance across all regions?",
  "reference_sql": "SELECT SUM(invoice_total - amount_paid) FROM invoices",
  "candidate_sql": "SELECT SUM(invoice_total) - SUM(amount_paid) FROM invoices"
}
```

Use that file as the input to `sql suite`. The exported finding from Step 4 has a different format.

```console
isitright sql suite --database example.sqlite \
  --cases examples/sqlite/cases.jsonl \
  --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/quick-start-suite
```

```text
3 cases | 1 agreement | 2 counterexamples | 0 inconclusive | 0 unsupported
```

Open `artifacts/quick-start-suite/suite_report.md`. The report puts counterexamples that passed the domain rules first. Here they’re `null-shortfall` and `invoices-by-region`. For the third pair, isitright found no difference within its default budget of 500 candidate databases. Other inputs could still reveal one.

<span id="6-the-same-from-python"></span>

## Run the same pair from Python

If you already run evals in Python, you can inspect the finding directly. Run this from the repository root after Step 1.

```python
from pathlib import Path

from isitright import check

examples = Path("examples/sqlite")
report = check(
    engine="sqlite",
    database="example.sqlite",
    reference_sql=(examples / "reference.sql").read_text(encoding="utf-8"),
    candidate_sql=(examples / "candidate.sql").read_text(encoding="utf-8"),
    constraints_file=examples / "constraints.yaml",
)
print(report.divergence_status, report.headline)
```

For this example, you’ll see the same finding as in Step 2.

```text
COUNTEREXAMPLE_FOUND Generated counterexample: queries diverge after a missing mutation
```

## Next

- [Audit your own suite](../sql/audit-a-suite.md) or [draft the input files with a language model](../onboarding/sql.md).
- [Choose an engine](../sql/engines.md) if you use PostgreSQL or a larger database.
- [Read the evidence guide](../concepts/evidence.md) to interpret other outcomes.
