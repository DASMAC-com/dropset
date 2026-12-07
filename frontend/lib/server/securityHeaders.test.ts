// cspell:word publicnode
import { describe, expect, it } from "vitest";

import {
  CONNECTOR_FRAMES,
  CONNECTOR_SOURCES,
  connectSources,
  securityHeaders,
} from "./securityHeaders";

const header = (headers: { key: string; value: string }[], key: string) =>
  headers.find((h) => h.key === key)?.value;

describe("security headers", () => {
  it("enforces framing, sniffing and referrer policy", () => {
    const headers = securityHeaders({}, { dev: false });
    expect(header(headers, "Content-Security-Policy")).toContain(
      "frame-ancestors 'none'",
    );
    expect(header(headers, "X-Frame-Options")).toBe("DENY");
    expect(header(headers, "X-Content-Type-Options")).toBe("nosniff");
    expect(header(headers, "Referrer-Policy")).toBe(
      "strict-origin-when-cross-origin",
    );
  });

  it("allows eval only in dev", () => {
    const policy = (dev: boolean) =>
      header(securityHeaders({}, { dev }), "Content-Security-Policy");
    expect(policy(true)).toContain("'unsafe-eval'");
    expect(policy(false)).not.toContain("'unsafe-eval'");
  });

  it("enforces the source allowlist, with nothing left report-only", () => {
    const headers = securityHeaders({}, { dev: false });
    const policy = header(headers, "Content-Security-Policy");
    expect(policy).toContain("default-src 'self'");
    expect(policy).toContain("object-src 'none'");
    expect(policy).toContain("base-uri 'self'");
    expect(policy).toContain("form-action 'self'");
    expect(header(headers, "Content-Security-Policy-Report-Only")).toBe(
      undefined,
    );
  });

  it("widens no network source past one origin but the two documented ones", () => {
    const policy = header(
      securityHeaders({}, { dev: false }),
      "Content-Security-Policy",
    );
    expect(policy).toBeDefined();
    // img-src https: (issuer icon hosts) and MWA's per-session loopback port.
    const exceptions = new Set([
      "img-src https:",
      "connect-src ws://localhost:*",
    ]);
    const wide: string[] = [];
    for (const directive of policy?.split("; ") ?? []) {
      const [name, ...sources] = directive.split(" ");
      for (const source of sources)
        if (source.includes("*") || /^(https?|wss?):$/.test(source))
          wide.push(`${name} ${source}`);
    }
    expect(new Set(wide)).toEqual(exceptions);
  });

  it("lists the RPC, WS and API origins, never the keyed provider", () => {
    const sources = connectSources({
      NEXT_PUBLIC_RPC_URL: "https://solana-rpc.publicnode.com",
      NEXT_PUBLIC_WS_URL: "wss://solana-rpc.publicnode.com",
      RPC_PROVIDER_URL: "https://mainnet.helius-rpc.com/?api-key=secret-key",
      RPC_PROVIDER_WS_URL: "wss://mainnet.helius-rpc.com/?api-key=secret-key",
      NEXT_PUBLIC_DFLOW_QUOTE_URL: "/api/dflow/quote",
    });
    expect(sources).toEqual([
      "https://solana-rpc.publicnode.com",
      "wss://solana-rpc.publicnode.com",
      "https://dev-quote-api.dflow.net",
      "https://lite-api.jup.ag",
    ]);
    expect(sources.join(" ")).not.toContain("helius");
  });

  it("names the site's own socket origin only while the relay is on", () => {
    const env = {
      RPC_PROVIDER_URL: "https://mainnet.helius-rpc.com/?api-key=secret-key",
      RPC_PROVIDER_WS_URL: "wss://mainnet.helius-rpc.com/?api-key=secret-key",
      RPC_PROVIDER_ORIGIN: "https://dropset.test",
    };
    expect(connectSources(env)).not.toContain("wss://dropset.test");
    const on = connectSources({ ...env, RPC_RELAY: "1" });
    expect(on).toContain("wss://dropset.test");
    expect(on.join(" ")).not.toContain("helius");
  });

  it("puts every endpoint and connector source in the policy", () => {
    const env = { NEXT_PUBLIC_RPC_URL: "https://rpc.test" };
    const policy = header(
      securityHeaders(env, { dev: false }),
      "Content-Security-Policy",
    );
    expect(policy).toContain(
      `connect-src 'self' ${[...connectSources(env), ...CONNECTOR_SOURCES].join(" ")}`,
    );
    expect(policy).toContain(`frame-src ${CONNECTOR_FRAMES.join(" ")}`);
    // The SDK-read origins, pinned so dropping one fails here.
    for (const source of [
      "wss://mm-sdk-relay.api.cx.metamask.io",
      "https://mm-sdk-analytics.api.cx.metamask.io",
      "https://fwd.metamask.io",
    ])
      expect(policy).toContain(source);
  });

  it("keeps a local validator's port", () => {
    expect(
      connectSources({
        NEXT_PUBLIC_RPC_URL: "http://127.0.0.1:8899",
        NEXT_PUBLIC_WS_URL: "ws://127.0.0.1:8900",
      }).slice(0, 2),
    ).toEqual(["http://127.0.0.1:8899", "ws://127.0.0.1:8900"]);
  });
});
