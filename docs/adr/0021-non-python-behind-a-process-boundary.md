> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Non-Python components run only behind a process boundary

The Python-only constraint is retired and replaced by this rule:

> Everything inside `backend/` is Python. A non-Python component may exist
> only behind a process boundary that already exists in the architecture: a
> privacy or crypto hook implementation, a Nextflow process, or a CLI invoked
> by one of those. Every such component ships as a pinned container image,
> exposes a versioned wire format documented in `docs/`, and has a Python
> reference implementation of that wire format in tests so the boundary is
> verifiable without the component installed. No FFI, no cgo, no in-process
> bindings into the backend.

The text is taken from §2 of the PET and WBE strategy appendix, which is
outside this repository.

## Why

Two components the platform needs are not Python: multiparty encryption
libraries (Go or C++) and sequence-screening tools (Perl and Nextflow). A
blanket language ban excludes them. No rule at all lets a second toolchain
leak into the backend. This rule admits them and prices each new language at
one container, one wire format and one test harness.

## Consequences

The wire format is the contract, which is what makes an encryption backend
replaceable (ADR-0018 contract 4). This ADR names no library on purpose.

The Python reference implementation of each wire format is a deliverable with
its own budget. It is what lets CI exercise the boundary on a laptop without
the container.

`scripts/verify_licenses.py` and the dependency-trust checks walk a Python
dependency tree. A Go module or a C++ container needs its own license and
provenance check before the first non-Python component lands. Until that
exists, the license gate (ADR-0001) does not cover these components.

## Considered options

In-process bindings were rejected. They tie the backend to a native build on
every platform, and the published wheels for at least one candidate library
cover Linux x86-64 only (checked on PyPI 2026-12-30), which excludes the
arm64 laptop scenario without a source build.
