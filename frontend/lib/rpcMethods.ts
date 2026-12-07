// The JSON-RPC methods the keyed route (`POST /api/rpc`) forwards, read by
// both sides: the route refuses any other method before it reads the key, and
// the browser's transport (lib/rpc.ts) sends any other method straight to the
// public endpoint, so a library that starts calling a new method keeps
// working on the free endpoint rather than failing at the route. The set is
// what a full session sends: page load, picking a pair, a swap, and the vaults
// page, the wallet and SDK libraries' own calls included. The route forwards
// each call re-serialized, which rounds an integer past 2^53: none of these
// methods takes one (slots and lengths stay far below it), so check a new
// method's parameters before adding it.
export const RPC_PROXY_METHODS: ReadonlySet<string> = new Set([
  "getAccountInfo",
  "getBalance",
  "getBlockTime",
  "getEpochInfo",
  "getGenesisHash",
  "getLatestBlockhash",
  "getMultipleAccounts",
  "getSignatureStatuses",
  "getSlot",
  "getTransaction",
  "isBlockhashValid",
  "sendTransaction",
  "simulateTransaction",
]);

// The one method spending the route's send bucket; every other listed method
// spends the read bucket.
export const RPC_SEND_METHOD = "sendTransaction";

// The route's path on the app's own origin.
export const RPC_PROXY_PATH = "/api/rpc";

// The keyed websocket relay's path on the app's own origin
// (lib/server/rpcRelay.ts).
export const RPC_RELAY_PATH = "/api/rpc/ws";
