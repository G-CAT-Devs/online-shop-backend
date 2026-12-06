# Shop payment app — integration and safety guide

**Not production-ready.** This is isolated from the existing billing implementation. It must not be enabled without provider sandbox testing, security review, production database race tests and an operational reconciliation process. Both providers and NOWPayments automatic settlement are **off by default**; missing, malformed, or obvious placeholder configuration refuses the gateway without making a request. Tests never contact a provider. Nothing in this app reads environment variables directly; the host must map environment/secret-manager values into Django settings with proper boolean parsing.

## Adding a payment gateway

A provider is registered in [`registry.py`](registry.py); nothing in `services.py`
branches on a provider name.

1. **Configuration** — add `SHOP_PAYMENTS_<NAME>_*` settings and a validation
   function in `configuration.py` that raises `GatewayNotConfigured` for anything
   missing, malformed or placeholder-like. Fail closed; never guess.
2. **HTTP client** — add the provider calls to `gateways.py`. Fixed HTTPS hosts,
   `verify=True`, no redirects, short timeouts, and raise `GatewayUncertain` for
   any ambiguous outcome. Never log a credential or a raw provider body.
3. **Register** — add one `GatewaySpec` entry to `GATEWAYS` in `registry.py`
   with `currencies`, `config`, `create` and `describe`.
4. **Callback** — provider webhooks are genuinely provider-specific: add a view
   and URL, and verify the signature before touching any state.
5. **Tests** — a new `tests/test_<name>.py` covering: success, rejection,
   replay, amount/payer mismatch, malformed response, timeout, and disabled
   configuration. `tests/test_registry.py` fails if a `Payment.Provider` choice
   has no registry entry.

What the registry guarantees for free: order-first locking, the `payment_pending`
reservation before any HTTP call, the `reconcile` state for uncertain outcomes,
idempotent success, and the audit trail. A gateway must not reimplement any of it.

Cross-currency charging (paying an IRT-priced order in USDT or Telegram Stars) is
**not** a gateway concern. `provider_for_currency` deliberately refuses rather
than guesses; equivalence belongs to the quote layer.

## Host integration

1. Install `shop.apps.ShopConfig` and `shop_payments.apps.ShopPaymentsConfig`, mount `path('api/v1/shop/payments/', include('shop_payments.urls'))`, and apply migrations. `shop_payments.0001_initial` depends on `shop.0001_initial`. Dependencies: existing Django, Django REST Framework and `requests` (no new package installation by this app).
2. Use PostgreSQL or another backend with real row locks. SQLite is sufficient for basic tests only; it does not provide equivalent `select_for_update` semantics. A PostgreSQL concurrency test is included but **must be run and reviewed** against your backend. All writes by other apps must coordinate on the order row and perform guarded state updates.
3. The expected `shop.models.Order`: UUID PK; `user` FK; `status` values `pending`, `payment_pending`, `paid`, `fulfilled`, `cancelled`; `total_amount` Decimal; `currency` exactly `IRT` or `USD`. IRT is integer **toman**; USD has at most two fractional digits. Payment refuses nonpositive orders. Once reserved, total, currency, user, and state must not be changed by external code except under the same row lock; cancellation, stock release and fulfillment must honor `payment_pending`. The shop's cancellation must use a guarded `WHERE status='pending'` update and must not cancel `payment_pending`.
4. Provide operational access controls, restricted DB backups/audits, HTTPS ingress, trusted CA bundle, rate limiting, alerting, monitoring and a proxy body-size limit (at most 64 KiB for the IPN route). Do not log request/response bodies, authorization headers, secrets, or ZarinPal callback query strings at the reverse proxy/APM/error reporter; the application audit records only fixed event labels, not provider payloads. Application responses are no-cache. Callback addresses below must be exact public endpoints; never put secrets in their URLs.
5. Keep credentials, tenant/account, `*_SANDBOX` mode and currency settings consistent for the entire lifetime of in-flight payments. This prototype does not snapshot merchant account or sandbox/live mode. Changing those while payments are outstanding can make verification query the wrong account/environment; drain/reconcile before any change.

## Django settings the host must configure

All switches require actual booleans `True`, not strings. Settings below default to unset/False. The existing billing `SANDBOX`, `CALLBACK_URL` and gateway settings are deliberately ignored.

