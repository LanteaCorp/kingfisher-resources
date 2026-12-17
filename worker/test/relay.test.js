import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mintCapability } from '../src/capability.js';
import { decodeJwt } from '../src/jwt.js';
import {
  APNS_TOKEN,
  appleBody,
  call,
  fcmBody,
  jsonResponse,
  makeEnv,
  register,
  stubFetch,
} from './helpers.js';

const apnsOk = () => new Response('', { status: 200, headers: { 'apns-id': 'apns-id-1' } });
const fcmHandler = (sendResponse) => (r) =>
  r.url.includes('oauth2')
    ? jsonResponse(200, { access_token: 'ya29.token', expires_in: 3600 })
    : sendResponse(r);

test('register returns a verifiable capability in the shape the server parses', async () => {
  const env = await makeEnv();
  const res = await call(env, 'POST', '/v1/deployments/register', { body: {} });
  assert.equal(res.status, 200);
  const cred = await res.json();
  assert.deepEqual(Object.keys(cred).sort(), ['api_key', 'apns_topics', 'deployment_id', 'expires_at', 'key_prefix', 'request_id']);
  assert.deepEqual(cred.apns_topics, ['com.lanteacorp.kingfisher']);
  assert.ok(!Number.isNaN(Date.parse(cred.expires_at)));
  const jwt = decodeJwt(cred.api_key);
  assert.equal(jwt.header.alg, 'ES256');
  assert.equal(jwt.header.kid, 'k1');
  assert.equal(jwt.claims.sub, cred.deployment_id);
  const renewed = await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  assert.equal(renewed.status, 200);
});

test('unknown routes 404 and readyz reports missing config', async () => {
  const env = await makeEnv();
  assert.equal((await call(env, 'GET', '/nope')).status, 404);
  assert.equal((await call(env, 'GET', '/healthz')).status, 200);
  const ready = await call(env, 'GET', '/readyz');
  assert.equal(ready.status, 200);
  assert.deepEqual(await ready.json(), { status: 'ready', apns: true, fcm: true });
  const bare = await makeEnv({ fcm: false });
  const ok = await call(bare, 'GET', '/readyz');
  assert.deepEqual(await ok.json(), { status: 'ready', apns: true, fcm: false });
  delete bare.APNS_KEY_ID;
  const notReady = await call(bare, 'GET', '/readyz');
  assert.equal(notReady.status, 503);
  assert.deepEqual(await notReady.json(), { status: 'not_ready', apns: false, fcm: false });
});

test('renew keeps the identity and extends expiry', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  const renewed = await res.json();
  assert.equal(renewed.deployment_id, cred.deployment_id);
  assert.ok(Date.parse(renewed.expires_at) >= Date.parse(cred.expires_at));
});

test('rotate is idempotent per key and supersedes the old capability', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const headers = { 'idempotency-key': 'rotate-1' };
  const first = await call(env, 'POST', '/v1/deployments/rotate', { token: cred.api_key, headers, body: {} });
  assert.equal(first.status, 200);
  const rotated = await first.json();
  assert.equal(rotated.deployment_id, cred.deployment_id);
  assert.notEqual(rotated.api_key, cred.api_key);
  const replay = await call(env, 'POST', '/v1/deployments/rotate', { token: cred.api_key, headers, body: {} });
  assert.equal(replay.status, 200);
  assert.equal((await replay.json()).api_key, rotated.api_key);
  const missingKey = await call(env, 'POST', '/v1/deployments/rotate', { token: rotated.api_key, body: {} });
  assert.equal(missingKey.status, 400);
  const stale = await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  assert.equal(stale.status, 401);
  assert.equal((await stale.json()).error.code, 'token_superseded');
  const current = await call(env, 'POST', '/v1/deployments/renew', { token: rotated.api_key, body: {} });
  assert.equal(current.status, 200);
});

