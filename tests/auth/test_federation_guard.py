# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""FED-E: X-JACKPOT-Federation-Key auth guard tests.

Covers the shared guard in ``backend.auth.guards``:

  * ``authenticate_federation_peer`` — header → instance row or None
  * ``require_federation_peer`` — same, but raises 401 on failure

End-to-end peer-to-peer auth is also exercised by
``tests/test_federation_router_api.py``; these tests pin the guard's
contract directly so changes to it surface independently of the router.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.requests import Request

from backend.auth.guards import (
    FEDERATION_KEY_HEADER,
    authenticate_federation_peer,
    require_federation_peer,
)
from backend.credentials import _reset_backend, _set_backend
from backend.credentials.test_helpers import InMemoryBackend
from backend.database import execute_write

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_request(headers: dict[str, str] | None = None) -> Request:
    """Construct a minimal Starlette Request from header dict."""
    header_list = [
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/federation/push",
        "headers": header_list,
        "query_string": b"",
    }
    request = Request(scope)
    # Starlette caches headers lazily; force materialisation so the dict
    # mirrors what the guard reads.
    assert isinstance(request.headers, Headers)
    return request


def _register_instance(
    *,
    name: str,
    api_key_secret_name: str,
    federation_enabled: bool = True,
) -> dict:
    rows = execute_write(
        """
        INSERT INTO federated_instances
            (name, base_url, role, federation_enabled,
             min_sharing_level_for_federation, api_key_secret_name)
        VALUES
            (:name, :base_url, CAST('peer' AS federation_role),
             :enabled, 'DISCOVERABLE', :secret_name)
        RETURNING *
        """,
        {
            "name": name,
            "base_url": f"https://{name}.example.test/",
            "enabled": federation_enabled,
            "secret_name": api_key_secret_name,
        },
    )
    return rows[0]


def _cleanup_instances() -> None:
    execute_write("DELETE FROM federated_instances")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fed_credentials():
    backend = InMemoryBackend()
    _set_backend(backend)
    yield backend
    _reset_backend()


@pytest.fixture(autouse=True)
def _isolate_instances():
    _cleanup_instances()
    yield
    _cleanup_instances()


# ---------------------------------------------------------------------------
# authenticate_federation_peer
# ---------------------------------------------------------------------------


def test_authenticate_returns_row_for_valid_key(fed_credentials):
    fed_credentials.set("fed/peer/key", "peer-secret")
    peer = _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "peer-secret"})
    row = authenticate_federation_peer(request)

    assert row is not None
    assert row["id"] == peer["id"]
    assert row["name"] == "peer"


def test_authenticate_returns_none_when_header_missing(fed_credentials):
    fed_credentials.set("fed/peer/key", "peer-secret")
    _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({})
    assert authenticate_federation_peer(request) is None


def test_authenticate_returns_none_for_wrong_key(fed_credentials):
    fed_credentials.set("fed/peer/key", "peer-secret")
    _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "wrong-secret"})
    assert authenticate_federation_peer(request) is None


def test_authenticate_skips_disabled_instances(fed_credentials):
    """A disabled partner cannot authenticate even with the correct key."""
    fed_credentials.set("fed/peer/key", "peer-secret")
    _register_instance(
        name="peer",
        api_key_secret_name="fed/peer/key",
        federation_enabled=False,
    )

    request = _build_request({FEDERATION_KEY_HEADER: "peer-secret"})
    assert authenticate_federation_peer(request) is None


def test_authenticate_skips_instances_with_missing_secret(fed_credentials):
    """A row pointing at a non-existent secret is skipped, not crashed on."""
    _register_instance(name="orphan", api_key_secret_name="fed/orphan/missing")

    request = _build_request({FEDERATION_KEY_HEADER: "any-value"})
    assert authenticate_federation_peer(request) is None


def test_authenticate_matches_correct_instance_among_many(fed_credentials):
    """With multiple enabled partners, the matching row is returned."""
    fed_credentials.set("fed/a/key", "a-secret")
    fed_credentials.set("fed/b/key", "b-secret")
    fed_credentials.set("fed/c/key", "c-secret")
    _register_instance(name="a", api_key_secret_name="fed/a/key")
    b_peer = _register_instance(name="b", api_key_secret_name="fed/b/key")
    _register_instance(name="c", api_key_secret_name="fed/c/key")

    request = _build_request({FEDERATION_KEY_HEADER: "b-secret"})
    row = authenticate_federation_peer(request)

    assert row is not None
    assert row["id"] == b_peer["id"]
    assert row["name"] == "b"


