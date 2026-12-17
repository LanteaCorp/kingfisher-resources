# Kingfisher push relay

A Cloudflare Worker that delivers content-free push notifications for Kingfisher servers. A
Kingfisher server never talks to APNs or FCM itself: it POSTs a push request to this relay,
which holds the app's APNs key and Firebase service account and forwards the push to Apple or
Google. The relay keeps no device state and never sees notification content.

This is an independent implementation of the Silo push relay protocol, written from the wire
protocol that the AGPL server code and docs define. It contains no code from other relay
implementations. Kingfisher is a fork of Silo.

Served at `https://push.lanteacorp.com`, for APNs topic and bundle ID `com.lanteacorp.kingfisher`.

License: AGPL-3.0-or-later. Copyright (C) 2026 LanteaCorp, a Lantea LLC company.

## Protocol

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `POST /v1/deployments/register` | none, rate limited per IP | Mint a deployment and its capability |
| `POST /v1/deployments/renew` | Bearer capability | New capability, same deployment (accepted until the renew grace ends) |
| `POST /v1/deployments/rotate` | Bearer capability + `Idempotency-Key` | New capability generation; the old one stops working. A repeated key replays the same answer |
| `POST /v1/deployments/revoke` | Bearer capability | Disable the deployment |
| `POST /v1/admin/deployments/revoke` | Bearer `ADMIN_TOKEN`, body `{"deployment_id": "..."}` | Disable any deployment |
| `POST /v1/apple/send` | Bearer capability + `Idempotency-Key` | Send an APNs push |
| `POST /v1/fcm/send` | Bearer capability + `Idempotency-Key` | Send an FCM data message |
| `GET /healthz`, `GET /readyz` | none | Liveness; readiness. `/readyz` signs and verifies a throwaway capability with the configured key pair and answers `{status, apns, fcm}`, 503 `not_ready` when not ready. Missing setting names are logged, never returned |

Everything else is 404. Credential responses are `{request_id, deployment_id, api_key, key_prefix,
apns_topics, expires_at}`. Errors are `{"error": {"code", "message", "request_id", ...}}`.

A capability is a compact JWT signed ES256 by the relay: `iss`, `aud`, `sub` (deployment ID),
`scopes`, `gen` (generation, bumped by rotate), `iat`, `exp`, `jti`, header `kid`. Verification
keys are a JSON set, so signing keys can be rotated.

Send requests keep a 24-hour per-deployment idempotency ledger: the same key and body replays the
stored outcome, the same key with a different body is `422 idempotency_key_reuse`, and an earlier
attempt with an unknown outcome is `409 delivery_unknown`. Provider answers that mean the push
was not accepted (rate limit, auth, unavailable) are not final: the server may retry them under the
same key.

Error codes: `deployment_disabled` and `token_expired` (401), `invalid_token`, `token_superseded`,
`apns_rejected` and `fcm_rejected` (422 with `provider_reason`, `device_action`, `invalidated_at_ms`),
`idempotency_key_reuse` (422), `unexpected_field` and `invalid_field` (400), `topic_not_allowed` (403),
`upstream_rate_limited` (429 with `Retry-After`), `upstream_auth_error` (502), `upstream_unavailable` (503),
`upstream_timeout` (504), `ingress_rate_limited`, `deployment_rate_limited` and `device_rate_limited` (429 with `Retry-After`, answered before the idempotency ledger), `fcm_not_configured` (422).

FCM is optional. Without the FCM secrets `/v1/fcm/send` answers `422 fcm_not_configured`, which the
server treats as a final failure, and `/readyz` still reports ready with `"fcm": false`.

## Configuration

Variables (in `wrangler.jsonc`):

| Name | Default | Meaning |
| --- | --- | --- |
| `CAPABILITY_ISSUER` | `https://push.lanteacorp.com` | `iss` claim |
| `CAPABILITY_AUDIENCE` | `kingfisher-push-relay` | `aud` claim |
| `CAPABILITY_SIGNING_KEY_ID` | none | `kid` of the signing key; must exist in `CAPABILITY_VERIFY_KEYS_JSON` |
| `CAPABILITY_TTL_SECONDS` | `2592000` (30 days) | Capability lifetime |
| `CAPABILITY_RENEW_GRACE_SECONDS` | `604800` (7 days) | How long after expiry a capability can still be renewed |
| `APNS_TOPICS` | `com.lanteacorp.kingfisher` | Comma list of allowed APNs topics |
| `APNS_PRODUCTION_URL` | `https://api.push.apple.com` | |
| `APNS_SANDBOX_URL` | `https://api.sandbox.push.apple.com` | |
| `APNS_EXPIRATION_SECONDS` | `86400` | `apns-expiration` offset |
| `FCM_PROJECT_ID` | none | Firebase project ID |
| `FCM_SEND_URL` | derived from the project ID | |
| `FCM_TOKEN_URL` | `https://oauth2.googleapis.com/token` | |
| `FCM_TTL_SECONDS` | `86400` | Android message TTL |
| `IDEMPOTENCY_RETENTION_SECONDS` | `86400` | Ledger retention |

