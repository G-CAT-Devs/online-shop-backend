#!/usr/bin/env bash
# =============================================================================
# GCAT Shop Backend — continuous integration without GitHub Actions
#
#   scripts/ci.sh [--sqlite-only] [--no-install] [--skip-lint]
#
# This is the exact sequence .github/workflows/django.yml ran:
#
#   lint      ruff --select E9,F63,F7,F82     (undefined names, syntax errors)
#   sqlite    manage.py check
#             makemigrations --check --dry-run  (nobody forgot a migration)
#             manage.py test                    (USE_SQLITE=True)
#   postgres  the same three, against a real PostgreSQL
#
# PostgreSQL runs in a throwaway Docker container when Docker is available;
# otherwise it is skipped with a clear message rather than silently passed.
#
# Exit codes: 0 green · 2 usage · 1 a step failed
# =============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PYTHON="${PYTHON:-python3}"
VENV_DIR="${VENV_DIR:-.venv-ci}"
SQLITE_ONLY=false
INSTALL=true
SKIP_LINT=false

while [ $# -gt 0 ]; do
    case "$1" in
        --sqlite-only) SQLITE_ONLY=true; shift ;;
        --no-install)  INSTALL=false; shift ;;
        --skip-lint)   SKIP_LINT=true; shift ;;
        -h|--help)     sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "ci: unknown argument: $1" >&2; exit 2 ;;
    esac
done

step() { printf '\n[%s] %s\n' "$1" "$2"; }
fail() { printf '\nci: FAILED — %s\n' "$1" >&2; exit 1; }

# --- environment -------------------------------------------------------------
export DEBUG=False
export USE_SQLITE=True
export USE_MINIO=False
# Test-only key. Real deployments use a 50+ character random SECRET_KEY.
export SECRET_KEY="ci-only-django-test-key-not-for-real-deployments-123456"
export DJANGO_SETTINGS_MODULE=config.settings

if [ "$INSTALL" = true ]; then
    step 1/6 "preparing $VENV_DIR and installing requirements/local.txt"
    if [ ! -d "$VENV_DIR" ]; then
        "$PYTHON" -m venv "$VENV_DIR" || fail "could not create a virtualenv"
    fi
    # shellcheck disable=SC1091
    . "$VENV_DIR/bin/activate"
    python -m pip install --upgrade pip --quiet
    pip install -r requirements/local.txt --quiet || fail "dependency install"
else
    step 1/6 "install skipped (--no-install)"
    if [ -d "$VENV_DIR" ]; then
        # shellcheck disable=SC1091
        . "$VENV_DIR/bin/activate"
    fi
fi

# --- lint --------------------------------------------------------------------
if [ "$SKIP_LINT" = false ]; then
    step 2/6 "ruff: syntax errors and undefined names"
    ruff check --select E9,F63,F7,F82 . || fail "lint"
else
    step 2/6 "lint skipped (--skip-lint)"
fi

# --- sqlite ------------------------------------------------------------------
step 3/6 "django system check (sqlite)"
python manage.py check || fail "manage.py check"

step 4/6 "migrations are complete (sqlite)"
python manage.py makemigrations --check --dry-run || fail "missing migrations"

step 5/6 "test suite (sqlite)"
python manage.py test --noinput || fail "sqlite tests"

# --- postgres ----------------------------------------------------------------
if [ "$SQLITE_ONLY" = true ]; then
    step 6/6 "postgres skipped (--sqlite-only)"
elif ! command -v docker >/dev/null 2>&1; then
    step 6/6 "postgres skipped — docker is not available"
    echo "  install Docker, or run only --sqlite-only and accept the gap:"
    echo "  row locks, transactional concurrency and JSONB are PostgreSQL-only here."
else
    step 6/6 "test suite against PostgreSQL 16 in a throwaway container"
    NAME="gcat-ci-pg-$$"
    cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
    trap cleanup EXIT

    docker run -d --rm --name "$NAME" \
        -e POSTGRES_DB=ci_shop \
        -e POSTGRES_USER=ci_user \
        -e POSTGRES_PASSWORD=ci_password \
        -p 127.0.0.1::5432 \
        postgres:16-alpine >/dev/null || fail "could not start PostgreSQL"

    PORT="$(docker port "$NAME" 5432/tcp | head -n1 | sed 's/.*://')"
    echo "  container $NAME on 127.0.0.1:$PORT"

    for _ in $(seq 1 30); do
        if docker exec "$NAME" pg_isready -U ci_user -d ci_shop >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    docker exec "$NAME" pg_isready -U ci_user -d ci_shop >/dev/null 2>&1 \
        || fail "PostgreSQL did not become ready"

    (
        export USE_SQLITE=False
        export DB_NAME=ci_shop DB_USER=ci_user DB_PASSWORD=ci_password
        export DB_HOST=127.0.0.1 DB_PORT="$PORT"
        python manage.py check
        python manage.py makemigrations --check --dry-run
        python manage.py test --noinput
    ) || fail "postgres tests"
fi

printf '\nci: green\n'