test('revoke disables the deployment for every endpoint, admin revoke too', async (t) => {
  const env = await makeEnv();
  stubFetch(t, apnsOk);
  const cred = await register(env);
  const revoke = await call(env, 'POST', '/v1/deployments/revoke', { token: cred.api_key, body: {} });
  assert.equal(revoke.status, 200);
  const send = await call(env, 'POST', '/v1/apple/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'k1' },
    body: appleBody(),
  });
  assert.equal(send.status, 401);
  assert.equal((await send.json()).error.code, 'deployment_disabled');
  const renew = await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  assert.equal((await renew.json()).error.code, 'deployment_disabled');

  const other = await register(env);
  const denied = await call(env, 'POST', '/v1/admin/deployments/revoke', {
    token: 'wrong',
    body: { deployment_id: other.deployment_id },
  });
  assert.equal(denied.status, 401);
  const admin = await call(env, 'POST', '/v1/admin/deployments/revoke', {
    token: 'admin-secret',
    body: { deployment_id: other.deployment_id },
  });
  assert.equal(admin.status, 200);
  const after = await call(env, 'POST', '/v1/deployments/renew', { token: other.api_key, body: {} });
  assert.equal((await after.json()).error.code, 'deployment_disabled');
});

test('apple send builds the APNs request and returns the server contract', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/apple/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'attempt-1' },
    body: appleBody(),
  });
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.apns_id, 'apns-id-1');
  assert.equal(body.status, 'sent');
  assert.ok(body.request_id);
  assert.equal(calls.length, 1);
  const out = calls[0];
  assert.equal(out.url, `https://api.push.apple.com/3/device/${APNS_TOKEN}`);
  assert.equal(out.init.method, 'POST');
  assert.equal(out.headers.get('apns-topic'), 'com.lanteacorp.kingfisher');
  assert.equal(out.headers.get('apns-push-type'), 'alert');
  assert.equal(out.headers.get('apns-priority'), '10');
  assert.equal(out.headers.get('apns-collapse-id'), 'del-1');
  assert.ok(Number(out.headers.get('apns-expiration')) > Date.now() / 1000);
  assert.ok(out.headers.get('apns-id'));
  const providerJwt = decodeJwt(out.headers.get('authorization').replace(/^bearer /, ''));
  assert.equal(providerJwt.header.alg, 'ES256');
  assert.equal(providerJwt.header.kid, 'KEY1234567');
  assert.equal(providerJwt.claims.iss, 'TEAM123456');
  const payload = JSON.parse(out.body);
  assert.equal(payload.aps['mutable-content'], 1);
  assert.equal(payload.silo_delivery_id, 'del-1');
  assert.equal(payload.silo_server_id, 'srv-1');
  assert.equal(payload.silo_profile_id, 'prof-1');

  await call(env, 'POST', '/v1/apple/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'attempt-2' },
    body: appleBody({ environment: 'sandbox', mode: 'background_wake', collapse_id: 'profile-set' }),
  });
  const wake = calls[1];
  assert.ok(wake.url.startsWith('https://api.sandbox.push.apple.com/3/device/'));
  assert.equal(wake.headers.get('apns-push-type'), 'background');
  assert.equal(wake.headers.get('apns-priority'), '5');
  const wakePayload = JSON.parse(wake.body);
  assert.deepEqual(wakePayload.aps, { 'content-available': 1 });
  assert.equal(wake.headers.get('authorization'), out.headers.get('authorization'));
});

test('apple send rejects a topic outside the allow list and bad fields', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const send = (body) =>
    call(env, 'POST', '/v1/apple/send', { token: cred.api_key, headers: { 'idempotency-key': 'k' }, body });
  const topic = await send(appleBody({ topic: 'org.example.other' }));
  assert.equal(topic.status, 403);
  assert.equal((await topic.json()).error.code, 'topic_not_allowed');
  const extra = await send(appleBody({ surprise: 1 }));
  assert.equal(extra.status, 400);
  const err = (await extra.json()).error;
  assert.equal(err.code, 'unexpected_field');
  assert.equal(err.message, 'unexpected field: surprise');
  assert.equal((await send(appleBody({ token: 'zz' }))).status, 400);
  assert.equal(calls.length, 0);
});

