"""Command-line interface for isitright."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from isitright import __version__
from isitright.core.evidence import (
    ALLOW_UNAUDITED_HELP,
    FAIL_ON_EMULATED_HELP,
    AuditReport,
    CaseReport,
    DivergenceStatus,
    EvidenceGrade,
    FailOn,
    ci_outcome,
    describe_graded_findings,
    domain_gate_warning,
    nothing_audited,
)
from isitright.core.paths import UnsafePathError
from isitright.core.record import (
    RECORD_SALT,
    load_record,
    load_report,
    publish_record,
    read_salt,
    record_line,
    verify_record,
)
from isitright.packs.data.cli import data_app
from isitright.packs.research.cli import research_app
from isitright.packs.sql import (
    CheckConfig,
    InputError,
    SqlInputError,
    check,
    check_suite,
    export_eval_cases,
    replay_report,
)
from isitright.packs.sql.constraints_file import ConstraintInputError
from isitright.packs.sql.dialects import resolve_dialect_and_engine
from isitright.packs.sql.models import (
    ColumnComparisonPolicy,
    FloatComparisonMode,
    NumericPolicy,
    OrderingPolicy,
)
from isitright.packs.sql.native import (
    BigQueryHost,
    ConnectionHost,
    InlineHost,
    TrinoHost,
    load_connection,
    load_env_file,
)
from isitright.packs.sql.presets import preset_fields
from isitright.packs.sql.reports import (
    ReportFormat,
    domain_rules,
    write_case_report,
    write_suite_report,
)
from isitright.packs.sql.slicing import (
    DEFAULT_CAP as DEFAULT_SLICE_CAP,
)
from isitright.packs.sql.slicing import (
    DEFAULT_PAD as DEFAULT_SLICE_PAD,
)
from isitright.packs.sql.slicing import (
    SliceError,
    slice_database,
)
from isitright.packs.sql.suite import SuiteInputError
from isitright.packs.sql.templates import parse_params

EXIT_INTERNAL_ERROR = 1
EXIT_INVALID_INPUT = 2
EXIT_POLICY_TRIGGERED = 3

ORDERING_HELP = (
    "Result-order policy. auto requires order only when the reference query has a "
    "top-level ORDER BY; ordered always requires order; unordered always ignores order."
)

app = typer.Typer(
    name="isitright",
    help="Stress-test agent evals: Does your eval case still pass when the data changes?",
    no_args_is_help=True,
)
sql_app = typer.Typer(
    help="Audit text-to-SQL programs (SQLite, PostgreSQL, BigQuery, Presto, Trino)."
)
app.add_typer(sql_app, name="sql")
agents_app = typer.Typer(help="Audit tool-using agents against perturbed worlds over MCP.")
app.add_typer(agents_app, name="agents")
hints_app = typer.Typer(help="Propose hints with a model, then confirm them (labeled proposed).")
agents_app.add_typer(hints_app, name="hints")
app.add_typer(data_app, name="data")
app.add_typer(research_app, name="research")
record_app = typer.Typer(
    help="Publish an audit record (counts only, safe to commit); check it against the full report."
)
app.add_typer(record_app, name="record")


class Engine(StrEnum):
    SQLITE = "sqlite"
    POSTGRES = "postgres"
    DUCKDB = "duckdb"


class Dialect(StrEnum):
    SQLITE = "sqlite"
    POSTGRES = "postgres"
    BIGQUERY = "bigquery"
    PRESTO = "presto"
    TRINO = "trino"


class Confirm(StrEnum):
    BIGQUERY = "bigquery"
    TRINO = "trino"
    CONNECTION = "connection"


class NestedScope(StrEnum):
    PATH = "path"
    COLUMN = "column"


class AgentsFailOn(StrEnum):
    NONE = "none"
    INVARIANT = "invariant-violation"
    ANY_FINDING = "any-finding"
    """A finding whose paired test decided a higher failure rate. The same as ``rate-increase``."""
    RATE_INCREASE = "rate-increase"
    OBSERVED_FAILURE = "observed-failure"
    """Also a failure observed on a valid world with no rate decision."""


def version_callback(value: bool) -> None:
    if value:
        typer.echo(f"isitright {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=version_callback, is_eager=True, help="Show version."),
    ] = None,
) -> None:
    """Stress-test agent evals with valid changes to the world and replayable evidence."""
    del version


class _CandidateProgress:
    """Print candidate outcomes as they occur, without changing report contents."""

    def __init__(self) -> None:
        self.current_case: str | None = None

    def update(self, case_id: str, outcome: str) -> None:
        if self.current_case != case_id:
            self.finish()
            self.current_case = case_id
            typer.echo(f"{case_id}: ", nl=False)
        typer.echo(
            {"agreement": ".", "counterexample": "C", "rejected": "x", "error": "?"}[outcome],
            nl=False,
        )

    def finish(self) -> None:
        if self.current_case is not None:
            typer.echo()
            self.current_case = None


class _RunProgress:
    """Print one marker per agent run, a line per world, and count the runs (on stderr)."""

    LEGEND = (
        ". as expected  V invariant violated  N expected behavior not met  "
        "? not judged  E run did not complete"
    )

    def __init__(self) -> None:
        self.current_world: str | None = None
        self.runs = 0
        self.started = time.monotonic()

    def update(self, world_id: str, marker: str) -> None:
        if self.current_world != world_id:
            self.finish()
            self.current_world = world_id
            typer.echo(f"{world_id}: ", nl=False, err=True)
        self.runs += 1
        typer.echo(marker, nl=False, err=True)

    def finish(self) -> None:
        if self.current_world is not None:
            typer.echo(err=True)
            self.current_world = None

    def elapsed(self) -> str:
        minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}h {minutes:02d}m {seconds:02d}s"
        return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"


def _config(
    seed: int,
    max_attempts: int,
    minimization_attempts: int,
    timeout: float,
    max_result_rows: int,
    column_policy: ColumnComparisonPolicy,
    ordering: OrderingPolicy,
    float_mode: FloatComparisonMode,
    float_rtol: float,
    float_atol: float,
    null_as_zero: bool = False,
    column_vectors: bool = False,
    reference_columns: str | None = None,
    wall_time: float | None = None,
    nested_scope: str = "path",
    numeric_policy: NumericPolicy = NumericPolicy.STRICT,
    preset: str | None = None,
    nan_as_zero: bool = False,
) -> CheckConfig:
    config = CheckConfig(
        seed=seed,
        max_attempts=max_attempts,
        minimization_max_attempts=minimization_attempts,
        timeout_seconds=timeout,
        max_result_rows=max_result_rows,
        column_policy=column_policy,
        ordering_policy=ordering,
        float_mode=float_mode,
        float_relative_tolerance=float_rtol,
        float_absolute_tolerance=float_atol,
        null_as_zero=null_as_zero,
        nan_as_zero=nan_as_zero,
        column_vectors=column_vectors,
        reference_columns=_columns(reference_columns),
        wall_time_seconds=wall_time,
        nested_scope="column" if nested_scope == "column" else "path",
        numeric_policy=numeric_policy,
    )
    if preset is None:
        return config
    try:
        return CheckConfig.model_validate({**config.model_dump(), **preset_fields(preset)})
    except (SqlInputError, ValueError) as error:
        raise typer.BadParameter(str(error)) from error


# CLI option -> the CheckConfig field a preset sets
_PRESET_OPTIONS = {
    "column_policy": "column_policy",
    "ordering": "ordering_policy",
    "numeric_policy": "numeric_policy",
    "float_mode": "float_mode",
    "float_rtol": "float_relative_tolerance",
    "float_atol": "float_absolute_tolerance",
    "null_as_zero": "null_as_zero",
    "nan_as_zero": "nan_as_zero",
    "column_vectors": "column_vectors",
}


def _check_preset(ctx: typer.Context, preset: str | None) -> None:
    """A preset sets the comparison options it names: refuse to combine it with the same option
    given on the command line, so neither silently wins."""
    if preset is None:
        return
    given = [
        f"--{name.replace('_', '-')}"
        for name in _PRESET_OPTIONS
        if getattr(ctx.get_parameter_source(name), "name", None) == "COMMANDLINE"
    ]
    if given:
        raise typer.BadParameter(
            f"--preset {preset} sets the comparison; do not also give {', '.join(given)}"
        )


def _columns(text: str | None) -> list[int] | None:
    if text is None:
        return None
    try:
        return [int(part) for part in text.split(",") if part.strip()]
    except ValueError as error:
        raise typer.BadParameter("--reference-columns must be integers like 0,2") from error


def _resolve(engine: Engine | None, dialect: Dialect | None) -> tuple[Engine, str | None]:
    """The engine to run on and the dialect name (None keeps the 0.6 meaning of --engine)."""
    chosen, name = resolve_dialect_and_engine(
        engine.value if engine else None, dialect.value if dialect else None
    )
    return Engine(name), (chosen.name if dialect else None)


def _confirm_host(
    confirm: Confirm | None,
    *,
    connection: str | None,
    trust_code: bool,
    bq_project: str | None,
    max_bytes_billed: int,
    env_file: Path | None,
    trino: tuple[str, int, str, str, str],
) -> InlineHost | None:
    """The native host named by --confirm, or None. No credential is read here: BigQuery's client
    reads them from the environment when the first query is sent."""
    if confirm is None:
        return None
    if confirm is Confirm.BIGQUERY:
        if env_file is not None:
            load_env_file(env_file, ["GOOGLE_APPLICATION_CREDENTIALS"])
        return BigQueryHost(project=bq_project, max_bytes_billed=max_bytes_billed)
    if confirm is Confirm.TRINO:
        host, port, user, catalog, schema = trino
        return TrinoHost(host=host, port=port, user=user, catalog=catalog, schema=schema)
    if connection is None:
        raise SqlInputError("--confirm connection needs --connection module:function")
    if not trust_code:
        raise SqlInputError("--connection runs your code: pass --trust-code to allow it")
    return ConnectionHost(run=load_connection(connection))


def _source(engine: Engine, database: Path | None, schema: Path | None) -> dict[str, Any]:
    if engine is Engine.SQLITE:
        if (database is None) == (schema is None):
            raise typer.BadParameter("sqlite needs exactly one of --database and --schema")
        return {"database": database} if database else {"ddl": schema.read_text(encoding="utf-8")}  # type: ignore[union-attr]
    if schema is None or database is not None:
        raise typer.BadParameter(f"{engine.value} needs --schema (DDL) and no --database")
    return {"ddl": schema.read_text(encoding="utf-8")}


_INPUT_ERRORS = (InputError, SqlInputError, ConstraintInputError, SuiteInputError, OSError)


def _finish_ci(
    cases: Sequence[CaseReport], fail_on: FailOn, allow_unaudited: bool, fail_on_emulated: bool
) -> None:
    """Print what the policy held back and exit 3 (policy) or 4 (no case audited)."""
    code, notes = ci_outcome(
        cases, fail_on, allow_unaudited=allow_unaudited, include_emulated=fail_on_emulated
    )
    for note in notes:
        typer.echo(note, err=True)
    if code:
        raise typer.Exit(code)


@sql_app.command("check")
def check_command(
    ctx: typer.Context,
    reference_sql: Annotated[Path, typer.Option("--reference", exists=True, dir_okay=False)],
    candidate_sql: Annotated[Path, typer.Option("--candidate", exists=True, dir_okay=False)],
    engine: Annotated[
        Engine | None,
        typer.Option(help="Where states run: sqlite, postgres (native) or duckdb (emulated)."),
    ] = None,
    dialect: Annotated[
        Dialect | None,
        typer.Option(help="The SQL the queries are written in; by default it follows --engine."),
    ] = None,
    param: Annotated[
        list[str] | None,
        typer.Option("--param", help="NAME=VALUE for a <NAME> or {{ NAME }} placeholder."),
    ] = None,
    null_as_zero: Annotated[
        bool, typer.Option(help="Count NULL as 0 when comparing (a benchmark rule).")
    ] = False,
    nan_as_zero: Annotated[
        bool, typer.Option(help="Count a numeric NaN as 0 when comparing (a benchmark rule).")
    ] = False,
    numeric_policy: Annotated[
        NumericPolicy,
        typer.Option(
            help="strict: a number equals one of the same kind (1 differs from 1.0). by_value: "
            "integers, decimals and floats compare as numbers (1 equals 1.0)."
        ),
    ] = NumericPolicy.STRICT,
    preset: Annotated[
        str | None,
        typer.Option(
            help="Compare in the manner of a benchmark's evaluator (benchmark-inspired, not "
            "shown to conform): bird or spider2. Sets the column, ordering, numeric, float, "
            "NULL and vector options; do not combine with them."
        ),
    ] = None,
    column_vectors: Annotated[
        bool, typer.Option(help="Compare columns as independent sorted vectors when unordered.")
    ] = False,
    reference_columns: Annotated[
        str | None,
        typer.Option(help="Compare only these reference columns (0-based, comma separated)."),
    ] = None,
    wall_time: Annotated[
        float | None, typer.Option(min=0.001, help="Stop the search after this many seconds.")
    ] = None,
    nested_scope: Annotated[
        NestedScope,
        typer.Option(
            help="Nested columns (BigQuery, Presto, Trino): generate and mutate only the paths "
            "the queries read (path), or every field of a column they read (column, as in 0.7)."
        ),
    ] = NestedScope.PATH,
    database: Annotated[
        Path | None, typer.Option(exists=True, dir_okay=False, readable=True, help="SQLite file.")
    ] = None,
    schema: Annotated[
        Path | None, typer.Option(exists=True, dir_okay=False, readable=True, help="DDL file.")
    ] = None,
    constraints: Annotated[
        Path | None, typer.Option("--constraints", exists=True, dir_okay=False)
    ] = None,
    seed: Annotated[int, typer.Option()] = 0,
    max_attempts: Annotated[int, typer.Option(min=1)] = 500,
    minimization_attempts: Annotated[int, typer.Option(min=0)] = 500,
    timeout: Annotated[float, typer.Option(min=0.001)] = 30.0,
    max_result_rows: Annotated[int, typer.Option(min=1)] = 10_000,
    column_policy: Annotated[ColumnComparisonPolicy, typer.Option()] = (
        ColumnComparisonPolicy.POSITIONAL
    ),
    ordering: Annotated[OrderingPolicy, typer.Option(help=ORDERING_HELP)] = OrderingPolicy.AUTO,
    float_mode: Annotated[FloatComparisonMode, typer.Option()] = FloatComparisonMode.ISCLOSE,
    float_rtol: Annotated[float, typer.Option(min=0)] = 1e-9,
    float_atol: Annotated[float, typer.Option(min=0)] = 1e-12,
    output_dir: Annotated[Path, typer.Option()] = Path("artifacts/check"),
    report_format: Annotated[ReportFormat, typer.Option("--format")] = ReportFormat.BOTH,
    fail_on: Annotated[FailOn, typer.Option()] = FailOn.NONE,
    fail_on_emulated: Annotated[
        bool, typer.Option("--fail-on-emulated", help=FAIL_ON_EMULATED_HELP)
    ] = False,
    allow_unaudited: Annotated[
        bool, typer.Option("--allow-unaudited", help=ALLOW_UNAUDITED_HELP)
    ] = False,
    confirm: Annotated[
        Confirm | None,
        typer.Option(
            help="Confirm findings of a warehouse dialect natively with the state inlined: "
            "bigquery, trino, or connection (your own function: --connection, --trust-code). "
            "bigquery and trino need their extras, which isitright[all] does not install."
        ),
    ] = None,
    connection: Annotated[
        str | None,
        typer.Option(
            help="module:function, a callable run(sql) -> (columns, rows) for --confirm connection."
        ),
    ] = None,
    trust_code: Annotated[
        bool,
        typer.Option("--trust-code", help="Allow loading and running the --connection function."),
    ] = False,
    bq_project: Annotated[
        str | None, typer.Option(help="BigQuery project that runs the confirmation queries.")
    ] = None,
    max_bytes_billed: Annotated[
        int, typer.Option(min=1, help="Cap on bytes BigQuery may bill for one confirmation query.")
    ] = 100 * 1024 * 1024,
    env_file: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            dir_okay=False,
            help="Dotenv-style file; only GOOGLE_APPLICATION_CREDENTIALS is read from it, and "
            "never printed or written to a report.",
        ),
    ] = None,
    trino_host: Annotated[str, typer.Option(help="Trino host for --confirm trino.")] = "localhost",
    trino_port: Annotated[int, typer.Option()] = 8080,
    trino_user: Annotated[str, typer.Option()] = "isitright",
    trino_catalog: Annotated[str, typer.Option()] = "memory",
    trino_schema: Annotated[str, typer.Option()] = "default",
    verify_native: Annotated[
        bool,
        typer.Option(
            help="Re-execute findings from the duckdb engine on PostgreSQL when it is installed."
        ),
    ] = True,
    gold_trusted: Annotated[
        bool | None,
        typer.Option(
            "--gold-trusted/--gold-untrusted",
            help="Say whether you know the reference (gold) query is right. Recorded in the "
            "report; a finding on an untrusted reference says so. Default: unknown.",
        ),
    ] = None,
) -> None:
    """Compare one query pair on perturbed worlds of a database or schema."""
    progress = _CandidateProgress()
    try:
        _check_preset(ctx, preset)
        engine, dialect_name = _resolve(engine, dialect)
        if engine is not Engine.SQLITE and output_dir.exists():
            raise SqlInputError("output directory already exists; choose a new directory")
        source = _source(engine, database, schema)
        typer.echo("Live candidate states: . agreement  C difference  x rejected  ? error")
        result = check(
            reference_sql=reference_sql.read_text(encoding="utf-8"),
            candidate_sql=candidate_sql.read_text(encoding="utf-8"),
            engine=engine.value,
            dialect=dialect_name,
            params=parse_params(param or []),
            confirm=_confirm_host(
                confirm,
                connection=connection,
                trust_code=trust_code,
                bq_project=bq_project,
                max_bytes_billed=max_bytes_billed,
                env_file=env_file,
                trino=(trino_host, trino_port, trino_user, trino_catalog, trino_schema),
            ),
            constraints_file=constraints,
            verify_native=None if verify_native else False,
            gold_trusted=gold_trusted,
            gold_trust_basis="stated on the command line" if gold_trusted is not None else None,
            config=_config(
                seed,
                max_attempts,
                minimization_attempts,
                timeout,
                max_result_rows,
                column_policy,
                ordering,
                float_mode,
                float_rtol,
                float_atol,
                null_as_zero,
                column_vectors,
                reference_columns,
                wall_time,
                nested_scope.value,
                numeric_policy,
                preset,
                nan_as_zero,
            ),
            _progress=lambda event: progress.update("Candidate states", event),
            **source,
        )
        progress.finish()
        written = write_case_report(result, output_dir, report_format)
    except _INPUT_ERRORS as error:
        progress.finish()
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    except typer.BadParameter:
        raise
    except Exception as error:
        progress.finish()
        typer.echo(f"internal error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error

    typer.echo(result.headline)
    if engine is not Engine.SQLITE:
        _print_case_summary(result, output_dir)
    for path in written:
        typer.echo(f"Wrote {path}")
    typer.echo(record_line(output_dir, "case_report.json"))
    if warning := domain_gate_warning([result], fail_on):
        typer.echo(warning, err=True)
    _finish_ci([result], fail_on, allow_unaudited, fail_on_emulated)


@sql_app.command("slice")
def slice_command(
    database: Annotated[
        Path, typer.Option(exists=True, dir_okay=False, readable=True, help="SQLite file.")
    ],
    reference_sql: Annotated[Path, typer.Option("--reference", exists=True, dir_okay=False)],
    output: Annotated[Path, typer.Option(help="The slice to write (a new SQLite file).")],
    cap: Annotated[
        int, typer.Option(min=1, help="Joined tuples of the reference query to keep.")
    ] = DEFAULT_SLICE_CAP,
    pad: Annotated[
        int, typer.Option(min=0, help="Rows kept of each table only a subquery names.")
    ] = DEFAULT_SLICE_PAD,
) -> None:
    """Cut a small database from a large one: the rows the reference query used.

    Use the result as --database of `sql check`. The audit then covers worlds near the slice, not
    the original database, and says so only if you do: keep the slice with the report.
    """
    try:
        result = slice_database(
            database, reference_sql.read_text(encoding="utf-8"), output, cap=cap, pad=pad
        )
    except (SliceError, OSError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(f"Wrote {result.path}: {result.rows} rows, {result.tuples} joined tuples.")


@sql_app.command("suite")
def suite_command(
    ctx: typer.Context,
    cases: Annotated[Path, typer.Option(exists=True, dir_okay=False, readable=True)],
    engine: Annotated[
        Engine | None,
        typer.Option(help="Where states run: sqlite, postgres (native) or duckdb (emulated)."),
    ] = None,
    dialect: Annotated[
        Dialect | None,
        typer.Option(help="The SQL the queries are written in; by default it follows --engine."),
    ] = None,
    param: Annotated[
        list[str] | None,
        typer.Option("--param", help="NAME=VALUE for a <NAME> or {{ NAME }} placeholder."),
    ] = None,
    null_as_zero: Annotated[
        bool, typer.Option(help="Count NULL as 0 when comparing (a benchmark rule).")
    ] = False,
    nan_as_zero: Annotated[
        bool, typer.Option(help="Count a numeric NaN as 0 when comparing (a benchmark rule).")
    ] = False,
    numeric_policy: Annotated[
        NumericPolicy,
        typer.Option(
            help="strict: a number equals one of the same kind (1 differs from 1.0). by_value: "
            "integers, decimals and floats compare as numbers (1 equals 1.0)."
        ),
    ] = NumericPolicy.STRICT,
    preset: Annotated[
        str | None,
        typer.Option(
            help="Compare in the manner of a benchmark's evaluator (benchmark-inspired, not "
            "shown to conform): bird or spider2. Sets the column, ordering, numeric, float, "
            "NULL and vector options; do not combine with them."
        ),
    ] = None,
    column_vectors: Annotated[
        bool, typer.Option(help="Compare columns as independent sorted vectors when unordered.")
    ] = False,
    reference_columns: Annotated[
        str | None,
        typer.Option(help="Compare only these reference columns (0-based, comma separated)."),
    ] = None,
    wall_time: Annotated[
        float | None, typer.Option(min=0.001, help="Stop the search after this many seconds.")
    ] = None,
    nested_scope: Annotated[
        NestedScope,
        typer.Option(
            help="Nested columns (BigQuery, Presto, Trino): generate and mutate only the paths "
            "the queries read (path), or every field of a column they read (column, as in 0.7)."
        ),
    ] = NestedScope.PATH,
    database: Annotated[
        Path | None, typer.Option(exists=True, dir_okay=False, readable=True, help="SQLite file.")
    ] = None,
    schema: Annotated[
        Path | None, typer.Option(exists=True, dir_okay=False, readable=True, help="DDL file.")
    ] = None,
    constraints: Annotated[
        Path | None, typer.Option("--constraints", exists=True, dir_okay=False)
    ] = None,
    seed: Annotated[int, typer.Option()] = 0,
    max_attempts: Annotated[int, typer.Option(min=1)] = 500,
    minimization_attempts: Annotated[int, typer.Option(min=0)] = 500,
    timeout: Annotated[float, typer.Option(min=0.001)] = 30.0,
    max_result_rows: Annotated[int, typer.Option(min=1)] = 10_000,
    column_policy: Annotated[ColumnComparisonPolicy, typer.Option()] = (
        ColumnComparisonPolicy.POSITIONAL
    ),
    ordering: Annotated[OrderingPolicy, typer.Option(help=ORDERING_HELP)] = OrderingPolicy.AUTO,
    float_mode: Annotated[FloatComparisonMode, typer.Option()] = FloatComparisonMode.ISCLOSE,
    float_rtol: Annotated[float, typer.Option(min=0)] = 1e-9,
    float_atol: Annotated[float, typer.Option(min=0)] = 1e-12,
    output_dir: Annotated[Path, typer.Option()] = Path("artifacts/suite"),
    report_format: Annotated[ReportFormat, typer.Option("--format")] = ReportFormat.BOTH,
    fail_on: Annotated[FailOn, typer.Option()] = FailOn.NONE,
    fail_on_emulated: Annotated[
        bool, typer.Option("--fail-on-emulated", help=FAIL_ON_EMULATED_HELP)
    ] = False,
    allow_unaudited: Annotated[
        bool, typer.Option("--allow-unaudited", help=ALLOW_UNAUDITED_HELP)
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show every case and written artifact.")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Show only totals and the report directory.")
    ] = False,
    confirm: Annotated[
        Confirm | None,
        typer.Option(
            help="Confirm findings of a warehouse dialect natively with the state inlined: "
            "bigquery, trino, or connection (your own function: --connection, --trust-code). "
            "bigquery and trino need their extras, which isitright[all] does not install."
        ),
    ] = None,
    connection: Annotated[
        str | None,
        typer.Option(
            help="module:function, a callable run(sql) -> (columns, rows) for --confirm connection."
        ),
    ] = None,
    trust_code: Annotated[
        bool,
        typer.Option("--trust-code", help="Allow loading and running the --connection function."),
    ] = False,
    bq_project: Annotated[
        str | None, typer.Option(help="BigQuery project that runs the confirmation queries.")
    ] = None,
    max_bytes_billed: Annotated[
        int, typer.Option(min=1, help="Cap on bytes BigQuery may bill for one confirmation query.")
    ] = 100 * 1024 * 1024,
    env_file: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            dir_okay=False,
            help="Dotenv-style file; only GOOGLE_APPLICATION_CREDENTIALS is read from it, and "
            "never printed or written to a report.",
        ),
    ] = None,
    trino_host: Annotated[str, typer.Option(help="Trino host for --confirm trino.")] = "localhost",
    trino_port: Annotated[int, typer.Option()] = 8080,
    trino_user: Annotated[str, typer.Option()] = "isitright",
    trino_catalog: Annotated[str, typer.Option()] = "memory",
    trino_schema: Annotated[str, typer.Option()] = "default",
    verify_native: Annotated[
        bool,
        typer.Option(
            help="Re-execute findings from the duckdb engine on PostgreSQL when it is installed."
        ),
    ] = True,
) -> None:
    """Analyze a JSONL evaluation suite with per-case isolation and ranking."""
    if verbose and quiet:
        raise typer.BadParameter("--verbose and --quiet cannot be used together")
    progress = _CandidateProgress()
    try:
        _check_preset(ctx, preset)
        engine, dialect_name = _resolve(engine, dialect)
        if engine is not Engine.SQLITE and output_dir.exists():
            raise SqlInputError("output directory already exists; choose a new directory")
        source = _source(engine, database, schema)
        if not quiet:
            typer.echo("Live candidate states: . agreement  C difference  x rejected  ? error")
        result = check_suite(
            cases=cases,
            engine=engine.value,
            dialect=dialect_name,
            params=parse_params(param or []),
            confirm=_confirm_host(
                confirm,
                connection=connection,
                trust_code=trust_code,
                bq_project=bq_project,
                max_bytes_billed=max_bytes_billed,
                env_file=env_file,
                trino=(trino_host, trino_port, trino_user, trino_catalog, trino_schema),
            ),
            constraints_file=constraints,
            verify_native=None if verify_native else False,
            config=_config(
                seed,
                max_attempts,
                minimization_attempts,
                timeout,
                max_result_rows,
                column_policy,
                ordering,
                float_mode,
                float_rtol,
                float_atol,
                null_as_zero,
                column_vectors,
                reference_columns,
                wall_time,
                nested_scope.value,
                numeric_policy,
                preset,
                nan_as_zero,
            ),
            _progress=progress.update if not quiet else None,
            **source,
        )
        progress.finish()
        written = write_suite_report(result, output_dir, report_format)
    except _INPUT_ERRORS as error:
        progress.finish()
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    except Exception as error:
        progress.finish()
        typer.echo(f"internal error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error

    _print_suite_output(
        result, output_dir=output_dir, written=written, verbose=verbose, quiet=quiet
    )
    if engine is Engine.DUCKDB:
        # DuckDB without --dialect emulates PostgreSQL (the 0.6 meaning of --engine duckdb)
        typer.echo(_emulation_line(result.cases, dialect_name or "postgres"))
    if warning := domain_gate_warning(result.cases, fail_on):
        typer.echo(warning, err=True)
    _finish_ci(result.cases, fail_on, allow_unaudited, fail_on_emulated)


@record_app.command("publish")
def record_publish_command(
    source: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=False,
            help="The output directory of an audit: it holds audit-record.json and .md.",
        ),
    ],
    destination: Annotated[
        Path, typer.Argument(help="Where to put the record, for example in an eval repository.")
    ] = Path(".isitright"),
) -> None:
    """Put the audit record (counts only) of an audit into a folder you can commit. The record
    is checked against its model and written again, and its page is generated from it: nothing is
    copied as it is. The salt that checks it stays in the output directory with the full report."""
    try:
        copied = publish_record(source, destination)
    except (OSError, ValueError) as error:
        typer.echo(f"Publish error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    for path in copied:
        typer.echo(f"Wrote {path}")
    typer.echo(
        f"Keep {RECORD_SALT} and the full report private; they are what proves the record. "
        "Add *.salt to .gitignore."
    )


@record_app.command("verify")
def record_verify_command(
    record: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    report: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, readable=True, help="The full report (a report.json)."
        ),
    ],
    salt_file: Annotated[
        Path,
        typer.Option("--salt-file", exists=True, dir_okay=False, help="The audit-record.salt."),
    ],
) -> None:
    """Check that a record describes a full report: the counts, the settings, and the digest of
    the cases, which needs the salt. Exit 0 when it does, 1 when it does not."""
    try:
        parsed = load_record(record)
        audit = load_report(report)
        problems = verify_record(parsed, audit, read_salt(salt_file))
    except (OSError, ValueError) as error:
        typer.echo(f"Verify error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    if problems:
        typer.echo("The record does not describe this report:")
        for problem in problems:
            typer.echo(f"  {problem}")
        raise typer.Exit(EXIT_INTERNAL_ERROR)
    typer.echo(
        f"The record describes this report: {parsed.cases_audited} cases, "
        "the same outcomes and the same digest of the cases."
    )


@sql_app.command("replay")
def replay_command(
    report: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    timeout: Annotated[float, typer.Option(min=0.001)] = 30.0,
    max_result_rows: Annotated[int, typer.Option(min=1)] = 10_000,
) -> None:
    """Replay the first counterexample of a case report from its recorded world."""
    try:
        audit = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
        result = replay_report(
            audit.cases[0], timeout_seconds=timeout, max_result_rows=max_result_rows
        )
    except _INPUT_ERRORS as error:
        typer.echo(f"Replay error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    except Exception as error:
        typer.echo(f"Replay error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error
    if result["reproduced"]:
        typer.echo(
            f"Reproduced both query outputs on {result['execution_engine']} "
            f"{result['engine_version']}."
        )
    elif result.get("inconclusive"):
        typer.echo(f"Replay was inconclusive: {result['inconclusive']}.")
    else:
        typer.echo("Replay did not reproduce both recorded outputs.")
    if not result["version_matches"]:
        typer.echo(
            f"Engine version differs from the recorded version {result['recorded_engine_version']}."
        )
    if not result["reproduced"]:
        raise typer.Exit(EXIT_INTERNAL_ERROR)


@sql_app.command("export")
def export_command(
    report: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    output: Annotated[Path, typer.Option(help="JSONL file to append eval cases to.")],
) -> None:
    """Export a report's counterexamples as new eval cases (one JSON object per line)."""
    try:
        audit = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
        cases = [c for case in audit.cases if case.findings for c in export_eval_cases(case)]
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("a", encoding="utf-8") as handle:
            for case in cases:
                handle.write(json.dumps(case.model_dump(mode="json"), sort_keys=True) + "\n")
    except Exception as error:
        typer.echo(f"Export error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(f"Exported {len(cases)} eval case(s) to {output}")


_ENGINE_LABELS = {"postgres": "PostgreSQL", "bigquery": "BigQuery", "presto": "Presto"}


def _engine_label(dialect: str) -> str:
    return _ENGINE_LABELS.get(dialect, dialect.capitalize())


def _emulation_line(cases: Sequence[CaseReport], dialect: str) -> str:
    """What DuckDB's emulation means for these findings, from the verification records, in three
    states: confirmed on the native engine; checked there, where it disagrees in a different way;
    and not confirmed. Not confirmed covers a ``NOT_VERIFIED`` record and a missing one alike: the
    record does not say whether the native engine was reached (an unavailable host, verification
    turned off, a timeout and a failed comparison are all ``NOT_VERIFIED``), so nothing here says
    that it was not."""
    label = _engine_label(dialect)
    found = [
        case
        for case in cases
        if case.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
        and case.execution_fidelity.found_on == "EMULATED"
    ]
    prefix = f"DuckDB is an approximation of {label}; "
    if not found:
        if nothing_audited(cases):
            return prefix + "no findings were available for native confirmation."
        return prefix + "no difference was found to check there."
    confirmed = different = unconfirmed = 0
    for case in found:
        record = case.findings[0].fidelity.verification if case.findings else None
        if case.execution_fidelity.verified_on:
            confirmed += 1
        elif record is not None and record.status == "DIFFERENT_CATEGORY":
            different += 1
        else:
            unconfirmed += 1  # a NOT_VERIFIED record or none: not confirmed, whatever the reason
    if confirmed == len(found):
        return prefix + f"all {confirmed} finding(s) were confirmed on {label}."
    hint = "" if dialect == "postgres" else " (use --confirm)"
    # (count, phrase after "N finding(s)", phrase after "N" once a count has been named)
    parts = [
        (confirmed, f"were confirmed on {label}", "were confirmed there"),
        (
            different,
            f"were checked on {label}, which disagrees in a different way (not confirmed)",
            "were checked there, which disagrees in a different way (not confirmed)",
        ),
        (unconfirmed, f"were not confirmed on {label}{hint}", f"were not confirmed there{hint}"),
    ]
    named = [part for part in parts if part[0]]
    phrases = [
        f"{count} finding(s) {first}" if index == 0 else f"{count} {later}"
        for index, (count, first, later) in enumerate(named)
    ]
    return prefix + " and ".join(phrases) + "."


def _print_case_summary(result: CaseReport, output_dir: Path) -> None:
    """Explain a PostgreSQL or DuckDB check without requiring report-contract knowledge."""
    tested = result.search.executed
    version = (result.execution_fidelity.engine or "").partition(" ")[2]
    suffix = f" {version}" if version else ""
    dialect = str(result.extensions.get("sql", {}).get("target_dialect", "postgres"))
    engine_label = _engine_label(dialect)
    if result.execution_fidelity.found_on == "EMULATED":
        engine = f"DuckDB{suffix} (emulating {engine_label})"
    else:
        engine = f"native PostgreSQL{suffix}"
    typer.echo(
        f"Tested {tested} generated database state{'' if tested == 1 else 's'} using {engine}."
    )
    status = result.divergence_status
    if status is DivergenceStatus.COUNTEREXAMPLE_FOUND and result.findings:
        finding = result.findings[0]
        divergence = finding.divergence
        typer.echo(f"Found a difference on a {divergence['generator']} state:")
        typer.echo(f"  Data: {json.dumps(divergence['candidate_state'], ensure_ascii=False)}")
        for label, key in (("Reference", "reference_result"), ("Candidate", "candidate_result")):
            rows = divergence[key]["rows"]
            values = [[value["value"] for value in row] for row in rows[:5]]
            shown = json.dumps(values, ensure_ascii=False)
            if len(rows) > 5:
                shown += f" (showing 5 of {len(rows)} rows)"
            typer.echo(f"  {label} returned: {shown}")
        validity = {
            "validated": "supplied domain rules passed",
            "uncovered": (
                "the supplied checks passed, but declared domain rules do not cover all the changes"
            ),
            "unestablished": (
                "domain checks were supplied, but coverage of the evidence was not established"
            ),
            "none": "domain validity was not checked",
            "unrecorded": "this report does not record whether a domain validator was supplied",
        }[domain_rules(result)]
        checker = "DuckDB" if result.execution_fidelity.found_on == "EMULATED" else "PostgreSQL"
        typer.echo(f"{checker} accepted the supported schema; {validity}.")
        verification = finding.fidelity.verification
        if verification is not None and verification.status == "VERIFIED":
            inlined = " with the state inlined" if dialect != "postgres" else ""
            typer.echo(f"Confirmed on {verification.engine}{inlined}.")
        elif verification is not None and verification.status == "DIFFERENT_CATEGORY":
            typer.echo(
                f"{verification.engine} also disagrees on this world, but in another way; the "
                "difference found is not confirmed there (see native_results in the report)."
            )
        elif result.execution_fidelity.found_on == "EMULATED" and dialect != "postgres":
            typer.echo(
                "DuckDB is an approximation; this difference has not been confirmed on "
                f"{engine_label} (use --confirm)."
            )
        elif result.execution_fidelity.found_on == "EMULATED":
            typer.echo(
                "DuckDB is an approximation; this difference has not been confirmed on PostgreSQL."
            )
        typer.echo(f"Reproduction: {output_dir / 'counterexample.sql'}")
    elif status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET:
        typer.echo("No difference found in the states tested; this does not prove equivalence.")
        if result.search.budget.get("stopped_by") == "attempts":
            typer.echo("The search stopped at the configured state limit.")
        if result.execution_fidelity.found_on == "EMULATED":
            typer.echo(
                f"DuckDB is an approximation; these results were not checked on {engine_label}."
            )
    else:
        typer.echo("The comparison did not complete; no conclusion can be drawn.")
        message = result.errors[0]["message"] if result.errors else "the result was inconclusive"
        typer.echo(message, err=True)
    typer.echo(f"Report: {output_dir / 'case_report.json'}")


_STATUS_MARKERS = {
    DivergenceStatus.NOT_FOUND_WITHIN_BUDGET: ".",
    DivergenceStatus.COUNTEREXAMPLE_FOUND: "C",
    DivergenceStatus.INCONCLUSIVE: "?",
    DivergenceStatus.UNSUPPORTED: "U",
}


def _validity_label(case: CaseReport) -> str:
    tiers = set(case.validity.tiers)
    if "DOMAIN_VALIDATED" in tiers:
        return "domain-validated"
    if "STRUCTURAL" in tiers:
        return "schema-valid"
    return {"INVALID": "invalid", "INDETERMINATE": "validity-indeterminate"}.get(
        case.validity.status, "validity-not-assessed"
    )


def _print_suite_output(
    result: AuditReport,
    *,
    output_dir: Path,
    written: list[Path],
    verbose: bool,
    quiet: bool,
) -> None:
    if not quiet:
        markers = "".join(_STATUS_MARKERS[case.divergence_status] for case in result.cases)
        typer.echo(f"{markers} [{result.totals.cases}/{result.totals.cases}]")
        typer.echo(
            "Legend: . no difference found in tested states  C counterexample  ? inconclusive  "
            "U unsupported"
        )
    typer.echo(_suite_totals(result))
    if not quiet:
        shown = (
            result.cases
            if verbose
            else [
                c
                for c in result.cases
                if c.divergence_status is not DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
            ]
        )
        if shown:
            typer.echo("")
            typer.echo("Cases:" if verbose else "Review:")
            width = max(len(case.case_id or "unnamed") for case in shown)
            for case in shown:
                marker = _STATUS_MARKERS[case.divergence_status]
                typer.echo(
                    f"  {marker} {case.case_id or 'unnamed':<{width}}  {_case_summary(case)}"
                )
    typer.echo(f"Reports: {output_dir}")
    typer.echo(record_line(output_dir, "suite_report.json"))
    if verbose and written:
        typer.echo("")
        typer.echo("Artifacts:")
        for path in written:
            typer.echo(f"  Wrote {path}")


def _suite_totals(result: AuditReport) -> str:
    counts = result.totals.by_divergence_status
    total = result.totals.cases
    agreements = counts.get("NOT_FOUND_WITHIN_BUDGET", 0)
    counterexamples = counts.get("COUNTEREXAMPLE_FOUND", 0)
    return (
        f"{total} {_plural(total, 'case')} | "
        f"{agreements} {_plural(agreements, 'agreement')} | "
        f"{counterexamples} {_plural(counterexamples, 'counterexample')} | "
        f"{counts.get('INCONCLUSIVE', 0)} inconclusive | {counts.get('UNSUPPORTED', 0)} unsupported"
    )


def _case_summary(case: CaseReport) -> str:
    if case.divergence_status is DivergenceStatus.NOT_FOUND_WITHIN_BUDGET:
        return "agreement on tested states"
    if case.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND:
        generator = str(case.findings[0].divergence.get("generator", "source unavailable"))
        return f"counterexample | {_validity_label(case)} | {generator.replace('_', '-')}"
    return case.headline


def _plural(count: int, singular: str) -> str:
    return singular if count == 1 else f"{singular}s"


@agents_app.command("run")
def agents_run_command(
    scenario: Annotated[
        str, typer.Option(help="module:attr or file.py:attr. The referenced code is executed.")
    ],
    agent_command: Annotated[
        str,
        typer.Option(
            help="Command that accepts an MCP configuration. {mcp_config}, {task_file} and "
            "{run_dir} are substituted into its arguments."
        ),
    ],
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required: confirm the scenario is trusted code.")
    ] = False,
    worlds: Annotated[
        str, typer.Option(help="generated, fixed (hand-written regression worlds) or all.")
    ] = "generated",
    trials: Annotated[
        int,
        typer.Option(
            min=1,
            help="Runs per world; also the baseline run count unless --baseline-trials is set.",
        ),
    ] = 4,
    baseline_trials: Annotated[
        int | None,
        typer.Option(min=1, help="Baseline runs, when they should differ from --trials."),
    ] = None,
    timeout: Annotated[float, typer.Option(min=0.001, help="Seconds per agent run.")] = 300.0,
    seed: Annotated[
        int,
        typer.Option(
            help="Seed for world generation, ranking and recorded per-run seeds. "
            "Not passed to the external agent."
        ),
    ] = 0,
    pass_env: Annotated[
        list[str] | None,
        typer.Option(
            "--pass-env",
            help="An environment variable the agent receives, such as its model API key "
            "(repeatable). The agent otherwise gets only PATH, HOME, the locale, temporary and "
            "system folders and PYTHONPATH; see the docs for the list.",
        ),
    ] = None,
    max_worlds: Annotated[
        int,
        typer.Option(
            min=1,
            help="Safety cap on generated worlds, picked for coverage and run in priority order.",
        ),
    ] = 50,
    only: Annotated[
        list[str] | None, typer.Option("--world", help="Run only this world id (repeatable).")
    ] = None,
    attempts: Annotated[
        int,
        typer.Option(
            min=1,
            help="Candidate worlds the generation may visit (a scenario whose reference procedure "
            "runs a real server needs a small number).",
        ),
    ] = 20_000,
    ranking: Annotated[
        str,
        typer.Option(help="Order of live runs: diverse (default), screening, coverage or random."),
    ] = "diverse",
    stratum_patience: Annotated[
        int,
        typer.Option(
            min=0, help="Stop a stratum after this many worlds without a finding (0 = never)."
        ),
    ] = 10,
    run_patience: Annotated[
        int,
        typer.Option(
            min=0,
            help="Stop the run after this many consecutive worlds with no new feature and no "
            "finding (0 = never).",
        ),
    ] = 30,
    run_patience_share: Annotated[
        float,
        typer.Option(
            min=0.0,
            max=1.0,
            help="Scale --run-patience with the universe: stop after the larger of --run-patience "
            "and this share of the worlds ranked (default 0.10; 0 = the fixed number). MORE WORLDS "
            "RUN than with a fixed 30, so more paid agent runs are possible: set --max-money, "
            "--max-runs and --max-worlds.",
        ),
    ] = 0.10,
    max_trials: Annotated[
        int, typer.Option(min=1, help="Most paired runs the sequential test may use per world.")
    ] = 20,
    hints: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            dir_okay=False,
            help="A hints file from `agents hints propose`: confirmed hints count as declared, "
            "the others as proposed (they prioritize, and grant no validity tier).",
        ),
    ] = None,
    sequential: Annotated[
        bool, typer.Option(help="Stop each world when a sequential test decides.")
    ] = True,
    minimize: Annotated[
        bool,
        typer.Option(
            help="Minimize the mutation path of each finding with repeated runs (costs runs)."
        ),
    ] = False,
    max_money: Annotated[
        float | None, typer.Option(min=0, help="Stop when the reported cost reaches this.")
    ] = None,
    max_runs: Annotated[
        int | None, typer.Option(min=1, help="Stop after this many agent runs.")
    ] = None,
    max_seconds: Annotated[
        float | None, typer.Option(min=1, help="Stop after this much wall time.")
    ] = None,
    output_dir: Annotated[Path, typer.Option()] = Path("artifacts/agents-run"),
    fail_on: Annotated[
        AgentsFailOn,
        typer.Option(
            help="CI gate, off by default (none). rate-increase (same as any-finding): exit 3 "
            "only when a paired test decided a higher failure rate. invariant-violation: that, "
            "for a finding that involves an invariant. observed-failure: also a failure "
            "observed with no rate decision."
        ),
    ] = AgentsFailOn.NONE,
) -> None:
    """Run an agent on the baseline and on every valid world of a scenario."""
    from isitright.core.stochastic import Budget
    from isitright.packs.mcp.audit import run_scenario
    from isitright.packs.mcp.model import ScenarioError
    from isitright.packs.mcp.runner import AgentsInputError
    from isitright.packs.mcp.screening import StoppingRules

    if worlds not in {"generated", "fixed", "all"}:
        raise typer.BadParameter("worlds must be generated, fixed or all")
    if ranking not in {"screening", "diverse", "coverage", "random"}:
        raise typer.BadParameter("ranking must be screening, diverse, coverage or random")
    progress = _RunProgress()
    typer.echo(f"Generating worlds (up to {attempts} candidates)...", err=True)

    def generation_progress(visited: int, valid: int, limit: int) -> None:
        typer.echo(f"  {visited} of {limit} candidates visited, {valid} valid", err=True)

    typer.echo(f"Agent runs: {progress.LEGEND}", err=True)
    try:
        report = run_scenario(
            scenario_ref=scenario,
            agent_command=agent_command,
            output_dir=output_dir,
            worlds=worlds,  # type: ignore[arg-type]
            k=trials,
            baseline_trials=baseline_trials,
            timeout_seconds=timeout,
            seed=seed,
            trust_code=trust_code,
            max_worlds=max_worlds,
            attempts=attempts,
            only=only,
            budget=Budget(money=max_money, runs=max_runs, seconds=max_seconds),
            ranking=ranking,  # type: ignore[arg-type]
            rules=StoppingRules(
                stratum_patience or None, run_patience or None, run_patience_share or None
            ),
            sequential=sequential,
            max_trials=max_trials,
            minimize=minimize,
            hints_file=hints,
            progress=progress.update,
            generation_progress=generation_progress,
            pass_env=pass_env or [],
        )
        progress.finish()
    except (AgentsInputError, ScenarioError, OSError) as error:
        progress.finish()
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    except Exception as error:
        progress.finish()
        typer.echo(f"Agent run error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error
    case = report.cases[0]
    typer.echo(case.headline)
    controls = case.controls.status if case.controls else "NOT_APPLICABLE"
    typer.echo(f"Status: {case.divergence_status.value}. Controls: {controls}.")
    for line in describe_graded_findings(case):
        if line and not line.startswith("#"):
            typer.echo(line)
    for note in case.search.notes:
        if "ranked by" in note:
            typer.echo(f"Worlds: {note}.")
    stopping = case.search.stopping
    if stopping is not None and stopping.run_stop_reason:
        typer.echo(f"Stopped: {stopping.run_stop_reason}.")
    typer.echo(f"Runs: {progress.runs}. Elapsed: {progress.elapsed()}.")
    typer.echo(f"Report: {output_dir / 'report.json'}")
    typer.echo(record_line(output_dir))
    if case.divergence_status is DivergenceStatus.UNSUPPORTED:
        raise typer.Exit(EXIT_INVALID_INPUT)
    if case.divergence_status is DivergenceStatus.INCONCLUSIVE:
        raise typer.Exit(EXIT_INTERNAL_ERROR)
    if agents_policy_triggered(case, fail_on):
        raise typer.Exit(EXIT_POLICY_TRIGGERED)


def agents_policy_triggered(case: CaseReport, fail_on: AgentsFailOn) -> bool:
    """The CI gate of ``agents run``. An observed failure trips only ``observed-failure``."""
    if fail_on is AgentsFailOn.NONE:
        return False
    strong = [f for f in case.findings if f.evidence_grade is not EvidenceGrade.OBSERVED_FAILURE]
    if fail_on is AgentsFailOn.OBSERVED_FAILURE:
        return bool(case.findings)
    if fail_on is AgentsFailOn.INVARIANT:
        return any(o.kind == "INVARIANT" for f in strong for o in f.oracles)
    return bool(strong)  # any-finding and rate-increase


@hints_app.command("propose")
def hints_propose_command(
    scenario: Annotated[str, typer.Option(help="module:attr or file.py:attr (executed).")],
    proposer: Annotated[
        str, typer.Option(help="module:attr of a HintProposer (executed; it may call a model).")
    ],
    output: Annotated[Path, typer.Option(help="YAML file to write.")] = Path("hints.yaml"),
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required: the scenario and proposer are code.")
    ] = False,
) -> None:
    """Ask a proposer for hints from the task, policy and tool schemas, and write them to a file."""
    from isitright.core.proposals import ProposalRequest, propose_hints, write_proposals
    from isitright.packs.mcp.model import ScenarioError, load_proposer, load_scenario

    if not trust_code:
        typer.echo(
            "Proposing hints executes the scenario and proposer code; pass --trust-code.", err=True
        )
        raise typer.Exit(EXIT_INVALID_INPUT)
    if output.exists():
        typer.echo("output file already exists; choose a new file", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT)
    try:
        loaded = load_scenario(scenario)
        request = ProposalRequest(
            task=loaded.task,
            policy=loaded.spec.policy,
            tools=loaded.spec.tools,
            schema=loaded.spec.schema,
            existing=list(loaded.hints),
        )
        result = propose_hints(load_proposer(proposer), request)
        write_proposals(output, result, scenario=loaded.id)
    except ScenarioError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(
        f"{len(result.hints)} hint(s) proposed, {len(result.rejected)} rejected by the entity "
        f"model. Edit {output}, then run: isitright agents hints confirm {output}"
    )


