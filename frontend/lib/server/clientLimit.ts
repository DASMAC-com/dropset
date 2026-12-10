// Server-only: the per-caller limit on the keyed proxy routes (see `forward`
// in lib/server/apiProxy.ts and `forwardRpc` in lib/server/rpcProxy.ts). The
// key's quota upstream is one pool shared by every user, so a script calling
// a route in a loop would starve everyone else; this caps each caller's share
// before the key is spent.
//
// A caller is limited twice: as a person, by its session cookie (see
// lib/server/sessionCookie.ts), and as a room, by its address. An address is
// the wrong unit alone: several phones on one Wi-Fi share one, so a bucket
// sized for one person refuses the rest, and one sized for the group lets one
// phone starve the others. The person bucket keeps a room fair; the room
// bucket is the security bound, since anyone can mint a cookie by fetching a
// page or calling the RPC route.
//
// The buckets live in the server instance's memory, so the bound is per
// instance: a deploy running several instances admits up to that many times
// the limit from one caller. That still stops one client from draining the
// pool in a burst, which is the failure being guarded against; a platform
// firewall rule on the keyed routes (/api/dflow/*, /api/jupiter/search and
// /api/rpc) is the stronger, deploy-wide complement. A request the
// platform's cache answers (the Jupiter route's shared 200) never reaches
// these in-memory buckets, though a firewall rule still counts it.

import { sessionId } from "./sessionCookie";

export type ClientLimit = {
  // Requests a caller may make back to back from a full bucket.
  capacity: number;
  // Tokens restored per second, up to `capacity`.
  refillPerSec: number;
};

// A route's two limits: one person's, and one address's (a room of people).
export type ClientLimits = { person: ClientLimit; room: ClientLimit };

type Bucket = { tokens: number; updatedAt: number };

// Past this many tracked keys, a map's buckets that have refilled to
// capacity (indistinguishable from an untracked key) are dropped, and the
// oldest are evicted if that is not enough, so a flood of spoofed or rotating
// addresses or cookies cannot grow either map without bound.
export const MAX_CLIENTS = 10_000;
const EVICT_TO = MAX_CLIENTS * 0.9;

// One map of token buckets under one limit.
export type TokenBuckets = {
  // The whole seconds until `key` has a token, or null when it has one now.
  // Moves the key to the back of the eviction order without spending.
  wait: (key: string, now?: number) => number | null;
  // Spend one of `key`'s tokens, which `wait` has just found.
  spend: (key: string, now?: number) => void;
  // `wait`, then `spend` when it found a token.
  take: (key: string, now?: number) => number | null;
  // Keys currently tracked.
  size: () => number;
};

export function tokenBuckets(limit: ClientLimit): TokenBuckets {
  const buckets = new Map<string, Bucket>();
  const refilled = (b: Bucket, now: number): number =>
    Math.min(
      limit.capacity,
      b.tokens + (Math.max(0, now - b.updatedAt) / 1000) * limit.refillPerSec,
    );

  const prune = (now: number) => {
    for (const [key, b] of buckets) {
      if (refilled(b, now) >= limit.capacity) buckets.delete(key);
    }
    // Map iterates in insertion order, and a key is re-inserted on every
    // request, refused ones included, so the first entries are the least
    // recently seen and a caller hammering past its limit is never the one
    // evicted (which would hand it a full bucket). Evicting to
    // below the cap, not just under it, keeps a flood from paying this scan
    // on every request.
    for (const key of buckets.keys()) {
      if (buckets.size <= EVICT_TO) break;
      buckets.delete(key);
    }
  };

  const wait = (key: string, now = Date.now()): number | null => {
    const prev = buckets.get(key);
    if (!prev) return null;
    // Moved to the back unchanged: a refusal spends nothing.
    buckets.delete(key);
    buckets.set(key, prev);
    const tokens = refilled(prev, now);
    return tokens < 1
      ? Math.max(1, Math.ceil((1 - tokens) / limit.refillPerSec))
      : null;
  };
  const spend = (key: string, now = Date.now()) => {
    const prev = buckets.get(key);
    const tokens = prev ? refilled(prev, now) : limit.capacity;
    buckets.delete(key);
    if (buckets.size >= MAX_CLIENTS) prune(now);
    // Never rewound: a clock stepping back would otherwise credit the same
    // interval as refill twice once it caught up.
    const updatedAt = Math.max(prev?.updatedAt ?? now, now);
    buckets.set(key, { tokens: tokens - 1, updatedAt });
  };

  return {
    wait,
    spend,
    take(key, now = Date.now()) {
      const w = wait(key, now);
      if (w === null) spend(key, now);
      return w;
    },
    size: () => buckets.size,
  };
}

