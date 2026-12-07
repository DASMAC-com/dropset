import { upgradeWebSocket } from "@vercel/functions";
import type { RelaySocket } from "@/lib/server/rpcRelay";
import { WS_SPIKE_MESSAGE_MAX_BYTES, wsSpike } from "@/lib/server/wsSpike";

// The websocket upgrade spike; see lib/server/wsSpike.ts. Nothing in the app
// calls it, and it goes away when the relay is turned on. Node, not edge: the
// upgrade needs Node's socket, and it is Vercel's (`upgradeWebSocket`), so
// under `next dev` or `next start` the route answers 503.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
// The socket closes itself at 10 s (WS_SPIKE_LIFETIME_MS); this is headroom.
export const maxDuration = 30;

export const GET = (req: Request): Promise<Response> =>
  wsSpike(req, {
    upgrade: (handler) =>
      upgradeWebSocket((ws) => handler(ws as unknown as RelaySocket), {
        maxPayload: WS_SPIKE_MESSAGE_MAX_BYTES,
      }),
  });
