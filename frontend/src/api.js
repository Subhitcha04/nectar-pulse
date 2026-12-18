// Tiny fetch wrapper. Tokens live in sessionStorage (cleared when the tab closes).
// PITFALL: access tokens last 15 min. On a 401 we refresh ONCE and replay the request; a second 401 logs the user out.
const K = "np_tokens";
export const tokens = {
  get: () => { try { return JSON.parse(sessionStorage.getItem(K)); } catch { return null; } },
  set: (t) => sessionStorage.setItem(K, JSON.stringify(t)),
  clear: () => sessionStorage.removeItem(K),
};

export class ApiError extends Error {
  constructor(status, code, message, details) { super(message); this.status = status; this.code = code; this.details = details || {}; }
}

async function raw(path, opts = {}) {
  const t = tokens.get();
  // opts.file: send a File as the raw body (CSV upload). Everything else is JSON.
  const headers = { "Content-Type": opts.file ? "text/csv" : "application/json", ...(t ? { Authorization: `Bearer ${t.access_token}` } : {}) };
  const { file, ...rest } = opts;
  return fetch(`/api${path}`, { ...rest, headers, body: file ?? (opts.body ? JSON.stringify(opts.body) : undefined) });
}

let refreshing = null;
async function refresh() {
  const t = tokens.get();
  if (!t) return false;
  refreshing ??= fetch("/api/auth/refresh", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ refresh_token: t.refresh_token }) })
    .then(async (r) => { if (!r.ok) return false; tokens.set(await r.json()); return true; })
    .catch(() => false)
    .finally(() => { refreshing = null; });
  return refreshing;
}

export async function api(path, opts) {
  let r = await raw(path, opts);
  if (r.status === 401 && !path.startsWith("/auth/") && (await refresh())) r = await raw(path, opts);
  if (r.status === 401 && !path.startsWith("/auth/")) { tokens.clear(); window.dispatchEvent(new Event("np-logout")); }
  const body = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) {
    const e = body?.error || {};
    throw new ApiError(r.status, e.code || "ERROR", e.message || `Request failed (${r.status})`, e.details);
  }
  return body;
}

export async function login(email, password) {
  const r = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password }) });
  const b = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, b?.error?.code, b?.error?.message || "Login failed");
  tokens.set(b);
}