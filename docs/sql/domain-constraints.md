# Domain constraints

Suppose the billing system accepts an invoice before it records a payment. A missing payment is possible. A negative payment is impossible if the system records refunds separately and rejects negative amounts.

Tell isitright which changes are allowed with a **domain constraint**. The audit checks each changed database against your rules before running the queries. The report also tells you how much of the example those rules cover.

<span id="format"></span>

## Write a constraints file

Try the invoices example from the repository root. The reference query adds individual balances. The agent adds the invoice totals and subtracts the payments. Both return 130 on the original rows.

```console
python examples/sqlite/create_database.py invoices.sqlite
isitright sql check --database invoices.sqlite --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql --constraints examples/sqlite/constraints.yaml \
  --output-dir artifacts/covered
```

The constraints file describes the database as a collection of tables. Each table contains an array of rows. You can use YAML or JSON.

```yaml title="examples/sqlite/constraints.yaml"
$schema: https://json-schema.org/draft/2020-12/schema
type: object
required: [invoices]
properties:
  invoices:
    type: array
    items:
      type: object
      required: [invoice_id, region]
      properties:
        invoice_id: {type: integer, minimum: 1}
        region: {type: string, enum: [north, south, east, west]}
        invoice_total: {type: [number, "null"], minimum: 0}
        amount_paid: {type: [number, "null"], minimum: 0}
```

The last two lines allow a number or `NULL`. The minimum applies to numbers, so zero is valid. Quote `"null"` so YAML reads it as a type name. In Python, pass the document as `constraints=` or the path as `constraints_file=`.

## Which rules cover a change

Open `artifacts/covered/case_report.md`. In this run, isitright shrank the example to two invoices.

| Invoice total | Amount paid | Balance counted by the reference |
|---:|---:|---:|
| 80 | 10 | 70 |
| 100 | `NULL` | Omitted because the subtraction returns `NULL` |

The agent counts the second invoice’s 100 in its total. It returns 170. The reference returns 70. Now copy the YAML to `partial.yaml` and delete just the last line, the rule for `amount_paid`. Run the same pair again.

```console
isitright sql check --database invoices.sqlite --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql --constraints partial.yaml --output-dir artifacts/partial
```

Compare **Validity** in the two reports. The answers stayed the same in these runs. The evidence about the data changed.

| File | Validity | What you can conclude |
|---|---|---|
| Full file | `STRUCTURAL, DOMAIN_VALIDATED` | The database accepted the rows, and reviewed rules covered every change. |
| Without the payment rule | `STRUCTURAL` | The database accepted the rows. You still need to decide whether a missing payment can occur. |

