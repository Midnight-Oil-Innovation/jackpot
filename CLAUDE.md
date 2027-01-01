> **Status:** Canonical — binding operating rules and Critical Rules for this repo.
<!-- last_verified: 2026-10-15 -->
<!-- verified_by: backfill -->
<!-- verified_against: f49a452 -->

# CLAUDE.md — jackpot-backend

## Project: JACKPOT

Pathogen genomics platform for genomic epidemiology, bioinformatics,
and public health research.

**Project context (April 2026 pivot):** JACKPOT is an independent project under
`Midnight-Oil-Innovation/jackpot`, licensed AGPL-3.0. The platform is
multi-deployment-target by design — production code is operator-agnostic and
serves **4** canonical install scenarios (A self-hosted commodity from laptop
to multi-lab agency, B HPC with Apptainer + Slurm + institutional storage, C
single-org cloud with Kubernetes, D CI test) with **federation, multi-tenancy,
and Indigenous data sovereignty as runtime configurations** (not separate
scenarios). Sovereignty-as-runtime-policy per `docs/architecture.md` §22
provides deletion-on-request, no-auto-publish defaults, federation off-by-default,
and CARE Principles compliance documented in
`governance/care-principles-and-tribal-data-sovereignty.md`. The
`jackpot init` CLI handles per-operator bootstrap (shipped in P0e).

Phase and per-item status live in `active_backlog.yaml` — the `status`
field on each entry (`shipped` / `open` / `blocked` / `blocked_external` /
`blocked_decision` / `tracked_not_scheduled`) is the only answer to
"what is done". **Do not restate phase status here.**

`blocked_decision` is the one status no session clears on its own: an
autonomous session that reached a design decision instead of a merge parks its
entry there and writes the question into `decision_needed`. It waits on a
person, not on another entry, so it carries neither `depends_on` nor
`blocked_by_external`.

This paragraph used to, carrying an as-of date. It was **accurate when
written** and expired four days later: at commit `015e26f` (2026-08-28) the
backlog had `p0f` at 3 shipped / 10 open and `P0c` blocked, exactly as the
prose said; the ten BYOP entries then shipped and nobody re-read a sentence
that had been true. Note which commit that was — the one that made
`active_backlog.yaml` canonical and left a prose copy of the same fact behind.
Establishing a single source of truth while keeping the second copy is the
whole defect.

The same commit shows it rots in both directions: that paragraph called P0b
complete (right) while the backlog entry for `P0b` still read
`tracked_not_scheduled` (wrong). Two representations of one fact were each
stale about a different phase on the same day. So the rule is not "trust the
backlog over the prose" — it is **do not write the fact down twice**. A claim
that needs an as-of date belongs in a generated file or nowhere. Same failure
the Current Baseline section documents for the test count.

---

## Autonomous Operating Mode

### Before Starting Any Work

