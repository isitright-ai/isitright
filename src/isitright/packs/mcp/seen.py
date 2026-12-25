"""Which records a tool's response showed.

A record is an object anywhere in the response that carries its collection's key field and only
fields that collection declares. The fields it shows are those the tool declares it `exposes`. A
reference to a record (``order_id`` on a payment) is not a showing of it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from isitright.core.entities import CollectionSpec
from isitright.core.spec import WorldSpec


class CannotTell(ValueError):
    """A response may or may not have shown the record."""


def shown_fields(
    spec: WorldSpec, tool: str, response: Any, collection: str, key: Any
) -> frozenset[str] | None:
    """The fields of ``collection[key]`` that ``response``, returned by ``tool``, showed; None
    when it did not show the record. Raises `CannotTell` when that cannot be decided."""
    exposed: dict[str, set[str]] = {}
    for declared in spec.tools:
        if declared.name == tool:
            for path in declared.exposes:
                name, _, field = path.partition(".")
                exposed.setdefault(name, set()).add(field)
    if collection not in exposed:
        return None
    what = f"{collection}[{key!r}]"
    if not isinstance(response, dict | list):
        raise CannotTell(f"cannot tell whether {tool}'s response shows {what}: it names no record")
    collections = {name: spec.schema.collection(name) for name in exposed}
    wanted = collections[collection]
    shown: set[str] | None = None
    for found in _objects(response):
        if wanted.key not in found or not _same(found[wanted.key], key):
            continue
        fits = [name for name, declared in collections.items() if _fits(found, declared)]
        if fits == [collection]:
            shown = (shown or set()) | (set(found) & exposed[collection])
        elif not fits or collection in fits:
            raise CannotTell(
                f"cannot tell whether {tool}'s response shows {what}: an object with that key "
                + ("fits no collection" if not fits else f"fits {' and '.join(fits)}")
            )
    return None if shown is None else frozenset(shown)


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item)


def _fits(found: dict[str, Any], collection: CollectionSpec) -> bool:
    declared = {f.name for f in collection.fields} | {e.name for e in collection.embedded}
    return collection.key in found and set(found) <= declared


def _same(first: Any, second: Any) -> bool:
    return bool(first == second) and isinstance(first, bool) == isinstance(second, bool)
