"""Shared test fixtures. pytest loads this file automatically.

A "fixture" is a ready-made object a test can ask for by name. These ones
give every test file the same synthetic data and a seeded temporary
database, built once per test run, so tests are fast and never touch your
real database in storage/.
"""

import pytest

from magnus_pulse.data.db import get_engine
from magnus_pulse.data.seed_synthetic import generate_synthetic_data, seed_database


@pytest.fixture(scope="session")
def data():
    return generate_synthetic_data()


@pytest.fixture(scope="session")
def db_url(tmp_path_factory, data):
    """URL of a fresh, seeded SQLite file in a temporary folder."""
    url = f"sqlite:///{tmp_path_factory.mktemp('db') / 'test.db'}"
    seed_database(get_engine(url), data)
    yield url
    get_engine(url).dispose()  # close connections when the tests are done
    get_engine(url, read_only=True).dispose()


@pytest.fixture(scope="session")
def write_engine(db_url):
    return get_engine(db_url)


@pytest.fixture(scope="session")
def read_engine(db_url):
    return get_engine(db_url, read_only=True)


@pytest.fixture(scope="module")
def scratch_db_url(tmp_path_factory, data):
    """A separate seeded DB per test file, for tests that write (e.g. to audit_log),
    so the shared `db_url` database stays exactly as seeded."""
    url = f"sqlite:///{tmp_path_factory.mktemp('scratch') / 'scratch.db'}"
    seed_database(get_engine(url), data)
    yield url
    get_engine(url).dispose()
    get_engine(url, read_only=True).dispose()
