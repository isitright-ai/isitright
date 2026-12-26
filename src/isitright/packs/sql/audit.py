"""The SQL pack's audit: perturb the database, run two programs, compare, minimize.

One orchestration serves SQLite (seeded databases, or DDL only), PostgreSQL (DDL, native) and
DuckDB (PostgreSQL DDL, emulated). The world is an entity state; the core's families perturb it,
the core's search composes mutations to depth two, and the core's minimizer shrinks the result.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from os import PathLike
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Self

import sqlglot
from sqlglot import exp

from isitright.core.constraints import (
    Constraint,
    PythonConstraint,
    Validity,
    ValidityStatus,
)
from isitright.core.entities import ModelError
from isitright.core.evidence import (
    AuditReport,
    CaseReport,
    DivergenceStatus,
    FidelityRecord,
    Finding,
    MutationRecord,
    OracleRecord,
    ReplayRecord,
    SearchRecord,
    ValidityRecord,
    VerificationRecord,
    dependency_versions,
    provenance,
    safe_detail,
    totals_of,
)
from isitright.core.families import AGENT_ONLY_FAMILIES, default_mutators
from isitright.core.hints import Hints
from isitright.core.minimize import changed_atoms, keeping_tier, minimize_world
from isitright.core.mutations import Candidate, World
from isitright.core.search import Evaluation, SearchResult, Verdict, search
from isitright.core.shown import (
    built_from,
    change_phrase,
    searched_path_record,
    surviving_path,
)
from isitright.core.spec import WorldSpec
from isitright.core.stochastic import Budget
from isitright.core.subjects import SubjectKind
from isitright.core.world import State, diff_states, sha256_text
from isitright.packs.sql import hints as _hints  # noqa: F401  (registers the SQL hint kinds)
from isitright.packs.sql.analysis import (
    SqlStatement,
    SqlValidationError,
    harvest_query_guidance,
    validate_read_only_query,
)
from isitright.packs.sql.comparison import (
    ComparisonError,
    CutTies,
    compare_results,
    cut_ties_of,
    difference_kind,
    resolve_ordering,
)
from isitright.packs.sql.dialect_fidelity import catalog_of, translate_for_duckdb
from isitright.packs.sql.dialects import resolve_dialect_and_engine
from isitright.packs.sql.domain_validation import domain_errors
from isitright.packs.sql.engines import get_engine
from isitright.packs.sql.errors import SqlInputError, StateRejected
from isitright.packs.sql.hints import hints_from_guidance, hints_from_question
from isitright.packs.sql.hosts import PostgresHost, SqlHost, SqliteHost
from isitright.packs.sql.inline import RealTableReference, inline_sql
from isitright.packs.sql.mapping import (
    ROW_KEY,
    SqlModel,
    build_model,
    fallback_base_state,
    generate_base_state,
    import_json_schema,
    import_sql_checks,
    json_schema_reads,
    to_database_state,
    to_state,
)
from isitright.packs.sql.models import (
    ORIGINAL_STATE_NOTE,
    SCHEMA_BASE_NOTE,
    SQL_EVIDENCE_VERSION,
    UNCONFIRMED_STATE_NOTE,
    CanonicalValue,
    CanonicalValueKind,
    CheckConfig,
    ColumnComparisonPolicy,
    ComparisonPolicy,
    EffectiveOrdering,
    OrderingPolicy,
    QueryResult,
    SuiteCase,
    comparison_policy,
    portable,
)
from isitright.packs.sql.native import InlineHost, NativeHostError
from isitright.packs.sql.nested import NestedEdit, nested_hints, nested_trees, shrink_nested
from isitright.packs.sql.nested_paths import (
    WHOLE,
    NestedPath,
    constrained_columns,
    describe,
    nested_paths,
)
from isitright.packs.sql.ordering import (
    is_limited,
    literal_offset,
    order_keys,
    query_collates,
    without_cut,
)
from isitright.packs.sql.postgres_ddl import (
    Schema,
    _validate_domain_schema,
    parse_postgres_database_schema,
    parse_query,
)
from isitright.packs.sql.reproducer import (
    postgres_reproducer,
    sqlite_reproducer,
    warehouse_reproducer,
)
from isitright.packs.sql.results import error_result, is_error_result
from isitright.packs.sql.sqlite_sandbox import (
    DatabaseInputError,
    QueryDataError,
    QueryExecutionError,
    QueryResourceLimitError,
    QueryTimeoutError,
    SQLiteSandbox,
    canonicalize_sqlite_value,
)
from isitright.packs.sql.sqlite_schema import introspect_schema
from isitright.packs.sql.sqlite_state import snapshot_sqlite
from isitright.packs.sql.state import DatabaseState
from isitright.packs.sql.templates import FilledTemplate, fill_templates
from isitright.packs.sql.validation import (
    CandidateStateValidator,
    ValidatorStatus,
)
from isitright.packs.sql.volatile import volatile_functions
from isitright.packs.sql.warehouse_ddl import parse_warehouse_schema
from isitright.packs.sql.warehouse_sql import (
    Translation,
    nested_references,
    resolve_tables,
    to_duckdb,
)
from isitright.packs.sql.warehouse_sql import (
    parse_query as parse_warehouse_query,
)
from isitright.packs.sql.warehouse_state import warehouse_base_state

Engine = Literal["sqlite", "postgres", "duckdb"]
Progress = Callable[[str], None]


class InputError(ValueError):
    """A required input cannot be read or changed while it was being analyzed."""


@dataclass
class _Rerun:
    """The outcome of running both queries again on a world that is to be shown."""

    reproduced: bool
    outputs: tuple[QueryResult, QueryResult, str | None] | None
    why: str = "did not reproduce"


def _rerun(
    disagrees: Callable[[State], tuple[bool, QueryResult, QueryResult, str | None]],
    world: World,
    found_kind: str | None,
    policy: ComparisonPolicy,
) -> _Rerun:
    """Run both queries on ``world`` again. A query that times out or errors this time, or a
    comparison that cannot decide, is a rerun that did not reproduce the disagreement: it is
    reported as that, with its cause, and never raised into the audit."""
    try:
        differs, left, right, difference = disagrees(world.state)
    except QueryTimeoutError as error:
        return _Rerun(False, None, f"timed out ({safe_detail(error)})")
    except QueryExecutionError as error:
        return _Rerun(False, None, f"raised a query error ({safe_detail(error)})")
    except ComparisonError as error:
        return _Rerun(False, None, f"could not be compared ({safe_detail(error)})")
    outputs = (left, right, difference)
    if differs and difference_kind(left, right, policy) == found_kind:
        return _Rerun(True, outputs)
    return _Rerun(False, outputs)


class _NotReproduced(Exception):
    """A disagreement that did not reproduce when its world was rerun: no finding is reported."""


class _ReferenceError(Exception):
    """The reference query errors on the world: nothing was established to confirm, no finding."""


class _Abort(Exception):
    """A native engine failed in a way the search cannot continue from."""


@dataclass
class SqlCase:
    """The inputs of one comparison: two programs on the audit's world."""

    reference_sql: str
    candidate_sql: str
    case_id: str | None = None
    question: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    params: dict[str, str] = field(default_factory=dict)
    """Values for ``<NAME>`` and ``{{ NAME }}`` placeholders in this case's queries."""
    gold_trusted: bool | None = None
    """Whether the reference (gold) query is known to be right: True, False, or None (unknown).
    The audit never decides it; it records it and says so beside a finding."""
    gold_trust_basis: str | None = None
    """How ``gold_trusted`` was decided, in words (for example, "reproduces the published result
    file on the real data")."""


class StateView:
    """Read-only, engine-neutral view of one state for trusted validators."""

    def __init__(self, model: SqlModel, state: State, engine: str) -> None:
        self._model, self._state, self._engine = model, state, engine

    @property
    def engine(self) -> str:
        return self._engine

    def table_names(self) -> list[str]:
        return [t.name for t in self._model.db.tables]

    def rows(self, table: str) -> list[dict[str, CanonicalValue]]:
        data = to_database_state(self._model, self._state)
        state_table = next(t for t in data.tables if t.name == table)
        return [
            {c: canonical_value(v) for c, v in zip(state_table.columns, row, strict=True)}
            for row in state_table.rows
        ]


def canonical_value(value: Any) -> CanonicalValue:
    from decimal import Decimal

    if isinstance(value, Decimal):
        return CanonicalValue(kind=CanonicalValueKind.DECIMAL, value=str(value))
    if isinstance(value, bool):
        return CanonicalValue(kind=CanonicalValueKind.BOOLEAN, value=value)
    return canonicalize_sqlite_value(value)


@dataclass
class Prepared:
    engine: Engine
    model: SqlModel
    spec: WorldSpec
    base: State
    """The world mutations start from: the seed, or a generated state when the tables are empty."""
    original: State
    """The data as supplied (empty for a schema-only run); the original-state comparison uses it."""
    seeded: bool
    pg: Schema | None
    source: dict[str, Any]
    domain_schema: dict[str, Any] | None = None
    validator: CandidateStateValidator | None = None


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class _Tally:
    """What happened to each generated world a search visited, counted as it happens.

    A world is *compared* when both queries ran on it and their results were compared. An
    *artifact* is a world where the emulating engine differed and the native engine, run on the
    same world, agreed: a native comparison completed, so it counts as evaluated, but it is kept
    apart because it carries native observations. Every other outcome says nothing about whether
    the queries agree: ``timed_out`` and ``errored`` (a query did not complete), ``ambiguous`` (the
    comparison could not decide) and ``refused`` (an admitted state the host would not execute; the
    search does not count it as executed)."""

    compared: int = 0
    artifacts: int = 0
    timed_out: int = 0
    errored: int = 0
    ambiguous: int = 0
    refused: int = 0

    @property
    def evaluated(self) -> int:
        return self.compared + self.artifacts

    @property
    def undecided(self) -> int:
        """Executed worlds that established nothing."""
        return self.timed_out + self.errored + self.ambiguous

    @property
    def visited(self) -> int:
        return self.evaluated + self.undecided


