import { credentialResponse, mintCapability } from './capability.js';
import { buildApnsRequest, sendApns } from './apns.js';
import { loadConfig, missingFcm } from './config.js';
import { buildFcmRequest, sendFcm } from './fcm.js';
import { RelayError, errorResponse, json, okResponse, sha256Hex } from './http.js';
import { parseIdempotencyKey, validateApple, validateFcm } from './validate.js';

const SWEEP_MS = 3600 * 1000;
const SWEEP_SOON_MS = 5000;
const SEND_BUDGET_MS = 11000;
const MEMO_MARGIN_MS = 60000;
const LIST_PAGE = 1000;
const DELETE_CHUNK = 128;
const MAX_PAGES = 20;
const providerMemo = new WeakMap();

function memoFor(env) {
  if (!providerMemo.has(env)) providerMemo.set(env, {});
  return providerMemo.get(env);
}

function withDeadline(promise, ms) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new RelayError(503, 'upstream_unavailable', 'Provider token lookup timed out')), Math.max(1, ms));
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

export class DeploymentDO {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this.meta = null;
    this.recentRotations = new Map();
  }

  async loadMeta() {
    if (!this.meta) this.meta = (await this.state.storage.get('meta')) || { status: 'active', generation: 1 };
    return this.meta;
  }

  async saveMeta() {
    await this.state.storage.put('meta', this.meta);
  }

  async fetch(request) {
    const requestId = request.headers.get('x-request-id') || crypto.randomUUID();
    try {
      return await this.route(request, requestId);
    } catch (err) {
      if (err instanceof RelayError) return errorResponse(err, requestId);
      console.error('deployment_error', requestId, err && err.name);
      return errorResponse(new RelayError(500, 'internal_error', 'Internal error'), requestId);
    }
  }

  async route(request, requestId) {
    const op = new URL(request.url).pathname;
    const claims = JSON.parse(request.headers.get('x-capability-claims') || '{}');
    const deploymentId = request.headers.get('x-deployment-id') || claims.sub;
    const meta = await this.loadMeta();
    if (op === '/admin-revoke') return this.revoke(deploymentId, requestId);
    const superseded = () => new RelayError(401, 'token_superseded', 'Capability has been superseded');
    if (op === '/revoke') {
      if (claims.gen !== meta.generation) throw superseded();
      if (claims.beyondGrace) throw new RelayError(401, 'invalid_token', 'Capability expired beyond the renewal grace');
      return this.revoke(deploymentId, requestId);
    }
    if (meta.status === 'disabled') {
      throw new RelayError(401, 'deployment_disabled', 'This deployment has been disabled');
    }
    if (claims.beyondGrace) {
      throw new RelayError(401, 'invalid_token', 'Capability expired beyond the renewal grace');
    }
    const body = await request.text();
    if (op === '/rotate') return this.rotate(request, claims, deploymentId, requestId);
    if (claims.gen !== meta.generation) throw superseded();
    if (op === '/renew') return this.renew(deploymentId, requestId);
    if (op === '/apple/send') return this.send('apple', request, body, requestId, deploymentId);
    if (op === '/fcm/send') return this.send('fcm', request, body, requestId, deploymentId);
    throw new RelayError(404, 'not_found', 'Not found');
  }

  async revoke(deploymentId, requestId) {
    const meta = await this.loadMeta();
    if (meta.status !== 'disabled') {
      meta.status = 'disabled';
      await this.saveMeta();
    }
    return okResponse(200, { request_id: requestId, deployment_id: deploymentId, status: 'revoked' }, requestId);
  }

  async renew(deploymentId, requestId) {
    const meta = await this.loadMeta();
    const minted = await mintCapability(this.env, { deploymentId, generation: meta.generation });
    return okResponse(200, credentialResponse(requestId, deploymentId, minted, loadConfig(this.env)), requestId);
  }

  async findRotation(ledgerKey) {
    return this.recentRotations.get(ledgerKey) || (await this.state.storage.get(ledgerKey));
  }

  async rotate(request, claims, deploymentId, requestId) {
    const key = parseIdempotencyKey(request);
    const ledgerKey = `r:${key}`;
    const hash = await sha256Hex(`rotate\0${claims.gen}`);
    const replayIfRecorded = async () => {
      const record = await this.findRotation(ledgerKey);
      if (!record) return null;
      if (record.hash !== hash) throw this.keyReuse();
      return this.replay(record, requestId);
    };
    const replayed = await replayIfRecorded();
    if (replayed) return replayed;
    const expected = this.meta.generation;
    if (claims.gen !== expected) throw new RelayError(401, 'token_superseded', 'Capability has been superseded');
    const minted = await mintCapability(this.env, { deploymentId, generation: expected + 1 });
    const body = credentialResponse(requestId, deploymentId, minted, loadConfig(this.env));
    const raced = await replayIfRecorded();
    if (raced) return raced;
    if (this.meta.generation !== expected) {
      throw new RelayError(401, 'token_superseded', 'Capability has been superseded');
    }
    const record = { hash, state: 'done', status: 200, body, at: Date.now() };
    this.meta = { ...this.meta, generation: expected + 1 };
    this.recentRotations.set(ledgerKey, record);
    await this.state.storage.put({ meta: this.meta, [ledgerKey]: record });
    await this.ensureAlarm();
    return okResponse(200, body, requestId);
  }

  keyReuse() {
    return new RelayError(422, 'idempotency_key_reuse', 'Idempotency key was used with a different request');
  }

  replay(record, requestId) {
    return json(record.status, record.body, { 'x-request-id': requestId, 'idempotent-replay': 'true' });
  }

  async admit(deploymentId, req) {
    const limiters = [
      [this.env.DEPLOYMENT_LIMITER, deploymentId, 'deployment_rate_limited', 'Deployment send limit reached'],
      [this.env.DEVICE_LIMITER, (await sha256Hex(req.token)).slice(0, 32), 'device_rate_limited', 'Device send limit reached'],
    ];
    for (const [limiter, key, code, message] of limiters) {
      if (!limiter) continue;
      const { success } = await limiter.limit({ key });
      if (!success) throw new RelayError(429, code, message, { headers: { 'retry-after': '60' } });
    }
  }

  async send(kind, request, bodyText, requestId, deploymentId) {
    const cfg = loadConfig(this.env);
    const key = parseIdempotencyKey(request);
    const req = kind === 'apple' ? validateApple(bodyText, cfg) : validateFcm(bodyText);
    if (kind === 'fcm' && missingFcm(this.env).length > 0) {
      throw new RelayError(422, 'fcm_not_configured', 'Android push is not enabled on this relay');
    }
    await this.admit(deploymentId, req);
    const hash = await sha256Hex(JSON.stringify([kind, req]));
    const ledgerKey = `l:${key}`;
    const record = await this.state.storage.get(ledgerKey);
    if (record) {
      if (record.hash !== hash) throw this.keyReuse();
      if (record.state === 'done') return this.replay(record, requestId);
      if (record.state === 'inflight') {
        throw new RelayError(409, 'delivery_unknown', 'An earlier attempt with this key has an unknown outcome');
      }
    }
    await this.state.storage.put(ledgerKey, { hash, state: 'inflight', at: Date.now() });
    await this.ensureAlarm();
    const outcome = await this.dispatch(kind, cfg, req);
    if (outcome.settle !== 'unknown') {
      const status = outcome.ok ? 200 : outcome.error.status;
      const body = outcome.ok
        ? { request_id: requestId, ...outcome.body }
        : { error: { code: outcome.error.code, message: outcome.error.message, request_id: requestId, ...outcome.error.extra } };
      await this.state.storage.put(ledgerKey, { hash, state: outcome.settle, status, body, at: Date.now() });
      if (outcome.ok) return okResponse(200, body, requestId);
    }
    return errorResponse(outcome.error, requestId);
  }

  async dispatch(kind, cfg, req) {
    const deadline = Date.now() + SEND_BUDGET_MS;
    const which = kind === 'apple' ? 'apns' : 'fcm';
    let token;
    let built;
    try {
      token = await withDeadline(this.providerToken(which, deadline), deadline - Date.now());
      built = kind === 'apple' ? buildApnsRequest(cfg, req, token) : buildFcmRequest(cfg, req, token);
    } catch (err) {
      const error =
        err instanceof RelayError ? err : new RelayError(503, 'upstream_unavailable', 'Provider credentials are unavailable');
      return { ok: false, settle: 'retry', error };
    }
    const timeout = deadline - Date.now();
    if (timeout <= 0) {
      return { ok: false, settle: 'retry', error: new RelayError(503, 'upstream_unavailable', 'Send deadline exceeded') };
    }
    const outcome = kind === 'apple' ? await sendApns(built, timeout) : await sendFcm(built, timeout);
    if (outcome.invalidate) await this.invalidateProviderToken(which, token);
    return outcome;
  }

  providerStub() {
    const ns = this.env.PROVIDER_TOKENS;
    return ns.get(ns.idFromName('global'));
  }

  async providerToken(which, deadline) {
    const memo = memoFor(this.env);
    const cached = memo[which];
    if (cached && cached.exp - MEMO_MARGIN_MS > Date.now()) return cached.token;
    const res = await this.providerStub().fetch(
      new Request(`https://provider/${which}`, { method: 'POST', headers: { 'x-deadline': String(deadline) } }),
    );
    const data = await res.json();
    if (!res.ok) {
      const e = data.error || {};
      throw new RelayError(res.status, e.code || 'upstream_auth_error', e.message || 'Provider token unavailable');
    }
    memo[which] = { token: data.token, exp: data.exp };
    return data.token;
  }

  async invalidateProviderToken(provider, token) {
    const memo = memoFor(this.env);
    if (memo[provider] && memo[provider].token === token) delete memo[provider];
    try {
      await this.providerStub().fetch(
        new Request('https://provider/invalidate', { method: 'POST', body: JSON.stringify({ provider, token }) }),
      );
    } catch {
      return;
    }
  }

  async ensureAlarm() {
    if ((await this.state.storage.getAlarm()) == null) {
      await this.state.storage.setAlarm(Date.now() + SWEEP_MS);
    }
  }

  async alarm() {
    const cfg = loadConfig(this.env);
    const cutoff = Date.now() - cfg.retention * 1000;
    let remaining = false;
    let exhausted = false;
    for (const prefix of ['l:', 'r:']) {
      let startAfter;
      for (let page = 0; ; page++) {
        if (page >= MAX_PAGES) {
          exhausted = true;
          break;
        }
        const options = startAfter ? { prefix, limit: LIST_PAGE, startAfter } : { prefix, limit: LIST_PAGE };
        const entries = await this.state.storage.list(options);
        const expired = [];
        for (const [key, record] of entries) {
          startAfter = key;
          if (record.at <= cutoff) expired.push(key);
          else remaining = true;
        }
        for (let i = 0; i < expired.length; i += DELETE_CHUNK) {
          await this.state.storage.delete(expired.slice(i, i + DELETE_CHUNK));
        }
        if (entries.size < LIST_PAGE) break;
      }
    }
    if (exhausted) await this.state.storage.setAlarm(Date.now() + SWEEP_SOON_MS);
    else if (remaining) await this.state.storage.setAlarm(Date.now() + SWEEP_MS);
  }
}
