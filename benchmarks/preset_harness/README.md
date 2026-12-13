# Preset conformance harness (BIRD and Spider 2.0)

The presets `--preset bird` and `--preset spider2` are benchmark-inspired. Reading the evaluators' source is not evidence that isitright agrees with them. This directory holds a harness that runs the pinned evaluators' own comparison functions on small synthetic cases and puts their answers next to isitright's.

**Evaluator conformance has not been established.** Nobody has run this harness yet. Until its results are obtained and reviewed, the documentation and the CLI call the presets benchmark-inspired.

Nothing here is used by isitright or by its test suite (`pytest` collects `tests/` only; `ruff` is told to ignore this directory by its own `ruff.toml`).

## What is in it

| Path | What it is |
| --- | --- |
| `extracted/spider2_compare.py` | `compare_multi_pandas_table` and `compare_pandas_table`, copied unedited from the Spider 2.0 evaluator |
| `extracted/bird_compare.py` | `execute_sql`, copied unedited from the BIRD evaluator |
| `extracted/LICENSE-*.txt` | the two upstream licences (MIT) |
| `cases.json` | 37 cases: the 20 of `tests/preset_conformance_cases.json` and 17 added (lexicographic against numeric vector sorting, empty results with different widths, NaN, mixed numeric types, CSV type inference, per-task options) |
| `run_harness.py` | runs a case through the extracted evaluator, through isitright, and records both beside the reading made from the source |
| `requirements.txt` | pinned dependencies |

## Provenance

| Evaluator | Repository | Commit | File and lines | Licence |
| --- | --- | --- | --- | --- |
| Spider 2.0 (lite and snow share the function) | `xlang-ai/Spider2` | `cafb867313aab4e674652054198f383cf4018943` | `spider2-lite/evaluation_suite/evaluate.py`, lines 67 to 130 | MIT, (c) 2024 bird_sql |
| BIRD | `AlibabaResearch/DAMO-ConvAI` | `faf754671f5b850e1b4d1ff870db37a6a2480df6` | `bird/llm/src/evaluation.py`, function `execute_sql` | MIT, (c) 2022 Alibaba Research |
| BIRD (same rule, not extracted: the clone has no licence file) | `bird-bench/mini_dev` | `1c49a375e76c471e218564da3f4617513d33e371` | `evaluation/evaluation_ex.py`, `calculate_ex` | not in the clone |

The extracted files keep the original code and only add a header comment. The rest of the Spider evaluator (BigQuery, file system, threading) is not extracted.

What the harness adds around the evaluators, because it affects what they compare:

* Spider 2.0: each result table is written with `DataFrame.to_csv(index=False)`, read back with `pd.read_csv` (the evaluator's own steps in `exec_result` mode), and compared with `compare_pandas_table(pred, gold, condition_cols, ignore_order)`. pandas' type inference (`2012` text becomes an integer, `true` a boolean, `NA` a missing value) is therefore part of what is observed.
* BIRD: both result tables are loaded into a synthetic SQLite file, and `execute_sql("SELECT * FROM pred", "SELECT * FROM gold", db_path)` is called. SQLite's own conversions (a NaN becomes NULL, a boolean an integer) apply, and isitright is given the same rows after that round trip.

## Setup (an isolated environment, synthetic data, no credentials, no network at evaluation time)

Read `extracted/*.py` first: it is third-party code. The harness refuses to run evaluator code if a variable that looks like a credential is set, blocks sockets before it imports the extracted files, and works in a temporary directory. That is a guard, not a sandbox: run it in a throwaway virtual environment, ideally on a machine or container with the network off.

```console
python -m venv .venv-harness
.venv-harness/Scripts/python -m pip install -r benchmarks/preset_harness/requirements.txt
.venv-harness/Scripts/python -m pip install -e .
```

(`requirements.txt` pins pandas 2.2.3 and its dependencies; it is the only network use, and it happens before the evaluation. `pip install -e .` installs isitright from the checkout. On Linux and macOS use `.venv-harness/bin/python`.)

## Running it in a throwaway environment on Windows (no elevation)

`run_isolated_windows.py` does the preparation and the run in one command, and is the procedure the owner accepted for the first execution:

```console
python benchmarks/preset_harness/run_isolated_windows.py --commit <full sha> --python <path to Python 3.12>
```

It copies only `pyproject.toml`, `README.md`, `LICENSE`, `src/` and this directory from the commit (`git archive`) into a new temporary folder; creates a fresh virtual environment there; installs `requirements.txt` and the copied isitright (the only network use, before any evaluator code is imported); checks the extracted evaluator files against `reviewed_sha256.json`; runs `run_harness.py` inside a Windows AppContainer (no network capability, access only to that folder, an environment of `SystemRoot`, `PATH`, `PYTHONUTF8` and the temporary folder as `TEMP`, `TMP`, `USERPROFILE`, `LOCALAPPDATA` and `APPDATA`, so no credentials, not elevated, killed at the time or memory limit); copies `results.json`, `summary.md` and `run-info.json` into `benchmarks/preset_harness/results/`; and deletes the temporary folder and the profile. An AppContainer is an operating-system boundary for the network and for files, not a virtual machine; the script stops without running evaluator code if a precaution cannot be set up. `--dry-run` does all of it with the harness's `--dry-run` (no evaluator code) to test the procedure.

## Running it by hand

First isitright's side only (no evaluator code is imported):

```console
.venv-harness/Scripts/python benchmarks/preset_harness/run_harness.py --dry-run
```

Then the evaluators, after reading `extracted/`:

```console
.venv-harness/Scripts/python benchmarks/preset_harness/run_harness.py
```

Before it imports the extracted files the runner checks them against `reviewed_sha256.json` and stops on a difference. In a directory without `.git` pass the provenance the caller knows, `--source-commit <sha> --source-tree-changes ""` (or a description of the changes): the results then say the source was given on the command line, and never report an unavailable commit as a clean tree.

Expected output: a table with one row per case, printed and written to `benchmarks/preset_harness/results/summary.md`, and the same records in `results/results.json`: `dry_run`, `counts`, `environment` (Python, platform, SQLite and installed dependency versions, the isitright commit and whether the tree had uncommitted changes, the evaluator sources, a SHA-256 of every harness and extracted file), and per case `source_reading`, `observed`, `evaluator_error`, `isitright`, three comparison flags and the case's note. The summary reports separately how many cases the evaluator ran on, how many ended in an evaluator error, and how many isitright declined to decide: a count of zero discrepancies means nothing for the cases that did not run, and it never establishes conformance.

The results of a reviewed execution are committed to the repository (`results/results.json` and `results/summary.md`) so that they can be reviewed independently.

Each of `match`, `differ` and `inconclusive: ...` is a verdict on "does the candidate result count as the reference result". `source_reading` is what the evaluator's source predicts, written by hand before any run.

## Reading the results

* `observed` is the evidence about the evaluator. If it differs from `source_reading`, the reading was wrong; say so and correct the reading in a new version of `cases.json`, do not edit the old one.
* `isitright_differs_from_observed` is the question the harness exists for. Every case where it is true is a discrepancy. The harness does not call any of them intended and does not update an expectation: that is a decision about the presets, for the owner.
* `evaluator_error` records an exception the evaluator raised on a case (for example, an empty CSV); it is not a verdict.
* A case with `inconclusive` on isitright's side is one where isitright declines to decide (for example, mixed exact and floating-point numbers); compare it with `observed` knowing that isitright did not claim a match.
* Per-task options of the evaluators (`condition_cols`, `ignore_order`) are a case's `evaluator_options`; the isitright options that stand for them are its `isitright_options`. A preset alone does not express them.
* The harness has no network and no real data: it covers the cases written in `cases.json` and nothing else.