test('APNs 410 Unregistered becomes apns_rejected with the fields the server parses', async (t) => {
  const env = await makeEnv();
  stubFetch(t, () => jsonResponse(410, { reason: 'Unregistered', timestamp: 1700000000000 }));
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/apple/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'gone' },
    body: appleBody(),
  });
  assert.equal(res.status, 422);
  const { error } = await res.json();
  assert.equal(error.code, 'apns_rejected');
  assert.equal(error.message, 'APNs rejected the notification: Unregistered');
  assert.equal(error.provider_reason, 'Unregistered');
  assert.equal(error.device_action, 'retire');
  assert.equal(error.invalidated_at_ms, 1700000000000);
  assert.ok(error.request_id);
});

test('APNs failures map to upstream codes and are retried under the same key', async (t) => {
  const env = await makeEnv();
  let status = 429;
  const calls = stubFetch(t, () =>
    status === 429 ? jsonResponse(429, { reason: 'TooManyRequests' }) : apnsOk(),
  );
  const cred = await register(env);
  const send = () =>
    call(env, 'POST', '/v1/apple/send', {
      token: cred.api_key,
      headers: { 'idempotency-key': 'retry-me' },
      body: appleBody(),
    });
  const limited = await send();
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get('retry-after'), '60');
  assert.equal((await limited.json()).error.code, 'upstream_rate_limited');
  status = 200;
  assert.equal((await send()).status, 200);
  assert.equal(calls.length, 2);
});

test('APNs provider token errors invalidate the cached JWT', async (t) => {
  const env = await makeEnv();
  let n = 0;
  const calls = stubFetch(t, () =>
    n++ === 0 ? jsonResponse(403, { reason: 'ExpiredProviderToken' }) : apnsOk(),
  );
  const cred = await register(env);
  const send = (key) =>
    call(env, 'POST', '/v1/apple/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body: appleBody() });
  const first = await send('a');
  assert.equal(first.status, 502);
  assert.equal((await first.json()).error.code, 'upstream_auth_error');
  assert.equal((await send('b')).status, 200);
  assert.notEqual(calls[0].headers.get('authorization'), calls[1].headers.get('authorization'));
});

test('idempotency: replay returns the stored outcome without a second APNs call', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const send = (key, body) =>
    call(env, 'POST', '/v1/apple/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body });
  const first = await send('same', appleBody());
  const firstBody = await first.json();
  const replay = await send('same', appleBody());
  assert.equal(replay.status, 200);
  assert.equal(replay.headers.get('idempotent-replay'), 'true');
  assert.deepEqual(await replay.json(), firstBody);
  assert.equal(calls.length, 1);
  const reuse = await send('same', appleBody({ delivery_id: 'other' }));
  assert.equal(reuse.status, 422);
  assert.equal((await reuse.json()).error.code, 'idempotency_key_reuse');
  const withoutTarget = await send('same', appleBody({ server_id: undefined, profile_id: undefined }));
  assert.equal((await withoutTarget.json()).error.code, 'idempotency_key_reuse');
  assert.equal(calls.length, 1);
});

test('an ambiguous APNs outcome is delivery_unknown on replay', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, () => {
    throw new Error('network down');
  });
  const cred = await register(env);
  const send = () =>
    call(env, 'POST', '/v1/apple/send', {
      token: cred.api_key,
      headers: { 'idempotency-key': 'lost' },
      body: appleBody(),
    });
  const first = await send();
  assert.equal(first.status, 504);
  const replay = await send();
  assert.equal(replay.status, 409);
  assert.equal((await replay.json()).error.code, 'delivery_unknown');
  assert.equal(calls.length, 1);
});