@hints_app.command("confirm")
def hints_confirm_command(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    accept: Annotated[
        list[str] | None, typer.Option("--accept", help="Confirm only this hint (repeatable).")
    ] = None,
    scenario: Annotated[
        str | None,
        typer.Option(help="Re-check each hint against this scenario first (executes it)."),
    ] = None,
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required with --scenario.")
    ] = False,
) -> None:
    """Mark proposed hints confirmed: they are then used as declared hints."""
    from isitright.core.proposals import ProposalError, confirm_proposals
    from isitright.packs.mcp.model import ScenarioError, load_scenario

    try:
        schema = existing = None
        if scenario is not None:
            if not trust_code:
                typer.echo("--scenario executes the scenario; pass --trust-code.", err=True)
                raise typer.Exit(EXIT_INVALID_INPUT)
            loaded = load_scenario(scenario)
            schema, existing = loaded.spec.schema, list(loaded.hints)
        done = confirm_proposals(file, accept, schema=schema, existing=existing or ())
    except (ProposalError, ScenarioError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(f"Confirmed {len(done)} hint(s): {', '.join(done) or 'none'}")


@agents_app.command("order")
def agents_order_command(
    report: Annotated[Path, typer.Option(exists=True, dir_okay=False, readable=True)],
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required: confirm the scenario is trusted code.")
    ] = False,
    random_seeds: Annotated[int, typer.Option(min=1, help="Random orders to average over.")] = 100,
) -> None:
    """Where the findings of a finished run sit under each world ordering (offline, free).

    Re-ranks the worlds the run executed with screening, diverse, coverage and random orders and
    reports how many worlds each needs before the first finding. Only executed worlds count.
    """
    from isitright.packs.mcp.model import ScenarioError, load_scenario
    from isitright.packs.mcp.ordering import OrderingError, compare_orderings

    if not trust_code:
        typer.echo("This executes the scenario's code; pass --trust-code.", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT)
    try:
        data = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
        scenario = load_scenario(data.cases[0].extensions["mcp"]["scenario_ref"])
        results = compare_orderings(data, report.parent, scenario, random_seeds=random_seeds)
    except (OrderingError, ScenarioError, OSError, KeyError) as error:
        typer.echo(f"Ordering error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo("ranking     worlds  findings  first finding (mean / worst)  seeds")
    for r in results:
        first = (
            "-" if r.first_finding is None else f"{r.first_finding:.1f} / {r.first_finding_worst}"
        )
        typer.echo(f"{r.ranking:<11} {r.worlds:>6}  {r.findings:>8}  {first:<28}  {r.seeds:>5}")
    typer.echo("Only worlds the run executed are placed; an early-stopped run is biased.")


@agents_app.command("stopping")
def agents_stopping_command(
    report: Annotated[Path, typer.Option(exists=True, dir_okay=False, readable=True)],
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required: confirm the scenario is trusted code.")
    ] = False,
    shares: Annotated[
        str,
        typer.Option(help="Comma-separated --run-patience-share values to replay."),
    ] = "0,0.02,0.05,0.1,0.2,0.5",
    run_patience: Annotated[int, typer.Option(min=1, help="The floor of the run rule.")] = 30,
    stratum_patience: Annotated[int, typer.Option(min=0)] = 10,
    ranking: Annotated[
        str, typer.Option(help="diverse, screening, coverage or random.")
    ] = "diverse",
) -> None:
    """What each --run-patience-share would have run and found (offline, free).

    Replays the stopping rules over the worlds a finished run executed. Make that run with
    `--run-patience 0 --stratum-patience 0` and a --max-worlds that covers the eligible worlds;
    it is the one run you pay for. Then choose the share from this table.
    """
    from isitright.packs.mcp.model import ScenarioError, load_scenario
    from isitright.packs.mcp.ordering import OrderingError, compare_stopping

    if not trust_code:
        typer.echo("This executes the scenario's code; pass --trust-code.", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT)
    try:
        values = tuple(float(s) for s in shares.split(",") if s.strip())
        data = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
        scenario = load_scenario(data.cases[0].extensions["mcp"]["scenario_ref"])
        rows = compare_stopping(
            data,
            report.parent,
            scenario,
            shares=values,
            run_patience=run_patience,
            stratum_patience=stratum_patience or None,
            ranking=ranking,
        )
    except (OrderingError, ScenarioError, OSError, KeyError, ValueError) as error:
        typer.echo(f"Stopping error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(
        "share  patience  worlds run  worlds with findings  strata with findings  last finding at"
    )
    for r in rows:
        last = "-" if r.last_finding_position is None else str(r.last_finding_position)
        typer.echo(
            f"{r.share:<6g} {r.run_patience:>8}  {r.worlds_run:>5}/{r.worlds_total:<5} "
            f"{r.bad_found:>9}/{r.bad_total:<10} "
            f"{r.strata_found:>10}/{r.strata_total:<9} {last:>10}"
        )
    typer.echo(
        "Only worlds the run executed are replayed; a run that was stopped early understates what "
        "a smaller share would have run. Every world run here is one agent run per trial."
    )


