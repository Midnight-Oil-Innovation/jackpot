"""Regression checks for scripts/check_docs.py target selection.

The full-scan path used `docs_dir.rglob("*.md")`, a filesystem walk, so any
untracked or gitignored markdown sitting in docs/ (the 2 MB docs/docs.md bundle
some clones carry) produced a phantom "missing Status header" violation that
differed per developer. These tests fail if the walk comes back.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_docs.py"
_spec = importlib.util.spec_from_file_location("check_docs", _SCRIPT)
assert _spec and _spec.loader
check_docs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = check_docs
_spec.loader.exec_module(check_docs)


def _load_script(name: str):
    """Import a sibling script by path, reusing this module's check_docs.

    gen_status does `from check_docs import ...`, which resolves through
    sys.modules to the instance loaded above -- so monkeypatching that instance
    reaches both sides, which is what the headline canary needs.
    """
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _init_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.org"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)


def test_untracked_and_ignored_markdown_is_skipped(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "tracked.md").write_text("> **Status:** Reference — x\n")
    (docs / "untracked.md").write_text("no header\n")
    (docs / "bundle.md").write_text("no header\n")
    (tmp_path / ".gitignore").write_text("docs/bundle.md\n")
    subprocess.run(["git", "add", "docs/tracked.md", ".gitignore"], cwd=tmp_path, check=True)

    monkeypatch.chdir(tmp_path)
    found = {p.name for p in check_docs.tracked_markdown(Path("docs"))}

    assert found == {"tracked.md"}


def test_falls_back_to_walk_outside_a_git_repo(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("x\n")
    (docs / "b.md").write_text("x\n")

    monkeypatch.chdir(tmp_path)
    # git ls-files exits non-zero outside a work tree; the guard must still run.
    found = {p.name for p in check_docs.tracked_markdown(Path("docs"))}

    assert found == {"a.md", "b.md"}


def test_root_level_markdown_is_in_scope(tmp_path, monkeypatch):
    """Root-level docs were exempt until 2026-08-28.

    scripts/check_docs.py scanned docs/ only, so spec.md drifted four months
    with three contradictory test baselines and a section instructing agents to
    violate Critical Rule 46, and README.md carried the superseded
    seven-scenario claim the denylist exists to catch. Neither was visible to
    the guard. This fails if root markdown falls out of scope again.
    """
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "tracked.md").write_text("> **Status:** Reference — x\n")
    (tmp_path / "README.md").write_text("> **Status:** Canonical — x\n")
    (tmp_path / "CLAUDE.md").write_text("> **Status:** Canonical — x\n")
    nested = tmp_path / "backend"
    nested.mkdir()
    (nested / "README.md").write_text("no header, and not our business\n")
    subprocess.run(
        ["git", "add", "docs/tracked.md", "README.md", "CLAUDE.md", "backend/README.md"],
        cwd=tmp_path,
        check=True,
    )

    monkeypatch.chdir(tmp_path)
    found = {str(p) for p in check_docs.tracked_markdown(Path("docs"))}

    assert found == {"docs/tracked.md", "README.md", "CLAUDE.md"}


def test_markdown_beside_source_stays_out_of_scope(tmp_path, monkeypatch):
    """backend/README.md documents code, not project state.

    Demanding a Status header on every markdown file in the tree would block
    commits without catching drift, so in_scope() covers docs/ plus the repo
    root and nothing else.
    """
    docs = tmp_path / "docs"
    (docs / "archived").mkdir(parents=True)
    nested = tmp_path / "backend"
    nested.mkdir()
    for rel in ("docs/a.md", "docs/archived/old.md", "root.md", "backend/inner.md"):
        (tmp_path / rel).write_text("x\n")

    monkeypatch.chdir(tmp_path)
    scoped = {
        rel
        for rel in ("docs/a.md", "docs/archived/old.md", "root.md", "backend/inner.md")
        if check_docs.in_scope(Path(rel), Path("docs"))
    }

    assert scoped == {"docs/a.md", "docs/archived/old.md", "root.md"}


def test_root_doc_is_checked_for_drift_not_silently_skipped(tmp_path, monkeypatch):
    """The pre-2026-08-28 code hit `continue` on relative_to() failure.

    A root-level doc therefore passed the guard no matter what it said. This
    asserts a denylisted claim in a root doc is actually reported.
    """
    _init_repo(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text(
        "> **Status:** Canonical — x\n\nJACKPOT supports seven install scenarios.\n"
    )
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True)

    monkeypatch.chdir(tmp_path)
    violations = check_docs.run(Path("docs"), Path("docs/STATUS.md"))

    assert [v for v in violations if "README.md" in v.path and "superseded" in v.message]


# ── guarding the guard ──────────────────────────────────────────────────────
#
# Both tests below exist because a check that stops checking is silent: its
# output is identical to a pass. Same pair as tests/authz/test_condition_registry.py's
# `test_the_router_scan_actually_finds_something` / `test_the_registry_does_not_rot`,
# and added here after check_backlog.py's git-evidence check was found to have
# silently stopped matching anything at all (Critical Rule 74).


#: A STATUS that disagrees with every pinned example, so `pin` facts fire too.
#: A pin fact only produces a violation when the doc and STATUS differ, so a
#: canary run against the real STATUS would assert nothing for two of three.
_MISMATCHED_STATUS = {"python_version": "9.9", "schema_version": "v9.9"}


@pytest.mark.parametrize(
    "entry",
    (*check_docs.DENYLIST, *check_docs.TRACKED_FACTS),
    ids=lambda e: e.get("name") or e["message"][:30],
)
def test_every_pattern_still_fires_through_the_guard(entry, tmp_path):
    """Each pattern's example must trip `check_drift`, not merely match its regex.

    The seam matters, and the first version of this test got it wrong. Asserting
    ``entry["regex"].search(entry["example"])`` proves the regex object still
    works — but the guard can go silent without any regex changing. Rewiring
    ``for entry in DENYLIST`` to ``for entry in []`` left twelve such canaries
    green while the denylist stopped being consulted at all, which is exactly
    the failure Critical Rule 74 is about, committed inside the implementation
    of Rule 74. Going through ``check_drift`` covers both the pattern and the
    wiring.

    Not covered, and deliberately: a ``normalize_doc``/``normalize_status``
    pair that silently agrees would make a `pin` fact unable to fire while
    still matching. Catching that needs an agreeing-and-disagreeing example
    pair per fact, which is past the point Rule 74's own "not mutation
    testing" paragraph concedes.
    """
    doc = tmp_path / "d.md"
    doc.write_text(entry["example"] + "\n")

    assert check_docs.check_drift(doc, _MISMATCHED_STATUS), (
        f"{entry['example']!r} no longer trips the guard — the tripwire is "
        "disarmed and the repo would look clean either way"
    )


def test_the_markdown_scan_actually_finds_something():
    """The file walk, against the real repo.

    Every check in this module iterates whatever `tracked_markdown` returns.
    If that returned an empty list — a git invocation change, a moved docs
    dir — the guard would report clean over nothing.
    """
    found = check_docs.tracked_markdown(REPO_ROOT / "docs")

    assert found, "tracked_markdown found no files; the walk is broken"
    names = {p.name for p in found}
    assert "architecture.md" in names, sorted(names)[:20]


# --------------------------------------------------------------------- rules 6-8


def _doc(path: Path, body: str, cls: str = "Canonical") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"> **Status:** {cls} — fixture.\n\n{body}\n", encoding="utf-8")
    return path


def test_per_ref_to_canonical_doc_is_accepted(tmp_path):
    docs = tmp_path / "docs"
    _doc(docs / "target.md", "# Target")
    citing = _doc(docs / "citing.md", "Scoped per `docs/target.md` §2.")

    assert check_docs.check_per_refs(citing, docs) == []


def test_per_ref_to_missing_doc_fails(tmp_path):
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Scoped per `docs/gone.md` §2.")

    (v,) = check_docs.check_per_refs(citing, docs)
    assert v.severity == "FAIL"
    assert "does not resolve" in v.message


def test_per_ref_to_non_canonical_doc_fails(tmp_path):
    """The rule the repo actually needed: the target exists but isn't canon.

    A `per <doc>` citation is a claim that the target is the governing
    statement. Pointing it at a Reference doc — or at a redirect stub like
    spec.md — reads as authority the target does not have.
    """
    docs = tmp_path / "docs"
    _doc(docs / "target.md", "# Target", cls="Reference")
    citing = _doc(docs / "citing.md", "Scoped per `docs/target.md`.")

    (v,) = check_docs.check_per_refs(citing, docs)
    assert v.severity == "FAIL"
    assert "not Canonical" in v.message


def test_per_ref_resolves_bare_names_before_calling_them_missing(tmp_path):
    docs = tmp_path / "docs"
    _doc(docs / "target.md", "# Target")
    citing = _doc(docs / "citing.md", "Scoped per `target.md`.")

    assert check_docs.check_per_refs(citing, docs) == []


def test_bid_absent_from_both_registries_fails(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "Ships **B-NEW-1** eventually.")

    (v,) = check_docs.check_bid_propagation(doc, backlog=set(), ledger=set())
    assert (v.severity, v.key) == ("FAIL", f"bid:{doc.as_posix()} -> B-NEW-1")


def test_bid_in_ledger_only_warns(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "Ships **B-NEW-1** eventually.")

    (v,) = check_docs.check_bid_propagation(doc, backlog=set(), ledger={"B-NEW-1"})
    assert v.severity == "WARN"
    assert "not active_backlog.yaml" in v.message


def test_bid_in_backlog_is_clean(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "Ships **B-NEW-1** eventually.")

    assert check_docs.check_bid_propagation(doc, backlog={"B-NEW-1"}, ledger=set()) == []


@pytest.mark.parametrize("noise", ("B-XXX", "B-042", "B-IMMUNE-", "B-FOO--BAR"))
def test_bid_noise_classes_are_not_reported(noise, tmp_path):
    """Each excluded class, through the real check.

    The exclusions are documented per class in check_docs.py. They drop 62 of
    112 raw matches, so a regression that widens one of them floods the FAIL
    list with things no registry could ever hold.
    """
    doc = _doc(tmp_path / "docs" / "d.md", f"mentions {noise} in prose")

    assert check_docs.check_bid_propagation(doc, backlog=set(), ledger=set()) == []


def test_bid_filter_still_accepts_a_real_id(tmp_path):
    """Canary for the exclusions above: over-narrow them and rule 7 goes silent.

    Asserted through check_bid_propagation, not is_real_bid: the predicate can
    stay correct while the check stops consulting it, and that is the failure
    the canary exists to catch (Critical Rule 74).
    """
    doc = _doc(tmp_path / "docs" / "d.md", "tracked as B-SCENARIO-TAXONOMY-SPLIT")

    (v,) = check_docs.check_bid_propagation(doc, backlog=set(), ledger=set())
    assert v.key == f"bid:{doc.as_posix()} -> B-SCENARIO-TAXONOMY-SPLIT"


def test_bid_keys_are_path_scoped(tmp_path):
    """Two docs emitting the same unregistered id get two baselinable keys.

    A bare-id key waives the id repo-wide, including in a doc written after the
    baseline was taken — a ratchet with a hole in it that
    test_baseline_entries_are_all_still_reachable cannot see, because the key is
    still being produced by the other doc.
    """
    a = _doc(tmp_path / "docs" / "a.md", "emits B-SAME-ID")
    b = _doc(tmp_path / "docs" / "b.md", "emits B-SAME-ID")

    (va,) = check_docs.check_bid_propagation(a, backlog=set(), ledger=set())
    (vb,) = check_docs.check_bid_propagation(b, backlog=set(), ledger=set())
    assert va.key != vb.key


@pytest.mark.parametrize("suffix", ["based", "style", "shaped"])
def test_a_real_id_with_an_english_suffix_is_still_checked(tmp_path, suffix):
    """`B-FOO-based` is the id B-FOO plus prose, not a malformed identifier.

    The candidate pattern stops at the lowercase letter and hands back a
    trailing hyphen, which the well-formed test rejects. Discarding it dropped
    the real id from rule 7 silently — the shape of failure the exclusion
    classes are supposed to be auditable against.
    """
    doc = _doc(tmp_path / "docs" / "d.md", f"a B-SCENARIO-{suffix} approach")

    (v,) = check_docs.check_bid_propagation(doc, backlog=set(), ledger=set())
    assert v.key.endswith("B-SCENARIO")


def test_a_hyphen_at_a_line_wrap_is_still_noise(tmp_path):
    """The other half of the rule above: do not fabricate an id from a wrap.

    `B-IMMUNE-\nPLATFORM` is one id split across lines. Stripping the hyphen
    would invent `B-IMMUNE`, which nobody wrote and nothing can register.
    """
    doc = _doc(tmp_path / "docs" / "d.md", "tracked as B-IMMUNE-\nPLATFORM-1 somewhere")

    keys = [v.key for v in check_docs.check_bid_propagation(doc, backlog=set(), ledger=set())]
    assert not any(k.endswith("B-IMMUNE") for k in keys), keys


def test_sentence_initial_per_is_matched(tmp_path):
    r"""`Per \`x.md\`` at the start of a sentence is the same citation.

    The pattern was case-sensitive and skipped 7 of these in the repo, including
    one whose target does not exist. A skipped citation and a valid one produce
    identical output (Critical Rule 74).
    """
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Per `docs/gone.md`, the rule is X.")

    (v,) = check_docs.check_per_refs(citing, docs)
    assert v.severity == "FAIL"


def test_a_citation_split_across_a_line_wrap_is_matched(tmp_path):
    """Scanning line by line missed the wrapped form entirely."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "The deletion flow is specified per\n`docs/gone.md` today.")

    (v,) = check_docs.check_per_refs(citing, docs)
    assert v.severity == "FAIL"
    assert v.line == 3, v.line