[Validity](../glossary.md#validity){.ir-term} depends on the rules you supplied. Even the full file can’t tell you how billing should treat an unknown payment.

??? note "Which keywords count toward coverage?"

    | Change | What covers it |
    |---|---|
    | Change a value | A rule on that column such as `minimum`, `maximum`, `enum`, `const`, `pattern` or `x-unique` |
    | Change text | Also `minLength` above zero or `maxLength` |
    | Change a number | Also `exclusiveMinimum`, `exclusiveMaximum` or `multipleOf` |
    | Add a row | Coverage for every column in the row |
    | Remove a row | Coverage for any column in the table, or a table rule of `minItems` above zero or `maxItems` |

    Row counts alone don’t cover edits to values. Neither do `type`, `required` or annotations. isitright doesn’t check `format`. A file with no qualifying rules can’t earn `DOMAIN_VALIDATED`.

    Rows removed while [shrinking the example](../concepts/minimization-and-replay.md) count too. To preserve coverage, isitright may keep extra rows in tables without rules, even if the queries never read them.

The case report says what it can establish. With no constraints file and no validator, it says no domain rule was supplied. When a file or a validator was supplied, a changed world passed it and the declared rules do not cover all the changes (a partial file, a proposed file, a validator without `reads`), it says the evidence passed the supplied checks, names the columns nothing covered and asks you to check whether those values can occur. When declared rules cover the changes, it says so and the finding is `DOMAIN_VALIDATED`. Where there is no validated change to speak of, such as a difference on your original data or a case with no finding, it says only that domain checks were supplied and coverage of the evidence was not established.

## What to write

A rule that does not hold in your data hides a real bug when it excludes the only example that exposes it. Check what enforces each rule.

| Evidence | Decision |
|---|---|
| The database rejects negative totals | Keep the `CHECK` in the table definition. |
| The billing application accepts exactly four regions | List all four in an `enum`, even if the sample contains only two. |
| Every sample invoice has a payment | Leave `NULL` possible until you know what happens to new invoices. |

If you [draft rules with an AI assistant](../onboarding/sql.md), put `x-status: proposed` at the top level until you review them. Proposed rules filter the search immediately but can’t earn `DOMAIN_VALIDATED`.

## Rules that span rows or tables

For a rule that compares values, use a Python validator. For example, suppose the system rejects overpayments. This validator compares two columns on each invoice. You can also read other rows or tables to check whether payments add up to an order total.

```python
from pathlib import Path

from isitright import check
from isitright.packs.sql.validation import (
    CandidateStateView,
    ValidationFinding,
    ValidatorResult,
    ValidatorStatus,
)


class PaymentWithinInvoiceTotal:
    name = "payment-within-invoice-total"

    reads = ("invoices.invoice_total", "invoices.amount_paid")

    def __call__(self, state: CandidateStateView) -> ValidatorResult:
        """Check each invoice in the candidate state for overpayment."""
        findings = [
            ValidationFinding(
                rule_id="payment_le_invoice_total",
                message=f"invoice {row['invoice_id'].value}: payment exceeds invoice total",
            )
            for row in state.rows("invoices")
            if row["invoice_total"].value is not None
            and row["amount_paid"].value is not None
            and row["amount_paid"].value > row["invoice_total"].value
        ]
        return ValidatorResult(
            validator_name=self.name,
            status=ValidatorStatus.INVALID if findings else ValidatorStatus.VALID,
            checked_rules=["payment_le_invoice_total"],
            findings=findings,
        )


inputs = Path("examples/sqlite")
report = check(
    database="invoices.sqlite",
    reference_sql=(inputs / "reference.sql").read_text(),
    candidate_sql=(inputs / "candidate.sql").read_text(),
    validator=PaymentWithinInvoiceTotal(),
)
```

`state.rows(table)` gives you a mapping for each row. Read each cell’s Python value with `.value`. SQL `NULL` becomes `None`. Use `state.engine` and `state.table_names()` to inspect the database.

List the columns the rule checks in `reads`. Without that declaration the validator still rejects invalid data but contributes no coverage. An unknown column causes an input error.

Validators run your Python code on each candidate. Use trusted code. If a validator always raises an exception or returns `INDETERMINATE`, no candidate passes. The CLI accepts constraints files. Use the Python API for validators.

## Uniqueness without a key

A data warehouse may store orders without enforcing a primary key. If the source guarantees a unique order ID, declare it so the search can’t invent duplicates. Here the business also limits each customer to one order per day.

```yaml
properties:
  orders:
    x-unique: [[order_id], [customer, day]]
```

Each inner list is one rule. You can also put `x-unique: true` on a single column. [Compare two runs with and without uniqueness](data-warehouses.md#why-declaring-uniqueness-matters) before deciding whether a duplicate is a valid example.

## Check your rules

1. Read **Validation checks** in `case_report.md` and inspect the rows in `counterexample.sql`. Could your system produce them?
2. Look for **Rules generation could not use**. Simple bounds, types, allowed values, nullability and simple SQL checks such as `amount >= 0` help isitright choose values. Other rules and Python validators can reject a candidate only after it’s generated.
3. Check `search.rejected` in `case_report.json`. If many attempts were rejected, look for conflicting rules or a narrow set of allowed values. The same rules apply as isitright shrinks a finding.