| Setting | Meaning |
| --- | --- |
| `SHOP_PAYMENTS_ZARINPAL_ENABLED` | Explicit opt-in; False by default. |
| `SHOP_PAYMENTS_ZARINPAL_MERCHANT_ID` | Real ZarinPal merchant UUID (36 characters). |
| `SHOP_PAYMENTS_ZARINPAL_CALLBACK_URL` | Exact public HTTPS URL for `zarinpal/callback/`. |
| `SHOP_PAYMENTS_ZARINPAL_SANDBOX` | Optional bool; True selects the official sandbox, otherwise live. |
| `SHOP_PAYMENTS_NOWPAYMENTS_ENABLED` | Explicit opt-in; False by default. |
| `SHOP_PAYMENTS_NOWPAYMENTS_API_KEY` | Real API key, minimum 16 characters, not a placeholder. |
| `SHOP_PAYMENTS_NOWPAYMENTS_IPN_SECRET` | Separate strong IPN secret, minimum 32 characters, not the API key. Length is not a substitute for entropy. |
| `SHOP_PAYMENTS_NOWPAYMENTS_IPN_URL` | Exact public HTTPS URL for `nowpayments/ipn/`. |
| `SHOP_PAYMENTS_NOWPAYMENTS_PAY_CURRENCY` | Lowercase provider-supported crypto code, e.g. `btc`; chosen by merchant, not frontend. |
| `SHOP_PAYMENTS_NOWPAYMENTS_SANDBOX` | Optional bool; True selects the sandbox, otherwise live. |
| `SHOP_PAYMENTS_NOWPAYMENTS_AUTO_SETTLE_APPROVED` | Separate explicit opt-in, default False. **Keep False** until provider confirms the `actually_paid_at_fiat` unit/semantics and your exact-rate/fee policy, and real provider-signed fixtures and sandbox flow have been validated. False permits creation but never automatically marks an order paid. |

URLs must be HTTPS, port 443/default, no userinfo, query, fragment, IP literal, localhost or reserved example/test domains. Credential checks cannot recognize all fake credentials; never enable with placeholders. Callback DNS and public reachability are an operator responsibility. Do not select sandbox/live based on client input. The gateway HTTP hosts are hardcoded, HTTPS only; certificate verification is enabled, redirects disabled, and connect/read timeouts are `(3.05, 8)` seconds. No client-supplied URL is fetched.

## Routes when mounted at `/api/v1/shop/payments/`

- `POST initiate/` — authenticated. JSON body contains **only** `{"order_id": "<uuid>"}`. The owner and immutable amount/currency are read from the database, never from the caller. IRT chooses ZarinPal, USD chooses NOWPayments. Success returns 201, repeated pending/paid initiation 200 with the same local payment and provider instructions; in-flight/reconciliation returns 409. NOWPayments response has `pay_address`, `pay_extra_id`, `pay_amount`, `pay_currency`; ZarinPal has a provider `payment_url`. No separate hosted checkout is created. Responses are not payment proof.
- `GET zarinpal/callback/?Authority=…&Status=OK` — public browser callback; `OK` starts a server-to-server verification against the **stored** authority/amount. `NOK`, unknown IDs, tampered status or mere arrival never cause payment. Duplicate success returns paid without overwriting the verified reference. Failed/uncertain verification keeps the reservation.
- `POST nowpayments/ipn/` — public JSON webhook; requires `x-nowpayments-sig` HMAC-SHA512 of canonical recursively key-sorted JSON using the separately configured IPN secret. Rejects malformed/duplicate keys, non-finite numbers, invalid signatures and payloads over 64 KiB. Only a matching signed finished event **and** a fresh merchant API GET for the stored payment can proceed. Both messages must match stored payment ID, order UUID, USD price/currency, expected crypto currency and quote, and require `actually_paid == pay_amount` and `actually_paid_at_fiat == order amount`. The last field's exact fiat valuation and fee semantics are **not established** by the available docs: this is a conservative assumption, not a guaranteed provider contract. Other statuses and partial/over payments do not mark paid. Replay does not change the stored reference.

Responses use DRF and may be wrapped by the host's default renderer. Keep webhook access public at the ingress and restrict/monitor traffic; do not rely on IP allowlisting as the sole authentication mechanism. Official IPN guidance asks for a response within 3000 ms, while independent provider GET may exceed that time: provider retries and deployment timeout strategy need validation/possibly an asynchronous design before real use. HMAC compatibility with provider fixtures is still unverified, particularly number formatting, Unicode, deeply nested fields and integer IDs beyond JavaScript's safe integer range; those cases fail closed or can yield false negatives.

## Data, race protection and reconciliation

`Payment` stores one immutable-intent attempt per order (one-to-one), expected amount/currency, provider identifier, provider-only reference, payment instructions, and statuses `creating`, `pending`, `verifying`, `reconcile`, `paid`. `PaymentAudit` records fixed non-sensitive event codes and timestamp, optionally without a payment for invalid signatures. Neither model logs raw payloads or card data. Provider+external ID is unique. The app preserves a reference only from a merchant API response; signed client/webhook data never supplies or overwrites it.

