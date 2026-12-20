# GCAT Shop Backend API

This is the API reference for the frontend team and the Telegram bot team.
It describes what exists in this repository today. Anything not listed here is
not implemented yet (see [Not implemented yet](#not-implemented-yet)).

Base URL in development: `http://127.0.0.1:8000`
Base URL in production: `https://api.shop.gcat.ir` (the deployment decides this;
ask the infra owner for the exact hostname).

Interactive docs are available in `DEBUG=True`:
`/` (Swagger UI) and `/redoc/`.

## 1. Conventions

### 1.1 Response envelope

Every JSON API response from `config/renderers.py` is wrapped:

```json
{
  "status": true,
  "message": "The operation was successful",
  "data": { }
}
```

On an error (`status` is `false`), `data` is empty and `errors` carries the
details:

```json
{
  "status": false,
  "message": "Field username: This field is required.",
  "data": [],
  "errors": {"username": ["This field is required."]}
}
```

Exceptions: payment callbacks/notifications and Django admin return plain
responses; do not parse them with this envelope.

### 1.2 Authentication

We use JWT (SimpleJWT). Send the access token on every protected request:

```
Authorization: Bearer <access_token>
```

Access tokens expire after `JWT_ACCESS_LIFETIME_MINUTES` (default 60), refresh
tokens after `JWT_REFRESH_LIFETIME_DAYS` (default 7). Refresh tokens rotate and
the old one is blacklisted.

HTTP status codes: `401` missing/invalid token, `403` authenticated but not
allowed (e.g. not staff), `404` not found or not yours, `409` state conflict,
`429` throttled (`Retry-After` header).

### 1.3 Pagination

List endpoints use `config/pagination.py`:

```json
{
  "result_count": 10,
  "total_pages": 3,
  "next_page": "http://...?page=2",
  "previous_page": null,
  "has_next": true,
  "has_previous": false,
  "total_results": 25,
  "current_page": 1,
  "results": []
}
```

Query parameters: `page`, `page_size` (max 100).

### 1.4 Rate limits

| Scope | Default |
|---|---|
| Anonymous | 200/hour |
| Authenticated | 1000/hour |
| Login | 5/minute |
| Register | 5/hour |

## 2. Authentication

### POST `/api/v1/auth/register/`

Body: `username`, `email`, `password`, `password_confirm`, optional
`first_name`, `last_name`, `profile_image` (multipart).
Returns `201` with the created user data.

```json
{
  "username": "ali",
  "email": "ali@example.com",
  "password": "a-strong-password",
  "password_confirm": "a-strong-password"
}
```

### POST `/api/v1/auth/login/`

Body: `username`, `password`.

```json
{
  "access": "<jwt>",
  "refresh": "<jwt>",
  "user": {"id": 1, "username": "ali", "email": "ali@example.com", "is_staff": false}
}
```

### POST `/api/v1/auth/login/refresh/`

Body: `{"refresh": "<refresh token>"}`. Returns a new `access` (and a rotated
`refresh`).

### POST `/api/v1/auth/logout/`

Authenticated. Body: `{"refresh": "<refresh token>"}`. Blacklists it; `204`.
Pass only **your own** refresh token.

### Telegram identity (bot + Login Widget)

Passwordless sign-in keyed by `telegram_id` (`accounts.UserProfile`, unique).
All successful responses use the standard envelope; the tokens live in `data`.

**`POST /api/v1/auth/telegram/bot-login/`** — server-to-server, used by the
Telegram bot when a user taps `/start`. The bot sends its shared key in the
`X-Telegram-Bot-Key` header (env `SHOP_TELEGRAM_BOT_LOGIN_KEY`; fails closed
when unset) and `{"telegram_id": <int>}` in the body. The first login
provisions a shop account with an *unusable* password; later logins reuse it.
Returns `200` with `data: {"access", "refresh"}`. Wrong/missing key or an
inactive account → `401`; malformed `telegram_id` → `400`.

**`POST /api/v1/auth/telegram/widget-callback/`** — Telegram Login Widget for
the future web frontend. **Link-existing-only**: the widget never creates
accounts and never links an identity to a presented session (staff included);
the bot is the only provisioning path. The payload is verified server-side
against Telegram's HMAC-SHA256 scheme with `SHOP_TELEGRAM_BOT_TOKEN`
(unknown keys, non-scalar values, CR/LF, non-integer `id`/`auth_date`, or a
non-64-hex `hash` are rejected before the HMAC check; Telegram sends lowercase
hex, uppercase hex of a valid signature is accepted as equivalent). Freshness
is enforced separately from clock tolerance: `auth_date` must be within
`SHOP_TELEGRAM_WIDGET_MAX_AGE_SECONDS` (default 300s) in the past and
`SHOP_TELEGRAM_WIDGET_CLOCK_SKEW_SECONDS` (default 60s) in the future. A
signed payload is replayable within that window by design — keep the window
short, serve callback traffic over HTTPS only, and never log the payload.
A valid signature for an already-provisioned, active identity returns `200`
with `data: {"access", "refresh"}`; an unprovisioned identity gets a generic
`401` telling the user to start the bot first. All payload failures collapse
to the same generic `401`. Token responses carry `Cache-Control: no-store`.
Rate limits are separate per scope: `auth_telegram_widget`
(`REST_THROTTLE_TELEGRAM_WIDGET_RATE`, default 20/min/IP) for the browser
widget and `auth_telegram_bot` (`REST_THROTTLE_TELEGRAM_BOT_RATE`, default
600/min/IP) for the bot server-to-server endpoint — size the bot scope for
your deployment's `/start` bursts.

### Central GCAT login (`auth.gcat.ir`)

Optional OIDC login. It is **not production-ready**: the IdP must first register
this client and actually enforce PKCE. See `central_auth/README.md`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/auth/central/start/` | Start sign-in (browser navigation) |
| GET | `/api/v1/auth/central/csrf/` | Get a CSRF token for POSTs |
| POST | `/api/v1/auth/central/link/start/` | Link to an existing account (Bearer + CSRF) |
| GET | `/api/v1/auth/central/callback/` | IdP callback (browser) |
| POST | `/api/v1/auth/central/complete/` | Redeem the login for JWTs (CSRF) |

## 3. Profile

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/accounts/profile/` | Read your profile |
| PATCH | `/api/v1/accounts/profile/` | Update your profile |

Updatable: `username`, `email`, `first_name`, `last_name`, `profile_image`,
`password` + `password_confirm` (changing the password also requires
`current_password`).

## 4. Shop catalog (public)

No token required for the catalog; products from inactive categories or
inactive products are hidden.

### GET `/api/v1/shop/products/`

Query parameters: `category__slug`, `currency` (`IRT` or `USD`), `kind`
(`subscription` or `license`), `search`, `ordering` (`name`, `price`,
`created_at`), `page`, `page_size`.

```json
{
  "id": "uuid",
  "category": "uuid",
  "name": "Runway Pro 12m",
  "slug": "aix-runway-pro-12m",
  "description": "Full supplier description...",
  "description_fa": "توضیح فارسی محصول (empty until translated)",
  "kind": "subscription",
  "price": "56.25",
  "currency": "USD",
  "stock_quantity": 3
}
```

`stock_quantity` is what can still be sold. `0` means you cannot order it.

### GET `/api/v1/shop/products/{uuid}/`

One product (same fields).

### GET `/api/v1/shop/categories/`

List categories (`id`, `name`, `slug`, `description`), filter with `search`.

### GET `/api/v1/shop/fx/`

Public USD/IRT rate for display conversion: `usd_irt_toman`,
`display_markup_percent` (staff-editable in Django admin as the
`display_markup_percent` ShopSetting, default `20`), `currency`, `source`.
`description_fa` is filled by `python manage.py enrich_catalog --translate`.

## 5. Orders (authenticated)

### POST `/api/v1/shop/orders/`

Header **required**: `Idempotency-Key` (1-128 visible ASCII characters, unique
per intended purchase). If a request times out, resend with the **same** key:
you get the same order back (`200`) instead of a duplicate (`201`).

```json
{"items": [{"product": "<uuid>", "quantity": 1}]}
```

The server sets prices from the catalog; never send price, total or status.
All items in one order must share a currency. Stock is reserved atomically, so
two buyers cannot oversell the last unit. `409` means the key was reused with a
different payload; `400` means invalid items, hidden/out-of-stock product.

### GET `/api/v1/shop/orders/`

Your orders only: `id`, `status`, `total_amount`, `currency`, `items`,
`created_at`, `updated_at`.

Order statuses:

| Status | Meaning |
|---|---|
| `pending` | Created, stock reserved, not paid |
| `payment_pending` | Payment started at the gateway |
| `paid` | Payment verified |
| `fulfilled` | Delivered |
| `cancelled` | Cancelled, stock returned |

### GET `/api/v1/shop/orders/{uuid}/`

One of your orders with its items (`product_name`, `quantity`, `unit_price`,
`total_price`).

### POST `/api/v1/shop/orders/{uuid}/cancel/`

Only `pending` orders. Restores stock; `409` if payment already started.

## 6. Payments (authenticated to start)

### POST `/api/v1/shop/payments/initiate/`

```json
{"order_id": "<order uuid>"}
```

Chooses the gateway by currency: IRT -> ZarinPal, USD -> NOWPayments.
Response `payment_id`, `order_id`, `provider`, `status`, `amount`, `currency`
and either `payment_url` (ZarinPal) or `pay_address`, `pay_amount`,
`pay_currency`, `pay_extra_id` (NOWPayments). `503` when the gateway is not
configured or the outcome is uncertain (requires reconciliation); `409` when
the order is not payable.

### GET `/api/v1/shop/payments/zarinpal/callback/`

Called by ZarinPal (`Authority`, `Status`). Never call it yourself.

### POST `/api/v1/shop/payments/nowpayments/ipn/`

NOWPayments IPN webhook; requires a valid `x-nowpayments-sig` HMAC. Never call
it yourself.

> Gateways are disabled until `SHOP_PAYMENTS_*_ENABLED=True` and real
> credentials are set. Payments that need manual reconciliation stay in
> `reconcile` and appear in the staff overview below.

## 7. Wallet (authenticated)

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/wallet/` | Your wallet (`balance`, `currency`) |
| GET | `/api/v1/wallet/transactions/` | Your ledger, paginated |
| GET | `/api/v1/wallet/staff/` | **Staff**: all wallets |
| POST | `/api/v1/wallet/staff/{uuid}/adjust/` | **Staff**: change a balance |

Staff adjustment body: `{"amount": "25.00", "kind": "deposit", "note": "top-up"}`.
`kind`: `deposit`, `withdrawal`, `adjustment`, `purchase`, `refund`. Negative
amounts withdraw and can never make a balance negative (`400`).

Wallet payment at checkout is **not** wired yet (see below).

## 8. Dashboard (authenticated user)

| Method | Path | Description |
|---|---|---|
| GET/POST | `/api/v1/dashboard/tickets/` | Your tickets (create with title, ticket_type, text; multipart for attachments) |
| GET/PATCH/DELETE | `/api/v1/dashboard/tickets/{uuid}/` | Your ticket |
| GET/POST | `/api/v1/dashboard/tickets/{uuid}/messages/` | Messages on a ticket |
| GET/PATCH/DELETE | `/api/v1/dashboard/tickets/messages/{uuid}/` | One message |
| GET | `/api/v1/dashboard/tickets/attachments/{uuid}/` | Download an attachment (Bearer token required) |
| GET | `/api/v1/dashboard/notifications/` | Your notifications |
| GET/POST | `/api/v1/dashboard/feedbacks/` | Your feedback |

## 9. Staff / panel (staff only)

| Method | Path | Description |
|---|---|---|
| CRUD | `/api/v1/panel/tickets/` | All tickets |
| GET/POST | `/api/v1/panel/tickets/{uuid}/messages/` | Staff replies |
| GET | `/api/v1/panel/tickets/attachments/{uuid}/` | Attachment download (session or Bearer) |
| CRUD | `/api/v1/panel/notifications/` | Manage notifications |
| CRUD | `/api/v1/panel/users/` | Manage users (search, filter, `stat_field` grouping) |
| CRUD | `/api/v1/panel/feedbacks/` | All feedback |
| CRUD | `/api/v1/panel/discounts/` | Discount codes |

Every panel list supports filters/search/ordering as declared by its filterset.

## 10. Admin shop reports (staff only)

### GET `/api/v1/shop/admin/stats/`

```json
{
  "sales": {"paid_orders": 12, "revenue_usd": "340.00", "revenue_irt": "1250000"},
  "orders_by_status": {"pending": 3, "paid": 12, "cancelled": 1},
  "top_selling_products": [{"product_name": "Gemini Plus", "provider": "akunding", "units": 5, "revenue": "4.50"}],
  "catalog": {"products": 67, "active": 20, "in_stock": 14, "low_stock": 2},
  "payments_requiring_reconciliation": 0
}
```

Only `paid`/`fulfilled` orders count as sales.

### GET `/api/v1/shop/admin/stats/daily/?days=30`

Daily paid revenue per currency: `date`, `currency`, `orders`, `revenue`.

### GET `/api/v1/shop/admin/stock/?available=true`

Active products with `stock_quantity`, `committed_quantity`, `available` and
the last stock adjustment. `500` rows maximum.

Admin UI: `/admin/` has products (with a stock adjustment form), orders,
inventory movements, wallets and the supplier snapshot tables.

## 11. Telegram bot integration notes

1. Authenticate as the customer: log in with their credentials, or use the
   central GCAT login once the IdP is ready. Do not store another user's token.
2. Customers: `GET products`, `POST orders` with a fresh `Idempotency-Key`,
   `POST payments/initiate`, send the payment link to the user.
3. Confirm payment by polling `GET orders/{id}` (status becomes `paid` after
   the gateway callback). Never trust a client-provided "paid".
4. Admin commands: check `user.is_staff` from `/auth/login/`; staff endpoints
   return `403` otherwise.
5. Delivery: once an order item is delivered, the owner reads its codes at
   `GET /api/v1/shop/suppliers/items/{order_item_id}/delivery/`. See section 15.

### Choosing a payment method

`GET /api/v1/shop/payments/methods/?order_id={uuid}` returns every way that
order can be paid with the equivalent amount in each method's own currency, so
the bot can show them side by side:

```json
{
  "order_id": "...", "total_amount": "10.00", "currency": "USD",
  "methods": [
    {"method": "packpay", "label": "پرداخت ریالی", "enabled": true,
     "charge_amount": "3000000", "charge_currency": "IRT"},
    {"method": "nowpayments", "enabled": true,
     "charge_amount": "10.00", "charge_currency": "USD"},
    {"method": "telegram_stars", "enabled": true,
     "charge_amount": "750", "charge_currency": "XTR"},
    {"method": "zarinpal", "enabled": false, "reason": "not_configured"}
  ]
}
```

Pass the chosen one to initiate:

```json
{"order_id": "<order uuid>", "method": "packpay"}
```

Omitting `method` keeps the old behaviour (gateway chosen from the currency).
An unavailable method answers `409`; it is never swapped for another one.

### Telegram Stars

Stars cannot be created server-side: the **bot** owns the invoice. The flow is

1. `POST payments/initiate/ {"order_id": ..., "method": "telegram_stars"}` —
   the order is reserved and the star amount frozen. The response carries
   `invoice_required: true`, `charge_amount` (whole stars) and `charge_currency`
   `"XTR"`. No gateway is contacted.
2. The bot calls `createInvoiceLink` with `currency="XTR"`, `provider_token=""`,
   **exactly one** `LabeledPrice` whose amount is `charge_amount`, and
   `payload` = `payment_id`.
3. Answer `pre_checkout_query` immediately (Telegram allows 10 seconds).
4. On `successful_payment`, tell the backend:

```http
POST /api/v1/shop/payments/telegram/stars/confirm/
X-Bot-Token: <SHOP_BOT_SERVICE_TOKEN>

{"payment_id": "...", "charge_id": "<telegram_payment_charge_id>",
 "total_amount": "750", "currency": "XTR"}
```

This endpoint takes the **bot service token**, never a customer JWT. The amount
and currency must match the frozen quote; anything else is reconciled, never
paid. It is idempotent on `charge_id`.

## 12. Frontend integration notes

- Catalog pages need no token; checkout, orders and wallet do.
- Store JWTs in memory or HttpOnly cookies, never in a URL.
- Use `Idempotency-Key` per checkout attempt; keep it while retrying.
- Treat `payment_pending` as unknown until the order becomes `paid`.
- CSRF: with `CSRF_COOKIE_HTTPONLY=True`, get the token from
  `/api/v1/auth/central/csrf/` (JSON body) for cookie-based POSTs.

## 13. Not implemented yet

- Paying for an order from the wallet balance (wallet is read/managed by staff only).
- Automatic purchase from AIX/Akunding after payment. Delivery is **manual**:
  staff record it with `manage.py deliver_order_item` (see section 15).
- Discount code application at checkout.
- Email/phone verification, password reset.
- Central GCAT login in production (IdP gaps).

## 15. Delivery to the buyer

Delivery is recorded by staff and read by the buyer. Nothing is auto-purchased
from a supplier yet.

### Staff: record a delivery

```bash
python manage.py deliver_order_item --item <order_item_uuid> \
  --code "user: someone@example.com" --code "pass: ..."
```

The command refuses an item whose order the **payment ledger** does not confirm
as paid (`order.status` alone is not proof). Codes are encrypted before storage
and are never written to a log.

### Buyer: read it

`GET /api/v1/shop/suppliers/items/{order_item_id}/delivery/` (authenticated,
owner only)

```json
{"order_item": "...", "codes": ["user: ...", "pass: ..."], "delivered": true}
```

- `404` for a stranger, a staff account, an unpaid order and a nonexistent item —
  all the same answer on purpose.
- `503` only when the stored ciphertext cannot be read; contact support.
- When every item of an order is delivered, the order becomes `fulfilled`.

`GET /api/v1/shop/orders/{uuid}/` lists the `items[]` with their `id`; that id is
what the delivery endpoint takes.

## 14. Error examples

```json
{"status": false, "message": "Authentication credentials were not provided.", "data": [], "errors": {"detail": "Authentication credentials were not provided."}}
```

Common `detail` values: `Authentication credentials were not provided.`,
`You do not have permission to perform this action.`, `Not found.`,
`Idempotency-Key was already used for a different order request.`,
`Insufficient stock or product unavailable.`
