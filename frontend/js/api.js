export class ApiError extends Error {
  constructor(message, status, data = null) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

function csrfToken() {
  const m = document.cookie.match(/(?:^|; )csrf_token=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

/**
 * api(path, query)                       -> GET with query parameters
 * api(path, { method, body })            -> POST/PUT/DELETE with a JSON body (adds the CSRF header)
 */
export async function api(path, options) {
  let url = path;
  const init = { headers: { Accept: "application/json" }, credentials: "same-origin" };
  if (options && options.method) {
    init.method = options.method;
    init.headers["Content-Type"] = "application/json";
    init.headers["X-CSRF-Token"] = csrfToken();
    if (options.body !== undefined) init.body = JSON.stringify(options.body);
  } else if (options) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(options)) {
      if (v !== undefined && v !== null && v !== "") qs.set(k, v);
    }
    const s = qs.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch {
    throw new ApiError("Can't reach the server. Check your connection.", 0);
  }
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    let data = null;
    try { data = await res.json(); msg = data.error || msg; } catch { /* not JSON */ }
    if (res.status === 429) msg = "Too many requests. Please wait a moment.";
    throw new ApiError(msg, res.status, data);
  }
  return res.json();
}