def _keyed(violations: list, cls: str):
    """The one violation whose key is of class `cls`.

    Rule 8 reports per condition, so a doc can trip the age rule and the
    covers rule at once. Selecting by key keeps each test on the rule it
    names instead of asserting a total that moves whenever a sibling
    condition is added.
    """
    hits = [v for v in violations if v.key.startswith(cls + ":")]
    assert len(hits) == 1, [v.key.split(":")[0] for v in violations]
    return hits[0]


def test_stale_last_verified_warns(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {"last_verified": "2026-01-01", "verified_by": "backfill"}

    v = _keyed(check_docs.check_verification(doc, meta, date(2026, 10, 12)), "verify-age")
    assert v.severity == "WARN"
    assert "284 days old" in v.message


def test_fresh_last_verified_is_quiet(tmp_path):
    """Quiet about the age, and only about the age.

    A fresh date leaves the covers rule still talking, which is the point of
    rule 8 having two conditions: the date is what a human typed and the
    covers declaration is the only half a diff can contradict.
    """
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {"last_verified": "2026-10-01", "verified_by": "manual"}

    out = check_docs.check_verification(doc, meta, date(2026, 10, 12))
    assert [v.key.split(":")[0] for v in out] == ["covers-missing"], out


def test_missing_last_verified_warns(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "# D")

    (v,) = check_docs.check_verification(doc, {}, date(2026, 10, 12))
    assert v.severity == "WARN"
    assert "no `<!-- last_verified" in v.message


def test_covers_warn_fires_when_a_covered_path_moved(tmp_path, monkeypatch):
    """Canary for the `covers:` rule.

    No doc in the repo declares `covers:` yet, so this rule cannot fire against
    real content — Critical Rule 74's silent-check case exactly. The canary is
    the only thing that fails if the rule is broken.
    """
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    monkeypatch.setattr(check_docs, "_changed_since", lambda ref: {"backend/authz/engine.py"})
    meta = {
        "last_verified": date.today().isoformat(),
        "verified_against": "deadbee",
        "covers": "backend/authz/",
    }

    (v,) = check_docs.check_verification(doc, meta, date.today())
    assert v.severity == "WARN"
    assert "covers paths moved" in v.message


def test_covers_prefix_does_not_match_a_sibling_directory(tmp_path, monkeypatch):
    """`covers: backend/authz` must not claim `backend/authz_old/`.

    A raw startswith silently widened the rule, which makes it fire on changes
    the doc never claimed to describe — noise that trains a reader to ignore it.
    """
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    monkeypatch.setattr(check_docs, "_changed_since", lambda ref: {"backend/authz_old/x.py"})
    meta = {
        "last_verified": date.today().isoformat(),
        "verified_against": "deadbee",
        "covers": "backend/authz",
    }

    assert check_docs.check_verification(doc, meta, date.today()) == []


def test_an_unresolvable_verified_against_warns_through_real_git(tmp_path):
    """No monkeypatch: this one goes through the real `git diff`.

    `_changed_since` returns None on any git failure — a typo'd SHA, a shallow
    clone — and treating that as "nothing changed" buys a permanently green
    check on the one rule meant to catch an unread doc. The other covers tests
    stub git out, so without this the real path is never exercised.
    """
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {
        "last_verified": date.today().isoformat(),
        "verified_against": "0000000000000000000000000000000000000000",
        "covers": "backend/",
    }

    (v,) = check_docs.check_verification(doc, meta, date.today())
    assert v.severity == "WARN"
    assert "could not resolve verified_against" in v.message


def test_real_git_resolves_a_real_ref(tmp_path):
    """Canary for the test above: prove `_changed_since` CAN succeed.

    Without this, a `_changed_since` that returned None unconditionally would
    make the unresolvable-ref test pass for the wrong reason.
    """
    assert check_docs._changed_since("HEAD~1") is not None


def test_a_future_last_verified_warns(tmp_path):
    """A future date reads as freshly verified and silences the age rule."""
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {"last_verified": "2099-01-01", "verified_by": "manual"}

    v = _keyed(check_docs.check_verification(doc, meta, date(2026, 10, 12)), "verify-future")
    assert v.severity == "WARN"
    assert "in the future" in v.message


def test_covers_without_verified_against_warns(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {"last_verified": date.today().isoformat(), "covers": "backend/"}

    (v,) = check_docs.check_verification(doc, meta, date.today())
    assert v.severity == "WARN"
    assert "no `verified_against:`" in v.message


def test_covers_missing_fires_on_the_real_canon():
    """Canary for covers-missing, through run() on the real docs tree.

    The condition is worth a canary because of what it found: at the time it
    landed, NO document in this repo declared `covers:` at all -- the only
    occurrence of the string anywhere is CLAUDE.md's prose describing rule 75.
    So covers-noref, covers-unresolved and covers-moved had never once fired on
    real content, and their tests were all fixtures. A rule whose three live
    branches are unreachable reads exactly like a rule that passes
    (Critical Rule 74), and this WARN is what makes that visible.

    The other direction -- that it goes quiet once a doc declares `covers:` --
    is the next test, because a condition that cannot go quiet is as useless as
    one that cannot fire.
    """
    real = check_docs.run(REPO_ROOT / "docs", REPO_ROOT / "docs" / "STATUS.md")
    assert [v for v in real if v.key.startswith("covers-missing:")], "the WARN cannot fire"


def test_covers_missing_is_silent_when_a_doc_declares_covers(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "# D")
    meta = {
        "last_verified": date.today().isoformat(),
        "covers": "backend/",
        "verified_against": "HEAD",
    }

    out = check_docs.check_verification(doc, meta, date.today())
    assert not [v for v in out if v.key.startswith("covers-missing:")], out


def test_header_meta_is_parsed_from_the_real_canon(tmp_path):
    """Through the real file, not a fixture: the backfill has to be readable."""
    meta = check_docs.parse_header_meta(REPO_ROOT / "docs" / "architecture.md")

    assert meta.get("verified_by") in {"backfill", "manual"}, meta
    assert date.fromisoformat(meta["last_verified"])


def _dead_baseline_keys(docs_dir: Path, status_file: Path, baseline_file: Path) -> set[str]:
    """Baseline keys the guard can no longer produce from `docs_dir`.

    The guard itself never reports these: a key nothing produces silences
    nothing and fails nothing. The anti-rot test is the only thing that notices,
    so the predicate lives here where both it and the fixture tests share it.
    """
    found = {v.key for v in check_docs.run(docs_dir, status_file) if v.key and v.severity != "WARN"}
    return check_docs.load_baseline(baseline_file) - found


def test_baseline_entries_are_all_still_reachable():
    """Anti-rot: every key in docs/lint_baseline.txt must still be produced.

    The baseline is keyed to something outside itself — violations the guard
    finds in the docs tree. An entry nothing can produce any more is dead weight
    that reads as a live waiver, and it hides the fact that the ratchet has
    slack in it. Fixing a violation means deleting its line here; this test is
    what makes that mandatory rather than optional (Critical Rule 74).
    """
    baseline = check_docs.load_baseline(REPO_ROOT / "docs" / "lint_baseline.txt")
    assert baseline, "baseline file is empty or unreadable"

    dead = _dead_baseline_keys(
        REPO_ROOT / "docs",
        REPO_ROOT / "docs" / "STATUS.md",
        REPO_ROOT / "docs" / "lint_baseline.txt",
    )

    assert not dead, f"baselined keys no longer violate anything — delete them: {sorted(dead)}"


# ------------------------------------------------------------------- rule 6b


def test_path_ref_to_existing_doc_is_accepted(tmp_path):
    docs = tmp_path / "docs"
    _doc(docs / "target.md", "# Target")
    citing = _doc(docs / "citing.md", "Details in `docs/target.md`.")

    assert check_docs.check_path_refs(citing, docs) == []


def test_path_ref_to_missing_doc_fails(tmp_path):
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Details in `docs/gone.md`.")

    (v,) = check_docs.check_path_refs(citing, docs)
    assert v.severity == "FAIL"
    assert v.key == f"pathref:{citing.as_posix()} -> docs/gone.md"


def test_path_ref_accepts_a_directory(tmp_path):
    """`docs/adr/` is a real citation form; requiring a file would fail it."""
    docs = tmp_path / "docs"
    (docs / "adr").mkdir(parents=True)
    citing = _doc(docs / "citing.md", "Decisions live in `docs/adr/`.")

    assert check_docs.check_path_refs(citing, docs) == []


def test_path_ref_is_not_double_reported_with_the_per_form(tmp_path):
    """One defect, one key. Rule 6 owns the `per` spans."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Scoped per `docs/gone.md` §2.")

    assert check_docs.check_per_refs(citing, docs)  # rule 6 reports it
    assert check_docs.check_path_refs(citing, docs) == []


def test_path_ref_respects_the_suppress_marker(tmp_path):
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Was at `docs/gone.md` <!-- drift-ok -->")

    assert check_docs.check_path_refs(citing, docs) == []


@pytest.mark.parametrize(
    "body",
    (
        "recover with `git show 2ae9bcf:docs/review_log.md`",  # revision spec
        "the hook matches `^(docs/.*|[^/]+)\\.md$`",  # regex in a config snippet
        "cited as `School of Technology for Public Health copy.md`",  # prose
        "globbed by `docs/**/*.md`",  # glob
        "see `../docs/gone.md`",  # not repo-root-relative
    ),
)
def test_path_ref_leaves_non_paths_alone(body, tmp_path):
    """Widening the charclass to admit these turns every quoted pattern into a FAIL."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", body)

    assert check_docs.check_path_refs(citing, docs) == []


PLANNED = """\
- [ ] **B-SOON-1** write the thing
      Output lands in `docs/unwritten.md`.
"""


def test_path_ref_exempts_an_open_item_naming_a_registered_id(tmp_path):
    """A plan's name for an artifact it has not produced is not a stale path."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", PLANNED)

    assert check_docs.check_path_refs(citing, docs, {"B-SOON-1"}) == []


def test_path_ref_still_fails_in_an_open_item_with_no_id(tmp_path):
    """The no-id case. Without an id nothing tracks the claim, so 6b keeps it."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "- [ ] write `docs/unwritten.md` some day\n")

    (v,) = check_docs.check_path_refs(citing, docs, {"B-SOON-1"})
    assert v.key == f"pathref:{citing.as_posix()} -> docs/unwritten.md"


def test_path_ref_still_fails_when_the_items_id_is_in_no_registry(tmp_path):
    """Writing `B-WHATEVER-9` next to a path is not a way to waive the rule."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", PLANNED)

    assert check_docs.check_path_refs(citing, docs, {"B-OTHER-1"}) != []


def test_path_ref_still_fails_in_a_completed_item(tmp_path):
    """Finished work citing a missing doc is the defect, not a plan."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", PLANNED.replace("[ ]", "[x]"))

    assert check_docs.check_path_refs(citing, docs, {"B-SOON-1"}) != []


