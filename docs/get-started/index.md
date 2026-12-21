# Install

You’ll need Python 3.11 or newer. If you want to try an example, start with the repository. If you already have your own data and queries, you can [install the package directly](#install-from-pypi).

## The examples live in the repository

The quick starts use files in `examples/` that aren’t included in the package on PyPI. Install from the same checkout so the commands and sample files match.

```console
git clone https://github.com/isitright-ai/isitright.git
cd isitright
python -m pip install -e .
```

Stay in the `isitright` directory. The base install is enough for the [SQLite quick start](sql.md) and the [research example](research.md).

## Choose a quick start

Each example runs offline after installation. You don’t need a model API key. If your example needs an extra package, run the command in the last column from the repository root.

| Try this | What you’ll see | Extra install command |
|---|---|---|
| [SQL](sql.md) | One missing payment makes two queries disagree. | None |
| [Research agents](research.md) | A change to a source affects the answer to a question. | None |
| [Tool-using agents](agents.md) | Agents handle the same refund request differently. | `python -m pip install -e ".[mcp]"` |
| [Data analysis](data.md) | Two Python programs run on changed data. | `python -m pip install -e ".[data]"` |
| [Data warehouses](data-warehouses.md) | DuckDB runs queries written for BigQuery or Presto/Trino using table definitions alone. | `python -m pip install -e ".[duckdb]"` |

For several examples, install the combined set with `python -m pip install -e ".[all]"`. If you’re developing isitright with uv, `uv sync --locked --extra dev --extra all` also installs the development tools.

## Install from PyPI

For your own SQLite database or a research agent that works with local documents, install the latest stable release.

```console
python -m pip install isitright
```

For an optional feature, add its name in brackets. For example, this installs support for a temporary PostgreSQL server.

```console
python -m pip install "isitright[postgres]"
```

| Extra | When to use it |
|---|---|
| `postgres` | Run PostgreSQL locally with a disposable server and the `psycopg` driver. |
| `duckdb` | Look for differences locally in PostgreSQL, BigQuery or Presto/Trino queries. [Check the result on the target engine](../concepts/validity-and-fidelity.md#execution-fidelity) before relying on it. |
| `mcp` | Use the `agents` commands or connect a research agent to the document tools over the Model Context Protocol (MCP). Recorded research runs and the built-in examples work without it. |
| `data` | Audit Python programs that use pandas. On Linux and macOS, `psutil` helps stop programs that exceed the memory limit. Memory use can briefly exceed that limit. |
| `data-schema` | Check data with Pandera schemas. |
| `parquet` | Read Parquet files with PyArrow. |
| `all` | Install all the extras above. |

**Confirming a result on your own data warehouse?** The BigQuery and Trino clients are separate from `all`. Install `"isitright[bigquery]"` or `"isitright[trino]"` with pip only when you need to run queries on the service. See [data warehouse setup](../sql/data-warehouses.md).

For a pre-release, use `python -m pip install --pre isitright` in a fresh environment. To select a particular release, replace `<version>` in `python -m pip install "isitright==<version>"` with the version you want.

## Check the installation

```console
isitright --version
isitright --help
```

The first command prints the installed version. The second lists the available commands. If you cloned the repository, you’re ready to [create your first SQLite database](sql.md#step-1-create-the-database).

## Platform notes

The examples use a POSIX shell. In PowerShell, paste a multiline command as one line without the trailing backslashes. Set environment variables with `$env:NAME = "value"`.

The agent pack is developed primarily on Windows and also tested on Linux. When an agent times out, isitright uses `taskkill /T` on Windows and stops the process group on other platforms.
