/**
 * The single door to the backend.
 *
 * Three things here are not optional, and the app cannot sign in without the
 * first of them:
 *
 *  1. CSRF. Every state-changing route on the server carries a double-submit
 *     check. The server sets `nsqg_csrf` in a cookie the page *can* read, and
 *     requires the same value echoed in a header. Another origin can neither
 *     read that cookie nor set the header, so it cannot forge the pair. Miss
 *     the header and every POST comes back 403 - including sign-in.
 *
 *  2. 401 is two different events. Anywhere else it means the session expired
 *     and the app should return to the sign-in screen. On the sign-in route
 *     itself it means the password was wrong, and swallowing the server's
 *     message there leaves the user staring at a button that appears to do
 *     nothing.
 *
 *  3. 429 carries a wait. The server rate-limits sign-in and sign-up and sends
 *     `Retry-After`; showing "try again in 15 minutes" is the difference
 *     between a user who waits and one who clicks eight more times and locks
 *     the account.
 */

export class AuthRequiredError extends Error {}
export class RateLimitedError extends Error {}

/** The CSRF token the server planted in a readable cookie. */
export function csrfToken() {
  const m = document.cookie.match(/(?:^|;\s*)nsqg_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

const AUTH_ROUTES = ['/api/auth/login', '/api/auth/signup'];
const isAuthRoute = (path) => AUTH_ROUTES.some((r) => path.startsWith(r));

export async function api(path, opts = {}) {
  const method = (opts.method || 'GET').toUpperCase();
  const headers = { ...(opts.headers || {}) };
  if (method !== 'GET' && method !== 'HEAD') headers['X-CSRF-Token'] = csrfToken();

  const res = await fetch(path, { credentials: 'same-origin', ...opts, headers });

  if (res.status === 429) {
    let detail = '';
    try {
      detail = (await res.json()).detail || '';
    } catch {
      /* the body is optional; the header below still tells us the wait */
    }
    const retry = res.headers.get('Retry-After');
    throw new RateLimitedError(
      detail || `Too many requests. Try again in ${retry ? `${retry}s` : 'a moment'}.`,
    );
  }

  if (res.status === 401) {
    let detail = 'Your session has expired. Please sign in again.';
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      /* keep the default */
    }
    // A wrong password is not an expired session, so it must not bounce the
    // user out of a form they are still filling in.
    if (isAuthRoute(path)) throw new Error(detail);
    throw new AuthRequiredError(detail);
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      /* non-JSON error body; the status text will do */
    }
    throw new Error(detail);
  }

  return res.status === 204 ? null : res.json();
}

export const post = (path, body) =>
  api(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });

/** Multipart upload. The browser sets its own Content-Type with the boundary. */
export const upload = (path, formData) => api(path, { method: 'POST', body: formData });