export type ClientLimiter = {
  // Spend one token from the request's person bucket and one from its room
  // bucket: null when the request may proceed, or the whole seconds until
  // both have a token when it may not. A refusal spends neither.
  take: (req: Request, now?: number) => number | null;
  // Keys currently tracked in each map.
  size: () => { people: number; rooms: number };
};

// The request's two keys: its person and its room. A request with no session,
// or a malformed one, shares one person key per address. The prefixes keep a
// cookie from naming an address's shared key.
export function callerKeys(req: Request): { person: string; room: string } {
  const room = clientAddress(req);
  const session = sessionId(req);
  return {
    person: session === null ? `address:${room}` : `session:${session}`,
    room,
  };
}

export function clientLimiter(limits: ClientLimits): ClientLimiter {
  const people = tokenBuckets(limits.person);
  const rooms = tokenBuckets(limits.room);
  return {
    take(req, now = Date.now()) {
      const { person, room } = callerKeys(req);
      const personWait = people.wait(person, now);
      const roomWait = rooms.wait(room, now);
      if (personWait !== null || roomWait !== null) {
        return Math.max(personWait ?? 0, roomWait ?? 0);
      }
      people.spend(person, now);
      rooms.spend(room, now);
      return null;
    },
    size: () => ({ people: people.size(), rooms: rooms.size() }),
  };
}

// The most connections one caller may hold open at once (the relay's sockets,
// lib/server/rpcRelay.ts): a count, not a rate, so it is held while open and
// handed back on close rather than refilled. A person and a room are keyed as
// `clientLimiter` keys them, and the instance has a ceiling of its own.
export type SlotLimits = { person: number; room: number; instance: number };

export type SocketSlots = {
  // A slot for the request, as the function that hands it back (safe to call
  // more than once), or which cap refused it. A refusal holds nothing.
  claim: (req: Request) => (() => void) | "person" | "room" | "instance";
  open: () => number;
};

export function socketSlots(limits: SlotLimits): SocketSlots {
  const people = new Map<string, number>();
  const rooms = new Map<string, number>();
  let open = 0;
  const bump = (map: Map<string, number>, key: string, by: number) => {
    const next = (map.get(key) ?? 0) + by;
    if (next > 0) map.set(key, next);
    else map.delete(key);
  };
  return {
    claim(req) {
      const { person, room } = callerKeys(req);
      if (open >= limits.instance) return "instance";
      if ((rooms.get(room) ?? 0) >= limits.room) return "room";
      if ((people.get(person) ?? 0) >= limits.person) return "person";
      open += 1;
      bump(people, person, 1);
      bump(rooms, room, 1);
      let held = true;
      return () => {
        if (!held) return;
        held = false;
        open -= 1;
        bump(people, person, -1);
        bump(rooms, room, -1);
      };
    },
    open: () => open,
  };
}

// The caller's address, as the bucket key. The host's edge sets these headers
// from the connection and overwrites a client-supplied value (Vercel does,
// for both), so they name the caller, never this server. Absent (a local
// `next dev`), every caller shares one bucket.
export function clientAddress(req: Request): string {
  const real = req.headers.get("x-real-ip")?.trim();
  const forwarded = req.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  const address = real || forwarded;
  return address ? bucketKey(address) : "unknown";
}

// An IPv6 host is normally handed a whole /64, so keying on its full address
// would let it draw a fresh bucket per request by rotating the low bits; it
// is keyed on the /64 instead. An IPv4 address, IPv4-mapped IPv6 included,
// is its own key.
function bucketKey(address: string): string {
  if (!address.includes(":")) return address;
  if (address.includes(".")) return address.slice(address.lastIndexOf(":") + 1);
  const bare = address.replace(/^\[|\]$|%.*$/g, "").toLowerCase();
  const [head, tail] = bare.split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  // Clamped so a malformed address with too many groups keys oddly rather
  // than throwing.
  const zeros = Math.max(0, 8 - left.length - right.length);
  const groups =
    tail === undefined ? left : [...left, ...Array(zeros).fill("0"), ...right];
  const prefix = groups
    .slice(0, 4)
    .map((g) => g.replace(/^0+(?=.)/, ""))
    .join(":");
  return `${prefix}::/64`;
}