def _skipped_worlds(tally: _Tally, *, refused: bool = True) -> str:
    """The worlds that established nothing, by kind: they are the skipped ones, and the count
    matches the denominator of the headline. States the engine refused are routine and are named
    apart, after them (and only when asked for, or when nothing else was skipped)."""
    parts = []
    if tally.timed_out:
        parts.append(f"{tally.timed_out} timed out")
    if tally.errored:
        parts.append(f"{tally.errored} raised a query error")
    if tally.ambiguous:
        parts.append(
            f"{tally.ambiguous} comparison was ambiguous"
            if tally.ambiguous == 1
            else f"{tally.ambiguous} comparisons were ambiguous"
        )
    text = f"{tally.undecided} generated state(s) were skipped: {', '.join(parts)}" if parts else ""
    if refused and tally.refused:
        verb = "was" if tally.refused == 1 else "were"
        apart = f"{tally.refused} other admitted state(s) {verb} refused by the engine"
        text = (
            f"{text}; {apart}"
            if text
            else f"{tally.refused} admitted state(s) {verb} refused by the engine"
        )
    return text


def worlds_too_few(tally: _Tally) -> bool:
    """A search in which the worlds that established nothing outnumber the evaluated ones has not
    looked at enough worlds to say anything, and neither has one that admitted worlds and evaluated
    none. One that skipped nothing has nothing to report here. Refused worlds count only when
    nothing was evaluated: a state the host refuses (a duplicate key, say) is routine."""
    if tally.evaluated == 0:
        return tally.undecided + tally.refused > 0
    return tally.undecided > tally.evaluated


def _too_few_worlds(tally: _Tally, messages: list[str]) -> str:
    """The headline of a search in which few or no world could be evaluated: a world that was
    skipped, or whose comparison decided nothing, says nothing about whether the queries agree."""
    lead = (
        "No generated world could be evaluated"
        if tally.evaluated == 0
        else f"Too few generated worlds could be evaluated ({tally.evaluated} of {tally.visited})"
    )
    first = f"; first error: {safe_detail(messages[0])}" if messages else ""
    artifacts = (
        f"; {tally.artifacts} divergence(s) seen only on DuckDB were excluded as emulation "
        "artifacts (the native engine agreed)"
        if tally.artifacts
        else ""
    )
    return (
        f"{lead}: {_skipped_worlds(tally)}{first}{artifacts}. "
        "This is not evidence that the queries agree"
    )


