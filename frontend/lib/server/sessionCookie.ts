// Server-only: the session cookie that names a person to the keyed routes'
// limiter (lib/server/clientLimit.ts). It is 16 random bytes, base64url
// encoded, set when a request carries none, or a malformed one: by the
// request proxy (proxy.ts) on a page's document response, and by the RPC
// route (`withSession`, below) on its own. The route is the fallback for a
// document the edge answers `304 Not Modified`, which drops the proxy's
// `set-cookie`: a returning visitor whose cookie lapsed revalidates the page
// with its ETag and gets no cookie from it. Until the first route response
// lands, that visitor's calls share the address's person bucket. The cookie
// lives 24 hours and is not refreshed on use; a tab left open past that is
// handed a new one by its next route call. It is not signed, and the routes
// check its shape only: anyone can get one by fetching a page or calling the
// route (or make one up), so it buys
// fairness inside a room, never a bound. It holds no wallet or user data, and
// is never logged or sent upstream.

import { NextResponse } from "next/server";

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

// `res` with a fresh session cookie set when `req` carries no well-formed one,
// else `res` itself. A page load's first calls go out together, so each may
// be handed a different id; the browser keeps the last, and every later call
// carries it. A response it sets one on is marked `private, no-store`: a
// shared cache storing it would hand one id to every caller.
export function withSession(req: Request, res: Response): Response {
  if (sessionId(req) !== null) return res;
  const out = new NextResponse(res.body, res);
  out.cookies.set(SESSION_COOKIE, newSessionId(), SESSION_COOKIE_OPTIONS);
  out.headers.set("cache-control", "private, no-store");
  return out;
}
