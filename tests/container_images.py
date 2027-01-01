# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""The container images the test suite pulls, defined once.

CI pre-pulls these with retries before running pytest, because testcontainers
otherwise pulls them lazily mid-run, where a registry hiccup fails the whole
job with a traceback that has nothing to do with the diff. Two incidents in one
week prompted it, and they are not the same kind: a namespace withdrawal, which
no retry can help, and a transient 404 on a tag that had worked an hour
earlier, which is the class retries do fix. The registry history of the MinIO
image is on the MINIO constant below and told once, there.

The workflow reads this file by running it (`python tests/container_images.py`)
rather than repeating the names, so the pre-pull list cannot drift away from
what the fixtures actually start. A second copy would fail silently — the tests
would still pass, just without the retry protection, and nobody would notice
until a registry blip reddened an unrelated PR.
"""

from __future__ import annotations

import platform
import re
from pathlib import Path

from testcontainers.core.config import testcontainers_config

# MinIO moved off Docker Hub (#232), then quay.io stopped serving anonymous
# pulls too and no public image of the community edition remained
# (B-CI-MINIO-IMAGE-GONE). This is the same release built from source by
# .github/workflows/mirror-objectstore.yml, pinned by digest so the pull is
# not a trust-the-tag operation against a registry anyone in the org can push
# to. Replacing MinIO altogether is B-INFRA-OBJSTORE-1.
#
# RELEASE.2025-10-15T17-29-55Z is the LAST community-edition tag: MinIO stopped
# tagging the AGPL source after it, so this pin cannot be moved forward to pick
# up a fix. Seven advisories against it are unfixed in any community release,
# which deptrust reports as `block` -- waived for CI and local dev only, with
# the GHSA ids and the reasoning in docs/dockerfile_strategy.md. Nothing an
# operator runs may use this image; that is what B-INFRA-OBJSTORE-1 resolves.
MINIO = (
    "ghcr.io/midnight-oil-innovation/minio"
    "@sha256:5c5c3ed732efe2cdfb4e1b7ac19a0a1486935e6405647fff4db5323ae8c51bfd"
)

# Third-party personal namespace — same class of withdrawal risk as minio/minio
# had, with no mirror to move to if it happens.
FAKE_GCS = "fsouza/fake-gcs-server:1.49.2"

POSTGRES = "postgres:16"

# testcontainers starts a ryuk reaper alongside *every* container unless
# TESTCONTAINERS_RYUK_DISABLED is set. Nothing in this repo sets it and the
# library default is False, so CI pulls this too — lazily, mid-run, from Docker
# Hub, which is the registry whose namespace withdrawal started all of this.
# Without it here the pre-pull step can be entirely green and the pytest step
# still die on the failure this step exists to prevent.
#
# Read from the library rather than written out, so a testcontainers bump
# cannot leave a stale tag here that pulls fine and protects nothing.
#
# The alternative is TESTCONTAINERS_RYUK_DISABLED=true in CI — a GitHub runner
# is destroyed after the job, so the reaper has nothing to reap. That is a
# change to cleanup semantics, which does not belong in a PR about pull
# retries; listed here instead.
RYUK = testcontainers_config.ryuk_image

# The scrubber's own image, read from the pipeline so the test runs what ships.
# One digest per architecture, arm64 first, as the pipeline picks them.
_SCRUBBER = Path(__file__).parents[1] / "pipelines" / "nextflow" / "scrubber" / "main.nf"
_ARM, _X86 = re.findall(r"'(\S+/hostile@sha256:[0-9a-f]{64})'", _SCRUBBER.read_text())
HOSTILE = _ARM if platform.machine() in ("arm64", "aarch64") else _X86

ALL = (MINIO, FAKE_GCS, POSTGRES, RYUK, HOSTILE)


if __name__ == "__main__":
    print("\n".join(ALL))
