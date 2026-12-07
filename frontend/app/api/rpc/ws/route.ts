import { upgradeWebSocket } from "@vercel/functions";
import {
  RELAY_MESSAGE_MAX_BYTES,
  type RelaySocket,
  relayRpc,
} from "@/lib/server/rpcRelay";

// The keyed websocket relay; see lib/server/rpcRelay.ts. Node, not edge: the
// socket slots live in the instance's memory, and the upgrade needs Node's
// socket. Next.js has no upgrade API, so the upgrade is Vercel's
// (`upgradeWebSocket`, which needs Fluid compute); under `next dev` or
// `next start` it is unavailable and the route answers 503.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
// The socket closes when the function reaches its maximum duration, and the
// relay closes it itself a little before (RPC_RELAY_LIFETIME_MS); the market
// feed and the trades tape re-subscribe on a fresh socket. 300 s is the
// ceiling on every plan (Pro allows up to 800).
export const maxDuration = 300;

export const GET = (req: Request): Promise<Response> =>
  relayRpc(req, {
    upgrade: (handler) =>
      upgradeWebSocket((ws) => handler(ws as unknown as RelaySocket), {
        maxPayload: RELAY_MESSAGE_MAX_BYTES,
      }),
  });