@pytest.mark.parametrize("stored_secret", ["", "\n", "   "])
def test_authenticate_rejects_whitespace_header_against_blank_secret(
    fed_credentials, stored_secret
):
    """A stored secret that strips to "" must never match. See guards.py.

    Blank values reach the guard from FileBackend (YAML ``key: ""``) and
    from a GCP secret with an empty payload; EnvVarBackend cannot produce
    one -- it treats a blank env var as not-set.
    """
    fed_credentials.set("fed/peer/key", stored_secret)
    _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "   "})
    assert authenticate_federation_peer(request) is None


def test_authenticate_still_matches_a_secret_stored_with_a_trailing_newline(
    fed_credentials,
):
    """Pins the trailing-newline tolerance the blank-secret guard sits on.

    Dropping ``expected.strip()`` while keeping ``if not expected`` still
    passes the test above and silently locks out every peer whose secret
    was stored with a trailing newline. This is the test that goes red.
    """
    fed_credentials.set("fed/peer/key", "peer-secret\n")
    peer = _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "peer-secret"})
    row = authenticate_federation_peer(request)

    assert row is not None
    assert row["id"] == peer["id"]


# ---------------------------------------------------------------------------
# require_federation_peer
# ---------------------------------------------------------------------------


def test_require_returns_row_on_match(fed_credentials):
    fed_credentials.set("fed/peer/key", "peer-secret")
    peer = _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "peer-secret"})
    row = require_federation_peer(request)

    assert row["id"] == peer["id"]


def test_require_raises_401_when_header_missing(fed_credentials):
    request = _build_request({})

    with pytest.raises(HTTPException) as exc_info:
        require_federation_peer(request)

    assert exc_info.value.status_code == 401
    assert "federation key" in exc_info.value.detail.lower()


def test_require_raises_401_for_wrong_key(fed_credentials):
    fed_credentials.set("fed/peer/key", "peer-secret")
    _register_instance(name="peer", api_key_secret_name="fed/peer/key")

    request = _build_request({FEDERATION_KEY_HEADER: "wrong-secret"})

    with pytest.raises(HTTPException) as exc_info:
        require_federation_peer(request)

    assert exc_info.value.status_code == 401


# ---------------------------------------------------------------------------
# A blank key is refused before anything is looked up
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("header", ["   ", "\t", " \t \n "], ids=["spaces", "tab", "mixed"])
def test_whitespace_only_key_performs_no_lookups(monkeypatch, header):
    """A header of whitespace must not reach the database or the secrets.

    It used to: the emptiness check ran before the strip, so a whitespace-only
    header was truthy, selected every enabled instance, and paid a
    credentials.get() per row before each comparison failed. The duration of
    that work leaks the enabled-instance count to anyone who can send spaces.
    Counting the lookups is the only way to observe the fix -- the return
    value was already None either way.
    """
    import backend.auth.guards as guards_module

    queries: list[str] = []
    secrets_fetched: list[str] = []

    def _no_query(sql, *args, **kwargs):
        queries.append(sql)
        return []

    monkeypatch.setattr(guards_module, "execute_query", _no_query)
    monkeypatch.setattr(
        guards_module.credentials,
        "get",
        lambda name, *a, **k: secrets_fetched.append(name) or "unused",
    )

    assert authenticate_federation_peer(_build_request({FEDERATION_KEY_HEADER: header})) is None
    assert queries == []
    assert secrets_fetched == []


def test_a_real_key_still_reaches_the_lookup(monkeypatch):
    """Canary for the test above: the counters do fire on the live path.

    Without this, deleting the query in authenticate_federation_peer entirely
    would leave test_whitespace_only_key_performs_no_lookups green.
    """
    import backend.auth.guards as guards_module

    queries: list[str] = []
    monkeypatch.setattr(
        guards_module,
        "execute_query",
        lambda sql, *a, **k: (queries.append(sql), [])[1],
    )

    request = _build_request({FEDERATION_KEY_HEADER: "a-real-key"})
    assert authenticate_federation_peer(request) is None
    assert len(queries) == 1
    assert "federated_instances" in queries[0]