class SqlAudit(AbstractContextManager["SqlAudit"]):
    """A prepared world (schema, seed or generated base) and its host; reusable across cases."""

    def __init__(
        self,
        *,
        engine: str | None = None,
        dialect: str | None = None,
        database: str | PathLike[str] | None = None,
        ddl: str | None = None,
        domain_schema: dict[str, Any] | None = None,
        validator: CandidateStateValidator | None = None,
        verify_native: bool | None = None,
        params: dict[str, str] | None = None,
        confirm: InlineHost | None = None,
        _server: tuple[Any, str] | None = None,
    ) -> None:
        self._params = dict(params or {})
        self._confirm_host = confirm
        self._template: FilledTemplate | None = None
        self._policy = ComparisonPolicy()
        self.dialect, engine_name = resolve_dialect_and_engine(engine, dialect)
        spec = get_engine(engine_name)
        if (database is None) == (ddl is None):
            raise SqlInputError("give exactly one of a database file or DDL")
        if database is not None and not spec.accepts_database_file:
            raise SqlInputError("a database file is only supported for sqlite")
        self.spec = spec
        self.engine: Engine = engine_name  # type: ignore[assignment]
        self._server = _server
        self.host: SqlHost
        self._executed: tuple[str, str] = ("", "")
        self._host_context: AbstractContextManager[Any] | None = None
        self._verify_requested = verify_native
        self._verifier: PostgresHost | None = None
        self._verifier_note = ""
        self._translation_notes_data: dict[str, int] = {}
        self._warehouse_translations: dict[str, Translation] = {}
        self._nested_scope: dict[str, Any] | None = None
        self._native_cache: dict[str, tuple[str, Any, Any, Any]] = {}
        self.emulation_artifacts: list[dict[str, Any]] = []
        self.unreconciled_native: list[dict[str, Any]] = []
        """Native observations of a world no finding could be made on (warehouses)."""
        _validate_domain_schema(domain_schema)
        self.prepared = self._prepare(self.engine, database, ddl, domain_schema, validator)

    # --- preparation ------------------------------------------------------------------------

    def _prepare(
        self,
        engine: Engine,
        database: str | PathLike[str] | None,
        ddl: str | None,
        domain_schema: dict[str, Any] | None,
        validator: CandidateStateValidator | None,
    ) -> Prepared:
        pg: Schema | None = None
        source: dict[str, Any] = {}
        seeded = False
        if engine == "sqlite" and database is not None:
            path = _readable_file(database, "database")
            source = {"database": str(path), "database_sha256": _sha256_file(path)}
            try:
                with SQLiteSandbox(path) as sandbox:
                    assert sandbox.connection is not None and sandbox.schema is not None
                    db = sandbox.schema
                    data = snapshot_sqlite(sandbox.connection, db)
            except DatabaseInputError as error:
                raise InputError(str(error)) from error
            seeded = True
        elif engine == "sqlite":
            assert ddl is not None
            connection = sqlite3.connect(":memory:")
            try:
                connection.executescript(ddl)
                db = introspect_schema(connection)
            except sqlite3.Error as error:
                raise SqlInputError(f"invalid SQLite DDL: {error}") from error
            finally:
                connection.close()
            data = DatabaseState(())
            source = {"ddl": ddl}
        else:
            assert ddl is not None
            db = (
                parse_warehouse_schema(ddl, self.dialect)
                if self.dialect.warehouse
                else parse_postgres_database_schema(ddl)
            )
            pg = Schema(db)
            data = DatabaseState(())
            source = {"ddl": ddl}
        model = build_model(db, self.dialect.name)
        constraints: list[Constraint] = [*model.constraints, *import_sql_checks(model)]
        python_rules: list[PythonConstraint] = []
        if domain_schema is not None:
            constraints.extend(import_json_schema(model, domain_schema))
            python_rules.append(_json_schema_rule(model, domain_schema))
        if validator is not None:
            python_rules.append(_validator_rule(model, validator, engine))
        try:
            spec = WorldSpec(
                id="sql",
                schema=model.schema,
                constraints=constraints,
                python_constraints=python_rules,
                # the row key isitright adds to a table with no key of its own
                coverage_exempt=tuple(f"{t}.{ROW_KEY}" for t in sorted(model.synthetic_keys)),
            )
        except ModelError as error:  # a validator that reads a column the database lacks
            raise SqlInputError(str(error)) from error
        base_data: DatabaseState | None = data
        if self.dialect.warehouse:
            base_data = warehouse_base_state(
                model, constraints, set(), null_arrays=self.dialect.null_arrays
            )
        elif not any(t.rows for t in data.tables):
            base_data = generate_base_state(model, constraints)
            if base_data is None and engine == "sqlite":
                base_data = fallback_base_state(model, constraints)
            if base_data is None:
                base_data = DatabaseState(tuple(_empty_table(model, t.name) for t in db.tables))
        assert base_data is not None
        base = to_state(model, base_data)
        original = to_state(model, data) if seeded else base
        return Prepared(
            engine, model, spec, base, original, seeded, pg, source, domain_schema, validator
        )

    def __enter__(self) -> Self:
        p = self.prepared
        self.host = self.spec.make_host(p.model.db, p.pg, self.dialect, self._server)
        if isinstance(self.host, AbstractContextManager):
            self._host_context = self.host
            self.host.__enter__()
        if self.spec.confirm_with == "postgres" and self.dialect.name == "postgres":
            self._start_verifier()
        elif self.spec.emulated and self._confirm_host is None:
            self._verifier_note = (
                "no native host is configured: confirm warehouse findings with --confirm"
            )
        return self

    def _start_verifier(self) -> None:
        """A PostgreSQL instance to re-execute emulated findings on, when one is available."""
        p = self.prepared
        wanted = self._verify_requested
        if wanted is False:
            self._verifier_note = "native verification was turned off"
            return
        if importlib.util.find_spec("embedded_postgres") is None or (
            importlib.util.find_spec("psycopg") is None
        ):
            self._verifier_note = (
                "native verification is not available: install isitright[postgres]"
            )
            if wanted:
                raise SqlInputError(self._verifier_note)
            return
        assert p.pg is not None
        verifier = PostgresHost(p.pg, self._server)
        try:
            verifier.__enter__()
        except Exception as error:  # a server that will not start leaves the finding unverified
            self._verifier_note = f"native verification is not available: {type(error).__name__}"
            if wanted:
                raise SqlInputError(self._verifier_note) from error
            return
        self._verifier = verifier

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._verifier is not None:
            self._verifier.__exit__(exc_type, exc_value, traceback)
            self._verifier = None
        if self._host_context is not None:
            self._host_context.__exit__(exc_type, exc_value, traceback)
            self._host_context = None

    # --- one comparison ---------------------------------------------------------------------

    def check(
        self,
        case: SqlCase,
        config: CheckConfig | None = None,
        progress: Progress | None = None,
    ) -> CaseReport:
        started = time.monotonic()
        config = config or CheckConfig()
        # nothing a case before this one recorded is this case's: reset all of it before anything
        # can raise or return early (an unfilled placeholder raises while the template is filled)
        self._executed = ("", "")
        self._translation_notes_data = {}
        self._template = None
        self._native_cache = {}
        self.emulation_artifacts = []
        self.unreconciled_native = []
        self._nested_scope = None
        _check_budgets(config)
        filled = fill_templates(
            case.reference_sql, case.candidate_sql, {**self._params, **case.params}
        )
        self._template = filled if filled.params else None
        if self._template is not None:
            case = replace(case, reference_sql=filled.reference, candidate_sql=filled.candidate)
        p = self.prepared
        try:
            statements = (
                self._statement(case.reference_sql),
                self._statement(case.candidate_sql),
            )
        except (SqlValidationError, SqlInputError) as error:
            return self._unsupported(case, str(error), started, config)
        reference_statement, candidate_statement = statements
        if self.dialect.warehouse:
            t_ref = self._warehouse_translations[case.reference_sql]
            t_cand = self._warehouse_translations[case.candidate_sql]
            self._executed = (t_ref.sql, t_cand.sql)
            self._translation_notes_data = {
                k: t_ref.notes.get(k, 0) + t_cand.notes.get(k, 0)
                for k in {*t_ref.notes, *t_cand.notes}
            }
        else:
            self._executed = (
                (
                    reference_statement.expression.sql(dialect="duckdb"),
                    candidate_statement.expression.sql(dialect="duckdb"),
                )
                if self.engine == "duckdb"
                else (case.reference_sql, case.candidate_sql)
            )
        host_texts = (
            self._executed if self.dialect.warehouse else (case.reference_sql, case.candidate_sql)
        )
        policy = comparison_policy(
            config,
            order_keys=order_keys(reference_statement.expression, self.dialect.read),
            order_limited=is_limited(reference_statement.expression),
            order_offset=literal_offset(reference_statement.expression),
            collation_unknown=query_collates(reference_statement.expression)
            or any(
                re.search(r"\bCOLLATE\b", getattr(table, "ddl", "") or "", re.IGNORECASE)
                for table in p.model.db.tables
            ),
        ).model_copy(
            update={
                "effective_ordering": resolve_ordering(
                    config.ordering_policy,
                    reference_has_order_by=reference_statement.top_level_ordered,
                )
            }
        )
        self._policy = policy
        guidance = harvest_query_guidance(reference_statement, candidate_statement)
        hints = hints_from_guidance(p.model, guidance)
        if case.question:
            hints = Hints([*hints, *hints_from_question(p.model, guidance, case.question)])
        base_state = p.base
        mutators = (
            [
                m
                for m in default_mutators(insert_variants=True)
                if m.family not in AGENT_ONLY_FAMILIES
            ]
            if guidance.tables
            else []
        )
        if self.dialect.warehouse:
            nested_refs = nested_references(
                reference_statement.expression, p.model.db
            ) | nested_references(candidate_statement.expression, p.model.db)
            scopes: dict[tuple[str, str], frozenset[NestedPath]] = {}
            if config.nested_scope == "path":
                scopes = nested_paths(
                    [reference_statement.expression, candidate_statement.expression], p.model.db
                )
                nested_refs |= set(scopes)
                # A constraint needs its fields generated whether or not a query reads them, and a
                # validator cannot be read at all: both keep the whole column.
                needed = (
                    set(nested_refs)
                    if p.validator is not None
                    else constrained_columns(p.domain_schema, nested_refs)
                )
                for column in needed:
                    scopes[column] = frozenset({WHOLE})
            if nested_refs:
                self._nested_scope = {
                    "mode": config.nested_scope,
                    "paths": {
                        f"{t}.{c}": describe(scopes.get((t, c), frozenset({WHOLE})))
                        for t, c in sorted(nested_refs)
                    },
                }
            shapes = {(t, c): p.model.schema.collection(t).field(c).shape for t, c in nested_refs}
            hints = Hints(
                [
                    *hints,
                    *nested_hints(
                        nested_refs, {k: v for k, v in shapes.items() if v}, scopes or None
                    ),
                ]
            )
            base_state = to_state(
                p.model,
                warehouse_base_state(
                    p.model,
                    list(p.spec.constraints),
                    nested_refs,
                    null_arrays=self.dialect.null_arrays,
                    paths=scopes or None,
                ),
            )
            trees = {
                (t.name, c.name): c.type_tree
                for t in p.model.db.tables
                for c in t.columns
                if c.type_tree is not None and c.type_tree.nested
            }
            if trees:
                mutators = [*mutators, NestedEdit(trees, self.dialect, scopes or None)]
        hints.validate(p.model.schema)
        referenced = [t for t in (x.name for x in p.model.db.tables) if t in guidance.tables]
        if p.domain_schema is not None:
            required = p.domain_schema.get("required", [])
            if isinstance(required, list):
                known = set(p.model.schema.keys())
                referenced.extend(str(n) for n in required if str(n) in known)
        if p.validator is not None:
            referenced = list(p.model.schema.keys())
        errors: list[dict[str, str]] = []
        ordered = reference_statement.top_level_ordered

        def run(state: State) -> tuple[QueryResult, QueryResult]:
            return self.host.run_pair(
                to_database_state(p.model, state),
                host_texts[0],
                host_texts[1],
                timeout_seconds=config.timeout_seconds,
                max_result_rows=config.max_result_rows,
            )

        unlimited_text = self._unlimited_reference(reference_statement, host_texts[0], policy)

        boundaries: dict[tuple[str, str], CutTies] = {}

        def cutter(
            engine: str,
            state: State,
            reference: QueryResult,
            read_full: Callable[[], QueryResult],
            comparison: ComparisonPolicy | None = None,
        ) -> Callable[[], CutTies] | None:
            """How to learn, only if rows differ, whether the reference's LIMIT cuts a tie group.
            The rows beyond the cut are read on the engine whose results are being compared (its
            NULL order, collation and number semantics decide what ties), once per world and
            engine; if they cannot be read the cut is unknown, never assumed clean."""
            if unlimited_text is None:
                return None

            def cut() -> CutTies:
                key = (engine, state.fingerprint())
                if key not in boundaries:
                    try:
                        full = read_full()
                    except Exception:  # a timeout, a limit or an engine error: not evidence
                        boundaries[key] = CutTies(False, False, unknown=True)
                    else:
                        boundaries[key] = cut_ties_of(comparison or policy, reference, full)
                return boundaries[key]

            return cut

        def sandbox_cut(state: State, reference: QueryResult) -> Callable[[], CutTies] | None:
            assert unlimited_text is None or isinstance(unlimited_text, str)
            return cutter(
                "sandbox",
                state,
                reference,
                lambda: self.host.run_one(
                    to_database_state(p.model, state),
                    unlimited_text or "",
                    timeout_seconds=config.timeout_seconds,
                    max_result_rows=config.max_result_rows,
                ),
            )

        def disagrees(state: State) -> tuple[bool, QueryResult, QueryResult, str | None]:
            left, right = run(state)
            outcome = compare_results(
                left,
                right,
                policy=policy,
                reference_has_order_by=ordered,
                cut_ties=sandbox_cut(state, left),
            )
            return (not outcome.matches, left, right, outcome.difference)

        def native_status(state: State) -> tuple[str, Any, Any, Any]:
            """Re-execute a state on PostgreSQL: ``differ``, ``agree`` or ``unverified``."""
            verifier = self._verifier
            if verifier is None:
                return "unverified", None, None, self._verifier_note or None
            key = state.fingerprint()
            if key not in self._native_cache:
                try:
                    left, right = verifier.run_pair(
                        to_database_state(p.model, state),
                        case.reference_sql,
                        case.candidate_sql,
                        timeout_seconds=config.timeout_seconds,
                        max_result_rows=config.max_result_rows,
                    )
                    outcome = compare_results(
                        left,
                        right,
                        policy=policy,
                        reference_has_order_by=ordered,
                        cut_ties=cutter(
                            "postgres",
                            state,
                            left,
                            lambda: verifier.run_one(
                                to_database_state(p.model, state),
                                unlimited_text or "",
                                timeout_seconds=config.timeout_seconds,
                                max_result_rows=config.max_result_rows,
                            ),
                        ),
                    )
                    verdict = "agree" if outcome.matches else "differ"
                    self._native_cache[key] = (verdict, left, right, outcome.difference)
                except Exception as error:  # best effort: a failure leaves the finding unverified
                    self._native_cache[key] = (
                        "unverified",
                        None,
                        None,
                        f"native re-execution failed: {type(error).__name__}: {error}",
                    )
            return self._native_cache[key]

        def confirm_native(state: State) -> tuple[str, Any, Any, Any]:
            """Run both queries natively with the state inlined: ``differ``, ``agree`` or
            ``unverified``. Called only on the worlds of a finding, never during the search."""
            host = self._confirm_host
            if host is None:
                return "unverified", None, None, self._verifier_note or None
            key = state.fingerprint()
            if key not in self._native_cache:
                data = to_database_state(p.model, state)
                # The user's own engine: its default collation (a BigQuery dataset or table
                # default, a changed database default) is not something isitright can read, and
                # what the emulating engine ties is no evidence about it.
                native_policy = policy.model_copy(update={"collation_unknown": True})
                try:
                    texts = [
                        inline_sql(s.expression, self.dialect, p.model.db, data, source_sql=text)
                        for s, text in (
                            (reference_statement, case.reference_sql),
                            (candidate_statement, case.candidate_sql),
                        )
                    ]
                    left = host.run_inline(
                        texts[0],
                        self.dialect,
                        timeout_seconds=config.timeout_seconds,
                        max_rows=config.max_result_rows,
                    )
                    try:
                        right = host.run_inline(
                            texts[1],
                            self.dialect,
                            timeout_seconds=config.timeout_seconds,
                            max_rows=config.max_result_rows,
                        )
                    except QueryDataError as error:  # the candidate errors natively too
                        right = error_result(str(error))
                    outcome = compare_results(
                        left,
                        right,
                        policy=native_policy,
                        reference_has_order_by=ordered,
                        cut_ties=cutter(
                            host.engine,
                            state,
                            left,
                            lambda: host.run_inline(
                                inline_sql(
                                    without_cut(reference_statement.expression),
                                    self.dialect,
                                    p.model.db,
                                    data,
                                    source_sql=case.reference_sql,
                                ),
                                self.dialect,
                                timeout_seconds=config.timeout_seconds,
                                max_rows=config.max_result_rows,
                            ),
                            native_policy,
                        ),
                    )
                    verdict = "agree" if outcome.matches else "differ"
                    self._native_cache[key] = (verdict, left, right, outcome.difference)
                except RealTableReference as error:
                    self._native_cache[key] = ("unverified", None, None, f"refused: {error}")
                except (
                    NativeHostError,
                    QueryExecutionError,
                    SqlInputError,
                    ComparisonError,
                ) as error:
                    self._native_cache[key] = (
                        "unverified",
                        None,
                        None,
                        f"native run failed: {type(error).__name__}: {error}",
                    )
            return self._native_cache[key]

        def confirmed(state: State) -> tuple[bool, QueryResult, QueryResult, str | None]:
            """DuckDB's disagreement, confirmed on PostgreSQL when a verifier is running."""
            differs, left, right, difference = disagrees(state)
            if not differs or self._verifier is None:
                return differs, left, right, difference
            status = native_status(state)[0]
            if status == "agree":  # an emulation artifact: not a counterexample
                return False, left, right, difference
            return differs, left, right, difference

        base_world = World(base_state)
        original: dict[str, Any] = {"outputs_match": None, "note": "skipped: schema-only run"}
        # What the search starts from: the data as supplied, or, without data, the generated base
        # state as built for these queries (a warehouse's nested columns are filled for them).
        original_validity = p.spec.validate(p.original if p.seeded else base_state)
        original_diff: tuple[QueryResult, QueryResult, str | None] | None = None
        if p.seeded:
            assert isinstance(self.host, SqliteHost)
            outputs = self.host.run_each(
                to_database_state(p.model, p.original),
                [case.reference_sql, case.candidate_sql, case.reference_sql],
                timeout_seconds=config.timeout_seconds,
                max_result_rows=config.max_result_rows,
            )
            outputs, reference_again = outputs[:2], outputs[2]
            failures = [
                (name, item)
                for name, item in zip(
                    ("reference", "candidate", "reference (second run)"),
                    [*outputs, reference_again],
                    strict=True,
                )
                if isinstance(item, QueryExecutionError)
                # a reference that failed already is reported once, not again for its second run
                and not (
                    name.endswith("(second run)") and isinstance(outputs[0], QueryExecutionError)
                )
            ]
            if failures:
                for name, failure in failures:
                    code = (
                        "QUERY_TIMEOUT"
                        if isinstance(failure, QueryTimeoutError)
                        else "QUERY_RESOURCE_LIMIT"
                        if isinstance(failure, QueryResourceLimitError)
                        else "QUERY_ERROR"
                    )
                    errors.append({"code": code, "message": str(failure), "phase": name})
                reference_ok = outputs[0] if isinstance(outputs[0], QueryResult) else None
                candidate_ok = outputs[1] if isinstance(outputs[1], QueryResult) else None
                return self._report(
                    case,
                    policy,
                    started,
                    config,
                    status=DivergenceStatus.INCONCLUSIVE,
                    validity=_validity_record(original_validity),
                    headline="Original-state comparison was inconclusive: a query did not complete",
                    original={
                        "outputs_match": None,
                        "reference_result": reference_ok.model_dump(mode="json")
                        if reference_ok
                        else None,
                        "candidate_result": candidate_ok.model_dump(mode="json")
                        if candidate_ok
                        else None,
                        "note": "At least one query timed out or returned an execution error.",
                    },
                    errors=errors,
                    search_result=None,
                    checked=list(original_validity.checked_rules),
                )
            first, second = outputs
            assert isinstance(first, QueryResult) and isinstance(second, QueryResult)
            left, right = first, second
            try:
                assert isinstance(reference_again, QueryResult)
                if not compare_results(
                    left, reference_again, policy=_stability_policy(policy)
                ).matches:
                    raise ComparisonError(
                        "the reference returned different results on two runs over the same data"
                    )
                outcome = compare_results(
                    left,
                    right,
                    policy=policy,
                    reference_has_order_by=ordered,
                    cut_ties=sandbox_cut(p.original, left),
                )
            except ComparisonError as error:
                errors.append(
                    {"code": "AMBIGUOUS_COMPARISON", "message": str(error), "phase": "comparison"}
                )
                return self._report(
                    case,
                    policy,
                    started,
                    config,
                    status=DivergenceStatus.INCONCLUSIVE,
                    validity=_validity_record(original_validity),
                    headline=f"Original-state comparison was inconclusive: {safe_detail(error)}",
                    original={
                        "outputs_match": None,
                        "reference_result": left.model_dump(mode="json"),
                        "candidate_result": right.model_dump(mode="json"),
                        "note": str(error),
                    },
                    errors=errors,
                    search_result=None,
                    checked=list(original_validity.checked_rules),
                )
            original = {
                "outputs_match": outcome.matches,
                "reference_result": left.model_dump(mode="json"),
                "candidate_result": right.model_dump(mode="json"),
                "note": outcome.difference,
            }
            if not outcome.matches:
                original_diff = (left, right, outcome.difference)
            self._assert_unchanged()

        # An original-data mismatch is a finding on the unmutated world, if it is admissible.
        if original_diff is not None and original_validity.status is ValidityStatus.VALID:
            try:
                finding = self._finding(
                    case,
                    World(p.original),
                    p.original,
                    original_validity,
                    original_diff,
                    referenced=referenced,
                    config=config,
                    disagrees=confirmed,
                    native=confirm_native if self.dialect.warehouse else native_status,
                    generator="original_state",
                    description="No generated mutation; the original database diverged.",
                    base=None,
                )
            except (_NotReproduced, _ReferenceError) as error:
                return self._not_reproduced(
                    case,
                    policy,
                    started,
                    config,
                    original,
                    errors,
                    error,
                    original_validity,
                    ORIGINAL_STATE_NOTE,
                )
            return self._report(
                case,
                policy,
                started,
                config,
                status=DivergenceStatus.COUNTEREXAMPLE_FOUND,
                validity=finding.validity,
                headline="Original-data mismatch: queries return different results",
                original=original,
                errors=errors,
                search_result=None,
                findings=[finding],
                checked=list(original_validity.checked_rules),
            )

        search_errors: list[str] = []
        tally = _Tally()

        def evaluate(candidate: Candidate, validity: Validity) -> Evaluation:
            try:
                differs, left, right, difference = disagrees(candidate.world.state)
            except StateRejected as error:
                search_errors.append(str(error))
                tally.refused += 1
                return Evaluation(
                    Verdict.REJECTED,
                    reason="sqlite_constraint" if self.engine == "sqlite" else "engine_constraint",
                )
            except QueryExecutionError as error:
                search_errors.append(str(error))
                if isinstance(error, QueryTimeoutError):
                    tally.timed_out += 1
                else:
                    tally.errored += 1
                return Evaluation(
                    Verdict.ERROR,
                    reason="query_timeout"
                    if isinstance(error, QueryTimeoutError)
                    else "query_error",
                )
            except ComparisonError as error:
                search_errors.append(str(error))
                tally.ambiguous += 1
                return Evaluation(Verdict.INCONCLUSIVE, reason="comparison_ambiguous")
            except Exception as error:
                if self.engine == "sqlite":
                    raise
                errors.append(
                    {
                        "code": "ENGINE_ERROR",
                        "message": f"{type(error).__name__}: {error}",
                        "phase": "search",
                    }
                )
                if progress is not None:
                    progress("error")
                raise _Abort from error
            if differs:
                status = native_status(candidate.world.state)[0]
                if self._verifier is not None and status == "agree":
                    tally.artifacts += 1
                    self.emulation_artifacts.append(
                        {
                            "mutation_path": [m.description for m in candidate.world.path],
                            "emulated_difference": difference or "query results differ",
                            "note": "differs on DuckDB, agrees on PostgreSQL: an emulation "
                            "artifact, excluded from the counterexamples",
                        }
                    )
                    return Evaluation(Verdict.INCONCLUSIVE, reason="emulation_artifact")
                tally.compared += 1
                return Evaluation(Verdict.DISAGREE, detail=(left, right, difference))
            tally.compared += 1
            return Evaluation(Verdict.AGREE)

        budget = Budget(attempts=config.max_attempts, seconds=config.wall_time_seconds)
        try:
            if not guidance.tables and p.seeded:
                result = SearchResult(seed=config.seed, budget=budget)
                result.notes.append("neither program reads a table, so there is nothing to perturb")
            else:
                result = search(
                    p.spec,
                    base_world,
                    hints,
                    mutators,
                    evaluate,
                    budget=budget,
                    seed=config.seed,
                    depth=2,
                    progress=progress,
                    include_base=not p.seeded,
                )
        except _Abort:
            # no search result: the record is of the state the search started from (only the
            # schema-only engines abort, so that is the generated base state)
            aborted = _validity_record(original_validity)
            aborted.notes.append(SCHEMA_BASE_NOTE)
            return self._report(
                case,
                policy,
                started,
                config,
                status=DivergenceStatus.INCONCLUSIVE,
                validity=aborted,
                checked=list(original_validity.checked_rules),
                headline=f"Inconclusive: {safe_detail(errors[-1]['message'])}",
                original=original,
                errors=errors,
                search_result=None,
            )
        result.errors.extend(search_errors[:10])
        if not p.seeded and original_validity.status is not ValidityStatus.VALID:
            # Mutations start from a generated state the rules reject; count it, say so.
            result.reject("domain_constraint")
            result.notes.append(
                "the generated base state violates the domain rules; candidates are checked alone"
            )
        if p.seeded:
            self._assert_unchanged()
        if result.findings:
            found = result.findings[0]
            left, right, difference = found.evaluation.detail
            try:
                finding = self._finding(
                    case,
                    found.candidate.world,
                    found.candidate.world.state,
                    found.validity,
                    (left, right, difference),
                    referenced=referenced,
                    config=config,
                    disagrees=confirmed,
                    native=confirm_native if self.dialect.warehouse else native_status,
                    generator=found.candidate.world.path[-1].family
                    if len(found.candidate.world.path) == 1
                    else "+".join(m.family for m in found.candidate.world.path),
                    description="; ".join(m.description for m in found.candidate.world.path),
                    base=base_state,
                )
            except (_NotReproduced, _ReferenceError) as error:
                return self._not_reproduced(
                    case,
                    policy,
                    started,
                    config,
                    original,
                    errors,
                    error,
                    found.validity,
                    UNCONFIRMED_STATE_NOTE,
                    result,
                )
            verification = finding.fidelity.verification
            if (
                self.dialect.warehouse
                and verification is not None
                and verification.status == "EMULATION_ARTIFACT"
            ):
                self.emulation_artifacts.append(
                    {
                        "mutation_path": [m.description for m in found.candidate.world.path],
                        "emulated_difference": finding.divergence.get("difference"),
                        "note": "differs on DuckDB, agrees natively with the state inlined: an "
                        "emulation artifact, not a counterexample",
                        "native_confirmation": finding.divergence.get("native_confirmation"),
                        "candidate_state": finding.divergence.get("candidate_state"),
                        "reproducer_sql": finding.divergence.get("reproducer_sql"),
                    }
                )
                return self._report(
                    case,
                    policy,
                    started,
                    config,
                    status=DivergenceStatus.INCONCLUSIVE,
                    validity=finding.validity,
                    headline="The divergence seen on DuckDB did not reproduce natively: an "
                    "emulation artifact",
                    original=original,
                    errors=errors,
                    search_result=result,
                    checked=list(found.validity.checked_rules),
                )
            phrase = change_phrase(
                finding.mutation_path,
                finding.minimization.get("searched_path") or [],
                finding.world_diff,
            )
            return self._report(
                case,
                policy,
                started,
                config,
                status=DivergenceStatus.COUNTEREXAMPLE_FOUND,
                validity=finding.validity,
                headline=(
                    f"Generated counterexample (candidate errors): the candidate errors "
                    f"{phrase} where the reference returns a result"
                    if is_error_result(right)
                    else f"Generated counterexample: queries diverge {phrase}"
                ),
                original=original,
                errors=errors,
                search_result=result,
                findings=[finding],
                checked=list(found.validity.checked_rules),
            )
        admitted = result.valid
        evaluated = tally.evaluated
        too_few = worlds_too_few(tally)
        if original_diff is not None:
            status = DivergenceStatus.INCONCLUSIVE
            headline = (
                "Original database diverges but is not admissible under configured validation; "
                "no admissible generated counterexample was found"
            )
        elif not admitted and guidance.tables:
            status = DivergenceStatus.INCONCLUSIVE
            headline = "No generated state satisfied the schema and domain constraints"
            if not errors:
                errors.append(
                    {
                        "code": "NO_ADMISSIBLE_STATE",
                        "message": "No generated state satisfied the schema and domain rules.",
                        "phase": "search",
                    }
                )
        elif not admitted and not guidance.tables:
            # Nothing reads a table, so the original comparison is the only one there can be. It
            # makes a clean result only when the original data is admissible and the queries agree.
            if (
                p.seeded
                and original_validity.status is ValidityStatus.VALID
                and original.get("outputs_match")
            ):
                status = DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
                headline = (
                    "The queries agree on the original database. Neither query reads a table, so "
                    "no database mutations were applicable."
                )
            else:
                status = DivergenceStatus.INCONCLUSIVE
                if p.seeded:
                    what = (
                        "could not be validated"
                        if original_validity.status is ValidityStatus.INDETERMINATE
                        else "was rejected by validation"
                    )
                    headline = (
                        f"The original database {what}. Neither query reads a table, so no "
                        "alternative database state was evaluated."
                    )
                else:
                    headline = (
                        "No state was admitted for comparison. Neither query reads a table, and "
                        "no original database was supplied."
                    )
                errors.append(
                    {"code": "NO_ADMISSIBLE_STATE", "message": headline, "phase": "search"}
                )
        elif too_few:
            status = DivergenceStatus.INCONCLUSIVE
            headline = _too_few_worlds(tally, search_errors)
            errors.append(
                {
                    "code": "NO_EVALUATED_WORLD"
                    if tally.evaluated == 0
                    else "FEW_EVALUATED_WORLDS",
                    "message": headline,
                    "phase": "search",
                }
            )
        else:
            status = DivergenceStatus.NOT_FOUND_WITHIN_BUDGET
            headline = (
                f"No disagreement found in {evaluated} admitted generated states "
                "within the budget; this is not evidence of equivalence"
            )
            artifacts_note = (
                f"; {len(self.emulation_artifacts)} divergence(s) seen only on DuckDB were "
                "excluded as emulation artifacts"
                if self.emulation_artifacts
                else ""
            )
            headline += artifacts_note
            if result.accounting()["budget"].get("stopped_by") == "seconds":
                headline = (
                    f"No disagreement found in {evaluated} admitted generated states; "
                    "the search was stopped by the time cap; this is not evidence of equivalence"
                    f"{artifacts_note}"
                )
            if p.seeded and original.get("outputs_match"):
                headline = (
                    f"Queries agree on the original database and {evaluated} admitted generated "
                    "states within the budget; this is not evidence of equivalence"
                )
            if tally.timed_out or tally.errored or tally.ambiguous:
                headline += f"; {_skipped_worlds(tally, refused=False)}"
        # One source for the record and the checked rules: the strongest admitted world, else what
        # validating the state the search started from found, pass or not.
        strongest = result.strongest
        source = strongest if strongest is not None and admitted else original_validity
        validity = _validity_record(source)
        if source is original_validity and not p.seeded:
            validity.notes.append(SCHEMA_BASE_NOTE)
        return self._report(
            case,
            policy,
            started,
            config,
            status=status,
            validity=validity,
            headline=headline,
            original=original,
            errors=errors,
            search_result=result,
            checked=list(source.checked_rules),
        )

    # --- helpers ------------------------------------------------------------------------------

    def _statement(self, sql: str) -> SqlStatement:
        # Looked for before the dialect's own parser, which would refuse some of these functions
        # (a random number) as unsupported syntax without saying which function it was.
        try:
            tree = sqlglot.parse_one(sql, read=self.dialect.read)
        except sqlglot.errors.SqlglotError:
            tree = None
        volatile = volatile_functions(tree, self.dialect.read) if tree is not None else []
        if volatile:
            raise SqlValidationError(
                "the query calls a function whose result can differ between runs "
                f"({', '.join(volatile)}), so it cannot be compared"
            )
        return self._parsed_statement(sql)

    def _unlimited_reference(
        self, statement: SqlStatement, host_text: str, policy: ComparisonPolicy
    ) -> str | None:
        """The reference without its LIMIT and OFFSET, as the host runs it, or None when it has
        neither: used to see whether the cut falls inside a tie group (or, with no ORDER BY,
        leaves rows out)."""
        if not policy.order_limited:
            return None
        if self.dialect.warehouse:
            tree = sqlglot.parse_one(host_text, read="duckdb")
            assert isinstance(tree, exp.Query)
            return without_cut(tree).sql(dialect="duckdb")
        return without_cut(statement.expression).sql(dialect=self.dialect.read)

    def _parsed_statement(self, sql: str) -> SqlStatement:
        if self.engine == "sqlite":
            return validate_read_only_query(sql)
        assert self.prepared.pg is not None
        if self.dialect.warehouse:
            db = self.prepared.model.db
            resolved = resolve_tables(parse_warehouse_query(sql, self.dialect), db)
            self._warehouse_translations[sql] = to_duckdb(resolved, self.dialect, db)
            return SqlStatement(
                expression=resolved, top_level_ordered=resolved.args.get("order") is not None
            )
        tree = parse_query(sql, self.prepared.pg, allow_qualified=True)
        return SqlStatement(expression=tree, top_level_ordered=tree.args.get("order") is not None)

    def _ddl_statements(self) -> list[str]:
        p = self.prepared
        if self.engine != "sqlite":
            return [str(p.source["ddl"])]
        tables = p.model.db.tables
        return [t.ddl for t in tables] + [i for t in tables for i in t.index_ddls]

    def _assert_unchanged(self) -> None:
        source = self.prepared.source
        if (
            "database" in source
            and _sha256_file(Path(source["database"])) != source["database_sha256"]
        ):
            raise InputError("database changed while it was being analyzed")

    def _fidelity(self, verification: VerificationRecord | None = None) -> FidelityRecord:
        return FidelityRecord(
            found_on=self.host.fidelity.value,
            verified_on=("NATIVE_INLINE" if self.dialect.warehouse else "NATIVE_ISOLATED")
            if verification is not None and verification.status == "VERIFIED"
            else None,
            engine=f"{self.host.engine} {self.host.version}"
            if self.host.version
            else self.host.engine,
            verification=verification,
        )

    def _translation_notes(self, case: SqlCase) -> dict[str, Any]:
        """For the emulating engine: integer divisions made to truncate, and ones left uncertain."""
        if self.engine != "duckdb":
            return {}
        if self.dialect.warehouse:
            out: dict[str, Any] = {"rewrites": dict(self._translation_notes_data)}
            if self._nested_scope is not None:
                out["nested_scope"] = self._nested_scope
            return out
        catalog = catalog_of(self.prepared.model.db)
        translated = uncertain = 0
        for sql in (case.reference_sql, case.candidate_sql):
            try:
                result = translate_for_duckdb(sql, catalog)
            except Exception:  # the host reports unsupported SQL; nothing to count here
                continue
            translated += result.integer_divisions_translated
            uncertain += result.divisions_uncertain
        return {
            "integer_division": {"translated": translated, "uncertain": uncertain},
        }

    def _native_results(self, native: tuple[str, Any, Any, Any]) -> dict[str, Any]:
        """The outputs the native engine gave, kept beside the emulated ones the report replays."""
        status, left, right, _ = native
        if status != "differ" or left is None or right is None:
            return {}
        return {
            "native_results": {
                "reference_result": left.model_dump(mode="json"),
                "candidate_result": right.model_dump(mode="json"),
            }
        }

    def _case_verification(self, findings: list[Finding]) -> VerificationRecord | None:
        if self.engine != "duckdb":
            return None
        if findings and findings[0].fidelity.verification is not None:
            return findings[0].fidelity.verification
        if self.emulation_artifacts:
            engine, where = self._native_host_names()
            return VerificationRecord(
                status="EMULATION_ARTIFACT",
                engine=engine,
                note=f"{len(self.emulation_artifacts)} divergence(s) seen on DuckDB did not "
                f"reproduce on {where} and were excluded",
            )
        return None

    def _native_host_names(self) -> tuple[str | None, str]:
        """The engine label and the readable name of the host that re-executed natively: the
        confirmation host for a warehouse dialect (BigQuery, Trino, a supplied connection), the
        disposable PostgreSQL instance otherwise."""
        if self.dialect.warehouse:
            host = self._confirm_host
            if host is None:
                return None, "no native host"
            readable = {
                "bigquery": "BigQuery",
                "trino": "Trino",
                "connection": "the supplied connection",
            }.get(host.engine, host.engine)
            return host.engine, readable
        verifier = self._verifier
        if verifier is not None and verifier.version:
            return f"postgres {verifier.version}", "PostgreSQL"
        return "postgres", "PostgreSQL"

    def _native_label(self, findings: list[Finding]) -> str:
        if self.engine != "duckdb":
            return "NATIVE_EXECUTION"
        verification = self._case_verification(findings)
        if verification is not None and verification.status == "VERIFIED":
            return "NATIVE_VERIFIED"
        if verification is not None and verification.status == "EMULATION_ARTIFACT":
            return "ARTIFACTS_EXCLUDED"
        return "NATIVE_UNVERIFIED"

    def _verification(
        self,
        native: tuple[str, Any, Any, Any],
        *,
        found_kind: str | None,
        minimized_agrees: bool = False,
    ) -> VerificationRecord | None:
        """What native re-execution said about the world a finding shows. ``minimized_agrees``: the
        world shown is the one found before minimizing, as the minimized one agrees natively.
        ``found_kind``: the kind of disagreement found on the emulating engine. The native engine
        confirms the finding only when its disagreement is of that kind; a disagreement of another
        kind on the same world is kept as an observation and not counted as confirmation."""
        if self.engine != "duckdb":
            return None
        status, native_left, native_right, note = native
        native_kind = (
            difference_kind(native_left, native_right, self._policy)
            if status == "differ" and native_left is not None and native_right is not None
            else None
        )
        if status == "differ" and native_kind != found_kind:
            where = (
                self._confirm_host.engine
                if self.dialect.warehouse and self._confirm_host is not None
                else "postgres"
            )
            return VerificationRecord(
                status="DIFFERENT_CATEGORY",
                engine=where,
                found_category=found_kind,
                native_category=native_kind,
                note=(
                    f"re-executed on {where}: the results differ there, but in another way. "
                    f"Found on the emulating engine: {_kind_words(found_kind)}. "
                    f"Seen natively: {_kind_words(native_kind)}. The disagreement found is not "
                    "confirmed natively; both observations are kept (see native_results)"
                ),
            )
        if self.dialect.warehouse:
            host = self._confirm_host
            label = host.engine if host is not None else None
            if status == "differ" and minimized_agrees:
                return VerificationRecord(
                    status="VERIFIED",
                    engine=label,
                    found_category=found_kind,
                    native_category=native_kind,
                    note=(
                        f"re-executed on {label} with the state inlined; the results differ on "
                        "the world shown, which is the larger world found before minimizing. The "
                        "minimized world agrees there: it is attached as emulated and unverified "
                        "(see minimized_world and native_confirmation)"
                    ),
                )
            if status == "differ":
                return VerificationRecord(
                    status="VERIFIED",
                    engine=label,
                    found_category=found_kind,
                    native_category=native_kind,
                    note=f"re-executed on {label} with the state inlined; the results differ there"
                    f" in the same way as the difference found ({_kind_words(found_kind)})",
                )
            if status == "agree":
                return VerificationRecord(
                    status="EMULATION_ARTIFACT",
                    engine=label,
                    note=f"the divergence seen on DuckDB did not reproduce on {label}",
                )
            return VerificationRecord(
                status="NOT_VERIFIED",
                engine=None,
                note=str(note or self._verifier_note or "no native host is configured"),
            )
        verifier = self._verifier
        engine = (
            f"postgres {verifier.version}"
            if verifier is not None and verifier.version
            else ("postgres")
        )
        if status == "differ":
            return VerificationRecord(
                status="VERIFIED",
                engine=engine,
                found_category=found_kind,
                native_category=native_kind,
                note="re-executed on a disposable PostgreSQL instance; the results differ there "
                f"in the same way as the difference found ({_kind_words(found_kind)})",
            )
        return VerificationRecord(
            status="NOT_VERIFIED",
            engine=None,
            note=str(note or self._verifier_note or "the finding was not re-executed natively"),
        )

    def _world_artifacts(
        self, case: SqlCase, state: State, referenced: list[str]
    ) -> tuple[dict[str, list[dict[str, Any]]], str]:
        """The rows of one world (the tables the queries read), as JSON, and the script that
        rebuilds it on the engine the audit ran on."""
        p = self.prepared
        data = to_database_state(p.model, state)
        retained = _retained_tables(p.model, referenced, data)
        data = DatabaseState(tuple(t for t in data.tables if t.name in retained))
        if self.engine == "sqlite":
            reproducer = sqlite_reproducer(p.model.db, data)
        elif self.dialect.warehouse:
            reproducer = warehouse_reproducer(p.model.db, data, *self._executed)
        else:
            assert p.pg is not None
            reproducer = postgres_reproducer(
                p.pg, data, case.reference_sql, case.candidate_sql, engine=self.engine
            )
        rows = {
            t.name: [
                _portable_fields(dict(zip(t.columns, row, strict=True)))
                for row in _json_rows(p.model, state, t.name)
            ]
            for t in data.tables
        }
        return rows, reproducer

    def _finding(
        self,
        case: SqlCase,
        world: World,
        state: State,
        validity: Validity,
        outputs: tuple[QueryResult, QueryResult, str | None],
        *,
        referenced: list[str],
        config: CheckConfig,
        disagrees: Callable[[State], tuple[bool, QueryResult, QueryResult, str | None]],
        native: Callable[[State], tuple[str, Any, Any, Any]],
        generator: str,
        description: str,
        base: State | None,
    ) -> Finding:
        """One finding, about one world: the minimized world when it reproduces the disagreement
        that was found (same kind) and, for a warehouse, differs natively; else the world found.
        Everything in the finding is built from that world."""
        p = self.prepared
        found_kind = difference_kind(outputs[0], outputs[1], self._policy)
        if found_kind is None:  # the reference errors: nothing trustworthy to compare against
            raise _ReferenceError(
                "the reference query errors on the world the disagreement was found on, so the "
                "two queries cannot be compared there"
            )

        def reproduces(candidate: World) -> bool:
            try:
                differs, left, right, _ = disagrees(candidate.state)
            except Exception:
                return False
            return differs and difference_kind(left, right, self._policy) == found_kind

        minimized = minimize_world(
            p.spec,
            world,
            base,
            reproduces,
            referenced=referenced or None,
            max_attempts=config.minimization_max_attempts,
        )
        final_world, nested_before, nested_after = minimized.world, 0, 0
        trees = nested_trees(p.model.db) if self.dialect.warehouse else {}
        if trees:
            final_world, nested_before, nested_after = shrink_nested(
                p.spec,
                minimized.world,
                trees,
                # shrinking a nested value must not cost the tier either
                keeping_tier(p.spec, world, base, reproduces),
            )
        shown = final_world
        why_unminimized: str | None = None
        rerun = _rerun(disagrees, shown, found_kind, self._policy)
        if not rerun.reproduced:
            why_unminimized = f"the minimized world {rerun.why} when rerun"
            shown = world
            rerun = _rerun(disagrees, shown, found_kind, self._policy)
            if not rerun.reproduced:
                raise _NotReproduced(
                    f"the disagreement {rerun.why} when the world it was found on was rerun"
                )
        assert rerun.outputs is not None
        left, right, difference = rerun.outputs
        native_shown = native(shown.state)
        confirmation: list[dict[str, Any]] = []
        attached: tuple[World, tuple[str, Any, Any, Any]] | None = None
        if self.dialect.warehouse:
            confirmation.append(
                {
                    "world": "minimized" if shown is not world else "unminimized",
                    "result": native_shown[0],
                    "note": native_shown[3],
                }
            )
            if native_shown[0] == "agree" and shown.state.fingerprint() != state.fingerprint():
                second = native(state)  # the world found before minimizing
                confirmation.append(
                    {"world": "unminimized divergent", "result": second[0], "note": second[3]}
                )
                if second[0] == "differ":
                    # The minimized world agrees natively: it is not the world the native engine
                    # confirmed. Show the world it did confirm, and attach the minimized one as
                    # emulated and unverified.
                    attached = (shown, native_shown)
                    shown, native_shown = world, second
                    why_unminimized = "the minimized world agrees on the native engine"
                    rerun = _rerun(disagrees, shown, found_kind, self._policy)
                    if not rerun.reproduced:
                        # Nothing can be published under the disagreement found: keep what the
                        # native engine showed with the case, apart from any finding.
                        rows, script = self._world_artifacts(case, shown.state, referenced)
                        self.unreconciled_native.append(
                            {
                                "mutation_path": [m.description for m in world.path],
                                "native_confirmation": confirmation,
                                **self._native_results(native_shown),
                                "candidate_state": rows,
                                "reproducer_sql": script,
                            }
                        )
                        raise _NotReproduced(
                            "the native engine differed on the world found before minimizing, "
                            f"but the disagreement found {rerun.why} on that world when it "
                            "was rerun; the native observations are kept with the case"
                        )
                    assert rerun.outputs is not None
                    left, right, difference = rerun.outputs
        fingerprint = shown.fingerprint()
        rows, reproducer = self._world_artifacts(case, shown.state, referenced)
        kept = surviving_path(world.path, shown, base)
        # a finding on the original data is minimized from that data: what was removed counts
        shown_validity = p.spec.validate_shown(
            base if base is not None else p.original, shown.state, kept
        )
        validity_record = _validity_record(shown_validity)
        if self.dialect.warehouse:
            validity_record.notes.extend(self._duplicate_notes(shown, reproduces))
        path = [
            MutationRecord(
                family=m.family,
                target=m.target,
                description=m.description,
                hints=m.hints,
                atoms=[portable(list(a)) for a in m.atoms],
            )
            for m in kept
        ]
        # on the original data the difference is what minimization took out of it
        world_diff = _portable_diff(
            diff_states(base if base is not None else p.original, shown.state)
        )
        minimized_world: dict[str, Any] = {}
        if attached is not None:
            attached_rows, attached_script = self._world_artifacts(
                case, attached[0].state, referenced
            )
            minimized_world = {
                "minimized_world": {
                    "fidelity": "EMULATED",
                    "verified": False,
                    "native_result": attached[1][0],
                    "note": "the world minimization produced: it differs on the emulating engine "
                    "and agrees on the native engine, so it is not the world shown and no native "
                    "run confirmed it",
                    "candidate_state": attached_rows,
                    "reproducer_sql": attached_script,
                }
            }
        is_minimized = shown is final_world
        return Finding(
            finding_id=f"{case.case_id or 'case'}:1",
            world_id=generator or "baseline",
            validity=validity_record,
            oracles=[_oracle_record(NOT_MET)],
            world_diff=world_diff,
            mutation_path=path,
            divergence={
                "reference_result": left.model_dump(mode="json"),
                "candidate_result": right.model_dump(mode="json"),
                "difference": difference or outputs[2] or "query results differ",
                **({"kind": "candidate_errors"} if is_error_result(right) else {}),
                "candidate_state": rows,
                "reproducer_sql": reproducer,
                "original_injected_change": description,
                "generator": generator,
                "reproduces": True,  # both reruns above ended in a reproduced disagreement
                **self._native_results(native_shown),
                **({"native_confirmation": confirmation} if confirmation else {}),
                **minimized_world,
            },
            fidelity=self._fidelity(
                self._verification(
                    native_shown, found_kind=found_kind, minimized_agrees=attached is not None
                )
            ),
            replay=ReplayRecord(artifact="counterexample.sql"),
            minimization={
                "complete": minimized.complete,
                "attempts": minimized.attempts,
                "rows_before": minimized.atoms_before,
                "rows_after": minimized.atoms_after if is_minimized else minimized.atoms_before,
                "changed_atoms": minimized.changed_atoms
                if is_minimized
                else changed_atoms(shown.state, base),
                "shown": "minimized" if is_minimized else "unminimized",
                **({"reason": why_unminimized} if why_unminimized else {}),
                **({"kept_domain_tier": True} if minimized.kept_domain_tier else {}),
                **searched_path_record(world.path, kept),
                **(
                    {"nested_elements_before": nested_before, "nested_elements_after": nested_after}
                    if trees
                    else {}
                ),
            },
            world_fingerprint=fingerprint,
            built_from=built_from(fingerprint, "validity", "world_diff", "divergence", "replay"),
            headline=(
                "Candidate errors where the reference returns a result"
                if is_error_result(right)
                else "Original-data mismatch: queries return different results"
                if generator == "original_state"
                else f"Queries diverge {change_phrase(kept, world.path, world_diff)}"
            ),
        )

    def _duplicate_notes(self, world: World, reproduces: Callable[[World], bool]) -> list[str]:
        """Say so when the divergence needs equal values in a column with no declared key or unique
        rule. Warehouse tables rarely declare keys, so the search can build duplicates the domain
        forbids; such a finding may be a validity gap rather than a query defect. The test is
        direct: make the repeated values distinct and see whether the divergence survives."""
        from collections import Counter
        from dataclasses import replace

        from isitright.core.constraints import Unique
        from isitright.core.mutations import SetField, apply_edits

        p = self.prepared
        covered = {
            (c.collection, c.fields[0])
            for c in p.spec.constraints
            if isinstance(c, Unique) and len(c.fields) == 1
        }
        notes: list[str] = []
        for collection in p.model.schema.collections:
            entities = world.state.entities(collection.name)
            for field_spec in collection.fields:
                name = field_spec.name
                if (
                    name in (collection.key, ROW_KEY)
                    or field_spec.type == "json"
                    or (collection.name, name) in covered
                ):
                    continue
                values = [e.get(name) for e in entities if e.get(name) is not None]
                if not any(n > 1 for n in Counter(repr(v) for v in values).values()):
                    continue
                taken = {repr(v) for v in values}
                seen: set[str] = set()
                edits = []
                for entity in entities:
                    value = entity.get(name)
                    if value is None:
                        continue
                    if repr(value) in seen:
                        fresh = _distinct_value(value, taken)
                        taken.add(repr(fresh))
                        edits.append(
                            SetField(
                                collection=collection.name,
                                key=entity[collection.key],
                                path=[name],
                                value=fresh,
                            )
                        )
                    seen.add(repr(value))
                state = apply_edits(world.state, edits)
                if p.spec.validate(state).status is not ValidityStatus.VALID:
                    continue
                if not reproduces(replace(world, state=state)):
                    notes.append(
                        f"the divergence needs equal values in {collection.name}.{name}, which has "
                        "no declared key or unique rule: this may be a validity gap rather than "
                        "a query defect"
                    )
        return notes

    def _not_reproduced(
        self,
        case: SqlCase,
        policy: ComparisonPolicy,
        started: float,
        config: CheckConfig,
        original: dict[str, Any],
        errors: list[dict[str, str]],
        error: _NotReproduced | _ReferenceError,
        source: Validity,
        note: str,
        search_result: SearchResult | None = None,
    ) -> CaseReport:
        """A disagreement that did not reproduce when its world was rerun, or one with a reference
        that errors, is no finding. The two are told apart: ``NOT_REPRODUCED`` says a disagreement
        that was established failed its confirmation; ``REFERENCE_ERROR`` says there was nothing
        trustworthy to confirm."""
        code = "REFERENCE_ERROR" if isinstance(error, _ReferenceError) else "NOT_REPRODUCED"
        errors.append({"code": code, "message": str(error), "phase": "confirmation"})
        validity = _validity_record(source)  # of the state the difference was seen on
        validity.notes.append(note)
        return self._report(
            case,
            policy,
            started,
            config,
            status=DivergenceStatus.INCONCLUSIVE,
            validity=validity,
            checked=list(source.checked_rules),
            headline=f"Inconclusive: {safe_detail(error)}",
            original=original,
            errors=errors,
            search_result=search_result,
        )

    def _unsupported(
        self, case: SqlCase, message: str, started: float, config: CheckConfig
    ) -> CaseReport:
        return self._report(
            case,
            ComparisonPolicy(),
            started,
            config,
            status=DivergenceStatus.UNSUPPORTED,
            validity=ValidityRecord(status="NOT_ASSESSED"),
            headline=f"Unsupported SQL: {safe_detail(message)}",
            original={"outputs_match": None, "note": "Queries were not executed."},
            errors=[{"code": "UNSUPPORTED_SQL", "message": message, "phase": "input"}],
            search_result=None,
            executed=False,
        )

    def _report(
        self,
        case: SqlCase,
        policy: ComparisonPolicy,
        started: float,
        config: CheckConfig,
        *,
        status: DivergenceStatus,
        validity: ValidityRecord,
        headline: str,
        original: dict[str, Any],
        errors: list[dict[str, str]],
        search_result: SearchResult | None,
        findings: list[Finding] | None = None,
        checked: list[str] | None = None,
        executed: bool = True,
    ) -> CaseReport:
        p = self.prepared
        if findings and case.gold_trusted is False:
            headline += " (the reference query is marked untrusted: the defect may be in it)"
        account = search_result.accounting() if search_result is not None else None
        search_record = (
            SearchRecord(**account)
            if account is not None
            else SearchRecord(seed=config.seed, attempts=0, valid_candidates=0, executed=0)
        )
        inputs: dict[str, Any] = {
            **{k: v for k, v in p.source.items() if k != "ddl"},
            "reference_sql": case.reference_sql,
            "candidate_sql": case.candidate_sql,
            "reference_sql_sha256": sha256_text(case.reference_sql),
            "candidate_sql_sha256": sha256_text(case.candidate_sql),
            "question": case.question,
        }
        if case.gold_trusted is not None:
            inputs["gold_trusted"] = {"value": case.gold_trusted, "basis": case.gold_trust_basis}
        if "ddl" in p.source:
            inputs["schema_sql"] = p.source["ddl"]
        if p.domain_schema is not None:
            inputs["constraints"] = p.domain_schema
        outcome_failed = bool(findings)
        return CaseReport(
            case_id=case.case_id or "case",
            pack="sql",
            task=case.question,
            subject_kind=SubjectKind.ARTIFACT.value,
            divergence_status=status,
            validity=validity,
            execution_fidelity=self._fidelity(self._case_verification(findings or [])),
            oracles=[
                _oracle_record(
                    NOT_MET
                    if outcome_failed
                    else (None if status is not DivergenceStatus.NOT_FOUND_WITHIN_BUDGET else MET)
                )
            ],
            search=search_record,
            findings=findings or [],
            comparison_policy=policy.model_dump(mode="json"),
            inputs=inputs,
            original_state=original,
            assumptions=[
                "Generated states are validated against the schema and every supplied domain "
                "rule; domain validation does not guarantee real-world plausibility.",
                "Minimization is bounded and preserves the observed disagreement plus configured "
                "constraints; an incomplete run returns the smallest state found in its budget.",
                *(
                    [
                        "The reference query is marked untrusted"
                        + (f" ({case.gold_trust_basis})" if case.gold_trust_basis else "")
                        + ": a divergence may be a defect of the reference, not of the candidate."
                    ]
                    if case.gold_trusted is False
                    else []
                ),
            ],
            checked_rules=sorted(set(checked or [])),
            unused_rules=[r.name for r in p.spec.python_constraints],
            errors=errors,
            headline=headline,
            elapsed_seconds=time.monotonic() - started,
            extensions={
                "sql": {
                    "provenance": provenance(
                        seed=config.seed,
                        config=config.model_dump(mode="json"),
                        dependencies={
                            **dependency_versions("sqlglot", "hypothesis"),
                            "engine": self._fidelity().engine or self.engine,
                        },
                    ),
                    "evidence_version": SQL_EVIDENCE_VERSION,
                    "target_dialect": self.dialect.name,
                    **({"template": self._template.record()} if self._template else {}),
                    "execution_engine": self.engine,
                    "native_verification": self._native_label(findings or []),
                    "emulation_artifacts": self.emulation_artifacts[:20],
                    "emulation_artifact_count": len(self.emulation_artifacts),
                    **(
                        {"unreconciled_native_evidence": self.unreconciled_native}
                        if self.unreconciled_native
                        else {}
                    ),
                    # None, not absent, without one: a reader can then tell that none was supplied
                    "validator": (
                        {
                            "name": p.validator.name,
                            "reads": list(getattr(p.validator, "reads", ())),
                        }
                        if p.validator is not None
                        else None
                    ),
                    "ordering_policy": config.ordering_policy.value,
                    "seeded": p.seeded,
                    "schema_ddl": self._ddl_statements(),
                    "translation_status": (
                        ("APPLIED" if self.engine == "duckdb" else "NOT_REQUIRED")
                        if executed
                        else "NOT_RUN"
                    ),
                    **(self._translation_notes(case) if executed else {}),
                    "executed_reference_sql": self._executed[0] if executed else "",
                    "executed_candidate_sql": self._executed[1] if executed else "",
                }
            },
        )

    # --- suites -------------------------------------------------------------------------------

    def check_suite(
        self,
        cases: list[SuiteCase],
        config: CheckConfig | None = None,
        progress: Callable[[str, str], None] | None = None,
    ) -> AuditReport:
        started = time.monotonic()
        config = config or CheckConfig()
        ids = [case.case_id for case in cases]
        if len(ids) != len(set(ids)):
            raise SqlInputError("case IDs must be unique")
        reports: list[CaseReport] = []
        for item in cases:
            sql_case = SqlCase(
                item.reference_sql,
                item.candidate_sql,
                item.case_id,
                item.question,
                item.metadata,
                item.params,
                item.gold_trusted,
                item.gold_trust_basis,
            )
            callback = (
                (lambda outcome, cid=item.case_id: progress(cid, outcome)) if progress else None
            )
            try:
                report = self.check(sql_case, config, callback)
            except SqlInputError as error:
                report = self._unsupported(sql_case, str(error), time.monotonic(), config)
            except InputError:
                raise
            except Exception as error:
                report = self._report(
                    sql_case,
                    ComparisonPolicy(),
                    time.monotonic(),
                    config,
                    status=DivergenceStatus.INCONCLUSIVE,
                    validity=ValidityRecord(status="NOT_ASSESSED"),
                    headline=f"Inconclusive: {safe_detail(f'{type(error).__name__}: {error}')}",
                    original={"outputs_match": None, "note": "The case raised an error."},
                    errors=[
                        {
                            "code": "CASE_INTERNAL_ERROR",
                            "message": f"{type(error).__name__}: {error}",
                            "phase": "suite",
                        }
                    ],
                    search_result=None,
                )
            reports.append(report)
        return AuditReport(
            pack="sql",
            kind="suite",
            cases=sorted(reports, key=_priority),
            totals=totals_of(reports),
            elapsed_seconds=time.monotonic() - started,
            metadata={"engine": self.engine},
        )


