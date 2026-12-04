# Deployment and operations

This is a manual starting point for local Compose development and a **single-host**
installation, not a production-readiness guarantee or an automated deployment.
It requires the Docker engine and a recent Docker Compose plugin supporting
`up --wait` (Compose v2.20 or newer). Commands below use a POSIX shell and run
from the repository root. Read the security and operations limitations before
exposing a service. The old `start.sh` setup wizard and historical Makefile
profile targets do not describe this Compose configuration; do not use them to
deploy it.

## Design and prerequisites

* Compose always runs PostgreSQL 16 and Redis 7, with persistent named volumes.
  Neither has a host-published port. `backend` uses Gunicorn as UID/GID 10001,
  with a read-only container filesystem; source is baked into the image and is
  never bind-mounted. Only the backend is published, on host loopback port 8000
  by default (`BACKEND_PORT` changes the host port). A separate trusted reverse
  proxy can route traffic to it. Do not bind it publicly without additional
  controls.
* `celery_worker` is optional (`--profile celery`) and uses the same image,
  database, broker and writable media/static/private ticket volumes. Migrations
  and static collection **never run automatically**; they are explicit single-operator
  steps, not worker startup hooks. PostgreSQL/Redis health checks cover those
  services only; there is no application readiness check in this Compose file.
* `static_data`, `media_data`, and `private_tickets_data` are named volumes
  mounted at `/app/staticfiles`, `/app/mediafiles`, and `/app/private_tickets`.
  They are shared between the app containers on this host. New private ticket
  attachments use the last volume even when S3 is enabled. Never publish or
  mount the private-ticket volume into the web server; authorize downloads via
  the application. Legacy attachments can still be in the old media/S3 store;
  review access and migrate them securely before relying on privacy.
  Django/Gunicorn does not serve collected static files or production media;
  supply a separately configured web server/object store. Compose does not
  install/configure that server or TLS. Media may contain sensitive files:
  protect access rather than indiscriminately publishing the media volume.
  MinIO is **not** included; if `USE_MINIO=True`, independently configure
  reachable external object storage and review its access policies.
* Named-volume initialization relies on Docker copying the image's writable
  directory ownership (10001:10001) into new empty volumes. If reusing a volume
  or moving to a storage driver that does not do this, an administrator must
  provision suitable ownership/permissions beforehand. The source filesystem is
  not writable; `/tmp` is ephemeral tmpfs. Logs go to container output; configure
  the Docker logging driver for rotation and central collection.

## Configuration

Copy `.env.example` to `.env`, edit it privately (`chmod 600 .env` on POSIX),
and replace every placeholder with appropriate values. Compose needs a real
`.env` file even when values are also exported in the shell. At minimum configure:

| Variable | Requirement |
| --- | --- |
| `SECRET_KEY` | Unique, cryptographically random Django secret; keep it private and stable. |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Non-empty PostgreSQL database/user and strong password. Compose requires these values; avoid default or shared credentials. |
| `DEBUG` | `True` only on a trusted local machine; `False` for deployment. Gunicorn is used in both cases. |
| `ALLOWED_HOSTS` | Comma-separated actual hostnames accepted by Django. |
| `ALLOWED_CORS`, `CSRF_TRUSTED_ORIGINS` | Restrict to actual frontend and HTTPS origins. |
| `USE_MINIO` | `False` for local volume-backed media, or `True` with external S3 settings and a reviewed access policy. |
| `BACKEND_PORT` | Optional host port; defaults to `8000`. |

Compose forces `USE_SQLITE=False`, `DB_HOST=db_postgres`, `DB_PORT=5432`, and
both `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` to
`redis://redis:6379/0`. Values for those settings in `.env` do not override the
Compose network settings. PostgreSQL database/user names and passwords must
match on both services; Compose sets them consistently from the variables above.
PostgreSQL's initialization variables are read only when its data directory is
first created: changing `.env` later does **not** rotate database roles or
passwords. Change them safely inside PostgreSQL too. A command in the caller's
environment takes precedence over `.env` for Compose interpolation, so avoid
stale exported values. Environment variables and `.env` are visible to users
with Docker/host access; use appropriate host permissions and a secret manager
where required. Never print `docker compose config` with real secrets into CI
logs or share its rendered output.

For production, also configure Django's security settings for your deployment,
including `SECURE_SSL_REDIRECT=True`, `SESSION_COOKIE_SECURE=True`, and
`CSRF_COOKIE_SECURE=True` after HTTPS and proxy handling are correctly set up.
Do not trust forwarded headers without configuring a trusted proxy. Confirm
payment sandbox/callback configuration and storage access before accepting real
traffic. Run `python manage.py check --deploy` in the deployment environment and
address its warnings; that check cannot prove the installation is secure.

