# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""The digests in docker-compose.yml and tests/container_images.py must agree.

Two files pin the same build independently: compose for the laptop stack, the
constant for the fixtures and the CI pre-pull. A re-mirror that updates one and
not the other leaves local and CI on different MinIO builds with both green,
which is the only thing in that arrangement that can go wrong silently.
"""

from __future__ import annotations

from pathlib import Path

import container_images

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_compose_and_fixtures_pin_the_same_minio_digest() -> None:
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    image, _, digest = container_images.MINIO.partition("@")
    assert digest.startswith("sha256:"), container_images.MINIO
    # Canary: the image name has to be in compose at all, or an assertion on
    # the digest alone would pass against a file that stopped mentioning it.
    assert image in compose
    assert f"{image}@{digest}" in compose