def test_path_ref_exemption_ends_with_the_item(tmp_path):
    """Prose after the item is not covered by it, however near it sits."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", PLANNED + "\nSee also `docs/unwritten.md`.\n")

    (v,) = check_docs.check_path_refs(citing, docs, {"B-SOON-1"})
    assert citing.read_text().splitlines()[v.line - 1].startswith("See also")


def test_path_ref_exemption_is_not_load_bearing_by_default(tmp_path):
    """The default argument exempts nothing: a forgetful caller gets the strict rule."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", PLANNED)

    assert check_docs.check_path_refs(citing, docs) != []


def test_path_ref_rule_still_fires_on_the_real_docs_tree():
    """Canary, through run(): a rule that matches nothing reads exactly like a pass.

    Asserted against the live tree rather than the pattern object, so unwiring
    the call in run() — not just typo'ing PATH_REF — goes red (Critical Rule 74).
    If the stale-prefix cleanup (B-DOCS-PATHREF-1a/1b/1c) ever lands in full,
    replace
    this with a tmp_path fixture driven through run(); do not delete it.
    """
    hits = [
        v
        for v in check_docs.run(REPO_ROOT / "docs", REPO_ROOT / "docs" / "STATUS.md")
        if v.key and v.key.startswith("pathref:")
    ]
    assert hits, "rule 6b produced nothing on a tree known to contain stale docs/ paths"


