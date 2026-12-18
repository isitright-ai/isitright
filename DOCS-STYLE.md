# Writing documentation for isitright

A reader who arrives from search should be able to answer three questions on that page. What can I do here? How do I try it? What do I do with the result?

## Markdown and links

Write each paragraph on one source line. Let the editor wrap long lines on screen. Separate paragraphs with a blank line. Keep each list item on one line unless it contains nested blocks. Preserve the line breaks required by code, tables and other Markdown structures. Use relative paths to other Markdown files in the repository. Include the heading fragment for a specific section, as in `[Documentation](CONTRIBUTING.md#documentation)`.

## Choose the page's job

| Reader's question | Page type | Include |
|---|---|---|
| Can I use this on my eval? | Pack overview | Supported agents, audit scope, practical benefit, a worked example, an early quick start and a route to the reader's own data |
| How do I do this? | Task guide | Prerequisites, runnable steps, expected files or output and a decision the reader can make |
| Why did this happen? | User guide | A concrete puzzle, the principle that explains it, examples and relevant references |
| What does this accept or return? | Reference | Exact names, types, defaults, required combinations, errors and links back to a worked example |

Keep the overview useful on its own. Link to longer explanations where the reader first needs them. A release history belongs in the [changelog](CHANGELOG.md). Put comparisons with other methods in a relevant conceptual discussion or the [background page](docs/about.md). Keep future plans out of usage instructions.

## Open every pack overview with its audience and purpose

Every pack overview must answer three questions in its opening paragraph or two, before the worked example.

- Which agents is this pack for? Describe what they do and give familiar examples.
- What does the pack audit? Explain what isitright changes and which behavior it checks.
- What can the reader learn? Name a failure the audit can uncover or a decision the result informs.

isitright audits agent evals. Keep that purpose central. Mention expanding an eval set where the reader can act on a finding, such as in an export walkthrough.

Follow the opening with a concrete example. Put **Quick start** next. Name the directory to run from, any extras needed and whether the example runs offline. Use a small example from the repository. Follow the first command with what to open, what to look for and what it means. Then show how to substitute the reader's input.

Keep the opening example self-contained. Use familiar objects and show why the reader’s decision changes. Introduce report vocabulary later, when readers can see the corresponding output.

> Suppose you ask an agent when a bridge was completed. It answers “1962” based on a newspaper article. The newspaper publishes a correction giving 1965. Would your agent pick up the correction?

Carry the same question through the commands, the report and the explanation of the result.

## Introduce each operation

Give readers the goal before the action. In one or two short sentences, explain what this operation does for their task. Then give the action, the input it needs and an observable result. A clear heading can do some of this work. Read adjacent openings together. Alternate a question, a direct statement of the benefit and a purpose clause where each fits. Repeated “To do X” openings can make even a useful explanation feel mechanical.

| A reader might ask | Make the answer explicit |
|---|---|
| Why start with one question? | “To check that your files work with the research pack, choose one question you can answer from a single document.” |
| Who changed the documents? | “isitright adds a withdrawal notice to the article in a test collection and asks the agent the same question again.” |
| Does replay always pick the first result? | “Replay checks the finding you select. In this run, `isitright research replay out/1.replay.json` selects the first finding, about the withdrawn article. Look for `Reproduced.` to confirm the result.” |
| Which two reports? | “Compare `cases[0].controls.detail` in `out/report.json` and `out-careful/report.json` to see how often each agent responded correctly when the evidence called for a different answer.” |

Name the actor when responsibility could be unclear. Identify the input and output where the reader uses them, especially when several files share a name. Separate what a command always does from the result of this run. A number, ordering or file path from one example can change with the inputs.

## Write for someone doing the work

- Address the reader directly. Use short, specific headings such as “Check the cited quote”.
- Prefer “To check whether the quote supports the claim, pass a judge with `--support-judge`” to statements about whose job it is to provide one. Link to the interface and a working example.
- Avoid using “warehouse” or “warehouses” on its own in prose. Use “data warehouse” when you mean the system that stores and analyzes data. When the query engine or SQL dialect matters, name it directly, as in “a query written for BigQuery” or “a query run on Presto”. Preserve exact code, flags and identifiers.
- Define unfamiliar terms and words with a specific isitright meaning at first use on each page. Prefer the concrete name when it is clearer, such as “your Python program” in place of “the adapter”. For example, “The baseline is the agent's answer before the documents change.” Link to the longer definition.
- Introduce the decision before the list of cases. If two labels differ in a way that changes the next step, show that difference with one example.
- Put exact machine-readable values in backticks. Pair each value with an interpretation in ordinary language. Preserve spelling and case so readers can search their reports.
- Avoid release badges, feature-age labels and implementation diaries. Describe current behavior. For a breaking change, link to migration instructions where the reader encounters it.
- Skip generic computer advice, slogans and long disclaimers. State a limit beside the action or conclusion it affects. If a capability is experimental, explain the specific compatibility risk at the point of use. Keep safety warnings that change a decision.