def _portable_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """A mapping keyed by column or parameter names, with each value written as JSON can hold it.
    The mapping itself is structure, not data: a column may be called ``$float``."""
    return {name: portable(value) for name, value in fields.items()}


def _portable_diff(diff: dict[str, Any]) -> dict[str, Any]:
    """``diff_states`` for a report: atoms and values encoded, names left as they are."""

    def entity(entry: dict[str, Any]) -> dict[str, Any]:
        return {"atom": portable(entry["atom"]), "entity": _portable_fields(entry["entity"])}

    return {
        "added": [entity(e) for e in diff["added"]],
        "removed": [entity(e) for e in diff["removed"]],
        "changed": [
            {
                "atom": portable(e["atom"]),
                "fields": {k: _portable_fields(v) for k, v in e["fields"].items()},
            }
            for e in diff["changed"]
        ],
        "params": {k: _portable_fields(v) for k, v in diff["params"].items()},
    }


def _stability_policy(policy: ComparisonPolicy) -> ComparisonPolicy:
    """How the reference is compared with its own second run: every column in its position, rows
    as a multiset (duplicates count, order does not), no projection, no NULL substitution, no
    sort keys, and the numbers as the audit compares them. What a benchmark preset ignores (a
    column, a duplicate, the order of the values in a column) is exactly what could hide a
    reference that changes."""
    return ComparisonPolicy(
        columns=ColumnComparisonPolicy.POSITIONAL,
        ordering=OrderingPolicy.UNORDERED,
        effective_ordering=EffectiveOrdering.UNORDERED,
        float_mode=policy.float_mode,
        float_relative_tolerance=policy.float_relative_tolerance,
        float_absolute_tolerance=policy.float_absolute_tolerance,
        numeric_policy=policy.numeric_policy,
    )