test('ledger alarm removes expired entries', async (t) => {
  const env = await makeEnv({ overrides: { IDEMPOTENCY_RETENTION_SECONDS: '60' } });
  stubFetch(t, apnsOk);
  const cred = await register(env);
  await call(env, 'POST', '/v1/apple/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'old' },
    body: appleBody(),
  });
  const instance = env.DEPLOYMENT.instance(cred.deployment_id);
  assert.ok(instance.state.storage.alarm);
  t.mock.method(Date, 'now', () => new Date().getTime() + 120_000);
  await instance.alarm();
  assert.equal((await instance.state.storage.list({ prefix: 'l:' })).size, 0);
});

test('fcm send builds a data-only message and exchanges a service-account token once', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(
    t,
    fcmHandler(() => jsonResponse(200, { name: 'projects/kf-project/messages/123' })),
  );
  const cred = await register(env);
  const send = (key, body) =>
    call(env, 'POST', '/v1/fcm/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body });
  const res = await send('f1', fcmBody());
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.status, 'sent');
  assert.ok(body.request_id);
  const [oauth, push] = calls;
  assert.equal(oauth.url, 'https://oauth2.googleapis.com/token');
  const form = new URLSearchParams(oauth.body);
  assert.equal(form.get('grant_type'), 'urn:ietf:params:oauth:grant-type:jwt-bearer');
  const assertion = decodeJwt(form.get('assertion'));
  assert.equal(assertion.header.alg, 'RS256');
  assert.equal(assertion.claims.iss, 'relay@kf-project.iam.gserviceaccount.com');
  assert.equal(push.url, 'https://fcm.googleapis.com/v1/projects/kf-project/messages:send');
  assert.equal(push.headers.get('authorization'), 'Bearer ya29.token');
  const message = JSON.parse(push.body).message;
  assert.equal(message.notification, undefined);
  assert.deepEqual(message.data, {
    silo_delivery_id: 'del-1',
    silo_mode: 'private_alert',
    silo_server_id: 'srv-1',
    silo_profile_id: 'prof-1',
  });
  assert.equal(message.android.priority, 'HIGH');
  assert.equal(message.android.collapse_key, 'del-1');
  await send('f2', fcmBody({ mode: 'background_wake' }));
  assert.equal(JSON.parse(calls[2].body).message.android.priority, 'NORMAL');
  assert.equal(calls.filter((c) => c.url.includes('oauth2')).length, 1);
});

test('FCM UNREGISTERED becomes fcm_rejected with retire', async (t) => {
  const env = await makeEnv();
  stubFetch(
    t,
    fcmHandler(() =>
      jsonResponse(404, {
        error: {
          code: 404,
          status: 'NOT_FOUND',
          message: 'Requested entity was not found.',
          details: [{ '@type': 'type.googleapis.com/google.firebase.fcm.v1.FcmError', errorCode: 'UNREGISTERED' }],
        },
      }),
    ),
  );
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/fcm/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'u' },
    body: fcmBody(),
  });
  assert.equal(res.status, 422);
  const { error } = await res.json();
  assert.equal(error.code, 'fcm_rejected');
  assert.equal(error.message, 'FCM rejected the notification: UNREGISTERED');
  assert.equal(error.provider_reason, 'UNREGISTERED');
  assert.equal(error.device_action, 'retire');
});

test('FCM quota and unavailability map to retryable upstream codes', async (t) => {
  const env = await makeEnv();
  let answer = jsonResponse(429, { error: { status: 'QUOTA_EXCEEDED' } }, { 'retry-after': '30' });
  stubFetch(t, fcmHandler(() => answer));
  const cred = await register(env);
  const send = (key) =>
    call(env, 'POST', '/v1/fcm/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body: fcmBody() });
  const limited = await send('q');
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get('retry-after'), '30');
  assert.equal((await limited.json()).error.code, 'upstream_rate_limited');
  answer = jsonResponse(503, { error: { status: 'UNAVAILABLE' } });
  const down = await send('u');
  assert.equal(down.status, 503);
  assert.equal((await down.json()).error.code, 'upstream_unavailable');
});

