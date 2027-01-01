"""Ticket #498 — a user opts their own uploads into automatic scrubbing.

Seam: the HTTP API. The setting is per user, off by default, and on either
until a date or with no end date. Ingest reads the uploader's setting when a
sample is created and records the answer on the sample, so a later change to
the setting moves no sample in or out of the queue.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from test_ingest_register import _base_metadata, _cleanup_sample

from backend.database import execute_query, execute_write

SETTING = "/api/v1/users/me/auto-scrub"
TOMORROW = (date.today() + timedelta(days=1)).isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


@pytest.fixture(autouse=True)
def _setting_off_afterwards():
    yield
    execute_write("UPDATE users SET auto_scrub = FALSE, auto_scrub_until = NULL RETURNING id")


async def _me(client) -> int:
    return (await client.get("/api/v1/users/me")).json()["data"]["id"]


@pytest.mark.asyncio
async def test_off_by_default(client):
    resp = await client.get(SETTING)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"enabled": False, "until": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("until", [None, TOMORROW, date.today().isoformat()])
async def test_on_with_or_without_an_end_date(client, until):
    resp = await client.put(SETTING, json={"enabled": True, "until": until})
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"] == {"enabled": True, "until": until}
    assert (await client.get(SETTING)).json()["data"] == {"enabled": True, "until": until}


@pytest.mark.asyncio
async def test_turning_it_off_drops_the_end_date(client):
    await client.put(SETTING, json={"enabled": True, "until": TOMORROW})
    resp = await client.put(SETTING, json={"enabled": False, "until": TOMORROW})
    assert resp.json()["data"] == {"enabled": False, "until": None}


@pytest.mark.asyncio
async def test_an_end_date_in_the_past_is_refused(client):
    resp = await client.put(SETTING, json={"enabled": True, "until": YESTERDAY})
    assert resp.status_code == 422, resp.text
    assert (await client.get(SETTING)).json()["data"]["enabled"] is False


@pytest.mark.asyncio
async def test_a_setting_whose_end_date_has_passed_reads_as_off(client):
    me = await _me(client)
    execute_write(
        "UPDATE users SET auto_scrub = TRUE, auto_scrub_until = :d WHERE id = :id RETURNING id",
        {"d": YESTERDAY, "id": me},
    )
    assert (await client.get(SETTING)).json()["data"] == {"enabled": False, "until": None}


@pytest.mark.asyncio
async def test_the_change_is_audited(client):
    me = await _me(client)
    last = execute_query("SELECT COALESCE(max(id), 0) AS id FROM audit_log")[0]["id"]
    resp = await client.put(SETTING, json={"enabled": True, "until": None})
    assert resp.status_code == 200, resp.text
    rows = execute_query(
        "SELECT before_state, after_state FROM audit_log "
        "WHERE action = 'SET_AUTO_SCRUB' AND actor_id = :me AND id > :last",
        {"me": me, "last": last},
    )
    assert rows == [
        {
            "before_state": {"enabled": False, "until": None},
            "after_state": {"enabled": True, "until": None},
        }
    ]


# ── the mark an upload leaves on its sample ──────────────────────────────────


@pytest.fixture
def register(client, tmp_path):
    """Register one sample with one read file, and return its row."""
    made: list[str] = []

    async def go(suffix: str = ".fastq", **metadata) -> dict:
        sample_id = f"AS-{uuid.uuid4().hex[:8]}"
        made.append(sample_id)
        reads = tmp_path / f"{sample_id}{suffix}"
        reads.write_bytes(f"@{sample_id}\nACGT\n+\nIIII\n".encode() * 50)
        resp = await client.post(
            "/api/v1/ingest/register",
            json={
                "sample_metadata": _base_metadata(sample_id) | metadata,
                "files": [{"role": "R1", "uri": f"file://{reads}"}],
            },
        )
        assert resp.status_code == 201, resp.text
        return execute_query(
            "SELECT scrub_status, auto_scrub_status, auto_scrub_by_id FROM samples "
            "WHERE sample_id = :s",
            {"s": sample_id},
        )[0]

    yield go
    for sample_id in made:
        _cleanup_sample(sample_id)


@pytest.mark.asyncio
async def test_an_upload_with_the_setting_on_is_queued_for_its_uploader(client, register):
    await client.put(SETTING, json={"enabled": True, "until": None})
    row = await register()
    assert row == {
        "scrub_status": "PENDING",
        "auto_scrub_status": "QUEUED",
        "auto_scrub_by_id": await _me(client),
    }


@pytest.mark.asyncio
async def test_an_upload_with_the_setting_off_is_not_queued(register):
    row = await register()
    assert (row["auto_scrub_status"], row["auto_scrub_by_id"]) == (None, None)


@pytest.mark.asyncio
async def test_an_upload_after_the_end_date_is_not_queued(client, register):
    execute_write(
        "UPDATE users SET auto_scrub = TRUE, auto_scrub_until = :d WHERE id = :id RETURNING id",
        {"d": YESTERDAY, "id": await _me(client)},
    )
    assert (await register())["auto_scrub_status"] is None


@pytest.mark.asyncio
async def test_a_client_cannot_queue_its_own_sample(register):
    """The mark is the platform's record of the uploader's setting, not metadata."""
    row = await register(auto_scrub_status="QUEUED", auto_scrub_by_id=1)
    assert (row["auto_scrub_status"], row["auto_scrub_by_id"]) == (None, None)


@pytest.mark.asyncio
async def test_turning_the_setting_off_leaves_a_queued_sample_queued(client, register):
    await client.put(SETTING, json={"enabled": True, "until": None})
    await register()
    await client.put(SETTING, json={"enabled": False, "until": None})
    assert execute_query(
        "SELECT count(*) AS n FROM samples WHERE auto_scrub_status = 'QUEUED' "
        "AND sample_id LIKE 'AS-%'"
    ) == [{"n": 1}]


@pytest.mark.asyncio
async def test_turning_the_setting_on_queues_nothing_already_uploaded(client, register):
    await register()
    await client.put(SETTING, json={"enabled": True, "until": None})
    assert execute_query(
        "SELECT count(*) AS n FROM samples WHERE auto_scrub_status IS NOT NULL "
        "AND sample_id LIKE 'AS-%'"
    ) == [{"n": 0}]