Initiation commits a conditional `pending → payment_pending` and `creating` record under the order lock **before** an HTTP call, and only the creator sends it. Callback verification and provider GET happen outside locks. The final state is updated in one transaction using order-first row locks and a conditional update (`payment_pending` plus matching currency/amount); repeated success is idempotent and stale/forged requests cannot overwrite the reference. An HTTP error, malformed provider response, crash during provider call, callback arriving before the external ID is stored, verification mismatch, partial payment, or configuration/DB conflict can leave `creating`, `verifying` or `reconcile` while the order remains `payment_pending`. The provider may already have created a payable invoice or received money even if the request times out. **Never automatically revert to pending, cancel, restore stock, or send a second create request** on timeout/failure/expiry/NOK/partial payment. Even a provider error response is treated conservatively. A repeated request is blocked rather than risking a second charge. An early NOWPayments IPN gets 503 for retry; configure retries and reconcile if none arrive.

Runbook (human operator; no automatic release or mutation API supplied):

1. Alert on nonterminal records and retain `Payment.id`, order UUID, provider ID if known, timestamps and non-secret audit codes. Protect access to these and provider dashboard records.
2. Query the correct provider dashboard/support and merchant API independently. For a `creating` attempt without ID, search the provider by stored order UUID/merchant and timestamp. Confirm whether a charge/invoice exists, its identifiers, currency, exact price, actual settlement, and any partial/wrong-asset or late deposit. ZarinPal inquiry is not a replacement for successful verify. For NOW, configure its dashboard to classify underpayments as `partially_paid`; `finished` can otherwise include underpayments. Reconcile float-rate/fee differences with provider rather than guessing.
3. If funds may exist or verification is inconclusive, keep the order and stock reserved; resolve/refund with the provider and customer, record a ticket and audit reason. Never mark paid based only on callback, local timeout, an operator's unverified data or proof supplied by the frontend.
4. Only after independently proving provider finality and no outstanding payment risk, have authorized staff plan a database transaction with order-first locks and guarded updates, with dual control and traceable evidence. If safe to reopen, this app's permanent one-to-one attempt deliberately prevents a second payment: design/review an explicit lifecycle/migration before permitting retries. If settled, manually reconcile with the rest of the shop/fulfillment/inventory flow. The app does not expose a manual-resolution command: this is an operational limitation, not permission to bypass checks.

A crash after ZarinPal verifies but before the local commit can be recovered via a later server verify returning code 101 and its original `ref_id`; a crash leaving `verifying` has no automatic unlock and requires manual intervention. `creating` similarly has no automatic expiry. Failed callbacks are deliberately not a stock-release signal. Gateway configuration changes while processing, refunds, customer notifications, event retention, automatic reversal and dispute handling are outside this app.

## Provider contract evidence and unresolved issues

- ZarinPal [integration guide](https://www.zarinpal.com/docs/paymentGateway/connectToGateway.html): request, browser callback, verify, code 100/101; [currency guide](https://www.zarinpal.com/docs/paymentGateway/moreFeatures/currency.html) says IRT is toman and IRR rial. Since its verify guide describes rial but request supports either unit, the app sends **IRR end-to-end** (`IRT × 10`) to avoid ambiguous IRT verify conversion. Confirm exact sandbox/live behavior and `ref_id` availability for code 101 with ZarinPal before use. [Sandbox](https://www.zarinpal.com/docs/paymentGateway/sandBox.html).
- NOWPayments [payment endpoint reference](https://nowpayments.zendesk.com/api/v2/help_center/en-us/articles/21345824322717.json), [official IPN guide](https://nowpayments.zendesk.com/api/v2/help_center/en-us/articles/21395546303389.json) and [official SDK HMAC implementation](https://raw.githubusercontent.com/NowPaymentsIO/nowpayments-sdk-nodejs/master/src/ipn.js). A direct crypto payment differs from a hosted invoice. Their IPN example includes `actually_paid_at_fiat`, but a normative statement that it is the USD amount actually settled, inclusive of all applicable fees/rate effects, was not found. In the [status guide](https://nowpayments.zendesk.com/hc/en-us/articles/18395434917149-Payment-statuses), `finished` may include an underpayment depending on dashboard configuration. Their [technical FAQ](https://nowpayments.zendesk.com/hc/en-us/articles/30593473977373-Technical-FAQ) discusses exchange-rate effects even for apparently exact crypto deposits. Obtain written provider confirmation for the chosen policy; otherwise keep automatic settlement disabled.
- Providers can change schemas, minimums, fees, network IDs, or callback serialization. No live transaction, provider-signed fixture, load test, penetration test, or cross-process PostgreSQL execution was performed as part of this app.

## Tests

With the host's dependencies and installed apps: `python -m django test shop_payments.tests --settings=config.settings`. Set the host's test database configuration appropriately. For isolated local SQLite checks: `python -m django test shop_payments.tests --settings=shop_payments.test_settings`. Tests mock all gateway requests. They cover owner checks, status/price tampering, duplicate initiation, disabled/placeholder settings, timeouts, forged and signed IPN/replay, wrong IDs/status/currency/price/crypto/fiat, independent GET, ZarinPal verification and replay, and HTTP TLS/timeout configuration. The included PostgreSQL-only concurrency test skips on SQLite; run against a disposable PostgreSQL test DB with the host's settings. SQLite success is **not** evidence of race safety.
