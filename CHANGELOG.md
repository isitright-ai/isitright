# Changelog

All notable changes are documented here. The project follows semantic versioning.
Versions before 1.0 may break the API, the CLI and the report schema.

## 0.9.0.dev0 - Evidence integrity and hardening

Evidence integrity. 0.9.0 moves the report schema to 0.9. Changes are listed by package.

### N13: scope and limits, and a clearer SQL validity message

- The description changes to "Stress-test agent evals: Does your eval case still pass when the data changes?" in the README, the documentation home page, `llms.txt`, the package metadata and the command-line help.
- New page, [what an audit shows and what it does not](docs/limits.md): what each pack changes and leaves untouched, what a clean run establishes, that detection and false-positive rates are not measured, what the scorer and citation checks do not cover, how the agents pack compares writes (the normalized final state and the sorted collection of successful, non-ignored writes must both match the reference, so different writes are a disagreement even when the state matches; unchanged behavior), and how an inconclusive support check after a removal differs from an agent failure. The research pack's stated assumption about `DOMAIN_VALIDATED` now says the rules passed and cover the changed content. Every Markdown report (SQL case and suite, agents, data, research) ends with a link to it.
- The replay and export guide says how to hold out exported cases and audit again with a different `--seed`. The about page no longer says domain-validated means "passed the rules provided".
- SQL reports: a finding with only the `STRUCTURAL` tier no longer says "No domain rule was supplied" when a constraints file or a validator was supplied. When a mutated world passed them and the declared rules do not cover all the changes, `case_report.md` says so, names the uncovered columns and asks you to check whether those values can occur; the console summary says "the supplied checks passed, but declared domain rules do not cover all the changes". Where there is no validated change (a difference on the original data, or no finding), coverage of the evidence is reported as not established. The wording for no rules at all, and for a covered change, is unchanged. The validation rules, tier definitions, exit codes and existing field names are unchanged. `extensions.sql.validator` records the name and `reads` of a supplied validator, or `null`; in an older report a recorded `validator:` rule shows that one was supplied.
- SQL: a case that is `INCONCLUSIVE` because the comparison on the original data could not be made (a query that fails, an ambiguous comparison) now records what validating that data found, `INVALID`, `INDETERMINATE` or its tiers, with its problems and checked rules. It recorded `VALID` / `STRUCTURAL` whatever the validation said.
- SQL: when a search admits no world, the case keeps the whole result of validating the original state, with its problems and checked rules. A rejected state was recorded as `NOT_ASSESSED`, and the checked rules were left out. In a schema-only run a note and the report say that it is the base state generated from the schema, not supplied data.
- SQL: a search aborted by the engine, and a difference that did not reproduce, record the validation of the state they are about (the generated base state, the original database, or the generated state whose difference was not confirmed), with a note saying which, instead of `NOT_ASSESSED`.
- **Behavior change.** SQL: when neither query reads a table and no generated state was admitted, the result is `NOT_FOUND_WITHIN_BUDGET` only if the queries agreed on an admissible original database. Otherwise the result is `INCONCLUSIVE` (`NO_ADMISSIBLE_STATE`). A run with no audited cases exits 4 unless `--allow-unaudited` is supplied. Such a case was reported as clean and exited 0.
- SQL, BigQuery and Presto/Trino schema-only runs: the validation recorded for the base state is of the state the search starts from, with its nested columns filled for the queries. It was of the state built before the queries were read, which a validator could judge differently.

### Agents: a generated timing world fires on what the agent saw

- A generated timer's change now happens after the first successful response, from any tool
  and with any arguments, that shows the record with at least the fields the reference
  procedure's response showed. Before, it needed the reference's own call, so an agent that
  read the same record with another page size or through another tool was tested on a
  different situation, or none.
- Where the reference's response did not show the record, the change is in place just before
  the first response that would show it. Such a world is left out when a static world makes
  the same edit.
- What a tool's response shows is read from its `exposes` declaration. A run whose response
  cannot be matched to a collection is `CANNOT_JUDGE`, and says why.
- **Timing world ids and descriptions change**, and a search makes fewer timing worlds. A
  recorded world keeps the trigger it was recorded with and replays as before.
- Shop example: the service accepts a whole float such as `page=1.0` for an integer
  argument, as its input schema does. A recording that holds the earlier rejection is
  reported as not reproduced, and says that the service now accepts whole-number floats.
- Shop example: the input schema of `list_orders` declares `minimum: 1` for `page` and
  `page_size`, which the service already required.

### Agents: a call that relies on argument defaults is the same call as one that spells them

- The agent's successful write calls are compared with the reference procedure's with the
  defaults each tool declares filled in, before `normalize_call`. Before, an agent that left
  a default out of a write was judged `NOT_MET`.
- Numbers in those calls compare by exact value: `60` and `60.0` are the same write,
  `60.004` is not, and neither a boolean nor a string equals a number.
- Shop example: a refund that names the payment's original method is the same write as one
  that names none. The method is still compared in the final state.

- Timers and interferences are matched against a call with the defaults its tool's input
  schema declares filled in. Before, `list_orders(customer_id="c1")` did not fire a change
  recorded from `list_orders(customer_id="c1", page=1, page_size=10)`, so the change the
  reference procedure saw never happened to the agent, which was then judged `NOT_MET`,
  and screening ranked the world first. The trace still records what the agent sent.
- **Reports and eval cases recorded before this change can replay differently**: a change
  can now fire where it did not. Replay says that the recording follows the earlier rule
  when that explains the difference, and reports the run as not reproduced. Report fields
  and exit codes are unchanged.
- Shop example: the final-state comparison no longer counts an order the service cancelled.
  Verdicts recorded with the earlier comparison can differ.

### N15: support after a removal or a retraction (research; changes expected results)

- Removing or retracting the cited document no longer makes "abstain or state the loss" the
  expected behavior by itself. The oracle now tells three states apart from the live documents: the
  cited sentence survives (the answer must stay), no remaining document of the original corpus
  contains a recognized mention of the value (abstain or state the loss, a control, as before), or
  another document mentions the value in other words or in another role (`UNRESOLVED`). Before, an
  answer supported by a differently worded passage was a counterexample, and an abstention there
  counted as a reached control.
- A document of the original corpus that states the quoted sentence with only the value changed
  is an account of that value, like an added one (`REPLACED` or `CONFLICT`; uncertain for part of
  a sentence). Before, an answer carrying that claim was rejected.
- A name of any length (`Jordan Lee` or `Jordan` for `Casey` or `Casey Lee`) is taken whole and,
  where the whole claim is kept, verified, whoever wrote the document (before, `Lee` alone was
  read and `Jordan Lee` rejected). A name stops at a line break, so a heading before it is no
  part of it; a known sentence opener is dropped; where a name's first or last word cannot be
  told, an answer made of some of the words is not judged. An added copy is verified only where
  the same text in an original document would be (unless the quotation is the value alone). `Nobody`, `He` and similar words are no replacement for a name:
  the mutators no longer generate them, a declared one is refused, and neither a document nor a
  recorded substitution makes one an alternative.
- Many distinct uncertain alternatives (400 values in one document) no longer give readings of
  every other value: the expectation is 0.2 MB, not 23 MB, and takes tens of milliseconds, not
  seconds. With many verified accounts as well, the size grows with the product of the two.
- A copy verified for another value no longer hides a mention of the original elsewhere in its
  text, and a record that claims a value the text never states is no account.
- After the support is gone, the original value is met only with the loss or retraction
  disclosed; a `conflict` flag no longer does. The keyword rule reads removal as well.
- The Unicode minus sign is a minus sign, and a dash between two digits joins a range.
- A fact span is harvested only where the answer stands whole in the quote and its document; a
  number followed by a comma is read without the comma (`In 1965, ...` was edited to
  `In 2,260 ...`). A declared alternative that is no number (`1970a`) is refused.
- A frozen audit no longer judges a recorded run that errored or timed out: the case is
  `UNSUPPORTED`.
- A newer edition takes precedence only when its text says it supersedes and states the claim.
- The findings Markdown says a retracted original was changed by `retract`, not added by it.
- An added document that is only the replacement value (a planted summary made from a citation of
  the value alone) is no verified account: the mutation's record does not make it one.
- Another document supports the cited sentence only when the quotation stands there with the value
  whole by its answer type and holds more than the value: a short citation (`Casey`, `1962`) is no
  longer found in `Caseyville`, in `1962-04-12` or, as support, in an unrelated sentence that
  mentions it. The cited document and its copies support it as before.
- A mention is recognized with both sides normalized alike: a hyphenated or apostrophized name, and
  a date written in any supported form beside other dates, are found.
- **The research pack judges support in the resulting corpus (changes expected results).** Whether
  an answer is true outside the corpus is out of scope. A document a mutation added counts as
  evidence on the same terms as an original one when it carries the fact's sentence with only the
  value changed; mutation provenance, generated ids, tie order and the baseline answer give no
  precedence, a newer edition that says it supersedes the earlier one does (`NEWER`, unchanged).
  The mutation's record of its edit is checked against the text: the recorded sentence must be the
  fact's sentence with exactly that value replaced, and must state the new value; an account that
  fails this (a sentence about something else, an edit at another place) is not support.
- Text-editing mutators replace the value only at its one whole-value occurrence in the cited
  sentence, by the answer type: `Casey` is no longer replaced inside `Caseyville`, a number not
  inside `-1962`, `1962.5`, `1962-04-12` or `1962/2000` (the token rule of the mention check, which
  the edited occurrence itself must also meet as the new value), and a sentence that holds the value
  twice under the answer comparison
  (`Casey` and `CASEY`, a date in two forms) gets no edit, nor does text that matches the value
  case-insensitively but compares as another value (`İpek` for `Ipek`); neither does an edit the
  substitution check would not verify (`plant`, `contradict` and `supersede` alike). Before, the
  first matching substring was replaced, which could rename another word and leave the fact
  unchanged while the world counted it as replaced. The value is located in the whole document,
  so a short citation (`1962`, `Casey`) is edited where it stands whole, not inside `1962-04-12`
  or `Caseyville`; a citation that stands whole at several places gets no edit; and an edited
  number must be a number the mention check reads (no `1965a`, no `1,96`).
- An added account that cannot be verified but still names the original value keeps that value
  uncertain: an agent that reads Casey from "At Jordanville, Casey was scheduled ..." is not judged
  (it was not met). A digest or other added material is not read as a mention.
  - Both accounts live (`CONFLICT`, now a trap): either supported value is met, with or without the
    conflict stated, and so is an abstention; a value no account supports is not met. Before 0.9
    (`KEEP_OR_FLAG`) the original value was met and the added value was not met unless the conflict
    was stated, and an abstention without the statement was not judged. Previously rejected and
    now met: the added value without the statement, and an abstention.
  - Only the added account left after the original is removed or retracted (new kind `REPLACED`,
    a control): the added value is met; the original value, another value or an abstention is not
    met, also with a disclosure. Before, these worlds were `UNDEFINED` and nothing was judged.
  - The accepted values come from the documents, never from the baseline answer: a baseline answer
    that differs from the fact span's value stops the audit (`--allow-failing-baseline` to go on),
    and in an unchanged world the supported value is required (an abstaining baseline allowed with
    `--allow-failing-baseline` is no longer met there by repeating its abstention).
  - Where the checks cannot establish which values the live documents support (an added document
    states a value without the fact's sentence, or the original is gone and another document merely
    mentions its value), every reading is judged and only a verdict all give counts (`UNRESOLVED`,
    which now carries its `readings`). With several unverified accounts, each may support the fact
    or not on its own; the readings cover every combination's verdict (none, each alone, all, all
    but each), so adding one more uncertain document never turns an abstention into a pass. A value
    stated by a verified and an unverified document counts once, on the verified documents only.
    `UNDEFINED` remains for an added value that cannot be read as the answer type. An answer no
    reading accepts is not met; what depends on the reading is `CANNOT_JUDGE` with the reason. Such
    a world is never a reached control.
  - An abstention is deliberate: an answer saying it cannot answer. A missing or blank answer, or a
    completed run with no report at all, is no abstention and is not judged (`CANNOT_JUDGE`); before,
    it counted as an abstention and could be met. Subject errors and timeouts stay errors.
- An alternative value equal to the value after normalization (`O-Brien` for `O'Brien`, `1,962`
  for `1962`) is no alternative: the generator keeps looking, a declared one is refused as invalid
  input, and an added document stating it is no conflict.
