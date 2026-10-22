# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""TEST_DATABASE_URL points the suite at a database it did not start.

CI already runs a `services: postgres` container and sets DATABASE_URL for it,
so the testcontainers Postgres the fixtures start is a second database nobody
reads. The variable lets that job, and a developer with a local Postgres, skip
it.

The whole value is in NOT starting Docker, which is invisible from a passing
test: a resolver that reads the variable and starts the container anyway would
satisfy every obvious assertion. So the tests below assert the negative (the
container fixture is never resolved) and pin the fixture's signature, which is
the only thing that makes the negative structurally true.
"""

from __future__ import annotations

import inspect
import os

import pytest
from sqlalchemy import create_engine, text


@pytest.fixture(scope="session", autouse=True)
def initialize_test_db():
    """No database here. Overrides the root autouse fixture, which would
    otherwise start the very container these tests exist to avoid."""
    yield


@pytest.fixture(autouse=True)
def override_settings():
    """Same reason: it depends on test_db_url."""
    yield


class _Request:
    """A request that records every fixture it is asked to resolve.

    Resolving `postgres_container` is what starts Docker, so the recorder
    raises rather than returning a stub -- a stub would let a resolver that
    reaches for the container look identical to one that does not.
    """

    def __init__(self) -> None:
        self.asked: list[str] = []

    def getfixturevalue(self, name: str):
        self.asked.append(name)
        raise AssertionError(f"resolved {name!r}; that starts Docker")


class _ContainerRequest(_Request):
    """Resolves `postgres_container` to a stub instead of refusing."""

    def getfixturevalue(self, name: str):
        self.asked.append(name)
        assert name == "postgres_container"
        return _StubContainer()


class _StubContainer:
    def get_connection_url(self) -> str:
        return "postgresql://container/url"


def test_the_env_var_wins_and_the_container_is_never_resolved(test_db_url_internals, monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://outside/jackpot_test")
    request = _Request()
    assert test_db_url_internals.resolve(request) == "postgresql://outside/jackpot_test"
    assert request.asked == [], "the env path must not touch any container fixture"


def test_without_the_env_var_the_container_is_resolved(test_db_url_internals, monkeypatch):
    """Canary for the test above.

    Without this, a resolver that ignored `postgres_container` entirely -- and
    so could never run a test against a database at all -- would pass the
    negative assertion for the wrong reason.
    """
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    request = _ContainerRequest()
    assert test_db_url_internals.resolve(request) == "postgresql://container/url"
    assert request.asked == ["postgres_container"]


def test_an_empty_env_var_is_treated_as_unset(test_db_url_internals, monkeypatch):
    """`TEST_DATABASE_URL=` in a CI matrix means "not set here", not "connect
    to nowhere". Falling back to the container is the safe direction."""
    monkeypatch.setenv("TEST_DATABASE_URL", "")
    request = _ContainerRequest()
    assert test_db_url_internals.resolve(request) == "postgresql://container/url"