test('fcm send without FCM config is a clean non-retryable error and APNs stays ready', async (t) => {
  const env = await makeEnv({ fcm: false });
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/fcm/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'n' },
    body: fcmBody(),
  });
  assert.equal(res.status, 422);
  assert.equal((await res.json()).error.code, 'fcm_not_configured');
  assert.equal(calls.length, 0);
  assert.equal((await call(env, 'GET', '/readyz')).status, 200);
});

test('expired and invalid capabilities are rejected', async (t) => {
  const env = await makeEnv();
  stubFetch(t, apnsOk);
  const cred = await register(env);
  const now = Date.now();
  const old = await mintCapability(env, { deploymentId: cred.deployment_id, generation: 1, now: now - 31 * 86400 * 1000 });
  const send = (token) =>
    call(env, 'POST', '/v1/apple/send', { token, headers: { 'idempotency-key': 'e' }, body: appleBody() });
  const expired = await send(old.token);
  assert.equal(expired.status, 401);
  assert.equal((await expired.json()).error.code, 'token_expired');
  const renewed = await call(env, 'POST', '/v1/deployments/renew', { token: old.token, body: {} });
  assert.equal(renewed.status, 200);
  const ancient = await mintCapability(env, { deploymentId: cred.deployment_id, generation: 1, now: now - 40 * 86400 * 1000 });
  const tooOld = await call(env, 'POST', '/v1/deployments/renew', { token: ancient.token, body: {} });
  assert.equal(tooOld.status, 401);
  assert.equal((await tooOld.json()).error.code, 'invalid_token');
  const tampered = cred.api_key.slice(0, -4) + 'AAAA';
  assert.equal((await send(tampered)).status, 401);
  assert.equal((await call(env, 'POST', '/v1/apple/send', { body: appleBody() })).status, 401);
});

test('registration is rate limited per IP when the binding exists', async () => {
  const env = await makeEnv();
  const seen = [];
  env.REGISTER_LIMITER = { limit: async ({ key }) => (seen.push(key), { success: false }) };
  const res = await call(env, 'POST', '/v1/deployments/register', { body: {}, headers: { 'cf-connecting-ip': '203.0.113.9' } });
  assert.equal(res.status, 429);
  assert.equal(res.headers.get('retry-after'), '60');
  assert.deepEqual(seen, ['203.0.113.9']);
});

const withOffset = (t) => {
  const real = Date.now;
  const state = { offset: 0 };
  t.mock.method(Date, 'now', () => real() + state.offset);
  return state;
};
const sendApple = (env, cred, key, body = appleBody()) =>
  call(env, 'POST', '/v1/apple/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body });

test('alarm sweeps more than 128 expired entries in chunks', async () => {
  const env = await makeEnv({ overrides: { IDEMPOTENCY_RETENTION_SECONDS: '60' } });
  const cred = await register(env);
  const instance = env.DEPLOYMENT.instance(cred.deployment_id);
  const storage = instance.state.storage;
  for (let i = 0; i < 300; i++) await storage.put(`l:old-${i}`, { hash: 'h', state: 'done', at: 1 });
  await storage.put('l:fresh', { hash: 'h', state: 'done', at: Date.now() });
  await storage.put('r:old', { hash: 'h', state: 'done', at: 1 });
  await instance.alarm();
  assert.deepEqual([...(await storage.list({ prefix: 'l:' })).keys()], ['l:fresh']);
  assert.equal((await storage.list({ prefix: 'r:' })).size, 0);
  assert.ok(storage.alarm > Date.now());
});

test('fake storage enforces the 128 key delete limit', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  await call(env, 'POST', '/v1/deployments/revoke', { token: cred.api_key, body: {} });
  const storage = env.DEPLOYMENT.instance(cred.deployment_id).state.storage;
  await assert.rejects(storage.delete(Array.from({ length: 129 }, (_, i) => `k${i}`)));
});

