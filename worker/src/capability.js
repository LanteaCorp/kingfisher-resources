import { loadConfig, normalizePem } from './config.js';
import { RelayError } from './http.js';
import { decodeJwt, importEcPrivate, importEcPublic, signJwt, verifyEs256 } from './jwt.js';

export const SCOPE_PUSH = 'push';
export const SCOPE_MANAGE = 'manage';

const privateKeys = new Map();
const publicKeySets = new Map();

async function signingKey(env) {
  const pem = normalizePem(env.CAPABILITY_SIGNING_PRIVATE_KEY_PEM);
  if (!privateKeys.has(pem)) privateKeys.set(pem, importEcPrivate(pem));
  return privateKeys.get(pem);
}

async function verifyKey(env, kid) {
  const raw = env.CAPABILITY_VERIFY_KEYS_JSON || '';
  if (!publicKeySets.has(raw)) {
    let parsed = {};
    try {
      parsed = JSON.parse(raw);
    } catch {
      parsed = {};
    }
    publicKeySets.set(raw, parsed);
  }
  const pem = publicKeySets.get(raw)[kid];
  if (typeof pem !== 'string') return null;
  const cacheKey = `${raw}\0${kid}`;
  if (!publicKeySets.has(cacheKey)) publicKeySets.set(cacheKey, importEcPublic(pem));
  return publicKeySets.get(cacheKey);
}

export async function checkCapabilityKeys(env) {
  const minted = await mintCapability(env, { deploymentId: 'readyz', generation: 1 });
  await verifyCapability(env, minted.token, { scope: SCOPE_PUSH });
}

export async function mintCapability(env, { deploymentId, generation, now = Date.now() }) {
  const cfg = loadConfig(env);
  const iat = Math.floor(now / 1000);
  const exp = iat + cfg.ttl;
  const claims = {
    iss: cfg.issuer,
    aud: cfg.audience,
    sub: deploymentId,
    scopes: [SCOPE_PUSH, SCOPE_MANAGE],
    gen: generation,
    iat,
    exp,
    jti: crypto.randomUUID(),
  };
  const token = await signJwt(await signingKey(env), 'ES256', { kid: cfg.keyId }, claims);
  return { token, claims, expiresAt: new Date(exp * 1000).toISOString().replace(/\.\d+Z$/, 'Z') };
}

export function credentialResponse(requestId, deploymentId, minted, cfg) {
  return {
    request_id: requestId,
    deployment_id: deploymentId,
    api_key: minted.token,
    key_prefix: `kf_${deploymentId.slice(0, 8)}`,
    apns_topics: cfg.topics,
    expires_at: minted.expiresAt,
  };
}

export function bearerToken(request) {
  const header = request.headers.get('authorization') || '';
  const match = /^Bearer\s+(\S+)$/i.exec(header);
  if (!match) throw new RelayError(401, 'invalid_token', 'Missing or malformed bearer capability');
  return match[1];
}

export async function verifyCapability(env, token, { scope, allowGrace = false, now = Date.now() }) {
  const cfg = loadConfig(env);
  const invalid = () => new RelayError(401, 'invalid_token', 'Capability is not valid');
  const decoded = decodeJwt(token);
  if (!decoded || decoded.header.alg !== 'ES256' || typeof decoded.header.kid !== 'string') throw invalid();
  const key = await verifyKey(env, decoded.header.kid);
  if (!key) throw invalid();
  let valid = false;
  try {
    valid = await verifyEs256(key, decoded);
  } catch {
    valid = false;
  }
  if (!valid) throw invalid();
  const { claims } = decoded;
  if (
    claims.iss !== cfg.issuer ||
    claims.aud !== cfg.audience ||
    typeof claims.sub !== 'string' ||
    !claims.sub ||
    !Number.isInteger(claims.gen) ||
    !Number.isFinite(claims.exp) ||
    !Array.isArray(claims.scopes)
  ) {
    throw invalid();
  }
  if (!claims.scopes.includes(scope)) {
    throw new RelayError(403, 'insufficient_scope', 'Capability does not grant this operation');
  }
  const nowSeconds = Math.floor(now / 1000);
  if (claims.exp <= nowSeconds) {
    if (!allowGrace) throw new RelayError(401, 'token_expired', 'Capability has expired');
    if (nowSeconds >= claims.exp + cfg.grace) return { ...claims, beyondGrace: true };
  }
  return claims;
}
