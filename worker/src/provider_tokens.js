import { loadConfig, normalizePem } from './config.js';
import { RelayError, errorResponse, json } from './http.js';
import { importEcPrivate, importRsaPrivate, signJwt } from './jwt.js';

const APNS_LIFETIME_MS = 50 * 60 * 1000;
const APNS_REMINT_INTERVAL_MS = 20 * 60 * 1000;
const DEFAULT_MINT_MS = 10000;
const FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging';

export class ProviderTokensDO {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.cache = {};
    this.pending = {};
  }

  async fetch(request) {
    const path = new URL(request.url).pathname;
    try {
      if (path === '/apns' || path === '/fcm') {
        const deadline = Number(request.headers.get('x-deadline')) || Date.now() + DEFAULT_MINT_MS;
        const entry = await this.get(path.slice(1), deadline);
        return json(200, { token: entry.token, exp: entry.exp });
      }
      if (path === '/invalidate') {
        const { provider, token } = await request.json();
        await this.invalidate(provider, token);
        return json(200, {});
      }
      return json(404, {});
    } catch (err) {
      if (err instanceof RelayError) return errorResponse(err, 'provider-tokens');
      console.error('provider_tokens_error', err && err.name);
      return errorResponse(new RelayError(500, 'internal_error', 'Internal error'), 'provider-tokens');
    }
  }

  async get(which, deadline) {
    if (!(which in this.cache)) this.cache[which] = (await this.state.storage.get(which)) || null;
    const entry = this.cache[which];
    if (entry && entry.exp > Date.now()) return entry;
    if (!this.pending[which]) {
      this.pending[which] = this.mint(which, deadline).finally(() => {
        delete this.pending[which];
      });
    }
    return this.pending[which];
  }

  async invalidate(which, token) {
    const entry = this.cache[which] || (await this.state.storage.get(which));
    if (!entry || entry.token !== token) return;
    const now = Date.now();
    if (which === 'apns') {
      const last = (await this.state.storage.get('apns-invalidated')) || 0;
      if (now - last < APNS_REMINT_INTERVAL_MS) return;
      await this.state.storage.put('apns-invalidated', now);
    }
    this.cache[which] = null;
    await this.state.storage.delete(which);
  }

  async mint(which, deadline) {
    const entry = which === 'apns' ? await this.mintApns() : await this.mintFcm(deadline);
    this.cache[which] = entry;
    await this.state.storage.put(which, entry);
    return entry;
  }

  async mintApns() {
    const env = this.env;
    if (!env.APNS_TEAM_ID || !env.APNS_KEY_ID || !env.APNS_PRIVATE_KEY_PEM) {
      throw new RelayError(502, 'upstream_auth_error', 'APNs credentials are not configured');
    }
    const now = Date.now();
    let token;
    try {
      const key = await importEcPrivate(normalizePem(env.APNS_PRIVATE_KEY_PEM));
      token = await signJwt(key, 'ES256', { kid: env.APNS_KEY_ID }, { iss: env.APNS_TEAM_ID, iat: Math.floor(now / 1000) });
    } catch {
      throw new RelayError(502, 'upstream_auth_error', 'APNs signing key is invalid');
    }
    return { token, exp: now + APNS_LIFETIME_MS };
  }

  async mintFcm(deadline) {
    const env = this.env;
    const cfg = loadConfig(env);
    if (!env.FCM_CLIENT_EMAIL || !env.FCM_PRIVATE_KEY_PEM) {
      throw new RelayError(502, 'upstream_auth_error', 'FCM credentials are not configured');
    }
    const now = Date.now();
    const iat = Math.floor(now / 1000);
    let assertion;
    try {
      const key = await importRsaPrivate(normalizePem(env.FCM_PRIVATE_KEY_PEM));
      assertion = await signJwt(
        key,
        'RS256',
        {},
        { iss: env.FCM_CLIENT_EMAIL, scope: FCM_SCOPE, aud: cfg.fcmTokenUrl, iat, exp: iat + 3600 },
      );
    } catch {
      throw new RelayError(502, 'upstream_auth_error', 'FCM signing key is invalid');
    }
    let res;
    try {
      res = await fetch(cfg.fcmTokenUrl, {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          grant_type: 'urn:ietf:params:oauth:grant-type:jwt-bearer',
          assertion,
        }).toString(),
        signal: AbortSignal.timeout(Math.max(1, deadline - Date.now())),
      });
    } catch {
      throw new RelayError(503, 'upstream_unavailable', 'FCM token endpoint is unreachable');
    }
    if (res.status >= 500) throw new RelayError(503, 'upstream_unavailable', 'FCM token endpoint is unavailable');
    const data = await res.json().catch(() => ({}));
    if (!res.ok || typeof data.access_token !== 'string') {
      throw new RelayError(502, 'upstream_auth_error', 'FCM token exchange failed');
    }
    const lifetime = Math.max(60, (Number(data.expires_in) || 3600) - 300);
    return { token: data.access_token, exp: now + lifetime * 1000 };
  }
}
