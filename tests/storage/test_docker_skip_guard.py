# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""The storage suite says so when Docker is not there.

Without this the suite errored deep inside a container fixture, or -- worse
once a skip was added -- quietly reported nothing at all while every S3, MinIO
and GCS test went unrun. A green run that exercised no storage backend is the
failure these tests exist to prevent, so both halves are pinned: the reason
string a skip carries, and the summary line that counts them.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

STORAGE_PREFIX = "tests/storage/"


@pytest.fixture(scope="session", autouse=True)
def initialize_test_db():
    """No database and no container here -- overrides the root autouse
    fixture, which would start one for a test about not starting one."""
    yield


@pytest.fixture(autouse=True)
def override_settings():
    yield


def _report(nodeid: str, reason: str) -> SimpleNamespace:
    """A stand-in for a pytest skip report: nodeid plus longrepr triple."""
    return SimpleNamespace(nodeid=nodeid, longrepr=("f.py", 1, f"Skipped: {reason}"))


def test_the_prefix_the_summary_filters_on_matches_this_directory(request):
    """Canary (Critical Rule 74).

    The summary selects reports by nodeid prefix. Move or rename this
    directory and the filter matches nothing: no line, no count, and skips go
    silent again with every test below still green. This test is the only
    thing that notices.
    """
    assert request.node.nodeid.startswith(STORAGE_PREFIX)


def test_no_storage_skips_means_no_line(storage_skip_internals):
    """Nothing to report is not a report. A line reading "0 skipped" on every
    green run is noise, and noise is what stops being read."""
    assert storage_skip_internals.summary([]) is None


def test_skips_elsewhere_are_not_ours(storage_skip_internals):
    other = [_report("tests/crypto/test_x.py::test_y", "no reason of ours")]
    assert storage_skip_internals.summary(other) is None


def test_the_line_names_the_count_and_the_reason(storage_skip_internals):
    reports = [
        _report(f"{STORAGE_PREFIX}test_s3.py::test_{i}", "Docker is unreachable: boom")
        for i in range(3)
    ]
    line = storage_skip_internals.summary(reports)
    assert line is not None
    assert "3" in line
    assert "Docker is unreachable: boom" in line


def test_several_reasons_are_all_named(storage_skip_internals):
    """A partial outage -- MinIO up, fake-gcs port lost -- must not have one
    reason stand in for the other."""
    reports = [
        _report(f"{STORAGE_PREFIX}a.py::t", "first reason"),
        _report(f"{STORAGE_PREFIX}b.py::t", "second reason"),
    ]
    line = storage_skip_internals.summary(reports)
    assert "first reason" in line
    assert "second reason" in line


def test_a_reason_pytest_did_not_shape_as_a_triple_still_reports(
    storage_skip_internals,
):
    """A skip from an unexpected place must still be counted, not swallowed by
    an unpacking error in the thing whose job is to make skips visible."""
    odd = SimpleNamespace(nodeid=f"{STORAGE_PREFIX}c.py::t", longrepr="just a string")
    line = storage_skip_internals.summary([odd])
    assert line is not None
    assert "1" in line


def test_an_unreachable_docker_gives_an_actionable_reason(storage_skip_internals, monkeypatch):
    def boom():
        raise OSError("connect /var/run/docker.sock: no such file")

    monkeypatch.setattr(storage_skip_internals.module, "_ping_docker", boom)
    reason = storage_skip_internals.docker_reason()
    assert reason is not None
    assert "docker.sock" in reason, "the underlying error must survive"
    assert "DOCKER_HOST" in reason, "the reason must say what to do about it"


def test_a_reachable_docker_gives_no_reason(storage_skip_internals, monkeypatch):
    """Canary for the test above: a reason-producer that always produces one
    would skip the whole storage suite forever and still pass it."""
    monkeypatch.setattr(storage_skip_internals.module, "_ping_docker", lambda: None)
    assert storage_skip_internals.docker_reason() is None
