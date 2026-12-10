# Validity and fidelity

A counterexample is only useful if the changed world could exist, and only trustworthy if you know
where the outputs were computed. isitright reports both, separately.

## Constraints: saying what is allowed

A **constraint** is a rule about which states are valid: `income >= 0`, "every order belongs to an
existing customer", "payments sum to the order total". Some come free: keys, types, references and
the database's own `CHECK` constraints. The ones that matter most you write yourself, because only you
know what your system guarantees.

Constraints do two jobs:

1. **Check.** A candidate world that breaks a rule is rejected before it runs, and counted in the
   report under `search.rejected`. Every [minimization](minimization-and-replay.md) step re-checks, so a shrunken world is still
   valid.
2. **Guide generation.** A rule is data that generators can read, not just a yes/no test. A range
   rule tells the value generator which edges to try, and an aggregate rule such as "payments sum to
   the order total" lets the `split` family build two payments that add up, instead of generating
   random ones and rejecting nearly all of them.

The constraint kinds are `Range`, `OneOf`, `NotNull`, `Unique`, `FunctionalDependency`, `Aggregate`,
`RowExpr` (a row-level expression), `JsonSum` and `Pattern`. How you write them depends on the pack:

| Pack | How you write constraints |
|---|---|
| SQL | A JSON Schema file (`--constraints`), plus `CHECK` constraints in your DDL. See [Domain constraints](../sql/domain-constraints.md) |
| Agents | Python objects such as `Aggregate(...)` and `RowExpr(...)` on the [scenario](../agents/write-a-scenario.md)'s `WorldSpec` |

A rule written as a plain Python predicate works as a check but cannot guide generation. The report
lists such rules as check-only ("rules generation could not use"), because a tight check-only rule
makes the search reject most of what it generates.

## Validity tiers

Not every valid state is equally believable, so a state gets a label for the strongest set of rules
it passed. A candidate passes the tiers that apply to it, and the report lists the tiers reached.

