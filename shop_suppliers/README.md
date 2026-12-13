# Supplier integration — catalog import + manual delivery enabled; automatic purchasing HARD-DISABLED

This standalone app implements **catalog and balance clients** plus an operator command that
imports supplier products into the shop catalog. It contains no POST client, no buy endpoint, no webhook, no Celery task, no delivery import, and no operator switch that can enable fulfillment. `fulfill_order_item()` always raises `NotImplementedError`, including for paid orders. Delivery is now **manual-first**: staff record what the supplier issued with `manage.py deliver_order_item`, and the buyer — only the buyer — can read it back. It cannot spend a supplier wallet. This is the explicitly requested safe fallback, not a finished supplier-order integration.

## Importing the catalog (products page)

Add the reseller keys to `.env` (server-side only, never in the frontend):

```env
AIX_API_KEY=...
AKUNDING_API_KEY=...
```

Then run the operator command (read-only GETs at the supplier, no purchases):

```shell
python manage.py sync_suppliers --provider aix --dry-run   # preview only
python manage.py sync_suppliers --provider aix             # import, inactive
python manage.py sync_suppliers --provider akunding
python manage.py sync_suppliers --provider all --no-review  # activate immediately
```

Selling price = supplier USDT price × (1 + `SHOP_SUPPLIERS_IMPORT_MARGIN_PERCENT`/100).
Supplier prices and balances are in **USDT**, which is not automatically USD; the
margin is an explicit business policy, not an FX rate. Supplier stock is
advisory and is **never** copied into `shop.Product.stock_quantity`: an operator
sets sellable stock in the admin. Imported products stay inactive by default
until reviewed. Products are grouped under the `ai-subscriptions` category.
Re-running updates existing products by slug (`<provider>-<sku>`); supplier
entries that disappear are marked unavailable in the snapshot table. With
`--deactivate-missing` (and in the scheduled sync) their shop products are
deactivated, never deleted. With `--sync-stock` (and in the scheduled sync) the
supplier's stock becomes the sellable stock through the audited
`shop.services.set_available_stock` delta, so a concurrent sale is never
overwritten; without it stock stays a manual admin decision.

Zero supplier stock is handled **unconditionally**, independently of
`--deactivate-missing`: a snapshot row with `supplier_stock <= 0` never creates a
`shop.Product`, and an existing product for such a row is hidden
(`is_active=False`) — an active product with no supplier stock cannot be sold.
Nothing is deleted (`OrderItem.product` and `InventoryMovement.product` are
`on_delete=PROTECT`, and hiding is reversible), so when the supplier stock comes
back above zero the product is created if it was missing and re-activated
(`is_active=True` unless `SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW`, which keeps it
inactive until reviewed). Zero-stock products are skipped by the stock mirror
and re-synchronized when they return; the `deactivated` count in
`CatalogSyncRun` includes this hiding (only the active → inactive transition).

## Keeping the catalog up to date (scheduled sync)

`shop_suppliers.tasks.sync_supplier_catalog` runs `sync_catalog` and then imports
the fresh snapshot. It is scheduled by Celery beat when the deployment enables it:

| Setting | Default | Meaning |
| --- | --- | --- |
| `SHOP_SUPPLIERS_SYNC_ENABLED` | `False` | Register the hourly beat entries |
| `SHOP_SUPPLIERS_SYNC_MINUTES` | `60` | Interval between runs (per provider) |

The deployment must run **both** `celery worker` and `celery beat`. Each run is
serialized per provider with a database row lock (a concurrent tick skips, it
never hits the supplier twice) and a 30-minute cooldown. Outcomes are recorded in
`CatalogSyncRun` (last success/error, created/updated/deactivated counts, where
`deactivated` covers both vanished SKUs and zero-stock hiding), so an
operator can tell "nothing changed" from "has not run".

Imported products follow `SHOP_SUPPLIERS_IMPORT_REQUIRE_REVIEW` (default `True`:
new products stay inactive until reviewed). Run
`python manage.py sync_suppliers --provider all --no-review --deactivate-missing`
once to activate the current catalog without changing the deployment default.

Without Celery, the same work can be a cron entry on the host:

```shell
python manage.py sync_suppliers --provider all --sync --deactivate-missing
```


## Official sources and money

