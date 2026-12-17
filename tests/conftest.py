"""How the suite is split between workers under ``pytest -n <workers> --dist loadgroup``, and the
skip of tests that need the bundled PostgreSQL server when the suite runs as root."""

import os
from collections.abc import Generator

import pytest

from isitright.packs.sql.postgres_server import PostgresAsRootError

ROOT_SKIP = "the bundled PostgreSQL server does not run as root; run the tests as another user"

# Every refusal is counted where it is made: native verification catches it and turns it into a
# note, so a test that needed the server then fails on an assertion, not on the refusal itself.
_REFUSALS = [0]
_refusal_init = PostgresAsRootError.__init__


def _counted_refusal(self: PostgresAsRootError, *args: object) -> None:
    _REFUSALS[0] += 1
    _refusal_init(self, *args)


PostgresAsRootError.__init__ = _counted_refusal  # type: ignore[method-assign]


def _refused_as_root(error: BaseException | None) -> bool:
    """The test failed because the server refused root, directly or as the cause of the error."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, PostgresAsRootError):
            return True
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return False


def _running_as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _skip_if_refused_as_root(as_root: bool | None = None) -> Generator[None, object, object]:
    """As root, a test (or its setup) that fails after the server refused root during it is
    skipped. Whether the process runs as root is read before the test starts, so a test that
    creates the error itself, or pretends to be root, keeps its own failures."""
    root = _running_as_root() if as_root is None else as_root
    before = _REFUSALS[0]
    try:
        return (yield)
    except Exception as error:
        if root and (_refused_as_root(error) or _REFUSALS[0] > before):
            pytest.skip(ROOT_SKIP)
        raise


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, object, object]:
    return (yield from _skip_if_refused_as_root())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, object, object]:
    return (yield from _skip_if_refused_as_root())


# Each file runs on one worker, so a module's costly fixtures are built once. Tests in the files
# below can start a disposable PostgreSQL server; several servers starting at once make a start
# fail now and then, so they share one group and run one after another.
_STARTS_POSTGRES = frozenset(
    {
        "test_api.py",
        "test_candidate_errors.py",
        "test_cross_engine_generation.py",
        "test_examples.py",
        "test_multitable_postgres.py",
        "test_postgres_core.py",
        "test_postgres_query_expansion.py",
        "test_postgres_timeout.py",
        "test_postgres_types_expansion.py",
        "test_postgres_v02.py",
        "test_sql_boundary_hints.py",
        "test_sql_native_verification.py",
        "test_state_loader.py",
        "test_warehouse_cli.py",
    }
)


@pytest.hookimpl(tryfirst=True)  # before xdist reads the groups
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.pluginmanager.hasplugin("xdist"):
        return
    for item in items:
        group = "postgres" if item.path.name in _STARTS_POSTGRES else item.path.name
        item.add_marker(pytest.mark.xdist_group(group))
