# Preset harness results

evaluator functions were run

**This run does not establish conformance.** It covers the cases in `cases.json` only.

## Execution

- cases: 37
- compared with the evaluator: 37
- evaluator errors (no verdict): 0
- cases isitright declined to decide: 0
- isitright differs from the observed evaluator result: 7
- the hand reading differs from the observed result: 0

A count of zero differences means nothing for a case the evaluator did not run on: compare the first lines.

## Environment

- python: 3.12.10 (tags/v3.12.10:0cc8128, Apr  8 2025, 12:21:36) [MSC v.1943 64 bit (AMD64)]; platform: Windows-10-10.0.19041-SP0; sqlite: 3.49.1
- isitright commit: 1d8ab9c41da463adc1b7a268dcf7b1112c33f245 (source: given on the command line; uncommitted changes: no)
- installed packages: 31 (listed in results.json)
- dependencies: pandas 2.2.3, numpy 2.1.3, python-dateutil 2.9.0.post0, pytz 2024.2, six 1.16.0, tzdata 2024.2, isitright 0.9.0.dev0

## Cases

| case | reading | observed | isitright | isitright vs observed | isitright vs reading |
| --- | --- | --- | --- | --- | --- |
| bird-int-float | match | match | match | same | same |
| bird-duplicates-collapse | match | match | match | same | same |
| bird-order-ignored | match | match | match | same | same |
| bird-null-is-not-zero | differ | differ | differ | same | same |
| bird-no-tolerance | differ | differ | differ | same | same |
| bird-large-integers | differ | differ | differ | same | same |
| bird-numeric-text | differ | differ | differ | same | same |
| bird-both-empty | match | match | match | same | same |
| bird-extra-column | differ | differ | differ | same | same |
| bird-boolean-is-an-integer | match | match | match | same | same |
| spider2-abs-tolerance-inside | match | match | match | same | same |
| spider2-abs-tolerance-outside | differ | differ | differ | same | same |
| spider2-relative-tolerance-large-values | match | match | differ | DIFFERS | DIFFERS |
| spider2-large-integers | match | match | match | same | same |
| spider2-numeric-text | match | match | match | same | same |
| spider2-null-is-zero | match | match | match | same | same |
| spider2-duplicates-count | differ | differ | differ | same | same |
| spider2-extra-candidate-column | match | match | match | same | same |
| spider2-column-names-ignored | match | match | match | same | same |
| spider2-per-task-condition-cols | match | match | match | same | same |
| spider2-lexicographic-sort-boundary | differ | differ | match | DIFFERS | DIFFERS |
| spider2-lexicographic-sort-agrees | match | match | match | same | same |
| spider2-empty-two-columns-against-one | match | match | match | same | same |
| spider2-empty-one-column-against-two | match | match | match | same | same |
| spider2-nan-is-zero | match | match | differ | DIFFERS | DIFFERS |
| spider2-text-NA-is-missing | match | match | differ | DIFFERS | DIFFERS |
| spider2-text-true-is-one | match | match | differ | DIFFERS | DIFFERS |
| spider2-leading-zeros | match | match | match | same | same |
| spider2-mixed-numeric-column | match | match | match | same | same |
| spider2-boolean-against-integer | match | match | differ | DIFFERS | DIFFERS |
| spider2-ignore-order-false | differ | differ | differ | same | same |
| spider2-case-matters | differ | differ | differ | same | same |
| bird-empty-different-width | match | match | differ | DIFFERS | DIFFERS |
| bird-nan-is-null | match | match | match | same | same |
| bird-mixed-numeric | match | match | match | same | same |
| bird-column-order | differ | differ | differ | same | same |
| bird-text-case | differ | differ | differ | same | same |

Cases where isitright differs from the observed evaluator result: 7
- spider2-relative-tolerance-large-values
- spider2-lexicographic-sort-boundary
- spider2-nan-is-zero
- spider2-text-NA-is-missing
- spider2-text-true-is-one
- spider2-boolean-against-integer
- bird-empty-different-width

Cases where isitright differs from the hand reading of the source: 7
- spider2-relative-tolerance-large-values
- spider2-lexicographic-sort-boundary
- spider2-nan-is-zero
- spider2-text-NA-is-missing
- spider2-text-true-is-one
- spider2-boolean-against-integer
- bird-empty-different-width
