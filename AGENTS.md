# AGENTS.md — GCAT Shop Backend

## What this repository is

Django + DRF API behind `api-shop.gcat.ir`: catalog, orders, payments, wallet,
support. Clients are the web shop and the Telegram bot.

Read first: [README.md](README.md), [API_REFERENCE.md](API_REFERENCE.md),
[DEPLOYMENT.md](DEPLOYMENT.md), [shop_payments/README.md](shop_payments/README.md),
[shop_suppliers/README.md](shop_suppliers/README.md).

## CI and image publishing without GitHub Actions

GitHub Actions is blocked by **billing**, not configuration. The two workflows
are mirrored by **agent actions** that run the same scripts:

| Workflow | Action | Where | Risk |
|---|---|---|---|
| `.github/workflows/django.yml` | `ci` | local | low |
| `.github/workflows/publish-image.yml` | `publish-image` | local | medium |

```bash
./scripts/agent-action.sh list
./scripts/agent-action.sh plan ci
./scripts/agent-action.sh run  ci

./scripts/agent-action.sh plan publish-image --var target=ghcr
./scripts/agent-action.sh run  publish-image --var target=ghcr
```

The runner is vendored from `G-CAT-Devs/infra`. Do not edit `scripts/agent-action.sh`
here — edit it in `infra` and re-vendor:

```bash
infra/scripts/vendor-agent-action.sh <path-to-this-repo>
```

## The delivery loop

```
ci (green)  →  publish-image  →  set the SHA in infra/versions.yaml
                                      →  infra: run deploy-app --var app=shop-backend
```

A red `ci` must never produce a deployable image.

## Rules

1. **Never invent a version.** `infra/versions.yaml` is the only place a deployed
   tag is written. Images are tagged with a full commit SHA.
2. **Never commit `.env`.** Real values live on the server only.
3. **Payments are money.** Anything under `shop_payments/` must keep:
   - no amount or status accepted from a client,
   - an uncertain provider outcome going to `reconcile`, never retried automatically,
   - the audit trail (`PaymentAudit`) intact.
4. **Delivery secrets stay encrypted.** `shop_suppliers.EncryptedDelivery` holds
   Fernet ciphertext; supplier delivery is hard-disabled until the payment-ledger
   review in `shop_suppliers/README.md` is done.
5. **Migrations must be committed.** `manage.py makemigrations --check` runs in
   `ci` and will fail the build otherwise.
6. **SQLite tests are not proof.** Row locking and transactional concurrency only
   exist on PostgreSQL — run `ci` without `--sqlite-only` before shipping.

## Testing quickly

```bash
./scripts/ci.sh --sqlite-only --no-install   # fast loop, reuses .venv-ci
./scripts/ci.sh                              # full, PostgreSQL via Docker
```

## Known gaps

- `ci` falls back to SQLite-only when Docker is unavailable, and says so. Do not
  treat that as a pass for concurrency work.
- Payment gateways ship disabled (`SHOP_PAYMENTS_*_ENABLED=False`); a deploy does
  not imply they are live.
