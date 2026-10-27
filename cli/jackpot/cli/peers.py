"""
jackpot.cli.peers
~~~~~~~~~~~~~~~~~
``jackpot peers`` command group — manage federation peers.

Thin shell over the existing ``/api/v1/federation/instances`` endpoints,
which require the ``federation:configure_peer`` capability server-side.
"""

from __future__ import annotations

from typing import NoReturn

import click

from jackpot.cli.config import get_client_credentials
from jackpot.core.client import JACKPOTClient

INSTANCES = "/api/v1/federation/instances"


def _client() -> JACKPOTClient:
    api_url, token = get_client_credentials()
    return JACKPOTClient(api_url=api_url, token=token)


def _fail(action: str, exc: Exception) -> NoReturn:
    click.echo(f"{action} failed: {exc}", err=True)
    raise SystemExit(2) from exc


@click.group()
def peers() -> None:
    """Manage federation peers."""


@peers.command("list")
def peers_list() -> None:
    """List registered federation peers."""
    try:
        body = _client().get(INSTANCES)
    except Exception as exc:
        _fail("peers list", exc)
    rows = body if isinstance(body, list) else body.get("data", [])
    if not rows:
        click.echo("No peers registered.")
    # Plain lines, not a table: rich clips long names at narrow widths.
    for r in rows:
        state = "enabled" if r["federation_enabled"] else "disabled"
        click.echo(f"{r['name']}  {r['role']}  {state}  {r['transport_type']}  {r['base_url']}")


@peers.command("add")
@click.option("--name", required=True, help="Human-readable peer name.")
@click.option("--base-url", required=True, help="Root https URL of the partner's JACKPOT API.")
@click.option(
    "--api-key-secret-name",
    "api_key_secret_name",
    required=True,
    help="NAME of the secret holding the federation key (never the key itself).",
)
@click.option("--role", required=True, type=click.Choice(["HUB", "SPOKE", "PEER"]))
@click.option(
    "--enable",
    is_flag=True,
    help="Activate federation with this peer now. Off by default, like the API.",
)
def peers_add(name: str, base_url: str, api_key_secret_name: str, role: str, enable: bool) -> None:
    """Register a federation peer."""
    try:
        _client().post(
            INSTANCES,
            json={
                "name": name,
                "base_url": base_url,
                "role": role,
                "api_key_secret_name": api_key_secret_name,
                "federation_enabled": enable,
            },
        )
    except Exception as exc:
        _fail("peers add", exc)
    state = "enabled" if enable else "disabled"
    click.echo(f"Registered peer {name} ({state}).")
