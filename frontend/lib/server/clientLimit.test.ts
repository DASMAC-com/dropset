import { describe, expect, it } from "vitest";
import {
  DFLOW_PROXY_QUOTE_LIMIT,
  QUOTE_REFRESH_MS,
  ROOM_SIZE,
  RPC_PROXY_READ_LIMIT,
} from "../data/timings";
import {
  type ClientLimits,
  clientAddress,
  clientLimiter,
  MAX_CLIENTS,
  tokenBuckets,
} from "./clientLimit";
import { newSessionId } from "./sessionCookie";

describe("tokenBuckets", () => {
  it("admits a full bucket back to back, then names the wait", () => {
    const limiter = tokenBuckets({ capacity: 3, refillPerSec: 0.5 });
    expect([0, 0, 0].map(() => limiter.take("a", 0))).toEqual([
      null,
      null,
      null,
    ]);
    // One token back takes 2 s at 0.5/s.
    expect(limiter.take("a", 0)).toBe(2);
    expect(limiter.take("a", 1_000)).toBe(1);
    expect(limiter.take("a", 2_000)).toBeNull();
  });

  it("rounds a sub-second wait up to one second", () => {
    const limiter = tokenBuckets({ capacity: 1, refillPerSec: 1 });
    expect(limiter.take("a", 0)).toBeNull();
    expect(limiter.take("a", 900)).toBe(1);
  });

  it("refills no further than capacity", () => {
    const limiter = tokenBuckets({ capacity: 2, refillPerSec: 1 });
    limiter.take("a", 0);
    expect(limiter.take("a", 60_000)).toBeNull();
    expect(limiter.take("a", 60_000)).toBeNull();
    expect(limiter.take("a", 60_000)).toBe(1);
  });

  it("credits no refill twice when the clock steps back", () => {
    const limiter = tokenBuckets({ capacity: 2, refillPerSec: 1 });
    expect(limiter.take("a", 10_000)).toBeNull();
    // Admitted on a clock stepped back to 9 s: the bucket's clock stays at
    // 10 s, so half a second later there is half a token, not one and a half.
    expect(limiter.take("a", 9_000)).toBeNull();
    expect(limiter.take("a", 10_500)).toBe(1);
  });

  it("keeps a refused caller off the eviction front", () => {
    const limiter = tokenBuckets({ capacity: 1, refillPerSec: 1 });
    limiter.take("hammer", 0);
    for (let i = 0; i < MAX_CLIENTS - 1; i++) limiter.take(`c${i}`, 0);
    // Refused, so moved to the back: the flood's eviction takes c0.. first.
    expect(limiter.take("hammer", 0)).toBe(1);
    limiter.take("next", 0);
    expect(limiter.take("hammer", 0)).toBe(1);
  });

  it("keeps one caller's spend off another's bucket", () => {
    const limiter = tokenBuckets({ capacity: 1, refillPerSec: 1 });
    expect(limiter.take("a", 0)).toBeNull();
    expect(limiter.take("a", 0)).toBe(1);
    expect(limiter.take("b", 0)).toBeNull();
  });

  it("drops refilled callers at the cap and keeps a spent one", () => {
    const limiter = tokenBuckets({ capacity: 1, refillPerSec: 1 });
    for (let i = 0; i < MAX_CLIENTS - 1; i++) limiter.take(`c${i}`, 0);
    limiter.take("spent", 5_000);
    expect(limiter.size()).toBe(MAX_CLIENTS);
    // At the cap: every c* has refilled by now, "spent" has not.
    limiter.take("next", 5_000);
    expect(limiter.size()).toBe(2);
    expect(limiter.take("spent", 5_000)).toBe(1);
  });

  it("evicts the least recently seen when no caller has refilled", () => {
    const limiter = tokenBuckets({ capacity: 1, refillPerSec: 1 });
    for (let i = 0; i <= MAX_CLIENTS; i++) limiter.take(`c${i}`, 0);
    // Evicted to 90% of the cap, then the new caller added.
    expect(limiter.size()).toBe(MAX_CLIENTS * 0.9 + 1);
    // The newest are still spent; c0 was evicted and reads as fresh.
    expect(limiter.take(`c${MAX_CLIENTS - 1}`, 0)).toBe(1);
    expect(limiter.take("c0", 0)).toBeNull();
  });
});

