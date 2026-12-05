# GCAT Shop Backend

Django REST Framework backend for the GCAT online shop: catalog, orders,
payments, customer wallets, staff reports, supplier (reseller) catalog import,
support tickets and centralized GCAT login.

## Documentation

| Document | Audience |
|---|---|
| [API_REFERENCE.md](API_REFERENCE.md) | Frontend and Telegram bot teams: endpoints, auth, payloads, notes |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Operators: Docker Compose, migrations, backups, limits |
| [shop_suppliers/README.md](shop_suppliers/README.md) | Supplier catalog import and its safety limits |
| [shop_payments/README.md](shop_payments/README.md) | Payment gateway configuration and reconciliation |
| [central_auth/README.md](central_auth/README.md) | GCAT centralized login integration |

## What works today

- Register/login/refresh/logout with JWT.
- Public catalog of active products; admin-managed catalog and stock.
- Orders with server-side pricing, atomic stock reservation and idempotency.
- ZarinPal (IRT) and NOWPayments (USD) payment initiation with verified
  callbacks (disabled until configured).
- Customer wallet with an append-only ledger; staff can adjust balances.
- Staff sales overview, daily revenue and stock reports.
- Supplier catalog import from AIX and Akunding (read-only at the supplier).
- Tickets, notifications, feedback, discount codes.

## What is not implemented yet

- Wallet payment at checkout.
- Delivering supplier codes/accounts through the API.
- Automatic supplier purchase after payment.
- Discount codes applied at checkout.
- Email/phone verification and password reset.
- Central GCAT login in production (the IdP must support PKCE first).

## Quick start (local)

```bash
cp .env.example .env      # set SECRET_KEY, USE_SQLITE=True for a quick trial
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements/local.txt
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Then open `http://127.0.0.1:8000/admin/` or
`http://127.0.0.1:8000/api/v1/shop/products/`.

## Import the reseller catalog

Set `AIX_API_KEY` and/or `AKUNDING_API_KEY` in `.env`, then:

```bash
python manage.py sync_suppliers --provider all --dry-run   # preview
python manage.py sync_suppliers --provider all             # import (inactive)
```

Review prices in the admin, set sellable stock, then activate the products.

## Testing

```bash
USE_SQLITE=True python manage.py test
```