These documentation pages were read, **not** provider business endpoints: [AIX reseller API](https://aixstorex.com/account/api/docs) and [Akunding reseller API](https://akunding.shop/api/docs).

| Provider | Documented base (fixed in code) | Read-only catalog | Balance | Authentication | Settlement |
| --- | --- | --- | --- | --- | --- |
| AIX | `https://api.aixstorex.com/api` | `GET /products` | `GET /balance` | `Authorization: Bearer …` | USDT |
| Akunding | `https://akunding.shop/api` | `GET /v1/products?include_out_of_stock=true` | `GET /v1/me` | `Authorization: Bearer …` | USDT |

Both list supplier prices and balances in USDT. The shop uses USD and IRT. **USDT is not automatically equivalent to USD**; no conversions, FX rates, price margins, customer price ceilings, or automatic shop Product updates are performed. `SupplierProduct.supplier_stock` is an advisory observation, never `shop.Product.stock_quantity` or `committed_quantity`. Only records belonging to the synchronized supplier are changed; absent SKUs are marked unavailable, not deleted. If the provider payload fails validation, no product snapshot is changed. Catalog synchronization requires a row-locking database; it intentionally fails on SQLite and when called inside another database transaction. A DB-issued per-provider generation ensures later-started successful synchronizations supersede older ones without trusting worker clocks. No job is scheduled.

AIX [documents](https://aixstorex.com/account/api/docs#order) `POST /order` body `product_id`, `quantity`, `request_id`, `max_total`. `max_total` is an optional USDT decimal per provider but **must be mandatory and operator-derived** in any future implementation; a customer-supplied maximum must never authorize spending. The same persisted UUID and identical immutable arguments must be reused after timeout; AIX offers `GET /order?request_id=…` for reconciliation. A 404 is not proof that an in-flight order failed. AIX uses `completed` for a fully delivered order.

Akunding [documents](https://akunding.shop/api/docs#create-order) `POST /v1/orders` body integer `product_id`, `quantity`, and required `X-Idempotency-Key`. **It offers no `max_total` or pre-purchase enforced price ceiling**. A stale catalog price is not protection: any future purchase must remain off without explicit, informed operator approval of unbounded price risk, and risk controls. The same persisted UUID and same inputs must be retained for retries. A `paid` supplier order is still pending delivery; poll `GET /v1/orders/{id}` rather than place a new order. An unpaid failed attempt may release its key after seven days; the implementation must account for the provider's idempotency lifecycle and must never accidentally place a new purchase for an unknown prior outcome. Neither provider has been tested with keys, and no money has been spent.

## Parent integration and settings

The parent may add `shop_suppliers.apps.ShopSuppliersConfig` **after** the `shop` app, apply migrations (supplier `0001_initial` depends on `shop.0001_initial`), and optionally mount `include('shop_suppliers.urls')` at `/api/v1/shop/suppliers/`. Nothing in this app is registered with the Django admin. The only route supplied is `GET items/<order_item_uuid>/delivery/`; there is no list endpoint or status mutation endpoint. This is a **disabled placeholder**: authenticated requests always receive 404, including requests by the order owner and staff/superusers, regardless of status or encryption key. Order status alone is not sufficient proof of verified payment. No request can mark a delivery or expose encrypted data. Future authorized delivery must verify payment ledger and delivery state under the appropriate locks, and authorize only the exact owner; security-review that integration first. Protect TLS, reverse proxies, logs, APM and client-side caching too.

Set only via server-side secret management, not client-side, logs, Git, or URLs:

| Django setting | Required for | Meaning |
| --- | --- | --- |
| `SHOP_SUPPLIERS_AIX_API_KEY` | AIX read-only client | AIX bearer token |
| `SHOP_SUPPLIERS_AKUNDING_API_KEY` | Akunding read-only client | Akunding bearer token |
| `SHOP_SUPPLIERS_FERNET_KEY` | Encryption or decryption | Dedicated URL-safe base64 Fernet key; do not reuse Django `SECRET_KEY`. Missing/invalid keys fail closed. |

Generate the encryption key in the deployment secret manager with Fernet `generate_key()`; configure it on all workers. The encrypted delivery table is separate from transaction metadata; no plaintext is stored by its helper. There is no automatic key rotation; keep secure backups and plan a reviewed re-encryption/rotation procedure before changing the key. Anyone who can access both ciphertext and key can decrypt it. Losing or rotating the only key without migration renders prior data unrecoverable. The standalone host dependency files must eventually explicitly pin a reviewed `cryptography` release (Fernet) in deployment; do not enable delivery otherwise. `urllib3` is already an existing dependency for read-only clients. This app deliberately does not alter dependency files.

From trusted server-side code only, after setup:

```python
from shop_suppliers.clients import AixClient, AkundingClient
from shop_suppliers.services import sync_catalog

catalog = AixClient().list_products()  # response is normalized; no persistence
balance = AkundingClient().get_balance()  # Decimal plus explicit USDT
count = sync_catalog("aix")  # network GET then isolated snapshot transaction
```

Clients use fixed HTTPS hosts and path allowlists, do not follow redirects, never send credentials in the URL, limit response bytes and retries, use 3-second connection and 8-second read inactivity timeouts, never surface raw provider bodies or keys through errors, and do not perform automatic FX. **These timeouts are not a hard wall-clock deadline**: DNS resolution and a slow trickle of bytes may exceed them. Run the calls in an isolated worker with an externally enforced time/resource limit and ensure the worker is actually terminated on deadline; do not invoke them on a customer-facing request thread. No worker/task is provided here. Keep Django `DEBUG=False`; Django's sensitive-variable filters redact decorated internal stack frames only with `DEBUG=False`, and cannot redact locals of an undecorated caller. Disable or independently scrub traceback-local capture and request/response capture in APM, worker crash reporters, logs and other third-party tooling. Use only a verified outbound HTTPS path. `balance` and supplier catalog cost/stock are operator-only; this app exposes neither as an HTTP API.

## Inert fulfillment/delivery schema and required future work

A unique one-to-one `Fulfillment` row per `shop.OrderItem` has a persisted unique UUID request ID, but **this is a schema scaffold, not a safe fulfillment state machine**. An `EncryptedDelivery` row stores opaque Fernet bytes separately; there is no admin, serializer, list endpoint, write endpoint, import process or service to populate it. The optional helper only encrypts/decrypts; callers must enforce authorization. No code converts request input into delivery status. Access to the database, Django shell, encryption key, and future internal callers must remain trusted and tightly controlled.

Before enabling any purchases the parent must design and security-review at least:

1. A verified payment-ledger/transaction check, locked against refunds/cancellations, not merely a customer-provided status. Define the race boundary between cancellation and an irreversible external call.
2. Immutable order item provider/SKU/quantity, persisted UUID and immutable operator-approved AIX USDT `max_total` **before** the external request; prohibit changing retry parameters or generating a replacement ID. Explicit FX and pricing policy; no customer-controlled cap.
3. A per-order-item transactional lease/lock and strict state machine with database constraints, unknown-outcome recovery, worker crashes, parallel requests and request-payload consistency. AIX lookup and Akunding idempotency retention must be handled conservatively; no new purchases for timeouts or unknown outcomes.
4. An independently approved, auditable operator risk acceptance before any Akunding order due to absent price guard; consider provider-enforced limits or do not enable it. Define delayed/partial/failed delivery and refund handling; `paid` is **not** `delivered`.
5. Authenticated provider responses, strict count/content validation, encryption before storage, exactly-once persistence, secure reconciliation and an auditable post-confirmation state transition. No credentials in application, SQL, HTTP, APM or error logs. Return delivery only to the exact owner after confirmed customer payment.
6. Explicit opt-in defaults off, server-side-only triggers, safe Celery dispatch/lease expiry and retries, and PostgreSQL transactional concurrency/integration tests; fault-injection for crash, timeout and invalid responses. No periodic task or automatic buy exists today.

## Local isolated tests

Once the parent supplies the shop initial migration and dependencies, from the project root:

```shell
python -m django test shop_suppliers.tests --settings=shop_suppliers.test_settings
python -m django makemigrations shop_suppliers --check --dry-run --settings=shop_suppliers.test_settings
```

Tests use an in-memory SQLite DB and mocked HTTP; no actual supplier calls, credentials or wallet purchases. SQLite tests do **not** prove PostgreSQL row-locking, payment concurrency or transactional interaction. Catalog sync fails closed on SQLite in normal operation; an isolated unit test simulates support for row locks only to exercise the metadata transformation. Provider contract tests verify documentation-derived formats, not live API behavior.

