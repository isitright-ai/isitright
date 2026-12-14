"""Replay and eval-case export for SQL counterexamples.

Replay starts from the concrete minimized state recorded in the report. It rebuilds the schema on
the recorded engine, loads the rows, runs both programs, and checks that both outputs and the
disagreement recur. Report-provided SQL is never executed as a fixture: only the schema DDL the
audit itself recorded is, in a fresh in-memory database.
"""

from __future__ import annotations

import contextlib
import sqlite3
from typing import Any

import sqlglot
from sqlglot import exp

from isitright.core.evidence import CaseReport, DivergenceStatus, EvalCase
from isitright.core.replay import ReplayArtifact, ReplayResult, replay
from isitright.core.world import State
from isitright.packs.sql.analysis import validate_read_only_query
from isitright.packs.sql.comparison import (
    ComparisonError,
    CutTies,
    compare_results,
    cut_ties_of,
)
from isitright.packs.sql.dialects import Dialect, get_dialect
from isitright.packs.sql.domain_validation import domain_errors
from isitright.packs.sql.errors import SqlInputError
from isitright.packs.sql.fixture_replay import _replay_fixture_authorizer
from isitright.packs.sql.hosts import DuckdbHost, PostgresHost, SqlHost, SqliteHost
from isitright.packs.sql.mapping import SqlModel, build_model, decode, to_database_state
from isitright.packs.sql.models import (
    SQL_EVIDENCE_VERSION,
    ComparisonPolicy,
    QueryResult,
    from_portable,
)
from isitright.packs.sql.ordering import without_cut
from isitright.packs.sql.postgres_ddl import (
    Schema,
    _validate_domain_schema,
    parse_postgres_database_schema,
    parse_query,
)
from isitright.packs.sql.schema import DatabaseSchema
from isitright.packs.sql.sqlite_schema import introspect_schema
from isitright.packs.sql.state import DatabaseState, TableState
from isitright.packs.sql.warehouse_ddl import parse_warehouse_schema
from isitright.packs.sql.warehouse_sql import (
    parse_query as parse_warehouse_query,
)
from isitright.packs.sql.warehouse_sql import resolve_tables, to_duckdb

REPLAY_TIMEOUT_SECONDS = 30.0
REPLAY_MAX_RESULT_ROWS = 10_000


def _replay_comparison(
    left: QueryResult,
    right: QueryResult,
    policy: ComparisonPolicy,
    ordered: bool,
    *,
    host: SqlHost,
    data: DatabaseState,
    unlimited: str | None,
    timeout_seconds: float,
    max_result_rows: int,
) -> dict[str, Any]:
    """Whether the recorded world still shows a disagreement. A reference whose LIMIT or OFFSET
    leaves its rows undecided (a cut tie, no ORDER BY, keys that cannot be read) is read again
    without the cut on this engine; if that cannot be done, or the comparison is undecided, the
    replay is inconclusive (``disagrees`` is None), never a counterexample."""

    def cut() -> CutTies:
        try:
            assert unlimited is not None
            full = host.run_one(
                data, unlimited, timeout_seconds=timeout_seconds, max_result_rows=max_result_rows
            )
        except Exception:  # a failed boundary query is not evidence
            return CutTies(False, False, unknown=True)
        return cut_ties_of(policy, left, full)

    try:
        outcome = compare_results(
            left,
            right,
            policy=policy,
            reference_has_order_by=ordered,
            cut_ties=cut if unlimited is not None else None,
        )
    except ComparisonError as error:
        return {"disagrees": None, "inconclusive": str(error)}
    return {"disagrees": not outcome.matches}


_OLD_ARTIFACT = (
    "this report or replay artifact was written before isitright 0.9 and cannot be replayed or "
    "exported: its comparison did not record how ties and cut rows were read, so a replay could "
    "not tell a counterexample from an undecided comparison. Run the audit again with 0.9."
)


