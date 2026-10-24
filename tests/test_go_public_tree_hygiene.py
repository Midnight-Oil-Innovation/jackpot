"""Go-public tree hygiene (B-DOCS-GO-PUBLIC-1).

Per-branch consult output has a private review store; none of it belongs in the
tree that gets published. Two facts keep it out: nothing tracked lives under
`docs/reviews/`, and `.gitignore` stops a future consult run staging a file
there. Both are asserted through git itself, because a hand-rolled reading of
`.gitignore` would test our parser rather than the rule git applies.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Names the two removed artifacts and one that never existed: the ignore rule
# is a directory rule, so it must cover any file a consult run writes there.
REVIEW_PATHS = [
    "docs/reviews/pr_117_review.md",
    "docs/reviews/pr_268_review.md",
    "docs/reviews/pr_9999_review.md",
]


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )


def test_no_tracked_file_lives_under_docs_reviews():
    listing = _git("ls-files", "docs/reviews/")

    assert listing.returncode == 0, listing.stderr
    assert listing.stdout.strip() == ""


def test_docs_reviews_is_ignored_by_git():
    """Canary: drives the real `git check-ignore`, which exits 1 for an unignored path."""
    for path in REVIEW_PATHS:
        result = _git("check-ignore", "-q", path)

        assert result.returncode == 0, f"{path} is not ignored: {result.stderr}"


def test_the_ignore_check_can_fail():
    """Anti-vacuity: an unrelated docs path must NOT be ignored, so the test above can go red."""
    result = _git("check-ignore", "-q", "docs/architecture.md")

    assert result.returncode == 1
