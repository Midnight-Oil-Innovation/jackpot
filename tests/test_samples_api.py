import pytest
from jackpot_schema import schema_version

from backend.version import __version__


@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["project"] == "JACKPOT"


@pytest.mark.asyncio
async def test_health_reports_the_app_and_schema_versions_separately(client):
    """The two numbers move for different reasons, so they are two fields.

    Asserted against their sources rather than against literals: a test that
    pins "5.1.0" fails on the next release for no reason, and one that pins
    only the key names passes when both fields report the same wrong value.
    """
    body = (await client.get("/health")).json()
    assert body["app_version"] == __version__
    assert body["schema_version"] == schema_version()


@pytest.mark.asyncio
async def test_health_no_longer_reports_a_bare_version(client):
    """v5.1.0 removed `version` from /health -- the BREAKING CHANGE.

    A client that still reads `version` must fail loudly here, not silently
    read an alias. `/service-info` keeps its own `version` field; that one is
    GA4GH-required and is the app version by spec (tests/test_service_info.py).
    """
    assert "version" not in (await client.get("/health")).json()


@pytest.mark.asyncio
async def test_samples_stub_responds(client):
    resp = await client.get("/api/v1/samples/")
    # Stub returns 200 with not-implemented message
    assert resp.status_code == 200
