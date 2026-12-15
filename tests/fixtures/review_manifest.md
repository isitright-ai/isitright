# Review manifest

`review_manifest.json` lists the fixtures a review covers and the mined constraint files that nobody reviewed. `tests/test_review_manifest.py` checks its form.

## Fields

- `file`: the path from the repository root, with forward slashes. Entries are sorted by it.
- `status`: `approved`, or `generated_proposed` for a mined constraint file.
- `approver`, `approved_on` (`YYYY-MM-DD`), `as_of`: who approved the file, the date of the latest approval that covers its content, and a commit on `develop` that holds that content. All three are null for `generated_proposed`.
- `basis`: the review or reviews the approval rests on.

## What an approval covers

An approval is of the content at `as_of`. What a later change does to it:

| Change | Effect on the approval |
| --- | --- |
| Formatting, removal of attribution, comments that change no meaning | stays valid |
| Changed input data, expected value, oracle or assertion about behavior | a new approval by the owner is required |
| Changed rules for generating or accepting a fixture | a new approval by the owner is required |
| New test cases that assert behavior | the additions need the owner's approval |

No test enforces this table: a listed file can change and the manifest tests still pass. Whoever changes a listed file applies it.
