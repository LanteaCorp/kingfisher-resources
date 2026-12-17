const positiveInt = (value, fallback) => {
  const n = Number.parseInt(value, 10);
  return Number.isFinite(n) && n > 0 ? n : fallback;
};

export function normalizePem(pem) {
  return String(pem || '').replace(/\\n/g, '\n').trim();
}

export function loadConfig(env) {
  const fcmProject = (env.FCM_PROJECT_ID || '').trim();
  return {
    issuer: env.CAPABILITY_ISSUER || 'https://push.lanteacorp.com',
    audience: env.CAPABILITY_AUDIENCE || 'kingfisher-push-relay',
    keyId: (env.CAPABILITY_SIGNING_KEY_ID || '').trim(),
    ttl: positiveInt(env.CAPABILITY_TTL_SECONDS, 2592000),
    grace: positiveInt(env.CAPABILITY_RENEW_GRACE_SECONDS, 604800),
    topics: (env.APNS_TOPICS || 'com.lanteacorp.kingfisher')
      .split(',')
      .map((t) => t.trim())
      .filter(Boolean),
    apnsUrls: {
      production: (env.APNS_PRODUCTION_URL || 'https://api.push.apple.com').replace(/\/+$/, ''),
      sandbox: (env.APNS_SANDBOX_URL || 'https://api.sandbox.push.apple.com').replace(/\/+$/, ''),
    },
    apnsExpiration: positiveInt(env.APNS_EXPIRATION_SECONDS, 86400),
    fcmProject,
    fcmSendUrl:
      env.FCM_SEND_URL || `https://fcm.googleapis.com/v1/projects/${fcmProject}/messages:send`,
    fcmTokenUrl: env.FCM_TOKEN_URL || 'https://oauth2.googleapis.com/token',
    fcmTtl: positiveInt(env.FCM_TTL_SECONDS, 86400),
    retention: positiveInt(env.IDEMPOTENCY_RETENTION_SECONDS, 86400),
  };
}

export function missingCore(env) {
  const missing = [];
  if (!env.CAPABILITY_SIGNING_KEY_ID) missing.push('CAPABILITY_SIGNING_KEY_ID');
  if (!env.CAPABILITY_SIGNING_PRIVATE_KEY_PEM) missing.push('CAPABILITY_SIGNING_PRIVATE_KEY_PEM');
  if (!env.CAPABILITY_VERIFY_KEYS_JSON) missing.push('CAPABILITY_VERIFY_KEYS_JSON');
  return missing;
}

export function missingApns(env) {
  return ['APNS_TEAM_ID', 'APNS_KEY_ID', 'APNS_PRIVATE_KEY_PEM'].filter((n) => !env[n]);
}

export function missingFcm(env) {
  return ['FCM_PROJECT_ID', 'FCM_CLIENT_EMAIL', 'FCM_PRIVATE_KEY_PEM'].filter((n) => !env[n]);
}
