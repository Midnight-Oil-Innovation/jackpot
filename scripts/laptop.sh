#!/usr/bin/env bash
# Run JACKPOT on this machine without Docker: API and UI on the host, host
# Postgres, local filesystem storage. See docs/laptop_quickstart.md.
#
#   scripts/laptop.sh env   write instances/host/.env.local (once; never overwrites)
#   scripts/laptop.sh api   migrate the database, then serve the API on :8000
#   scripts/laptop.sh ui    serve the Streamlit UI on :8501
set -euo pipefail

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
ENV_FILE="$ROOT/instances/host/.env.local"
DATA="${JACKPOT_HOME:-$HOME/.jackpot}"

load_env() {
    [ -f "$ENV_FILE" ] || { echo "No $ENV_FILE. Run: scripts/laptop.sh env" >&2; exit 1; }
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
}

case "${1:-}" in
env)
    [ -e "$ENV_FILE" ] && { echo "$ENV_FILE exists; leaving it alone." >&2; exit 0; }
    mkdir -p "$(dirname "$ENV_FILE")" "$DATA/storage" "$DATA/work"
    umask 077
    # Generated first, as plain assignments, so a missing openssl stops the
    # script here instead of writing an env file with empty secrets.
    jwt_key="$(openssl rand -hex 32)"
    presign_secret="$(openssl rand -hex 32)"
    # The file is sourced by bash (load_env), so every value is shell-quoted:
    # a path with a space or a URL with & or $ survives intact. DATABASE_URL
    # is written only when the caller sets one; otherwise the application's
    # own local default applies.
    {
        printf '%s=%q\n' \
            ENV local \
            JACKPOT_API_URL http://localhost:8000 \
            API_BASE_URL http://localhost:8000 \
            MOCK_USER_EMAIL admin@example.org \
            CORS_ORIGINS http://localhost:8501 \
            STORAGE_BACKEND local \
            LOCAL_STORAGE_ROOT "$DATA/storage" \
            JACKPOT_WORK_DIR "$DATA/work" \
            DLP_ENABLED false \
            JACKPOT_CRED_JWT_SIGNING_KEY "$jwt_key" \
            JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET "$presign_secret"
        if [ -n "${DATABASE_URL:-}" ]; then
            printf '%s=%q\n' DATABASE_URL "$DATABASE_URL"
        fi
    } >"$ENV_FILE"
    echo "Wrote $ENV_FILE"
    ;;
api)
    load_env
    cd "$ROOT/backend"
    uv run alembic upgrade head
    exec uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000
    ;;
ui)
    load_env
    cd "$ROOT"
    PYTHONPATH="$ROOT" exec uv run streamlit run frontend/app.py \
        --server.port=8501 --server.address=127.0.0.1
    ;;
*)
    sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
