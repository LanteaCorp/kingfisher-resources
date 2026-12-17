import { RelayError } from './http.js';

const COMMON = ['token', 'mode', 'server_device_id', 'delivery_id', 'collapse_id', 'server_id', 'profile_id'];
const APPLE_FIELDS = [...COMMON, 'environment', 'topic'];
const APNS_TOKEN = /^[0-9a-fA-F]{64,512}$/;
const FCM_TOKEN = /^[A-Za-z0-9_:-]{64,512}$/;
const MODES = ['private_alert', 'background_wake'];

function invalid(name) {
  return new RelayError(400, 'invalid_field', `invalid field: ${name}`);
}

function parseObject(text) {
  let raw;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new RelayError(400, 'invalid_json', 'Request body must be valid JSON');
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new RelayError(400, 'invalid_json', 'Request body must be a JSON object');
  }
  return raw;
}

function text(raw, name, required, max = 128) {
  const value = raw[name];
  if (value === undefined || value === null) {
    if (required) throw invalid(name);
    return undefined;
  }
  if (typeof value !== 'string' || value.length === 0 || value.length > max || value.trim() !== value) {
    throw invalid(name);
  }
  return value;
}

function common(raw, allowed, tokenPattern) {
  for (const key of Object.keys(raw)) {
    if (!allowed.includes(key)) throw new RelayError(400, 'unexpected_field', `unexpected field: ${key}`);
  }
  const token = text(raw, 'token', true, 512);
  if (!tokenPattern.test(token)) throw invalid('token');
  const mode = text(raw, 'mode', true);
  if (!MODES.includes(mode)) throw invalid('mode');
  const collapse = text(raw, 'collapse_id', false, 64);
  if (collapse !== undefined && new TextEncoder().encode(collapse).length > 64) throw invalid('collapse_id');
  return {
    token,
    mode,
    server_device_id: text(raw, 'server_device_id', true),
    delivery_id: text(raw, 'delivery_id', true),
    collapse_id: collapse,
    server_id: text(raw, 'server_id', false),
    profile_id: text(raw, 'profile_id', false),
  };
}

export function validateApple(bodyText, cfg) {
  const raw = parseObject(bodyText);
  const base = common(raw, APPLE_FIELDS, APNS_TOKEN);
  const environment = text(raw, 'environment', true);
  if (environment !== 'production' && environment !== 'sandbox') throw invalid('environment');
  const topic = text(raw, 'topic', true, 255);
  if (!cfg.topics.includes(topic)) {
    throw new RelayError(403, 'topic_not_allowed', 'Topic is not allowed for this relay');
  }
  return { ...base, environment, topic };
}

export function validateFcm(bodyText) {
  return common(parseObject(bodyText), COMMON, FCM_TOKEN);
}

export function parseIdempotencyKey(request) {
  const key = request.headers.get('idempotency-key');
  if (!key || key.length > 255 || !/^[\x21-\x7e]+$/.test(key)) {
    throw new RelayError(400, 'missing_idempotency_key', 'A valid Idempotency-Key header is required');
  }
  return key;
}