test('an error before the provider fetch settles as retryable and the retry re-dispatches', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const realGet = env.PROVIDER_TOKENS.get.bind(env.PROVIDER_TOKENS);
  env.PROVIDER_TOKENS.get = () => ({
    fetch: async () => {
      throw new Error('stub down');
    },
  });
  const first = await sendApple(env, cred, 'retry-key');
  assert.equal(first.status, 503);
  assert.equal((await first.json()).error.code, 'upstream_unavailable');
  assert.equal(calls.length, 0);
  const ledger = env.DEPLOYMENT.instance(cred.deployment_id).state.storage;
  assert.equal((await ledger.get('l:retry-key')).state, 'retry');
  env.PROVIDER_TOKENS.get = realGet;
  const second = await sendApple(env, cred, 'retry-key');
  assert.equal(second.status, 200);
  assert.equal(calls.length, 1);
  assert.equal((await ledger.get('l:retry-key')).state, 'done');
  const replay = await sendApple(env, cred, 'retry-key');
  assert.equal(replay.headers.get('idempotent-replay'), 'true');
  assert.equal(calls.length, 1);
});

test('a non-JSON provider token reply is retryable too', async (t) => {
  const env = await makeEnv();
  stubFetch(t, apnsOk);
  const cred = await register(env);
  env.PROVIDER_TOKENS.get = () => ({ fetch: async () => new Response('<html>', { status: 200 }) });
  const res = await sendApple(env, cred, 'html');
  assert.equal(res.status, 503);
  assert.equal((await env.DEPLOYMENT.instance(cred.deployment_id).state.storage.get('l:html')).state, 'retry');
});

test('a failing provider-token invalidation does not change the answer', async (t) => {
  const env = await makeEnv();
  stubFetch(t, () => jsonResponse(403, { reason: 'ExpiredProviderToken' }));
  const cred = await register(env);
  const real = env.PROVIDER_TOKENS.get.bind(env.PROVIDER_TOKENS);
  env.PROVIDER_TOKENS.get = () => {
    const stub = real('global');
    return {
      fetch: (request) => {
        if (new URL(request.url).pathname === '/invalidate') throw new Error('boom');
        return stub.fetch(request);
      },
    };
  };
  const res = await sendApple(env, cred, 'inv');
  assert.equal(res.status, 502);
  assert.equal((await res.json()).error.code, 'upstream_auth_error');
});

test('self-revoke needs the current generation', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const rotated = await (
    await call(env, 'POST', '/v1/deployments/rotate', { token: cred.api_key, headers: { 'idempotency-key': 'r' }, body: {} })
  ).json();
  const stale = await call(env, 'POST', '/v1/deployments/revoke', { token: cred.api_key, body: {} });
  assert.equal(stale.status, 401);
  assert.equal((await stale.json()).error.code, 'token_superseded');
  const stillOk = await call(env, 'POST', '/v1/deployments/renew', { token: rotated.api_key, body: {} });
  assert.equal(stillOk.status, 200);
  const own = await call(env, 'POST', '/v1/deployments/revoke', { token: rotated.api_key, body: {} });
  assert.equal(own.status, 200);
});

test('send rate limits answer 429 before the ledger and before APNs', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(t, apnsOk);
  const cred = await register(env);
  const keys = [];
  env.DEPLOYMENT_LIMITER = { limit: async ({ key }) => (keys.push(key), { success: false }) };
  const deployment = await sendApple(env, cred, 'rl');
  assert.equal(deployment.status, 429);
  assert.equal(deployment.headers.get('retry-after'), '60');
  assert.equal((await deployment.json()).error.code, 'deployment_rate_limited');
  assert.deepEqual(keys, [cred.deployment_id]);
  env.DEPLOYMENT_LIMITER = { limit: async () => ({ success: true }) };
  const deviceKeys = [];
  env.DEVICE_LIMITER = { limit: async ({ key }) => (deviceKeys.push(key), { success: false }) };
  const device = await sendApple(env, cred, 'rl');
  assert.equal(device.status, 429);
  assert.equal((await device.json()).error.code, 'device_rate_limited');
  assert.match(deviceKeys[0], /^[0-9a-f]{32}$/);
  assert.ok(!deviceKeys[0].includes(APNS_TOKEN.slice(0, 8)));
  assert.equal(calls.length, 0);
  assert.equal((await env.DEPLOYMENT.instance(cred.deployment_id).state.storage.get('l:rl')), undefined);
});