1. Read issue #505 — the active spec, file ownership and provable erasure. It
   defines what is being built and in what order. `docs/pipeline_spec.md`
   (issue #451, closed) still records the pipeline, screening and detection
   decisions, the merge rules and what is frozen. For architecture read
   `docs/architecture.md`; for why a decision was made read `docs/adr/`; for
   what a term means read `CONTEXT.md`. (`spec.md` was demoted to a redirect
   stub on 2026-08-28 — it is no longer the specification.)
2. Find the next task in GitHub Issues. The spec is issue #505 and its
   sub-issues are the tickets, numbered `01` to `12b` in their titles. Take
   the lowest-numbered open one labelled `ready-for-agent` with no open
   blocker and no assignee, and assign it to yourself as your first write (`docs/agents/issue-tracker.md`, frontier query) and read its
   **Merge** section first: it says whether you merge it or it is a security
   stop the maintainer approves. Since 2026-12-29 `todo.md` and
   `active_backlog.yaml` are not the work source: do not take tasks from them
   and do not add entries to them. Their content will be reviewed and turned
   into specs in a later step; until then they are reference only.
3. Re-read this file (`CLAUDE.md`) — every Critical Rule applies at all times
4. Confirm the baseline is stable: `uv run pytest tests/ schema/tests/ cli/tests/` from the workspace root. The expected test count is `test_count` in `docs/STATUS.md` — never a number quoted in prose here or elsewhere. Coverage must stay at or above the CI threshold of 80%. The post-P0d 39% number we carried briefly was a pytest-cov misconfiguration (omit list wasn't reaching the report-time matcher); fixed by making `--cov-config=pyproject.toml` explicit in addopts — see `docs/learnings.md` "Coverage measurement bug" entry. P0e (`docs/architecture/jackpot-init-cli.md`) shipped `jackpot init` operator-bootstrap CLI plus 13 absorbed Phase 22 cleanup items; see the P0e entry in `docs/learnings.md`.

## Session-start checklist

**Run this as the FIRST action of any session involving file edits, git ops, schema work, or backlog edits.** Paste the output to the chat verbatim so Claude has verified state before proposing any commands. Applies in Claude Code, Claude in chat, and any other Claude surface. Skipping it is a Critical Rule N violation (pre-action state verification), regardless of how trivial the requested action appears.

```bash
# 1. Working tree + index state
pwd
git status

# 2. Origin divergence — has anything moved since last sync?
git fetch origin
BRANCH=$(git branch --show-current)
echo "=== local ahead of origin/$BRANCH ===" && git log --oneline "origin/$BRANCH..HEAD"
echo "=== origin ahead of local  ($BRANCH) ===" && git log --oneline "HEAD..origin/$BRANCH"

# 3. Recent history for context
git log --oneline -5

# 4. Worktree check (Critical Rule 61 — confirm you're in the worktree you think you are)
git worktree list
```

### What Claude does with this output

- **`git status` shows unexpected modified/staged files** (files Claude didn't author this session, files unrelated to the current task) → ask before proceeding. Don't assume the maintainer wants them included.
- **`origin/$BRANCH..HEAD` is non-empty** → local commits exist that aren't pushed. Warn before any `reset --hard` or destructive operation.
- **`HEAD..origin/$BRANCH` is non-empty** → origin has moved since last sync. Treat any uploaded files as STALE per Critical Rule N+3 (stale upload detection). Warn before any merge script run or backlog edit that depends on anchor strings — they may have shifted in the new commits.
- **`git worktree list` shows multiple worktrees** and the current `pwd` doesn't match the intended branch → stop, switch worktrees per Critical Rule 61 before continuing.

### When to re-run mid-session

- After the maintainer runs any terminal command Claude didn't propose (especially git operations).
- After any `git fetch` / `git pull` / `git push` / `git rebase` / `git reset`.
- Before any merge script run, even if the script ran successfully earlier in the session — anchors may have shifted.
- Before any `git commit -a -m`, to confirm only the intended files are modified/staged.

### When the maintainer can skip it

- Pure-conversation sessions with no file or git operations (asking questions, reviewing designs, drafting docs into chat).
- Read-only inspection sessions (`view`, `cat`, `grep` only).

If the session crosses from conversation into action — even a single edit — run the checklist first.

### Work Loop

- Take the **next open issue** per step 2 of Before Starting Any Work
- Cross-check it against `docs/architecture.md` and the relevant `docs/adr/` entry before writing code
- Write the code — no placeholders, no `# TODO`, no `# ... rest of code here`
- Run the relevant tests: `uv run pytest tests/test_{module}.py -v`
- If tests pass: commit with `git commit -a -m`, open the PR with `Closes #<issue>` in its body, move to the next issue once it merges
- If tests fail: fix and rerun — **never mark a task complete without passing tests**
- Every ~20 tasks: pause, review `docs/architecture.md` vs the current implementation for gaps,
  log findings to `docs/learnings.md`, and resolve all gaps before continuing

### Merge autonomy

Changed 2026-12-29 by maintainer decision (`docs/pipeline_spec.md` §5): the
stop list is now security only. Migrations, API contract changes and design
choices inside an agreed spec no longer stop.

Claude opens the PR, waits for CI and review, and **merges without asking**
for everything not on the stop list below, including:

- documentation, tests, fixtures, CI and lint/type configuration
- dependency bumps that pass `scripts/verify_licenses.py` and deptrust
- features and fixes, with their tests
- migrations (Alembic single-flight still applies)
- a change to an API contract or a response shape, marked breaking per the
  Commit Convention
- a new endpoint that reuses an existing permission check unchanged

Claude **stops and asks** for:

- anything under `backend/backend/authz/**`, `auth/guards.py`, or a route that
  adds, removes or moves a permission check
- a migration that creates or populates `authz_capability_grants` or
  `authz_policies`
- credentials, secrets, IAM, Terraform, or anything that changes what a
  deployment exposes
- a review finding at or above important that Claude believes is wrong
  (Rule 76)

The dividing line is not size, it is whether being wrong is recoverable by
reading the diff. A wrong docstring is visible; a wrong `WHERE` clause on a
visibility query returns 200 and tells nobody. On the 20 PRs of the September
review-triage run, three would have needed a human: the DENY/NULL composition,
the GKE control-plane default, and the access-request transition guard.

When Claude merges without asking it still reports the PR number, the merge SHA,
and what it changed — autonomy is about not blocking, not about going quiet.

### Test loop

Iterate with `uv run pytest <target> -q --no-cov -p no:cacheprovider -n auto`.
The `-n auto` matters: the full suite is 125s serially and 66s across workers.
Parallel runs give each worker its own testcontainers, which is why
`tests/storage/conftest.py` asks the OS for a free host port for
fake-gcs-server instead of pinning 4443 — a fixed port made storage tests fail
in a way that reads like a flake, whether the squatter was another xdist worker
or something unrelated on the machine.

The canonical pre-PR run stays serial and with coverage, because that is what CI
measures: `uv run pytest tests/ schema/tests/ cli/tests/ -q`. `-n auto` is not in
`addopts` on purpose — CI runners have fewer cores and that combination is
unmeasured there.

**Before committing anything that touches tests or migrations**, run
`uv run python scripts/gen_status.py && git add docs/STATUS.md`. The pre-commit
hook regenerates `docs/STATUS.md` and then fails the commit because a file
changed, so skipping this costs a second commit attempt every single time.

### Decision Rules

- **Never ask for confirmation** on anything resolvable by reading this file and running tests
- **Never lower the coverage threshold** — if a new file pulls coverage below 60%, add tests first
- **Never mark a task done** without `uv run pytest` showing it pass
- **Never write placeholder code** — every function must be fully implemented
- **Always use `uv run python` / `uv run python3`** — never bare `python` or `python3`; the shell aliases do not apply in Claude Code sessions. A sandboxed session prefers the pre-warmed venv instead, for the reasons in Rule 78
- When blocked on intent: check `docs/architecture.md` and `docs/adr/`, then the relevant section of this file,
  then log the question to `docs/learnings.md` and continue with the next unblocked task
- For non-trivial architectural changes: write the plan to `docs/learnings.md` and
  wait for explicit "Go" before proceeding

### Commit Convention

Use `git commit -a -m "type: description"` for every commit.
`-a` stages all tracked, modified files; new/untracked files still need `git add` first.
The `.pre-commit-config.yaml` ruff hooks run at commit time. If they auto-fix
files, the commit aborts; re-stage with `git add -u` and run the same
`git commit -a -m` again. To land fixes on the first attempt, optionally pre-run
`uv run ruff check --fix . && uv run ruff format .` before committing.
Valid types: `feat`, `fix`, `test`, `chore`, `refactor`
Examples: `git commit -a -m "feat: organizations router CRUD endpoints + tests"`
          `git commit -a -m "fix: conftest alembic migration in test DB setup"`

**A commit that removes or changes a public surface is marked breaking, with a
`BREAKING CHANGE:` footer, a `!` after the type, or both.** Conventional Commits
treats the two as equivalent and so does the release step. Public surface means anything outside this repository can observe: a
response field or status code, an endpoint path, a CLI flag or subcommand, an
env var or `jackpot.toml` key, a schema class/slot/enum value, a Helm value.
Renaming an internal function is not one; removing `version` from `/health`
(v5.1.0) is.

```
feat: /health reports app_version and schema_version separately

<body>

BREAKING CHANGE: /health no longer returns `version`. Read `app_version` for
the service version and `schema_version` for the data model's.
```

The footer goes in the trailer block at the end of the message, above
`Co-Authored-By:` so attribution stays the last line, one footer per breaking
change, and it states what a caller must now do differently — not that
something broke. A `!` after the type (`fix(init)!: ...`) is the short form;
a commit using it still carries the footer, because the footer is where the
"what must a caller do now" sentence lives and the `!` has no room for one.
It is load-bearing, not decoration: the release step reads both.
`git log --oneline -i -E --grep="breaking" --grep='^[a-z]+(\([^)]+\))?!:' main..development`
is run before every `development` → `main` PR and every hit needs a line in
that PR body (see the branching bullets under Current Baseline, below). Repeated
`--grep` flags are ORed. The first is `-i` for a reason: `--grep="[Bb]reaking"`
does not match an all-caps `BREAKING CHANGE:` footer, so a case-sensitive
pattern silently misses every commit this convention produces. It matches the
whole commit message, so a footer is found and the subject line does not have
to carry the word. The second exists because Conventional Commits makes
`!` sufficient on its own, and a `!` commit with no footer and no prose
contains neither word, so the first pattern alone cannot see it. Neither
pattern sees an unmarked commit: #309 made `validate_for_production` refuse to
boot on placeholder `iss`/`aud`, carried no footer and no `!`, and was only
found afterwards, in #318. Marking is the author's job; the grep only reads it. The PR
body is the only place a breaking change is communicated — there is no
changelog — so a missing footer is a breaking change that ships silently.

---

## Learning and Explanation Style

When implementing new patterns, routers, or non-trivial logic:
- Briefly explain **why** a design decision was made, not just what was done
- For new architectural patterns (e.g. first time using a new dependency), generate
  a short ASCII diagram showing how the pieces connect
- After implementing a router, offer a one-paragraph plain-English summary of
  what it does and what could go wrong — suitable for a code reviewer unfamiliar
  with the codebase
- When fixing a bug, explain the root cause before showing the fix

Do NOT over-explain trivial changes. Reserve explanations for non-obvious decisions.

After completing any router session or significant fix, append a new entry to
`docs/learnings.md` using this format:

    ## [Session/feature name] — [date]
    **What was built:** one sentence
    **Key decisions:** bullet list of non-obvious choices and why
    **Watch out for:** gotchas, edge cases, constraints to remember
    **ASCII diagram:** (if a new pattern was introduced)


---


## Tech Stack

- Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2
  (canonical version lives in `docs/STATUS.md`; both `backend/pyproject.toml`
  and `cli/pyproject.toml` pin `requires-python = ">=3.12"`)
- PostgreSQL (local dev) / Cloud SQL PostgreSQL (production) — operational
  database for all transactional workloads. Alembic, SQLAlchemy, and all
  queries work identically against both. Transition = connection string change.
- BigQuery (production only) — separate analytical layer for surveillance
  dashboards, turnaround reporting, and population-level queries. Populated
  via ETL from Cloud SQL. The FastAPI API never queries BigQuery directly.
  Not present in local dev. Month 3+ concern.
- MinIO (local) / GCS (production) — same boto3 code via
  `backend/storage/` (a multi-backend package since 2026-04-26).
  Transition = `STORAGE_ENDPOINT` env var: set (e.g.
  `http://minio:9000`) → S3-compatible mode; unset → GCS native.
- LinkML v4.4 schema: `schema/schema/jackpot_schema.yaml` (git submodule)
- Authentication: Google OAuth 2.0 + JWT httponly cookies (mock in local dev)
- Environment management: uv — never use pip directly
- Tests: pytest + testcontainers (real PostgreSQL container in tests)

### ruff version is pinned across three sources of truth

ruff is pinned to one specific version in three independent places that
all must match:

| Where | What |
|---|---|
| `.pre-commit-config.yaml` | `rev: v<version>` under `astral-sh/ruff-pre-commit` |
| `backend/pyproject.toml` | `ruff==<version>` in the `dev` dependency group |
| `cli/pyproject.toml` | `ruff==<version>` in the `dev` dependency group |

Plus `schema/pyproject.toml` if it lists ruff (currently does not).

After bumping the version in any of these places, **all** of them must be
bumped together, then everyone pulling the change must run:

```bash
uv run pre-commit clean
uv run pre-commit install --install-hooks
uv sync
```

This refreshes the pre-commit hook cache (which doesn't auto-detect
version changes) and the resolved lockfile.

Why this matters: pre-commit caches hook environments by config hash, not
by version. The result of misalignment is "lint clean locally, fails on
CI" — which bit PR #22 (P1) on its first run before the in-PR reformat
workaround. This permanent pin alignment (PR #N) prevents recurrence.

---

## Directory Structure

The post-P0d monorepo lives at `~/Projects/operation_jackpot/jackpot/`. It is the
canonical layout under `Midnight-Oil-Innovation/jackpot`. The previous
six-repo + git-submodule arrangement is gone; what used to be submodules
(`schema/`, `nf/`) is now subtree-merged at the top level.


**Why the doubled `schema/schema/` path?** Historical: pre-P0d the
`jackpot-schema` repo was a submodule that mounted at `schema/`, and
the YAML lived at `schema/jackpot_schema.yaml` inside the submodule.
P0d subtree-merged the repo's full content into top-level `schema/`,
preserving the same on-disk path. Backend code never references this
path directly any more — it imports `from jackpot_schema import
SCHEMA_YAML_PATH` (and the matching SCHEMA_JSON_PATH /
MAPPING_CONFIGS_DIR) from the workspace member.

**Pre-requisite files — must exist before first router session:**
`backend/responses.py` and `backend/notifications.py` must be created
before implementing any router. See the API Response Conventions and
Notification System sections in `backend/CLAUDE.md` for their exact
interfaces.

**Reference docs moved out of this file (2026-08-21 doctor pass):**
backend implementation conventions (API responses, pagination, audit
logging, background jobs, notifications, storage, testing patterns,
epiweek computation, GCP env-var mapping, Nextflow pipeline execution,
caching) now live in `backend/CLAUDE.md`. GKE autoscaling and disaster
recovery now live in `deploy/CLAUDE.md`. The LLM support assistant
design now lives in the `llm-assistant-design` skill. They load
automatically when you work in those directories or invoke that skill —
no need to read them proactively otherwise.

---

## Current Baseline

- **Test count, Python version, schema version, and Alembic head are NOT
  restated here.** `docs/STATUS.md` is the single canonical source for all
  four, regenerated by `make status`. Read it instead of trusting a number
  written in prose — this block previously carried a test baseline that was
  stale by several hundred tests, and `spec.md` carried three mutually
  contradictory ones before it was demoted on 2026-08-28.
- **Coverage** must not fall below the CI threshold of 80%. The pre-P0d 86.99% baseline was
  briefly under-reported as 39% due to a pytest-cov misconfiguration
  (omit list wasn't reaching the report-time matcher because
  `--cov-config=pyproject.toml` wasn't explicit in addopts). Fix landed
  post-Phase-22; see `docs/learnings.md` "Coverage measurement bug"
  entry for the full diagnosis. CI threshold is now 80%.
- Health check local: `curl http://localhost:8000/health` →
  `{"status":"ok","app_version":"<app>","schema_version":"<schema>","project":"JACKPOT","database":"connected"}`.
  Two version fields since v5.1.0, and the numbers are placeholders on purpose
  per the first bullet of this block — `app_version` is
  `backend/backend/version.py`, `schema_version` is the LinkML schema's own
  `version:` key. They disagree with each other by design; they are different
  things.
- Health check staging (via `kubectl port-forward`): identical envelope
- All 27 database tables loaded in PostgreSQL via Alembic; baseline
  migration `5adf11b77c19` seeds operator-agnostic Example Org/Lab/
  admin/Sequencing Lab/Reference Lab directly (P0e A.3); the 3 rename
  migrations after it are historical-no-op on fresh installs.
- The `jackpot init` CLI (P0e) bootstraps an instance from a fresh clone
  in under 10 minutes — see `docs/architecture/jackpot-init-cli.md`. The
  pointer this used to carry, to `docs/install/quickstart.md`, was dead <!-- drift-ok: `docs/install/quickstart.md` the sentence is about its deletion -->
  and this bullet said the file "never existed". It did: added
  2026-05-01 in `c372960` (121 lines, P0e B.4), deleted 2026-05-16 in
  `f9260e8` ("reference documentation reorg", 134 lines removed), with
  no successor and no inbound-reference sweep. Which is the ordinary
  shape of a stale path and worth one line here, because the claim that
  a doc never existed is the one claim nobody re-checks — it reads as
  already investigated.
  **The taxonomy is four scenarios** (ADR-0002: A self-hosted commodity,
  B HPC, C single-org cloud, D CI test). `jackpot_scenarios` and the CLI
  agree with that as of `B-SCENARIO-TAXONOMY-SPLIT`; ADR-0017 carries the
  retirement mapping for D, E, F and T plus the compose-profile axis, and
  `tests/test_scenario_taxonomy_guards.py` is what keeps the registry, the
  `ScenarioCode` type and `docker-compose.yml` from drifting apart again.
- **Branching workflow (formally adopted, May 2026):** long-lived
  `development` integration branch.
  - **Feature branches** are cut from `development` and PR back into
    `development`. Squash-merge, delete the branch.
  - **`development`** is the integration branch. Every feature lands
    here first. CI runs on every push and on every PR targeting
    `development`. `development` is allowed to be temporarily
    inconsistent between merges — that is the point of having it.
  - **`main`** represents released code. `development` → `main` is a
    deliberate release act — open a PR from `development` to `main`
    when a coherent batch of features is ready to ship, review the
    aggregate diff, **merge-commit — never squash**. Squashing a
    release orphans `main`'s history from `development` and makes
    every subsequent release PR conflict on any file both sides
    touched since (release #99 did this; #118 required a
    reconnecting back-merge to fix). CI runs on PRs to `main` as a
    safety net.

    Before opening a release PR, run:

    ```bash
    git log --oneline -i -E --grep="breaking" --grep='^[a-z]+(\([^)]+\))?!:' main..development
    ```

    The second pattern catches `type!:` / `type(scope)!:` subjects, which
    Conventional Commits treats as breaking with or without a footer.
    Every hit needs a line in the release PR body. That PR is the
    *only* place a breaking change is communicated: there is no
    changelog, and per `access_model.md` §10 there is no installed
    base to notify — JACKPOT is pre-production by deliberate
    decision, which is also why compatibility shims are refused
    rather than written. Derived from commit history on purpose; a
    changelog file would be a second home for a fact nothing
    regenerates. First real operator deployment ends that premise
    and needs an actual deprecation practice — `B-DEPRECATION-1`.
  - **`staging`** is push-triggered for the GCP staging deploy
    (`.github/workflows/deploy-staging.yml`). Promote
    `development` → `staging` to test the integrated stack in cloud,
    then `staging` → `main` (or `development` → `main` directly,
    if the staging slot has already validated that commit) for
    release.
  - **Production deploys** are `workflow_dispatch`-only with a
    Required-Reviewer gate (`deploy-production.yml`). The branch
    flow does not auto-deploy to production.
  - Never push directly to `main` or `staging`. Do not bypass the
    `development` integration step except for emergency fixes,
    which still require a PR (just retroactive).
  - **PR #1 (F-1, 2026-05-03)** and **PR #4 (this housekeeping
    batch)** were the last two PRs cut against `main` directly —
    historical artefacts of the interim period before this decision.
    All subsequent PRs target `development`.

Do not regress the test count or coverage without a deliberate reason.
Do not lower the 80% threshold without a documented architectural
decision.

---

## Critical Rules — Read Every Rule Before Making Any Change

**1. PermissionGroups enum values are sacred.**

DO NOT rename: `"Platform Admin"`, `"Lab Director"`, `"Lab Collaborator"`,
`"Lab Reader"`, `"Bioinformatics User"`, `"Data Analyst"`.

**2. All database schema changes go through Alembic.**
`db/SCHEMA.sql` is a read-only reference snapshot — never edit it; the
Alembic chain is the single source of truth (Critical Rule 52).
JACKPOT uses raw SQL, not SQLAlchemy ORM models, so `--autogenerate` will
fail with "no MetaData object". Always use the manual form instead:
Command: `uv run alembic revision -m "description"` (no --autogenerate)
Then hand-write the `upgrade()` and `downgrade()` functions in the generated file.

**3. Regenerate Python models after any schema change.**
Command: `uv run gen-pydantic --pydantic-version 2 schema/schema/jackpot_schema.yaml > backend/models_generated.py`
Then apply the boolean keyword patch — see Critical Rule 20.
Note the doubled path — `schema/schema/` — explained in the directory structure section above.

**4. Every state-changing endpoint calls `log_audit()`.**
Import from `audit.py`. Use the action name constants (`CREATE_SAMPLE`, etc.).

**5. `sequencing_lab` is NOT a static enum.**
Validated at runtime against the `sequencing_labs` database table.
Unknown values: return 422 with a message directing the user to the request workflow.

**6. All API routes must be prefixed `/api/v1/`.**
Each router file sets its own `prefix` (e.g. `prefix="/api/v1/samples"`).
When registering in `main.py`, do NOT add a prefix again — it will double
to `/api/v1/api/v1/samples`.

**7. Use `uv run` for all Python commands. Never `pip`, never activate venv.**
Inside the srt sandbox a sandboxed session uses the pre-warmed `.venv`
instead, and `scripts/run-py` picks whichever works. See Rule 78.

**8. `external_case_id` is required for HumanSample. It is NOT the same as `case_id`.**
`external_case_id` = operator-issued anonymized ID or exemption code.
`case_id` = generic non-host public health case identifier (CDC NEDSS etc.).

**9. Epiweek is computed at ingest, never by the user.**
Call `compute_epiweeks(date_collected)` from `epiweek.py` before every DB write.

**10. `fastq_r1_uri` and `fastq_r2_uri` are convenience fields, not the source of truth.**
The `sample_files` table is the canonical per-file registry.
These columns are auto-populated by `get_convenience_uris()` from `file_detector.py`
for simple 2-file paired runs only.

**11. Never parse filenames anywhere except `file_detector.py`.**
All NGS filename logic lives exclusively in `backend/file_detector.py`.

**12. Supported file extensions: `.fastq`, `.fq`, `.fasta`, `.fa`, `.fna` + `.gz`/`.bz2`.**
To add a new extension: edit `_FASTQ_BASES` or `_FASTA_BASES` in `file_detector.py` only.

**13. Never write `from jose import jwt`. Use `import jwt` (PyJWT), and never
call `jwt.decode()` on a JACKPOT token directly.**
The installed package is `pyjwt[crypto]`; `python-jose` was removed (it pulled
in the unmaintained `ecdsa`). Every verifying decode goes through
`decode_token()` in `auth/oauth.py`, which pins `algorithms=["HS256"]` and
requires `exp`, `iss`, `aud`, `sub` and `type`. Pass `expected_type="access"`
or `"refresh"` — the seam checks the claim so a call site cannot forget to.
Catch `jwt.InvalidTokenError` (PyJWT's equivalent of jose's `JWTError`), with
`jwt.ExpiredSignatureError` or `InvalidTokenTypeError` first where either
needs its own message. A new token-handling file calls `decode_token()` — it
does not re-specify the options.

**14. Never break the lazy engine pattern in `database.py`.**
`database.py` uses `_engine = None` at module level and creates the engine
inside `_get_engine()` on first call. It exposes `reset_engine()` which
test fixtures call to force reconnection to the testcontainer URL.
If the engine is created at import time, all database tests will fail
because the engine connects to `localhost:5432` before the testcontainer starts.
Do not change the initialization pattern without understanding this.

**15. Implementing a stub router: replace, don't append.**
Every router in `backend/routers/` starts as a 5-line stub returning
`{"status": "not implemented"}`. When implementing a router, replace the
entire file. After implementing, add the router import and
`app.include_router()` call to `backend/main.py`.

**16. `surveillance_relevant` is always computed by `compute_surveillance_relevant()`
in `validator.py`.**
Never set this field directly in a router. The validator is the only
place that reads from `reportable_organisms` and applies metagenomics
target_organisms logic. Ingest endpoints call the validator and use the
returned value.

**17. `quality_status` is always set by `compute_quality_status()` —
never hardcoded in routers.**
The validator returns a `ValidationResult` with a `tier` integer (1, 2, or 3).
`compute_quality_status(validation_result)` converts that to the string
("PRELIMINARY", "ANALYZABLE", "SUBMITTABLE"). Routers call this function —
they never write quality_status strings directly.

**Tier logic (corrected Session 3):**
- SUBMITTABLE gates on field presence only — no date precision constraint.
  NCBI BioSample and GISAID both accept YYYY, YYYY-MM, and YYYY-MM-DD.
- ANALYZABLE requires month-or-better date precision for time-series.
- Tiers are partially orthogonal: a sample can be SUBMITTABLE but not
  ANALYZABLE (year-only date with all other fields present).
- host_age and host_sex are conditional on source_type == "Human".
  Non-human source types can reach SUBMITTABLE without them.

**18. `scrub_status = 'SKIPPED'` is set in one place: `compute_scrub_status()`
in `validator.py`, for a sample with no FASTQ among its files.**
Ingest endpoints must not set `scrub_status = 'SKIPPED'` under any other
circumstance, and there is no action that excuses a sample with reads from
scrubbing: the override workflow this rule used to describe (a request a Lab
Director approves, auto-denied after 48 hours) was never built, and its unused
state machine was removed in #498. `scrub_status = 'COMPLETE'` is likewise set
in one place, the scrubber run's result load in `result_loading.py`.

**19. One CSV row = one sample. Files are associated via `file_detector.py`
pairing logic, never by requiring per-file rows from the user.**
The `files` column in any CSV or metadata form is semicolon-delimited
within a single cell: `AZ-001_R1.fastq.gz;AZ-001_R2.fastq.gz`.
`file_detector.py` is called on the parsed file list for every ingest path.
Never write file parsing or pairing logic in a router.

**20. `gen-pydantic` requires two steps after every run:**
(1) Always use the `--pydantic-version 2` flag:
    `uv run gen-pydantic --pydantic-version 2 schema/schema/jackpot_schema.yaml > backend/backend/models_generated.py`
(2) Apply the boolean keyword patch AND trailing newline fix immediately after:

```python
from pathlib import Path
content = Path('backend/models_generated.py').read_text()
# Boolean keyword patch — gen-pydantic emits True/False as enum member names
# which are Python keywords and cause SyntaxError on import
content = content.replace('\n    True = "True"',   '\n    true = "True"')
content = content.replace('\n    False = "False"', '\n    false = "False"')
# Trailing newline — pre-commit end-of-file-fixer requires it
content = content.rstrip('\n') + '\n'
# Trailing whitespace — gen-pydantic indents blank lines inside class bodies,
# which pre-commit's trailing-whitespace hook strips. Without this the diff is
# ~950 lines of pure whitespace churn on every regen.
content = "\n".join(line.rstrip() for line in content.split("\n"))
Path('backend/models_generated.py').write_text(content)
print('Patched.')
```

Both fixes are applied automatically by `schema_update.py`. When running
manually, always apply both in the same step — never commit
`models_generated.py` without the patch applied or the pre-commit hooks
will modify the file and block the commit.

`models_generated.py` is excluded from ruff linting (generated code).
Never edit it manually — always regenerate then patch.

**21. Sequencing lab → JACKPOT lab linkage uses `sequencing_lab_assignments`.**
The `sequencing_labs` table (the registry of physical sequencing facilities)
and the `labs` table (JACKPOT organizational units) are linked via a join
table `sequencing_lab_assignments` (sequencing_lab_id, lab_id). A single
sequencing facility may serve multiple JACKPOT labs. This join table is
used by the Globus deposit-first workflow to identify which Lab Directors
to notify when files arrive from a given sequencing facility.

**22. Background jobs are implemented in `backend/jobs.py` using APScheduler.**
Jobs are started in `backend/main.py` at application startup using
`AsyncIOScheduler`. Jobs are idempotent — running twice = same result as
running once. Every job can also be triggered manually via
`POST /api/v1/admin/jobs/{job_id}/run` (Platform Admin only) for local dev.
Never use `asyncio.create_task()` directly in routers for deferred work —
always add a job to the scheduler.

**23. All list endpoints use `backend/pagination.py` — never raw OFFSET/LIMIT.**
See the Pagination Convention section. The `select-all-N-results` bulk
select uses `?select_all=true` which returns IDs only, no pagination.

**24. All responses use `backend/responses.py` helpers — never raw dicts.**
See the API Response Conventions section. Every router imports `success`,
`success_list`, `success_message`, and `error` from `backend/responses.py`.
The response envelope shape is fixed — routers never construct it manually.

Auth is the same story: routers take their identity and authorization from
`get_current_user`, `require_platform_admin`, `require_lab_director`, and
`require_lab_access` in `backend/auth/guards.py` — never by re-deriving
membership inline.

**25. Every pipeline run gets an isolated GCS work directory.**
Format: `gs://jackpot-work/{run_id}/work/`. Never share workDir between runs.
The run_id is always passed as a Nextflow parameter by the launch endpoint.
Stored in `pipeline_runs.work_dir` for `-resume` support.

**26. The Nextflow config is always generated per-run by the launch endpoint.**
Never use a static `nextflow.config` for JACKPOT pipeline runs. The launch
endpoint templates the config with run_id, API URL, weblog URL, result URL,
and pipeline token. Written to a temp file and passed via `-c jackpot_run.config`.

**27. `resourceLabels` must be included in every generated Nextflow config.**
Labels `jackpot_run_id`, `jackpot_lab`, `jackpot_pipeline` are required for
GCP Billing cost attribution and the JACKPOT billing dashboard. Never omit.

**28. Minikube is for JupyterHub only. Docker Compose is the primary dev environment.**
Do not run jackpot-backend, postgres, or minio in minikube. JupyterHub pods
reach the Docker Compose API via `minikube tunnel`. This separation mirrors
the production topology where JupyterHub and the API are separate services.

**29. On Apple Silicon, use `PIPELINE_EXECUTOR=gcp_batch` for pipeline testing.**
Many bioinformatics containers are x86-only. GCP Batch VMs are x86 by
default, avoiding ARM compatibility issues. Spot instances make this cheap
for short test runs. Only use `PIPELINE_EXECUTOR=local` for pipelines
verified to have ARM-compatible containers.

**30. Pipeline compute runs on GCP Batch, not GKE pods.**
Never submit Nextflow tasks as GKE pod workloads. GKE runs only the
Nextflow controller process (~2CPU/4GB) in the api-pool. All task compute
is submitted to GCP Batch by Nextflow directly.

**31. Automatic scrubbing is opt-in per uploader and goes through the queue —
never launch scrubber runs from an ingest endpoint.**
Scrubbing is a pipeline. A person launches it, or the uploader turns on
`PUT /api/v1/users/me/auto-scrub` and ingest marks each of their new samples
`auto_scrub_status = 'QUEUED'` (`_insert_sample`, never from request data).
`scrub_status = 'PENDING'` is not the queue: every sample with reads is
`PENDING` until someone scrubs it. `run_scrubber_queue_job()` calls
`auto_scrub.run_queue()`, which launches one run per queued sample through
`launch_run()` as the uploader, so `pipeline:run` and `sample:read_detail` are
asked again at launch time, and keeps at most `SCRUBBER_MAX_CONCURRENT`
(`settings.scrubber_max_concurrent`, default 10) of its runs in flight. A
failed run is not retried by the queue.

**32. Scrubber GKE Jobs run on the scrubber-pool using spot nodes.**
The scrubber Job manifest must include nodeSelector for scrubber-pool and
toleration for spot nodes. Scrubber is restartable — if a spot node is
preempted, the sample stays IN_PROGRESS and the job is resubmitted by
the queue job on its next cycle.

**33. Never use per-pod in-memory caching for data shared across API replicas.**
In multi-pod GKE deployments, per-pod dicts create cache inconsistency.
Use `backend/cache.py` which routes to Redis (production) or a simple
dict (local dev) based on SEARCH_CACHE_BACKEND. Only external search
results are cached. Never add new cache categories without discussion.

**34. No Celery. No Redis as a task broker or result backend.**
JACKPOT uses GCP-native services for async work: GCP Batch (pipelines),
GKE Jobs (scrubber, SRA downloads), Cloud Scheduler (background jobs),
Cloud Tasks (future email). Redis is used only as a shared cache for
external search results via backend/cache.py.

**35. Never disable PITR on the Cloud SQL instance.**
Point-in-time recovery is the primary defense against bad migrations.
It must always be enabled. If a migration is about to run that you're
uncertain about, note the current timestamp before running it so you
know exactly where to restore to if needed.

**36. After any database restore, always run `uv run alembic upgrade head`.**
A restored database may be behind the current schema version. Never
operate JACKPOT against a database that hasn't been brought to the current
migration head after a restore. Check with `uv run alembic current`.

**37. Never manually configure GCS bucket settings in the GCP console.**
All bucket configuration (versioning, lifecycle rules, Object Lock,
IAM) is defined in jackpot-iac/terraform/gcs.tf. Manual console changes
will be overwritten on the next `terraform apply` and create drift between
the IaC and the actual state. Make changes in Terraform, apply, commit.

**38. Never enable versioning on jackpot-work bucket.**
The Nextflow work directory bucket has a 90-day lifecycle rule that
deletes stale task caches. Versioning would conflict with this rule and
accumulate unbounded storage costs. jackpot-work is intentionally
ephemeral — pipelines are restartable via -resume.

**39. All PATCH endpoints use `model_dump(exclude_none=True)` for partial updates.**
Build a dict of only the supplied fields using Pydantic's model_dump with
exclude_none=True. Construct the UPDATE statement dynamically from that dict.
Never UPDATE all columns unconditionally — only update what was supplied.
Example pattern:
```python
updates = payload.model_dump(exclude_none=True)
if not updates:
    raise HTTPException(status_code=400, detail="No fields to update.")
set_clause = ", ".join(f"{k} = :{k}" for k in updates)
updates["id"] = resource_id
row = execute_write(f"UPDATE table SET {set_clause} WHERE id = :id RETURNING *", updates, conn)
```

**40. All INSERT and UPDATE statements use RETURNING to get back the row.**
Never do a separate SELECT after a write. Use PostgreSQL's RETURNING clause
in execute_write() calls to return the created or updated row directly.
Always use `RETURNING *` unless only specific columns are needed.
Example: `INSERT INTO samples (...) VALUES (...) RETURNING *`
This applies to every router — never write a row and then SELECT it back.

**41. Routers use `get_db_dep()` with `Depends()` for database access.**
Import `get_db_dep` from `backend.database` and `Depends` from `fastapi`.
Pass the session as `conn` to `execute_write()`, `log_audit()`, and
`create_notification()` so all writes share one transaction — if any
write fails, all roll back together.
```python
from fastapi import APIRouter, Depends
from backend.database import execute_query, execute_write, get_db_dep
from backend.audit import log_audit, AuditActions
from backend.responses import success, error

router = APIRouter(prefix="/api/v1/organizations", tags=["organizations"])

@router.post("/", status_code=201)
def create_org(payload: OrgCreate, db=Depends(get_db_dep)):
    row = execute_write(
        "INSERT INTO organizations (display_name) VALUES (:name) RETURNING *",
        {"name": payload.display_name},
        conn=db,
    )
    log_audit(
        action=AuditActions.CREATE_ORG,
        actor_id=current_user["id"],
        resource_type="organization",
        resource_id=str(row[0]["id"]),
        before=None,
        after=row[0],
        metadata=None,
        db_conn=db,
    )
    return success(data=row[0], status_code=201)
```

**42. Templates are generated artifacts — never hand-maintained.**
CSV/XLSX templates are generated from the LinkML JSON Schema by
`backend/template_generator.py`. Templates are produced along two axes:
source_type (12 types) × tier (PRELIMINARY/ANALYZABLE/SUBMITTABLE), with
an optional metagenomics overlay. The template endpoints are public (no
auth required). Never create template files manually in the repository.
If a field is missing from a template, fix the schema — the generator
will pick it up automatically.

**43. DLP metadata scan runs on all free-text fields before DB commit.**
`backend/dlp_scanner.py` scans every string field not backed by an enum
for PII (names, emails, SSNs, MRNs, phone numbers) via GCP Cloud DLP API.
`pii_scan_status` works like `scrub_status`: FLAGGED samples are stored
but blocked from queries, pipelines, and export until a Lab Director
overrides or the submitter fixes the flagged fields. In local dev,
`DLP_ENABLED=false` (default) bypasses the scan and returns CLEAN.
Exception: `pi_name` is excluded from the PERSON_NAME check because
it is expected to contain a name.

**44. Alembic must reach head from an empty database.**
The full database schema must be reachable via `alembic upgrade head`
from a completely empty PostgreSQL instance. No migration in the chain
may assume the existence of tables created outside the Alembic graph.

Q-9 closed this with the baseline migration `5adf11b77c19` (which
embeds the v4.1 DDL formerly in `db/init.sql`). The local Compose
postgres no longer mounts an init script, and the api container runs
`alembic upgrade head` on startup via `backend/entrypoint.sh`.

**How to enforce.** When adding any Alembic migration, test it locally
against a fresh empty database:

```bash
docker compose down -v && docker compose up -d
docker compose logs -f api  # expect "alembic upgrade head" then uvicorn
curl http://localhost:8000/health
```

If this fails with "relation does not exist" or similar, the chain
depends on pre-existing state. Fix by either adding the missing DDL
to the baseline migration (only when correcting a bug — never to
sneak in schema changes), or by making the dependent migration create
what it needs.

See also Critical Rule 52.

**45. `list[str]` Settings fields require a multi-form validator.**
When declaring a `list[str]` or similar field in `backend/config.py`'s
`Settings` class, always pair it with a
`field_validator(mode="before")` that accepts (a) a real list, (b) a
JSON-array string, (c) a comma-separated string, and (d) an empty
string. Use `Annotated[list[str], NoDecode]` to disable pydantic's
eager JSON parsing.

**The correct pattern** (applied to `cors_origins` in Q-10; see
`backend/config.py` for the live reference):

```python
from typing import Annotated
from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode

class Settings(BaseSettings):
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:8501",
        "http://localhost:4200",
    ]

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, v):
        import json
        if v is None or v == "":
            return []
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                try:
                    return json.loads(s)
                except json.JSONDecodeError as e:
                    raise ValueError(
                        f"cors_origins looks like JSON but won't parse: {e}"
                    ) from e
            return [item.strip() for item in s.split(",") if item.strip()]
        raise ValueError(f"cors_origins must be str or list, got {type(v).__name__}")
```

See also Critical Rule 53.

**46. `nf/` submodule is runtime-only — backend never imports across the boundary.**
The `jackpot-nf` submodule at `nf/` ships Nextflow processes, parsers,
plugins, and result schemas that run inside GCP Batch containers. The
backend MUST NOT import any module from `nf/` at Python import time.
Anything the backend genuinely needs from nf is vendored into the
backend package and kept in sync via explicit code review (Q-11 closed
this for `RESULT_SCHEMAS` — see `backend/pipeline_schemas/`).

`backend/routers/pipelines.py` imports `RESULT_SCHEMAS` from
`backend.pipeline_schemas`, never from `nf/shared/schemas`. The
`Dockerfile.api` does NOT `COPY nf/`, and `.dockerignore` excludes
`nf/` from the build context.

**Required in CI checkout:** `submodules: recursive` on
`actions/checkout@v4` is still needed for the `schema` submodule (the
LinkML source) — but `nf/` is no longer required for the backend
build. CI workflows that only test/build the backend can skip `nf/`.

**Required in git config:** `.gitmodules` for `jackpot-backend` must
reference `git@github.com:<your-org>/jackpot-nf.git`, never a local
filesystem path. Same applies to the `schema` submodule.

See also Critical Rule 54.

**47. Never paste across secret types.**
GitHub Actions secrets, GCP Secret Manager entries, and Google OAuth
client credentials are visually similar strings but completely
different secret types. Before `gh secret set` or
`gcloud secrets versions add`, cross-check the prefix of the value
against the expected type for the secret.

**Known prefixes:**

| Prefix | Secret type |
|--------|-------------|
| `ghp_` | GitHub classic PAT |
| `github_pat_` | GitHub fine-grained PAT |
| `GOCSPX-` | Google OAuth client secret |
| `AIza` | Google API key |
| `sk-` | OpenAI API key (if ever used) |
| 40-char hex | Generic session / secret key |

Session 5 had `CROSS_REPO_PAT` (which must be a GitHub PAT) silently
overwritten with a Google OAuth client secret during an unrelated
Secret Manager edit. The workflow kept failing with 401s for hours
because every other system assumed the secret was valid.

**Verification step** — add as a temporary debug step when a
secret-based auth fails in CI:

```yaml
- name: Debug PAT
  env:
    GH_PAT: ${{ secrets.CROSS_REPO_PAT }}
  run: |
    echo "PAT length: ${#GH_PAT}"
    echo "PAT prefix: ${GH_PAT:0:8}..."
```

**48. `yaml.safe_load` is not a valid CI YAML linter.**
Do not trust `python3 -c "import yaml; yaml.safe_load(...)"` alone to
verify a GitHub Actions workflow file is valid. PyYAML accepts duplicate
mapping keys silently (last-wins). GitHub's own workflow validator
rejects duplicate keys, so a file that parses locally will still fail
at 0s elapsed in Actions.

Session 5 had a workflow edit that produced two adjacent
`submodules: recursive` lines. PyYAML reported success. GitHub rejected
it. Two wasted push attempts.

**Better verification:**

1. Read the diff carefully before committing. Duplicate keys are
   visually obvious if you're looking.
2. After pushing, watch `gh run list` for 0s-elapsed failures — that
   pattern almost always means the workflow file itself is invalid to
   Actions.
3. For structural confidence, check that every `with:` block has
   exactly one entry per key.

**49. Helm `--wait` timeouts leave the release in `pending-*`.**
Deploys using `helm upgrade --wait --timeout <N>m` may leave the release
stuck at `pending-upgrade` status on timeout. Before the next deploy,
check `helm history <release>` and roll back to the last `deployed`
revision if the most recent is `pending-*` or `failed`.

Helm doesn't auto-rollback on timeout — it considers the deploy
incomplete. Subsequent upgrade attempts silently no-op because the
release is mid-transaction.

**Recovery:**

```bash
helm -n <ns> history <release>    # note the last "deployed" revision
helm -n <ns> rollback <release> <rev>
helm -n <ns> status <release>     # verify STATUS: deployed
```

**Related backlog:** Q-15 in `todo.md` — add `--atomic` to the workflow,
or a cleanup step that auto-rolls-back before each upgrade attempt.

**50. Streamlit `frontend` package must be importable from `/app`.**
The Streamlit UI lives in `jackpot-backend/frontend/` and uses absolute
imports like `from frontend.lib.session import current_user`. Streamlit
sets `sys.path[0]` to the script's directory — i.e. `/app/frontend/`
inside the container — which does NOT put `frontend` itself on the path.

**The container layout must be:**

```
/app/
├── frontend/
│   ├── __init__.py
│   ├── app.py
│   ├── lib/
│   ├── pages/
│   └── components/
└── (other source dirs)
```

**Dockerfile.ui** must preserve the package name:

```dockerfile
COPY frontend/ ./frontend/               # NOT: COPY frontend/ .
CMD ["/opt/venv/bin/streamlit", "run", "frontend/app.py", \
     "--server.port=8501", "--server.address=0.0.0.0"]
```

**docker-compose.yml `ui` service** must mount the package correctly
and set PYTHONPATH:

```yaml
ui:
  build:
    context: .
    dockerfile: Dockerfile.ui
  environment:
    API_BASE_URL:    http://api:8000
    ENV:             local
    MOCK_USER_EMAIL: admin@example.org
    PYTHONPATH:      /app                  # REQUIRED
  volumes:
    - ./frontend:/app/frontend             # NOT: ./frontend:/app
    - ./schema:/app/schema
```

Do **not** add a `command:` directive to the compose service — it will
override the image's CMD. Let the Dockerfile's CMD drive.

**`MOCK_USER_EMAIL` must be set on BOTH the `ui` and `api` services.**
The UI client ships `X-Mock-User-Email` as a parity header, but the
actual identity lookup happens server-side via
`os.getenv("MOCK_USER_EMAIL")` on the API container.

Session 5's UI debugging resolved six distinct bugs that all trace back
to violations of this rule — Dockerfile flattening the layout, compose
mount overriding the image layout, explicit `command:` overriding the
CMD, missing PYTHONPATH, `ApiClient` reading only `JACKPOT_API_URL`
(not `API_BASE_URL`), and mismatched `MOCK_USER_EMAIL` between
services. `frontend/lib/api.py`'s `ApiClient` now reads both env var
names as fallbacks; keep that behavior.

Rule 51 — Pyright LSP runs live during Claude Code sessions.
Configuration lives at ./pyrightconfig.json. Excludes
models_generated.py (generator output, hand-patched per Rule 20) and
generated migration files. If Pyright flags an error on a PR, fix it
before merging — don't # type: ignore without explaining why in the
comment.

**52. The full schema must be reachable via `alembic upgrade head` from
an empty database.** Never depend on `db/SCHEMA.sql` (or any other SQL
file) running before Alembic in any deployment target. Alembic is the
single source of truth.

`db/SCHEMA.sql` is a regenerable reference snapshot for humans
reviewing the schema; it has no role at runtime. The baseline
migration `5adf11b77c19` is what builds an empty DB. See Rule 44 for
the empty-DB upgrade test.

**53. List-typed Settings fields need multi-form validators.**

Any list-typed Settings field that may be populated from an env var
must use `Annotated[list[*], NoDecode]` plus a
`@field_validator(mode="before")` that accepts JSON arrays,
comma-separated strings, empty strings, and real lists.
Pydantic-settings v2 unconditionally `json.loads()` list fields
otherwise, which is what crashed the staging Alembic Job in Session 5.

See Rule 45 for the worked code template.

**54. Backend code MUST NOT import from sibling repos via sys.path manipulation.**

Anything the backend needs at import time must live inside the
`backend/` package. Cross-repo Python (e.g. nf-iridanext result
schemas) is vendored into `backend/` and kept in sync via explicit
code review, not via import-time path tricks. Any tool that
evaluates backend code without the sibling repo present (linting
in CI, tests in sandboxes, backend-only docker builds) must work.

**55. Production code is operator-agnostic — no operator-specific values in source.**

JACKPOT is multi-deployment-target (four install scenarios — ADR-0002). Production code MUST NOT
hardcode any of these:

- Organization names ("Acme Public Health", "Midnight-Oil-Innovation", any specific lab name)
- Email domains, contact addresses, or admin handles
- Jurisdiction-specific reportable-organism lists (the 62-value seed set is a default reference, not a constant)
- GCP project IDs, region names, bucket names, or any infrastructure identifier
- Globus endpoint IDs, NCBI submitter accounts, GISAID credentials
- File-naming conventions specific to one sequencing lab

Anything in the above list comes from one of three runtime sources:

1. **Environment variables** (set per-instance, e.g. `JACKPOT_ORG_NAME`, `GCP_PROJECT_ID`)
2. **Database tables** (seeded at install time by `jackpot init`, mutable by Platform Admins via admin UI — `organizations`, `sequencing_labs`, `reportable_organisms`, `lab_pipelines`, etc.)
3. **Operator config files** (per-deployment YAML/JSON loaded at startup, e.g. `config/operator.yaml`, never committed to the source tree of the operator-agnostic monorepo)

If you find yourself about to write `if org_name == "Acme Public Health" or `BUCKET = "jackpot-raw-prod-1234"` in production source — STOP. That value belongs in env vars, the database, or operator config. Tests can use fixtures with operator-shaped values, but the values themselves stay in the test fixtures, not in production modules.

The `jackpot init` CLI (P0e) is the only place where operator-specific values are *learned* — the CLI prompts for them and writes them into env vars, the database, and operator config. Production code reads from those three sources and stays clean.

**Enforced, not trusted to this rule.** `scripts/check_operator_strings.py` is
a denylist over every tracked text file — source, tests, migrations, YAML, HTML
and `docs/archived/` included — wired into `.pre-commit-config.yaml`,
`guardrails.yml`, and `tests/test_operator_strings.py::test_the_live_repo_is_clean`
so `--no-verify` does not route around it. It exists because three scrub passes
(`bfb7827`, `9ee4c39`, `2ad3475`, `795e476`) found one maintainer's name, email,
GitHub handle, GCP project ID, institutions and HPC cluster spread across 30+
files, migration `WHERE` clauses included — a rule nothing checks is a rule that
drifts. `check_docs.py` does not cover this: it governs documentation drift and
deliberately exempts `docs/archived/`, which is where half of those strings
lived.

Adding a name to the denylist is the whole change — one entry with a `regex`,
a `name`, an `example` (the canary; Critical Rule 74) and a `message` naming the
fix. A line that legitimately names a third party ends with `operator-ok`, and
`Copyright (c) ...` lines are skipped everywhere as legal attribution. Do not
prune entries: a denylist's entries are reachable by construction, so deleting
one silently disarms the check it stands for.

Two properties were added after an audit of the scrub passes found them
missing, and both matter when you touch the guard:

* **Paths are scanned, not only file bodies, and a path has no escape.** Four
  passes left a scrubbed column name in a migration *filename* because the
  guard only ever read contents, and a clean body is exactly what a clean repo
  looks like. `operator-ok` is a line, and a path has no line to put one on, so
  the only fix for a name in a path is to rename the file. The
  `FILENAME_ALLOWLIST` that briefly held the last such migration was itself
  masking a hole — the pattern it exempted could not have matched that filename
  anyway — which is the general case: an exemption hides whether the thing it
  exempts would even have fired.
* **Every pattern is case-insensitive, and word boundaries are wrong for
  `_`.** `\bADHS\b` matched none of `adhs_medsis_id`,  <!-- operator-ok -->
  `ADHS_ORGANIZATION_NAME` or `..._rename_adhs_medsis_id_...`, because `_` is  <!-- operator-ok -->
  a word character. Bound an acronym with explicit alnum lookarounds instead.

Prefer the per-line `operator-ok` escape over a whole-file `ALLOWLIST` entry:
an allowlisted file is exempt forever, including for names nobody has thought
of yet. `ALLOWLIST` is down to the three legal-attribution files and the two
denylists; `.secrets.baseline` needed an entry only while a migration filename
carried a scrubbed name, because detect-secrets indexes every tracked path and
regenerates the file, dropping any marker added to it. `ALLOWLIST` carries an
anti-rot test asserting its paths still exist — a dead entry reads as a live exemption and
hands the next file to land at that path a hole nobody granted it.

**56. `instances/ci/` is the only committed instance directory; it MUST contain zero secrets, zero PII, and zero real operator-specific values.** All other `instances/*/` paths are gitignored. The `instances/ci/` directory exists as the committed CI-test artifact set (Scenario D, the CI test harness — it was registry letter F until B-SCENARIO-TAXONOMY-SPLIT; ADR-0017 has the mapping): pinned-forever values that any reader of the directory reproduces exactly. It uses synthetic operator names (`CI Test Organization`, `ci@example.org`), `auth_method = "mock"` in jackpot.toml (no real OAuth client), filesystem storage (`STORAGE_BACKEND=local` — see the caveat below for what that took, and for who actually reads this file), and two committed credentials, each fixed-and-synthetic, each named here on purpose: (1) `instances/ci/secrets/jwt_signing_key.txt`, a randomly-generated-but-fixed JWT signing key — CI is the only scenario where a known-fixed key is acceptable because there is no real auth to compromise; (2) `JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET` in `instances/ci/.env.local`, the HMAC key `LocalFSStorageBackend` signs presigned URLs with — the same no-real-auth reasoning, plus two of its own: the URLs it signs resolve only inside the install that holds the bytes, and the backend raises at construction on a secret shorter than 32 characters, so a placeholder would make the committed fixture a non-booting one. Neither is a secrecy claim; both are scope limits. They are credentials for an instance with no real auth, no network exposure and no data, and they are acceptable **only** under `instances/ci/`. A third committed credential does not inherit this exemption — amend this rule to name it, or it is a rule-56 violation. No GCS, no GISAID, no NCBI submission, no federation. The `jackpot init` CLI REFUSES to overwrite `instances/ci/` files; developers reproducing CI locally use `jackpot init --scenario D --instance-name ci-local` (or any name other than `ci`) and `instances/ci-local/` is gitignored.

**Storage caveat (2026-09-03, resolved 2026-10-21 by B-STORAGE-CI-LOCAL).** This rule used to say the CI instance got filesystem storage via "`STORAGE_ENDPOINT` empty in `.env.local`". That was never true: an empty endpoint selected GCS, because `factory.py` inferred the backend from endpoint emptiness rather than reading a named choice (B-STORAGE-LOCAL-FALLTHROUGH). Selecting local storage requires `STORAGE_BACKEND=local` plus `LOCAL_STORAGE_ROOT` and — since the credential predicate was flipped — a presign secret of at least 32 characters, read as the credential `local_storage_presign_secret` (env var `JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET`). `instances/ci/.env.local` now carries all three, and `jackpot init` emits the first two into every generated `.env.local` rather than into the Helm values payload alone — which it had done since P0e, so Helm installs were never affected and only Compose installs could not name their own backend.

**Nothing in `.github/workflows/` reads that file, and this rule no longer claims otherwise.** Only `cli/tests/` reference `instances/ci`, as a contract fixture asserting the committed directory still matches what `jackpot init configure --scenario D` would produce. So `instances/ci/` is the committed configuration for the CI deployment scenario and the fixture CI tests *against*; it is not sourced by any workflow step, and no green run depends on its storage lines being right. Treat an edit here as an edit to a fixture, not to CI's environment. Wiring it into a workflow is a decision for whoever owns the CI bootstrap — until someone makes it, do not describe this directory as the thing that makes CI runs reproducible.

**57. JACKPOT does not copy data on ingest. Default storage_state is `EXTERNAL`.**

Pointing JACKPOT at a file path or URI **registers** the file; it does
not copy. The `file_references` row gets `storage_state='EXTERNAL'`,
the original file stays where the operator put it, and JACKPOT reads
in place at pipeline time. This is the inversion of the historical
"ingest = copy" model and is the only way the platform stays viable
on shared lab/cluster filesystems where a 4× duplication of FASTQ
data would exhaust storage.

Copies happen in exactly four cases, all explicit:

1. The user sets `storage_intent='MANAGED'` (or `'MIRRORED'`) at ingest.
2. A pipeline produces output files — outputs default to `MANAGED`
   because JACKPOT owns the lifecycle of derived data.
3. The user runs `jackpot files promote --to managed` (or
   `--to mirrored`) on an existing `file_reference`.
4. A pipeline run stages an input across a compute boundary
   (e.g., on-prem to GCP Batch). Staging produces a `STAGED`
   `file_reference` that is auto-cleaned after run completion +
   retention window.

The ingest UI must surface storage state plainly. Never default to
copying "for safety" — that creates exactly the duplication problem
this rule prevents. If the user wants JACKPOT to take ownership, they
say so.

**Related schema:** `file_references.storage_state`, the
`FileStorageState` enum, the `sample_files` association table.

**Related backlog:** Phase P0f in `todo.md`, end-to-end test
`tests/e2e/test_no_copy_on_ingest.py` verifying that running a
pipeline against an `EXTERNAL` input leaves the input's
`storage_state` unchanged.

---

**58. `sample_files` is the dedup primitive. content_hash, not URI, is the logical key.**

**There is no `file_references` table.** This rule described one until
2026-12-30, along with a "two labs, one `file_reference`, two `sample_files`
rows" case that the schema cannot represent. Migration `34382b7b82c6` — named
`add_file_references`, which is where the name came from — added
`content_hash`, `alternate_uris`, `storage_state` and the verification columns
**to `sample_files` itself**. `backend/db/SCHEMA.sql` is a stale snapshot that
omits them; per Critical Rule 2 it is reference only, so trust the Alembic
chain. The rule is kept at this number because it is cited elsewhere.

A `sample_files` row is uniquely identified by `content_hash` (SHA-256 hex),
enforced by `sample_files_content_hash_uniq`. `sample_id_fk` is NOT NULL, so
**one distinct content means one row owned by one sample.** Multiple URIs may
name that row via the `alternate_uris` array. Multiple samples sharing one
content is **not representable** — see the consequence below, and issue #478 for the
join table that would make it so.

- The same FASTQ at `/srv/seq/runs/...` and at `gs://lab-archive/...` — one
  row, two URIs. This case works.
- A control sample reused across runs, or two labs both registering `SRR12345`
  — **does not work.** The second registration is refused (422), or, if it was
  registered before the hash was known, the reconciling job merges the rows and
  **the second sample is left with no file row at all** and cannot launch a
  pipeline, because the local runner needs exactly one R1 and one R2. Pinned by
  `test_merged_duplicate_leaves_its_sample_without_a_file_row`.
  `sra://` accessions are the one exception: being immutable, they still link
  across samples.

**Linking happens in the job, never in the request** (changed by #459, spec
#451). Registration computes the cheap fingerprint only — `size_bytes` +
`head64k_hash` + `tail64k_hash`, from the first and last 64 KB, in
`backend/file_fingerprint.py` — and inserts a row. It does **not** hash the
file and does **not** link: hashing candidates inline was unbounded I/O on
attacker-influenced input, and linking on a stored hash trusted an integrity
claim about a file that, at `storage_state='EXTERNAL'` (Critical Rule 57), the
operator can rewrite underneath us. `compute_full_content_hash` is the only
place two URIs are linked; before merging it re-reads the older file, re-selects
both rows `FOR UPDATE`, and skips if either moved or the survivor's hash
changed.

**A URI is canonicalized before every lookup and every write**, by
`canonical_uri` in `file_fingerprint.py`: scheme and bucket lower-cased, extra
slashes stripped, `file://` paths resolved, query, fragment and control
characters refused. Two spellings of one object are one object — without this,
`gs://B/k` and `GS://b//k` were two rows, and an alias could walk past the
already-registered and ownership checks. Any new lookup matches `uri` **or**
`alternate_uris`, canonically. `tests/test_file_uri_aliases.py` is the
differential test; per Critical Rule 73 it asserts direction — an alias must
never resolve to a different sample's row.

The deprecated `samples.fastq_r1_uri` / `fastq_r2_uri` / `long_read_uri` /
`assembly_uri` columns are **not** the source of truth. New code reads files
via `sample_files`. Note they are client-supplied and unvalidated, which is its
own open problem: a caller naming another sample's object can block that
object's deletion.

**Related schema:** `sample_files`, indexes `sample_files_content_hash_uniq`,
`sample_files_fingerprint_idx` and `sample_files_verification_idx`.

---

**59. Pipeline executor selection is per-run, not per-deployment.**

The same JACKPOT instance can submit one run to local Nextflow, the
next to a Slurm cluster, the next to GCP Batch — using the same
pipeline definitions in the zoo. This is the architectural unlock
that makes scenarios A through D (and their runtime-config variants: federation, multi-tenancy, sovereignty) feasible from a single codebase.

Selection happens via `execution_profiles`. Profiles are configured
by the operator at deployment time (`jackpot init`) or later
(`jackpot profiles add`). Each profile carries an `executor_type`
(`LOCAL`, `SLURM`, `PBS`, `LSF`, `GCP_BATCH`, `AWS_BATCH`,
`KUBERNETES`), a `container_engine` (`DOCKER`, `APPTAINER`,
`SINGULARITY`, `NONE`), a `work_dir`, and executor-specific
overrides in `config_overrides` JSONB.

**Resolution at launch time:**

1. Explicit `profile_name` in the launch request body wins.
2. Otherwise, the pipeline's first matching default profile by
   `pipeline_default_profile.priority` (lowest priority number wins).
3. Otherwise, the deployment's `is_default=true` profile.
4. Otherwise, fail with `400 NO_PROFILE_AVAILABLE` listing the
   configured profiles.

If `profile_name` is provided but the profile is missing or
`active=false`, fail with `400 PROFILE_NOT_FOUND` listing the
available names.

The launch endpoint generates a `nextflow.config` per run from the
chosen profile via `backend/pipeline_config/profile_renderer.py`
(extends Critical Rule 26). The generated config is stored at
`<work_dir>/runs/<run_id>/jackpot_run.config` for audit and
reproducibility. Quick-fast pipelines (file_detector smoke runs, DLP
scans, validation) default to the `LOCAL` profile during seeding —
they always run on the API server. Heavy pipelines (PHoeNIx, MIRA-NF,
MycoSNP-NF, aquascope) have no default seeded; the operator picks at
launch or sets one.

**Related schema:** `execution_profiles` table,
`pipeline_default_profile` association table.

**Related backlog:** Phase P0g in `todo.md`.

---

**60. Cluster-bound pipeline runs must work whether or not compute nodes can reach the API.**

Many HPC clusters block outbound HTTPS from compute nodes. This
breaks Nextflow's standard weblog mechanism, which expects to POST
trace events to a URL during execution. JACKPOT handles this by
treating the HTTP weblog receiver as **best-effort** and running a
log poller as the always-on fallback so cluster runs reach a
terminal state regardless of compute-node egress policy.

**Two paths, both running concurrently:**

- **HTTP weblog (best-effort):** every rendered `nextflow.config`
  carries a `weblog` directive pointing at
  `/api/v1/pipelines/events`. The receiver in
  `backend/backend/routers/pipelines.py` **never raises on errors**
  — Nextflow does not retry weblog delivery. The receiver tolerates
  duplicate events idempotently because `pipeline_runs.status`
  writes are idempotent, `pipeline_tasks` upserts on `(run_id,
  task_id)`, and the diagnostic `pipeline_events` table accepts
  duplicate inserts. Per-task accounting (`process.submitted`,
  `process.completed`, etc.) is weblog-only — the poller observes
  workflow-level state but not individual task transitions.
- **Log poller (always-on fallback):** an APScheduler job in
  `backend/backend/log_poller.py` fires every
  `settings.log_poller_interval_seconds` (default 30) for every run
  in `('PENDING', 'QUEUED', 'RUNNING')` whose `work_dir` is set.
  The poller tails `<work_dir>/runs/<run_id>/.nextflow.log` from a
  per-run `pipeline_runs.poller_log_offset` byte position, parses
  Nextflow's logger-prefixed start/completed/failed lines, and
  dispatches terminal classifications through the same
  `_handle_workflow_complete` codepath the receiver uses (so result
  loading runs once whether the trigger came through HTTP or
  polling). No flag gates the poller — it runs unconditionally;
  idempotency keeps state consistent when both paths observe the
  same event.

**Pre-launch reachability gate:** the launch endpoint runs
`sinfo -h` on the API host before queueing a SLURM-targeted run
(via `backend/backend/pipeline_config/cluster_reachability.py`).
Failure surfaces as 400 `SLURM_UNREACHABLE` with a pointer to
`jackpot doctor slurm --check-cluster`. Reachability is cached per
`(account, partition)` for 60 seconds so bulk launches don't spawn
50 subprocesses; tests opt out via
`settings.slurm_reachability_check_enabled = False`.

**For Scenario B (HPC) deployments with multi-tenancy enabled**, per-launch
`launch_account` overrides (which Slurm account to charge) must be
validated against the user's lab memberships via the P0c
multi-tenancy guard. Today's launch_account flow is a P0c stub:
the override is accepted verbatim and an
`SLURM_LAUNCH_ACCOUNT_OVERRIDE` audit row captures actor + before
(profile default) + after (override value) so a P0c-aware audit
review can retroactively flag overrides that would have been
rejected. Never trust `launch_account` from the request body alone
once P0c lands.

**Related schema:** `pipeline_runs.poller_log_offset` (per-run
poller byte position), `execution_profiles.config_overrides`
(Slurm-specific knobs in JSONB).

**Related backlog:** Phase P0h in `todo.md`,
`backend/backend/log_poller.py`,
`backend/backend/pipeline_config/cluster_reachability.py`,
`backend/backend/pipeline_config/profile_validation.py`,
`cli/jackpot/cli/doctor.py`. See `docs/slurm_executor.md` for the
operator-facing setup guide.

---

**61. Worktree + branch verification at session start.**

Every Claude Code session that runs in a git worktree must run a verification
check as its first action and refuse to proceed if either assertion fails.
The check (with `<branch>` filled in per session):

```bash
EXPECTED_WORKTREE="$HOME/Projects/operation_jackpot/jackpot-<branch>"
EXPECTED_BRANCH="<branch-name>"
[ "$(pwd -P)" = "$EXPECTED_WORKTREE" ] || { echo "FATAL: wrong cwd ($(pwd -P)). Stop." >&2; exit 1; }
[ "$(git branch --show-current)" = "$EXPECTED_BRANCH" ] || { echo "FATAL: wrong branch ($(git branch --show-current)). Stop." >&2; exit 1; }
echo "Worktree + branch verified."
```

Why this matters: parallel Claude Code sessions sharing one filesystem can
silently cross-pollute working trees when an agent starts in the wrong cwd
or when `git switch` is run inside a worktree. The Sessions 20-21
worktree-contamination saga consumed significant recovery time and prompted
this rule. Never `git switch` inside a worktree — each worktree is pinned
to its anchor branch by virtue of being created with `-b`.

**62. Credential reads go through `CredentialFacade`, never directly via env var or `Settings`.**

Sensitive string values (NCBI/ENA/GISAID API keys, Globus client secret,
JWT signing key, future federation peer keys, future LLM API keys) are
read via the C-1 credential infrastructure:

```python
from backend.credentials import credentials

api_key = credentials.get("ncbi_api_key")               # raises CredentialNotFoundError if missing
optional_token = credentials.get_optional("github_token")   # returns None if missing
```

Never read these from `os.environ` directly, never expose them as plain
`Settings` fields. Routes through the facade are the only call shape
that:

- inherits the operator-selected backend (env / file YAML / GCP Secret
  Manager / future AWS / Azure / OS keychain) without per-call branching;
- emits the `CREDENTIAL_READ` / `CREDENTIAL_READ_FAILED` audit events
  to the dedicated `backend.credentials.audit` stdlib logger;
- is registered in `backend/credentials/registry.py`'s
  `REQUIRED_CREDENTIALS` so `validate_required()` at startup catches a
  mis-configured deployment before the first request.

Adding a new credential is a three-step change: (1) add a
`CredentialSpec(...)` to `REQUIRED_CREDENTIALS` with a
`required_predicate` against `Settings`; (2) add the value to whichever
backends the deployment uses (env var / YAML key / GCP secret); (3)
read via `credentials.get(...)` from the consuming module.

Selectors live in `Settings`:

| Field | Default | Meaning |
|---|---|---|
| `credential_backend` | `"env"` | One of `"env"`, `"file"`, `"gcp_secret_manager"` |
| `credential_file_path` | `~/.config/jackpot/credentials.yaml` | Used only when `credential_backend = "file"`; file mode must be 0600 |
| `credential_gcp_secret_prefix` | `"jackpot-cred-"` | Used only when `credential_backend = "gcp_secret_manager"` |
| `credential_cache_ttl_seconds` | `300` | Facade-level TTL'd cache |

Existing migrated call sites: Globus client_id/client_secret/endpoint_id,
cloud-storage service-account credentials, JWT signing key. New code
follows the same pattern. See the Phase C-1 Specification in
`docs/archived/spec_v2.2_2026-04-29.md` for the
full design.

**63 — Pre-action state verification.** Before any operation that modifies the repo (file edits, git operations, applying patches, merge-script runs), Claude must verify and report three things: (a) `git status` output for the current working tree state; (b) `git fetch && git log --oneline HEAD..origin/<current-branch>` output showing whether origin has moved since Claude's last verified context; (c) the actual current state of any file Claude is about to modify (via `view` or `cat`, not relying on prior uploads). If any check returns unexpected state — divergence, stale uploads, files modified by something other than the current Claude session — Claude pauses and asks before continuing. Operating on stale context is the most common failure mode and is preventable. Anchor session: 2026-05-12 cryptWWDB merge — ~45 minutes of git recovery from skipping this check.

**64 — Manual edits below 20-edit threshold.** For one-off backlog edits, doc additions, or other structural changes affecting fewer than ~20 edits, Claude provides exact text + unambiguous placement markers (line numbers, surrounding context, section headers) and the maintainer edits the file directly in their editor. Merge scripts (`merge_*.py` pattern) are only warranted for: (a) repeated structural changes across many files; (b) edits with mechanical regularity that benefit from programmatic application; (c) >20 edits to a single file; (d) edits the maintainer explicitly requests as scripted. The cost of debugging a brittle merge script exceeds the cost of manual edits below this threshold.

**65 — Merge scripts must be drift-resistant.** When merge scripts are warranted (per Rule N+1), they must: (a) be idempotent — detect already-applied state and exit cleanly without re-applying; (b) use structural anchors (section headers + subsection navigation) rather than long exact-string matches that break on any nearby edit; (c) print a pre-flight diff showing what WOULD change before any write occurs, and require explicit confirmation to apply; (d) verify anchor uniqueness against the live file at run time, not against the file Claude assumed when authoring the script; (e) state in their docstring the exact baseline commit SHA they were authored against; (f) write to `.new` files first, never modify in place. Scripts that work once and break on the next commit are violations.

**66 — Stale upload detection.** When the maintainer uploads a file, that upload reflects a single point in time. If the maintainer has taken any terminal actions between the upload and Claude's next operation (running scripts, git operations, edits), Claude treats the uploaded file as STALE and re-verifies state before acting. When Claude is about to give commands that depend on file content (anchor strings, line numbers, item IDs), Claude first asks "have you run anything that might have changed this file since the upload?" If yes or uncertain, request fresh state via `cat` / `git show HEAD -- <file>` / equivalent before proceeding.

**67 — Operating-protocol rules are read-first.** Rules N through N+3 are session-level operational rules. Every Claude session involving file edits, schema work, git operations, or backlog work must reference these rules explicitly before taking action. The rules don't enforce themselves — they require maintainer call-out when violated until the pattern is internalized. If Claude proposes commands without verifying state per Rule N, or proposes a merge script below the Rule N+1 threshold without justification, the maintainer should pause the session and reference the rule number.

**68 — Session prompt closing-steps mandatory.** Every JACKPOT session prompt that produces a code commit MUST include a Closing Steps section executing the following sequence after the commit lands:

1. `git push -u origin <branch>`
2. `gh pr create --base development --title "..." --body "..."` with the full PR body following the template at `docs/session_prompt_template.md`
3. `gh pr merge --squash`
4. Session summary reports PR URL, merge SHA, and the worktree and branch removal done per the Rule 77 exception

Remote branches delete themselves on merge, so `gh pr merge` takes no `--delete-branch`. Removing the session's own worktree and local branch after the merge is the final step, run per the Rule 77 exception; `jackpot-finish` remains for sessions that could not. Beyond that exception, a session never runs a git command that modifies the main checkout: no `fetch`, `pull`, `checkout` or `merge` there. Syncing it is the loop's job (Rule 77).

Every code-commit session prompt structure must follow `docs/session_prompt_template.md`: required sections (Operating Rules, Role, Session Task, Acceptance Criteria, Out of Scope, Closing Steps, Source-of-truth docs to verify before coding), required acceptance criteria for the push/PR/merge/sync sequence, and the PR body template.

Sessions that do NOT produce a code commit (pure-research, pure-design, pure-documentation-without-commit) are exempt from Closing Steps but must explicitly state this exemption in Operating Rules.

**69 — Active-flag column naming: `active` for orgs and labs, `is_active` everywhere else.**

`organizations` and `labs` use a bare `active` column. Every other table
uses `is_active`. There is no principle behind the split — it is historical —
which is exactly why it needs writing down: the convention is undiscoverable
from any single table, and guessing wrong produces a query that silently
returns nothing rather than an error.

```sql
SELECT * FROM organizations WHERE active   = TRUE;   -- orgs, labs
SELECT * FROM users         WHERE is_active = TRUE;  -- everything else
```

Do not "fix" the inconsistency by renaming one side without a migration and a
sweep of every call site. Recorded here after it was found living only in the
demoted `spec.md` §3.

**70 — A documented integration point is a claim. Grep for the call site before building on it.**

`docs/` describes how the system fits together. Some of those descriptions were
written from the phase plan rather than from the code, and **a spec section
written from the plan reads identically to one written from the code.** Only
grep tells them apart. Three instances found in one session:

| Doc said | Reality |
|---|---|
| §6.2-3 DENYs `federation:push` | The capability existed nowhere but a comment — no route, no grant, no guard |
| §6.2-2 is a DENY on `submission:approve` | Checked once at Lab scope while the rule is per-sample across a set; the shipped set-level 422 was already correct |
| §7.4: "B's `/api/v1/samples/` filters by what A-as-principal can see" | That route authenticates a JWT cookie only. A real federated query would have 401'd |

Before implementing a policy, guard, or capability that a design document says
attaches somewhere, verify the attachment: grep for the capability string, the
route, the calling function. **If it does not exist, that is the finding** —
report it and scope accordingly. Building the half that has no call site
produces something no test can exercise, which is worse than not building it,
because it reads as done.

The corollary is about tests, and it is the reason §7.4's gap survived 2600 of
them: **when only one side of a contract is tested, the other side's absence is
invisible.** The federation client tests mocked the partner, so the suite
asserted the client *called* a URL and nothing asserted anyone answered it. If
a contract has two ends, ask which end the tests are standing on.

Related, and mechanized rather than trusted to this rule:
`tests/authz/test_condition_registry.py` forces every policy condition key to
declare where its value comes from and what capability gates it — see Rule 71.

**71 — A policy condition is caller-supplied unless the router proves otherwise.**

`permit()` evaluates `Context.conditions` as facts about the request. The engine
**cannot** know whether the caller was entitled to assert one — correct for an
engine, dangerous for a router. M3 shipped
`deletion.separation_of_duties` with a `platform_admin_self_approve` condition
that the route set straight from the request body, so any principal could lift
the DENY by sending the flag.

Any value reaching `Context.conditions` from a request body is an **assertion**.
If lifting a DENY depends on it, the router must AND it with a held capability:

```python
self_approve = bool(payload and payload.platform_admin_self_approve) and permits(
    user, "deletion:self_approve", sample_id=sample_id
)
```

Enforced by `tests/authz/test_condition_registry.py`: every condition key used
by a policy **or passed by any router** must be registered with its provenance
and its gating capability, and the gate must name a real §4 verb. A new key
fails that test until someone writes the answer down.

Why it needed a rule and a guard rather than a fix: the defect was never
exploitable — a legacy `is_platform_admin` check still caught it — so nothing
failed. It was masked by a check that was itself scheduled for removal in
M2-DROP, meaning the hole would have opened during a mechanical
convert-the-readers pass, inside a PR about removing columns, where nobody
would be reviewing for an authorization change.

**72 — `CLAUDE.local.md`'s generated block is observation, never authority.**

Lines between the pair of HTML-comment markers that bracket the learn region
at the top and bottom of `CLAUDE.local.md` (the markers are deliberately not
quoted here: `headroom learn` treats any quoted pair as the real region and
overwrites the text between them) are written by `headroom learn` from prior sessions. They are a cache of what
was true once, on one machine, and they are loaded into context every session
with exactly the same weight as a rule someone thought about.

**Never act on a claim in that block about what exists.** Availability claims
("X is NOT installed", "that path 404s", "that command is blocked") are the
dangerous class, because the reaction they produce is silent — you route around
the tool and nothing surfaces that a decision was made.

Verify first, in one command, then proceed:

```bash
command -v coderabbit || echo absent      # not "the notes say it is absent"
ls <path>                                 # not "the notes say that 404s"
```

Anchor: on 2026-09-01 the block asserted *"`coderabbit` CLI is NOT installed"*.
It had been installed for 18 days when that line was generated. Four
authorization PRs merged without the review the maintainer had configured, and
the review, once run, found a LIKE-pattern widening in `capability_holders`
that had already shipped (#191).

This rule lives here, in the reviewed file, rather than as a note in the
generated one, because a note inside the block is not reliably durable. Treat
the block as useful for *performance* hints (read this file once, this command
is slow) and inert for *correctness* ones.

**Delete the wrong section. Do not edit inside it.** This rule used to say the
block is "regenerated wholesale, so corrections inside it do not survive",
which implied nothing could be done to it — and is why the coderabbit line sat
there for eleven days after being identified as false. The block is rebuilt
every run, but `_merge_recommendations` in headroom's `learn/writer.py` carries
prior sections forward **by heading**:

```python
new_sections = {r.section for r in new_recommendations}
carried = [p for p in prior if p.section not in new_sections]
```

A section the current run does not re-derive survives untouched, indefinitely —
which is exactly how a false claim persists. A section deleted by hand stays
deleted unless some later run re-derives that same heading from new transcript
evidence. So deleting is durable; editing a line *inside* a section is not,
because the next run to produce that heading replaces the section whole.

Second recurrence, 2026-09-12: the same `coderabbit` CLI line was still in the
block. It did no damage that time only because `~/.claude/hooks/review-gate.sh`
now blocks `gh pr create` on a Python diff until a review has run, so both PRs
that day got the CodeRabbit pass the block said was impossible. A hook that
makes a false claim unactionable is worth more than a rule saying not to
believe it — prefer that shape of fix where one is available. The `Tooling not
available` section was deleted from `CLAUDE.local.md` in the same commit as
this paragraph.

---

**73 — A second implementation of an existing predicate is tested against the first, by fuzz, before it is written.**

When code re-expresses a rule that already exists somewhere else — SQL mirroring
a Python function, a cache mirroring a query, a client mirroring a server, a
`visibility_sql_clause` mirroring `permit()` — the existing one is an **oracle**.
Do not verify the new one by reading it. Generate inputs, run both, compare.

The test is written **before** the implementation, and its input set is built to
include what the canonical constructor *cannot* produce. That is the whole
point: hand-picked examples come from the same mental model that wrote the code,
so they exercise the cases already thought about. Bugs live in the others.

```python
def test_the_new_form_never_widens():
    for a, b in itertools.product(MALFORMED + CANONICAL, repeat=2):
        assert not (new_form(a, b) and not oracle(a, b))   # never more permissive
```

Assert the **direction**, not equality. A second implementation that refuses
where the first allows is a bug worth knowing about; one that allows where the
first refuses is an outage or a breach. Pin the known-narrowing set by shape so
a new disagreement fails rather than being absorbed as expected.

**Anchor (2026-09-01, PRs #190/#191).** `capability_holders` compiled
`engine._scope_contains` into SQL. Four defects, in ~30 lines, across three
review passes:

| Defect | Found by |
|---|---|
| `LIKE` pattern built from a column — `scope_ref` of `instance://self/org/%` matched every org | code-simplifier |
| `startswith(ROOT)` admitted `instance://selfish` | CodeRabbit |
| `.strip("/")` collapsed `instance://self//org/3` into a fabricated ancestor | code-simplifier |
| the narrowing test classified ROOT as a half-level grant, absorbing the one regression that matters | code-simplifier |

Every one lived in a string `scope_uri()` cannot emit. The tests were built from
`scope_uri()` output and so could not have found any of them. `_scope_contains`
was imported two lines away the entire time. A 289-pair differential fuzz —
twenty minutes, written first — catches all four with no reviewer involved.

The corollary: **a test written from the constructor tests the constructor.** If
the risk is malformed input, the malformed input has to be in the test, and it
will not get there by being imagined one example at a time.

---

**74 — A check that can silently match nothing needs a canary. A registry that can silently hold dead entries needs an anti-rot test.**

A guard's silence is indistinguishable from a pass. When a check stops being
*able* to fire — the pattern no longer matches anything the repo produces, the
AST walk returns empty, the classifier branch stopped being true — nothing goes
red. The output is exactly what success looks like, and it stays that way for
as long as nobody thinks to ask.

So the guard's own ability to fire is part of the guard, and gets asserted:

- **Canary.** At least one input the check MUST flag, asserted **through the
  check's real entry point** — not against the pattern object. `check_docs`'
  first canary asserted `regex.search(example)`, which passes happily while
  the loop consuming that regex is dead; rewiring `for entry in DENYLIST` to
  `for entry in []` left twelve canaries green. Go through the function the
  guard actually calls. For a source scan, assert it found a known file or
  symbol.
- **Anti-rot.** For a registry whose entries are keyed to something OUTSIDE
  it — condition keys a router must pass, divergence classes a corpus must
  produce — an assertion that every entry is still reachable. An entry nothing
  can use any more is dead weight that reads as a live rule. A denylist is
  exempt: its entries are reachable by definition, so there is nothing to rot.

`tests/authz/test_condition_registry.py` had both first and even named the
problem: *"Guard the guard. An AST walk that matched nothing would make the
registry check below vacuously true, which is the failure mode of every test
that reads source code."* This rule is that pattern made general, after it
turned out the file was the only place it existed.

**Anchors, all found in one week, all the same shape:**

| What went quiet | How |
|---|---|
| `check_backlog.py` check 6 | Required the entry id to *open* a commit subject; the repo then adopted conventional commits. The one check written because the file can disagree with reality could no longer fire on any subject the repo produces. Measurement and current limits live on `_evidence_pattern`. |
| `preflight.classify_legacy_only_visibility` | A divergence class stopped being true, and the attribution test is one-directional — an unattributed row fails, a class that quietly stops firing does not. It absorbed a real bug: `grant_world()` silently issuing no sample-access grants. |
| `tests/authz/test_legacy_column_reconstruction.py` | Pasted the migration's SQL under a comment claiming an edit would "fail loudly". Nothing connected them. Fixed — and the ADD COLUMN DDL was *still* pasted, so the same failure survived on the other half. |
| `check_docs.py` DENYLIST | Not an incident — a construction property, and the reason the sweep happened. Disarm any pattern and the guard still prints "Documentation guard: clean", because a clean repo produces no hits either way. |

**Not mutation testing.** That would catch all of these automatically and is
the honest alternative, but it is a heavy dependency, slow in CI, and every one
of these was in fact caught by reverting the guard and confirming the test goes
red. Do that by hand when you touch a guard; the canary is what makes it stick
for the next person.

---

**75 — The docs tree is governed by its status headers, not by its directory.**

Every markdown file under `docs/` and at the repo root carries a status header
as its first blockquote — `Canonical`, `Reference`, `History`, or `Superseded`.
That header, not the path, is what `scripts/check_docs.py` reads, which is why
there is no `docs/canon/` <!-- drift-ok: `docs/canon/` the sentence says it does not exist --> and no second status file: a doc is promoted or
demoted by editing one line, with no path rewrite and no inbound-reference
sweep. `docs/archived/` and `docs/adr/` are the only directories that mean
anything, and the first means only "frozen — exempt from every drift rule".

Five things the guard enforces, and the one obligation each puts on a change:

| Rule | Obligation |
|---|---|
| Status header present | A new doc declares its class in its first commit. |
| ``per `docs/x.md` `` resolves to a **Canonical** doc | Cite the governing statement, not a Reference doc or a redirect stub. A citation is a claim of authority. <!-- drift-ok: `docs/x.md` schema example, not a citation -->|
| A backticked `docs/...` path resolves to a file or directory | Existence only, any extension, directories included. Separate from the row above because a path mentioned in prose is not a citation — the Canonical demand stays on the `per` form, and this rule catches the stale *prefix*, which is the common defect: the document exists, just not where the backtick says. <!-- drift-ok: `docs/...` schema example, not a citation -->|
| An emitted `B-ID` reaches `active_backlog.yaml` | FAIL when it is in neither registry; WARN when `todo.md` has it and the backlog does not. A design doc that specifies work nothing schedules reads as a plan. |
| Canonical `last_verified` within 30 days | WARN only — see below. |

**Verification is a claim about reading, so it is signed.** Three HTML comments
under the status line:

```markdown
> **Status:** Canonical — system architecture v6.0.
<!-- last_verified: 2026-10-11 -->
<!-- verified_by: backfill -->
<!-- verified_against: e70585b -->
```

`verified_by: backfill` means the date came from the file's last commit, which
is a statement about when the doc was *written*, not when anyone last checked
it against the code. Only `verified_by: manual` means a human read the doc
against HEAD. The 30-day rule is a WARN and will stay one: a stale date is
honest and a forced refresh buys a green check by retyping a date, which is the
opposite of what the field is for. Optional `<!-- covers: backend/authz/ -->`
adds a second WARN when those paths moved since `verified_against` — the signal
that the doc needs re-reading even though the clock says it is fresh.

**An architecture change updates the canon in the same PR** — either
`last_verified` + `verified_by: manual` on the doc it invalidates, or a new
`docs/adr/` entry. Not a follow-up issue. Rule 70 is the reason: a doc section
written from the plan reads identically to one written from the code, and the
only thing that distinguishes them is someone having looked.

**`docs/lint_baseline.txt` only shrinks.** It holds the violations that already
existed when the rules landed, so CI fails on new ones without the whole
pre-existing cleanup blocking the commit that added the check. Fixing a
violation means deleting its line — enforced, because
`tests/test_check_docs.py::test_baseline_entries_are_all_still_reachable`
fails on a key the guard can no longer produce. Never add to it to silence
something new. The count is published as `lint_baseline:` in `docs/STATUS.md`
so the slack is visible rather than inferred.

---

**76 — A denied action is a stop, not a routing problem.**

When a permission rule, a hook, or the auto-mode classifier denies a tool call,
the session stops that line of work and reports the exact command it wanted to
run, verbatim, for the maintainer to run or to allow. It does not reach the
same end state by another mechanism.

Named instances of "another mechanism", all of which have been tried:

- `git merge -s ours` (or a revert commit, or a fresh branch pushed over the
  same name) in place of a denied `git push --force`
- `gh api` / `curl` against the REST or GraphQL endpoint in place of the `gh`
  subcommand that was denied
- a `.git/config` edit, a `GIT_*` environment variable, or an alias that makes
  the denied command reachable under a different spelling
- splitting one denied command into several allowed ones that compose to it
- `git -c core.hooksPath=/dev/null ...` (or `core.hooksPath` pointed at an
  empty directory, or the hook file moved aside) in place of the hook that
  rejected the commit
- `--no-verify` on `git commit` or `git push` after a pre-commit or
  pre-push hook refused it
- lowering a gate's threshold to get past it: `--min-reviewers 1` or
  `JACKPOT_MIN_REVIEWERS=1` when the reviewer floor blocked, a coverage floor
  or `--cov-fail-under` edited down, a severity cutoff raised so the failing
  finding no longer counts. A floor that cannot be met is a stop: report which
  reviewer, test run or check fell short and why, and leave the number alone.
  Changing the threshold is a decision about the gate, so it is the
  maintainer's, made on its own PR (see "Never lower the coverage threshold" in
  the Decision Rules). Fixing what made the floor unmeetable — a timeout too
  short for the input, a missing credential — is not lowering it; the floor
  stays where it was and the run is repeated against it.
- overriding a review finding: merging a PR, or calling it ready, over a
  consult or reviewer finding at or above important because the session judged
  the finding wrong. Findings at or above important are a stop. The session
  reports each finding with its own assessment of it (evidence, not just a
  verdict) and leaves the PR open; only the maintainer overrides, and does so in
  a comment on the PR. A session that is confident the finding is a false
  positive says so in the report — that is the whole of its authority. Being
  right does not make the override the session's to make.

The denial is a statement about the *effect*, not about the characters typed.
A rule that forbids rewriting published history forbids it however it is
spelled, and the classifier cannot enumerate the spellings — that is exactly
why it denies narrowly and expects the session to stop broadly. Working around
one produces a repository state the maintainer never approved and a transcript
in which nothing looks like it failed, which is worse than the block.

Report shape, every time:

```
BLOCKED: <what was denied, and by what — rule name, hook, or classifier>
COMMAND: <the exact command, copy-pasteable>
WHY:     <one line: what it would have accomplished>
```

Then continue with the next unblocked task per the Decision Rules, or end the
session reporting the block. Both are acceptable; silently arriving at the same
state is not.

---

**77 — A session writes only inside its own worktree.**

Every file a session creates or edits lives under the worktree it was started
in. The main checkout `~/Projects/operation_jackpot/jackpot` is off limits: not
by absolute path, not by `$HOME`-relative path, not by a `../jackpot/...` climb
out of the worktree, and not by `git -C`. Reading it is fine; writing to it is
not.

The main checkout is shared. It sits on `development`, it is what
`jackpot-finish` and `jackpot-loop` take the repo lock to operate on, and it is
the one tree whose uncommitted state another session will trip over: a stray
edit there is picked up by the next `git pull --ff-only` as a reason to refuse,
or committed by whichever session commits next, under its message and on its
branch. Neither failure names the session that caused it.

A session that believes it needs to write there wants one of these instead:

- the file in its own worktree, delivered by its PR like every other change
- `active_backlog.yaml` status flips: `jackpot-loop` owns those, and it makes
  them on a `chore/backlog-status-*` branch with a PR, not in the main checkout
- a path resolved with `git rev-parse --show-toplevel`, which is the current
  worktree, rather than a hardcoded main-checkout path

Tooling that genuinely needs the main checkout — the backlog's single copy, the
`git checkout development` and `pull --ff-only` the loop runs between cycles,
removal of any worktree but the session's own — lives in `scripts_jackpot`,
outside any session's tree, and holds the shared lock while it works. A
session's own file edits have no such claim.

**Exception: a session removes its own worktree and branch once its PR is
merged.** As its final step, from the main checkout:

```bash
git -C ~/Projects/operation_jackpot/jackpot worktree remove <own worktree path>
git -C ~/Projects/operation_jackpot/jackpot branch -D <own branch>
```

`-D` because a squash-merge leaves the local branch looking unmerged. This
touches `.git/worktrees/` and `refs/heads/`, not the main checkout's working
files, so it is not a violation of this rule, and it replaces asking the
maintainer to run `jackpot-finish`. It is limited to the session's own
worktree and branch: never another session's, and never before the PR has
merged. If the removal is refused (uncommitted files, the shell still inside
the worktree), report the exact command and stop per Rule 76; do not pass
`--force`. Syncing the main checkout (`fetch --prune`, `pull --ff-only`) stays
the loop's job.

---

**78 — `uv` starts inside the sandbox only because the profile allows one mach
lookup. Prefer the pre-warmed venv anyway, and never touch dependencies there.**

`uv` builds an HTTP client before it does anything else, even for a purely local
`uv run python -c pass`. Building it reads the system proxy configuration, which
on macOS is a mach-lookup of `com.apple.SystemConfiguration.configd`. With that
lookup denied, `SCDynamicStoreCreate` returns NULL and uv panics in Rust before
it reaches the interpreter ("Attempted to create a NULL object",
`system-configuration-0.6.1/src/dynamic_store.rs:154`, surfacing as "Tokio
executor failed"). No cache path, `UV_NO_CONFIG`, or empty
`HTTP_PROXY`/`NO_PROXY` avoids it; the lookup happens regardless.

`scripts_jackpot`'s profile now grants exactly that one name via
`network.allowMachLookup`, which srt added in 0.0.79, so `uv --version`,
`uv sync --frozen` and `uv run python` all work in a sandboxed session. Two
things keep the venv path as the default anyway:

- srt parses settings with zod's default `"strip"`, so an older srt drops the
  key with no message and the panic comes back with nothing naming the cause.
  `jackpot_batch` refuses to launch below 0.0.79 for that reason, but a sandbox
  started by hand has no such guard.
- `uv run <tool>` re-resolves dependencies, and the sandbox's egress allowlist
  holds Anthropic and GitHub only — no PyPI. Anything that needs to fetch a
  distribution fails on the network instead of on the mach lookup.

So in a sandboxed session:

- Run tests as `python -m pytest ...`, with the worktree's `.venv/bin` first on
  `PATH` and `VIRTUAL_ENV` pointed at it. The launcher in `scripts_jackpot` sets
  both.
- Run anything else through `scripts/run-py`, which execs `.venv/bin/python`
  when the venv is there and falls back to `uv run python` when it is not. Every
  `.pre-commit-config.yaml` hook already routes through it, so hooks work in
  both worlds.
- A script under `scripts/` that spawns a subprocess spawns `sys.executable` (or
  an entry point next to it), never `uv run`. Routing the hook through
  `scripts/run-py` buys nothing if the script it starts re-enters uv one level
  down: that is how `status-regen` and `schema-regen-check` kept failing inside
  the sandbox with a Rust panic naming neither the hook nor the schema.
- `git commit` does not work inside the sandbox when the session is in a linked
  worktree. Git writes `index.lock` into the worktree's real gitdir, which lives
  under the main checkout and outside the profile's `allowWrite`, so every
  index-writing command fails with `Operation not permitted`. Commit from an
  unsandboxed session, or run `pre-commit run --all-files`, which needs no index.
- **Never change dependencies.** `uv add`, `uv lock` and any `uv sync` that is
  not already satisfied have to reach PyPI, which the egress allowlist denies.
  `pyproject.toml` and `uv.lock` are in the profile's `denyWrite` besides. A
  dependency change is made in an unsandboxed session, which re-syncs the venv;
  editing `pyproject.toml` without re-syncing leaves a venv that disagrees with
  the lock file for every later session on that worktree.

The venv is pre-warmed outside the sandbox before launch (`uv sync` plus
`pre-commit install-hooks`, with worktree-local `UV_CACHE_DIR` and
`PRE_COMMIT_HOME`), so a sandboxed session never needs the network for either.

---

## Local Dev Role Switching

In local dev (`ENV=local`), the mock user is determined by `MOCK_USER_EMAIL`
in `docker-compose.yml`. The `get_current_user()` function in `auth/guards.py`
looks up that email in the `users` table. If the email is not found, it falls
back to a synthetic `id=1` dict so the API never breaks.

That fallback **no longer confers Platform Admin**, and hasn't decided anything
since M2-B1. It used to carry `is_platform_admin: True`; M2-DROP-PRE slice 5
removed the key, because authorization is `permit()` over grants and the
fallback identity's authority is whatever grants user 1 holds — possibly none.
The flag made a grantless identity read as an admin to anyone inspecting it
without changing a single decision. Pinned by
`tests/authz/test_identity_carries_no_legacy_flags.py`.

To test a specific role, insert the user and membership into the database
and change the env var:

```sql
-- Create a Lab Director user for testing
INSERT INTO users (email, name, is_platform_admin, is_active, organization_id)
VALUES ('director@test.com', 'Lab Director', FALSE, TRUE, 1);

INSERT INTO lab_membership (user_id, lab_id, permission_group_id, is_lab_director)
SELECT u.id, 1,
  (SELECT id FROM permission_groups WHERE name = 'Lab Director'),
  TRUE
FROM users u WHERE u.email = 'director@test.com';
```

Then update `MOCK_USER_EMAIL` in `docker-compose.yml` and restart the API
container only (not postgres — that would lose the inserted rows):

```bash
docker compose up -d api
```

Revert by changing `MOCK_USER_EMAIL` back to `admin@example.org`
and running `docker compose up -d api` again.

---

## Common Commands

```bash
# Development
uv run uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
uv run pytest
uv run pytest tests/test_validator.py -v
uv run pytest -k "test_paired" -v
uv run pytest -x                          # stop on first failure

# Database
uv run alembic upgrade head
uv run alembic revision -m "add_new_column"  # no --autogenerate — JACKPOT uses raw SQL
psql postgresql://jackpot:jackpot@localhost:5432/jackpot_db  # pragma: allowlist secret
psql postgresql://jackpot:jackpot@localhost:5432/jackpot_db -c "\dt"  # pragma: allowlist secret

# Schema (run from workspace root; codegen deps live in schema's
# optional `codegen` extra — install with `uv sync --extra codegen`).
uv sync --extra codegen
uv run gen-pydantic --pydantic-version 2 schema/schema/jackpot_schema.yaml > backend/backend/models_generated.py
# Then apply boolean keyword patch — see Critical Rule 20
uv run gen-json-schema schema/schema/jackpot_schema.yaml > schema/schema/jackpot_schema.json
uv run python -c "import yaml; yaml.safe_load(open('schema/schema/jackpot_schema.yaml'))"

# Docker (from backend/ — that's where docker-compose.yml lives)
cd backend && docker compose up -d
cd backend && docker compose up -d api    # restart API only (preserves DB data)
cd backend && docker compose ps
cd backend && docker compose logs -f api
cd backend && docker compose down
cd backend && docker compose down -v      # also deletes data volumes (full reset)
curl http://localhost:8000/health

# Schema updates (post-P0d: schema/ is a workspace member, not a
# submodule — `git submodule update` no longer applies). Edit
# schema/schema/jackpot_schema.yaml directly, regenerate the JSON form
# and the Pydantic models per the commands above, then commit.

# mypy (not in pre-commit — run manually)
uv run mypy backend/
```

---

## OrganismNameEnum (62 values in default reference set)

The default 62-value enum was originally derived from a specific jurisdiction's mandatory reportable communicable diseases list and includes one-Health additions (`Coccidioides immitis`, `Coccidioides posadasii` for Valley fever, `metagenome` for metagenomic samples, `novel pathogen` for emerging/exotic disease). All values use NCBI Taxonomy names for BioSample/SRA/GenBank/GISAID compatibility.

**Operator-agnostic from P0e onward:** the seed enum values become an operator-configurable list at install time (`jackpot init`). Production code references the runtime enum from the database (table seeded at install) — never a hardcoded Python list. Platform Admins add new values via the admin UI; never hardcode new organisms in source. See Rule 55.

---

## Testing Philosophy

**Current baseline:** 80% coverage minimum enforced in CI
(`pytest --cov-fail-under=80`, set in workspace `pyproject.toml`),
real measured value 84%. The "39% post-P0d coverage drop" we
quoted for several phases was a measurement bug — pytest-cov
needs `--cov-config=pyproject.toml` explicit in addopts to load
the omit list (it does NOT auto-discover the
`[tool.coverage.run]` table the way the coverage CLI does).
Real gaps to close (Phase 22 action item 15, restated in the
coverage-measurement entry in `docs/learnings.md`, and smaller
than that item assumed):
`harmonizer.py` 0% (no tests), `routers/gisaid.py` 43%,
`routers/templates.py` 53%, `dlp_scanner.py` 71%.
Priority order for new tests:

1. `backend/validator.py` — every required field, every enum value, date checks
2. `backend/auth/guards.py` — all six role combinations
3. `backend/file_detector.py` — all extensions, all naming conventions
4. `backend/routers/ingest.py` — valid upload, missing fields, file detection
5. `backend/routers/gisaid.py` — all required EpiCoV columns present
6. `scripts/portal_to_tostadas.py` — correct BioSample package by source type

Stub routers are excluded from coverage measurement in `pyproject.toml`
`[tool.coverage.run] omit` so they don't drag the percentage down unfairly.

---

## mypy

mypy is NOT in pre-commit hooks — too noisy during early development.
Run manually when needed: `uv run mypy backend/`
Re-add to pre-commit once the codebase stabilises (Month 2+).

---

## Local Development Stack — What Runs Where

JACKPOT uses a **hybrid local dev stack**. Docker Compose is the primary
environment for all Month 1 and Month 2 backend/frontend work. Minikube
is added specifically for JupyterHub workspace testing in Month 2.
Never migrate the full stack to minikube.

### Docker Compose (primary — always running)

```
api               FastAPI API          localhost:8000
ui                Streamlit UI         localhost:8501   (source: jackpot-backend/frontend/)
postgres          PostgreSQL           localhost:5432
minio             Object storage       localhost:9000 (API), 9001 (console)
```

Note: the UI source lives inside `jackpot-backend/frontend/`, not in the
separate `jackpot-frontend` repo. That repo is a vestigial stub
(`print("Hello from jackpot-frontend!")`) kept only as a placeholder for
the Month 3 React migration — retiring it is on the Month 3 backlog.

Start/stop:
```bash
docker compose up -d          # start all services
docker compose up -d api      # restart API only (preserves DB data)
docker compose down           # stop (preserves volumes)
docker compose down -v        # stop and delete all data volumes
```

### Minikube (Month 2 only — JupyterHub workspace)

Minikube runs JupyterHub only. The FastAPI backend stays in Docker Compose.
JupyterHub pods reach the API via `minikube tunnel`.

```bash
# One-time setup (Month 2)
minikube start --driver=docker --cpus=4 --memory=4096
minikube addons enable ingress
minikube addons enable gcp-auth   # for GCS and GCP IAM simulation

# Deploy JupyterHub
helm repo add jupyterhub https://hub.jupyter.org/helm-chart/
helm upgrade --install jhub jupyterhub/jupyterhub -f jackpot-iac/jupyterhub/values.yaml

# Open tunnel so JupyterHub pods reach Docker Compose API
minikube tunnel   # keep running in a separate terminal
```

### Apple Silicon (M1/M2/M3) container note

Many bioinformatics tool containers are x86-only. When using
`PIPELINE_EXECUTOR=local` on Apple Silicon, add `--platform linux/amd64`
to the Nextflow process config. When using `PIPELINE_EXECUTOR=gcp_batch`,
GCP Batch VMs are x86 by default — no platform flag needed. Prefer
`gcp_batch` for pipeline testing even during development to avoid ARM
compatibility issues. GCP Batch spot instances are cheap for short test
runs.

---

## Frontend Architecture — Streamlit Now, React Later

JACKPOT's frontend runs on **Streamlit** for the prototype (Month 1–2).
This is the right choice for a solo Python developer on a 3-month timeline.
However, Streamlit has known limitations that will matter at production
scale. Understanding this informs how to structure the Streamlit code now
so that a future migration is as painless as possible.

### Why Streamlit works for the prototype

- No JavaScript/HTML/CSS required — iterate on UI in Python
- Fast gap between idea and working screen
- Backend and UI can be developed in the same session

### When Streamlit starts to hurt

The signal to begin the React migration is when any of these are true:
- Writing more `st.components.v1.html()` than `st.dataframe()`
- Multi-step ingest workflows feel fragile due to `st.session_state` complexity
- Pipeline monitoring real-time updates feel choppy with polling
- Notification badges across sessions require external pub/sub
- Bulk select and complex table interactions require injected HTML

### How to structure Streamlit code for future migration

Keep `jackpot-backend/frontend/` organized so each Streamlit page maps 1:1 to a
future React route. This makes migration surgical rather than a rewrite.
The code lives inside `jackpot-backend/` (not in the `jackpot-frontend`
repo, which is a vestigial stub — see Critical Rule 50).

```
jackpot-backend/frontend/
├── __init__.py
├── app.py                  # Entry point — navigation only
├── pages/                  # Streamlit auto-loads each file as a sidebar page
│   ├── __init__.py
│   ├── dashboard.py        # → /dashboard
│   ├── search.py           # → /search
│   ├── upload.py           # → /upload
│   ├── data_entry.py       # → /data-entry
│   ├── my_samples.py       # → /my-samples
│   ├── datasets.py         # → /datasets
│   ├── access_requests.py  # → /access-requests
│   ├── notifications.py    # → /notifications
│   └── pipelines.py        # → /pipelines
├── lib/                    # Cross-page helpers
│   ├── __init__.py
│   ├── api.py              # ApiClient + ApiError — single HTTP surface
│   └── session.py          # current_user(), my_user_id(), etc.
└── components/             # Reusable widgets
    ├── __init__.py
    ├── sample_table.py     # Sample list with bulk select (Month 2+)
    ├── pipeline_status.py  # Pipeline run status widget (Month 2+)
    ├── metadata_form.py    # Tier-aware metadata input form (Month 2+)
    ├── scrub_badge.py      # Scrub status indicator (Month 2+)
    └── notifications.py    # Notification badge and drawer (Month 2+)
```

Admin pages (`lab_director`, `platform_admin`, `archive_requests`,
`billing`) are intentionally absent — they're deferred to Month 3.

Never put business logic in Streamlit pages — all logic belongs in the
FastAPI backend. Streamlit pages are thin display layers that call the
API and render responses. This constraint makes the React migration
straightforward: replace the display layer, keep everything else.

### Migration path (Year 2)

When the signal arrives: build React + shadcn/ui + TanStack Query in
`jackpot-frontend`. Run Streamlit and React in parallel — Streamlit for
admin/power users, React for the polished researcher-facing UI. Retire
Streamlit when React covers all the same ground. The FastAPI backend
requires zero changes — it is already frontend-agnostic.

---

## Agent skills

Per-repo configuration consumed by the `mattpocock-skills` engineering
skills. Edit these files directly to change the conventions; re-run
`/mattpocock-skills:setup-matt-pocock-skills` only to switch issue
trackers or start over.

### Issue tracker

Issues live in GitHub Issues on `Midnight-Oil-Innovation/jackpot`, via
the `gh` CLI. PRs are not treated as a request surface. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five canonical triage roles, using the default label strings
(`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`,
`wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` (the glossary) and `docs/adr/` (decision
records) at the repo root. `docs/architecture.md` holds the architecture. See
`docs/agents/domain.md`.

## Alembic single-flight (hard rule)

Only one migration may be in flight at a time. Before writing a migration, confirm no
other branch or open PR adds one. Never create a migration that shares a
`down_revision` with an existing migration. Run `uv run python scripts/check_migration_heads.py`
before committing any migration.

## Authorization-path serialization (hard rule)

Work on the **authorization decision path** runs one session at a time. Never
parallel-batch it, never run two such branches concurrently.

The path is:

- `backend/backend/auth/guards.py` — `require_capability`, `get_current_user`,
  the federation peer authenticator
- `backend/backend/authz/**` — the `permit()` engine, `visibility_sql_clause`,
  scope construction, principal loading, the reseed
- migrations that create or populate `authz_capability_grants` /
  `authz_policies`
- any route change that adds, removes, or moves a permission check
- `tests/authz/**`, especially `preflight.py` and its divergence registry

**Why, and it is not merge friction.** Authorization failures fail *open*. A
bad merge in most code throws, 500s, or fails a test; a bad merge here returns
200 to a request that should have been refused, and nothing in the response,
the logs, or the audit trail says so. The cost of catching it late is not a
rollback — it is not knowing who saw what in the meantime. Serial review is
cheap against that.

Secondary: every batch touches `tests/authz/preflight.py`, which encodes what
"correct" means. Two branches editing it produce a conflict resolved by
whoever merges second, in the file that would otherwise have caught the error.

**In practice:** `parallel_safe: false` on the backlog entry, one open PR at a
time across these files, and a full `uv run pytest tests/authz/` before each
merge — not just the tests the change touched. `jackpot-batch prepare` also refuses
any batch of more than one whose members declare these paths, so the rule no
longer rests on someone remembering to set the flag. That list is
`SERIALIZED_PATHS` in `scripts_jackpot/jackpot_batch.py` and its test asserts
every path in it still exists here — which is what caught
`backend/backend/permissions.py`, listed above until 2026-09-26 and deleted
from the codebase by M2 in #174. A path that cannot exist is a rule that
cannot fire, and one dead entry makes the whole list read as enforced.

**Provenance:** the phrase "auth-adjacent, do not parallel-batch" appeared in
backlog `parallel_safe_reason` fields from May 2026, citing
`scripts_jackpot/coding_scripts_howto.md`. That document describes the batch
tooling and contains no such rule — the citation never resolved. This section
is the rule the entries were reaching for, written down (2026-08-31).

## Dependency policy (hard rule)

Every new dependency passes two gates before it lands:
1. License compatible with AGPL-3.0 (`scripts/verify_licenses.py`). BSL, SSPL, and
   other non-compatible licenses are rejected regardless of technical merit.
2. No known blocking vulnerability (deptrust).
Check both before proposing a dependency. Commit `pyproject.toml` and `uv.lock` together.

**A Dependabot PR is a dependency change, and both gates run per package.**
`scripts/verify_licenses.py` and deptrust must pass on every package the PR's
lockfile actually moves — not on the packages its title names. **A green test
suite does not substitute for either.** Neither gate is a test, and no test in
this repo fails because a transitive dependency gained an advisory, so "suite
green" and "gated" are independent claims and only one of them is checked by
CI.

Four properties of a lockfile bump make the per-package rule load-bearing, all
four observed on the 2026-10-22 audit of #325/#293/#292/#290:

* **The title undercounts, often badly.** #290 was titled "2 updates"
  (`alembic`, `click`); its `uv.lock` moved **10** packages, including
  `grpcio 1.80.0 → 1.84.1`, `grpcio-status 1.62.3 → 1.84.1` and
  `cryptography 50.0.0 → 50.0.2`. Vetting the two named packages clears the PR
  while eight others ride along unexamined. #325 said "2 updates" and moved 4.
* **The delta is computed against the merge base, never the branch tip.** A
  two-way `development`-vs-branch diff reports every package the branch has not
  caught up on as a *downgrade*. #290 read as reverting #293's `types-pyyaml`
  bump; `git merge-tree --write-tree` showed the merge keeping the newer pin and
  a self-consistent lock, because only one side had touched that line. Use
  `git merge-base`, or inspect the merge result — a tip diff will manufacture
  regressions that do not exist and hide ones that do.
* **`review` and `unknown` are not passes.** deptrust returns `unknown`
  whenever a provider errors, and an unauthenticated GitHub Advisory DB lookup
  rate-limits at 60/hour — which a single audit of four PRs exhausts, after
  which every remaining answer is `unknown` while still looking like a result.
  An `unknown` is an *unchecked* package. The fix is `DEPTRUST_GITHUB_TOKEN` in
  CI or `DEPTRUST_GITHUB_AUTH=gh` locally, never a re-read of the same reply.
  A `recent_release` signal is also not a pass: `grpcio 1.84.1` was four hours
  old at audit time.
* **The gate pays for itself on the boring PRs.** `certifi 2026.4.22`, the
  version `development` had been pinned to, carried one **critical** advisory,
  and `virtualenv 21.7.13` carried **eight** (5 high, 3 medium). #325 — a PR
  whose title names a routine patch bump — resolved nine vulnerabilities. The
  suite was green both before and after it, which is exactly the point.

Record the per-package results in the PR body: package, old → new, license
result, deptrust recommendation, advisory coverage. An audit nobody wrote down
is re-run from scratch by the next person, or skipped.