def _recorded_policy(artifact: ReplayArtifact, what: str = "ordering") -> ComparisonPolicy:
    try:
        return ComparisonPolicy.model_validate(
            {
                k: v
                for k, v in artifact.inputs.get("comparison_policy", {}).items()
                if k in ComparisonPolicy.model_fields
            }
        )
    except ValueError as error:
        raise SqlInputError(f"invalid {what} policy in report") from error


def _require_current(report: CaseReport) -> None:
    """A report written before 0.9 has no ``extensions.sql.evidence_version``: it recorded nothing
    about how ties and cut rows were read."""
    if report.extensions.get("sql", {}).get("evidence_version") != SQL_EVIDENCE_VERSION:
        raise SqlInputError(_OLD_ARTIFACT)


def artifact_from_report(report: CaseReport) -> ReplayArtifact:
    """The replay artifact for a report's first finding."""
    if report.divergence_status is not DivergenceStatus.COUNTEREXAMPLE_FOUND or not report.findings:
        raise SqlInputError("case report does not contain counterexample evidence")
    finding = report.findings[0]
    sql = report.extensions.get("sql", {})
    return ReplayArtifact(
        pack="sql",
        version="0.9",
        case_id=report.case_id,
        world={"rows": finding.divergence["candidate_state"]},
        host={
            "engine": sql.get("execution_engine"),
            "dialect": sql.get("target_dialect"),
            "schema_ddl": sql.get("schema_ddl"),
            "engine_version": report.execution_fidelity.engine,
        },
        inputs={
            "reference_sql": report.inputs["reference_sql"],
            "candidate_sql": report.inputs["candidate_sql"],
            "question": report.inputs.get("question"),
            "comparison_policy": report.comparison_policy,
            "constraints": report.inputs.get("constraints"),
            "validity_tiers": finding.validity.tiers,
        },
        expected={
            "reference_result": finding.divergence["reference_result"],
            "candidate_result": finding.divergence["candidate_result"],
            "disagrees": True,
        },
    )


def _schema(engine: str, ddl: list[str]) -> tuple[DatabaseSchema, Schema | None]:
    if engine == "sqlite":
        connection = sqlite3.connect(":memory:")
        connection.set_authorizer(_replay_fixture_authorizer)
        try:
            for statement in ddl:
                connection.execute(statement)
            connection.set_authorizer(None)  # introspection needs PRAGMAs; the DDL ran guarded
            return introspect_schema(connection), None
        except sqlite3.Error as error:
            raise SqlInputError(f"invalid recorded schema: {error}") from error
        finally:
            connection.close()
    db = parse_postgres_database_schema(ddl[0])
    return db, Schema(db)


def _state(model: SqlModel, rows: dict[str, list[dict[str, Any]]]) -> DatabaseState:
    tables = []
    for table in model.db.tables:
        columns = model.columns(table.name)
        by_name = {c.name: c for c in table.columns}
        data = tuple(
            # the one place a recorded row is read: the tags it was written with end here
            tuple(decode(from_portable(row.get(c)), by_name[c]) for c in columns)
            for row in rows.get(table.name, [])
        )
        tables.append(TableState(table.name, columns, data))
    return DatabaseState(tuple(tables))


