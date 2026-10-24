> **Status:** Canonical — contributor guide: setup, branch flow, tests and the commit sequence.
<!-- last_verified: 2026-10-23 -->
<!-- verified_by: manual -->
<!-- verified_against: 9589e2c -->

# Contributing to JACKPOT

JACKPOT is a pathogen genomics platform for genomic epidemiology,
bioinformatics and public-health research, licensed AGPL-3.0. This file is
the human-facing front door. `CLAUDE.md` holds the operating rules for AI
agents working in this repo; you do not need to read it to contribute, and
this file does not restate it.

## Prerequisites

- Python 3.12
- [`uv`](https://docs.astral.sh/uv/) for dependency and virtual-env management
  (never `pip`)
- [`pre-commit`](https://pre-commit.com/)
- PostgreSQL for the integration tests: either Docker, which the test suite
  uses to start a throwaway container, or a server you point it at (see
  [Running tests](#running-tests))

## Setup

```bash
git clone <repo>
cd jackpot
uv sync
pre-commit install
```

## Branch flow

- All work branches from `development`.
- Branch names follow `<type>/<backlog-id-or-slug>`, where `<type>` is one of
  `feat`, `fix`, `test`, `chore`, `refactor` or `docs` (for example
  `fix/login-redirect`).
- PRs target `development`, not `main`. Feature PRs are squash-merged and the
  branch is deleted.
- `main` is the release branch; only maintainers merge there.

## Running tests

```bash
uv run pytest tests/ schema/tests/ cli/tests/ -q
```

This is the run CI measures: serial, with coverage, and it fails below 80%.
While iterating, `uv run pytest <target> -q --no-cov -p no:cacheprovider -n auto`
is much faster.

The integration tests need a PostgreSQL. By default they start one in Docker
via testcontainers, so Docker must be running. To use a server you already
have instead, set `TEST_DATABASE_URL` to its connection URL; Docker is then
never touched. Unit tests need neither.

## The commit sequence — why it matters

`pre-commit` runs `ruff check` and `ruff format` as hooks. Both **auto-fix**
the staged files in place and then exit non-zero, and git reports:

```
files were modified by this hook
```

The commit is aborted. Nothing is wrong with your change; the hooks rewrote
it and are asking you to look. You then have to `git add` the rewritten files
and commit again.

Avoid the round trip by fixing and formatting first, so the hooks find nothing
to change and run as a verification pass over already-fixed code:

```bash
uv run ruff check --fix --exit-zero
uv run ruff format
git add -u
git commit -m "your message"
```

`git add -u` stages modified and deleted tracked files only. A new file still
needs an explicit `git add <path>`. Commit messages take the form
`type: description`.

## `scripts/gac.sh` — the lint-format-commit helper

`scripts/gac.sh` runs the sequence above in one step: the ruff fix and format
pass, `git add -u`, then `git commit` with the message you give it.

```bash
bash scripts/gac.sh "feat: my change"
```

It takes exactly one argument, the commit message, and prints a usage line and
exits 1 without one. The maintainer keeps the same sequence as a shell function
called `gac`; `scripts/gac.sh` is the checked-in equivalent for contributors
who do not have it. The hooks still run on the commit, so a failure there is
real and not something the script hides.

## Code style

Ruff handles formatting and linting, so there are no manual style decisions to
make.

## Questions and issues

Ask questions and report problems in the GitHub issue tracker for this
repository.
