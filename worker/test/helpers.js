import worker, { DeploymentDO, ProviderTokensDO } from '../src/index.js';

const toPem = (label, der) => {
  const b64 = Buffer.from(der).toString('base64').replace(/(.{64})/g, '$1\n');
  return `-----BEGIN ${label}-----\n${b64}\n-----END ${label}-----`;
};

export class FakeStorage {
  constructor() {
    this.map = new Map();
    this.alarm = null;
  }
  async get(key) {
    return this.map.has(key) ? structuredClone(this.map.get(key)) : undefined;
  }
  async put(keyOrEntries, value) {
    const entries = typeof keyOrEntries === 'string' ? { [keyOrEntries]: value } : keyOrEntries;
    if (Object.keys(entries).length > 128) throw new Error('put: more than 128 keys');
    for (const [k, v] of Object.entries(entries)) this.map.set(k, structuredClone(v));
  }
  async delete(keys) {
    if (Array.isArray(keys) && keys.length > 128) throw new Error('delete: more than 128 keys');
    for (const key of Array.isArray(keys) ? keys : [keys]) this.map.delete(key);
  }
  async list({ prefix = '', limit = Infinity, startAfter } = {}) {
    const keys = [...this.map.keys()].filter((k) => k.startsWith(prefix) && (!startAfter || k > startAfter)).sort();
    return new Map(keys.slice(0, limit).map((k) => [k, structuredClone(this.map.get(k))]));
  }
  async getAlarm() {
    return this.alarm;
  }
  async setAlarm(time) {
    this.alarm = time;
  }
}

export class FakeNamespace {
  constructor(Class, env) {
    this.Class = Class;
    this.env = env;
    this.instances = new Map();
  }
  idFromName(name) {
    return name;
  }
  instance(id) {
    if (!this.instances.has(id)) {
      const state = { storage: new FakeStorage() };
      this.instances.set(id, new this.Class(state, this.env));
    }
    return this.instances.get(id);
  }
  get(id) {
    return { fetch: (request) => this.instance(id).fetch(request) };
  }
}

async function ecPair() {
  const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  return {
    privatePem: toPem('PRIVATE KEY', await crypto.subtle.exportKey('pkcs8', pair.privateKey)),
    publicPem: toPem('PUBLIC KEY', await crypto.subtle.exportKey('spki', pair.publicKey)),
  };
}

export async function makeEnv({ fcm = true, overrides = {} } = {}) {
  const cap = await ecPair();
  const apns = await ecPair();
  const env = {
    CAPABILITY_ISSUER: 'https://push.lanteacorp.com',
    CAPABILITY_AUDIENCE: 'kingfisher-push-relay',
    CAPABILITY_SIGNING_KEY_ID: 'k1',
    CAPABILITY_SIGNING_PRIVATE_KEY_PEM: cap.privatePem,
    CAPABILITY_VERIFY_KEYS_JSON: JSON.stringify({ k1: cap.publicPem }),
    APNS_TEAM_ID: 'TEAM123456',
    APNS_KEY_ID: 'KEY1234567',
    APNS_PRIVATE_KEY_PEM: apns.privatePem,
    ADMIN_TOKEN: 'admin-secret',
    ...overrides,
  };
  if (fcm) {
    const rsa = await crypto.subtle.generateKey(
      { name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' },
      true,
      ['sign', 'verify'],
    );
    env.FCM_PROJECT_ID = 'kf-project';
    env.FCM_CLIENT_EMAIL = 'relay@kf-project.iam.gserviceaccount.com';
    env.FCM_PRIVATE_KEY_PEM = toPem('PRIVATE KEY', await crypto.subtle.exportKey('pkcs8', rsa.privateKey));
  }
  env.DEPLOYMENT = new FakeNamespace(DeploymentDO, env);
  env.PROVIDER_TOKENS = new FakeNamespace(ProviderTokensDO, env);
  return env;
}

export function call(env, method, path, { body, token, headers = {} } = {}) {
  const init = { method, headers: { ...headers } };
  if (token) init.headers.authorization = `Bearer ${token}`;
  if (body !== undefined) init.body = typeof body === 'string' ? body : JSON.stringify(body);
  return worker.fetch(new Request(`https://push.lanteacorp.com${path}`, init), env);
}

export async function register(env) {
  const res = await call(env, 'POST', '/v1/deployments/register', { body: {} });
  return res.json();
}

export function stubFetch(t, handler) {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init = {}) => {
    const record = { url: String(url), init, headers: new Headers(init.headers || {}), body: init.body };
    calls.push(record);
    return handler(record);
  });
  return calls;
}

export const jsonResponse = (status, body, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

export const APNS_TOKEN = 'ab'.repeat(32);
export const FCM_TOKEN = 'f'.repeat(40) + ':' + 'A'.repeat(30);

export const appleBody = (extra = {}) => ({
  token: APNS_TOKEN,
  environment: 'production',
  topic: 'com.lanteacorp.kingfisher',
  mode: 'private_alert',
  server_device_id: 'dev-1',
  delivery_id: 'del-1',
  collapse_id: 'del-1',
  server_id: 'srv-1',
  profile_id: 'prof-1',
  ...extra,
});

export const fcmBody = (extra = {}) => ({
  token: FCM_TOKEN,
  mode: 'private_alert',
  server_device_id: 'dev-1',
  delivery_id: 'del-1',
  collapse_id: 'del-1',
  server_id: 'srv-1',
  profile_id: 'prof-1',
  ...extra,
});