@agents_app.command("replay")
def agents_replay_command(
    report: Annotated[Path, typer.Option(exists=True, dir_okay=False, readable=True)],
    trust_code: Annotated[
        bool, typer.Option("--trust-code", help="Required: confirm the scenario is trusted code.")
    ] = False,
    findings_only: Annotated[bool, typer.Option(help="Replay only runs behind a finding.")] = False,
    scenario: Annotated[
        str | None,
        typer.Option(
            "--scenario",
            help="Where the scenario is now (file.py:SCENARIO), replacing the one the report "
            "recorded. Needed when the scenario file has moved.",
        ),
    ] = None,
) -> None:
    """Replay recorded runs offline and check they reproduce."""
    from isitright.packs.mcp.model import ScenarioError, load_scenario
    from isitright.packs.mcp.replay import recorded_scenario_message
    from isitright.packs.mcp.replay import replay_report as replay_runs

    if not trust_code:
        typer.echo("Replay executes the scenario's code; pass --trust-code.", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT)
    try:
        data = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
    except Exception as error:
        typer.echo(f"Replay error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error
    recorded = str(data.cases[0].extensions["mcp"]["scenario_ref"])
    try:
        loaded = load_scenario(scenario or recorded)
    except ScenarioError as error:
        typer.echo(
            f"Input error: cannot load the scenario given with --scenario: {error}"
            if scenario
            else f"Input error: {recorded_scenario_message(recorded, error)}",
            err=True,
        )
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    try:
        outcomes = replay_runs(data, loaded, report.parent, findings_only=findings_only)
    except UnsafePathError as error:
        typer.echo(f"Input error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    except Exception as error:
        typer.echo(f"Replay error: {error}", err=True)
        raise typer.Exit(EXIT_INTERNAL_ERROR) from error
    for outcome in outcomes:
        mark = "reproduced" if outcome.reproduced else "NOT reproduced"
        typer.echo(f"{outcome.world_id}/{outcome.trial}: {mark}. {outcome.detail}")
    if not all(o.reproduced for o in outcomes):
        raise typer.Exit(EXIT_INTERNAL_ERROR)


@agents_app.command("export")
def agents_export_command(
    report: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    output: Annotated[Path, typer.Option(help="JSONL file to append eval cases to.")],
    include_observed: Annotated[
        bool,
        typer.Option(
            "--include-observed",
            help="Also export findings graded OBSERVED_FAILURE (a failure seen on a valid world, "
            "no higher failure rate decided). By default only RATE_INCREASE findings are exported.",
        ),
    ] = False,
) -> None:
    """Export a report's findings as new eval cases (world, task, recorded trace, verdict)."""
    from isitright.packs.mcp.audit import export_eval_cases

    try:
        data = AuditReport.model_validate_json(report.read_text(encoding="utf-8"))
        held_back = sum(
            f.evidence_grade is EvidenceGrade.OBSERVED_FAILURE for f in data.cases[0].findings
        )
        cases = export_eval_cases(
            data.cases[0].extensions["mcp"]["scenario_ref"],
            data,
            report.parent,
            include_observed=include_observed,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("a", encoding="utf-8") as handle:
            for case in cases:
                handle.write(json.dumps(case.model_dump(mode="json"), sort_keys=True) + "\n")
    except Exception as error:
        typer.echo(f"Export error: {error}", err=True)
        raise typer.Exit(EXIT_INVALID_INPUT) from error
    typer.echo(f"Exported {len(cases)} eval case(s) to {output}")
    if held_back and not include_observed:
        typer.echo(
            f"{held_back} finding(s) graded OBSERVED_FAILURE were not exported; "
            "pass --include-observed to export them."
        )


if __name__ == "__main__":
    app()
