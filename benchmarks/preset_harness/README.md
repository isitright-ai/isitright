# Preset conformance harness (BIRD and Spider 2.0)

The presets `--preset bird` and `--preset spider2` are benchmark-inspired. Reading the evaluators' source is not evidence that isitright agrees with them. This directory holds a harness that runs the pinned evaluators' own comparison functions on small synthetic cases and puts their answers next to isitright's.

**Evaluator conformance has not been established.** The harness was run twice, on 2026-12-13. At isitright commit `1d8ab9c` (`results/`) the presets differed from the evaluators on seven of the 37 cases. At `3864fca` (`results-3864fca49b78/`), after five of those were followed, they differed on two, which are kept; the evaluators answered the same both times. `tests/preset_conformance_cases.json` records the answers and names the two differences. Agreement on these synthetic cases says nothing about other inputs. Every further execution of the evaluator code needs the repository owner's authorization.

Nothing here is used by isitright or by its test suite (`pytest` collects `tests/` only; `ruff` is told to ignore this directory by its own `ruff.toml`).

## What is in it

| Path | What it is |
| --- | --- |
| `extracted/spider2_compare.py` | `compare_multi_pandas_table` and `compare_pandas_table`, copied unedited from the Spider 2.0 evaluator |
| `extracted/bird_compare.py` | `execute_sql`, copied unedited from the BIRD evaluator |
| `extracted/LICENSE-*.txt` | the two upstream licences (MIT) |
| `cases.json` | 37 cases: the 20 of `tests/preset_conformance_cases.json` and 17 added (lexicographic against numeric vector sorting, empty results with different widths, NaN, mixed numeric types, CSV type inference, per-task options) |
| `run_harness.py` | runs a case through the extracted evaluator, through isitright, and records both beside the reading made from the source |
| `requirements.txt` | the pinned dependencies of the Spider evaluator |
| `requirements.lock` | those, isitright's dependencies and its build backend, with their hashes |
| `results/`, `results-3864fca49b78/` | the two recorded runs; never overwritten |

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
.venv-harness/Scripts/python -m pip install --require-hashes --only-binary :all: -r benchmarks/preset_harness/requirements.lock
.venv-harness/Scripts/python -m pip install --no-deps --no-build-isolation .
```

(Installing is the only network use, and it happens before the evaluation. `requirements.lock` holds exact versions and hashes; it was made with the command in its header. On Linux and macOS use `.venv-harness/bin/python`.)

## Running it in a throwaway environment on Windows (no elevation)

```console
python benchmarks/preset_harness/run_isolated_windows.py --commit <full sha> --python <path to Python 3.12>
```

It copies only `pyproject.toml`, `README.md`, `LICENSE`, `src/` and this directory from the commit (`git archive`) into a new temporary folder; checks the extracted evaluator files against `reviewed_sha256.json`; creates a fresh virtual environment there and installs `requirements.lock` and the copied isitright; runs `run_harness.py` inside a Windows AppContainer with a profile made for this execution (no network capability, access to that folder, an environment of `SystemRoot`, `PATH`, `PYTHONPATH`, `PYTHONUTF8` and the temporary folder as `TEMP`, `TMP`, `USERPROFILE`, `LOCALAPPDATA` and `APPDATA`, so no credentials, not elevated, only its two output handles inherited, killed at the time or memory limit); writes `results.json`, `summary.md` and `run-info.json` into a new `results-<commit>/` directory (it refuses one that exists); and deletes the temporary folder and the profile. It stops if the restrictions cannot be established. `--dry-run` does all of it with the harness's `--dry-run` (no evaluator code) to test the procedure.

**What this does not protect against.**

* Dependencies are installed, and isitright is built, outside the AppContainer, with the network and the user's own permissions. The lock file's hashes show that the files are the locked ones, not that they are harmless.
* An AppContainer is not a virtual machine, and the isolation has not been formally verified. The check made from inside before the run tries two network addresses and three folders, not every path of access.
* CPU is not limited.

This is a utility for these reviewed files, not a sandbox for untrusted code.

## Running it by hand

First isitright's side only (no evaluator code is imported):

```console
.venv-harness/Scripts/python benchmarks/preset_harness/run_harness.py --dry-run
```

Then the evaluators, after reading `extracted/` and with the owner's authorization:

```console
.venv-harness/Scripts/python benchmarks/preset_harness/run_harness.py --out <new directory>
```

Before it imports the extracted files the runner checks them against `reviewed_sha256.json` and stops on a difference. It writes to `results-local/` unless `--out` says otherwise and refuses a directory that already holds results. In a directory without `.git` pass the provenance the caller knows, `--source-commit <sha> --source-tree-changes ""` (or a description of the changes): the results then say the source was given on the command line, and never report an unavailable commit as a clean tree.

Expected output: a table with one row per case, printed and written to `summary.md`, and the same records in `results.json`: `dry_run`, `counts`, `environment` (Python, platform, SQLite and installed dependency versions, the isitright commit and whether the tree had uncommitted changes, the evaluator sources, a SHA-256 of every harness and extracted file), and per case `source_reading`, `observed`, `evaluator_error`, `isitright`, three comparison flags and the case's note. The summary reports separately how many cases the evaluator ran on, how many ended in an evaluator error, and how many isitright declined to decide: a count of zero discrepancies means nothing for the cases that did not run, and it never establishes conformance.

The results of a reviewed execution are committed to the repository so that they can be reviewed independently.

Each of `match`, `differ` and `inconclusive: ...` is a verdict on "does the candidate result count as the reference result". `source_reading` is what the evaluator's source predicts, written by hand before any run.

## Reading the results

* `observed` is the evidence about the evaluator. If it differs from `source_reading`, the reading was wrong; say so and correct the reading in a new version of `cases.json`, do not edit the old one.
* `isitright_differs_from_observed` is the question the harness exists for. Every case where it is true is a discrepancy. The harness does not call any of them intended and does not update an expectation: that is a decision about the presets, for the owner.
* `evaluator_error` records an exception the evaluator raised on a case (for example, an empty CSV); it is not a verdict.
* A case with `inconclusive` on isitright's side is one where isitright declines to decide (for example, mixed exact and floating-point numbers); compare it with `observed` knowing that isitright did not claim a match.
* Per-task options of the evaluators (`condition_cols`, `ignore_order`) are a case's `evaluator_options`; the isitright options that stand for them are its `isitright_options`. A preset alone does not express them.
* The harness has no network and no real data: it covers the cases written in `cases.json` and nothing else.
