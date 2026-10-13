> **Status:** Reference — current container-image build strategy.

# Dockerfile strategy

How the JACKPOT container images are built, what each contains, and
when to use which. Surfaced from the post-monorepo housekeeping pass —
the previous state had multiple unsigned-off implicit choices.

## Image variants

JACKPOT ships two images out of `Dockerfile.api` and `Dockerfile.ui`
at the workspace root. Production deploys (Scenarios A multi-server,
B HPC, C cloud — plus the federation-as-runtime-config and sovereignty-as-
runtime-policy variants of those) use the Helm chart at
`deploy/helm/jackpot-api/` and pin specific tags; local dev (Scenario A
laptop case) and CI (Scenario D test) use `docker-compose.yml` which
builds the images from the same Dockerfiles via `build:`. (Note: this
doc predates the May 2026 Cluster A merge, which consolidated 6 install
scenarios A-F to 4 scenarios A-D with federation / multi-tenancy /
sovereignty as runtime configurations. See `docs/architecture.md` v6.0 §3.)

| Image           | Source              | Used by                           | Contains                                  |
|-----------------|---------------------|-----------------------------------|-------------------------------------------|
| `jackpot_api`   | `Dockerfile.api`    | `api` service in compose; Helm    | FastAPI app + uv venv at `/opt/venv`      |
| `jackpot_ui`    | `Dockerfile.ui`     | `ui` service in compose           | Streamlit researcher UI + uv venv         |

Both images base on `python:3.11-slim` and use `uv` from
`ghcr.io/astral-sh/uv:latest` for dependency resolution.

## The lean-vs-include-dev question

`uv sync` has two relevant modes for a workspace member:

- `uv sync --frozen --no-dev` — installs only the runtime deps
  declared in `[project].dependencies`. Smallest image, but tests
  cannot run inside the container without a follow-up
  `uv pip install`.
- `uv sync --frozen --all-groups` — also installs
  `[dependency-groups.dev]` (pytest, testcontainers, hypothesis,
  ruff, mypy, etc.). Larger image, but the same image can run the
  test suite end-to-end without any post-build steps.

**JACKPOT chose `--all-groups` for `Dockerfile.api`** as of the
post-monorepo housekeeping pass + P0f F-3 (May 2026). `Dockerfile.ui`
stays on `--no-dev` because the UI image never runs tests.

The reasoning for including dev deps in the api image:

1. **Local dev (Scenario A laptop case) and CI (Scenario D test) both run the test
   suite from inside the api container** once the docker socket is
   mounted (see `docker-compose.yml`). A lean image forces
   contributors to run tests from the host, which works but creates
   asymmetry between "tests as a developer runs them" and "tests as
   CI runs them" — a known source of flake.
2. **The Apple-Silicon path (`PIPELINE_EXECUTOR=local`) regularly
   needs an interactive shell into the api container** to debug
   bioinformatics container compatibility. Having pytest available
   in that shell is consistently useful.
3. **Production images are built and tagged separately** by the Helm
   chart pipeline (deploy/helm/jackpot-api/). The compose-built
   image is never deployed to GCP. Image size for laptop dev is
   measured in disk-on-the-developer's-laptop, not bandwidth in a
   pull.

If image size becomes a real constraint for laptop dev (currently
~600MB), the right fix is a multi-stage build that produces both
`api-prod` and `api-dev` tags from one Dockerfile rather than
flipping the choice. Don't optimize prematurely.

## How to add a new dependency

**Runtime dep** (used by the FastAPI app, the validator, the
ingest gate, etc.):

```bash
cd backend
uv add <package>
```

This appends to `backend/pyproject.toml`'s `[project].dependencies`
and updates the workspace `uv.lock`.

**Dev dep** (test, lint, dev tooling):

```bash
cd backend
uv add --dev <package>
```

This appends to `backend/pyproject.toml`'s `[dependency-groups.dev]`
and updates the workspace `uv.lock`. The api image picks it up on
next `docker compose build api`.

Same flow applies to `cli/` and `schema/` — `uv add` from inside
the workspace member directory.

After either, rebuild the image:

```bash
COMPOSE_PROFILES=laptop docker compose build api
COMPOSE_PROFILES=laptop docker compose up -d api
```

## Production-vs-laptop divergence

The Helm chart at `deploy/helm/jackpot-api/` may build a leaner
image for production where the test suite is irrelevant. That choice
is independent of this document and lives with the chart values.

For the avoidance of doubt: this document describes the
**compose-built laptop and CI image only**.

## Third-party images we mirror

MinIO community edition is **source-only**. The Docker Hub namespace was
withdrawn (#232 moved the pin to quay.io), quay.io now answers 401 to an
anonymous pull, `ghcr.io/minio/minio` answers 403, and the upstream tree
is frozen: the AGPL source is still published and tagged, and nothing
publishes a binary image from it. The effect on this repo was total — the
"Backend + workspace tests" job died in *Pre-pull test container images*
before pytest ran, so CI reported red without having evaluated any diff
(`B-CI-MINIO-IMAGE-GONE`).

So `.github/workflows/mirror-objectstore.yml` builds `minio` and `mc`
from source at a pinned release commit and pushes them to
`ghcr.io/midnight-oil-innovation/`. The repo pins the result **by
digest**, not by tag — a tag in a registry we control is still a movable
label, and the point of building it ourselves is to know exactly what the
fixtures start.

**This is a bridge.** It keeps CI honest while the real question —
whether JACKPOT should depend on MinIO at all — gets an ADR rather than
an afternoon's decision. That is `B-INFRA-OBJSTORE-1`; candidates and
criteria live there, and it deliberately does not pick one.

Two consequences worth knowing before touching either image:

- The images are shaped to their two consumers, not to upstream's
  layout: `ENTRYPOINT ["minio"]` so `command: server /data` in
  `docker-compose.yml` and `tests/storage/conftest.py` works unchanged,
  and `curl` is installed because the compose healthcheck shells out to
  it. Upstream's `docker-entrypoint.sh` user-switching is not
  reproduced; nothing here runs the container as a non-root user.
- A GHCR package starts **private**. CI authenticates with
  `GITHUB_TOKEN`, so it is unaffected, but a laptop running
  `docker compose up` pulls anonymously and will 401 until the package
  is made public (or the developer runs `docker login ghcr.io`). Making
  it public is a one-time click by whoever owns the org, and it is the
  right default here: the images are an unmodified AGPL-3.0 build of
  public source.
