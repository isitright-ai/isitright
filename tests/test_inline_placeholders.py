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
    if "/*" in text:  # the BigQuery generator drops comments; Presto keeps them
        assert "/* __inline_0__ */" in text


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
    with pytest.raises(inline.RealTableReference, match="2 tables to inline, 1 placeholders"):
        inline._splice(
            "SELECT * FROM __inline_ab_0__",
            {"__inline_ab_0__": "(SELECT 1)", "__inline_ab_1__": "(SELECT 2)"},
            get_dialect("presto"),
        )
