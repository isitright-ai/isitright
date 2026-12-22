# Domain constraints

Without domain rules, isitright knows only what the schema says. A counterexample then reaches the
[`STRUCTURAL`](../concepts/validity-and-fidelity.md#validity-tiers) tier: keys, types, references and engine constraints hold. A reviewer can still say
"that row could never exist". Domain constraints are how you say what could never exist, so that
counterexamples reach `DOMAIN_VALIDATED` and absurd worlds are rejected before they run.

A counterexample reaches `DOMAIN_VALIDATED` only when your rules [cover what it changed](#which-rules-cover-a-change).

## Format

A JSON Schema document (Draft 2020-12), in YAML or JSON, describing the database as a snapshot:
one property per table, each an array of row objects.

```yaml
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

Pass it with `--constraints rules.yaml` (or `constraints=` / `constraints_file=` in Python).

How it is used:

- The **whole document is enforced** as a check on every generated state, and again at every
  [minimization](../concepts/minimization-and-replay.md) step.
- Simple per-column keywords (`type`, `minimum`, `maximum`, `enum`, nullability) also **steer
  generation** toward their edges.
- Anything the generator cannot use is listed in the report as a check-only rule under "Rules
  generation could not use". The check still applies, but a rule that is hard to satisfy will cause
  more rejected candidates (see `search.rejected`).

SQL `CHECK` constraints in your DDL are enforced by the engine, and the simple forms (`col IN
(...)`, `col >= number`) also guide generation. Put a rule in DDL when the database enforces it, and
in the constraints file when it is a convention the data follows.

## Which rules cover a change

These keywords constrain the values a column can hold, so they cover changes to that column.

- `minimum`, `maximum`, `enum`, `const`, `pattern`, `x-unique`
- on a text column, `minLength` (above 0) and `maxLength`
- on a numeric column, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`

A new row is covered only when every one of its columns is. A removed row is covered when any column of its table is, or the table has `minItems` (above 0) or `maxItems`; those two never cover a change to a column. Rows that minimization removed count too. You do not need rules for tables the queries never read: when a finding has the tier, minimization leaves rows of tables without a rule in place rather than lose it, so its reproducer can be larger.

Other keywords (`type`, `required`, `format`, which is not checked, annotations) cover nothing. An empty file, or a file with only such keywords, gives no finding the tier. A finding without it names the columns nothing covered:

```text
invoices.amount_paid changed with no declared rule over its content: STRUCTURAL only, not DOMAIN_VALIDATED
```

For rules a script generated and nobody reviewed, add `x-status: proposed` at the top of the file. They are enforced and never give the tier.

The case report says what it can establish. With no constraints file and no validator, it says no domain rule was supplied. When a file or a validator was supplied, a changed world passed it and the declared rules do not cover all the changes (a partial file, a proposed file, a validator without `reads`), it says the evidence passed the supplied checks, names the columns nothing covered and asks you to check whether those values can occur. When declared rules cover the changes, it says so and the finding is `DOMAIN_VALIDATED`. Where there is no validated change to speak of, such as a difference on your original data or a case with no finding, it says only that domain checks were supplied and coverage of the evidence was not established.

## What to write

Write rules the business **guarantees**, not rules the sample data happens to satisfy.

| Write | Do not write |
|---|---|
| `invoice_total >= 0` when the system forbids negatives | `amount_paid` is never NULL, because your 300 sample rows have none |
| An enum for a status column | A narrow range copied from the min and max of today's data |
| A format that an upstream system enforces | A rule that mirrors the query under test |

!!! warning "Over-constraining hides the bugs you are looking for"
    Observing that a column has no NULLs in your data does not make NULL impossible. A rule made from
    sample data will reject exactly the NULL, duplicate or boundary worlds that reveal fragile
    queries. If you are not sure the system guarantees it, leave it out. A `STRUCTURAL` counterexample
    that a domain expert dismisses costs a minute; a missing counterexample costs a wrong answer in
    production.

Rules that mined data *suggests* are a good source of questions for the people who own the data, not
a source of constraints.

## Rules that span rows or tables

A per-column JSON Schema cannot express "payments sum to the order total". For rules that cross
rows or tables, pass a trusted validator in Python:

```python
from isitright import check
from isitright.packs.sql.validation import (
    CandidateStateView,
    ValidationFinding,
    ValidatorResult,
    ValidatorStatus,
)


class PaymentWithinInvoiceTotal:
    name = "payment-within-invoice-total"

    def __call__(self, state: CandidateStateView) -> ValidatorResult:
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


report = check(
    database="example.sqlite",
    reference_sql=ref,
    candidate_sql=cand,
    validator=PaymentWithinInvoiceTotal(),
)
```

`state.rows(table)` yields one mapping per row. Each value is a `CanonicalValue`; read the Python
value from `.value`, which is `None` for SQL NULL. `state.engine` and `state.table_names()` are also
available.

A validator covers only the columns it says it reads, since isitright cannot look inside it. Give the
class a `reads` attribute to let it count toward `DOMAIN_VALIDATED`:

```python
class PaymentWithinInvoiceTotal:
    name = "payment-within-invoice-total"
    reads = ("invoices.invoice_total", "invoices.amount_paid")
```

Without `reads` it still rejects worlds and gives no tier. A name the database does not have is an input error.

A validator is arbitrary Python that runs on every candidate, so load it only from code you trust.
It is check-only: it rejects worlds but cannot steer generation, so a tight validator wastes budget
on rejected candidates (see `search.rejected`). If it raises an exception, or returns
`INDETERMINATE`, every candidate is rejected and the case reports that no generated state satisfied
the rules. The Python API is for validators; the CLI takes only a constraints file.

## Uniqueness without a key

A table in a data warehouse often has no primary key, but a column can still be an identifier. Declare it with
`x-unique`, a list of column groups on the table or `true` on a column. Without it the search may build
two rows with the same value, which the domain may forbid (see
[BigQuery and Presto/Trino](data-warehouses.md#why-declaring-uniqueness-matters)).

```yaml
properties:
  orders:
    x-unique: [[order_id], [customer, day]]
    items:
      properties:
        order_id: {x-unique: true}      # same as listing [order_id] above
```

A unique rule is a domain rule: it lifts a finding that needs duplicates out of the
`STRUCTURAL` tier only when the rule holds in your data. A rule that does not hold in your data
hides a real bug: the search never builds the world that shows it, and nothing in the report says
a finding was excluded.

## Check your rules

Run the audit and read the "Validation checks" and "Rules generation could not use" sections of
`case_report.md`. Then read the counterexample's world. If a domain expert says it is possible,
the tier means something. If not, add the missing rule and rerun.

For help drafting the file, see [SQL setup with an LLM](../onboarding/sql.md).
