"""Per-path scoping of nested columns: which paths inside a nested column a query reads.

Proposed fixture: pending owner review (schemas, queries and the expected paths written by Claude,
who also wrote the resolver).
"""

from __future__ import annotations

from typing import Any

import pytest

from isitright.packs.sql.dialects import get_dialect
from isitright.packs.sql.nested_paths import ALL, ELEMENT, WHOLE, describe, in_scope, nested_paths
from isitright.packs.sql.warehouse_ddl import parse_warehouse_schema
from isitright.packs.sql.warehouse_sql import parse_query, resolve_tables

BQ = (
    "CREATE TABLE d.t (id INT64, items ARRAY<STRUCT<qty INT64, sku STRING, tags ARRAY<STRING>>>, "
    "s STRUCT<a INT64, b STRUCT<c INT64, e STRING>>, m INT64)"
)
PR = (
    "CREATE TABLE t (id BIGINT, items ARRAY(ROW(qty BIGINT, sku VARCHAR)), mp MAP(VARCHAR, BIGINT))"
)


def paths(dialect_name: str, ddl: str, *queries: str) -> dict[str, list[str]]:
    dialect = get_dialect(dialect_name)
    db = parse_warehouse_schema(ddl, dialect)
    trees = [resolve_tables(parse_query(q, dialect), db) for q in queries]
    return {f"{t}.{c}": describe(p) for (t, c), p in nested_paths(trees, db).items()}


ARRAY = "(column) (array only)"