## Show what the reader gains

Show how the result informs the reader’s next decision. For example, a matching quote may refer to the year construction began. Check whether it supports the claim about when construction ended.

Give a concrete example for a scale or field the reader defines. Distinguish a suggested convention from a built-in rule. For instance, a reader might use `authority` values of `2` for newspaper articles and `3` for official records. Readers choose what the ratings mean.

## Help the reader interpret evidence

| Instead of | Write |
|---|---|
| “What this audit doesn't prove” | “If the run found no disagreement, check which changes ran before increasing the budget.” |
| “The retriever is simulated” on its own | “The example uses BM25. Compare the returned document IDs with your own search results before drawing conclusions about your retriever.” |
| “Set a suitable budget” | “Set `--max-runs` to cap agent calls. Baseline runs count toward the cap.” |
| “L1 reached” on its own | “At L1, the cited quote occurs in the document. The quote may still be about a different bridge.” |

Keep observed behavior, evidence strength and cause separate. A single observed failure does not estimate a failure rate. A matching quote does not establish support. A simulated result needs a clear label when it changes how someone can use the finding. Give the next useful check.

## Make the page easy to scan

Number actions that must happen in order. When steps have their own headings, write “Step 1. Prepare the documents”, “Step 2. Describe the question” and so on. Keep independent tasks unnumbered. Use bullets for independent inputs or choices, a table for a comparison and prose for an explanation. Keep code and its interpretation together. Use a short “Things to watch for” section only for likely mistakes with a practical remedy. Reserve prominent warnings for consequential risks. If a section has its own prerequisites or serves a different task, give it a page and link to it by task name.

A glossary link should work with a keyboard and on touchscreens. A short definition on hover or focus can supplement the text. Keep essential explanations visible without a pointer. Use meaningful link text, logical heading levels and labels that work without color.

## Review the page

Start from a direct link. Check the whole page, including later examples.

- **Purpose.** Can readers tell what they will learn? Does a pack overview name the agents, audit and benefit before the example?
- **Operations.** Does each command have a short introduction explaining why to use it and what to expect?
- **Examples.** Is the scenario understandable without reading the code? Is there an example value for each user-defined scale?
- **Actors.** Can readers tell what they supply, what isitright changes and what the agent or tool returns?
- **References.** Are both files and the relevant fields named when comparing runs?
- **Structure.** Are sequential steps numbered and independent inputs listed separately?
- **Behavior.** Can readers tell which results depend on this particular run?
- **Definitions.** Is each unfamiliar term explained on first use, even without a tooltip?

## Verify the change

1. Run changed examples in a clean output directory. Compare the commands and results with the implementation.
2. Keep executable commands separate from syntax templates. Mark placeholders clearly. For examples that require a paid service, provide an offline alternative and state which parts you verified.
3. Check labels, output files, defaults and required extras against the release being documented. Check the description of costs, file access and network access when an example runs external code.
4. Keep incoming links working. When a page moves or is renamed, update the navigation, `docs/llms.txt`, the README and every internal link and fragment in the same change. Keep a pointer to the new location at an old heading that readers link to, unless the route is deliberately retired. Preview at narrow and wide widths.
5. Run the [documentation checks](CONTRIBUTING.md#documentation) and the project's required checks. If a warning seems unnecessary but removing it might affect safety or interpretation, collect the passage, the consequence of removal and your recommendation in one list for review.

## Examples of useful organization

The scikit-learn [getting started guide](https://scikit-learn.org/stable/getting_started.html), [user guide](https://scikit-learn.org/stable/user_guide.html) and [API reference](https://scikit-learn.org/stable/api/index.html) illustrate different ways to enter a technical topic. Use examples from isitright to connect those reading paths.
