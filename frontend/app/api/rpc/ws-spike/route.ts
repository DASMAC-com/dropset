import { upgradeWebSocket } from "@vercel/functions";
import {
  type SpikeSocket,
  WS_SPIKE_MESSAGE_MAX_BYTES,
  wsSpike,
} from "@/lib/server/wsSpike";

// The websocket upgrade spike; see lib/server/wsSpike.ts. Nothing in the app
// calls it, no flag gates it, and the change that turns the relay on deletes
// it. Node, not edge: the
// upgrade needs Node's socket and Vercel's `upgradeWebSocket`, so under
// `next dev` or `next start` the route answers 503.
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
// The socket is closed at 10 s and torn down by 12 s (WS_SPIKE_LIFETIME_MS,
// WS_SPIKE_TEARDOWN_MS); the platform's limit sits just past both.
export const maxDuration = 15;

export const GET = (req: Request): Promise<Response> =>
  wsSpike(req, {
    upgrade: (handler) =>
      upgradeWebSocket((ws) => handler(ws as unknown as SpikeSocket), {
        maxPayload: WS_SPIKE_MESSAGE_MAX_BYTES,
      }),
  });