class TestPerWorkerDatabase:
    """Under `-n auto` every worker is its own pytest session.

    On the container path that was already safe: each worker starts its own
    PostgresContainer. On the env-var path it is not -- one URL, N sessions,
    and `initialize_test_db` is session-scoped, so N workers run `alembic
    upgrade head` against the same database and then share its rows. Nothing
    fails loudly; tests just start seeing each other's data.
    """

    def test_a_worker_gets_its_own_database_on_the_env_var_path(self, test_db_url_internals):
        # Credentials in the URL on purpose: the split has to land on the last
        # slash, not the one in `postgresql://`.
        env = "postgresql://jackpot:pw@localhost:5432/jackpot_test"  # pragma: allowlist secret
        assert (
            test_db_url_internals.worker_url(env, "gw3", env)
            == "postgresql://jackpot:pw@localhost:5432/jackpot_test_gw3"  # pragma: allowlist secret
        )

    def test_the_container_path_is_left_alone(self, test_db_url_internals):
        """Each worker already has a server of its own there, so deriving a
        second database on it would be work for nothing -- and the resolved URL
        points at a container this function has no business creating in."""
        assert test_db_url_internals.worker_url("postgresql://container/test", "gw0", None) is None
        assert test_db_url_internals.worker_url("postgresql://container/test", "gw0", "") is None

    def test_a_single_process_run_uses_the_database_it_was_given(self, test_db_url_internals):
        """No xdist, no worker, nothing to separate. Deriving a database here
        would mean the URL the operator handed over is never the one used."""
        assert (
            test_db_url_internals.worker_url(
                "postgresql://host/jackpot_test",
                "master",
                "postgresql://host/jackpot_test",
            )
            is None
        )

    def test_a_long_name_stays_inside_the_identifier_limit(self, test_db_url_internals):
        """Postgres truncates identifiers at 63 bytes silently. Two workers
        whose names truncate to the same thing share a database again, which is
        the exact failure this function exists to prevent -- so the suffix is
        what survives the truncation, not the prefix."""
        base = "jackpot_test_" + "x" * 60
        env = f"postgresql://host/{base}"
        urls = {test_db_url_internals.worker_url(env, f"gw{n}", env) for n in range(12)}
        assert len(urls) == 12
        for url in urls:
            name = url.rsplit("/", 1)[1]
            assert len(name) <= 63, name

    def test_create_and_drop_actually_work_on_a_real_server(self, test_db_url_internals):
        """Canary (Critical Rule 74). Every test above asserts on a string, so
        all five pass while CREATE DATABASE raises and no worker ever gets a
        database. This one talks to a server or says why it did not."""
        env = os.environ.get("TEST_DATABASE_URL")
        if not env:
            pytest.skip(
                "no TEST_DATABASE_URL, so there is no server to create a "
                "worker database on; the CI job that sets it runs this"
            )
        url = test_db_url_internals.worker_url(env, "gwcanary", env)
        head, _, name = url.rpartition("/")

        def database_exists() -> bool:
            engine = create_engine(f"{head}/postgres")
            try:
                with engine.connect() as conn:
                    found = conn.execute(
                        text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
                    ).scalar()
            finally:
                engine.dispose()
            return found == 1

        test_db_url_internals.recreate(url)
        try:
            assert database_exists(), f"recreate left no database named {name!r}"
        finally:
            test_db_url_internals.drop(url)
        assert not database_exists(), "the worker database outlived its session"

    def test_a_url_with_no_database_name_is_refused(self, test_db_url_internals):
        """A trailing slash leaves the name empty, and `_gw0` is a valid
        identifier, so without this the suite would quietly create and run
        against a database the operator never named."""
        env = "postgresql://host/jackpot_test/"
        with pytest.raises(ValueError, match="plain database identifier"):
            test_db_url_internals.worker_url(env, "gw0", env)

    def test_create_and_drop_refuse_a_url_they_cannot_name_safely(self, test_db_url_internals):
        """Both interpolate the name into DDL, so each validates for itself.
        Trusting the caller to have gone through worker_url first is exactly
        the assumption that stops holding the day someone adds a third call
        site -- and no connection should be opened to find that out."""
        for fn in (test_db_url_internals.recreate, test_db_url_internals.drop):
            with pytest.raises(ValueError, match="plain database identifier"):
                fn("postgresql://host:5432")
            with pytest.raises(ValueError, match="plain database identifier"):
                fn("postgresql://host/db?sslmode=require")

    def test_a_name_that_is_not_a_plain_identifier_is_refused(self, test_db_url_internals):
        """The name is interpolated into CREATE DATABASE -- there is no
        parameter binding for an identifier. The env var is operator-supplied
        rather than hostile, but a refusal costs one line and a quoted
        injection costs the server."""
        env = 'postgresql://host/jackpot"; DROP SCHEMA public CASCADE; --'
        with pytest.raises(ValueError, match="plain database identifier"):
            test_db_url_internals.worker_url(env, "gw0", env)


def test_the_fixture_does_not_take_the_container_as_a_parameter(
    test_db_url_internals,
):
    """The guard, and the only structural one.

    A fixture declared `def test_db_url(postgres_container)` resolves the
    container before its body runs, so the env-var branch becomes dead code and
    Docker starts on every run. Every behavioural test above would still pass:
    they call the resolver directly and never see the fixture's signature. This
    is what fails if the guard is undone.
    """
    params = list(inspect.signature(test_db_url_internals.fixture).parameters)
    assert "postgres_container" not in params, (
        "test_db_url must resolve the container lazily through `request`, "
        f"not declare it as a parameter; got {params}"
    )
    assert params[0] == "request"
    assert "worker_id" in params, (
        "the per-worker database is chosen from worker_id; without it every "
        f"xdist worker shares one database again. Got {params}"
    )
