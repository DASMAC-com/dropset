import { forwardRpc } from "@/lib/server/rpcProxy";

// The keyed RPC provider with its server-held URL; see lib/server/rpcProxy.ts.
// Node, not edge: the per-client buckets live in the instance's memory.
export const runtime = "nodejs";

export const POST = (req: Request): Promise<Response> => forwardRpc(req);

// GET (and HEAD, which Next answers through it) reaches the same handler,
// which refuses it with a JSON 405; Next answers any other method itself.
export const GET = POST;
