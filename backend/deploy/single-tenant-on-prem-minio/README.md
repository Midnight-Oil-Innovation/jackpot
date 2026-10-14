> **Status:** Reference — UNSUPPORTED deployment example.

# Single-tenant on-prem with MinIO — UNSUPPORTED

**Do not deploy this.** It is kept as the reference env shape for an
S3-compatible endpoint, not as a recommended configuration.

## Why

MinIO community edition stopped being released.
`RELEASE.2025-10-15T17-29-55Z` is the last tagged AGPL version — there
is no later community release, so nothing here can be fixed by moving
the pin forward. `deptrust` on `minio/minio` at that tag returns
**`block`** (risk score 95, no safe version available).

Seven advisories are unfixed in every community release:

| GHSA | CVE | Severity | What it is |
|---|---|---|---|
| `GHSA-5cx5-wh4m-82fh` | CVE-2026-33322 | critical | JWT algorithm confusion in the OIDC path |
| `GHSA-jv87-32hw-hh99` | CVE-2026-33419 | critical | LDAP brute-force via user enumeration |
| `GHSA-3rh2-v3gr-35p9` | CVE-2026-34204 | high | SSE metadata injection |
| `GHSA-h749-fxx7-pwpg` | CVE-2026-39414 | high | DoS in S3 Select CSV parsing |
| `GHSA-9c4q-hq6p-c237` | CVE-2026-40344 | high | unauthenticated object write |
| `GHSA-hv4r-mvr4-25vw` | CVE-2026-41145 | high | unauthenticated object write |
| `GHSA-xh8f-g2qw-gcm7` | CVE-2026-42600 | medium | fixed only on master (`0.0.0-20260414213245`), never in a release |

Two unauthenticated object writes is the line. An instance reachable
from a lab network, holding real sequence data, is not a risk anyone
should accept to save configuring a different store.

## What about CI and the laptop stack?

`tests/container_images.py` and `docker-compose.yml` do pin a MinIO
image built from that same final tag, under an explicit scoped waiver
of the dependency policy documented in `docs/dockerfile_strategy.md`.
That waiver covers ephemeral containers on a developer or runner
machine, holding synthetic fixture data, bound to `127.0.0.1` in the
compose stack, with
credentials published in this repo. None of those conditions describe a
deployment, which is why the waiver stops at the repo's own test and
dev stack and this example sits outside it. The GHCR packages are kept
**private** for the same reason.

## What to use instead

| Instead | Where |
|---|---|
| Filesystem storage (`STORAGE_BACKEND=local`) | `../single-tenant-local-fs/.env.example` |
| GCS | `../single-tenant-gcp/.env.example` |
| S3 | `../single-tenant-aws/.env.example` |

The supported self-hosted object store is the open question in
`B-INFRA-OBJSTORE-1`, which is **blocking for any scenario that ships
object storage** and carries the CVE list above as its justification.
When it lands, either this directory is replaced by the selected store's
example or this file says MinIO was re-evaluated and why.