Secrets (`wrangler secret put`):

| Name | Content |
| --- | --- |
| `CAPABILITY_SIGNING_PRIVATE_KEY_PEM` | PKCS#8 PEM of the ES256 (P-256) capability key |
| `CAPABILITY_VERIFY_KEYS_JSON` | JSON object mapping `kid` to SPKI public key PEM |
| `APNS_TEAM_ID`, `APNS_KEY_ID` | Apple team and key IDs |
| `APNS_PRIVATE_KEY_PEM` | Contents of the `.p8` APNs auth key |
| `FCM_CLIENT_EMAIL`, `FCM_PRIVATE_KEY_PEM` | From the Firebase service account JSON (`client_email`, `private_key`) |
| `ADMIN_TOKEN` | Long random string for the admin revoke endpoint |

PEM secrets may contain literal `\n` sequences instead of newlines.

Rate-limit bindings (all optional in code, configured in `wrangler.jsonc`): `REGISTER_LIMITER`
(10 per minute per IP), `DEPLOYMENT_LIMITER` (600 per minute per deployment) and `DEVICE_LIMITER`
(30 per minute per device, keyed by a hash of the push token). Change the `namespace_id` values if
they clash with other limiters in your account.

Each send has one 11 second deadline shared by the provider token exchange and the provider call.
Any failure before the provider call is made settles as retryable `503 upstream_unavailable`. The
APNs provider JWT is re-minted after an `ExpiredProviderToken` or `InvalidProviderToken` answer at most
once per 20 minutes. Provider tokens are cached in isolate memory and the provider Durable Object is
consulted only on a miss. Self-revoke requires the current capability generation; a revoked
deployment answers `deployment_disabled` even for a capability expired past the renew grace.

## Capability key pair

```sh
openssl ecparam -name prime256v1 -genkey -noout -out cap-sec1.pem
openssl pkcs8 -topk8 -nocrypt -in cap-sec1.pem -out cap-private.pem
openssl ec -in cap-sec1.pem -pubout -out cap-public.pem
```

Set `CAPABILITY_SIGNING_KEY_ID` to a name such as `k1`, then store:

```sh
wrangler secret put CAPABILITY_SIGNING_PRIVATE_KEY_PEM < cap-private.pem
node -e 'const fs=require("fs");console.log(JSON.stringify({k1:fs.readFileSync("cap-public.pem","utf8")}))' | wrangler secret put CAPABILITY_VERIFY_KEYS_JSON
```

To rotate the signing key, generate a new pair under a new `kid`, add its public key to the verify
set next to the old one, switch `CAPABILITY_SIGNING_KEY_ID` and the private key, and drop the old
public key once the old capabilities have expired. Servers whose capability is rejected register a
fresh deployment on their own.

## Deploy (operator, later)

Nothing here has been deployed. When ready:

1. Create the APNs auth key (Apple Developer, Keys, Apple Push Notifications service) and, for
   Android, a Firebase project with a service account that may send FCM messages.
2. Review `wrangler.jsonc` (account selection is left to your wrangler login; no `account_id` is set).
   Set `FCM_PROJECT_ID` if using FCM. Change the rate-limit `namespace_id` values (1001-1003) if they are in use.
3. Generate the capability keys (above) and put every secret with `wrangler secret put`.
4. `npx wrangler deploy`. The `push.lanteacorp.com` custom domain requires the `lanteacorp.com` zone
   on the same Cloudflare account.
5. Check `https://push.lanteacorp.com/readyz`.
6. Point the Kingfisher server at this relay: its default relay origin is Silo's, so the server
   must be built or configured to use `https://push.lanteacorp.com`.

## Tests

```sh
node --test
```

No dependencies. The tests run the Worker and both Durable Objects against an in-memory storage
fake and a stubbed `fetch`.

## Push payloads

APNs `private_alert`: push type `alert`, priority 10, `aps` with a generic alert, `mutable-content: 1`
and `sound: default`, plus `silo_delivery_id`, `silo_mode`, `silo_server_id`, `silo_profile_id`.
The app's notification extension replaces the generic text by fetching it from the server.
APNs `background_wake`: push type `background`, priority 5, `aps: {content-available: 1}` and the same keys.
FCM: data-only message with `silo_delivery_id`, `silo_mode`, `silo_server_id`, `silo_profile_id`;
`HIGH` priority for `private_alert`, `NORMAL` for `background_wake`; `collapse_key` from `collapse_id`.
