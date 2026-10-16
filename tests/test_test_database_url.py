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

import pytest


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
    assert params == ["request"], (
        "test_db_url must resolve the container lazily through `request`, "
        f"not declare it as a parameter; got {params}"
    )