@pytest.mark.parametrize(
    ("dialect_name", "ddl", "query", "expected"),
    [
        # an UNNEST alias, in FROM and in LEFT JOIN: the array and one field of its elements
        (
            "bigquery",
            BQ,
            "SELECT SUM(i.qty) FROM d.t, UNNEST(t.items) AS i",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        (
            "bigquery",
            BQ,
            "SELECT i.qty FROM d.t LEFT JOIN UNNEST(items) AS i",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        # dot access, qualified by the table alias or not
        ("bigquery", BQ, "SELECT s.b.c FROM d.t", {"t.s": [".b.c"]}),
        ("bigquery", BQ, "SELECT t.s.a FROM d.t AS t", {"t.s": [".a"]}),
        # a subscript is an element
        ("bigquery", BQ, "SELECT items[OFFSET(0)].sku FROM d.t", {"t.items": ["[*].sku"]}),
        # iterating an array without reading its elements
        ("bigquery", BQ, "SELECT COUNT(*) FROM d.t, UNNEST(items)", {"t.items": [ARRAY]}),
        # an array inside an array
        (
            "bigquery",
            BQ,
            "SELECT tg FROM d.t, UNNEST(items) AS i, UNNEST(i.tags) AS tg",
            {"t.items": [ARRAY, "[*].tags (array only)", "[*].tags[*]"]},
        ),
        # an element used whole
        ("bigquery", BQ, "SELECT i FROM d.t, UNNEST(items) AS i", {"t.items": [ARRAY, "[*]"]}),
        # through a CTE and a derived table, with and without an alias
        (
            "bigquery",
            BQ,
            "WITH x AS (SELECT id, items FROM d.t) SELECT i.qty FROM x, UNNEST(x.items) AS i",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        (
            "bigquery",
            BQ,
            "WITH x AS (SELECT items AS its FROM d.t) SELECT i.qty FROM x, UNNEST(its) AS i",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        ("bigquery", BQ, "SELECT z.sb.c FROM (SELECT s.b AS sb FROM d.t) AS z", {"t.s": [".b.c"]}),
        # Presto and Trino: AS u(qty, sku) names the row's fields
        (
            "presto",
            PR,
            "SELECT SUM(u.qty) FROM t CROSS JOIN UNNEST(t.items) AS u(qty, sku)",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        (
            "presto",
            PR,
            "SELECT qty FROM t CROSS JOIN UNNEST(items) AS u(qty, sku)",
            {"t.items": [ARRAY, "[*].qty"]},
        ),
        # falls back to the whole column
        ("bigquery", BQ, "SELECT ARRAY_LENGTH(items) FROM d.t", {"t.items": ["*"]}),
        ("bigquery", BQ, "SELECT * FROM d.t", {"t.items": ["*"], "t.s": ["*"]}),
        ("bigquery", BQ, "SELECT t.* FROM d.t", {"t.items": ["*"], "t.s": ["*"]}),
        ("presto", PR, "SELECT mp['a'] FROM t", {"t.mp": ["*"]}),
        ("bigquery", BQ, "SELECT s FROM d.t", {"t.s": ["*"]}),
        # a query that reads no nested column
        ("bigquery", BQ, "SELECT id, m FROM d.t", {}),
    ],
)
def test_each_reference_resolves_to_the_paths_it_reads(
    dialect_name: str, ddl: str, query: str, expected: dict[str, list[str]]
) -> None:
    assert paths(dialect_name, ddl, query) == {k: sorted(v) for k, v in expected.items()}


def test_the_paths_of_both_queries_are_united_and_a_whole_read_covers_the_rest() -> None:
    assert paths("bigquery", BQ, "SELECT s.a FROM d.t", "SELECT s.b.c FROM d.t") == {
        "t.s": [".a", ".b.c"]
    }
    assert paths("bigquery", BQ, "SELECT s.a FROM d.t", "SELECT s FROM d.t") == {"t.s": ["*"]}


def test_a_node_is_in_scope_on_the_way_to_a_read_path_or_under_a_subtree() -> None:
    read = frozenset({(ELEMENT, "qty", ALL)})
    assert in_scope((), read) and in_scope((ELEMENT,), read)
    assert in_scope((ELEMENT, "qty"), read)
    assert not in_scope((ELEMENT, "sku"), read) and not in_scope((ELEMENT, "tags", ELEMENT), read)
    assert in_scope((ELEMENT, "sku", ELEMENT), frozenset({WHOLE}))
    only_array = frozenset({()})  # COUNT(*) over UNNEST(items): the array, none of its fields
    assert in_scope((), only_array) and not in_scope((ELEMENT, "qty"), only_array)


def test_nested_edit_proposes_nothing_off_the_read_paths() -> None:
    """With every field filled, a scope that reads only ``[*].qty`` gets no edit on ``sku`` or
    ``tags``; the whole column gets edits on every field."""
    from isitright.packs.sql.nested import _edits, nested_trees

    dialect = get_dialect("bigquery")
    db = parse_warehouse_schema(BQ, dialect)
    tree = nested_trees(db)[("t", "items")]
    value = [{"qty": 1, "sku": "a", "tags": ["x"]}]
    scoped = [
        what
        for _, what in _edits(
            tree, value, dialect, [], scope=frozenset({(), (ELEMENT, "qty", ALL)})
        )
    ]
    whole = [what for _, what in _edits(tree, value, dialect, [])]
    assert scoped and all("sku" not in w and "tags" not in w for w in scoped)
    assert any(".qty" in w for w in scoped) and any("emptied" in w for w in scoped)
    assert any("sku" in w for w in whole) and any("tags" in w for w in whole)


def test_off_path_fields_are_null_in_the_base_value() -> None:
    from isitright.packs.sql.nested_paths import scoped_value

    dialect = get_dialect("bigquery")
    db = parse_warehouse_schema(BQ, dialect)
    trees = {(t.name, c.name): c.type_tree for t in db.tables for c in t.columns if c.type_tree}
    items = scoped_value(trees[("t", "items")], frozenset({(), (ELEMENT, "qty", ALL)}))
    assert items == [{"qty": 1, "sku": None, "tags": None}]
    struct = scoped_value(trees[("t", "s")], frozenset({("b", "c", ALL)}))
    assert struct == {"a": None, "b": {"c": 1, "e": None}}
    assert scoped_value(trees[("t", "s")], frozenset({WHOLE})) == {
        "a": 1,
        "b": {"c": 1, "e": "value"},
    }


# --- adversarial references (hardening review 2.5) -----------------------------------------------
#
# The rule: a nested reference that the resolver cannot follow reads the whole column. A narrower
# scope than the query reads can drop the one world that shows a defect, so each case below states
# the paths the query really reads and asserts that the computed scope covers every one of them.
# It may cover more.

ADV_BQ = (
    "CREATE TABLE d.t (id INT64, labels ARRAY<STRING>, "
    "items ARRAY<STRUCT<qty INT64, sku STRING, tags ARRAY<STRING>>>, "
    "s STRUCT<a INT64, b STRUCT<c INT64, e STRING>, arr ARRAY<STRUCT<z INT64, w INT64>>>, "
    "m INT64); "
    "CREATE TABLE d.other (id INT64, b STRUCT<c INT64, e STRING>)"
)
ADV_PR = (
    "CREATE TABLE t (id BIGINT, s ROW(a BIGINT, b ROW(c BIGINT, e VARCHAR)), "
    "items ARRAY(ROW(qty BIGINT, sku VARCHAR)), labels ARRAY(VARCHAR))"
)
S_LEAVES = [("a",), ("b", "c"), ("b", "e")]
ITEM_LEAVES = [(ELEMENT, "qty"), (ELEMENT, "sku")]


def read_scopes(
    dialect_name: str, ddl: str, *queries: str
) -> dict[str, frozenset[tuple[str, ...]]]:
    dialect = get_dialect(dialect_name)
    db = parse_warehouse_schema(ddl, dialect)
    trees = [resolve_tables(parse_query(q, dialect), db) for q in queries]
    return {f"{t}.{c}": p for (t, c), p in nested_paths(trees, db).items()}


def assert_reads(
    dialect_name: str, ddl: str, query: str, reads: dict[str, list[tuple[str, ...]]]
) -> None:
    scopes = read_scopes(dialect_name, ddl, query)
    for column, wanted in reads.items():
        assert column in scopes, (column, scopes)
        for path in wanted:
            assert in_scope(path, scopes[column]), (column, path, describe(scopes[column]))


def case(
    name: str, dialect_name: str, ddl: str, query: str, reads: dict[str, list[tuple[str, ...]]]
) -> Any:
    return pytest.param(dialect_name, ddl, query, reads, id=name)


ADVERSARIAL = [
    case(
        "correlated-exists-unnest",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t AS o WHERE EXISTS (SELECT 1 FROM UNNEST(o.items) AS i WHERE i.qty > 1)",
        {"t.items": [(ELEMENT, "qty")]},
    ),
    case(
        "correlated-scalar-subquery",
        "bigquery",
        ADV_BQ,
        "SELECT o.id, (SELECT SUM(i.qty) FROM UNNEST(o.items) AS i) FROM d.t AS o",
        {"t.items": [(ELEMENT, "qty")]},
    ),
    case(
        "correlated-in-subquery",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t AS o WHERE o.s.a IN (SELECT x.s.b.c FROM d.t AS x WHERE x.id = o.id)",
        {"t.s": [("a",), ("b", "c")]},
    ),
    case(
        "alias-takes-the-name-of-a-table-first",
        "bigquery",
        ADV_BQ,
        "SELECT t.b.c FROM d.other AS t JOIN d.t AS x ON t.id = x.id",
        {"other.b": [("c",)]},
    ),
    case(
        "alias-takes-the-name-of-a-table-second",
        "bigquery",
        ADV_BQ,
        "SELECT t.b.c FROM d.t AS x JOIN d.other AS t ON t.id = x.id",
        {"other.b": [("c",)]},
    ),
    case(
        "alias-shadows-table-in-a-subquery",
        "bigquery",
        ADV_BQ,
        "SELECT t.s.a, (SELECT t.b.c FROM d.other AS t LIMIT 1) FROM d.t",
        {"t.s": [("a",)], "other.b": [("c",)]},
    ),
    case(
        "alias-shadows-table-in-a-subquery-first",
        "bigquery",
        ADV_BQ,
        "SELECT (SELECT t.b.c FROM d.other AS t LIMIT 1), t.s.a FROM d.t",
        {"t.s": [("a",)], "other.b": [("c",)]},
    ),
    case(
        "table-alias-is-a-column-name",
        "bigquery",
        ADV_BQ,
        "SELECT s.s.a FROM d.t AS s",
        {"t.s": [("a",)]},
    ),
    case(
        "self-join",
        "bigquery",
        ADV_BQ,
        "SELECT a.s.a, b.s.b.c FROM d.t AS a JOIN d.t AS b ON a.id = b.id",
        {"t.s": [("a",), ("b", "c")]},
    ),
    case(
        "unnest-alias-shadows-a-column",
        "bigquery",
        ADV_BQ,
        "SELECT s.qty, t.s.a FROM d.t, UNNEST(items) AS s",
        {"t.items": [(ELEMENT, "qty")], "t.s": [("a",)]},
    ),
    case(
        "unnest-inside-unnest-in-a-subquery",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t WHERE EXISTS "
        "(SELECT 1 FROM UNNEST(items) AS i, UNNEST(i.tags) AS g WHERE g = 'x')",
        {"t.items": [(ELEMENT, "tags", ELEMENT)]},
    ),
    case(
        "unnest-of-a-struct-field",
        "bigquery",
        ADV_BQ,
        "SELECT q.z FROM d.t, UNNEST(s.arr) AS q",
        {"t.s": [("arr", ELEMENT, "z")]},
    ),
    case(
        "struct-passed-whole-to-a-function",
        "bigquery",
        ADV_BQ,
        "SELECT TO_JSON_STRING(s) FROM d.t",
        {"t.s": S_LEAVES},
    ),
    case(
        "element-passed-whole-to-a-function",
        "bigquery",
        ADV_BQ,
        "SELECT TO_JSON_STRING(i) FROM d.t, UNNEST(items) AS i",
        {"t.items": ITEM_LEAVES},
    ),
    case(
        "struct-in-coalesce",
        "bigquery",
        ADV_BQ,
        "SELECT COALESCE(s, s) FROM d.t",
        {"t.s": S_LEAVES},
    ),
    case(
        "group-by-a-struct",
        "bigquery",
        ADV_BQ,
        "SELECT s, COUNT(*) FROM d.t GROUP BY s",
        {"t.s": S_LEAVES},
    ),
    case(
        "group-by-a-struct-not-selected",
        "bigquery",
        ADV_BQ,
        "SELECT COUNT(*) FROM d.t GROUP BY s",
        {"t.s": S_LEAVES},
    ),
    case(
        "group-by-an-element",
        "bigquery",
        ADV_BQ,
        "SELECT COUNT(*) FROM d.t GROUP BY items[OFFSET(0)]",
        {"t.items": ITEM_LEAVES},
    ),
    case(
        "order-by-a-struct",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t ORDER BY s",
        {"t.s": S_LEAVES},
    ),
    case(
        "join-on-a-struct",
        "bigquery",
        ADV_BQ,
        "SELECT a.id FROM d.t AS a JOIN d.t AS b ON a.s = b.s",
        {"t.s": S_LEAVES},
    ),
    case(
        "table-name-as-a-row-value",
        "bigquery",
        ADV_BQ,
        "SELECT TO_JSON_STRING(t) FROM d.t",
        {"t.s": S_LEAVES, "t.items": ITEM_LEAVES},
    ),
    case(
        "table-alias-as-a-row-value",
        "bigquery",
        ADV_BQ,
        "SELECT TO_JSON_STRING(o) FROM d.t AS o",
        {"t.s": S_LEAVES, "t.items": ITEM_LEAVES},
    ),
    case(
        "cte-name-as-a-row-value",
        "bigquery",
        ADV_BQ,
        "WITH x AS (SELECT s FROM d.t) SELECT TO_JSON_STRING(x) FROM x",
        {"t.s": S_LEAVES},
    ),
    case(
        "cte-column-list",
        "presto",
        ADV_PR,
        "WITH x(q) AS (SELECT s FROM t) SELECT q.a FROM x",
        {"t.s": [("a",)]},
    ),
    case(
        "derived-table-column-list",
        "presto",
        ADV_PR,
        "SELECT q.a FROM (SELECT s FROM t) AS z(q)",
        {"t.s": [("a",)]},
    ),
    case(
        "not-in-unnest-reads-the-elements",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t WHERE 'x' NOT IN UNNEST(labels)",
        {"t.labels": [(ELEMENT,)]},
    ),
    case(
        "in-unnest-reads-the-elements",
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t WHERE 'x' IN UNNEST(labels)",
        {"t.labels": [(ELEMENT,)]},
    ),
    case(
        "unnest-with-offset",
        "bigquery",
        ADV_BQ,
        "SELECT i.qty, o FROM d.t, UNNEST(items) AS i WITH OFFSET AS o",
        {"t.items": [(ELEMENT, "qty")]},
    ),
    case(
        "subscript-variants",
        "bigquery",
        ADV_BQ,
        "SELECT items[SAFE_OFFSET(0)].sku, items[ORDINAL(1)].qty FROM d.t",
        {"t.items": [(ELEMENT, "sku"), (ELEMENT, "qty")]},
    ),
    case(
        "union-of-two-paths",
        "bigquery",
        ADV_BQ,
        "SELECT s.a FROM d.t UNION ALL SELECT s.b.c FROM d.t",
        {"t.s": [("a",), ("b", "c")]},
    ),
    case(
        "lambda-over-an-array",
        "presto",
        ADV_PR,
        "SELECT transform(items, x -> x.qty) FROM t",
        {"t.items": [(ELEMENT, "qty")]},
    ),
    case(
        "unnest-with-ordinality",
        "presto",
        ADV_PR,
        "SELECT u.qty FROM t CROSS JOIN UNNEST(items) WITH ORDINALITY AS u(qty, sku, n)",
        {"t.items": [(ELEMENT, "qty")]},
    ),
    case(
        "unnest-alias-with-fewer-columns-than-fields",
        "presto",
        ADV_PR,
        "SELECT x FROM t CROSS JOIN UNNEST(items) AS u(x)",
        {"t.items": ITEM_LEAVES},
    ),
    case(
        "unnest-relation-name-as-a-row-value",
        "presto",
        ADV_PR,
        "SELECT u FROM t CROSS JOIN UNNEST(items) AS u(x)",
        {"t.items": ITEM_LEAVES},
    ),
    case(
        "cte-column-list-of-the-wrong-length",
        "presto",
        ADV_PR,
        "WITH x(q, r) AS (SELECT s FROM t) SELECT q.a FROM x",
        {"t.s": S_LEAVES},
    ),
    case(
        "star-over-a-name-that-is-two-tables",
        "bigquery",
        ADV_BQ,
        "SELECT * FROM d.other AS t, d.t",
        {"other.b": [("c",), ("e",)], "t.s": S_LEAVES},
    ),
    case(
        "whole-column-through-a-name-that-is-two-tables",
        "bigquery",
        ADV_BQ,
        "SELECT TO_JSON_STRING(t.b), t.s.a FROM d.t, (SELECT t.b FROM d.other AS t)",
        {"other.b": [("c",), ("e",)], "t.s": [("a",)]},
    ),
    case(  # t.b.nope cannot be followed, and t is two tables that both have b
        "unfollowable-chain-through-a-name-that-is-two-tables",
        "bigquery",
        "CREATE TABLE d.t (id INT64, b STRUCT<c INT64>); "
        "CREATE TABLE d.other (id INT64, b STRUCT<c INT64, e STRING>)",
        "SELECT t.b.nope FROM d.other AS t, d.t",
        {"other.b": [("c",), ("e",)], "t.b": [("c",)]},
    ),
]


@pytest.mark.parametrize(("dialect_name", "ddl", "query", "reads"), ADVERSARIAL)
def test_a_reference_that_is_hard_to_follow_never_narrows_below_what_the_query_reads(
    dialect_name: str, ddl: str, query: str, reads: dict[str, list[tuple[str, ...]]]
) -> None:
    assert_reads(dialect_name, ddl, query, reads)


def test_a_narrowing_that_is_safe_is_kept_beside_the_adversarial_cases() -> None:
    """The fallbacks must not widen what is understood: a field read through an alias, a
    correlated subquery or a self-join is still narrow."""
    scopes = read_scopes(
        "bigquery",
        ADV_BQ,
        "SELECT a.s.a, b.s.b.c FROM d.t AS a JOIN d.t AS b ON a.id = b.id",
    )
    assert describe(scopes["t.s"]) == [".a", ".b.c"]
    scopes = read_scopes(
        "bigquery",
        ADV_BQ,
        "SELECT id FROM d.t AS o WHERE EXISTS (SELECT 1 FROM UNNEST(o.items) AS i WHERE i.qty > 1)",
    )
    assert describe(scopes["t.items"]) == ["(column) (array only)", "[*].qty"]
    scopes = read_scopes("bigquery", ADV_BQ, "SELECT i.qty FROM d.t, UNNEST(items) AS i")
    assert "t.labels" not in scopes and not in_scope((ELEMENT, "sku"), scopes["t.items"])
