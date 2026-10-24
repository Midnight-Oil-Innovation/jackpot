#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 1 ]; then
    echo "usage: bash scripts/gac.sh \"commit message\"" >&2
    exit 1
fi

uv run ruff check --fix --exit-zero
uv run ruff format
git add -u
git commit -m "$1"