# ---- main(): argv handling


def test_absolute_path_arg_still_matches_baseline_keys(monkeypatch, capsys):
    """Every baseline key is repo-relative, so argv paths must be normalised.

    docs/federation.md carries baselined violations. Passed absolutely, an
    un-normalised key reads `/Users/.../docs/federation.md`, matches nothing in
    the baseline, and the lot of them report as fresh FAILs -- the guard going
    red on a file nobody touched.
    """
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(sys, "argv", ["check_docs.py", str(REPO_ROOT / "docs" / "federation.md")])

    assert check_docs.main() == 0
    out = capsys.readouterr().out
    assert "0 FAIL" in out
    assert " 0 baselined" not in out, "nothing matched the baseline; keys did not normalise"


def test_propagation_warns_collapse_to_citations_and_ids(monkeypatch, capsys):
    """The sub-count reports both numbers, and both halves of the branch fire.

    Rule 7 dedupes per document, so the violation count is (doc, id) citations
    while the actionable figure is distinct ids. The headline above it is
    neither -- it is the whole-ledger definition, asserted separately below.

    Driven through main() on the real tree, because the collapse decision lives
    there and a guard that silently stops printing its dominant WARN class is
    indistinguishable from a clean run (Critical Rule 74).
    """
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(sys, "argv", ["check_docs.py"])

    assert check_docs.main() == 0
    collapsed = capsys.readouterr().out
    assert re.search(
        r"of which cited by the docs scanned here: \d+ citations of \d+ ids", collapsed
    )
    assert f"is in {check_docs.LEDGER_FILE} but not" not in collapsed, "not collapsed"

    monkeypatch.setattr(check_docs, "COLLAPSE_ABOVE", 10**6)
    assert check_docs.main() == 0
    listed = capsys.readouterr().out
    assert "(listed above)" in listed
    assert f"is in {check_docs.LEDGER_FILE} but not" in listed


