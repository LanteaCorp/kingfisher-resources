import { RelayError } from './http.js';

const AUTH_REASONS = new Set(['UNAUTHENTICATED', 'PERMISSION_DENIED']);
const UNAVAILABLE_REASONS = new Set(['UNAVAILABLE', 'INTERNAL']);

export function buildFcmRequest(cfg, req, accessToken) {
  const wake = req.mode === 'background_wake';
  const data = { silo_delivery_id: req.delivery_id, silo_mode: req.mode };
  if (req.server_id) data.silo_server_id = req.server_id;
  if (req.profile_id) data.silo_profile_id = req.profile_id;
  const android = { priority: wake ? 'NORMAL' : 'HIGH', ttl: `${cfg.fcmTtl}s` };
  if (req.collapse_id) android.collapse_key = req.collapse_id;
  return {
    url: cfg.fcmSendUrl,
    init: {
      method: 'POST',
      headers: { authorization: `Bearer ${accessToken}`, 'content-type': 'application/json' },
      body: JSON.stringify({ message: { token: req.token, data, android } }),
    },
  };
}

function rejected(reason) {
  return {
    ok: false,
    settle: 'done',
    error: new RelayError(422, 'fcm_rejected', `FCM rejected the notification: ${reason}`, {
      extra: { provider_reason: reason, device_action: reason === 'UNREGISTERED' ? 'retire' : 'keep' },
    }),
  };
}

export function mapFcmResponse(status, headers, bodyText) {
  let parsed = {};
  try {
    parsed = JSON.parse(bodyText);
  } catch {
    parsed = {};
  }
  if (status >= 200 && status < 300) {
    return { ok: true, settle: 'done', body: { message_id: parsed.name || '', status: 'sent' } };
  }
  const err = parsed.error || {};
  const detail = Array.isArray(err.details) ? err.details.find((d) => d && d.errorCode) : null;
  const reason = (detail && detail.errorCode) || err.status || `HTTP${status}`;
  if (['UNREGISTERED', 'SENDER_ID_MISMATCH', 'THIRD_PARTY_AUTH_ERROR'].includes(reason)) return rejected(reason);
  if (AUTH_REASONS.has(reason) || status === 401 || status === 403) {
    return {
      ok: false,
      settle: 'retry',
      invalidate: true,
      error: new RelayError(502, 'upstream_auth_error', `FCM rejected the relay credentials: ${reason}`),
    };
  }
  if (reason === 'QUOTA_EXCEEDED' || status === 429) {
    const retryAfter = Number.parseInt(headers.get('retry-after') || '', 10);
    return {
      ok: false,
      settle: 'retry',
      error: new RelayError(429, 'upstream_rate_limited', 'FCM rate limited the request', {
        headers: { 'retry-after': String(retryAfter > 0 ? retryAfter : 60) },
      }),
    };
  }
  if (UNAVAILABLE_REASONS.has(reason) || status >= 500) {
    return {
      ok: false,
      settle: 'retry',
      error: new RelayError(503, 'upstream_unavailable', `FCM is unavailable: ${reason}`),
    };
  }
  return rejected(reason);
}

export async function sendFcm(built, timeoutMs) {
  let res;
  try {
    res = await fetch(built.url, { ...built.init, signal: AbortSignal.timeout(timeoutMs) });
  } catch {
    return { ok: false, settle: 'unknown', error: new RelayError(504, 'upstream_timeout', 'FCM did not answer') };
  }
  const bodyText = await res.text().catch(() => '');
  return mapFcmResponse(res.status, res.headers, bodyText);
}