| Tier | Meaning | Example |
|---|---|---|
| `STRUCTURAL` | Keys, types, references and engine constraints hold | A foreign key points to an existing row |
| `DOMAIN_VALIDATED` | Every domain rule you provided holds, [a declared rule covers everything the world changed](#what-covers-a-change), and no reply was edited in a way its tool does not declare | `income >= 0`; payments sum to the order total |
| `REACHABLE` | The state can arise through the service's own operations | Built by the `prior_operation` family |
| `TASK_CONSISTENT` | The task's story still makes sense in this world | The customer named in the task exists, unless the [mutation](worlds-and-mutations.md#mutations) tests exactly that |
| `OBSERVABLE` | The agent can see the change through some read tool | A refund that no tool exposes is unobservable |
| `SIMULATOR_CONSISTENT` | A simulated user's knowledge matches the world | Reserved; there is no simulated user yet |

Other values are `INVALID` (rejected before execution), `INDETERMINATE` and `NOT_ASSESSED`.

### What covers a change

New in 0.9. Holding every rule is not enough: a rule about one column says nothing about a change to another. A world is `DOMAIN_VALIDATED` only when a declared domain rule covers each thing its mutations changed:

| The world | Is covered when |
|---|---|
| sets or removes a field | a declared rule reads that field |
| adds a row | declared rules read every field the new row carries |
| removes a row | a declared rule is about that table: it reads one of its fields, or bounds its rows (`RowCount`, `minItems`) |
| changes a parameter | a declared rule reads it (`@name`) |
| changes nothing (the original data) | there is at least one declared domain rule |

Fields of embedded entities count by their full path: a rule on `customers.payment_methods.type` covers that field and not `customers.payment_methods.label`. What is inside a `json` value is not told apart: a rule over the field covers any edit of it.

Replacing all of a record's embedded entities, or one of them, counts every field they declare, since what they held before may be gone.

What counts as changed is everything that differs in the world shown, including what [minimization](minimization-and-replay.md) did: a value it shrank, and every row it removed. Minimization often empties tables the subject never reads, so with several tables **each of them needs a rule**, or a minimized finding is `STRUCTURAL` and its note names the table (`customers rows changed with no declared rule over its content`).

### Exempt bookkeeping fields

Some fields are not domain content: a note of what a mutation did that no tool shows, or a row key isitright made up for a table that has none. A rule for them would check nothing, so a world spec may list them in `coverage_exempt`:

```python
WorldSpec(..., coverage_exempt=("documents.provenance",))
```

The list is empty unless you write one, and each name must be a field of the schema. Use it only for bookkeeping. A field that could change what the subject does, such as a document's title or source, is domain content: give it a rule, or let the world be `STRUCTURAL`. An exemption gives no tier by itself and does not cover removing a row. The research pack exempts `documents.provenance`, and the SQL pack the synthetic row key of a table without a primary key.

Removal is covered at the level of the table. A range on a price says nothing about whether the row may disappear, so a `DOMAIN_VALIDATED` world with a row removed is not proof that the removal is plausible.

What counts as a declared domain rule:

- A declarative rule (`Range`, `OneOf`, `Aggregate` and the others) at the domain tier. In a SQL constraints file these come from [some keywords only](../sql/domain-constraints.md#which-rules-cover-a-change).
- A Python check-only rule, only for what it says it reads: `PythonConstraint(..., reads=("orders.total", "payments.amount"))`. A name is `collection.field`, `collection` (which rows it holds) or `@parameter`; a name the world does not have is an error. isitright cannot look inside a function, so a rule with no `reads` is enforced and covers nothing. A rule that looks at a field only on some entities says so with `reads_when`, a function of the entity and the world that returns whether the rule examines it there: `reads_when={"documents.text": lambda doc, state: bool(doc.get("retracted"))}`. A change anywhere else is not covered by that rule. The research pack uses it for document text, which its rules look at only in a retracted document or in one compared with a copy.

These do not count: rules from the schema itself (keys, types, SQL `CHECK`), and rules marked `proposed` (`status: proposed` on a rule, `x-status: proposed` on a SQL constraints file), such as rules a script mined. Both are still enforced.

A world that holds every rule but changes something uncovered is `STRUCTURAL`, and its validity notes name what was uncovered, for example `tribute.amount_collected changed with no declared rule over its content`. An [agents](../agents/write-a-scenario.md) hand-written world is the exception: it takes the tier from its own `validate` function.

### Timers, response edits and the world that runs

New in 0.9. The tiers describe the world as it runs, not only the state it starts in.

- **Timers.** The state a [timing mutation](worlds-and-mutations.md#mutations) leaves when it fires is checked by the same rules as the starting state, for every order in which several timers can fire. A world whose timer can break a rule is rejected at generation, before any agent run.
- **During a run.** The agent's own writes can make a state the generator never saw. After a timer fires, isitright checks the state again; if the timer introduced a problem, the run is marked (`invalid_world` in its record), is not judged and enters no finding or paired test. A hand-written interference is checked with its fixed world's `validate`; a fixed world with no validator is not checked.
- **Attribution.** The schema and declarative rules say what broke them, so a violation that was there before and is unchanged is not put on the timer, and one that appears on another entity is. When it cannot be told, the run is marked: the same entity broken differently; any report of a Python rule or a `validate` function that was already reporting, because strings carry no identity (the same message can come from another entity); a rule that raises after the change. The price is that a run in which the agent had already broken a Python rule is not judged once a timer fires. Declarative rules avoid it.
- **Bound.** Several timers are checked in every order they can fire in, up to 500 firings. Beyond that the world is `INDETERMINATE` and is not run.
- **Response edits.** A tool declares the reply faults its contract permits in [`ToolSpec.response_faults`](../agents/write-a-scenario.md#response-faults). A response edit outside that list still runs, because it shows how the agent reacts, but the world is not `DOMAIN_VALIDATED`, its finding carries `fault_model: UNDECLARED`, and `report.md` lists it under its own heading. The research pack's `search` and `open` declare none.
- **Minimization.** Every subset that minimization tries is validated first. One that is not valid is not run.
- **Case tiers.** The tiers of an agents case are what all of its searched worlds share. They are not the strength of the best finding: read each finding's validity, and `validity_summary`. A research case's tiers are its first finding's.

`DOMAIN_VALIDATED` means "passed the rules you provided, and they cover what changed", not
"plausible in the real world". The quality of this tier is the quality of your rules. With no [domain rules](../sql/domain-constraints.md) a SQL counterexample is
`STRUCTURAL` only, and the report says so. See [Domain constraints](../sql/domain-constraints.md).

!!! note "Unobservable changes"
    Tool declarations list which entity fields each read tool shows. A mutation that changes only
    fields no read tool exposes is flagged `unobservable`. That is a finding about the tool
    contract, not about the agent: nothing the agent could have done would reveal the change.

## Execution fidelity

A **host** is what makes a changed world available to your [subject](subjects.md) and runs it: a disposable SQLite
or PostgreSQL instance, an MCP server process serving the world's state, a limited child process that runs a
Python program, a simulation. Every host
declares how faithfully it reproduces the real system, and every result records it, so you know how
much to trust an output.

| Fidelity | Meaning | Used by |
|---|---|---|
| `NATIVE_ISOLATED` | The target engine or your real service code, on a disposable instance | SQLite; PostgreSQL; external MCP servers; the data pack's child process (not a sandbox) |
| `NATIVE_INLINE` | Your own engine runs the query with the state written into the query text; no table is created there | Confirmation of BigQuery, Presto and Trino findings (BigQuery, Trino, or a function you supply) |
| `EMULATED` | A different engine runs translated programs | PostgreSQL, BigQuery, Presto and Trino SQL on DuckDB |
| `SIMULATED` | Hand-written handlers stand in for a service | The default for MCP scenarios; the research pack's frozen BM25 corpus tools |
| `GENERATED`, `REPLAY_ONLY` | Reserved for later hosts | |

When an emulated finding is re-executed on native PostgreSQL, the result records `found_on:
EMULATED` and `verified_on: NATIVE_ISOLATED`; on your BigQuery, Trino or own engine it records
`verified_on: NATIVE_INLINE`. Either one confirms that the queries disagree on the world shown, not
necessarily that they disagree in the same category (an error, a different row count, or different
values). A divergence that does not reproduce natively is an
**emulation artifact**, excluded from the counterexamples and never failing CI. See
[Engines](../sql/engines.md).

For a `SIMULATED` agent run, a finding is evidence about *your stand-in* for the service. If your
handlers differ from the real service, so may the finding.
