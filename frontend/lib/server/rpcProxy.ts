// Server-only: the keyed RPC route, `POST /api/rpc` (app/api/rpc/route.ts).
// The provider's URL carries its key, so the browser posts here on its own
// origin and the handler forwards to the URL held in a server-only variable
// (`rpcProvider` in lib/server/apiProxy.ts). Each check below runs before the
// next, and the provider's URL is read only once every one has passed.

import { RPC_PROXY_READ_LIMIT, RPC_PROXY_SEND_LIMIT } from "../data/timings";
import { RPC_PROXY_METHODS, RPC_SEND_METHOD } from "../rpcMethods";
import {
  type Env,
  fail,
  type RpcProvider,
  relay,
  rpcProvider,
  unreachable,
} from "./apiProxy";
import { type ClientLimiter, clientLimiter } from "./clientLimit";
import { withSession } from "./sessionCookie";

// One JSON-RPC call is a few hundred bytes; a `sendTransaction` carries at
// most a 1232-byte transaction, base64 encoded. Anything near this is not the
// app's.
export const RPC_BODY_MAX_BYTES = 64 * 1024;

export type RpcLimiters = { reads: ClientLimiter; sends: ClientLimiter };

// The route's buckets, per server instance (see lib/server/clientLimit.ts).
export const RPC_LIMITERS: RpcLimiters = {
  reads: clientLimiter(RPC_PROXY_READ_LIMIT),
  sends: clientLimiter(RPC_PROXY_SEND_LIMIT),
};

// The body as text, null once it passes `max` bytes, or "unreadable" when
// the stream fails (the caller went away mid-body). Read incrementally, so a
// body sent without a length (or with a false one) is cut off at the cap
// rather than buffered whole.
async function readCapped(
  req: Request,
  max: number,
): Promise<string | null | "unreadable"> {
  const declared = Number(req.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > max) return null;
  if (!req.body) return "";
  const reader = req.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > max) {
        await reader.cancel().catch(() => {});
        return null;
      }
      chunks.push(value);
    }
  } catch {
    return "unreadable";
  }
  return new TextDecoder().decode(Buffer.concat(chunks));
}

type RpcCall = { method: string; id: unknown; body: object };

// One JSON-RPC call object, or why it is refused. A batch (an array) is
// refused: each method in it would need its own allowlist and bucket check.
function parseCall(text: string): RpcCall | string {
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    return "Body is not JSON";
  }
  if (Array.isArray(body)) return "Batch requests are not proxied";
  if (typeof body !== "object" || body === null) {
    return "Body is not a JSON-RPC call";
  }
  const { method, id } = body as { method?: unknown; id?: unknown };
  if (typeof method !== "string") return "Body names no method";
  return { method, id: id ?? null, body };
}

const JSON_TYPE = /^application\/json\b/i;

// Forward one JSON-RPC call to the keyed provider, after the checks in order:
// POST only (405); a cross-site browser request refused (403), as `forward`
// in lib/server/apiProxy.ts does; a JSON content type (415), which an old
// browser's cross-site form-style post cannot send without a preflight; a
// body of at most `RPC_BODY_MAX_BYTES` (413) holding one call (400); a method
// on `RPC_PROXY_METHODS`, else a JSON-RPC "method not found" in a 200, the
// shape the browser's RPC client reads as a call's own error; the caller's
// person and room buckets for that method (429 with `retry-after`, see
// lib/server/clientLimit.ts). Only then is the provider
// read and the call sent upstream, with the site's `Origin` and the caller's
// abort signal. What goes upstream is the parsed call re-serialized, never
// the caller's raw text: a body naming `method` twice is judged on the key
// `JSON.parse` keeps, and a provider reading the other one would otherwise
// run a method off the list. The provider's answer passes through as `relay`
// shapes it, so its 429 or 403 reaches the browser's breaker as itself. A
// provider that is not configured is a 500, and one that cannot be reached a
// 502; neither names its URL. Whatever the answer, a caller without a
// well-formed session cookie is handed one (`withSession`): the fallback for a
// page whose document came back without it. No answer here is cacheable.
export async function forwardRpc(
  req: Request,
  opts: { env?: Env; limiters?: RpcLimiters } = {},
): Promise<Response> {
  return withSession(req, await answerRpc(req, opts));
}

async function answerRpc(
  req: Request,
  {
    env = process.env,
    limiters = RPC_LIMITERS,
  }: { env?: Env; limiters?: RpcLimiters },
): Promise<Response> {
  if (req.method !== "POST") {
    return fail(405, "Only POST is proxied", { allow: "POST" });
  }
  const site = req.headers.get("sec-fetch-site");
  if (site !== null && site !== "same-origin") {
    return fail(403, "Cross-site requests are not proxied");
  }
  if (!JSON_TYPE.test(req.headers.get("content-type") ?? "")) {
    return fail(415, "Only application/json is proxied");
  }

  const text = await readCapped(req, RPC_BODY_MAX_BYTES);
  if (text === null) {
    return fail(413, `Body exceeds ${RPC_BODY_MAX_BYTES} bytes`);
  }
  if (text === "unreadable") return fail(400, "Body could not be read");
  const call = parseCall(text);
  if (typeof call === "string") return fail(400, call);

  if (!RPC_PROXY_METHODS.has(call.method)) {
    return Response.json(
      {
        jsonrpc: "2.0",
        id: call.id,
        error: { code: -32601, message: "Method not found" },
      },
      { headers: { "x-content-type-options": "nosniff" } },
    );
  }

  const bucket =
    call.method === RPC_SEND_METHOD ? limiters.sends : limiters.reads;
  const wait = bucket.take(req);
  if (wait !== null) {
    return fail(429, `Too many requests; retry in ${wait}s`, {
      "retry-after": String(wait),
    });
  }

  let provider: RpcProvider | null;
  try {
    provider = rpcProvider(env);
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : String(e));
  }
  if (provider === null) {
    return fail(500, "The keyed RPC provider is not configured");
  }

  // A redirect is refused rather than followed: the key rides the URL, and a
  // JSON-RPC endpoint never redirects a call.
  let res: Response;
  try {
    res = await fetch(provider.url, {
      method: "POST",
      headers: {
        accept: "application/json",
        "content-type": "application/json",
        origin: provider.origin,
      },
      body: JSON.stringify(call.body),
      redirect: "error",
      signal: req.signal,
    });
  } catch {
    return unreachable(provider.url.hostname);
  }
  return relay(res, provider.url.hostname);
}
