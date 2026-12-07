import {
  type Env,
  fail,
  parsed,
  RPC_PROVIDER_ORIGIN_VAR,
  serverKey,
} from "./apiProxy";
import { CLOSE_NORMAL, type RelaySocket, text } from "./rpcRelay";

// The websocket upgrade spike, `GET /api/rpc/ws-spike`: proof that Vercel's
// `upgradeWebSocket` works on this project's production deploy, which nothing
// else can show (Next.js has no upgrade API, and only `main` deploys). No flag
// gates it: the change that turns the relay (lib/server/rpcRelay.ts) on
// deletes it. scripts/ws-spike-probe.mjs is its probe. It opens no upstream socket and
// reads no key: `RPC_PROVIDER_ORIGIN` is the site's own origin.

// The socket is closed this long after the upgrade whatever happens, and torn
// down `WS_SPIKE_TEARDOWN_MS` later if the peer has not answered the close.
export const WS_SPIKE_LIFETIME_MS = 10_000;
export const WS_SPIKE_TEARDOWN_MS = 2_000;
export const WS_SPIKE_MESSAGE_MAX_BYTES = 4 * 1024;

// A `ws` socket's `terminate`, which ends it without a close handshake.
export type SpikeSocket = RelaySocket & { terminate?: () => void };

export type SpikeDeps = {
  env?: Env;
  // Upgrades the request and runs `handler` on the socket; on Vercel,
  // `upgradeWebSocket` from @vercel/functions.
  upgrade: (handler: (socket: SpikeSocket) => void) => Promise<Response>;
  lifetimeMs?: number;
};

// The site's origin, or null when unset. Throws on an unresolved reference or
// a value that is not an http(s) URL, naming the variable, never the value.
const siteOrigin = (env: Env): string | null => {
  const raw = serverKey(RPC_PROVIDER_ORIGIN_VAR, env);
  if (raw === null) return null;
  return parsed(RPC_PROVIDER_ORIGIN_VAR, raw, ["https:", "http:"]).origin;
};

// Echo the first message back once, then close normally; close at the
// lifetime whatever happens, and terminate a socket whose peer never answers
// the close.
export function echoOnce(socket: SpikeSocket, lifetimeMs: number): void {
  const closeAt = setTimeout(
    () => socket.close(CLOSE_NORMAL, "Spike lifetime reached"),
    lifetimeMs,
  );
  const teardownAt = setTimeout(
    () => socket.terminate?.(),
    lifetimeMs + WS_SPIKE_TEARDOWN_MS,
  );
  let echoed = false;
  socket.on("message", (data) => {
    if (echoed) return;
    echoed = true;
    socket.send(text(data));
    socket.close(CLOSE_NORMAL, "Echoed");
  });
  socket.on("close", () => {
    clearTimeout(closeAt);
    clearTimeout(teardownAt);
  });
  // A socket error is followed by its close; the listener keeps it handled.
  socket.on("error", () => {});
}

// The checks, in order: the site's origin configured (500); GET only (405);
// the handshake's `Origin` the site's own (403). A runtime that cannot upgrade
// (`next dev`, `next start`) answers 503.
export async function wsSpike(
  req: Request,
  deps: SpikeDeps,
): Promise<Response> {
  let origin: string | null;
  try {
    origin = siteOrigin(deps.env ?? process.env);
  } catch (e) {
    return fail(500, e instanceof Error ? e.message : String(e));
  }
  if (origin === null) {
    return fail(500, `${RPC_PROVIDER_ORIGIN_VAR} is not set`);
  }
  if (req.method !== "GET") {
    return fail(405, "Only GET is upgraded", { allow: "GET" });
  }
  if (req.headers.get("origin") !== origin) {
    return fail(403, "Cross-site sockets are refused");
  }
  const lifetimeMs = deps.lifetimeMs ?? WS_SPIKE_LIFETIME_MS;
  try {
    return await deps.upgrade((socket) => echoOnce(socket, lifetimeMs));
  } catch {
    return fail(503, "Socket upgrade is unavailable here");
  }
}