def test_both_generated_outputs_print_the_same_unscheduled_headline(monkeypatch, capsys):
    """One definition of "unscheduled", one number, in both artifacts.

    The guard used to print the citations its scan found while docs/STATUS.md
    printed the whole-ledger difference. Both were correct about different
    populations and neither said so, which left a reader with two numbers for
    one word and no way to tell which was the definition.

    Compared as strings rather than as ints on purpose: equal counts computed
    from two copies of the predicate is the state this test exists to forbid.
    """
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(sys, "argv", ["check_docs.py"])
    gen_status = _load_script("gen_status")

    headline = check_docs.unscheduled_headline()
    assert re.fullmatch(r"unscheduled backlog ids: \d+ \(in .+, not in .+\)", headline), headline

    assert check_docs.main() == 0
    assert headline in capsys.readouterr().out
    assert gen_status.unscheduled_ids(limit=1)[0] == headline

    # Canary: a headline hard-coded on either side, or computed twice, would
    # pass the two assertions above while still being two definitions. Move the
    # population and both outputs have to move with it.
    monkeypatch.setattr(check_docs, "LEDGER_FILE", check_docs.BACKLOG_FILE)
    moved = check_docs.unscheduled_headline()
    assert moved != headline
    assert gen_status.unscheduled_ids(limit=1)[0] == moved


