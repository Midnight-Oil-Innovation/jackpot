"""The pipelines page driven in a browser-like session against the real API (#455).

``AppTest`` runs the page script; the page's HTTP client is pointed at the
FastAPI app and the Postgres container, so response shapes are the real ones.
"""

from __future__ import annotations

import sys
import types
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from streamlit.runtime.scriptrunner_utils.script_run_context import ScriptRunContext
from streamlit.testing.v1 import AppTest
from test_pipelines_router_api import (
    SEED_PROJECT_ID,
    _cleanup_catalog_by_id,
    _cleanup_run,
    _cleanup_samples,
    _insert_catalog,
    _insert_sample,
    _switch_user,
    _unique,
)

from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.main import app
from frontend.lib import api as api_mod

PAGE = str(Path(__file__).resolve().parents[1] / "frontend" / "pages" / "pipelines.py")


@pytest.fixture
def page(monkeypatch, tmp_path):
    """The page as the instance admin, wired to the API in this process."""
    monkeypatch.setenv("JACKPOT_WORK_DIR", str(tmp_path))
    _switch_user("admin@example.org", monkeypatch)
    in_process = types.SimpleNamespace(
        Client=lambda **kw: TestClient(app), Timeout=httpx.Timeout, HTTPError=httpx.HTTPError
    )
    monkeypatch.setattr(api_mod, "httpx", in_process)
    monkeypatch.setattr(api_mod, "_default_client", None)
    # Another test may have left it bound to the Streamlit stub.
    monkeypatch.delitem(sys.modules, "frontend.components.badges", raising=False)
    yield lambda: AppTest.from_file(PAGE, default_timeout=60).run()
    get_settings.cache_clear()


@pytest.fixture
def inputs():
    """A catalog pipeline and two samples in the seed project."""
    prefix = _unique("PG")
    name = _unique("pg-pipeline")
    cat_id = _insert_catalog(pipeline_name=name)
    samples = [_insert_sample(f"{prefix}-{n}")["sample_id"] for n in ("A", "B")]
    yield types.SimpleNamespace(cat_id=cat_id, name=name, samples=samples)
    for row in execute_query(
        "SELECT run_id FROM pipeline_runs WHERE pipeline_catalog_id = :c", {"c": cat_id}
    ):
        _cleanup_run(row["run_id"])
    _cleanup_samples(prefix)
    _cleanup_catalog_by_id(cat_id)


def _add_run(inputs, status: str, log_tail: str | None = None) -> str:
    run_id = f"jp-{uuid.uuid4()}"
    execute_write(
        "INSERT INTO pipeline_runs (run_id, lab_id, project_id, launched_by_id, pipeline_name, "
        " pipeline_version, pipeline_catalog_id, sample_ids, status, log_tail) "
        "VALUES (:r, 1, :p, 1, :n, '1.0.0', :c, '{}', :s, :log)",
        {
            "r": run_id,
            "p": SEED_PROJECT_ID,
            "n": inputs.name,
            "c": inputs.cat_id,
            "s": status,
            "log": log_tail,
        },
    )
    return run_id


def _text(at: AppTest) -> str:
    kinds = (at.markdown, at.caption, at.code, at.text)
    return "\n".join(str(e.value) for kind in kinds for e in kind)


def test_launch_by_pipeline_name_and_picked_samples(page, inputs):
    at = page()
    at.selectbox(key="pl.pipeline").select(inputs.cat_id)
    for sample_id in inputs.samples:
        at.multiselect(key="pl.samples").select(sample_id)
    at.button(key="pl.launch").click().run()

    assert not at.exception
    (run,) = execute_query(
        "SELECT run_id, project_id, sample_ids FROM pipeline_runs WHERE pipeline_catalog_id = :c",
        {"c": inputs.cat_id},
    )
    assert run["project_id"] == SEED_PROJECT_ID
    assert len(run["sample_ids"]) == 2
    assert any(run["run_id"] in s.value for s in at.success)
    assert run["run_id"] in _text(at)  # and it is in the run list
    assert ">QUEUED<" in _text(at)


def test_failed_run_shows_its_log_tail(page, inputs):
    _add_run(inputs, "FAILED", "nextflow exited with code 1\nERROR ~ fastp: truncated read")

    at = page()

    assert not at.exception
    assert any("fastp: truncated read" in c.value for c in at.code)


def test_run_list_asks_the_browser_to_refresh_it(page, inputs, monkeypatch):
    """``auto_rerun`` is what the server sends to make a browser poll a fragment."""
    intervals = []
    send = ScriptRunContext.enqueue

    def spy(self, msg):
        if msg.HasField("auto_rerun"):
            intervals.append(msg.auto_rerun.interval)
        send(self, msg)

    monkeypatch.setattr(ScriptRunContext, "enqueue", spy)
    run_id = _add_run(inputs, "RUNNING")

    at = page()
    assert intervals == [5]

    # What the next tick shows once the run has finished.
    execute_write("UPDATE pipeline_runs SET status = 'COMPLETED' WHERE run_id = :r", {"r": run_id})
    at.selectbox(key="pl.monitor_rid").select(run_id).run()
    assert ">COMPLETED<" in _text(at)


def test_open_run_stays_open_when_another_run_appears(page, inputs):
    run_id = _add_run(inputs, "RUNNING")
    at = page()
    at.selectbox(key="pl.monitor_rid").select(run_id).run()

    _add_run(inputs, "QUEUED")
    at.run()

    assert not at.exception
    assert at.selectbox(key="pl.monitor_rid").value == run_id


def test_tasks_and_events_tabs_list_what_the_run_reported(page, inputs):
    run_id = _add_run(inputs, "RUNNING")
    execute_write(
        "INSERT INTO pipeline_tasks (run_id, task_id, task_name, status, cpus, memory_mb) "
        "VALUES (:r, 't-1', 'FASTP (sample A)', 'COMPLETED', 2, 4096)",
        {"r": run_id},
    )
    execute_write(
        "INSERT INTO pipeline_events (run_id, event_type, event_json) "
        "VALUES (:r, 'process_completed', '{}')",
        {"r": run_id},
    )

    at = page()
    at.selectbox(key="pl.monitor_rid").select(run_id).run()

    assert not at.exception
    assert "FASTP (sample A)" in _text(at)
    assert "cpus=2 mem=4096 MB" in _text(at)
    assert "process_completed" in _text(at)


def test_what_a_pipeline_reports_is_never_rendered_as_markup(page, inputs):
    run_id = _add_run(inputs, "RUNNING")
    name = "![a](http://attacker.test/n)"
    status = "<img src=x>[s](http://attacker.test/s)"
    execute_write(
        "INSERT INTO pipeline_tasks (run_id, task_id, task_name, status) "
        "VALUES (:r, '`[t](http://attacker.test/t)', :n, :s)",
        {"r": run_id, "n": name, "s": status},
    )
    execute_write(
        "INSERT INTO pipeline_events (run_id, event_type, event_json) VALUES (:r, :e, '{}')",
        {"r": run_id, "e": "[e](http://attacker.test/e)"},
    )

    at = page()
    at.selectbox(key="pl.monitor_rid").select(run_id).run()

    assert not at.exception
    rendered = "\n".join(e.value for kind in (at.markdown, at.caption) for e in kind)
    assert "<img" not in rendered
    assert "[s](" not in rendered
    assert "[t](" not in rendered
    assert "[e](" not in rendered
    assert "![a](" not in rendered
    plain = "\n".join(e.value for e in at.text)
    for url in ("attacker.test/n", "attacker.test/t", "attacker.test/e"):
        assert url in plain  # shown, as text
