# Proposed fixture: pending owner review
"""Inline confirmation text replaces table references only, never text inside the query.

Each table becomes a placeholder with a random nonce before the query is generated, and only
identifier tokens equal to a placeholder are replaced afterwards. A string literal or a comment
that spells a placeholder is left as written, and a query that contains the nonce is refused.
"""

from __future__ import annotations

import pytest

from isitright.packs.sql import inline
from isitright.packs.sql.dialects import get_dialect
from isitright.packs.sql.errors import SqlInputError
from isitright.packs.sql.inline import assert_inline_only, inline_sql
from isitright.packs.sql.state import DatabaseState, TableState
from isitright.packs.sql.warehouse_ddl import parse_warehouse_schema
from isitright.packs.sql.warehouse_sql import parse_query, resolve_tables

DDL = {
    "presto": "CREATE TABLE items (id bigint, note varchar)",
    "bigquery": "CREATE TABLE items (id INT64, note STRING)",
}


def _inline(dialect_name: str, sql: str) -> str:
    dialect = get_dialect(dialect_name)
    db = parse_warehouse_schema(DDL[dialect_name], dialect)
    tree = resolve_tables(parse_query(sql, dialect), db)
    columns = tuple(c.name for c in db.tables[0].columns)
    state = DatabaseState((TableState(db.tables[0].name, columns, ((1, "a"),)),))
    text = inline_sql(tree, dialect, db, state)
    assert_inline_only(text, dialect)
    return text


@pytest.mark.parametrize("dialect_name", ["presto", "bigquery"])
def test_a_string_literal_that_spells_the_old_placeholder_is_unchanged(dialect_name: str) -> None:
    text = _inline(dialect_name, "SELECT id FROM items WHERE note = '__inline_0__'")
    assert "'__inline_0__'" in text
    assert text.count("(SELECT * FROM") == 1  # the one table, inlined once


@pytest.mark.parametrize("dialect_name", ["presto", "bigquery"])
def test_a_comment_that_spells_the_old_placeholder_is_unchanged(dialect_name: str) -> None:
    text = _inline(dialect_name, "SELECT id FROM items /* __inline_0__ */ WHERE note = 'x'")
    assert text.count("(SELECT * FROM") == 1  # the table only, not the comment
    if dialect_name == "presto":  # Presto keeps the comment, as written
        assert "/* __inline_0__ */" in text
    else:  # the BigQuery generator drops comments
        assert "/*" not in text and "__inline_0__" not in text


@pytest.mark.parametrize("dialect_name", ["presto", "bigquery"])
def test_the_splice_never_replaces_the_placeholder_inside_a_comment(dialect_name: str) -> None:
    placeholder = "__inline_00ff00ff00ff00ff_0__"
    text = f"SELECT * FROM {placeholder} AS t /* {placeholder} */"
    spliced = inline._splice(text, {placeholder: "(SELECT 1 AS note)"}, get_dialect(dialect_name))
    assert spliced == f"SELECT * FROM (SELECT 1 AS note) AS t /* {placeholder} */"


@pytest.mark.parametrize("dialect_name", ["presto", "bigquery"])
def test_every_reference_of_a_self_join_is_inlined(dialect_name: str) -> None:
    text = _inline(dialect_name, "SELECT a.id FROM items AS a JOIN items AS b ON a.id = b.id")
    assert text.count("(SELECT * FROM") == 2
    assert "__inline_" not in text


def test_a_query_that_contains_the_nonce_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(inline, "_nonce", lambda: "0123456789abcdef")
    with pytest.raises(SqlInputError, match="contains the inline placeholder marker") as caught:
        _inline("presto", "SELECT id FROM items WHERE note = 'x0123456789abcdefy'")
    # a refusal the confirmation step reports as such (the finding stays unverified)
    assert type(caught.value) is inline.PlaceholderCollision
    assert isinstance(caught.value, inline.RealTableReference)


def test_the_nonce_differs_between_calls() -> None:
    assert len({inline._nonce() for _ in range(20)}) == 20


@pytest.mark.parametrize("dialect_name", ["presto", "bigquery"])
def test_the_splice_replaces_an_identifier_and_never_a_literal_with_the_same_text(
    dialect_name: str,
) -> None:
    placeholder = "__inline_00ff00ff00ff00ff_0__"
    text = f"SELECT * FROM {placeholder} AS t WHERE note = '{placeholder}'"
    spliced = inline._splice(text, {placeholder: "(SELECT 1 AS note)"}, get_dialect(dialect_name))
    assert spliced == f"SELECT * FROM (SELECT 1 AS note) AS t WHERE note = '{placeholder}'"


def test_the_splice_refuses_text_in_which_a_placeholder_is_missing() -> None:
    with pytest.raises(inline.RealTableReference, match="__inline_ab_1__ 0 times"):
        inline._splice(
            "SELECT * FROM __inline_ab_0__",
            {"__inline_ab_0__": "(SELECT 1)", "__inline_ab_1__": "(SELECT 2)"},
            get_dialect("presto"),
        )


def test_the_splice_refuses_one_placeholder_twice_and_another_not_at_all() -> None:
    """The total count (two) matches the number of tables; each placeholder must still be once."""
    with pytest.raises(inline.RealTableReference, match="__inline_ab_0__ 2 times") as caught:
        inline._splice(
            "SELECT * FROM __inline_ab_0__ AS a JOIN __inline_ab_0__ AS b ON a.x = b.x",
            {"__inline_ab_0__": "(SELECT 1 AS x)", "__inline_ab_1__": "(SELECT 2 AS x)"},
            get_dialect("presto"),
        )
    assert "__inline_ab_1__ 0 times" in str(caught.value)


def test_the_nonce_in_a_comment_the_generator_drops_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BigQuery drops comments when the query is generated again: the text as written is checked."""
    monkeypatch.setattr(inline, "_nonce", lambda: "0123456789abcdef")
    sql = "SELECT id FROM items /* 0123456789abcdef */ WHERE note = 'x'"
    dialect = get_dialect("bigquery")
    db = parse_warehouse_schema(DDL["bigquery"], dialect)
    tree = resolve_tables(parse_query(sql, dialect), db)
    assert "0123456789abcdef" not in tree.sql(dialect=dialect.read)  # the comment is gone
    columns = tuple(c.name for c in db.tables[0].columns)
    state = DatabaseState((TableState(db.tables[0].name, columns, ((1, "a"),)),))
    with pytest.raises(inline.PlaceholderCollision, match="placeholder marker"):
        inline_sql(tree, dialect, db, state, source_sql=sql)


def test_a_collision_at_confirmation_leaves_the_finding_unverified_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from isitright.core.evidence import DivergenceStatus
    from isitright.packs.sql import check

    from .test_warehouse_hosts import BQ_CROSS, BQ_DDL, BQ_LEFT, FakeClient, _host

    monkeypatch.setattr(inline, "_nonce", lambda: "0123456789abcdef")
    client = FakeClient()
    report = check(
        reference_sql=f"{BQ_LEFT} /* 0123456789abcdef */",
        candidate_sql=BQ_CROSS,
        dialect="bigquery",
        ddl=BQ_DDL,
        confirm=_host(client),
    )
    assert report.divergence_status is DivergenceStatus.COUNTEREXAMPLE_FOUND
    verification = report.findings[0].fidelity.verification
    assert verification is not None and verification.status == "NOT_VERIFIED"
    assert "refused" in verification.note and "placeholder marker" in verification.note
    assert report.findings[0].fidelity.verified_on is None
    assert client.calls == []  # no dry run, no query: nothing reached the warehouse