def test_path_ref_fires_when_rule_6_accepted_a_different_file(tmp_path):
    """Rule 6 resolves against three directories; rule 6b against one.

    A nested `docs/` beside the citing doc lets rule 6 accept
    ``per `docs/x.md` `` via its own-directory fallback while the
    repo-root-relative path is still missing. Skipping by span alone would
    suppress that miss on the strength of a different file passing.
    """
    docs = tmp_path / "docs"
    _doc(docs / "sub" / "docs" / "x.md", "# Nested")
    citing = _doc(docs / "sub" / "citing.md", "per `docs/x.md`")

    assert check_docs.check_per_refs(citing, docs) == []
    hits = check_docs.check_path_refs(citing, docs)
    assert [v.key for v in hits] == [f"pathref:{citing.as_posix()} -> docs/x.md"]


# --- scoped drift-ok -------------------------------------------------------


def test_marker_scope_is_the_backticked_paths_it_names():
    one = check_docs._marker_scopes("text <!-- drift-ok: `docs/a.md` reason -->")
    assert one == [frozenset({"docs/a.md"})]

    two = check_docs._marker_scopes(
        "text <!-- drift-ok: `docs/a.md` `docs/b.md` both are lineage -->"
    )
    assert two == [frozenset({"docs/a.md", "docs/b.md"})]


def test_marker_naming_no_path_waives_the_whole_line():
    assert check_docs._marker_scopes("x <!-- drift-ok: numbers move -->") == [frozenset()]
    assert check_docs._line_suppressed("x <!-- drift-ok: numbers move -->")


def test_a_filename_in_the_reason_prose_is_not_a_scope():
    """Unbackticked is not a path.

    Several existing markers mention a filename in prose ("absorbed into
    immune_platform.md"). Reading those as scopes would silently narrow a
    marker meant to waive the line -- and a suppression that stops suppressing
    looks exactly like a doc that got fixed.
    """
    line = "x <!-- drift-ok: absorbed into immune_platform.md, see above -->"
    assert check_docs._marker_scopes(line) == [frozenset()]
    assert check_docs._line_suppressed(line)


def test_a_scoped_marker_does_not_waive_the_line_for_the_pathless_rules():
    """Numeric drift and B-ID propagation have no path to name.

    A scoped marker says something about one citation, not about the sentence
    holding it, so it must not answer for rules that cannot be scoped.
    """
    assert not check_docs._line_suppressed("x <!-- drift-ok: `docs/a.md` reason -->")


def test_two_paths_one_line_only_the_named_one_is_waived(tmp_path):
    docs = tmp_path / "docs"
    citing = _doc(
        docs / "citing.md",
        "Lineage: `docs/gone.md` and `docs/also-gone.md`. "
        "<!-- drift-ok: `docs/gone.md` purged, kept for lineage -->",
    )

    (v,) = check_docs.check_path_refs(citing, docs)
    assert v.severity == "FAIL"
    assert "docs/also-gone.md" in v.message
    assert "docs/gone.md" not in v.message


def test_two_paths_one_line_a_marker_may_name_both(tmp_path):
    docs = tmp_path / "docs"
    citing = _doc(
        docs / "citing.md",
        "Lineage: `docs/gone.md` and `docs/also-gone.md`. "
        "<!-- drift-ok: `docs/gone.md` `docs/also-gone.md` both purged -->",
    )

    assert check_docs.check_path_refs(citing, docs) == []


def test_an_unscoped_marker_still_waives_every_path_on_its_line(tmp_path):
    """The pre-scoping meaning of every marker in the repo, kept working."""
    docs = tmp_path / "docs"
    citing = _doc(
        docs / "citing.md",
        "Lineage: `docs/gone.md` and `docs/also-gone.md`. <!-- drift-ok: purged -->",
    )

    assert check_docs.check_path_refs(citing, docs) == []


