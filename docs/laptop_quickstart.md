> **Status:** Reference — how to run JACKPOT on one machine without Docker.

# Laptop quickstart

Runs the API and the Streamlit UI on the host, against a Postgres already
running on the host, with uploads stored on the local filesystem. No API
container and no object store. Containers are needed only later, for
pipeline tools, through Colima.

## Prerequisites

- `uv`, and Postgres 16 listening on `localhost:5432`
- a database and role the API can use. With nothing set, the application's
  built-in local default applies (database `jackpot_db`). To use another, set
  `DATABASE_URL` before the first step and it is written to the env file.

## Run it

```bash
scripts/laptop.sh env    # once: writes instances/host/.env.local
scripts/laptop.sh api    # terminal 1: migrates the database, serves :8000
scripts/laptop.sh ui     # terminal 2: serves :8501
```

Then open `http://localhost:8501`, or check the API:

```bash
curl http://localhost:8000/health
```

## What the first step writes

`instances/host/.env.local`, mode 0600, gitignored. It holds the settings
below plus two secrets generated on this machine: the JWT signing key and
the key the local storage backend requires for signing download links
(no route serves those links yet, so downloads are not available here). Neither is ever committed.
The step never overwrites an existing file; delete the file to start over.

| Setting | Value | Meaning |
|---|---|---|
| `STORAGE_BACKEND` | `local` | uploads go to the filesystem |
| `LOCAL_STORAGE_ROOT` | `~/.jackpot/storage` | where they go |
| `JACKPOT_WORK_DIR` | `~/.jackpot/work` | where pipeline runs write |
| `MOCK_USER_EMAIL` | `admin@example.org` | the seeded admin; there is no login |

Set `JACKPOT_HOME` before the first step to put storage and work somewhere
other than `~/.jackpot`.

Both servers bind to `127.0.0.1` only. The mock user has no password, so do
not expose these ports to a network.

## Reference databases

```bash
uv run jackpot refdata list                 # what exists, size, installed or not
uv run jackpot refdata fetch mlst           # download, checksum, install
uv run jackpot refdata register mlst /path  # use a directory you staged yourself
uv run jackpot refdata verify               # recheck installed checksums
```

They live in `~/.jackpot/refdata`. To move them, set
`JACKPOT_REFERENCE_DATA_DIR` for both the API (in the env file) and the shell
that runs `jackpot refdata`, or pass `jackpot refdata --dir`. A launch that
needs a missing database is refused with the fetch command to run.

Scrubbing long reads (Oxford Nanopore, PacBio) also needs a minimap2 index, which
the first such run builds from `human-t2t-hla-argos985`. That build needs about
14 GiB of memory, an estimate. On a Mac, give Docker's VM 16 GiB or more; with less,
the run fails and prints the command to build the 7.7 GB index on a larger machine.
On Linux, Nextflow refuses any long-read scrub on a machine with less than 14 GiB.
Short reads need neither.

An interactive `jackpot init configure` (scenarios A to C) also offers to fetch
them. The default is no.

## Pipeline work directory

The seeded `default-local` execution profile has an empty work directory,
which means "use `JACKPOT_WORK_DIR`". An operator who sets a path on the
profile overrides it.
