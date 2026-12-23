# SQL setup with an LLM

An AI assistant can draft rules for the data isitright should try. You decide which rules your system actually enforces. For example, every invoice in the sample database has a payment amount. Can a new invoice arrive before anyone records the payment?

If it can, leave room for `NULL` in your constraints file. That missing payment is what exposes a mistake in the [SQL walkthrough](../get-started/sql.md).

Before sharing inputs, read [the rules for LLM-drafted inputs](index.md#the-rules-for-llm-drafted-inputs). Review the draft yourself.

Choose a starting point based on the files you already have.

| What do you have? | Start here |
|---|---|
| A SQLite file | [Summarize the rows](#step-1-profile-your-database) to find questions worth asking. |
| Table definitions and business rules | [Draft a constraints file](#step-2-draft-domain-constraints) for the audit. |
| A PostgreSQL dump that isitright rejects | [Prepare a smaller schema](#step-3-fit-a-schema-to-the-supported-subset) for the queries. |

Steps 1 and 2 take you from a SQLite file to a reviewed set of rules and a case report showing how those rules affected the audit. Steps 3 and 4 show how to turn a PostgreSQL dump into a smaller schema and check that your queries run against it. Follow the steps for your database.

You can also [write the rules yourself](../sql/domain-constraints.md). isitright already gets [hints](../glossary.md#hint){.ir-term} about values to try from your SQL.

<span id="1-profile-your-database"></span>

## Step 1. Profile your database

First, look for patterns worth checking with the people who own the data. The script produces a short summary of each column that you can give the assistant in Step 2.

From the repository root, create the example database if you haven’t already. Save the script below as `profile_db.py` and run it against the file.

```console
python examples/sqlite/create_database.py invoices.sqlite
```

??? example "Show the SQLite profiling script"

    ```python title="profile_db.py"
    """Summarize SQLite columns. Pass --no-values to omit ranges and samples."""

    import sqlite3
    import sys

    path, show_values = sys.argv[1], "--no-values" not in sys.argv
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    tables = [
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        name = table.replace('"', '""')
        total = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        print(f"\n## {table} ({total} rows)")
        for _, column, ctype, notnull, _, pk in con.execute(f'PRAGMA table_info("{name}")'):
            field = column.replace('"', '""')
            nulls, distinct, low, high = con.execute(
                f'SELECT SUM("{field}" IS NULL), COUNT(DISTINCT "{field}"), '
                f'MIN("{field}"), MAX("{field}") FROM "{name}"'
            ).fetchone()
            line = (
                f"- {column} {ctype}{' PK' if pk else ''}{' NOT NULL' if notnull else ''}: "
                f"{nulls or 0} null, {distinct} distinct"
            )
            if show_values:
                line += f", min={low!r}, max={high!r}"
                if 0 < distinct <= 10:
                    values = [
                        v
                        for (v,) in con.execute(f'SELECT DISTINCT "{field}" FROM "{name}" ORDER BY 1')
                    ]
                    line += f", values={values}"
            print(line)
    ```

```console
python profile_db.py invoices.sqlite --no-values > profile.txt
```

Look for this line in `profile.txt`.

```text
- amount_paid REAL: 0 null, 3 distinct
```

All three payments have a value. The table definition in `examples/sqlite/schema.sql` says `amount_paid REAL CHECK (amount_paid >= 0)`. SQLite accepts a missing value here. Ask the billing team whether the application ever leaves it blank.

The script opens the file read-only. Omit `--no-values` to include ranges and the values of columns with up to ten distinct entries. Review what you share with an assistant, including table and column names. For PostgreSQL, you can collect the same counts with aggregate queries.

<span id="2-draft-domain-constraints"></span>

## Step 2. Draft domain constraints

A domain constraint is a rule your system enforces, such as the list of regions a sales office can select. The prompt below asks your AI assistant to draft `rules.yaml` and explain the evidence behind each rule.

Copy the prompt into a chat with your assistant. Replace the three bracketed sections with the contents of `examples/sqlite/schema.sql`, the summary in `profile.txt` and the guarantees you can verify. Then send it.

```text
Draft a YAML constraints file for an isitright SQL audit. Use JSON Schema Draft 2020-12. The database is an object with one array per table. Each array item is a row object. Put column rules under properties.<table>.items.properties. Mark the draft with x-status: proposed at the top level.

Table definitions
[paste the CREATE TABLE statements]

Profile of current rows
[paste the summary]

Guarantees enforced by the application or source system
[list them or write "none beyond the schema"]

Include only rules supported by the definitions or guarantees. Use the exact table and column names. Allow null wherever it is possible. Treat the profile as a source of questions.

Return one YAML block. Then list the evidence for each rule and any questions I should ask. For each question, describe a mistake the audit could miss if the rule were too strict.
```

Compare the draft with [a working constraints file](../sql/domain-constraints.md#write-a-constraints-file). For example, the sample contains only `north` and `south`. If the system also accepts `east` and `west`, a two-region rule would exclude valid invoices.

Save the draft as `rules.yaml`. Proposed rules already reject data. Remove unsupported rules before running the audit. Remove `x-status: proposed` only after reviewing the remaining rules.

```console
isitright sql check --database invoices.sqlite --reference examples/sqlite/reference.sql \
  --candidate examples/sqlite/candidate.sql --constraints rules.yaml --output-dir artifacts/rules
```

Open `artifacts/rules/case_report.md` and [check which changes your rules cover](../sql/domain-constraints.md#check-your-rules). If the payment example vanishes, check whether the draft ruled out `NULL`.

If you’re using SQLite, you can now [audit a suite](../sql/audit-a-suite.md). The remaining steps are for PostgreSQL.

<span id="3-fit-a-schema-to-the-supported-subset"></span>

## Step 3. Fit a schema to the supported subset

For PostgreSQL, isitright builds a temporary database from table definitions written in SQL’s data definition language (DDL). A full dump can include unrelated objects that the [schema reader](../sql/supported-sql.md#schemas) can’t use.

Copy the prompt below into a chat with your AI assistant. Replace the brackets with your two queries and a copy of the [schema-only dump](../sql/engines.md#export-your-postgresql-table-definitions), then send it. You’ll get a smaller schema and a list of changes. Check each change against the original before you run the queries.

```text
Prepare PostgreSQL table definitions for an isitright audit. Keep the tables and columns the queries use and any tables needed by foreign keys. Preserve constraints on the retained data. Stop and explain if a required key, type or rule cannot be represented. Do not invent replacement keys or silently change types.

Use unqualified table names. Keep single-column primary keys of type SMALLINT, INTEGER, BIGINT, TEXT, VARCHAR or UUID. Foreign keys must be single columns of the same type as the target. Keys can be inline or table-level.

Other allowed types are NUMERIC, DECIMAL, REAL, DOUBLE PRECISION, BOOLEAN, DATE, TIMESTAMP and TIMESTAMPTZ. Use VARCHAR lengths from 1 to 10000. For NUMERIC(p,s) use precision 1 to 1000 and scale 0 to p.

Keep single-column UNIQUE, literal defaults, GENERATED BY DEFAULT AS IDENTITY and CHECK constraints. Flag composite keys, cyclic references, foreign-key actions, expression defaults, GENERATED ALWAYS identity, views, triggers, enums, arrays and jsonb.

Queries
[paste the reference and candidate SQL]

Schema
[paste the schema-only dump]

Return one SQL block followed by a list of changes and their consequences.
```

<span id="4-check-the-result"></span>

## Step 4. Check the result

Run both queries on the smaller schema to check that isitright can build the tables and evaluate the pair.

Save the reviewed schema as `trimmed.sql` alongside the expected query in `ref.sql` and the agent’s query in `cand.sql`. With the [PostgreSQL extra installed](../sql/engines.md#choosing-an-engine), run the pair.

```console
isitright sql check --engine postgres --schema trimmed.sql --reference ref.sql --candidate cand.sql
```

If the error names an unsupported construct, check whether the queries depend on it. For example, dropping a unique key can admit duplicate invoices. Keep the reviewed DDL with the report so a reviewer can see which rules applied.
