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
- A GHCR package starts **private** and these two **stay private**. CI
  authenticates with `GITHUB_TOKEN`, so it is unaffected; a laptop
  running `docker compose up` pulls anonymously and will 401 until the
  developer runs `docker login ghcr.io`. Publishing them was the earlier
  plan — they are an unmodified AGPL-3.0 build of public source, so the
  licence permits it — and the waiver below is why it is not happening.
  A public package is a convenient image, and the one thing this image
  must not be is convenient to run where it should not be.

### The MinIO pin fails deptrust, deliberately

`RELEASE.2025-10-15T17-29-55Z` is the **last** community-edition tag.
MinIO stopped tagging the AGPL source after it, so this pin is terminal:
there is no later community release to move to, and `deptrust` on
`minio/minio` at this tag returns **`block`** (risk score 95, no safe
version available) — permanently, by construction.

That collides with the dependency policy in `CLAUDE.md`, which admits a
dependency only when it has "no known blocking vulnerability". **This is
an explicit, scoped waiver of that gate**, recorded here because the
alternative is a rule everyone quietly steps over.

**Scope of the waiver — CI and local development only.** The image is
consumed in exactly two places:

| Consumer | What it is |
|---|---|
| `tests/container_images.py` (`MINIO`) | testcontainers fixture for `tests/storage/` |
| `docker-compose.yml` (`minio`, `minio_init`) | laptop stack, `laptop` and `ci` profiles |

Both are ephemeral, on a developer or runner machine, holding synthetic
fixture data, with a credential pair (`minioadmin`/`minioadmin`) that is
published in this repo and is therefore not a secret. For the compose
stack, localhost-only is enforced rather than assumed: the
compose mappings are `127.0.0.1:9000:9000` and `127.0.0.1:9001:9001`,
because `"9000:9000"` publishes on every interface and two of the seven
advisories below are unauthenticated object write — on a laptop on a
shared network that pairing *is* the advisory. The testcontainers
fixture is the looser half and stays that way: `with_exposed_ports`
publishes a random host port on every interface, for the seconds the
`tests/storage/` session runs. Narrowing that needs a testcontainers
knob this pin does not have, and the exposure window is a test run
rather than an afternoon of laptop work. **No deployment target may ship this image.**
Scenario C (`single-org cloud`) uses GCS; Scenarios A and B must use a
supported object store, which is what `B-INFRA-OBJSTORE-1` selects. The
one on-prem MinIO example that exists —
`backend/deploy/single-tenant-on-prem-minio/` — is marked UNSUPPORTED
and carries this same list.

**The seven unfixed advisories.** Each is unfixed in any community
release, i.e. there is no version of the AGPL source that resolves it:

| GHSA | CVE | Severity | What it is |
|---|---|---|---|
| `GHSA-5cx5-wh4m-82fh` | CVE-2026-33322 | critical | JWT algorithm confusion in the OIDC path |
| `GHSA-jv87-32hw-hh99` | CVE-2026-33419 | critical | LDAP brute-force via user enumeration |
| `GHSA-3rh2-v3gr-35p9` | CVE-2026-34204 | high | SSE metadata injection |
| `GHSA-h749-fxx7-pwpg` | CVE-2026-39414 | high | DoS in S3 Select CSV parsing |
| `GHSA-9c4q-hq6p-c237` | CVE-2026-40344 | high | unauthenticated object write |
| `GHSA-hv4r-mvr4-25vw` | CVE-2026-41145 | high | unauthenticated object write |
| `GHSA-xh8f-g2qw-gcm7` | CVE-2026-42600 | medium | fixed only on master (`0.0.0-20260414213245`), never in a release |

Two of them are unauthenticated object write, which is why the "no
deployment target" line above is a hard boundary and not a preference.

What the new tag *does* buy, which is the reason for rebuilding rather
than leaving the 2024 pin alone: four advisories that the old pin carried
are fixed in it — `GHSA-cwq8-g58r-32hg` / CVE-2024-55949,
`GHSA-wc79-7x8x-2p58` / CVE-2025-27414, `GHSA-wg47-6jq2-q2hh` /
CVE-2025-31489, and `GHSA-jjjj-jwhf-8rgr` / CVE-2025-62506. `minio/mc` at
`RELEASE.2025-08-13T08-35-41Z` has no advisories at all (`allow`).

**The prior pin also failed this gate, and nobody checked.**
`RELEASE.2024-09-13T20-26-02Z` was chosen in the mirror work because it
was the release `tests/container_images.py` already pinned — a continuity
decision, not a security one — and it carried all seven of the above plus
the four now fixed. So this waiver does not newly accept a blocked
dependency; it writes down one the repo has been carrying unexamined,
and moves it to the least-bad terminal version. The gate was not
bypassed, it was never run, which is the failure worth noticing: a
policy that only applies to dependencies someone remembers to check is
not a policy.

**Expiry.** This waiver ends when `B-INFRA-OBJSTORE-1` completes. That
item is now **blocking for any scenario that ships object storage**, and
carries this CVE list as its justification. It does not expire on a date:
a date would come due and be extended, while the condition is the thing
that actually makes the waiver unnecessary.