_KIND_WORDS = {
    "error": "the candidate errors",
    "row_count": "the row counts differ",
    "row_values": "the rows have the same count but different values or columns",
}


def _kind_words(kind: str | None) -> str:
    return _KIND_WORDS.get(kind or "", "no disagreement")


def _priority(case: CaseReport) -> int:
    from isitright.core.evidence import evidence_strength

    return evidence_strength(case)


# --- shared small pieces -----------------------------------------------------------------------

MET: Literal["MET"] = "MET"
NOT_MET: Literal["NOT_MET"] = "NOT_MET"


def _oracle_record(outcome: Literal["MET", "NOT_MET"] | None) -> OracleRecord:
    return OracleRecord(
        name="reference_sql",
        kind="REFERENCE_PROGRAM",
        outcome=outcome,
        description="The reference SQL's result under the stated comparison policy.",
        limits=["The reference is an implementation too; attribution is undetermined."],
    )


def _validity_record(validity: Validity) -> ValidityRecord:
    return ValidityRecord(
        status=validity.status.value,
        tiers=[t.value for t in validity.tiers],
        problems=list(validity.problems),
        notes=list(validity.notes),
    )


def _distinct_value(value: Any, taken: set[str]) -> Any:
    """A value of the same kind as ``value`` that no row holds yet."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        candidate: Any = value + 1
        while repr(candidate) in taken:
            candidate += 1
        return candidate
    if isinstance(value, float):
        candidate = value + 1.0
        while repr(candidate) in taken:
            candidate += 1.0
        return candidate
    text, n = str(value), 1
    while repr(f"{text}_{n}") in taken:
        n += 1
    return f"{text}_{n}"


def _retained_tables(model: SqlModel, referenced: list[str], data: DatabaseState) -> set[str]:
    """Tables a reader needs: those the programs read, those holding rows, and their parents."""
    keep = {t.name for t in data.tables if t.rows} | set(referenced)
    pending = list(keep)
    while pending:
        for foreign in model.db.table(pending.pop()).foreign_keys:
            if foreign.referenced_table not in keep:
                keep.add(foreign.referenced_table)
                pending.append(foreign.referenced_table)
    return keep or {t.name for t in data.tables}


def _json_rows(model: SqlModel, state: State, table: str) -> list[tuple[Any, ...]]:
    columns = model.columns(table)
    return [tuple(e.get(c) for c in columns) for e in state.entities(table)]


def _empty_table(model: SqlModel, name: str) -> Any:
    from isitright.packs.sql.state import TableState

    return TableState(name, model.columns(name), ())


def _json_schema_rule(model: SqlModel, schema: dict[str, Any]) -> PythonConstraint:
    def check(state: State) -> list[str]:
        snapshot = to_database_state(model, state).records()
        return [
            "domain constraint at "
            + ("/".join(str(p) for p in e.absolute_path) or "$")
            + f": {e.message}"
            for e in domain_errors(snapshot, schema)[:1]
        ]

    return PythonConstraint(
        f"json-schema:{schema.get('$id', 'anonymous')}",
        check,
        reads=json_schema_reads(model, schema),
    )


def _validator_rule(
    model: SqlModel, validator: CandidateStateValidator, engine: str
) -> PythonConstraint:
    def check(state: State) -> list[str]:
        result = validator(StateView(model, state, engine))
        if result.status is ValidatorStatus.INDETERMINATE:
            raise RuntimeError("trusted validator could not determine state validity")
        if result.status is ValidatorStatus.INVALID:
            return [result.findings[0].message if result.findings else "validator rejected state"]
        return []

    reads = getattr(validator, "reads", ())
    if not isinstance(reads, tuple | list) or not all(isinstance(n, str) for n in reads):
        raise SqlInputError("a validator's reads must be a tuple of names")
    return PythonConstraint(f"validator:{validator.name}", check, reads=tuple(reads))


def _readable_file(path: str | PathLike[str], label: str) -> Path:
    resolved = Path(path)
    if not resolved.is_file():
        raise InputError(f"{label} file is not readable: {path}")
    return resolved


def _check_budgets(config: CheckConfig) -> None:
    if (
        config.max_attempts < 1
        or config.timeout_seconds <= 0
        or config.max_result_rows < 1
        or config.minimization_max_attempts < 0
    ):
        raise SqlInputError("budgets must be positive")