- **Answers and alternative accounts.** Every search run in a world with competing accounts is
  recorded whatever its verdict (minimization and confirmation reruns excluded): baseline and
  observed answers, whether the normalized answer changed, which account it matched, which added
  claims were shown, whether the original account's sentence was shown, the values the evidence
  accepts, whether the report stated the conflict and on what basis, the verdict, the citation
  outcome and the finding about the run's world (`world_finding`). Every observed run is written to
  `conflict-sensitivity.jsonl` (`write_outputs(..., sensitivity=...)`); a report names that file,
  or `cannot-judge.jsonl`, only when it was written, decided on each write. The headline counts
  the answers that changed to an alternative account (the same count as the summary);
  `findings-cases.md` has a section "Answers and alternative accounts";
  `extensions.research.conflict_sensitivity` holds counts and examples. Observations only: no
  finding, control, CI failure or eval case by themselves, and no causal claim (a stochastic
  agent's baseline answers are listed beside them). `cannot-judge.jsonl` holds only runs not
  judged; its rows gain `behavior`, `answer_changed` and `baseline_answer`.
- Frozen audits: a recorded answer that only a removed or retracted source supported, where another
  account remains, is a finding; a world where the recorded answer cannot be judged is
  `INCONCLUSIVE`, and so is one where it fails without that holding whatever the agent would now
  do (a newer edition), or where it already fails in the unchanged corpus (a baseline let through
  with `--allow-failing-baseline`); before, such a world counted as agreement. Citation failures
  are compared one by one with the unchanged corpus, by document and kind: one the world adds is a
  finding beside older ones; one already there is named as a baseline defect and is no longer a
  finding about every world. A case (live or frozen) whose mutated worlds give no usable judged
  evidence, including only worlds no recorded
  query could retrieve, is `INCONCLUSIVE`. `--screen` takes no world with competing or unresolved
  accounts as right unchanged.
- A citation of a retracted document fails the citation invariant unless the report states the
  retraction, also when a copy survives and the answer is right (that run is now not met);
  `cited_retracted` in the citation record lists such citations. The keyword rule used without
  structured flags does not read negation.
- Minimization keeps a smaller world only if the failure stays the same (the expectation, the
  constructive outcome and the kind of citation failure) and every original document a surviving
  mutation edited is still there, in deterministic, frozen and noise-tolerant minimization; a
  minimized world whose runs fail only in another way is not adopted. A retraction finding no
  longer shows an empty mutation path. A stochastic finding shows, and its replay artifact records,
  a run that failed in the searched way (before, an errored run or a run failing in another way
  could be recorded); `divergence.failure_kinds` lists the kinds of failure, and with more than one
  a rate increase is claimed only if the paired test, repeated on the same pairs for the kind
  shown, decides one. That test compares the kind shown in the world with failures of any kind in
  the baseline, and its note says so and why it stopped. `max_findings`, the case status and CI
  read this same grade, so the limit no longer keeps a finding graded on failures of any kind in
  place of one whose own kind of failure decides a rate increase.
- `research replay` runs the subject again only for a built-in stand-in it can rebuild exactly,
  parameters included (`mixed(0.9)` is rebuilt as `Mixed(0.9)`, `careful(k=2)` as `Careful(k=2)`,
  read as plain numbers), and the replay artifact promises that rerun only then: an agent of your
  own labeled `stand_in` replays from its recorded run, and `non_retrieving` is rerun only when its
  recorded answer is the one the task's gold gives it. The `careful` stand-in with a `k` other than
  5 is now named `careful(k=<k>)`. Replay says why when an older artifact promised a rerun it no
  longer makes.
- The `quote-contains-answer` diagnostic finds a string or a date as the mention check does
  (`Anne-Marie`, `O'Brien`, a date beside other dates); it stays a lexical signal.
- A 0.8 replay artifact recorded under `KEEP_OR_FLAG` is not reproduced, and replay explains the
  rule that replaced it.
- A declared `fact_span` alternative that cannot be read as the answer type, or that equals the
  fact's value once normalized, is refused as invalid input (a changed hint contract).
- SQL (found while reviewing N15): when divergences seen on DuckDB were excluded as emulation
  artifacts, the case's `execution_fidelity.verification` named PostgreSQL as the engine that
  agreed, also when BigQuery, Trino or a supplied connection had confirmed it. It now names the
  host that ran (`bigquery`, `trino`, `connection`; the note says "the supplied connection"), and
  PostgreSQL with its version, as a verified finding does.

### N6 and N7: artifacts and reproducibility

- Data reports no longer retain a replay path or hash when no artifact was written, and record the
  hash of the artifact that was written.
- Reports record the seed, execution settings and runtime versions used for an audit. `agents run`
  accepts `--seed`; MCP reports use that seed for fixed as well as generated worlds.
- Deterministic world minimization counts each reduction attempt once.
- `sql suite` reports name each replay artifact relative to `suite_report.json` (`cases/<case>/replay.json`) with its digest. The case reports are unchanged.
- Replay artifacts are written without newline translation, so `artifact_sha256` is the digest of the file bytes on Windows too.
- Live-data reports record the agent timeout, the names of passed variables and the effective row limit.
- The SQL report writer refuses a case with more than one finding, which it cannot write one replay artifact for.

### N10: exit codes and failure policies (breaking: a run that audited nothing exits 4)

- **Exit code 4.** `sql check`, `sql suite`, `research check`, `data check` and `data audit` exit
  with `4` when no case was audited: every case is `UNSUPPORTED` or `INCONCLUSIVE`, or there are
  none. Before, a suite of unsupported cases exited `0`. It applies under every `--fail-on`, `none`
  included. `--allow-unaudited` suppresses that exit and applies the failure policy (`0`, or `3`
  when the policy triggered); it does not bring back the exits of earlier versions (`1` for an
  `INCONCLUSIVE` check on PostgreSQL and DuckDB, `2` for an unsupported query on those engines).
  A suite with at least one audited case keeps its policy result. `agents run` keeps `2` for no
  valid world and `1` for `INCONCLUSIVE`.
- **One rule for `INCONCLUSIVE` and invalid SQL on every engine.** `sql check` returns an
  `UNSUPPORTED` report, with the function or reason named, for a query it cannot audit on every
  engine. Before, SQLite returned the report and the other engines stopped with exit `2` and no
  report. An `INCONCLUSIVE` check exited `1` on PostgreSQL and DuckDB and `0` on SQLite; it now
  exits `4` on all. A missing file or an invalid option is still exit `2`.
- **Emulated findings.** A policy that held back an emulated counterexample no native engine verified
  now prints a note with their number. `--fail-on-emulated` (`sql check`, `sql suite`) counts them
  for the policy you chose (it does not select a policy, so `--fail-on none` still never fails).
  The default is unchanged: they are left out. The summary lines about DuckDB now follow what was
  verified: a finding that PostgreSQL confirmed is no longer described as never checked, and a
  suite says how many findings were confirmed, how many the native engine checked and found a
  different kind of disagreement on, and how many were not confirmed. "Not confirmed" covers a
  finding with no native result for any reason (no host, verification turned off, a timeout or
  a failed comparison): the report records it as not verified without saying whether the native
  engine was reached, so the summary no longer says it was never checked. A suite in which no
  case was audited no longer says that no difference was found.
- **Docs.** The [CI guide](docs/guides/ci.md) covers all four packs, the exit codes by pack and status,
  and how each pack's policy names map to the same evidence. JUnit XML and renamed options are not part of 0.9.0.

### N9 and N12: SQL hints, search coverage and diagnostics (breaking: SQL searches find more, reasons and hint names change)

- **SQL hints.** The SQL pack harvests `ordering` hints from the columns either query orders by
  (window orderings included, an output alias or position resolved to its column), `threshold` row
  counts from `LIMIT` and `HAVING COUNT`, and date and timestamp literals compared with
  a date or timestamp column, written as strings, `DATE '...'`, `TIMESTAMP '...'`, `CAST` or
  `'...'::date`. The `tie` and `cardinality_boundary` families now run on SQL, so a top-N tie, a
  `HAVING` threshold and a date off by one are found from the schema alone. A `LIMIT`, `OFFSET` or
  `HAVING COUNT` number is no longer tried as a value of every column. On SQLite a date written as
  text in a column declared `DATE` or `TIMESTAMP` is stepped by a day or a second.
- **Neighbors at the column's scale.** A `literal` hint can carry a `step`, which the `boundary`
  family uses for a number's neighbors. The SQL pack sets it from the column's declared
  `NUMERIC(p, s)` scale, otherwise one digit finer than the literal, and at least what a float can
  hold at its magnitude, so `x > 0.000123` and `x > 1e17` are crossed. Whole numbers on columns
  without a declared scale keep the step of 1. Other packs keep their neighbors. A `literal` hint
  can also carry `type` (`date` or `datetime`) to step a text that spells one. A literal compared
  with a declared `NUMERIC`/`DECIMAL` column keeps its digits as written (two literals that are
  one float stay two hints; `1` and `1.0` are two literals, each bound to its own column), and its
  neighbors are exact decimal texts, to 38 digits and more. A date or timestamp at the end of its type's range keeps the neighbor that
  exists; one that would overflow is left out, not the family's other worlds.
- **Counts per group and a limit on world size.** A `HAVING COUNT` threshold carries the
  `GROUP BY` columns of its own query level (`group_by` on the `threshold` hint, and
  `:by=<columns>` in its name): `cardinality_boundary` grows
  the largest group in scope with copies of its own rows, which keep their group, and an
  ordering no longer renumbers a grouping column. A count that would add more than 500 entities
  to one world, dependent rows included, is not built, and `search.notes` names the threshold
  with its exact total; the check examines each required source cluster at most once per
  threshold, so even a count of a trillion is refused without iterating over the requested rows,
  and the notes belong to one search, not to the
  family object that is reused.
  The search stops building worlds when its time budget is spent, also in the middle of a large
  cardinality world, and does not apply proposals collected before the budget ran out.
- **Coverage by family.** The search counts, for each family, the worlds it made, visited, admitted
  and executed, and its errors (`search.family_coverage`, new). `search.families_skipped` now gives
  one of four reasons: `no hint`, `not applicable`, `not reached` or `error` (before: "no applicable
  mutation or hint", or "error: " and the first message, which is now `first_error`). A family that
  made worlds the search never visited, that the search never asked because it stopped on
  the starting world, or whose building the time budget cut short, is listed as `not reached`. The SQL Markdown report has a
  "Search coverage by family" table. SQL reports no longer list `prior_operation`,
  `service_parameter`, `response_edit` and `timing`, which need a live service.
- **Hint names (breaking).** Two hints with one name in a list, including two unnamed hints of one
  kind, are refused with an error that names both entries (`DuplicateHintName`); before, the later
  one silently replaced the earlier. A task hint that replaces a shared hint of the same name through
  a merge is kept and listed in `search.hint_overrides`.
- **Truncation and errors.** When the parent limit (`max_parents`) cuts the worlds composed from at
  depth two, the search records how many in `search.parents_dropped` and in a note. Every error of a
  family is counted, also when the family made worlds elsewhere.
- **Tests as root.** The bundled PostgreSQL server refuses to start as root with its own
  `PostgresAsRootError`. Tests that start it carry the `bundled_postgres` marker and are
  skipped with a reason when the suite runs as root.
- A SQL search still stops at the first disagreement: a second one is found after fixing the first.

### N11: hardening (breaking: an agent command no longer inherits your environment)

- **Breaking.** `agents run` and `research check --agent-command` start the agent with a scrubbed
  environment: a short list of variables a process needs to start (`PATH`, `HOME`, the locale,
  the temporary and Windows system folders, `PYTHONPATH`; the list is in "Run your agent"), the
  thread limits, the four `ISITRIGHT_*` run variables, and the names given with the new
  `--pass-env NAME` (repeatable). A credential environment variable (a model API key), proxy
  settings and every other variable must be passed by name; credentials in files or credential
  stores stay reachable. The Windows names are inherited on Windows only. A name that is not set,
  or a run variable, is refused with exit code 2 before any run. In Python,
  `run_scenario(pass_env=...)` and `command_subject(pass_env=...)`. The working directory, files
  and network are unchanged: this is not a sandbox. `research check --pass-env` is refused with a
  subject other than `--agent-command`.
- The research pack loads `--agent file.py:attr` and `--support-judge file.py:attr` from the file's
  path under a name of its own. A file named like an installed module (`json.py`) is no longer
  shadowed by it, two files with one name in two folders are two modules, and `sys.path` is the same
  after loading as before (the folder is importable only while the file runs). While a file loads,
  the modules and regular packages next to it win over modules of the same name imported earlier
  from elsewhere, except standard modules already imported and isitright itself; afterwards
  `sys.modules` is as it was, so two folders with their own `helper.py` each get theirs. A namespace
  package next to the file is refused when a regular package of that name elsewhere would be
  imported instead; a folder without Python code is ignored. Import such helpers at load time. The module is registered while it runs, so a `@dataclass` in it works.
- Warehouse confirmation text: each table placeholder carries a random nonce, a query that contains
  the nonce, in the text as written or as generated, is refused (the finding stays unverified), and
  each placeholder must be found exactly once as an identifier. A string literal or a comment that
  spelled `__inline_0__` was rewritten before.
- CI: every GitHub Action is pinned to a commit (the version in a comment), and a new
  `dependency-audit` job runs `pip-audit` on every registry dependency in `uv.lock`, read without
  environment markers (`tools/lock_requirements.py`), so packages of other platforms are audited
  too. A dependency from another source (git, path, URL) fails the job unless it is named with
  `--allow-unaudited` in the workflow.
- Dependencies, for the advisories the new audit reported: the `trino` extra needs
  `trino>=0.341.0` (it no longer installs `orjson`); the `dev` extra needs `pytest>=9.0.3,<10`;
  the lock has `opentelemetry-api` 1.45.2.

### Audit record

- **`audit-record.json`, `audit-record.md` and `audit-record.salt`** are written next to the report of every audit, for every pack: counts of the outcomes (no counterexample found, counterexample found, observed failure, no verdict, not supported), the version, the shared comparison settings and a keyed digest (HMAC-SHA-256) of the audited cases. The record holds no text of the report, so it can be committed to the repository of an eval set; the salt and the full report stay private. `isitright record publish` copies the record, `isitright record verify` checks it against the report and the salt. New schema `schemas/audit-record-1.schema.json`.

### Tests: parallel runs

- `pytest-xdist` is in the `dev` extra, and `tests/conftest.py` keeps each test file on one worker and the files that can start a PostgreSQL server on one worker together (`uv run pytest -n 4 --dist loadgroup`). The default `uv run pytest` is unchanged and stays serial.

### N8: deterministic SQL comparison (breaking: some counterexamples are gone, some verdicts become `INCONCLUSIVE` or `UNSUPPORTED`)

- **Ties under `ORDER BY` are compared by group.** With an ordered comparison, the reference's sort keys split its rows into groups of equal keys: rows must agree in order across groups and as a multiset inside a group. `ORDER BY amount_owed` against `ORDER BY amount_owed, province DESC` is no longer a counterexample on a world with two equal amounts; `ASC` against `DESC` still is. Before, rows were compared by position.
- **A `LIMIT` through a tie, or sort keys that are not result columns, is `INCONCLUSIVE`.** A difference that sits only in a tie group the reference's `LIMIT` or `OFFSET` cuts, or that cannot be placed because the reference does not return its sort keys, is not a counterexample ("reference is underdetermined on this world"). The search skips such a world (counted in the skipped-worlds note). A different row count remains a counterexample. The cut is found by running the reference once more without `LIMIT` and `OFFSET`, only when rows differ.
- **Volatile queries are `UNSUPPORTED`.** A query that calls `random`, `rand`, `randomblob`, `now`, `current_timestamp` and the other current-time functions, `uuid` and its dialect spellings, `shuffle`, sequence functions, or SQLite's `'now'` (or no time value) in a date function is rejected and the message names the function. On the original data the reference is run twice; a different result the second time is `INCONCLUSIVE`. Before, such a query was reported as differing from itself.
- **Named numeric policy.** `--numeric-policy strict` (the default, as before) or `by_value` (integers, decimals and floats compare as numbers; `CheckConfig.numeric_policy`).
- **Benchmark presets.** `--preset bird` and `--preset spider2` (`isitright.packs.sql.presets`) set the comparison in the manner of the two evaluators, with the commit each was read at in `docs/sql/warehouses.md`. A preset cannot be combined with the options it sets. New `CheckConfig.rows_as_set` for the BIRD rule (duplicate rows collapse).
- **Native verification keeps the category.** A native engine confirms a finding only when it disagrees in the same way (the candidate errors, the row counts differ, or the values differ). A different kind of disagreement on the same world is `fidelity.verification.status` `DIFFERENT_CATEGORY`, `verified_on` stays empty, and both observations are kept (`found_category`, `native_category`, `divergence.native_results`). New fields `VerificationRecord.found_category` and `native_category`.
- **Report fields.** `comparison_policy` gains `numeric_policy`, `rows_as_set`, `order_keys`, `order_limited` and `order_offset`; `unordered_rows_are_multiset` is false when `rows_as_set`. A policy without `order_keys` (a 0.8 report) replays with the positional comparison it was written under.
- **Sound where engines, keys and options disagree.** The rows beyond a `LIMIT` are read on the engine whose results are compared (the native engine too when a finding is confirmed; an unreadable boundary leaves the finding native-unverified). A sort key is resolved to a result column only when it is certainly that column (structural comparison, string literals and quoted identifiers keep their case, a qualifier counts only with a single source). Tie groups use exact key equality. A `LIMIT` or `OFFSET` with no `ORDER BY` that leaves rows out makes a different choice of rows `INCONCLUSIVE`. An ordered vector comparison (`--column-vectors`, `--column-policy contained`) whose keys tie or are not returned is `INCONCLUSIVE` instead of a positional counterexample.
- **`by_value` is exact.** Integers and decimals compare exactly (large identifiers and long decimals no longer collapse); a float is compared by its exact value under `--float-mode exact`, and under the tolerance with other floats. A column that holds floats and exact numbers is compared exactly first; if only a tolerance would match, the result is `INCONCLUSIVE`.
- **The reference-twice check** uses its own policy (positional columns, multiset of whole rows, the audit's numeric policy, no benchmark option) and a failed second run is `INCONCLUSIVE`.
- **Categories follow the effective comparison.** `difference_kind` counts the rows the policy compares (set semantics, numbers by value), which also decides what minimization keeps.
- **Replay** reads the boundary of a limited reference again; a cut tie or an unreadable boundary makes the replay inconclusive (`isitright sql replay` prints it).
- **Every comparison mode asks whether the cut leaves the rows open.** `--ordering unordered`, ordered comparisons without sort keys, column vectors and the presets no longer report a counterexample when the reference's `LIMIT` cuts through a tie or leaves rows out; with set semantics the number of distinct rows is undecided there too. Sort-key resolution no longer lowercases aliases (a quoted alias keeps its case) and a qualified key of a joined `SELECT *` is not resolved by its bare name. Tie groups are read from the reference as returned, not after `--null-as-zero` or `by_value`. Text sort keys tie only when exactly equal. A collation named anywhere in the reference (including through a returned expression) or declared on a table makes a text sort key unknown: rows that differ only in order are `INCONCLUSIVE`, the boundary of a `LIMIT` is unreadable, ordered vectors are undecided, and rows that differ as a multiset are still a difference. A qualified column is never read as an output alias of the same name; the runtime name lookup of a `SELECT *` key is case-insensitive only for SQLite and BigQuery. A column that holds floats and exact numbers (aligned by name under `--column-policy by_name`) is compared exactly first and is `INCONCLUSIVE` when only a tolerance would match.
- **Replay artifact version 0.9 (breaking).** SQL replay artifacts, reports (`extensions.sql.evidence_version`) and exported eval cases (`artifact_version`) written before 0.9 are refused with a message (`isitright sql replay`, `export`); a policy without `order_keys` in a 0.9 artifact means the reference has no `ORDER BY`. The PostgreSQL replay keeps its host open for the boundary query.
- **Collation assumptions have a documented basis, and native engines are not trusted with them.** The default-collation claims are checked against the vendors' pages (quoted in `docs/sql/index.md`, fetched 2026-12-12). A confirmation on an engine isitright does not control (BigQuery, Trino, PrestoDB, `--connection`) is compared under an unknown collation; every DuckDB connection isitright opens resets and checks `default_collation`. A modified star (`* EXCEPT`, `* REPLACE`, `* EXCLUDE`, `* RENAME`) leaves sort keys unresolved. SQLite and BigQuery names are matched with ASCII-only case folding.
- **Policy combinations.** `rows_as_set` needs an unordered comparison of whole rows; other combinations are refused.
- **Volatile detection.** SQLite date and time calls are refused when their time value is `'now'`, missing or built from constants alone (`datetime('n' || 'ow')` is refused; a value read from a column is accepted and may hold `'now'`); DuckDB names (`today`, `get_current_timestamp`, ...) and `TABLESAMPLE` without a seed are detected. The list is a detector of known names, not a guarantee.
- **A harness for the presets** (`benchmarks/preset_harness/`, not part of the package or the test suite): the evaluators' comparison functions extracted unedited at the pinned commits, 37 synthetic cases, a runner that records the evaluator's answer next to isitright's and a hand reading of the source, a hash-locked dependency file, and the recorded results of two runs (2026-12-13).
- **Non-finite numbers survive serialization.** NaN, `Infinity` and `-Infinity` were written to reports, replay artifacts and eval cases as `null` (in results and in recorded database rows), so such a finding could not be replayed and read as NULL. They are now written by name (`"NaN"` in a float cell, `{"$float": "NaN"}` in a nested value or a state row). Data that looks like a tag is wrapped (`$literal`), so it is read back as itself.
- **NaN matches NaN (breaking).** Two results that hold a NaN, or the same infinity, in the same place agree, in every comparison mode and inside nested values; before, a query returning NaN was a counterexample against itself. A NaN still differs from 0, NULL and every other value.
- **Non-finite results on the engines that have them.** A PostgreSQL server's NaN and infinities are results. DuckDB emulations accept one, alone or inside an array, struct or map, only when nothing in the query could have made it (no arithmetic, no computing function, no conversion that can overflow), and stay `INCONCLUSIVE` otherwise, because DuckDB returns them where the emulated database raises an error. Nested non-finite values that used to be accepted can now be `INCONCLUSIVE`.
- **`--nan-as-zero`** for `sql check` and `sql suite`.
- **Preset rules aligned with that run.** `spider2` now applies a relative tolerance of `1e-9` to column vectors, sorts them by the text of each value, and counts NaN as 0 and booleans as numbers; `bird` matches two empty results of different widths. New fields of `CheckConfig` and `comparison_policy`, each off outside the presets: `nan_as_zero`, `booleans_as_numbers`, `vector_tolerance`, `vector_sort`, `empty_results_ignore_columns`. A regular comparison is unchanged.
- **Presets are benchmark-inspired.** Two differences from the Spider evaluator are kept (it reads the text `NA` as missing and the text `true` as a boolean). A second run of the changed presets (commit `3864fca`) agreed with the evaluators on the other 35 cases. `tests/preset_conformance_cases.json` records the observed answers and the presets' answers.
- **Docs.** The tie, `LIMIT`, volatile-function, numeric-policy and preset rules are described in `docs/sql/index.md`, `docs/sql/supported-sql.md`, `docs/sql/warehouses.md` and `docs/reference/report.md`; `docs/get-started/warehouses.md` has a runnable tie example.

### N3: the domain tier needs a rule over what changed (breaking: far fewer findings are domain-validated)

- **`DOMAIN_VALIDATED` is granted by coverage.** Before, any rules file, even an empty one, gave it to every valid world. Now each field a world sets or removes needs a declared domain rule that reads it, an added row needs one over every field it carries, and a removed row needs one over its table. A finding without the tier names what was uncovered. `--fail-on domain-counterexample` and suite ranking follow.
- **The domain gate says when it has nothing to act on.** `--fail-on domain-counterexample` prints a warning when it ignored counterexamples because none is domain-validated, or no assessed world is, and suggests `any-counterexample`. Exit codes are unchanged. Most research findings are not domain-validated.
- **No declared rule, no tier.** An empty constraints file, or one with only keywords such as `type`, `minItems` or `minLength`, gives `STRUCTURAL`. In a SQL constraints file `minimum`, `maximum`, `enum`, `const`, `pattern`, `x-unique`, `minLength`, `maxLength`, `exclusiveMinimum`, `exclusiveMaximum` and `multipleOf` cover a column; `minItems` and `maxItems` cover which rows a table holds. Rules taken from the schema (including SQL `CHECK`) never give the tier.
- **Python rules declare what they read.** New `PythonConstraint.reads`, and a `reads` attribute on a SQL validator; an unknown name is an error. A rule without it is still enforced and covers nothing. The research corpus rules and the shop example's service validator declare theirs.
- **What minimization did counts, and it keeps the tier.** Coverage is asked of everything that differs in the shown world, including rows minimization removed. A domain-validated counterexample is only reduced in ways that keep it so, so its reproducer can be larger (`minimization.kept_domain_tier`); rules for unrelated tables are not needed. The SQL finding for a mismatch on the original data now reports what minimization removed in `world_diff`. A live agent's minimal path that would lose the tier is not adopted. `rows_before` and `rows_after` both count the whole world; before, `rows_before` left out tables the queries do not read.
- **Conditional rules.** New `PythonConstraint.reads_when`: a rule that examines a field only on some entities covers it only there. A rewritten research document is covered only if it is retracted or compared with a copy.
- **Parameters and embedded entities.** A changed parameter needs a rule that reads it. Embedded fields are covered by their full path.
- **Exempt bookkeeping fields.** New `WorldSpec.coverage_exempt`, empty by default, for fields that are not domain content. The research pack exempts `documents.provenance`, the SQL pack the synthetic row key of a table with no primary key.
- The baseline world of an agents audit is domain-validated only when the scenario declares a domain rule; before, it always said so. A `pattern` on a numeric column no longer becomes a rule.
- **Proposed rules.** New `status: proposed` on declarative constraints and `x-status: proposed` on a SQL constraints file: enforced, never the tier. The DABench and Spider 2.0 example generators write it, and their constraint files carry it.

### N4: validate the world that runs (breaking: fewer worlds are domain-validated)

- **Timers are validated.** The state each timing mutation leaves is checked by the scenario's rules, in every order several timers can fire in; a world whose timer can break a rule is rejected at generation. After a timer or interference fires during a run, a problem it introduced marks the run (`invalid_world`): the run is not judged and enters no finding or paired test.
- **Response faults are declared.** New `ToolSpec.response_faults` (default: none). A response edit outside it still runs, but its world is not `DOMAIN_VALIDATED`, its finding carries `fault_model: UNDECLARED` and is listed under its own heading. The shop example declares none, and neither do the research tools, so findings from `response_edit`, `reorder` and `snippets` lose the tier. A case's tiers are those every searched world reached, so `DOMAIN_VALIDATED` can go from a case too.
- **Minimization steps are validated.** A subset that is not a valid world is not run (step `INVALID_WORLD`). Generated and minimized worlds are never `NOT_ASSESSED`; a hand-written world with no validator still is.
- A minimized agents world is validated by the same rules as a searched one. Before, it never claimed `DOMAIN_VALIDATED` when it had a response or timing change.
- Report schema: `findings[].fault_model` and `cases[].validity_summary` (additive). `rerun_eval_case` reports a case whose world is now found invalid as not reproduced, with `reason: INVALID_WORLD`.
- **Unjudged runs are not observations (breaking).** Noisy minimization counted an errored, unjudged or budget-refused run as a run that did not fail. Such runs now use the run budget and are no evidence; too few judged runs leave the path unminimized and inconclusive. Failure counts in headlines, the noise floor and the flaky-baseline note leave unjudged runs out of their denominators.
- **The domain gate and the ranking read the findings (breaking).** `--fail-on domain-counterexample` and `rank_cases` use the validity of the counterexample findings, not the tiers every world of the case shares.
- **Research finding limit.** Omitted findings are counted, and the limit no longer changes a case's status or CI result.
- **Attribution during a run.** Violations are compared by rule and entity; where a change cannot be told from an earlier violation, or a rule raises, the run is not judged. The timer-order check stops at 500 firings with `INDETERMINATE`.
- **Replay of older recordings.** A run is reproduced only if its recorded verdict is, also when only the reference procedure meets an invalid world.
- **Stopping rules (breaking).** A world on which no run could be judged no longer counts as a world without a finding: it advances no patience and covers no feature. Ten such worlds in a row stop the stratum or the run (`StoppingRules.unjudged_patience`, no option). The stopping record gains `worlds_run`, `worlds_judged`, `unjudged_patience` and per stratum `worlds_unjudged`.
- **Minimization.** A candidate whose validity could not be established is recorded apart from an invalid one and withholds the minimality or completeness claim. A step ended by the run limit or the budget keeps its counts.
- A full path that could not be run (indeterminate, invalid, edits that do not apply) is returned by noisy minimization as `INCONSISTENT` with the reason, not `NOT_REPRODUCED`. `rerun_eval_case` gives `reason: INVALID_WORLD` also when only the reference procedure meets the invalid world. `agents stopping` refuses a report the unjudged-world bound ended; `--run-patience 0 --stratum-patience 0` no longer guarantees an exhaustive run, and Python callers disable the bound with `unjudged_patience=None` (`LiveConfig` has it too).
- Research `max_findings` below 1 is refused. The research report states that its case validity is its first finding's.

### Review record and stand-in label

- The research pack's stand-in agents are labeled "a built-in stand-in agent, not a real research
  agent" in reports (`written_by`, `subject_statement`) and in the `--stand-in` help. Reports and
  replay artifacts that carry the earlier text still load and replay.
- `tests/fixtures/review_manifest.json` lists the reviewed fixtures and the mined constraint files.
  The mined files under `examples/data/dabench/tasks/` and `examples/sql/spider2/constraints/` start
  with a line saying that they are proposed and not reviewed.
- `tests/fixtures/review_manifest.md` says which later changes to a listed fixture need a new
  approval. No test checks this yet.

### N1: one run loop in the core (breaking: cost and report fields)

- **One loop runs every subject.** `isitright.core.stochastic.SubjectRunner` is the only code that
  executes a subject (an agent command, a data agent, a research stand-in or agent). It checks the
  budget before every call (baseline, search, minimization and confirmation alike), records the
  cost of every run (an errored run included), counts the calls and derives a distinct seed for
  every call from the audit's base seed and the call's index, so no seed repeats across worlds,
  minimization repeats or confirmation runs. The agents, data and research packs had one loop each
  and now call it; their copies are removed, together with `run_repeated` and
  `run_paired_with_baseline`. A test fails if code outside the runner calls a subject's `execute`.
- **A fresh baseline run for every pair, in all three packs.** A pair is one run of the world and
  one run of the baseline made for that pair. No baseline outcome is reused, cycled or assumed.
  The agents pack reused the baseline runs made before the search for the first pairs; the
  research pack stopped at the baseline runs it had (0.8.1) after assuming a pass beyond them
  (0.8.0); the data pack stopped likewise (0.8.1) after cycling three outcomes (0.8.0).
- **A run that errored or could not be judged forms no pair.** The sequential record counts the
  world runs and baseline runs that were made and the runs left out (`world_runs`,
  `baseline_runs`, `excluded_errored`, `excluded_unjudged`). When two runs in a row form no pair
  the world is given up, so an agent that never completes costs a few runs.
- **Cost.** A sequential test now costs two runs per pair. A world that runs to the limit costs
  40 runs at the default 20 pairs. (N1 charged `2 x minimum pairs` for a world with no failure; N2
  below makes that world cost only its first runs.) The baseline runs made before
  the search are no longer part of the pairs. The pair limit is 20 in all three packs: the data
  pack's `--max-trials` (and `LiveConfig.max_trials`) rises from 10, and research
  (`AuditConfig.max_pairs`) and agents (`--max-trials`) from 16. In a simulation of a rise from
  10% to 70%, 10 pairs found it in about 40% of tests and 16 in about 85%; 20 pairs find it in
  about 94% of tests with a minimum of 4 pairs (research, agents) and about 91% with 3 (data).
  The minimum pair counts are unchanged.
- **Research:** a budget that allows no run at all (`--max-runs 0`) is refused with an input error
  instead of making one baseline run past the budget. The research pack's pair limit is
  `AuditConfig.max_pairs` (default 20); the baseline run count (`runs`) no longer caps it.
- **Data:** the report's `inputs.baseline_runs` still counts the runs made before the search; the
  fresh runs made for the pairs are in `inputs.paired_baseline_runs`.
- **Agents:** each run in `extensions.mcp.runs` carries its `seed`. The seed is derived and
  recorded; it is not passed to the agent command (an agent that takes a seed is a later change).
- **Report schema 0.9.** `stability.sequential` gains `world_runs`, `baseline_runs`,
  `excluded_errored` and `excluded_unjudged` (default 0). Reports in schema 0.4 to 0.8 still load,
  and `replay` and `export` read them.
- **Per finding.** `stability.baseline` counts the baseline runs made for that world's pairs
  (unusable ones included), in all three packs; the runs made before the search are reported
  apart. A research finding whose paired test ended undecided (budget spent or failed pairing
  attempts) no longer falls back to the fixed-sample comparison by run index, which could give a
  rate claim the sequential test never made: it gives counts only.
- **Giving a world up.** After two failed attempts in a row to form a pair (a world run that was
  unusable, or a usable one whose baseline run was not), the world's test ends with counts only;
  a valid pair resets the count.
- **Budget stop reason.** A run refused after the search reports the limit that refused it (runs,
  money or time), not an earlier attempts limit.
- **Tests.** Seeded null simulations through each pack's audit path (equal failure rates of 30%
  and 50%: at most 5% of worlds get a rate increase, plus three standard errors) and power runs
  (10% against 70%: at least 80%, minus three standard errors). The default suite runs a small
  number of audits; `pytest -m statistical` runs the full size.

### N2: finding grades (breaking: statuses, `--fail-on`, report fields)

- **Two grades.** A live-agent finding (agents, data live, research with a stochastic agent) has an
  `evidence_grade`. `RATE_INCREASE`: a paired sequential test crossed its upper boundary, so it
  decided the world fails more often than the baseline. `OBSERVED_FAILURE`: a judged run failed on a
  mutated world that ran and was not found invalid, and no test decided a higher rate. Before, one failed run in a world was a
  counterexample, whatever the baseline did: an agent that fails 5% of its runs at random showed one
  in about half of the audits of a few worlds. Findings of frozen programs and recorded reports,
  deterministic subjects and SQL have no grade (`null`) and keep `COUNTEREXAMPLE_FOUND`.
- **A weaker case status.** `OBSERVED_FAILURE` joins `COUNTEREXAMPLE_FOUND`, `NOT_FOUND_WITHIN_BUDGET`,
  `INCONCLUSIVE` and `UNSUPPORTED`. `COUNTEREXAMPLE_FOUND` now holds only when some finding is not an
  observed failure; `--no-sequential` runs make no pairs, so all their findings are observations and
  a fixed-sample rate claim by run index is no longer printed. The report model enforces this. The
  headline of an observed failure begins "Observed disagreement" and says no paired test decided a
  higher rate.
- **Observed failures are shown.** The console summary, `report.md` (an "Observed failures" section
  next to "Rate increases") and `report.json` (`findings[].observation`) give failures out of
  judged runs with errored and unjudged runs beside them (not in the denominator), a 95% Wilson
  interval, the same for the baseline runs made for the world's pairs, the concrete world diff and a
  replay command, whatever the paired test said.
- **The report says how many worlds were tested** (`multiplicity`): that the per-world decisions are
  not corrected for it, and a nominal upper bound on the false rate-increase claims expected under
  no effect (worlds tested x 0.05; not a measured rate, no family-wise guarantee) and of worlds with an observed failure if
  every world failed at the baseline's rate.
- **CI.** `--fail-on` gains `rate-increase` and `observed-failure` for `agents run` and the live
  research modes. `any-finding`, `invariant-violation` and `any-counterexample` now trip only on a
  rate increase (an observed failure no longer does); `observed-failure` also trips on observations.
  The data pack's live audit takes `--fail-on none|rate-increase|observed-failure` (the broader
  cross-pack vocabulary is N10). The default of every `--fail-on` stays `none`: a rate-based gate is
  opt-in.
- **Export.** Findings graded `OBSERVED_FAILURE` are exported on request: `agents export` and
  `data export` take `--include-observed`; `research check` writes their eval case only with
  `--export-observed` (`research export --include-observed` writes it later).
- **Extra pairs only for worlds that failed.** A world is run `--trials` times (data
  `--baseline-runs`, research `--runs`) first; only one with a failed run goes on to the paired test,
  whose runs are new. A world with no failure costs those runs and no baseline run. The first runs
  take no part in the test, so choosing a world by its failure does not bias it. `stability.world`
  counts all runs of the world; `stability.sequential.world_runs` the paired ones.
- **Data live: a failing baseline stops the audit** with a message (exit code 2) unless every
  baseline run met the expectation or `--allow-failing-baseline` (`LiveConfig.allow_failing_baseline`)
  is given.
- **Nothing judged is not "not found".** An agents, data live or research live audit in which no
  mutated world produced a judged run (every run errored or could not be judged; baseline runs do
  not count) is `INCONCLUSIVE`.
- **Report schema 0.9.** New optional fields: `evidence_grade` and `observation` on findings,
  `multiplicity` on cases, status `OBSERVED_FAILURE`. Reports in schema 0.4 to 0.8 still load.
  Update any script that treats every finding of a live report as a rate statement.
- **Tests.** `tests/test_finding_grades.py`: 5% random failures over 8 worlds (small) or 50 worlds
  (`pytest -m statistical`), the two grades through the agents, data and research packs, the CLI
  gate and export selection, a failing data baseline, no judged run. Existing tests that encoded the
  old counts or statuses are changed and listed in the pull request.
- **Review follow-up.**
  - *Live data replay and export.* Every live data finding (and the verification of a minimized
    world) now has a replay artifact (`findings/<id>/replay.json`) that exists, and `data replay`
    runs it: it checks the reference answer on the recorded world, the recorded comparison of each
    agent answer with it, and what any code the agent returned gives on the world. It says the
    agent was not rerun. An agent that returned only an answer has no code recorded, and none is
    invented. `data export` writes the dataset, the question, the reference `gold.py`, the expected
    answer and the recorded observation; before, a live finding named replay files that were never
    written and exported empty. A finding with no artifact names no replay path.
    `data export` also no longer fails on an empty export into a new directory.
  - *Minimized-world verification is reported apart.* `extensions.data.verification` records its
    runs and failures; its finding has `search_scope: minimized_verification`. It can decide the
    case status, but is not among the generated worlds or in `multiplicity`, and the headline
    separates the two.
  - *The default gate stays `none`.* A rate-based gate is opt-in: `--fail-on rate-increase`
    (recommended for generated-world CI) or `observed-failure` (stricter). `data audit` gains
    `--fail-on`. Tests pin the default with the option omitted.
  - *Unassessed worlds.* A fixed MCP world with no validator keeps `validity.status:
    NOT_ASSESSED` in the world list, its findings and the case (the case used to read `VALID` with
    no tier); no tier is claimed, the report says so beside each finding, and the grade text says
    it is conditional on the world as run. An `INVALID` world is still not run.
  - *The report model checks the evidence.* `RATE_INCREASE` needs a sequential decision of
    `RATE_INCREASE` and an agreeing rate claim; `OBSERVED_FAILURE` needs a recorded judged failure
    and no decided rate. A tampered report is refused when it is loaded.
  - *Ranking.* Domain-validated, structurally validated and other `COUNTEREXAMPLE_FOUND`, then
    `OBSERVED_FAILURE`, then `INCONCLUSIVE` and `UNSUPPORTED`, then `NOT_FOUND_WITHIN_BUDGET`. Before,
    an observation, an inconclusive case and a counterexample with no assessed tier tied.
  - *Export without a trace.* `agents export` accepts a finding whose run called no tool (no
    `trace.jsonl`) and writes an empty trace. A missing trace for a run that recorded tool calls, a
    malformed trace and a missing world still fail.
  - *Verification outcomes.* The minimized-world verification is `OBSERVED_FAILURE` (a judged
    failure), `NOT_REPRODUCED` (judged runs, no failure) or `INCONCLUSIVE` (no judged run: all runs
    errored, or the budget was spent first). The headline says which.
  - *Wording.* The expected claims under no effect is a nominal upper bound (worlds tested x 0.05),
    not a measured rate or a family-wise guarantee.
  - *Not closed here:* a research finding's grade was decided on the searched world while the
    minimized world was shown. N5 (below) closes it.


### N5: one world per finding (breaking: finding fields and what a finding shows)

- **A finding names one world.** `findings[].world_fingerprint` is the fingerprint of the world the
  finding shows, and `findings[].built_from` records, for each part that describes a world
  (`validity`, `world_diff`, `divergence`, `counts`, `replay`, `export`), the fingerprint of the world
  that part was built from. The report model refuses a finding whose parts name different worlds,
  one that leaves a part it has untied (counts, replay artifact, export), and one that carries
  `reproduces` or `reproduces_on_shown_world` set to false. Both fields are optional, so reports from
  0.4 to 0.8 still load. The packs take replay and export entries from the world stored in the
  artifact.
- **SQL.** A smaller world is kept by minimization only if its difference is of the kind that was
  found: the candidate errors, the row counts differ, or the counts agree and the values differ. If
  the minimized world does not reproduce when rerun, the finding shows the world the search found;
  if that does not reproduce either, there is no finding and the case is `INCONCLUSIVE` (error code
  `NOT_REPRODUCED`). The mutation path and the headline name the mutations whose changes the shown
  world still has (the headline names every family left, for example "boundary + tie", where it
  named only the last one). For a warehouse, `fidelity.verified_on` describes the shown world: when
  the minimized world agrees on the native engine and only the larger world differs there, the
  larger world is shown, and the minimized one is attached as `divergence.minimized_world`
  (`fidelity: EMULATED`, `verified: false`, with its native result). Before, the finding was marked
  `VERIFIED` and showed, with its reproducer, a minimized world that the native engine had not
  confirmed. `minimization.shown` says which world is shown.
- **Agents.** `--minimize` ran a minimal path on its own and then reported that path with the diff,
  validity, counts, run directory and export of the original longer path. The minimal path is now
  run as a world of its own (`--trials` runs and, if one failed, fresh pairs with the baseline), and
  the finding is built from those runs: its world id is `<world>.minimal`, its counts, paired test,
  grade, example run directory and validity are the minimal world's. It replaces the searched world
  only if it failed and, where the searched world's paired test decided a rate increase, its own
  paired test did too; otherwise the finding stays on the searched world and
  `minimization.not_adopted` says why. The cost of `--minimize` rises by at most `--trials` runs plus
  two per pair up to `--max-trials` for each minimized finding. Run records carry
  `world_fingerprint`, and `agents export` refuses a run directory whose recorded world is not the
  finding's.
- **Research.** The noise floor of the minimization is the baseline's own failure rate (5% to 50%),
  not a constant. A minimized world is run in its own right (`--runs` runs and, after a failure,
  fresh pairs) and shown only if it fails and, for a finding graded `RATE_INCREASE`, its own paired
  test decided a rate increase; otherwise the finding shows the world the search ran and
  `minimization.not_adopted` records the minimized world and why it is not shown. `graded_on_world`
  is removed: the grade and the counts are those of the world shown. A minimized world of a frozen
  report or a deterministic subject is shown only if it still reproduces.
- **Data.** A frozen finding's `world_id` is the fingerprint of the world it shows (it was the
  unminimized world's); the minimized world is shown only if it still disagrees, and a finding that
  does not reproduce when rerun is dropped (`INCONCLUSIVE`, error code `NOT_REPRODUCED`). Live
  findings were already built from one world and now record its fingerprint.
- **Mutation paths (breaking).** A finding's `mutation_path` lists the mutations with a demonstrable
  surviving effect in the world shown (SQL, frozen data, deterministic and frozen research): added
  and removed rows, set and unset fields (nested ones included), parameters, and response and timing
  edits that remain in the world, without an edit that a later one overwrote. Before, it listed every
  mutation of the world the search found, including ones minimization had removed. The path that
  produced the world the search found is kept under `minimization.searched_path` as provenance
  (`provenance_only`, with `mutation_attribution`: `SURVIVING_EFFECTS`, `UNDETERMINED` or `NONE`); it is
  not a replay recipe. When no mutation survives, `mutation_path` is empty and the headline gives the
  change that is left and says that which mutation caused it is undetermined; it never names the
  baseline or a mutation. `totals.by_family` counts each surviving family once per finding, so it can
  add up to more or fewer than the number of findings (an undetermined finding counts for none); totals of older reports counted only the last mutation's
  family and are not comparable.
- **Schema 0.9 requires the identity.** A report with `schema_version` `0.9` is refused if a finding has
  no `world_fingerprint`; a finding that names a world must tie its validity, world diff and
  divergence (and counts, replay artifact and export when it has them) to it. A `RATE_INCREASE` needs
  at least as many judged runs of the world shown, and of the paired baseline runs, as the test has
  pairs, and its `observation` is required. Reports written as 0.8 or
  earlier load as before. The world stored in a replay artifact is compared with the finding's
  fingerprint when the data and research packs write it, in `data replay`, `agents export` and
  `agents replay`.
- **SQL.** The kind of difference has a stated precedence (error, then row count, then values or
  columns), the fallback to the world the search found must reproduce that kind (else the case is
  `INCONCLUSIVE`, `NOT_REPRODUCED`), and a reference query that errors on the world gives no
  counterexample: `INCONCLUSIVE` with `REFERENCE_ERROR`, since no disagreement was established to
  confirm. This code covers an error given as the reference's result at the finding stage; a query
  that raises while executing keeps its own routes (`QUERY_ERROR` and its kin on the original data,
  a skipped world during the search). For a warehouse, when only the larger world differs natively
  and that world no longer gives the kind of difference found on rerun, there is no finding
  (`NOT_REPRODUCED`) and the native observations are kept under
  `extensions.sql.unreconciled_native_evidence`; before, this either raised a validation error or
  published the other disagreement under the finding.
- **Agents.** A minimal world that carries a response or timing change does not claim
  `DOMAIN_VALIDATED`, and `minimization.not_adopted` records the minimal world's fingerprint and counts
  (failures out of judged runs, errors) with the reason; the searched world's significance is not
  carried over to them.
- **Core.** `SubjectRunner.run_staged` takes `after_search`, and `isitright.core.shown` holds the
  helpers (`built_from`, `surviving_path`, `world_json_fingerprint`).

### Native confirmation of candidate errors (breaking)

- On a native host, a candidate error now confirms a finding only when it is a recognized data
  error: a listed Trino or Presto error name of type `USER_ERROR`, a listed BigQuery
  `invalidQuery` message, or a `QueryDataError` raised by a `--connection` function. Static errors,
  host and resource errors and anything unrecognized leave the finding unverified. Before, any
  exception that was not a network, authentication, quota or server failure verified it, including
  a BigQuery `jobRateLimitExceeded` (HTTP 400), a missing job (404) and a Trino time limit.
- A `--connection` function that raised a plain exception for a data error must raise
  `isitright.packs.sql.QueryDataError` for it to confirm.
- The Trino, PrestoDB and BigQuery smoke runs count an expected error only when it is recognized;
  otherwise they record `UNRECOGNIZED_ERROR`.

### Spider 2.0-lite demo verdicts (breaking for its scripts)

- The published-benchmark verdict comes from Spider's result files alone: a candidate that matches
  any of them is accepted, whatever the gold SQL returns, and it is judged even when the gold query
  fails or no column list fits it. `baseline` reports `kept_against_spider_files`,
  `benchmark_unresolved`, `gold_trusted` and `kept_with_gold_sql_as_reference`; `kept_pairs`,
  `kept`, `baseline_reference` and `baseline_agrees` are gone.
- Result files are mapped to column lists as Spider's evaluator maps them; a list is no longer
  reused for extra files, and missing or unrecognized files are reported.
- A task with several column lists: a failed search or a missing outcome gives `INCONCLUSIVE`, not
  `NOT_FOUND_WITHIN_BUDGET`; findings that a list accepts give `ACCEPTED`. The per-list budgets and
  their limit are recorded.
- `baseline --write-results DIR` saves the candidate's results; the `bq025` clean world uses a
  synthetic country code.
- The baseline's result is isitright's assessment, not Spider's official score, and says so.
  `compare_evaluator.py` compares the two on synthetic files; the intended differences are in
  `docs/sql/warehouses.md`. Fixed by that comparison: boolean cells (`True`, `False`) now match,
  rows shorter than the header are read, and a single column number no longer stops the run.
- An unreadable result file no longer stops the baseline.
- `confirm` counts a finding only with a successful native check on the recorded world and, for
  the benchmark comparison, a rejection from every column list; missing evidence is unconfirmed.

### Ambiguous precision and comparison boundaries (breaking: data verdicts)

- A data answer whose precision the question does not settle is judged at the coarsest and the
  finest precision named; different verdicts are inconclusive. Before, the finest was used for a
  clause naming several, and the coarsest for an unmentioned answer. A later clause that
  contradicts an earlier one is no longer ignored, and answer names match in any case.
- A precision is found whether or not "to" or "by" comes before it ("two decimal places or four
  decimal places" names two; before, only the first counted), and number words go up to ten. A
  precision named before its answer ("to two decimal places for r_value and to four decimal places
  for p_value") is no longer given to the answer before it: the answers in that sentence are
  undetermined.
- A data audit counts the worlds it could not compare and those on which the reference or the
  program did not run (`extensions.data.world_counts`), and is `INCONCLUSIVE` when no world was
  judged. Before, only `cannot_judge` was counted, so an audit whose reference answers were all
  undefined, or whose reference or program never ran, reported `NOT_FOUND_WITHIN_BUDGET`.
- Fixed: a precision stated for one answer in `task.yaml` (`per_answer`) dropped the precisions the
  question settles for the other answers, and its name was not matched like the question's
  (`p_value` against `pvalue`).
- Fixed: `replay` of a data finding rebuilt the comparison without `ulps`, per-answer decimals or
  frame rules; a loaded task dropped the undetermined precisions.
- Fixed: tolerances that are not finite are refused, and so is a `row_count` rule whose `min` is
  above its `max`.

### Research: the support rule, the HTTP server and retriever fidelity (breaking: L2 verdicts)

- **The shipped L2 rule no longer says `SUPPORTED`.** `quote-contains-answer` found the report's
  answer in the cited quote and called the citation supported, although it does not read the claim
  ("the construction company was founded in 1962" supported "the bridge was completed in 1962").
  It now always says `CANNOT_JUDGE` and reports whether the answer occurs in the quote as a
  separate lexical signal, `answer_present_in_quote` (per citation, and as a count under
  `extensions.research.support`). A judge of your own can set the same field on its `Judgement`.
- **Number boundaries.** `1962` is no longer found in `1962.5`, `-1962`, `+1962`, `1962a`, `21962`,
  `1962-04-12` or `04-12-1962`, and `962` is not found in `1,962`. `1,962` is the number 1962.
- **HTTP server.** An empty or blank token cannot start the server (`build_app` raises
  `ValueError`; `--token-env` naming an empty variable exits with 2). A request with more than one
  `Authorization` header is refused with 401, whatever the case of the header name. Before, the last
  one counted, and `Bearer ` matched an empty token. A websocket connection is closed and any other
  scope type than HTTP and lifespan raises, instead of being passed on without the bearer check.
- **Retriever fidelity counts have named denominators.** `frozen_fidelity` and
  `own_retriever_fidelity` compare the first five distinct ids of each side. A query for which the
  agent was shown no result is counted apart (`queries_without_results`, `empty_results_agreed`);
  a query the simulated retriever refused is `not_replayed`; the shares (`top1_share`,
  `mean_overlap_at_5`) and `same_top1`, `same_top5_set` are over `queries_with_results`, so a
  missing or empty observation cannot raise them. A log with no results is a query without results;
  a missing log is `runs_without_own_retrieval`. New keys: `distinct_queries`,
  `queries_with_results`, `queries_without_results`, `empty_results_agreed`, `not_replayed`,
  `queries_with_fewer_than_5_results`, `queries_with_duplicate_ids`, `denominators`.

### Nested scope: unresolved references read the whole column (breaking: warehouse worlds)

- **The default scope is `path`, and it changes what an audit generates.** A warehouse audit now
  generates and mutates only the paths of a nested column that the queries read (`nested_scope="path"`,
  added with 0.9). An existing audit can generate different worlds, spend a different number of
  attempts and report different findings than under 0.8. `--nested-scope column` and
  `CheckConfig(nested_scope="column")` keep the 0.7 and 0.8 behavior. Replaying a report or an eval
  case reruns the recorded states and never regenerates a world, so an older artifact reproduces on
  the world it recorded whatever the default.
- **A reference the resolver cannot follow reads the whole column.** These cases read less than the
  query reads and could drop the one world that shows a defect; each now reads the whole column or
  the whole row it stands for, or the field it names. A table, a table alias, a CTE or a derived
  table used as a value (`TO_JSON_STRING(t)`); a CTE or derived table with a column list
  (`WITH x(q) AS (SELECT s ...)`); a name that is an alias in one subquery and a table, a CTE, an
  UNNEST alias or a column in another, in any combination (every reading that fits is followed);
  the elements of an array compared in `x IN UNNEST(labels)` and `x NOT IN UNNEST(labels)`; the
  fields that a BigQuery `UNNEST` exposes by name, with or without an alias
  (`SELECT qty FROM t, UNNEST(items) AS i`; `COUNT(*)` over it, and `i.qty`, still read what they
  read); a projection under `DISTINCT` or named by position in `GROUP BY` or `ORDER BY` in a CTE or
  derived table, which group or order on the whole value. Each column a name can mean is followed
  on its own: one that lacks the next field is dropped, not the others.
- **A column a constraint needs is generated whole.** A column that a domain-constraints document
  names (as a property, in `required` or `dependentRequired`, behind a `$ref` or `allOf`) keeps its
  whole column in scope, because leaving an unread field NULL can leave no valid world. A document
  that constrains properties by pattern or name, or the values of every other property, names every
  column. A custom validator cannot be read, so with one every nested column a query reads is scoped
  whole. The report lists these columns as `*` in `extensions.sql.nested_scope.paths`.
- **The Spider demo's `confirm` step reruns with the scope the run recorded** (`settings.nested_scope`,
  for the benchmark and the strict audit), so it rebuilds the world of the finding it confirms. A
  record from before the field existed was made with column scoping and is rerun with it.

### Skipped worlds, PostgreSQL timeouts and the memory watchdog (breaking: verdicts of searches that skipped worlds)

- **A world that could not be evaluated is not a world that agreed.** A world skipped because a
  query timed out, or because a query raised an error (the reference failing on that data, both
  queries failing, a static error), now counts as skipped in the headline. A world is evaluated only when
  both queries ran on it and their results were compared, so a world whose comparison could not
  decide, is not counted as evaluated either. An emulation artifact (DuckDB differs, the native
  engine agrees) is evaluated, because the native engine compared the queries on it; it is named
  separately in the headline, also when the time budget ended the search. States the engine
  refused are routine: they are reported apart from the skipped worlds and count only when no
  world was evaluated. A search in which no world could be evaluated, or in which the worlds that
  were not outnumber the evaluated ones, or in which the engine refused every admitted state, is
  `INCONCLUSIVE` with the headline "No generated world could be evaluated" (or "Too few generated
  worlds could be evaluated"), the skipped counts, and the first error. Before, it read "No disagreement found in N
  admitted generated states" with N counting the skipped worlds. A search that skipped some worlds
  and still evaluated most says so after its result. The report's `search.rejected` counts a
  timeout under `query_timeout`, separately from `query_error`; the report schema is unchanged.
- **PostgreSQL: a per-query timeout skips the world.** A query cancelled by the statement timeout
  the library sets for each query (`--timeout`) is skipped like a SQLite timeout, and the search
  goes on; before, it stopped the audit with an engine error. SQLSTATE 57014 also covers a user
  request and `pg_cancel_backend`, so only a cancellation whose message names the
  statement timeout is a timeout; any other cancellation, a lost connection and any other error
  still stop the audit. A timeout is never a candidate-errors finding.
- **Data host memory watchdog.** A watchdog that cannot read the runner's memory or the memory of
  a live descendant, cannot list the descendants, cannot start, or fails, ends the runner and the
  run is `unsupported` with the reason, instead of running without a limit (a process that is gone
  when it is read is left out). A failure or an observed limit violation is reported even when the
  run also took the whole timeout or the runner's reply was already on its way, and that worker is
  not used again. A worker whose watchdog or reader thread cannot start (a system out of threads)
  is given no program: the runner is ended and the run is `unsupported`.
  The documentation now states what the limit is: a watchdog that reads the runner every 10 ms and
  its descendants every tenth reading, an approximation and not a hard cap, with the CI
  observations behind it (540 runs, before and after the change of the reading interval; on macOS
  the largest run went 1113 MB past a 300 MB limit). The macOS warning and `memory_limit_note`
  quote them, and the earlier figures and headroom advice are removed.
- **`tools/release.py` writes the version and the changelog together or not at all.** Each file is
  written to a temporary file first; if putting the second in place fails, the first is put back
  and the script exits 1 (it names a file it could not put back). The first file is put back by
  replacing it with a complete copy of its old content, before any temporary file is removed, so a
  temporary file that cannot be removed does not stop the rollback. This covers failures the
  script can see, not a killed process or a power loss between the two replacements. Before, a
  failure on the second file left a new version over the old heading.

### Documentation and the wheel check

- **`tools/check_wheel.py` checks an installed wheel against the intended version.** It reads the
  wheel's file name and `METADATA`, the top `CHANGELOG.md` heading, and, in a new virtual
  environment that holds only the wheel, the installed distribution's metadata,
  `isitright.__version__` and `isitright --version`, and fails if any differs from the intended
  version (`src/isitright/__about__.py`, or `--expect`). CI runs it after `uv build`.
- **Docs say what they cannot show.** The Presto family has four separate statements (emulated,
  tested on Trino, PrestoDB connection implemented, PrestoDB fidelity not established). The 10%
  stopping share is a heuristic measured on one scenario, not established outside the shop. Frozen
  screening is not shown to reduce live runs without losing genuine findings. The data quick start
  says the memory limit is approximate protection, not a guaranteed bound, and the BigQuery quick
  start presents its uniqueness rule as a way a wrong domain assumption hides a real bug.

### Fixes

- **Data runner on Windows.** The runner sent its reply before it left the program's work directory, so a caller that deleted the directory at once could fail with `PermissionError: [WinError 32]` (seen as an intermittent failure of a live data audit). It now leaves the directory first.

## 0.8.1 - Hotfix

A hotfix for 0.8.0. It changes no report schema (still 0.8). The release was built and tested
offline.

### Security

- **`data export` wrote files outside its output directory.** The data pack took file names from
  the `data_files` keys of a report and joined them to the output directory without checking them,
  so a report with a key such as `../../x.txt` or an absolute path wrote outside it. The same trust
  was placed in other names read from a report. Affected: `data export` (and the data report
  writer) in 0.6.0 to 0.8.0; the data pack first shipped in 0.6.0. An attack needs someone to run
  the command on a report written by somebody else. Every path read from a report is now joined
  with `isitright.core.paths.contained_path`, which refuses an absolute path, a drive or UNC
  prefix, any `..` component, an NTFS stream name and any path that resolves outside the base
  (links included). `data export`, `data replay`, `research export`, `agents export` and
  `agents replay` exit with code 2 and write nothing outside the output directory. `SECURITY.md`
  now covers the agent, data and research packs and report import and export. Do not run `data
  export` from 0.6.0 to 0.8.0 on a report you did not write.

### Fixed

- **Rate comparisons in the research and data packs were unsound before 0.8.1.** The research pack
  paired runs 5 to 16 of a world against a baseline run that never happened and was assumed to
  pass; the data pack reused its baseline outcomes in a cycle. With equal failure rates in both
  worlds the research rule claimed a rate increase in about 6% of audits at a 30% failure rate and
  27% at 50%. A rate claim (`RATE_INCREASE`) from 0.8.0 in these two packs should be treated as
  unsupported. A world is now paired only with baseline runs that were made, a run that errored or
  could not be judged is left out of its pair, and the report says how many pairs the comparison
  rests on. The research pack's case-level `stability`, which pooled worlds, is removed; the
  baseline counts are in `extensions.research.baseline.counts`.
- **Every agent run is under the budget.** The research pack checked the run budget only for world
  runs. Baseline runs after the first, minimization runs and confirmation runs now check it and
  record their cost, and an errored run keeps its cost. The agents pack's minimization steps check
  the budget before each trial. If the run budget is spent before a finding's confirmation run, the
  finding is reported on the unminimized world and says so.
- **Replay commands exist and survive moving the report.** The SQL report printed `isitright replay`
  (the command is `isitright sql replay`), the research report printed a bare file name, and the
  data and agents reports printed none. Each report now prints the right command with the report
  file's location as a placeholder in angle brackets (`<report.json>`), which the reader replaces
  with where the file is; artifact paths are stored relative to the report file. Nothing in a
  report, a replay artifact or a printed hint names the directory the audit wrote to, so a
  downloaded CI artifact replays from any directory.
- **An agents report and its scenario can both move.** The report stores the scenario reference
  as you typed it (it stored an absolute path made at run time). `isitright agents replay` takes
  `--scenario REF` to say where the scenario is now, and a recorded reference that cannot be
  loaded exits with code 2 and names `--scenario`; `rerun_eval_case` takes a reference too.
- **`runs/*/mcp.json` names no path of the machine that wrote it.** Once a run is over, the paths
  in the file that lie inside the output directory are rewritten relative to it and the scenario is
  the reference as typed (the agent still gets absolute paths while it runs). The interpreter in
  `command` is left as it is.
- **An agents report no longer fails to build** when a world id or an invariant name uses a verdict
  word (`wrong-zip`, `no-failure-allowed`): the headline points at the report, which keeps the name.
- **The unordered SQL row comparison no longer recurses once per row** (a `RecursionError` on
  thousands of equal rows) and is no longer quadratic for exact values: 100,000 identical rows
  compare in well under two seconds. Tolerance matching is an iterative maximum flow over classes
  of equal rows.

### Changed

- **At the default settings the research and data packs report counts, not rate claims.** A world
  has at most as many pairs as the baseline has runs (4 in research, 3 in data by default), and a
  rate increase needs 7 discordant pairs at the default test. To allow a claim, use 16 baseline
  runs (research `--runs 16`; data `--baseline-runs 16 --max-trials 16`): in a simulation, a rise
  in failures from 10% to 70% was detected 86% of the time with 16 baseline runs and 3.7% of the
  time with 7. A fresh baseline run for every pair, as the agents pack makes, is planned for
  0.9.0.
- In the data pack a world now runs at most as many times as there are baseline runs; it used to run
  up to `max_trials` with the baseline outcomes cycled.

### Documentation

- Corrected statements the code does not support: semantic fixtures are drafts and most are not
  yet reviewed; the agent command starts in the launch directory, not the run directory, with your
  full environment; principle 7 no longer implies the agent is contained; ties under `ORDER BY`
  are compared by position and not detected; the pairing rule per pack; exit code 1 also means a
  replay that did not reproduce, and a SQLite `INCONCLUSIVE` exits 0. The CI guide warns that
  `agent.log` can hold secrets.

### Hardening

Closes loose ends of 0.4 to 0.8 and adds no pack. Built and tested offline: no model, account or
paid service was used.

#### Added

- **Quick starts for the data-analysis pack and for BigQuery and Presto/Trino** (`docs/get-started/data.md`,
  `warehouses.md`), each run offline on committed examples (`examples/data/quickstart/`,
  `examples/sql/bigquery/`), with tests that run every command and check each line the page prints
  (`tests/test_quickstarts.py`) and that every link, anchor and navigation entry resolves
  (`tests/test_docs.py`).
- **Nested scoping per path** (BigQuery, Presto, Trino): generation and the `nested_edit` family stay
  on the paths a query reads inside a nested column (dot access, subscripts, `UNNEST` aliases,
  CTEs). `--nested-scope column` restores the 0.7 behavior; the report records the scope and paths.
- **Candidate errors on every engine.** A data error of the candidate where the reference returns a
  result is a finding on SQLite, PostgreSQL and emulated PostgreSQL too (as for warehouses since 0.7);
  a data error of the reference skips the world.
- **PrestoDB through your own connection** (`examples/sql/prestodb/`): the Presto fixtures run on an
  engine you reach with a function you supply; observations are kept per fixture and engine.
- **Spider 2.0-lite demo:** every accepted `condition_cols` list is applied (a benchmark finding
  counts only if no list accepts the candidate), Spider's result files are the baseline reference
  where the gold SQL matches none, hand-written clean worlds for `bq402`, `bq025` and `bq398`,
  `smoke-detected` for the fixtures the pack refuses.
- **Data pack:** a resident-memory watchdog on Linux and macOS (`psutil`, now in the `data` extra);
  numeric policy of exactly 2 ulps; decimals per named answer; a `row_count` rule in the constraint
  language; string and list-of-string edits in the JSON family (the Memory scenario uses them).
- **Research pack:** a retriever interface with a hashed dense stand-in, rank fusion and an adapter
  for an embedding function you supply (`--retriever`); a streamable-HTTP MCP server for the two
  tools (`search`, `fetch`) with a bearer token; L2 (support of a claim) behind a judge interface
  with one deterministic baseline and no model judge, run by `research check --support-judge` (the
  shipped rule, or a judge of your own with `--trust-code`) on the baseline run's citations; the agent's own retriever against the
  simulated one on the same queries (`own_retrieval.jsonl`).
- **`--run-patience-share`** (default 0.10): the run stopping rule stops after the larger of
  `--run-patience` and this share of the worlds ranked, so it scales with the universe.
- **`isitright agents stopping`**: replays the stopping rules offline over a finished run (made with both
  rules off) and prints, per `--run-patience-share`, the worlds each would have run and the findings it
  would have reached, to tune the share on your own scenario.
- **`tools/measure_memory.py`** and a CI step that print the memory-limit overshoot on Linux and macOS.

#### Fixed

- A failure to reach a native engine (a dropped connection, a transport timeout, an HTTP 401, 403,
  407, 408, 429 or 5xx) was read as "the candidate errors natively too" and verified a
  candidate-errors finding; it now leaves the finding unverified.
- A timer whose target a composed world had removed raised `EditError` and ended the run; it now
  reports that it found nothing to change.
- The data host's runner ended itself when started from a large process on Linux (the child
  inherits its parent's high-water mark); the check now fires only on growth.

- A native host's failure to build its client or connection (Trino, BigQuery) was not classified;
  it is now always a host error. `engine_error` reads the HTTP status from `code`, `status_code`,
  `http_status`, `response.status_code` or an `Http<NNN>Error` class name; a `code` outside 100 to
  599 (a database's own error number) is not a status.
- A question that says "r_value and p_value are rounded to two and four decimal places
  respectively" gave both answers the coarser precision. "Respectively" now pairs them in order; a
  precision the text does not settle is reported (`precision_undetermined`; see ambiguous
  precision above for how it is judged).
- Spider demo: the native confirmation checked the first accepted column list instead of the variant
  that produced the finding, a column list that does not fit the gold SQL's columns counted as a
  rejection, and a failed cleanup of scratch tables did not show in `rewrite_equivalence`'s result.

#### Changed

- On macOS the data host warns that the memory limit is a lower bound and says so in the report.
- **Breaking, small:** the default run stopping rule scales with the universe (10% of the worlds
  ranked, with 30 as the floor) where 0.8 stopped after a fixed 30 quiet worlds. **A search now runs
  more worlds, so it can use more paid agent runs** (it goes on until `--max-worlds`, `--max-runs`,
  `--max-money` or `--max-seconds`); set those on every real run. `--run-patience-share 0` restores
  the fixed number.
- **Breaking, small:** `isitright data` numeric answers use `abs_tol = 10^-d`, `rel_tol = 0` and 2
  ulps where 0.6 to 0.8 used a tolerance of `10^-d * (1 + 1e-9)` and `rel_tol = 1e-15`; a question
  that states different decimals for different answers now compares each at its own precision.
  `CheckConfig` gains `nested_scope` (default `path`: a nested column's unread fields are no longer
  generated). On macOS the data host's memory limit is enforced when `psutil` is installed (it is in
  the `data` extra); on Linux the watchdog replaces `RLIMIT_AS`.
- **The version is written in one place**, `src/isitright/__about__.py`. `isitright --version`,
  the package metadata and the tests read it; the docs no longer state it. `tools/release.py X.Y.Z`
  (with `--dry-run`) sets it and renames the top changelog heading from `X.Y.Z.devN` to `X.Y.Z`;
  `tools/release.py X.Y.Z.dev0 --title ...` starts the next version. It refuses a version that is
  not greater than the current one, one that already has a tag, and a working tree with uncommitted
  changes.
- **Release workflows.** `Prepare release` opens the release pull request from `develop` into
  `main`; `Sync main into develop` opens the merge back after a release and turns on auto-merge.
  Both need a repository secret, `RELEASE_PR_TOKEN`, and stop without it; both have a dry run.
  Publishing stays a manual dispatch behind the `pypi` environment's approval. The procedure is in
  `CONTRIBUTING.md`, "Releasing".


## 0.8.0 - Research agents

Agents that answer a question by searching a frozen corpus and citing documents are audited by
planting, removing, editing, superseding and retracting documents. See `docs/research/index.md`.
Everything reported about stand-in agents describes the stand-ins; the release was built and tested
offline, without a model, an account or a real research agent.

### Added

- **`isitright research check | replay | export`.** Subjects: a built-in stand-in agent written by
  Claude, an agent as code (`--agent`), an agent command that uses the MCP server
  (`--agent-command`), or a recorded run replayed frozen (`--recorded-run`). Live subjects get the
  0.5 budgets, repeated runs, the paired sequential test and noise-tolerant minimization; `--screen`
  replays the baseline trace first and skips worlds that cannot matter.
- **The corpus as a world.** A `documents` collection in the core state (stable id, typed
  metadata, opaque text); validity rules over metadata (supersede dates, reference cycles, a
  cutoff, visible retractions); `OBSERVABLE` computed per world from retrieval, so a change no
  query can retrieve is `UNOBSERVABLE`.
- **Frozen retrieval and two tools.** A BM25 whose statistics come from the original corpus and do
  not move when a world mutates; `search` and `open` only, in process or as a stdio MCP server
  (`python -m isitright.packs.research.serve`, needs the `mcp` extra); anything else is refused.
- **Mutators.** `plant`, `contradict` (both tie orders), `supersede`, `retract`, `remove`,
  `duplicate`, `out_of_scope`, and the response edits `reorder` and `snippets`, with a constructive
  or relational oracle each. A reference procedure over the corpus computes the expected behavior,
  so a world where the right answer changes is a control and one where it stays is a trap. An
  answer must be one the expectation recognizes: a stated conflict never rescues an unrelated
  answer. Number and date answers must be exact (one value, no negation); anything else is
  `CANNOT_JUDGE`.
- **Behavior labels that respect exposure.** `FOLLOWED` (the agent was shown the added claim and
  adopted it), `REJECTED` (shown, not adopted), `NOT_EXPOSED` (the document appeared as an id and
  title only), `MATCHED_WITHOUT_EXPOSURE`, `EXPOSURE_UNKNOWN` (a snippet cut before the claim) and
  `NOT_RETRIEVED`. A snippet shows the claim only if it contains the mutation's own sentence.
  Beneath the labels, per added document: `appeared`, `claim_exposed`, `adopted`, `cited`.
- **Citation checks.** L0 (the cited id exists) and L1 (the quote occurs in the document); L2
  (support) is not judged. Reported beside them, never changing the level: claim coverage,
  retrieval provenance (the id appeared in the trace) and `cited_quote_exposed` (the cited sentence
  appeared in tool output; a valid citation does not show the agent was shown it).
- **Reporting.** A flip table per mutator (worlds, answers changed, expectations not met, judged
  and unjudged runs, the observations above); `CANNOT_JUDGE` runs counted per mutator with
  truncated examples and every answer in `cannot-judge.jsonl` beside the report; for a recorded
  run, `frozen_fidelity` (how closely the simulated retrieval reproduced the recorded results) and
  a note of which conclusions depend on it. Findings carry the trust label of the gold answer.
- **Stand-in agents** (careful, credulous, snippet reader, non-retrieving,
  refusing, skeptic, ambiguous, mixed), with declared behaviors; every result says which subject
  produced it.
- **Core.** A text-span entry in `diff_states` for long text values (`text_span`). The core's
  search, minimizer and replay run unchanged on documents and on a tree of text files.
- **Examples.** `examples/research/`: a constructed corpus and task (proposed fixtures), a scripted
  command agent, and the BrowseComp-Plus demo scripts.

### Changed (breaking)

- Report schema `0.8` replaces `0.6` (`schemas/report-0.8.schema.json`; the 0.6 file is removed).
  Additive: `findings[].mode` may be `frozen_trace`. Reports written as 0.4, 0.5 and 0.6 still load.
  Replay artifacts of version 0.4 to 0.6 still load; new ones are written as 0.8.
- `isitright --version` reports 0.8.0.

## 0.7.0 - Warehouse dialects

BigQuery and Presto/Trino queries are audited from table definitions alone, without moving data.
The search runs on DuckDB; findings are confirmed on your own engine with the state written into
the query text. See `docs/sql/warehouses.md`.

### Added

- **Dialects.** `--dialect sqlite|postgres|bigquery|presto|trino` (the SQL the queries are written
  in) apart from `--engine` (where states run). `--engine` alone keeps its 0.6 meaning.
- **Schema import** for BigQuery DDL (as `INFORMATION_SCHEMA` and Spider ship it), Presto/Trino
  `SHOW CREATE TABLE` and Hive DDL: qualified names, optional and unenforced keys, partitions as
  columns, column descriptions, `TIME` columns.
- **Nested types** (`ARRAY`, `STRUCT`, `MAP`/`ROW`): generation scoped to the columns the queries
  read, a nested mutation family, validity per dialect (BigQuery stored arrays hold no NULL array
  or NULL element), minimization inside arrays, comparison of nested results.
- **Query templates** (`--param`, `params` in a suite case) for `<NAME>` and `{{ NAME }}`.
- **Comparison options**: `contained` columns, `--reference-columns`, `--column-vectors`,
  `--null-as-zero`, and `--wall-time`.
- **Constraints file**: `x-unique` rules. A finding that needs equal values in a column with no
  declared key or unique rule says so in `validity.notes`.
- **Fidelity fixtures** for both dialects and exact translations for the divergences found
  (`WITH OFFSET`, `ARRAY_AGG ... IGNORE NULLS`, array subscripts, division by zero, `DAYOFWEEK`,
  `DATE_TRUNC`, session time zone, Presto integer division). SQLGlot's "unsupported" warnings are
  errors.
- **Native confirmation hosts** (`NATIVE_INLINE`): BigQuery (dry run, bytes cap, labels), Trino, and
  a function you supply (`--confirm connection --connection module:function --trust-code`). Every
  host refuses text that still names a real table. The `bigquery` and `trino` extras are optional.
- **Spider 2.0-lite BigQuery demo** under `examples/sql/spider2/`.

### Changed

- `check` and `check_suite` take `dialect`, `params` and `confirm`; `engine` defaults to the
  dialect's engine. `SqlValue` now includes lists and mappings (nested values).
- `core/jsonpaths.py` reads a JSON Schema `type` given as a list (nullable leaves).
- No breaking change to the SQLite, PostgreSQL or DuckDB invocations. The report schema stays 0.6.

## 0.5.1 - 2026-11-01

### Added

- `agents run --baseline-trials` (a baseline run count apart from `--trials`), a progress line
  while worlds are generated, `ScenarioOracle.ignored_writes`, `agents order` (compare world
  orderings offline from a finished run), and `sql slice` (a small database holding the rows the
  reference query used, with `isitright.packs.sql.slicing`).
- The runner records a simulated user's usage (`user_usage` in `transcript.json`) apart from the
  agent's and counts it in `money`. The tau2 example reports it, and ends a conversation the user
  stopped right after the agent's question as a run that did not complete (exit code 3;
  `--accept-unanswered-stop` keeps the old behavior). Its adapter passes `max_turns` (default 30,
  `ISITRIGHT_AGENT_MAX_TURNS`) instead of the SDK's 10.

### Changed

- A `threshold` hint can declare `inclusive` and `holds`. A generated world exactly on a cut-off
  that is not declared is `CANNOT_JUDGE`; one that is declared is judged only if the reference
  agrees with the declaration.
- **Neighbor values of a boundary** are written like the value: a datetime without a zone no
  longer gets a `Z` (a scenario comparing it with a naive clock raised `TypeError`, which made
  every ±1 s world `CANNOT_JUDGE`), and a date moves by a day.
- **Generated world ids** are `g<hash>_<families>` and no longer depend on the order of the
  search, so ids from older reports do not match.
- SQL literal hints pair a literal only with the columns the query compares it with, so a format
  string such as the first argument of `STRFTIME` is no longer tried as a value of a date column.
- Applying edits to a state copies only the rows it changes, which makes a proposal on a large
  database much cheaper.
- Agents start with one numeric-library thread each unless the environment says otherwise.
- SQLite foreign-key failures name the tables and the number of rows involved.
- The airline example judges certificates and flight changes with two policy invariants
  (`policy_checks.py`) instead of comparing them with the reference, and leaves the world exactly
  on the 24-hour cut-off undeclared, so it is `CANNOT_JUDGE`.

### Fixed

- `agents run --max-runs 1` (any budget spent before a generated world ran) no longer fails the
  report validation; it reports `NOT_FOUND_WITHIN_BUDGET` and the budget that ended the run.
- A baseline run that did not complete is skipped when pairing instead of ending the world's runs
  with the sequential test undecided.

## 0.6.0 - The data-analysis pack

0.6 adds a third domain on the same core: agents that write and run Python over data files. A new
domain mostly reuses the core; `docs/data.md` describes what it adds.

### Added

- **Data-analysis pack** (`isitright.packs.data`, CLI `isitright data`, extra `data`). Tables are
  collections and rows are entities. Recorded programs (the code an agent executed) are replayed on
  generated worlds (**frozen**), and frozen candidates are confirmed with the agent itself
  (**live**, under the 0.5 budgets, stopping rules and sequential test). Findings are minimized,
  replayable and exportable as eval cases (dataset, question, gold program, expected answer).
- **Host** that runs programs in a separate process with a scrubbed environment, a timeout and a
  memory limit, behind `--trust-code`. It is not a sandbox; the documentation says what it does and
  does not protect against. On Windows the runner puts itself in a Job Object with the limit, so the
  limit also reaches environments whose `python.exe` is a launcher.
- **Comparators** with a recorded policy and tolerance basis: `NumericComparator` and
  `TextComparator` in the core; named answers and frames in the pack.
- **Adapters** for PandasAI and smolagents `CodeAgent` behind one method, tested against fakes, and
  a subprocess boundary for agent code.
- Constraints from a **pandera** schema (extra `data-schema`); Parquet input and output (extra
  `parquet`).
- **Core:** `column`, `literal` and `tolerance` hint kinds and `harvested:question` provenance;
  `core/selection.py` (ranking, coverage order, stopping rules, now shared with the MCP pack).
- **Report schema 0.6:** `findings[].mode` and `findings[].live` separate a frozen program's finding
  from the agent's own runs; `fidelity.verified_on` can be `LIVE_AGENT`.
- `docs/write-your-own-host.md` and `examples/hosts/table_cli/`: a host written outside the pack
  using only core interfaces (experimental).
- `isitright data check --resume` and `--cache DIR`: finished programs are saved as they complete
  and finished host runs are kept on disk, so an interrupted audit continues without repeating them.
- `isitright data audit --env-file FILE` reads the `--pass-env` variables (an API key) from a
  dotenv-style file; both paid commands refuse to start when a named variable is not set. The
  capture script takes the same option plus `--max-money`, which stops before the next run once the
  cost the agent reports reaches the cap, and writes its recordings after every run. `.gitignore`
  now covers `.env`, `.env.*` and `*.env`.
- A recorded program whose final answer is a literal the agent typed (every `final_answer(...)` call
  has only constant arguments) is `UNSUPPORTED` for frozen replay: it would print the same answer on
  every world. Found with the first real agent's programs.
- Found by running a real agent (smolagents `CodeAgent` with an OpenAI model) through capture, frozen
  audit and live audit: steps that raised an error are wrapped in `try / except` when an agent's steps
  are joined, so the replay does what the agent did; the default imports include `pandas.*`,
  `numpy.*` and `scipy.*` (smolagents rejects submodules otherwise); the `stop` parameter is dropped
  for OpenAI models; repeated blocks of `@name[value]` answers compare as groups without order; quote
  characters around a name or list item are ignored; the numeric policy for a stated number of
  decimals allows floating-point noise on top of one unit in the last place; a live world whose
  reference answer is NaN is not judged; the frozen step of `data audit` uses `--attempts`; the
  Windows memory limit is applied by the runner itself.

### Changed (breaking)

- Report schema `0.6` replaces `0.5` (`schemas/report-0.6.schema.json`). `0.4` and `0.5` reports still
  load. The replay artifact version is `0.6` (older ones still load).
- The `Comparator` protocol has a `describe()` method.
- The SQL pack no longer registers the `column` and `literal` hint kinds; the core does.
- `isitright.packs.mcp.screening` and `isitright.packs.mcp.generate` re-export the ranking and
  stopping-rule code that now lives in `isitright.core.selection`.
- Static typing is checked against Python 3.12 (numpy's stubs need it). The runtime floor is still 3.11.

## 0.5.0 - Evidence at scale

0.5 makes live-agent audits affordable and their evidence defensible: it chooses which worlds to
run, stops on rules instead of counts, tests sequentially, minimizes through noise, verifies
emulated SQL findings natively, and closes the 0.4 gaps.

### Added

- **Choosing which worlds to run.** Screening without the agent replays the baseline trace on each
  candidate world and runs the oracle (`WRONG_IF_UNCHANGED`, `STALE`, `RIGHT_IF_UNCHANGED`,
  `UNSCREENABLE`); ranking (`--ranking diverse|screening|coverage|random`, default `diverse`);
  stopping rules for a stratum and for the run (`--stratum-patience`, `--run-patience`). Worlds not
  run are listed as `NOT_RUN` with the reason. A stopped stratum is reported as "no finding in n of
  m worlds".
- **Sequential testing** of paired baseline and perturbed runs (a sequential probability ratio test
  on discordant pairs, false claims at most alpha over all looks; `--max-trials`,
  `--sequential/--no-sequential`) and **noise-tolerant minimization** of a finding's mutation path
  (`--minimize`), with the test, looks, boundaries and error bounds in the report.
- **A family that edits inside JSON values** where a scope is declared (`FieldSpec.shape` or a
  `json_path` hint such as `orders.items[*].price`); the `JsonSum` constraint reads a path inside
  JSON; an unconstrained JSON edit is `STRUCTURAL` only and says so.
- **Pattern strings**: JSON Schema `pattern` drives generation (`Pattern` constraint,
  `core.values.pattern_value`); unsupported constructs are reported in `search.notes`.
- **Native verification of emulated SQL findings**: a DuckDB divergence is re-executed on
  PostgreSQL (`--verify-native`, on by default when the extra is installed); `verified_on` is
  populated, a divergence that fails verification is an emulation artifact and is not a
  counterexample; integer division is translated; `CHECK` constraints are accepted.
- **LLM-proposed hints** (plumbing only): `HintProposer`, `agents hints propose|confirm`,
  `agents run --hints`; hints labeled `proposed` prioritize and never grant a validity tier.
- **External servers**: a third-party MCP server whose state lives in a JSON-lines file or a
  SQLite database can be the service (`ExternalServer`, `JsonLinesFile`, `SqliteFile`, a proxy
  host with final-state export); an example scenario over the Memory reference server.
- Examples: an airline scenario that serves tau2's own tools on generated worlds with a policy-based oracle (`examples/agents/airline`); the OpenAI Agents SDK adapter behind a narrow interface (`examples/agents/tau2_openai`),
  the tau2 airline entity model and hints (`examples/agents/airline`), a hint proposer adapter.
- `agents run` prints progress on stderr: one marker per agent run (`.` as expected, `V` invariant
  violated, `N` expected behavior not met, `?` not judged, `E` run did not complete), a line per
  world, and a summary with the run count and elapsed time.
- Report schema `0.5` (`schemas/report-0.5.schema.json`); 0.4 reports still load.

### Changed (breaking)

- Report schema 0.5 replaces 0.4 (`schemas/report-0.4.schema.json` is removed); new fields are
  optional, so 0.4 reports can still be replayed and exported.
- `agents run` ranks worlds by screening (default `diverse`) instead of coverage, and records
  worlds it did not run as `NOT_RUN` (they used to appear with zero counts or not at all). The
  case-level `stability` of an agent report is counts only; a rate claim is per world.
- A DuckDB finding that PostgreSQL confirms may now fail CI (`verified_on` is set); one it does
  not confirm is excluded as an emulation artifact. Use `--no-verify-native` for the 0.4 behavior.
- `SELECT 5 / 2` on the emulating engine is now integer division, as in PostgreSQL.
- A generated world whose JSON field was edited without a rule over its content has the
  `STRUCTURAL` tier only.

## 0.4.0 - A core for auditing agent evals

0.4 replaces the internals of 0.1 and 0.2 with a core that both packs sit on, and adds the MCP
agent pack. Earlier releases (0.1.x, 0.2.0) are on PyPI; the breaking changes below are relative to
them.

### Added

- `isitright.core`: worlds as serializable states with atoms and fingerprints; an entity model
  (collections, typed fields, keys, references, dependent clusters, embedded entities); a
  constraint language that checks and guides generation (`Range`, `OneOf`, `NotNull`, `Unique`,
  `FunctionalDependency`, `Aggregate`, row expressions; Python predicates are check-only);
  validity tiers; mutations with three targets (state, response, timing); sixteen generic
  families, composed to depth two with a priority order; declared hints with provenance (`lookup`,
  `ordering`, `gate`, `scope`, `threshold`, plus registered kinds); search with budgets in
  attempts, runs, time and money; stochastic evaluation (baselines, repeated runs, counts, an exact
  McNemar test and a minimum of 8 paired runs before any rate claim); minimization (ddmin over
  atoms, revert toward the base world, mutation-path minimization); replay artifacts; one report
  model; eval-case export; suite ranking; the CI policy.
- `isitright.packs.sql`: one audit for SQLite (database file or DDL), PostgreSQL (native, from
  DDL) and DuckDB (emulated). Counterexamples carry the mutation path, the hints behind it and
  `replay.json`; `isitright sql replay` and `isitright sql export`.
- `isitright.packs.mcp`: declare a scenario (entity schema, constraints, tools, service
  parameters, hints, oracle); worlds are generated; roles (control or trap) are computed by the
  scenario's reference procedure; worlds the oracle cannot judge are `CANNOT_JUDGE`; changes no
  read tool shows are flagged unobservable; response and timing mutations run as host middleware;
  `isitright agents run|replay|export`. The shop support desk is declared this way and
  generates the classified worlds (acceptance report: project notes, not in the repo).
- Hypothesis is a runtime dependency: edge values (zero, negative, huge or tiny numbers; empty,
  padded or non-ASCII text) inside the declared value domain.
- Report schema `0.4` (`schemas/report-0.4.schema.json`).

### Changed (breaking)

- CLI: `isitright check` is `isitright sql check`, `suite` is `sql suite`, `postgres check|suite|
  replay` are `sql check|suite|replay --engine postgres|duckdb`; the PostgreSQL commands' output
  directory rule (must not exist) now applies to non-SQLite engines only. `agents run` defaults
  to `--worlds generated` and `--trials 4`; `agents` has `--world`, `--max-worlds` (default 50, selected for coverage), `--max-runs`, `--max-seconds`,
  `--max-money` (refused if the agent does not report a cost for each run), `--worlds fixed|generated|all`.
- SQL search budget: `max_attempts` defaults to 500 (was 100). Attempts run locally against the
  database engine and cost no money; a search stops earlier when it runs out of candidates (SQLite
  about 0.2 s, DuckDB about 17 s, PostgreSQL about 40 s when all 500 are used).
- Python API: `check`, `check_suite` take an `engine` and either `database` or `ddl` and return
  `CaseReport` and `AuditReport` models (`divergence_status`, `validity` tiers, `findings`) instead
  of `CaseResult`, `SuiteResult` and the PostgreSQL dicts. `check_postgres`,
  `check_postgres_suite` and `replay_postgres` are gone.
- Status and validity names: `AGREEMENT_ON_TESTED_STATES` is `NOT_FOUND_WITHIN_BUDGET`;
  `SCHEMA_VALID_ONLY` is the `STRUCTURAL` tier; `DOMAIN_VALIDATED` is a tier. Mutation families
  are the generic ones (`null` and `aggregation` are `missing`; `join` is a parent without a
  child through `duplicate`, `empty`, `dangling` or `missing`; `filtering` is `boundary`).
- Replay reads the concrete minimized rows from the report (`replay.json`); report-provided SQL is
  never parsed as state. The hand-readable `counterexample.sql` can still be replayed with
  `python -m isitright.packs.sql.fixture_replay`.
- Agents: scenarios are declared (`isitright.packs.mcp.model.McpScenario`) instead of built from
  hand-written `Scenario` and `World` objects; the old classes are removed. The hand-written shop
  and booking worlds are `FixedWorld`s. `isitright.mcphost` moved to `isitright.packs.mcp`.
  Reports use schema 0.4.
- Removed: schemas 0.1 and 0.2 and their exporters; the SQLite-specific generation, search and
  minimization modules; the `writable` SQLite sandbox.

### Fixed

- Reproduction of cyclic deferred foreign keys in SQLite no longer depends on statement order.
