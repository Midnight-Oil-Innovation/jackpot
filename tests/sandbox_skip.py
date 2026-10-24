"""Skip `needs_docker_or_network` tests inside the loop's sandbox.

The loop's srt profile denies the Docker socket and proxies outbound network to
a 403, and exports JACKPOT_SANDBOXED=1 to the session. A test that needs either
carries the marker and is skipped there; outside the sandbox it runs normally.
"""

import os

import pytest


def pytest_collection_modifyitems(items):
    if not os.environ.get("JACKPOT_SANDBOXED"):
        return
    skip = pytest.mark.skip(reason="needs Docker or network; denied in the loop sandbox")
    for item in items:
        if "needs_docker_or_network" in item.keywords:
            item.add_marker(skip)
