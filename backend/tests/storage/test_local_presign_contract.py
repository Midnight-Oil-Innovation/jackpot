# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""Where the presign-secret minimum is enforced, pinned from the backend side.

`jackpot init`'s writer emits a comment naming a 32-character minimum into
every local-backend `.env.local` (`_local_storage_env_lines` in
cli/jackpot/init/writers.py) and checks nothing: the secret reaches the
backend through CredentialFacade, never through the file the writer holds.
This test is the other end of that contract. It lived in cli/tests until the
PR #323 review pointed out that pinning it there made the cli suite import
`backend` — a dependency cli does not declare.
"""

from __future__ import annotations

import pytest

from backend.storage.exceptions import StorageError
from backend.storage.local import LocalFSStorageBackend


def test_presign_length_is_enforced_by_the_backend_not_the_writer(tmp_path) -> None:
    with pytest.raises(StorageError, match="at least 32 characters"):
        # A real root: the constructor mkdirs before it checks the secret,
        # so a non-writable path fails on the wrong line.
        LocalFSStorageBackend(
            root_path=str(tmp_path / "root"),
            presign_secret="short",  # pragma: allowlist secret
            public_url_base="http://localhost:8000",
        )