## Initial startup (development or controlled single host)

First create and review `.env` as above; configure `USE_MINIO=False` unless you
have provisioned an external object store. Generate a secret locally, for
example with `python -c 'import secrets; print(secrets.token_urlsafe(64))'`;
copy the output into `.env` without sharing it.

```sh
# Validate configuration without printing interpolated secrets.
docker compose config --quiet
# Build once and start only the dependencies, waiting for their health checks.
docker compose build backend
docker compose up -d --wait db_postgres redis
# Exactly one operator runs the following two commands, with traffic and any
# old backend/worker instances stopped if changing a live schema.
docker compose run --rm --no-deps backend python manage.py migrate --noinput
docker compose run --rm --no-deps backend python manage.py collectstatic --noinput
# Start the web server only after the previous commands succeed.
docker compose up -d backend
# Optional, only after migrations are complete:
docker compose --profile celery up -d celery_worker
# Inspect status and logs; neither proves that HTTP requests are ready.
docker compose ps
docker compose logs --tail=100 backend
```

To create an administrator, run the interactive command separately and choose a
strong password:

```sh
docker compose run --rm --no-deps backend python manage.py createsuperuser
```

No superuser is created by container startup. Apply migrations after every
relevant release, never concurrently from multiple deployers. Before migrating a
live installation, take and verify a restorable backup, plan downtime and check
migration compatibility. A conservative update of an existing stack is:

```sh
docker compose --profile celery stop backend celery_worker
docker compose build backend
docker compose up -d --wait db_postgres redis
docker compose run --rm --no-deps backend python manage.py migrate --noinput
docker compose run --rm --no-deps backend python manage.py collectstatic --noinput
docker compose up -d --force-recreate backend
# If previously used, recreate the worker with the same freshly built image:
docker compose --profile celery up -d --force-recreate celery_worker
```

Stop if either one-off command fails; investigate rather than starting the app
against an unknown schema. The static volume can retain files from earlier
releases, so plan asset cleanup rather than assuming old paths are gone. Test a
rollback and migrations with representative data before production. Existing
containers can continue serving old code until recreated. To stop the stack
without deleting data, use `docker compose --profile celery down`; **do not**
use `down -v` unless intentionally destroying all Compose volumes. Back up and
regularly test restoration of PostgreSQL, uploaded media, and the private-ticket
volume; Redis persistence is not a substitute for an application-specific
recovery strategy.

## Local non-container SQLite and CI

For local work without Docker, create a Python virtual environment, install
`requirements/local.txt`, set `USE_SQLITE=True`, `USE_MINIO=False`, and set a
local `SECRET_KEY`; run `python manage.py migrate`, then
`python manage.py runserver`. This is separate from the Compose configuration.
Use shell environment variables or a private `.env`; do not commit secrets.

CI runs a targeted Ruff critical-error selection (`E9,F63,F7,F82`), Django
system checks, migration drift checks and the complete test suite for SQLite
under Python 3.10, 3.11 and 3.12. It runs the same Django checks and full suite
against a PostgreSQL 16 service under Python 3.12 (the image runtime). The
restricted Ruff selection is a baseline safety gate, not a claim that the
repository passes all configured lint rules. CI does not deploy or validate
infrastructure under live traffic.

## Remaining operational limitations

* There is no bundled HTTPS proxy, app-level health/readiness endpoint, backup,
  monitoring, image-signature verification, database high availability, secret
  manager or automatic deployment/rollback. Set these up and verify them for
  your environment; a running process alone is not an application readiness
  test.
* The central-auth integration is not approved for production: the documented
  provider lacks required PKCE support. See `central_auth/README.md` and complete
  the independent provider/security checks before enabling it. Gunicorn's access
  log omits query strings and referers, but all reverse proxies, CDNs, WAFs, APM
  and error logs must also redact OAuth codes/state, credentials and tokens.
  Verify the complete log pipeline before any authentication integration.
* Redis and PostgreSQL are isolated from host-published ports but share the
  Compose network; Redis is unauthenticated and broker/result data can be
  sensitive. Trust and restrict network participants, do not expose Redis, and
  use a secured external service/network policy if isolation is insufficient.
* Image tags are major-version pinned, not immutable digests; establish an image
  update and digest-pinning policy. Rebuild and validate deliberately. This is a
  single-host example, not a highly available or multi-host orchestration.
* Django serves media only in debug mode, and production serving/access control
  is intentionally not provisioned here. Set up static/media serving and
  authorization without giving the proxy write access to application code.
