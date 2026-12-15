# Publish an audit record

An audit report holds your eval set: queries, schemas, data, questions, case ids, error messages.
It is not something to commit to a public repository. An **audit record** is the part you can
publish: how many cases isitright audited and what it found, in numbers, plus a digest that lets you
prove later which audit the numbers came from.

Every audit writes one, next to its full report, for every pack (`sql check`, `sql suite`,
`agents run`, `data check`, `data audit`, `research check`):

| File | What it is | Commit it? |
| --- | --- | --- |
| `audit-record.json` | The record, as data | Yes |
| `audit-record.md` | The same, as a page a reader can follow without knowing the project | Yes |
| `audit-record.salt` | The secret that checks the digest | **No** |

The full report and the salt stay private, in the output directory of the audit.

## What it says

```text
isitright audit record

On 2026-12-15, isitright (the version) audited 100 cases of an eval set (sql, suite). The cases are not
published.

No counterexample was found in 91.0% of the cases (91 of 100). That is not proof that those cases
are correct: the search is bounded.
```

The percentage is a share of cases in which the search found no counterexample. It is not a pass
rate, and the record never calls it one. Each outcome is explained in the page:

| Outcome | Meaning |
| --- | --- |
| No counterexample found | isitright searched and found no situation in which the case breaks. The search is bounded, so this is not proof |
| Counterexample found | isitright built a situation (a database state, or an environment for an agent) in which the case breaks |
| Observed failure | A run of an agent failed in a changed environment, but no counterexample was established |
| No verdict | isitright could not settle the case, for example because the query is ambiguous, a run timed out, or the case depends on something isitright could not pin down |
| Not supported | The case uses something isitright cannot run yet |

Besides the counts the record has the date, the isitright and report-schema versions, the pack, the
engine (SQL), the comparison settings the cases share (for example `numeric_policy = by_value`), the
fewest and most attempts a case took, and the digest.

## What it does not say

Not recorded: case ids, questions, queries, programs and agent code, table and column names, data
and worlds, the outcome of any single case, findings, headlines and error messages, the random seed,
and paths and the names of databases and files. This is a property of the model, not of a filter:
every field is a number, a fixed word, a version, a date, a short list of settings or a digest, and
the model refuses any other field (`schemas/audit-record-1.schema.json`). A test fills an audit with
marker strings and fails if one reaches a record.

What a reader can still learn: how many cases there are, the share in each outcome, the version
and the settings. The record cannot be used to repeat the audit.

## Put it in the repository of an eval set

```console
isitright record publish out/ .isitright
```

copies `audit-record.json` and `audit-record.md` from the audit's output directory `out/` into
`.isitright/`, and never the salt (it refuses a destination that already holds one). Add `*.salt` and
the output directory to `.gitignore`, then commit `.isitright/`.

## Check a record

Whoever holds the full report and the salt can confirm that a record describes that report:

```console
isitright record verify .isitright/audit-record.json out/suite_report.json --salt-file out/audit-record.salt
```

It recomputes the counts, the settings and the digest from the report and says what differs
(exit code 1), or that the record describes the report (exit code 0). The digest is a keyed hash
(HMAC-SHA-256) of every audited case's id, task and inputs. Without the salt nobody can recompute it,
so nobody can confirm a guess of your eval set, not even from a public benchmark, and nobody can
use the digest to look for the set. With the salt and the report, an auditor you trust can.

!!! warning "What this does not protect against"
    A record is not signed. Anyone can edit the JSON file in a repository; the edit shows in the
    version history, and `record verify` shows it to anyone who has the report and the salt. A salt
    that leaks lets someone who also holds a guess of the set confirm it. Keep the salt as you keep
    any secret, and use a new audit (a new salt) if it is exposed.