describe("clientLimiter", () => {
  const ROOM_IP = "203.0.113.7";
  const req = (cookie?: string, ip = ROOM_IP) =>
    new Request("https://app.test/api/route", {
      headers: {
        "x-real-ip": ip,
        ...(cookie === undefined ? {} : { cookie: `ds_session=${cookie}` }),
      },
    });
  const people = (n: number) => Array.from({ length: n }, newSessionId);

  // Each person calls once per `everyMs` for `forMs`; the refusals counted
  // per person.
  const steady = (
    limiter: ReturnType<typeof clientLimiter>,
    cookies: string[],
    everyMs: number,
    forMs: number,
  ) => {
    const refused = cookies.map(() => 0);
    for (let t = 0; t < forMs; t += everyMs) {
      cookies.forEach((c, i) => {
        if (limiter.take(req(c), t) !== null)
          refused[i] = (refused[i] ?? 0) + 1;
      });
    }
    return refused;
  };

  it("passes ten people on one address at the app's rate", () => {
    // A quote per QUOTE_REFRESH_MS on the quote route, and 3.9 reads a second
    // on the RPC route, past a loaded /vaults tab's measured 2.6.
    const cases: [ClientLimits, number][] = [
      [DFLOW_PROXY_QUOTE_LIMIT, QUOTE_REFRESH_MS],
      [RPC_PROXY_READ_LIMIT, 1000 / 3.9],
    ];
    for (const [limits, everyMs] of cases) {
      const refused = steady(
        clientLimiter(limits),
        people(ROOM_SIZE),
        everyMs,
        600_000,
      );
      expect(refused).toEqual(Array(ROOM_SIZE).fill(0));
    }
  });

  it("refuses one person looping while the other nine pass", () => {
    const limiter = clientLimiter(DFLOW_PROXY_QUOTE_LIMIT);
    const [looper, ...rest] = people(ROOM_SIZE);
    let looperPassed = 0;
    const refused = rest.map(() => 0);
    for (let t = 0; t < 120_000; t += 10) {
      if (limiter.take(req(looper), t) === null) looperPassed += 1;
      if (t % QUOTE_REFRESH_MS === 0) {
        rest.forEach((c, i) => {
          if (limiter.take(req(c), t) !== null)
            refused[i] = (refused[i] ?? 0) + 1;
        });
      }
    }
    // A full bucket, then one a second.
    const { capacity, refillPerSec } = DFLOW_PROXY_QUOTE_LIMIT.person;
    expect(looperPassed).toBeLessThanOrEqual(capacity + 120 * refillPerSec + 1);
    expect(refused).toEqual(Array(ROOM_SIZE - 1).fill(0));
  });

  it("holds every caller without a cookie on an address to one person", () => {
    const limiter = clientLimiter(DFLOW_PROXY_QUOTE_LIMIT);
    const { capacity } = DFLOW_PROXY_QUOTE_LIMIT.person;
    for (let i = 0; i < capacity; i++)
      expect(limiter.take(req(), 0)).toBeNull();
    // A second phone without one on the same Wi-Fi shares the spent bucket.
    expect(limiter.take(req(), 0)).toBe(1);
    // A person with a cookie there, and a caller without one elsewhere, do
    // not.
    expect(limiter.take(req(newSessionId()), 0)).toBeNull();
    expect(limiter.take(req(undefined, "198.51.100.1"), 0)).toBeNull();
  });

  it("stops a script rotating cookies at the room", () => {
    const limiter = clientLimiter(DFLOW_PROXY_QUOTE_LIMIT);
    const { capacity } = DFLOW_PROXY_QUOTE_LIMIT.room;
    let passed = 0;
    for (let i = 0; i < capacity * 2; i++) {
      if (limiter.take(req(newSessionId()), 0) === null) passed += 1;
    }
    expect(passed).toBe(capacity);
    expect(limiter.take(req(newSessionId(), "198.51.100.1"), 0)).toBeNull();
  });

  it("reads a malformed cookie as none", () => {
    const limiter = clientLimiter({
      person: { capacity: 1, refillPerSec: 1 },
      room: { capacity: 10, refillPerSec: 10 },
    });
    expect(limiter.take(req(), 0)).toBeNull();
    for (const bad of ["short", `${"a".repeat(21)}!`, "a".repeat(23), ""]) {
      expect(limiter.take(req(bad), 0)).toBe(1);
    }
  });

  it("spends neither bucket on a refusal, and names the longer wait", () => {
    const limiter = clientLimiter({
      person: { capacity: 1, refillPerSec: 1 },
      room: { capacity: 2, refillPerSec: 0.25 },
    });
    const [a, b, c] = people(3);
    expect(limiter.take(req(a), 0)).toBeNull();
    // a's person bucket is empty: refused without spending the room's.
    expect(limiter.take(req(a), 0)).toBe(1);
    expect(limiter.take(req(b), 0)).toBeNull();
    // The room is empty now; c's person bucket is full, so the room's 4 s
    // is the wait, and a's is the longer of its 1 s and the room's 4 s.
    expect(limiter.take(req(c), 0)).toBe(4);
    expect(limiter.take(req(a), 0)).toBe(4);
    expect(limiter.size()).toEqual({ people: 2, rooms: 1 });
  });
});

describe("clientAddress", () => {
  const req = (headers: Record<string, string>) =>
    new Request("https://app.test/api/route", { headers });

  it("prefers x-real-ip, then the first x-forwarded-for hop", () => {
    expect(
      clientAddress(
        req({ "x-real-ip": "1.1.1.1", "x-forwarded-for": "2.2.2.2" }),
      ),
    ).toBe("1.1.1.1");
    expect(
      clientAddress(req({ "x-forwarded-for": " 2.2.2.2 , 10.0.0.1" })),
    ).toBe("2.2.2.2");
  });

  it("keys an IPv6 caller on its /64", () => {
    const key = (ip: string) => clientAddress(req({ "x-real-ip": ip }));
    expect(key("2001:db8:1:2:aaaa::1")).toBe("2001:db8:1:2::/64");
    expect(key("2001:0db8:0001:0002:ffff:ffff:ffff:ffff")).toBe(
      "2001:db8:1:2::/64",
    );
    expect(key("2001:db8::5")).toBe("2001:db8:0:0::/64");
    expect(key("fe80::1%eth0")).toBe("fe80:0:0:0::/64");
    expect(key("2001:db8:1:3::1")).not.toBe(key("2001:db8:1:2::1"));
    expect(key("::ffff:1.2.3.4")).toBe("1.2.3.4");
    expect(() => key("1:2:3:4:5:6:7:8::9")).not.toThrow();
  });

  it("shares one bucket when no address is known", () => {
    expect(clientAddress(req({}))).toBe("unknown");
  });
});
