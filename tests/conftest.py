"""How the suite is split between workers under ``pytest -n <workers> --dist loadgroup``, and the
skip of the tests that need the bundled PostgreSQL server when the suite runs as root."""

import os

import pytest

ROOT_SKIP = "the bundled PostgreSQL server does not run as root; run the tests as another user"


def running_as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def skip_bundled_postgres_as_root(items: list[pytest.Item], as_root: bool) -> None:
    """Skip, with the reason, every test marked ``bundled_postgres`` when running as root. A test
    that starts the server without the mark fails as root, which says the mark is missing."""
    if not as_root:
        return
    for item in items:
        if item.get_closest_marker("bundled_postgres") is not None:
            item.add_marker(pytest.mark.skip(reason=ROOT_SKIP))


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
    skip_bundled_postgres_as_root(items, running_as_root())
    if not config.pluginmanager.hasplugin("xdist"):
        return
    for item in items:
        group = "postgres" if item.path.name in _STARTS_POSTGRES else item.path.name
        item.add_marker(pytest.mark.xdist_group(group))
