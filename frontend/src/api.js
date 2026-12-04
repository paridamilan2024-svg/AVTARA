// Production builds should set VITE_API_BASE (e.g. https://api.avtara.ai)
// and optionally VITE_ALLOWED_API_ORIGINS (comma-separated HTTPS origins).
const CONFIGURED_API_BASE = (import.meta.env.VITE_API_BASE || '').trim().replace(/\/+$/, '');
const DEFAULT_REMOTE_API = CONFIGURED_API_BASE;
const DEFAULT_ORG_ID = '00000000-0000-0000-0000-000000000001';

function buildTrustedOrigins() {
  const set = new Set();
  if (typeof window !== 'undefined' && window.location?.origin) {
    set.add(window.location.origin);
  }
  const addOrigin = (raw) => {
    try {
      if (!raw) return;
      const u = new URL(raw);
      if (u.protocol === 'https:' || u.hostname === 'localhost' || u.hostname === '127.0.0.1') {
        set.add(u.origin);
      }
    } catch {
      // ignore invalid URL
    }
  };
  addOrigin(DEFAULT_REMOTE_API);
  const extra = (import.meta.env.VITE_ALLOWED_API_ORIGINS || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  extra.forEach(addOrigin);
  return set;
}

export function isTrustedBackendUrl(rawUrl) {
  const clean = (rawUrl || '').trim().replace(/\/+$/, '');
  if (!clean) return true; // same-origin relative requests
  let parsed;
  try {
    parsed = new URL(clean);
  } catch {
    return false;
  }
  // Always allow local development loopback
  if (
    (parsed.protocol === 'http:' || parsed.protocol === 'https:') &&
    (parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1')
  ) {
    return true;
  }
  // Remote backends must be HTTPS and explicitly in the trusted origin allow-list
  if (parsed.protocol !== 'https:') return false;
  return buildTrustedOrigins().has(parsed.origin);
}

export function getApiBase() {
  if (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1') {
    return '';
  }
  const saved = (localStorage.getItem('avtara_api_base') || '').trim().replace(/\/+$/, '');
  if (saved && isTrustedBackendUrl(saved)) {
    return saved;
  }
  if (saved) {
    // Discard untrusted or stale origin immediately so tokens are never sent to it
    localStorage.removeItem('avtara_api_base');
  }
  if (!DEFAULT_REMOTE_API && import.meta.env.PROD) {
    if (typeof window !== 'undefined' && window.location?.protocol === 'https:') {
      return '';
    }
    throw new Error('Production build missing VITE_API_BASE. Configure a stable HTTPS API origin.');
  }
  return DEFAULT_REMOTE_API;
}

export function setApiBase(url) {
  const clean = (url || '').trim().replace(/\/+$/, '');
  if (!isTrustedBackendUrl(clean)) {
    throw new Error(
      'Untrusted backend URL rejected. Only localhost, same-origin, or explicitly allow-listed HTTPS origins are permitted.'
    );
  }
  const prev = getApiBase();
  if (clean) localStorage.setItem('avtara_api_base', clean);
  else localStorage.removeItem('avtara_api_base');

  // Never send a bearer token issued by one backend origin to a different origin
  if (prev !== clean) {
    clearSession();
  }
}

export function getToken() {
  return localStorage.getItem('avtara_jwt') || '';
}

export function getOrgId() {
  return localStorage.getItem('avtara_org_id') || DEFAULT_ORG_ID;
}

export function saveSession({ token, org_id, email }) {
  if (token) localStorage.setItem('avtara_jwt', token);
  if (org_id) localStorage.setItem('avtara_org_id', org_id);
  if (email) localStorage.setItem('avtara_user_email', email);
}

export function clearSession() {
  ['avtara_jwt', 'avtara_org_id', 'avtara_user_email'].forEach((k) => localStorage.removeItem(k));
}

export async function apiFetch(path, options = {}) {
  const base = getApiBase();
  if (base && !isTrustedBackendUrl(base)) {
    throw new Error('Blocked request to untrusted backend origin.');
  }
  const url = `${base}${path}`;
  const orgHeader = options.headers && 'X-Org-Id' in options.headers ? options.headers['X-Org-Id'] : getOrgId();
  const headers = {
    'Content-Type': 'application/json',
    ...(orgHeader ? { 'X-Org-Id': orgHeader } : {}),
    ...(options.headers || {}),
  };
  if (!orgHeader) delete headers['X-Org-Id'];
  const token = getToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  const res = await fetch(url, {
    ...options,
    headers,
  });

  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { raw: text };
  }

  if (!res.ok) {
    const msg = data.detail || data.error || data.message || `Request failed (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}