def test_a_scope_naming_the_wrong_path_waives_nothing(tmp_path):
    """Canary for the migration: a stale scope must fail, not pass silently.

    If a scoped marker's path is renamed out from under it, the marker stops
    matching and the citation goes back to being checked -- which is the whole
    reason to scope rather than to waive a line (Critical Rule 74).
    """
    docs = tmp_path / "docs"
    citing = _doc(
        docs / "citing.md",
        "Cites `docs/gone.md`. <!-- drift-ok: `docs/renamed.md` reason -->",
    )

    (v,) = check_docs.check_path_refs(citing, docs)
    assert v.severity == "FAIL"


def test_scoped_marker_waives_a_bare_name_per_citation(tmp_path):
    """Rule 6 targets may be bare names, so a scope must be able to name one."""
    docs = tmp_path / "docs"
    citing = _doc(docs / "citing.md", "Scoped per `gone.md`. <!-- drift-ok: `gone.md` -->")

    assert check_docs.check_per_refs(citing, docs) == []


def test_every_scoped_marker_in_the_repo_still_names_a_live_violation():
    """Anti-rot for the migration (Critical Rule 74).

    A scope is keyed to a path OUTSIDE the marker. Once that path resolves --
    the doc came back, or the citation was repointed -- the scope waives
    nothing and is dead weight that reads as a live waiver. Drop it then.
    """
    dead: list[str] = []
    for path in sorted(REPO_ROOT.glob("docs/**/*.md")) + sorted(REPO_ROOT.glob("*.md")):
        if check_docs.EXEMPT_SUBDIR in path.parts:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for scope in check_docs._marker_scopes(line):
                for target in sorted(scope):
                    hit = REPO_ROOT / target
                    bare = REPO_ROOT / "docs" / target
                    if hit.is_file() or hit.is_dir() or bare.is_file():
                        dead.append(f"{path.relative_to(REPO_ROOT)}:{n} -> {target}")
    assert dead == [], f"scoped drift-ok markers waiving nothing: {dead}"


# --- rule 9: registered out-of-repo references -------------------------------
#
# Canary and anti-rot per Critical Rule 74. The canary goes through
# check_external_refs itself, not through the PATH_REF regex, because a regex
# that still matches while the loop consuming it is dead is exactly the failure
# this is here to catch.


def _ref(name: str, *retired: str) -> check_docs.ExternalRef:
    return check_docs.ExternalRef(name=name, retired_paths=frozenset(retired))


def test_citing_a_retired_path_fails_and_names_the_reference(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "Lineage: `docs/archived/gone.md` Part 3.")

    (v,) = check_docs.check_external_refs(doc, [_ref("gone", "docs/archived/gone.md")])
    assert v.severity == "FAIL"
    assert "`gone`" in v.message
    assert v.key.startswith("extref:")


def test_citing_the_reference_by_name_is_accepted(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "Lineage: `gone` Part 3.")

    assert check_docs.check_external_refs(doc, [_ref("gone", "docs/archived/gone.md")]) == []


def test_rule_9_is_not_waivable(tmp_path):
    """Deliberate: a per-citation waiver is how a dead path grows back.

    Each new citation of a retired path would get its own "yes, it is gone"
    marker, and nothing would object to the next one written beside it.
    """
    docs = tmp_path / "docs"
    scoped = _doc(
        docs / "a.md",
        "See `docs/archived/gone.md`. <!-- drift-ok: `docs/archived/gone.md` purged -->",
    )
    unscoped = _doc(docs / "b.md", "See `docs/archived/gone.md`. <!-- drift-ok: purged -->")
    refs = [_ref("gone", "docs/archived/gone.md")]

    assert check_docs.check_external_refs(scoped, refs)
    assert check_docs.check_external_refs(unscoped, refs)


def test_an_empty_registry_disables_the_rule_rather_than_crashing(tmp_path):
    doc = _doc(tmp_path / "docs" / "d.md", "See `docs/archived/gone.md`.")

    assert check_docs.check_external_refs(doc, []) == []


def test_rule_6b_yields_the_retired_path_to_rule_9(tmp_path):
    """One defect, one key. Rule 6b would also call the path unresolvable."""
    docs = tmp_path / "docs"
    doc = _doc(docs / "d.md", "See `docs/archived/gone.md`.")

    assert check_docs.check_path_refs(doc, docs, retired={"docs/archived/gone.md"}) == []
    assert len(check_docs.check_path_refs(doc, docs)) == 1


def test_a_per_citation_naming_a_pathless_reference_is_not_a_rule_6_citation(tmp_path):
    """Rule 6 governs `per <something>.md`, so a registry name falls outside it.

    Worth pinning rather than assuming: it is the reason check_per_refs takes no
    registry argument. Widen PER_REF to bare names and this goes red, which is
    the warning that rule 6 just acquired every `per `word`` in the prose.
    """
    docs = tmp_path / "docs"
    doc = _doc(docs / "d.md", "Per `immune_platform` §15.4 the subaward is university-led.")

    assert check_docs.check_per_refs(doc, docs) == []


def test_the_real_registry_parses_and_is_not_empty():
    refs = check_docs.external_refs(REPO_ROOT / check_docs.EXTERNAL_REFS_FILE)
    assert refs, "docs/external_refs.yaml yielded no entries -- every rule reading it went quiet"
    assert all(r.name and r.retired_paths for r in refs)


