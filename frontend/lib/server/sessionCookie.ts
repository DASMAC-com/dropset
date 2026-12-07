// Server-only: the session cookie that names a person to the keyed routes'
// limiter (lib/server/clientLimit.ts). It is 16 random bytes, base64url
// encoded, set by the request proxy (proxy.ts) on a page's document response
// when the request carries none, or a malformed one. It lives 24 hours and is
// not refreshed on use, so a tab left open past that falls back to its
// address's shared person bucket until its next page load. It is not signed,
// and the routes check its shape only: anyone can get one by fetching a page,
// so it buys fairness inside a room, never a bound. It holds no wallet or user
// data, and is never logged or sent upstream.

export const SESSION_COOKIE = "ds_session";
export const SESSION_MAX_AGE_SECS = 24 * 60 * 60;

// 16 bytes in unpadded base64url are 22 characters.
const SESSION_SHAPE = /^[A-Za-z0-9_-]{22}$/;
const SESSION_BYTES = 16;

export const isSessionId = (value: string): boolean =>
  SESSION_SHAPE.test(value);

// A fresh session id.
export function newSessionId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(SESSION_BYTES));
  return Buffer.from(bytes).toString("base64url");
}

// The request's session id, or null when it carries none or a malformed one.
// The first `ds_session` pair in the Cookie header is the one read.
export function sessionId(req: Request): string | null {
  const header = req.headers.get("cookie");
  if (!header) return null;
  for (const pair of header.split(";")) {
    const eq = pair.indexOf("=");
    if (eq < 0 || pair.slice(0, eq).trim() !== SESSION_COOKIE) continue;
    const value = pair.slice(eq + 1).trim();
    return isSessionId(value) ? value : null;
  }
  return null;
}

// The attributes the cookie is set with.
export const SESSION_COOKIE_OPTIONS = {
  httpOnly: true,
  secure: true,
  sameSite: "strict",
  path: "/",
  maxAge: SESSION_MAX_AGE_SECS,
} as const;
