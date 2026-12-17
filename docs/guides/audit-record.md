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
engine (SQL), the shared comparison settings, the fewest and most attempts a case took, and the
digest. The attempts are the attempts that were made, not the budget that was configured. The
settings are shared settings only: a setting that the cases do not all share is not listed, and a
setting that is not listed is not "disabled", "irrelevant" or "at its default": it is unknown. When the
engine is DuckDB, the evidence is emulated: DuckDB runs other databases as an emulation, so a
counterexample found there is not confirmed on the real engine.

## What it does not say

Not recorded: case ids, questions, queries, programs and agent code, table and column names, data
and worlds, findings, headlines and error messages, the random seed, and paths and the names of
databases and files. This is a property of the model, not of a filter: every field is a number, a
fixed word, a version, a date, a short list of settings from a closed list, or a digest, and the
model refuses any other field or value (`schemas/audit-record-1.schema.json`). A test fills an audit
with marker strings and fails if one reaches a record.

The record contains no explicit per-case outcomes. However, aggregate counts may reveal individual
outcomes when combined with other information about the suite. For example, a suite of one case, or a
count that someone can match against a public benchmark, says what happened to those cases. The record
cannot be used to repeat the audit. Publish it only when the counts and the number of cases may be
public.

## Put it in the repository of an eval set

```console
isitright record publish out/ .isitright
```

reads `audit-record.json` from the audit's output directory `out/`, checks that it is a valid record,
and writes the validated record and a Markdown page generated from it into `.isitright/`. It never
copies a file as it is, never writes the salt (it refuses a destination that already holds one), and
refuses a record that has any field or value outside the model. Add `audit-record.salt` and the output
directory to `.gitignore` (isitright's own `.gitignore` already lists the salt), then commit
`.isitright/`.

The salt is created with owner-only permissions where the system supports them. Windows does not apply
POSIX file modes, so the owner-only setting does not apply there: keep the output directory in a folder only you
can read.

## Check a record

Whoever holds the full report and the salt can confirm that a record describes that report:

```console
isitright record verify .isitright/audit-record.json out/suite_report.json --salt-file out/audit-record.salt
```

It recomputes the counts, the settings and the digest from the report and says what differs
(exit code 1), or that the record describes the report (exit code 0). The digest is a keyed hash
(HMAC-SHA-256) of every audited case's id, task and inputs. A match proves that the record was made from
that report, with that secret key (the salt). It does not prove that the audit was run honestly, that the eval set is any
good, or who made the record. Without the salt nobody can recompute the digest, so nobody can confirm a
guess of your eval set, not even from a public benchmark, and nobody can use the digest to look for the
set. With the salt and the report, an auditor you trust can.

Verification needs the full JSON report. With `--format markdown`, isitright writes the Markdown report
only and the record says so on the command line: the audit is recorded, but it cannot be verified later
unless you also keep the JSON report. isitright does not write an extra private JSON file for that case.

!!! warning "What this does not protect against"
    A record is not signed. Anyone can edit the JSON file in a repository; the edit shows in the
    version history, and `record verify` shows it to anyone who has the report and the salt. The record
    gives the day it was made, not the time, so it cannot order two audits made on one day. A salt that
    leaks lets someone who also holds a guess of the set confirm it. Keep the salt as you keep any
    secret, and use a new audit (a new salt) if it is exposed.
