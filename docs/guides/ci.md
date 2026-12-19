# Use in CI

isitright can fail a build when an audit finds evidence strong enough to act on. The default policy
never fails.

## Policies

| Pack | Flag | Fails (exit code 3) when |
|---|---|---|
| SQL | `--fail-on domain-counterexample` | A counterexample finding of a [`COUNTEREXAMPLE_FOUND`](../concepts/evidence.md#divergence_status) case is itself [`DOMAIN_VALIDATED`](../concepts/validity-and-fidelity.md#validity-tiers), whatever the case's other worlds were |
| SQL | `--fail-on any-counterexample` | Any `COUNTEREXAMPLE_FOUND` |
| Agents | `--fail-on invariant-violation` | A finding graded `RATE_INCREASE` involves an invariant violation |
| Agents | `--fail-on any-finding` | A finding graded `RATE_INCREASE` (the same as `rate-increase`) |
| Agents, research, data (live) | `--fail-on rate-increase` | A paired test decided a higher failure rate: status `COUNTEREXAMPLE_FOUND` (research also accepts `any-counterexample`, which means the same for a live agent) |
| Agents, research, data (live) | `--fail-on observed-failure` | Also a failure observed on a world that ran and was not found invalid, with no rate decision: status `OBSERVED_FAILURE` |
| All | `--fail-on none` (default) | Never |
| SQL | `--fail-on-emulated` | Also counts an emulated counterexample that no native engine verified (see [below](#emulated-findings)) |

`domain-counterexample` can only act on findings whose world is [`DOMAIN_VALIDATED`](../concepts/validity-and-fidelity.md#what-covers-a-change), which needs rules that cover what changed. When counterexamples were found and none is, or no assessed world is, the command prints a `WARNING` to standard error, keeps your policy and its exit code, and suggests `any-counterexample`. It applies to `sql check`, `sql suite` and the data and research commands.

An **emulated** SQL finding that no native run verified is left out of `--fail-on` by default, and a
note says how many were held back. `--fail-on-emulated` counts it for the policy you chose: it adds
findings to what a policy counts and does not switch a policy on, so `--fail-on none` still never
fails. A finding that PostgreSQL confirmed (`verified_on: NATIVE_ISOLATED`) counts without the flag.
A divergence that does not reproduce natively is an emulation artifact and does not count.

How a finding becomes verified depends on the dialect. For PostgreSQL SQL run on DuckDB,
`--verify-native` (the default) re-executes it on PostgreSQL; `--no-verify-native` turns that off,
and those findings stay unverified, so they are left out by default and counted with
`--fail-on-emulated`. For BigQuery, Trino and Presto SQL, verification is `--confirm`, a separate
path: a finding it confirms counts without the flag, and one it does not stays unverified.

The summary lines put each emulated finding in one of three states: confirmed on the native engine;
checked there, where the native engine disagrees in a different way (not confirmed); or not
confirmed. "Not confirmed" is every finding with no native result, whatever the reason (no native
host, verification turned off, a timeout, a failed comparison): the report records them all as not
verified, and the summary does not say whether the native engine was reached.

### Live-agent gates

**The default is `--fail-on none`.** Completing an audit never fails CI just because it found evidence.
A rate-based gate is something you choose.

A live-agent finding has one of two grades. `RATE_INCREASE`: a paired sequential test decided that the world
fails more often than the baseline. `OBSERVED_FAILURE`: a judged run failed on a mutated world that ran and was
not found invalid, and no test decided a higher rate. Both are shown in the report. The gates keep them apart:

| Choose | When | Fails (exit 3) on |
|---|---|---|
| `--fail-on rate-increase` (recommended for generated-world CI) | You want a build to fail only on a supported change in the failure rate | A decided `RATE_INCREASE`. One failed run of an agent that fails at random does not break the build |
| `--fail-on observed-failure` (stricter) | Zero tolerance, or a fixed regression set that must never fail | Any finding, an observation included |
| `--fail-on any-finding`, `--fail-on invariant-violation` (agents), `--fail-on any-counterexample` (research) | As before 0.9 | Only a rate increase (an observation never trips them); `invariant-violation` narrows it to findings that involve an invariant |
| `--fail-on none` (default) | | Never |

`agents run`, `research check` and `data audit` take these options. A world marked `NOT_ASSESSED` was not
validated (a fixed world without a validator): a gate on it rests on the world as run, and the report says so.
### One policy for equivalent evidence

Each pack keeps its own spellings, and every spelling that existed before 0.9 still works. They map to
the same three kinds of evidence:

| Evidence | SQL (`sql check`, `sql suite`) | Agents (`agents run`) | Research, data (live) |
|---|---|---|---|
| A counterexample that is not a rate statement (frozen SQL, a deterministic subject) | `any-counterexample` | `any-finding` (any finding that is not an observation) | `any-counterexample`, `observed-failure` |
| A decided rate increase | not applicable | `any-finding`, `rate-increase` | `rate-increase`, `any-counterexample`, `observed-failure` |
| A failure observed with no rate decision | not applicable | `observed-failure` | `observed-failure` |
| A counterexample in a domain-validated world | `domain-counterexample` | not applicable (`invariant-violation` narrows by the kind of oracle, not by a validity tier) | `domain-counterexample` |

`data check` (recorded programs) has no `--fail-on`: it reports every disagreement and exits `0`,
`4` or `2` as described below.

## Runs that audited nothing

A green job must not mean that nothing was tried. When **no case was audited**, `sql check`, `sql suite`,
`research check`, `data check` and `data audit` exit with code `4` and print why on standard error. No case
was audited when every case is `UNSUPPORTED` or `INCONCLUSIVE`, or there are no cases. A suite with one
audited case and one unsupported case keeps its policy result: the report counts the unsupported one.

The code `4` applies whatever `--fail-on` says, `none` included. Pass `--allow-unaudited` to suppress
it and apply the failure policy instead (`0`, or `3` when it triggered), for example when a suite is
expected to contain only cases that cannot be audited yet. It does not bring back the exits of
earlier versions: an `INCONCLUSIVE` check on PostgreSQL or DuckDB no longer exits `1`, and an
unsupported query on those engines no longer exits `2` with no report.

`sql check` on any engine returns an `UNSUPPORTED` report for a query it cannot audit (a volatile
function such as `random()`, or SQL outside the supported subset), so the same query gives the same
result on SQLite, PostgreSQL, DuckDB and the warehouse dialects. A missing file, an unreadable
database or an invalid option is still invalid input (`2`).

`agents run` keeps its own exits: `2` when no valid world exists (`UNSUPPORTED`) and `1` when the
audit is `INCONCLUSIVE`. Neither can be mistaken for a clean run.

## Emulated findings

An emulated SQL finding that no native engine verified is left out of `--fail-on` by default, because
it may be an artifact of the emulation. When a policy other than `none` held such findings back, the
command prints a note with their number. `--fail-on-emulated` (`sql check`, `sql suite`) counts them
like native findings, for the policy you chose: with a policy that would count a native finding of
that kind the exit code is `3`, and with `--fail-on none` it stays `0`. Only SQL has emulated
findings.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Completed, and the policy (default `none`) did not trigger |
| `1` | Internal error; a replay that did not reproduce; `INCONCLUSIVE` from `agents run` |
| `2` | Invalid input, including no valid world in `agents run`, or `--max-money` with an agent that reports no cost |
| `3` | The opt-in `--fail-on` policy triggered |
| `4` | No case was audited (every case `UNSUPPORTED` or `INCONCLUSIVE`, or no cases), unless `--allow-unaudited` |

By pack and status of the case (`--fail-on none` unless stated; "hit" is evidence the chosen policy counts):

| Status | `sql check` and `sql suite` | `research check`, `data audit` | `data check` | `agents run` |
|---|---|---|---|---|
| `NOT_FOUND_WITHIN_BUDGET` | `0` | `0` | `0` | `0` |
| Counterexample the chosen policy counts | `3` | `3` | no policy: `0` | `3` |
| Decided rate increase (live packs) | not applicable | `3` under `rate-increase`, `any-counterexample`, `observed-failure` | not applicable | `3` under `any-finding`, `rate-increase`, `observed-failure` |
| `OBSERVED_FAILURE` only (no rate decision) | not applicable | `0` under `rate-increase` and `any-counterexample`; `3` under `observed-failure` | not applicable | `0` under `any-finding` and `rate-increase`; `3` under `observed-failure` |
| Counterexample, emulated and unverified | `0` and a note under a policy that would count it; `3` when `--fail-on-emulated` is also given; `0` under `--fail-on none` in both cases | not applicable | not applicable | not applicable |
| `UNSUPPORTED` only | `4` | `4` | `4` | `2` |
| `INCONCLUSIVE` only | `4` | `4` | `4` | `1` |
| A suite with at least one audited case | the policy's `0` or `3` | not applicable | `0` | not applicable |

## SQL suite on every change

```yaml
name: sql-audit
on: [pull_request]
jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.12"}
      - run: pip install isitright
      - run: >
          isitright sql suite --database data/shop.sqlite --cases evals/shop.jsonl
          --constraints rules/shop.yaml --output-dir artifacts/sql-audit
          --fail-on domain-counterexample -q
      - if: always()
        uses: actions/upload-artifact@v4
        with: {name: sql-audit, path: artifacts/sql-audit}
```

!!! warning "Reports and agent logs can hold secrets"
    An `agents run` output directory holds `agent.log` (the agent's stdout and stderr) and the
    recorded traces for every run. The agent command receives the variables you name with
    `--pass-env` (such as an API key), so a log can contain tokens the agent printed or a tool echoed. Do not upload that directory as a public or
    widely readable artifact without checking it, and prefer uploading `report.md` and `report.json`.

Upload the report directory whether or not the job fails, so a reviewer can open `suite_report.md`
and [replay](replay-and-export.md) the counterexample.

## Live agents in CI

A live-agent audit costs money and is noisy. If you run one in CI:

- set `--max-money`, `--max-runs` and `--max-seconds` so a bad day cannot run away (since 0.9 the default run
  stopping rule waits for 10% of the ranked worlds, so a quiet search goes on longer than before and costs more
  runs unless these are set);
- use `--worlds fixed` or a pinned list of `--world` ids for a stable regression check, and
  generated worlds on a schedule rather than on every pull request;
- prefer `--fail-on rate-increase` for generated worlds: it needs a paired test. For a pinned list of
  worlds that must never fail, `--fail-on observed-failure` is the stricter gate. `invariant-violation`
  narrows the rate-increase gate to findings that involve an invariant.

Replay exported [eval cases](replay-and-export.md#export) offline in CI instead: `rerun_eval_case` calls no agent and costs nothing.
