import { readdirSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { unstable_doesMiddlewareMatch } from "next/experimental/testing/server";
import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import {
  isSessionId,
  newSessionId,
  SESSION_COOKIE,
  SESSION_MAX_AGE_SECS,
  sessionId,
} from "./lib/server/sessionCookie";
import { config, proxy } from "./proxy";

const APP_DIR = join(__dirname, "app");

// Every page under app/, as the path it serves. A route group or dynamic
// segment would come out as its literal directory name; app/ has neither.
function pagePaths(dir = APP_DIR): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return pagePaths(path);
    if (!/^page\.(tsx|ts|jsx|js)$/.test(entry.name)) return [];
    const route = relative(APP_DIR, dir).split(sep).filter(Boolean);
    return [`/${route.join("/")}`];
  });
}

const matches = (url: string, cookies?: Record<string, string>) =>
  unstable_doesMiddlewareMatch({ config, url, cookies });

describe("the session proxy's matcher", () => {
  const pages = pagePaths();

  it("runs on every page path without a cookie", () => {
    expect(pages).toContain("/");
    expect(pages).toContain("/swap");
    for (const page of pages) expect(matches(page), page).toBe(true);
  });

  it("runs on a page path with a malformed cookie", () => {
    // The 23-character case holds a well-formed 22-character run, so it
    // passes only while Next anchors the matcher's value pattern.
    const malformed = ["short", `${"a".repeat(21)}!`, "a".repeat(23), ""];
    for (const page of pages) {
      for (const bad of malformed) {
        expect(matches(page, { [SESSION_COOKIE]: bad }), `${page} ${bad}`).toBe(
          true,
        );
      }
    }
  });

  it("runs whenever the limiter would read a repeated cookie as none", () => {
    // Next's matcher and `sessionId` need not read the same pair. A caller
    // the limiter reads as having none must still reach the proxy, or it
    // would stay on the shared bucket for good; the proxy running on one it
    // reads as well-formed is harmless, since `proxy` sets nothing then.
    const valid = newSessionId();
    for (const [first, second] of [
      ["short", valid],
      [valid, "short"],
    ]) {
      const header = `${SESSION_COOKIE}=${first}; ${SESSION_COOKIE}=${second}`;
      const proxyRuns = unstable_doesMiddlewareMatch({
        config,
        url: "/swap",
        headers: { cookie: header },
      });
      const limiterReads = sessionId(
        new Request("https://app.test/api/rpc", {
          headers: { cookie: header },
        }),
      );
      if (limiterReads === null) expect(proxyRuns, header).toBe(true);
      else {
        const req = new NextRequest("https://app.test/swap", {
          headers: { cookie: header },
        });
        expect(proxy(req).headers.get("set-cookie"), header).toBeNull();
      }
    }
  });

  it("skips a page path that already has a cookie", () => {
    for (const page of pages) {
      expect(matches(page, { [SESSION_COOKIE]: newSessionId() }), page).toBe(
        false,
      );
    }
  });

  it("skips the API routes, Next's assets and files", () => {
    for (const path of [
      "/api/rpc",
      "/api/dflow/quote",
      "/_next/static/chunks/main.js",
      "/favicon.ico",
      "/tokens/usdc.svg",
    ]) {
      expect(matches(path), path).toBe(false);
    }
  });
});

describe("proxy", () => {
  it("sets a fresh session cookie with its attributes", () => {
    const res = proxy(new NextRequest("https://app.test/swap"));
    const set = res.headers.get("set-cookie") ?? "";
    const value = res.cookies.get(SESSION_COOKIE)?.value ?? "";
    expect(isSessionId(value)).toBe(true);
    expect(value).toHaveLength(22);
    expect(set).toMatch(/HttpOnly/i);
    expect(set).toMatch(/Secure/i);
    expect(set).toMatch(/SameSite=Strict/i);
    expect(set).toMatch(/Path=\//);
    expect(set).toContain(`Max-Age=${SESSION_MAX_AGE_SECS}`);
  });

  it("keeps a well-formed cookie it is handed", () => {
    const req = new NextRequest("https://app.test/swap", {
      headers: { cookie: `${SESSION_COOKIE}=${newSessionId()}` },
    });
    expect(proxy(req).headers.get("set-cookie")).toBeNull();
  });

  it("mints a different id each time", () => {
    const ids = new Set(Array.from({ length: 100 }, newSessionId));
    expect(ids.size).toBe(100);
  });
});