def _rerun(
    artifact: ReplayArtifact,
    *,
    timeout_seconds: float = REPLAY_TIMEOUT_SECONDS,
    max_result_rows: int = REPLAY_MAX_RESULT_ROWS,
) -> dict[str, Any]:
    host_info = artifact.host
    engine = host_info.get("engine")
    ddl = host_info.get("schema_ddl")
    if engine not in ("sqlite", "postgres", "duckdb") or not ddl:
        raise SqlInputError("unsupported report engine or missing schema")
    reference = artifact.inputs["reference_sql"]
    candidate = artifact.inputs["candidate_sql"]
    rules = get_dialect(
        host_info.get("dialect") or ("sqlite" if engine == "sqlite" else "postgres")
    )
    if rules.warehouse:
        return _rerun_warehouse(artifact, rules, str(ddl[0]), timeout_seconds, max_result_rows)
    db, pg = _schema(engine, list(ddl))
    constraints = artifact.inputs.get("constraints")
    domain_validated = "DOMAIN_VALIDATED" in artifact.inputs.get("validity_tiers", [])
    if engine != "sqlite" and domain_validated and constraints is None:
        raise SqlInputError("domain-validated report lacks its constraints")
    if constraints is not None and not isinstance(constraints, dict):
        raise SqlInputError("invalid domain constraints in report")
    _validate_domain_schema(constraints)
    model = build_model(db, "sqlite" if engine == "sqlite" else "postgres")
    data = _state(model, artifact.world["rows"])
    if constraints is not None and domain_errors(data.records(), constraints):
        raise SqlInputError("replayed state violates the recorded domain constraints")
    if engine == "sqlite":
        validate_read_only_query(reference)
        validate_read_only_query(candidate)
    else:
        assert pg is not None
        parse_query(reference, pg, allow_qualified=True)
        parse_query(candidate, pg, allow_qualified=True)
    # The host stays open until the whole comparison is done: the boundary query of a limited
    # reference runs on it after both outputs are read.
    with contextlib.ExitStack() as stack:
        host: SqlHost
        if engine == "sqlite":
            host = SqliteHost(db)
        elif engine == "postgres":
            assert pg is not None
            host = stack.enter_context(PostgresHost(pg))
        else:
            assert pg is not None
            host = DuckdbHost(pg)
        left, right = host.run_pair(
            data,
            reference,
            candidate,
            timeout_seconds=timeout_seconds,
            max_result_rows=max_result_rows,
        )
        policy = _recorded_policy(artifact)
        reference_tree = (
            validate_read_only_query(reference).expression
            if engine == "sqlite"
            else parse_query(reference, pg, allow_qualified=True)  # type: ignore[arg-type]
        )
        ordered = reference_tree.args.get("order") is not None
        unlimited = (
            without_cut(reference_tree).sql(dialect=rules.read) if policy.order_limited else None
        )
        return {
            "reference_result": left.model_dump(mode="json"),
            "candidate_result": right.model_dump(mode="json"),
            **_replay_comparison(
                left,
                right,
                policy,
                ordered,
                host=host,
                data=data,
                unlimited=unlimited,
                timeout_seconds=timeout_seconds,
                max_result_rows=max_result_rows,
            ),
            "engine_version": host.version,
            "execution_engine": engine,
        }


def _rerun_warehouse(
    artifact: ReplayArtifact,
    rules: Dialect,
    ddl: str,
    timeout_seconds: float,
    max_result_rows: int,
) -> dict[str, Any]:
    """Rebuild a BigQuery or Presto counterexample on DuckDB: translate both queries again."""
    db = parse_warehouse_schema(ddl, rules)
    model = build_model(db, rules.name)
    data = _state(model, artifact.world["rows"])
    translations = []
    ordered = False
    for index, key in enumerate(("reference_sql", "candidate_sql")):
        tree = resolve_tables(parse_warehouse_query(artifact.inputs[key], rules), db)
        translations.append(to_duckdb(tree, rules, db).sql)
        if index == 0:
            ordered = tree.args.get("order") is not None
    host = DuckdbHost(Schema(db), rules)
    left, right = host.run_pair(
        data,
        translations[0],
        translations[1],
        timeout_seconds=timeout_seconds,
        max_result_rows=max_result_rows,
    )
    policy = _recorded_policy(artifact, "comparison")
    unlimited = None
    if policy.order_limited:
        cut_tree = sqlglot.parse_one(translations[0], read="duckdb")
        assert isinstance(cut_tree, exp.Query)
        unlimited = without_cut(cut_tree).sql(dialect="duckdb")
    return {
        "reference_result": left.model_dump(mode="json"),
        "candidate_result": right.model_dump(mode="json"),
        **_replay_comparison(
            left,
            right,
            policy,
            ordered,
            host=host,
            data=data,
            unlimited=unlimited,
            timeout_seconds=timeout_seconds,
            max_result_rows=max_result_rows,
        ),
        "engine_version": host.version,
        "execution_engine": "duckdb",
    }


