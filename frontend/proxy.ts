// The request proxy (Next's middleware): sets the session cookie the keyed
// routes' limiter reads (lib/server/sessionCookie.ts) on a page's document
// response. It runs on page paths only, when the request carries no
// well-formed cookie. The document is where it belongs, since a page load
// fires many calls at once, before any API response could. The RPC route sets
// it too, as the fallback for a document the edge answers 304: the proxy runs
// on that request, but the 304 drops its `set-cookie`.

import { type NextRequest, NextResponse } from "next/server";
import {
  newSessionId,
  SESSION_COOKIE,
  SESSION_COOKIE_OPTIONS,
  sessionId,
} from "./lib/server/sessionCookie";

export function proxy(req: NextRequest): NextResponse {
  const res = NextResponse.next();
  // The matcher already skipped a well-formed cookie; this keeps the proxy
  // correct on its own, should the matcher drift.
  if (sessionId(req) === null) {
    res.cookies.set(SESSION_COOKIE, newSessionId(), SESSION_COOKIE_OPTIONS);
  }
  return res;
}

// Literals only: Next reads the matcher statically. Every path but the API
// routes, Next's own assets and a file (a dot in the last segment), and only
// when no `ds_session` cookie of the right shape (`SESSION_SHAPE`) is sent, so
// a malformed one is replaced.
export const config = {
  matcher: [
    {
      source: "/((?!api/|_next/|.*\\.[^/]*$).*)",
      missing: [
        { type: "cookie", key: "ds_session", value: "[A-Za-z0-9_-]{22}" },
      ],
    },
  ],
};
