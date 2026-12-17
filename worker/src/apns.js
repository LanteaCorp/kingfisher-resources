import { RelayError } from './http.js';

const RETIRE_REASONS = new Set(['BadDeviceToken', 'Unregistered', 'DeviceTokenNotForTopic', 'ExpiredToken', 'InvalidToken']);
const AUTH_REASONS = new Set([
  'ExpiredProviderToken',
  'InvalidProviderToken',
  'MissingProviderToken',
  'BadCertificate',
  'BadCertificateEnvironment',
  'Forbidden',
]);
const UNAVAILABLE_REASONS = new Set(['ServiceUnavailable', 'Shutdown', 'InternalServerError']);

export function buildApnsRequest(cfg, req, jwt, now = Date.now()) {
  const wake = req.mode === 'background_wake';
  const aps = wake
    ? { 'content-available': 1 }
    : { alert: { title: 'Kingfisher', body: 'New notification' }, 'mutable-content': 1, sound: 'default' };
  const payload = { aps, silo_delivery_id: req.delivery_id, silo_mode: req.mode };
  if (req.server_id) payload.silo_server_id = req.server_id;
  if (req.profile_id) payload.silo_profile_id = req.profile_id;
  const headers = {
    authorization: `bearer ${jwt}`,
    'content-type': 'application/json',
    'apns-topic': req.topic,
    'apns-push-type': wake ? 'background' : 'alert',
    'apns-priority': wake ? '5' : '10',
    'apns-expiration': String(Math.floor(now / 1000) + cfg.apnsExpiration),
    'apns-id': crypto.randomUUID(),
  };
  if (req.collapse_id) headers['apns-collapse-id'] = req.collapse_id;
  return {
    url: `${cfg.apnsUrls[req.environment]}/3/device/${req.token}`,
    init: { method: 'POST', headers, body: JSON.stringify(payload) },
  };
}

function rejected(reason, extra = {}) {
  return {
    ok: false,
    settle: 'done',
    error: new RelayError(422, 'apns_rejected', `APNs rejected the notification: ${reason}`, {
      extra: {
        provider_reason: reason,
        device_action: RETIRE_REASONS.has(reason) ? 'retire' : 'keep',
        ...extra,
      },
    }),
  };
}

export function mapApnsResponse(status, headers, bodyText, apnsId) {
  if (status === 200) {
    return { ok: true, settle: 'done', body: { apns_id: headers.get('apns-id') || apnsId, status: 'sent' } };
  }
  let parsed = {};
  try {
    parsed = JSON.parse(bodyText);
  } catch {
    parsed = {};
  }
  const reason = typeof parsed.reason === 'string' && parsed.reason ? parsed.reason : `HTTP${status}`;
  if (AUTH_REASONS.has(reason) || status === 401) {
    return {
      ok: false,
      settle: 'retry',
      invalidate: true,
      error: new RelayError(502, 'upstream_auth_error', `APNs rejected the relay credentials: ${reason}`),
    };
  }
  if (status === 429 || reason === 'TooManyRequests') {
    return {
      ok: false,
      settle: 'retry',
      error: new RelayError(429, 'upstream_rate_limited', 'APNs rate limited the request', {
        headers: { 'retry-after': '60' },
      }),
    };
  }
  if (status >= 500 || UNAVAILABLE_REASONS.has(reason)) {
    return {
      ok: false,
      settle: 'retry',
      error: new RelayError(503, 'upstream_unavailable', `APNs is unavailable: ${reason}`),
    };
  }
  const extra = {};
  if (status === 410 && Number.isFinite(parsed.timestamp)) extra.invalidated_at_ms = parsed.timestamp;
  return rejected(reason, extra);
}

export async function sendApns(built, timeoutMs) {
  let res;
  try {
    res = await fetch(built.url, { ...built.init, signal: AbortSignal.timeout(timeoutMs) });
  } catch {
    return { ok: false, settle: 'unknown', error: new RelayError(504, 'upstream_timeout', 'APNs did not answer') };
  }
  const bodyText = await res.text().catch(() => '');
  return mapApnsResponse(res.status, res.headers, bodyText, built.init.headers['apns-id']);
}