def test_every_registered_name_is_actually_cited_somewhere():
    """Anti-rot. An entry nothing cites reads as a live rule and governs nothing."""
    refs = check_docs.external_refs(REPO_ROOT / check_docs.EXTERNAL_REFS_FILE)
    text = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in [*(REPO_ROOT / "docs").rglob("*.md"), *REPO_ROOT.glob("*.md")]
        if check_docs.EXEMPT_SUBDIR not in p.parts
    )
    orphans = [r.name for r in refs if f"`{r.name}`" not in text]
    assert not orphans, f"registered but cited nowhere -- drop the entry: {orphans}"


def test_prose_pins_the_schema_series_not_its_patch(tmp_path):
    """`Schema v5.0` in prose must satisfy a STATUS of `v5.0.0`.

    The schema's `version:` key is a full version; prose names the series, and
    39 documents say `schema v5.0`. Comparing all three segments turned the
    5.0.0 bump into 13 doc failures with nothing actually wrong -- a guard
    that cries wolf gets suppressed, which is worse than one that compares
    less. A different minor is still a real disagreement and must still fire.
    """
    status = {"schema_version": "v5.0.0"}

    agrees = tmp_path / "agrees.md"
    agrees.write_text("Schema v5.0 shipped in P0b.\n")
    assert not check_docs.check_drift(agrees, status)

    disagrees = tmp_path / "disagrees.md"
    disagrees.write_text("Schema v5.1 shipped in P0b.\n")
    assert check_docs.check_drift(disagrees, status), (
        "a minor-version disagreement stopped firing -- the pin now compares nothing"
    )


# ------------------------------------------------- B-DOCS-PATHREF-1c: phantom claims

# The nine planned artifacts of B-DOCS-PATHREF-1c, written as minimal stubs so the
# planning doc's citations resolve. A stub must stay honest about being one.
PLACEHOLDER_STUBS = (
    "docs/adoption_verification_template.md",
    "docs/deploy/forecasting-stack.md",
    "docs/encyc-cloacae-comparison.md",
    "docs/migrations/ww-refactor-rollback.md",
    "docs/respipe-vs-funcscan.md",
    "docs/ui/scenario-explorer-user-guide.md",
    "docs/ui/scenario-explorer-wireframe.md",
    "docs/wastewater-deconvolution-comparison.md",
    "docs/wastewater-probe-capture.md",
)


def _tmp_docs_repo(root: Path, body: str, baseline_keys: tuple[str, ...] = ()) -> Path:
    """A throwaway tracked docs tree plus a baseline file; returns the baseline path."""
    _init_repo(root)
    _doc(root / "docs" / "citing.md", body, cls="Reference")
    baseline = root / "docs" / "lint_baseline.txt"
    baseline.write_text("".join(f"{k}\n" for k in baseline_keys), encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return baseline


def test_the_real_repo_passes_the_guard(monkeypatch, capsys):
    """Happy path, through main(): no unbaselined finding anywhere in the tree."""
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(sys, "argv", ["check_docs.py"])

    assert check_docs.main() == 0
    assert "0 FAIL" in capsys.readouterr().out


@pytest.mark.parametrize("stub", PLACEHOLDER_STUBS)
def test_each_placeholder_stub_has_a_heading_a_sentence_and_a_status(stub):
    path = REPO_ROOT / stub
    assert path.is_file(), f"{stub} was written to satisfy a citation and is gone"

    assert check_docs.parse_header_class(path) == "reference"
    body = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(re.match(r"# \S", ln) for ln in body), "no level-1 heading"
    assert any(not ln.startswith(("#", ">")) and len(ln.split()) > 5 for ln in body), (
        "no descriptive sentence"
    )


def test_a_baseline_key_for_a_path_nothing_mentions_is_dead(tmp_path, monkeypatch):
    """Circular suppression: an absent path, no citation of it, and a key anyway.

    Run from inside the fixture with relative paths: keys are minted from the path
    as scanned, so an absolute tmp path would match no key and pass vacuously.
    """
    phantom = "pathref:docs/citing.md -> docs/nonexistent_invented.md"
    baseline = _tmp_docs_repo(tmp_path, "No path is named here.", (phantom,))
    monkeypatch.chdir(tmp_path)

    dead = _dead_baseline_keys(Path("docs"), Path("docs/STATUS.md"), baseline)

    assert dead == {phantom}


def test_a_baseline_key_for_a_live_citation_is_not_dead(tmp_path, monkeypatch):
    """The other direction, so the test above cannot pass by flagging everything."""
    live = "pathref:docs/citing.md -> docs/nonexistent_invented.md"
    baseline = _tmp_docs_repo(tmp_path, "See `docs/nonexistent_invented.md`.", (live,))
    monkeypatch.chdir(tmp_path)

    dead = _dead_baseline_keys(Path("docs"), Path("docs/STATUS.md"), baseline)

    assert dead == set()


def test_an_unbaselined_claim_about_a_document_nobody_wrote_fails(tmp_path, monkeypatch, capsys):
    baseline = _tmp_docs_repo(tmp_path, "The design lives in `docs/nonexistent_invented.md`.")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["check_docs.py", "--baseline", str(baseline)])

    assert check_docs.main() == 1
    out = capsys.readouterr().out
    assert "docs/nonexistent_invented.md" in out
    assert "1 FAIL" in out


def test_the_same_claim_passes_only_because_a_baseline_key_waives_it(tmp_path, monkeypatch, capsys):
    """Pins that the failing run above fails on the claim, not on some fixture accident."""
    key = "pathref:docs/citing.md -> docs/nonexistent_invented.md"
    baseline = _tmp_docs_repo(
        tmp_path, "The design lives in `docs/nonexistent_invented.md`.", (key,)
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["check_docs.py", "--baseline", str(baseline)])

    assert check_docs.main() == 0
    assert "0 FAIL" in capsys.readouterr().out