test('a revoked deployment answers deployment_disabled even past the renew grace', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const ancient = await mintCapability(env, {
    deploymentId: cred.deployment_id,
    generation: 1,
    now: Date.now() - 60 * 86400 * 1000,
  });
  const before = await call(env, 'POST', '/v1/deployments/renew', { token: ancient.token, body: {} });
  assert.equal((await before.json()).error.code, 'invalid_token');
  await call(env, 'POST', '/v1/admin/deployments/revoke', { token: 'admin-secret', body: { deployment_id: cred.deployment_id } });
  const after = await call(env, 'POST', '/v1/deployments/renew', { token: ancient.token, body: {} });
  assert.equal(after.status, 401);
  assert.equal((await after.json()).error.code, 'deployment_disabled');
});

test('provider token exchange and send share one 11 second deadline', async (t) => {
  const env = await makeEnv();
  const timeouts = [];
  const real = AbortSignal.timeout.bind(AbortSignal);
  t.mock.method(AbortSignal, 'timeout', (ms) => (timeouts.push(ms), real(ms)));
  const clock = withOffset(t);
  stubFetch(t, (r) => {
    if (r.url.includes('oauth2')) {
      clock.offset += 4000;
      return jsonResponse(200, { access_token: 'ya29.token', expires_in: 3600 });
    }
    return jsonResponse(200, { name: 'm' });
  });
  const cred = await register(env);
  const res = await call(env, 'POST', '/v1/fcm/send', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'dl' },
    body: fcmBody(),
  });
  assert.equal(res.status, 200);
  assert.equal(timeouts.length, 2);
  assert.ok(timeouts[0] <= 11000);
  assert.ok(timeouts[1] <= 7000, JSON.stringify(timeouts));
});

test('rotate signs before writing, so a signing failure keeps the old capability', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const good = env.CAPABILITY_SIGNING_PRIVATE_KEY_PEM;
  const instance = env.DEPLOYMENT.instance(cred.deployment_id);
  await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  env.CAPABILITY_SIGNING_PRIVATE_KEY_PEM = 'not a key';
  const failed = await call(env, 'POST', '/v1/deployments/rotate', {
    token: cred.api_key,
    headers: { 'idempotency-key': 'x' },
    body: {},
  });
  assert.equal(failed.status, 500);
  env.CAPABILITY_SIGNING_PRIVATE_KEY_PEM = good;
  assert.equal(instance.meta.generation, 1);
  assert.equal((await instance.state.storage.get('r:x')), undefined);
  const renew = await call(env, 'POST', '/v1/deployments/renew', { token: cred.api_key, body: {} });
  assert.equal(renew.status, 200);
});

test('concurrent duplicate rotations produce one generation', async () => {
  const env = await makeEnv();
  const cred = await register(env);
  const rotate = () =>
    call(env, 'POST', '/v1/deployments/rotate', { token: cred.api_key, headers: { 'idempotency-key': 'dup' }, body: {} });
  const [a, b] = await Promise.all([rotate(), rotate()]);
  assert.equal(a.status, 200);
  assert.equal(b.status, 200);
  assert.equal((await a.json()).api_key, (await b.json()).api_key);
  assert.equal(env.DEPLOYMENT.instance(cred.deployment_id).meta.generation, 2);
});

