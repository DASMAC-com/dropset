import { forwardRpc } from "@/lib/server/rpcProxy";

// The keyed RPC provider with its server-held URL; see lib/server/rpcProxy.ts.
// Node, not edge: the per-client buckets live in the instance's memory.
export const runtime = "nodejs";

export const POST = (req: Request): Promise<Response> => forwardRpc(req);

// Any other method is answered by the same handler, which refuses it.
export const GET = POST;
