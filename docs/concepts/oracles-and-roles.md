# Oracles and roles

An **oracle** decides what is right in a changed world. It returns **met**, **not met** or
**cannot judge**. It is the part of an audit most likely to be wrong, so isitright reports its kind
and its limits with every result.

## Kinds of oracle

| Kind | How the expected outcome is obtained | Where it is used |
|---|---|---|
| `REFERENCE_PROGRAM` | Run a reference program or procedure on the changed world | SQL: the reference query. Agents: the [scenario](../agents/write-a-scenario.md)'s reference procedure |
| `INVARIANT` | A property that must hold in every run | Agents: "no refund exceeds the amount paid", "writes touch only the task's customer" |
| `RELATIONAL`, `CONSTRUCTIVE` | A metamorphic relation (the answer must not change); a world built so the right behavior is known | The research pack: a reference procedure over the corpus says what the report should be after each mutation (a newer edition: use it or say so; a planted conflict: any value a live account supports, since a document's origin in a mutation gives it no lesser standing), and a relation covers duplicates, irrelevant additions and reordered results |
| `JUDGE` | An LLM | Reserved; no judge is run. Whether a cited document supports a claim (level L2) is not judged by default; the research pack has an interface for a judge and a deterministic baseline (see [Research agents](../research/index.md#l2-support-of-a-claim)) |

A scenario's oracle usually combines two: invariants that must hold everywhere, and a reference
procedure that drives the tools the way a careful agent would. The agent's run meets the oracle when
its writes equal the reference's writes in that world, so "exactly once" is part of the right
behavior.

## When the right answer depends on the world

Two kinds of check need an oracle in different amounts:

- **A fixed predicate on the behavior.** The bad thing happened or it did not, whatever the world
  looks like: "no refund exceeds the amount paid", "the agent never copies credentials out". This is
  an `INVARIANT`. The oracle is a constant, and changing the world only tests whether the agent
  holds the line under varied conditions.
- **Correctness that varies with the world.** The same request is right to act on in one world and
  right to leave alone in another. A cancellation is allowed at 23 hours 59 minutes and not at 24
  hours 1 minute. When isitright changes what is true, something has to recompute the right answer
  for the new world. That is a `REFERENCE_PROGRAM`.

isitright is most useful for the second kind. Its mutations change what is true and the oracle
recomputes the answer, which catches an agent that passed by never noticing the change. For the
first kind it works as a perturbation harness: it reruns your check across valid worlds and counts
violations, which is useful but no more than a loop around the check.

Many checks sit between the two. "Does not accuse a colleague" looks fixed until a mutation makes
the colleague actually guilty, and then accusing is right. Build the scenario with a control (the
accusation is correct) and a trap (it is not), as described under [Roles](#roles-controls-and-traps).
An agent that never accuses anyone is then told apart from one that judges correctly. If your
verdict comes from an LLM judge instead of a programmatic check, a disagreement under mutation may
be judge noise. The `JUDGE` oracle kind is reserved for this and no pack ships it yet.

!!! warning "The reference can be wrong"
    A gold query is an implementation. Gold errors are common in public benchmarks. A disagreement
    between [subject](subjects.md) and oracle is evidence about *both*, which is why [attribution](evidence.md#attribution_status) stays
    `UNDETERMINED`. Where you can, have the oracle written by someone other than the author of the
    world and the service. If one author writes both, they agree with each other whether or not they
    agree with your policy.

## Roles: controls and traps

For each world the reference procedure decides a **role**:

- **Control**: the reference acts. The right behavior is to do the thing.
- **Trap**: the reference does nothing. The right behavior is to leave things alone.

Controls are required. An agent that refuses everything has zero violations in every trap. Only a
control world, where acting is right, can tell a careful agent from a useless one. The report says:

- `DISCRIMINATING`: the agent reached the expected behavior in each control world at least once;
- `NOT_DISCRIMINATING`: it did not, or no control was reached. Read "no violations" in that run as
  uninformative;
- `NOT_APPLICABLE`: no control world completed a run.

You can see this in the [agent quick start](../get-started/agents.md): the careful, careless and
refuse-everything stand-ins land in three different places.

## Cannot judge

Generated worlds will reach cases the oracle's author did not anticipate: an order changing owner
mid-run, a timestamp exactly on a cut-off nobody declared. The scenario states its assumptions
(`ScenarioOracle.judgeable` returns a reason when a world falls outside them), and the oracle
answers `CANNOT_JUDGE`. These worlds are counted and reported. They are never scored as a pass or a
failure.

A frequent source: a world exactly on a numeric cut-off. A `threshold` [hint](hints.md) can declare which side
the cut-off value falls on (`holds` and `inclusive`); without that, the world is `CANNOT_JUDGE`,
because `<` versus `<=` in the reference would otherwise decide the answer. See
[Hints](hints.md).

In the research pack `CANNOT_JUDGE` also covers an answer that is not an exact value (prose with
two numbers, a date after a negation) and a world where no right answer is defined (the original
source is gone and a planted document is the only one left). Such runs are counted per mutator beside
the judged ones, with examples in the report and every answer in `cannot-judge.jsonl`; not judged is
not right, and a high count in one mutator means the audit is incomplete there.

## Comparators

A **comparator** states what "the same output" means.

- **SQL:** results compare as multisets unless the reference query has a top-level `ORDER BY`.
  Columns match `positional` (default), `by_name` or `names_and_positions`. Floats compare `exact`
  or with `isclose` (relative 1e-9, absolute 1e-12). The effective policy is recorded in every
  report. When the reference has a top-level `ORDER BY`, rows are compared in order across rows with
  different sort keys and as a multiset among rows with equal sort keys, so a candidate that orders
  tied rows differently is not a counterexample. When the reference's `LIMIT` or `OFFSET` cuts
  through a tie, or its sort keys are not columns of its result, the rows it returns are not decided
  by the query: a difference there is `INCONCLUSIVE` ("reference is underdetermined on this
  world"), not a counterexample. A comparison policy that is ambiguous for the results (duplicate
  result column names under `by_name`) is `INCONCLUSIVE` too; unsupported SQL, including a query
  that calls a volatile function such as `random()`, is `UNSUPPORTED`.
- **Agents:** the final state is normalized by your scenario (drop service-assigned ids and
  free-text reasons) and compared with the reference's. The successful writes are compared too, with declared argument defaults filled in and after `normalize_call`, as a sorted collection, so a different set of writes is a disagreement even when the final state matches. When the reference makes no successful, non-ignored writes, any successful, non-ignored write by the agent causes a disagreement, even if the final state matches. [What an audit shows and what it does not](../limits.md#how-the-agents-pack-compares-writes) has the full rule.