def replay_artifact(
    artifact: ReplayArtifact,
    *,
    timeout_seconds: float = REPLAY_TIMEOUT_SECONDS,
    max_result_rows: int = REPLAY_MAX_RESULT_ROWS,
) -> dict[str, Any]:
    """Rebuild the recorded state and compare both outputs on the recorded engine."""
    if artifact.version != "0.9":
        raise SqlInputError(_OLD_ARTIFACT)
    if timeout_seconds <= 0 or max_result_rows < 1:
        raise SqlInputError("budgets must be positive")
    observed: dict[str, Any] = {}

    def rerun(a: ReplayArtifact) -> dict[str, Any]:
        observed.update(_rerun(a, timeout_seconds=timeout_seconds, max_result_rows=max_result_rows))
        return observed

    result: ReplayResult = replay(artifact, rerun)
    recorded = artifact.host.get("engine_version")
    inconclusive = observed.get("inconclusive")
    return {
        "reproduced": result.reproduced,
        "inconclusive": inconclusive,
        "details": [f"inconclusive: {inconclusive}", *result.details]
        if inconclusive
        else result.details,
        "execution_engine": observed.get("execution_engine"),
        "engine_version": observed.get("engine_version"),
        "recorded_engine_version": recorded,
        "version_matches": recorded is not None
        and str(recorded).endswith(str(observed.get("engine_version"))),
        "reference_result": observed.get("reference_result"),
        "candidate_result": observed.get("candidate_result"),
    }


def replay_report(report: CaseReport, **limits: Any) -> dict[str, Any]:
    _require_current(report)
    return replay_artifact(artifact_from_report(report), **limits)


def export_eval_cases(report: CaseReport) -> list[EvalCase]:
    """Each finding as a new eval case: a fixture state, both programs and the expectation."""
    _require_current(report)
    artifact = artifact_from_report(report)
    return [
        EvalCase(
            pack="sql",
            case_id=f"{report.case_id}-generated-{index + 1}",
            source_finding=finding.finding_id,
            payload={
                "engine": artifact.host["engine"],
                "dialect": artifact.host.get("dialect"),
                "schema_ddl": artifact.host["schema_ddl"],
                "state_rows": artifact.world["rows"],
                "question": artifact.inputs.get("question"),
                "reference_sql": artifact.inputs["reference_sql"],
                "candidate_sql": artifact.inputs["candidate_sql"],
                "comparison_policy": artifact.inputs["comparison_policy"],
                "constraints": artifact.inputs.get("constraints"),
                "validity_tiers": artifact.inputs["validity_tiers"],
                "artifact_version": artifact.version,
            },
            expectation={
                "outputs_differ": True,
                "reference_result": artifact.expected["reference_result"],
                "candidate_result": artifact.expected["candidate_result"],
            },
        )
        for index, finding in enumerate(report.findings[:1])
    ]


def rerun_eval_case(case: EvalCase) -> dict[str, Any]:
    """Rerun an exported case; `reproduced` is True when the programs still disagree as recorded."""
    artifact = ReplayArtifact(
        pack="sql",
        version="0.9" if case.payload.get("artifact_version") == "0.9" else "0.8",
        case_id=case.case_id,
        world={"rows": case.payload["state_rows"]},
        host={
            "engine": case.payload["engine"],
            "dialect": case.payload.get("dialect"),
            "schema_ddl": case.payload["schema_ddl"],
        },
        inputs={
            k: case.payload.get(k)
            for k in (
                "reference_sql",
                "candidate_sql",
                "question",
                "comparison_policy",
                "constraints",
                "validity_tiers",
            )
        },
        expected={
            "reference_result": case.expectation["reference_result"],
            "candidate_result": case.expectation["candidate_result"],
            "disagrees": case.expectation["outputs_differ"],
        },
    )
    return replay_artifact(artifact)


def state_of(model: SqlModel, data: DatabaseState) -> State:  # pragma: no cover - convenience
    from isitright.packs.sql.mapping import to_state

    return to_state(model, data)


__all__ = [
    "artifact_from_report",
    "export_eval_cases",
    "replay_artifact",
    "replay_report",
    "rerun_eval_case",
    "to_database_state",
]