test('readyz fails when the signing key does not match the verify key and hides secret names', async () => {
  const env = await makeEnv();
  const other = await makeEnv();
  env.CAPABILITY_VERIFY_KEYS_JSON = other.CAPABILITY_VERIFY_KEYS_JSON;
  const res = await call(env, 'GET', '/readyz');
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { status: 'not_ready', apns: true, fcm: true });
});

test('an APNs provider JWT is re-minted at most once per 20 minutes', async (t) => {
  const env = await makeEnv();
  const clock = withOffset(t);
  const calls = stubFetch(t, () => jsonResponse(403, { reason: 'ExpiredProviderToken' }));
  const cred = await register(env);
  const jwts = [];
  for (const [i, advance] of [[1, 0], [2, 2000], [3, 2000]]) {
    clock.offset += advance;
    const res = await sendApple(env, cred, `m${i}`);
    assert.equal(res.status, 502);
    assert.equal((await res.json()).error.code, 'upstream_auth_error');
    jwts.push(calls.at(-1).headers.get('authorization'));
  }
  assert.notEqual(jwts[0], jwts[1]);
  assert.equal(jwts[1], jwts[2]);
  clock.offset += 21 * 60 * 1000;
  await sendApple(env, cred, 'm4');
  const after = calls.at(-1).headers.get('authorization');
  assert.equal(after, jwts[2]);
  clock.offset += 2000;
  await sendApple(env, cred, 'm5');
  assert.notEqual(calls.at(-1).headers.get('authorization'), jwts[2]);
});

test('FCM THIRD_PARTY_AUTH_ERROR is a device-keeping rejection and keeps the OAuth token', async (t) => {
  const env = await makeEnv();
  const calls = stubFetch(
    t,
    fcmHandler(() => jsonResponse(401, { error: { code: 401, status: 'THIRD_PARTY_AUTH_ERROR' } })),
  );
  const cred = await register(env);
  const send = (key) =>
    call(env, 'POST', '/v1/fcm/send', { token: cred.api_key, headers: { 'idempotency-key': key }, body: fcmBody() });
  const res = await send('t1');
  assert.equal(res.status, 422);
  const { error } = await res.json();
  assert.equal(error.code, 'fcm_rejected');
  assert.equal(error.device_action, 'keep');
  await send('t2');
  assert.equal(calls.filter((c) => c.url.includes('oauth2')).length, 1);
});

test('provider tokens are cached in memory so later sends skip the provider object', async (t) => {
  const env = await makeEnv();
  stubFetch(t, apnsOk);
  const cred = await register(env);
  const real = env.PROVIDER_TOKENS.get.bind(env.PROVIDER_TOKENS);
  let hops = 0;
  env.PROVIDER_TOKENS.get = (id) => (hops++, real(id));
  await sendApple(env, cred, 'c1');
  await sendApple(env, cred, 'c2');
  await sendApple(env, cred, 'c3');
  assert.equal(hops, 1);
});

test('every terminal APNs device reason retires the device, request reasons keep it', async (t) => {
  const env = await makeEnv();
  let reason = '';
  let status = 400;
  stubFetch(t, () => jsonResponse(status, { reason }));
  const cred = await register(env);
  const retire = ['BadDeviceToken', 'Unregistered', 'DeviceTokenNotForTopic', 'ExpiredToken', 'InvalidToken'];
  for (const [i, r] of retire.entries()) {
    reason = r;
    status = r === 'Unregistered' ? 410 : 400;
    const { error } = await (await sendApple(env, cred, `d${i}`)).json();
    assert.equal(error.code, 'apns_rejected');
    assert.equal(error.message, `APNs rejected the notification: ${r}`);
    assert.equal(error.device_action, 'retire', r);
  }
  for (const [i, r] of ['PayloadTooLarge', 'BadTopic', 'BadCollapseId'].entries()) {
    reason = r;
    status = 400;
    const { error } = await (await sendApple(env, cred, `k${i}`)).json();
    assert.equal(error.device_action, 'keep', r);
  }
});
