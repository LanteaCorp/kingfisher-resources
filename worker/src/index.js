import { bearerToken, checkCapabilityKeys, credentialResponse, mintCapability, SCOPE_MANAGE, SCOPE_PUSH, verifyCapability } from './capability.js';
import { loadConfig, missingApns, missingCore, missingFcm } from './config.js';
import { RelayError, constantTimeEqual, errorResponse, json, okResponse } from './http.js';

export { DeploymentDO } from './deployment.js';
export { ProviderTokensDO } from './provider_tokens.js';

const MAX_BODY = 16 * 1024;

async function readBody(request) {
  const text = await request.text();
  if (text.length > MAX_BODY) throw new RelayError(413, 'payload_too_large', 'Request body is too large');
  return text;
}

function deploymentStub(env, deploymentId) {
  return env.DEPLOYMENT.get(env.DEPLOYMENT.idFromName(deploymentId));
}

function forward(env, deploymentId, op, request, requestId, bodyText, claims) {
  const headers = { 'x-request-id': requestId, 'x-deployment-id': deploymentId };
  if (claims) headers['x-capability-claims'] = JSON.stringify({ sub: claims.sub, gen: claims.gen, beyondGrace: claims.beyondGrace === true });
  const key = request.headers.get('idempotency-key');
  if (key) headers['idempotency-key'] = key;
  return deploymentStub(env, deploymentId).fetch(
    new Request(`https://deployment${op}`, { method: 'POST', headers, body: bodyText }),
  );
}

async function readiness(env) {
  const missing = [...missingCore(env), ...missingApns(env)];
  if (missing.length === 0) {
    try {
      await checkCapabilityKeys(env);
    } catch {
      missing.push('CAPABILITY_KEYS_INVALID');
    }
  }
  const providers = { apns: missingApns(env).length === 0, fcm: missingFcm(env).length === 0 };
  if (missing.length > 0) {
    console.error('not_ready', missing.join(','));
    return json(503, { status: 'not_ready', ...providers });
  }
  return json(200, { status: 'ready', ...providers });
}

async function register(request, env, requestId) {
  const missing = missingCore(env);
  if (missing.length > 0) throw new RelayError(503, 'not_configured', 'Relay is not configured');
  if (env.REGISTER_LIMITER) {
    const ip = request.headers.get('cf-connecting-ip') || 'unknown';
    const { success } = await env.REGISTER_LIMITER.limit({ key: ip });
    if (!success) {
      throw new RelayError(429, 'ingress_rate_limited', 'Too many registrations', { headers: { 'retry-after': '60' } });
    }
  }
  await readBody(request);
  const deploymentId = crypto.randomUUID();
  const minted = await mintCapability(env, { deploymentId, generation: 1 });
  return okResponse(200, credentialResponse(requestId, deploymentId, minted, loadConfig(env)), requestId);
}

async function adminRevoke(request, env, requestId) {
  if (!env.ADMIN_TOKEN) throw new RelayError(503, 'not_configured', 'Admin access is not configured');
  const match = /^Bearer\s+(\S+)$/i.exec(request.headers.get('authorization') || '');
  if (!match || !(await constantTimeEqual(match[1], env.ADMIN_TOKEN))) {
    throw new RelayError(401, 'invalid_token', 'Admin token is not valid');
  }
  let body;
  try {
    body = JSON.parse(await readBody(request));
  } catch {
    throw new RelayError(400, 'invalid_json', 'Request body must be valid JSON');
  }
  const id = body && body.deployment_id;
  if (typeof id !== 'string' || id.length < 1 || id.length > 128) {
    throw new RelayError(400, 'invalid_field', 'invalid field: deployment_id');
  }
  return forward(env, id, '/admin-revoke', request, requestId, '{}', null);
}

async function handle(request, env, requestId) {
  const url = new URL(request.url);
  if (url.protocol !== 'https:') throw new RelayError(403, 'https_required', 'HTTPS is required');
  const route = `${request.method} ${url.pathname}`;
  switch (route) {
    case 'GET /healthz':
      return json(200, { status: 'ok' });
    case 'GET /readyz':
      return readiness(env);
    case 'POST /v1/deployments/register':
      return register(request, env, requestId);
    case 'POST /v1/admin/deployments/revoke':
      return adminRevoke(request, env, requestId);
    case 'POST /v1/deployments/renew':
    case 'POST /v1/deployments/rotate':
    case 'POST /v1/deployments/revoke': {
      const op = url.pathname.slice('/v1/deployments'.length);
      const claims = await verifyCapability(env, bearerToken(request), { scope: SCOPE_MANAGE, allowGrace: op !== '/rotate' });
      return forward(env, claims.sub, op, request, requestId, await readBody(request), claims);
    }
    case 'POST /v1/apple/send':
    case 'POST /v1/fcm/send': {
      const claims = await verifyCapability(env, bearerToken(request), { scope: SCOPE_PUSH });
      const op = url.pathname === '/v1/apple/send' ? '/apple/send' : '/fcm/send';
      return forward(env, claims.sub, op, request, requestId, await readBody(request), claims);
    }
    default:
      throw new RelayError(404, 'not_found', 'Not found');
  }
}

export default {
  async fetch(request, env) {
    const requestId = crypto.randomUUID();
    try {
      return await handle(request, env, requestId);
    } catch (err) {
      if (err instanceof RelayError) return errorResponse(err, requestId);
      console.error('relay_error', requestId, err && err.name);
      return errorResponse(new RelayError(500, 'internal_error', 'Internal error'), requestId);
    }
  },
};
