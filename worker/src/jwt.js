const encoder = new TextEncoder();
const EC = { name: 'ECDSA', namedCurve: 'P-256' };
const ES256 = { name: 'ECDSA', hash: 'SHA-256' };
const RS256 = { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' };

export function b64url(bytes) {
  let s = '';
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function b64urlDecode(text) {
  const padded = text.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(text.length / 4) * 4, '=');
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
}

export function pemToDer(pem) {
  const body = String(pem)
    .replace(/\\n/g, '\n')
    .replace(/-----[^-]+-----/g, '')
    .replace(/\s+/g, '');
  return Uint8Array.from(atob(body), (c) => c.charCodeAt(0));
}

export const importEcPrivate = (pem) =>
  crypto.subtle.importKey('pkcs8', pemToDer(pem), EC, false, ['sign']);
export const importEcPublic = (pem) =>
  crypto.subtle.importKey('spki', pemToDer(pem), EC, false, ['verify']);
export const importRsaPrivate = (pem) =>
  crypto.subtle.importKey('pkcs8', pemToDer(pem), RS256, false, ['sign']);

export async function signJwt(key, alg, header, claims) {
  const head = b64url(encoder.encode(JSON.stringify({ alg, typ: 'JWT', ...header })));
  const body = b64url(encoder.encode(JSON.stringify(claims)));
  const input = `${head}.${body}`;
  const sig = await crypto.subtle.sign(alg === 'ES256' ? ES256 : RS256, key, encoder.encode(input));
  return `${input}.${b64url(new Uint8Array(sig))}`;
}

export function decodeJwt(token) {
  const parts = typeof token === 'string' ? token.split('.') : [];
  if (parts.length !== 3) return null;
  try {
    const header = JSON.parse(new TextDecoder().decode(b64urlDecode(parts[0])));
    const claims = JSON.parse(new TextDecoder().decode(b64urlDecode(parts[1])));
    if (!header || !claims || typeof header !== 'object' || typeof claims !== 'object') return null;
    return { header, claims, input: `${parts[0]}.${parts[1]}`, signature: b64urlDecode(parts[2]) };
  } catch {
    return null;
  }
}

export function verifyEs256(key, decoded) {
  return crypto.subtle.verify(ES256, key, decoded.signature, encoder.encode(decoded.input));
}
