# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""B-FEDERATION-PEERS-CLI: ``jackpot peers`` CLI command tests.

Same shape as test_submissions_cli.py: the CLI is a thin shell over the HTTP
client, so we stub ``JACKPOTClient`` and assert on the URL/method/body sent
plus what the operator sees. Peer registration itself is the existing
``/api/v1/federation/instances`` endpoint; no backend change here.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from jackpot.cli.main import cli

INSTANCES = "/api/v1/federation/instances"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def client(monkeypatch):
    """Stub credentials and swap the HTTP client; yields the fake client."""
    from jackpot.cli import peers as peers_mod

    monkeypatch.setattr(peers_mod, "get_client_credentials", lambda: ("http://test", "tok"))
    fake = MagicMock()
    with patch("jackpot.cli.peers.JACKPOTClient", return_value=fake):
        yield fake


def test_list_shows_each_registered_peer(runner, client):
    client.get.return_value = [
        {
            "name": "State Public Health Lab",
            "base_url": "https://phl.example.org/",
            "role": "HUB",
            "federation_enabled": True,
            "transport_type": "HTTPS",
        },
        {
            "name": "Rural Clinic",
            "base_url": "https://clinic.example.org/",
            "role": "SPOKE",
            "federation_enabled": False,
            "transport_type": "HTTPS",
        },
    ]

    result = runner.invoke(cli, ["peers", "list"])

    assert result.exit_code == 0, result.output
    client.get.assert_called_once_with(INSTANCES)
    assert "State Public Health Lab" in result.output
    assert "Rural Clinic" in result.output


def test_add_registers_a_peer_disabled_unless_asked(runner, client):
    client.post.return_value = {"id": "p1", "name": "Rural Clinic", "federation_enabled": False}

    result = runner.invoke(
        cli,
        [
            "peers", "add",
            "--name", "Rural Clinic",
            "--base-url", "https://clinic.example.org",
            "--api-key-secret-name", "federation-key-rural-clinic",
            "--role", "SPOKE",
        ],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    client.post.assert_called_once_with(
        INSTANCES,
        json={
            "name": "Rural Clinic",
            "base_url": "https://clinic.example.org",
            "role": "SPOKE",
            "api_key_secret_name": "federation-key-rural-clinic",  # pragma: allowlist secret
            "federation_enabled": False,
        },
    )
    assert "Rural Clinic" in result.output
    assert "disabled" in result.output


def test_add_reports_a_duplicate_name_without_a_traceback(runner, client):
    from jackpot.core.exceptions import ConflictError

    client.post.side_effect = ConflictError(
        "Federated instance 'Rural Clinic' is already registered."
    )

    result = runner.invoke(
        cli,
        ["peers", "add", "--name", "Rural Clinic", "--base-url", "https://c.example.org",
         "--api-key-secret-name", "k", "--role", "SPOKE"],
    )  # fmt: skip

    assert result.exit_code == 2
    assert "already registered" in result.output
    assert "Traceback" not in result.output


def test_list_without_the_capability_is_a_clean_error(runner, client):
    from jackpot.core.exceptions import AuthError

    client.get.side_effect = AuthError("Missing capability federation:configure_peer")

    result = runner.invoke(cli, ["peers", "list"])

    assert result.exit_code == 2
    assert "federation:configure_peer" in result.output
    assert "Traceback" not in result.output


def test_add_with_enable_sends_federation_enabled_true(runner, client):
    client.post.return_value = {}

    result = runner.invoke(
        cli,
        ["peers", "add", "--name", "Hub", "--base-url", "https://h.example.org",
         "--api-key-secret-name", "k", "--role", "HUB", "--enable"],
    )  # fmt: skip

    assert result.exit_code == 0, result.output
    assert client.post.call_args.kwargs["json"]["federation_enabled"] is True
    assert "enabled" in result.output
    assert "disabled" not in result.output


def test_list_says_so_when_there_are_no_peers(runner, client):
    client.get.return_value = []

    result = runner.invoke(cli, ["peers", "list"])

    assert result.exit_code == 0
    assert "No peers registered." in result.output


def test_an_unreachable_api_is_a_clean_error(runner, client):
    import httpx

    client.get.side_effect = httpx.ConnectError("connection refused")

    result = runner.invoke(cli, ["peers", "list"])

    assert result.exit_code == 2
    assert "connection refused" in result.output
    assert "Traceback" not in result.output
