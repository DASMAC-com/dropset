//! The failover cursor over one chain's RPC list: a plain value with no I/O
//! and no timer, driven by whichever client owns the chain's connection. It
//! is told what happened and answers which endpoint to try next; the caller
//! owns excluding the chain's markets, the resync and the backoff. See
//! `docs/node/settings.md` → "RPC failover".

use std::fmt;

use super::{RpcEndpoint, RpcEndpoints, RpcSide, RpcUrl};

/// Why an endpoint failed. An answered JSON-RPC error has no cause: the
/// provider is up and answered, so it never moves the cursor.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FailoverCause {
    /// A refused or dropped connection, or a failed TLS or websocket
    /// handshake.
    Connect,
    /// No answer in time.
    Timeout,
    /// HTTP 401 or 403.
    Auth,
    /// HTTP 429.
    RateLimit,
    /// HTTP 500 to 599.
    Server,
}

impl FailoverCause {
    /// The cause an answered HTTP status carries, if any: `None` for every
    /// status but 401, 403, 429 and 500 to 599, a JSON-RPC error's 200
    /// among them.
    pub fn from_status(status: u16) -> Option<FailoverCause> {
        match status {
            401 | 403 => Some(FailoverCause::Auth),
            429 => Some(FailoverCause::RateLimit),
            500..=599 => Some(FailoverCause::Server),
            _ => None,
        }
    }
}

impl fmt::Display for FailoverCause {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            FailoverCause::Connect => "connect",
            FailoverCause::Timeout => "timeout",
            FailoverCause::Auth => "auth",
            FailoverCause::RateLimit => "rate limit",
            FailoverCause::Server => "server error",
        })
    }
}

/// What the caller does after a failure.
#[derive(Debug)]
pub enum Next<'a> {
    /// Connect to this endpoint, both sides.
    Try(&'a RpcEndpoint),
    /// Every entry in the round failed: wait out the reconnect backoff,
    /// then call [`Failover::start`]. Answered again, with no line, to a
    /// failure while already backed off: keep waiting, without
    /// restarting the backoff.
    Backoff,
    /// The report was about an entry other than the one in use or being
    /// tried (a late report about an entry the cursor has already left),
    /// so it moved nothing: carry on with the entry in use or being tried.
    Stay,
}

/// What the cursor answers to a failure: where the caller goes next, and
/// the one line it logs when it moved.
#[derive(Debug)]
pub struct Move<'a> {
    /// Where the caller goes next.
    pub next: Next<'a>,
    /// The line to log, its hosts printed as host and port only; `None`
    /// when the cursor did not move (a failure while backed off, or a
    /// report about an entry other than the current one).
    pub line: Option<String>,
}

/// Where the cursor stands.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum State {
    /// Before the first round, and between a round whose every entry
    /// failed and the next [`Failover::start`].
    BackedOff,
    /// A round is under way, having tried this many entries, the current
    /// one included.
    Round(usize),
    /// The current entry connected and is in use.
    InUse,
}

/// One chain's cursor. A connect **round** tries the entries in order,
/// each once, and ends when one connects or every one has failed.
#[derive(Debug)]
pub struct Failover<'a> {
    chain: String,
    endpoints: &'a [RpcEndpoint],
    /// The entry in use, or being tried while a round is under way.
    current: usize,
    state: State,
}

impl<'a> Failover<'a> {
    /// A cursor for `chain` over its list, backed off until the first
    /// [`Failover::start`].
    pub fn new(chain: &str, endpoints: &'a RpcEndpoints) -> Failover<'a> {
        Failover {
            chain: chain.to_owned(),
            endpoints: &endpoints.0,
            current: 0,
            state: State::BackedOff,
        }
    }

    /// Starts a round at entry 1: the first connect, the one after a
    /// backoff, and a reconnect for any reason but a failure with a cause.
    pub fn start(&mut self) -> &'a RpcEndpoint {
        self.current = 0;
        self.state = State::Round(1);
        &self.endpoints[0]
    }

    /// The entry being tried connected, and is now in use. While backed
    /// off nothing is being tried, so a late success changes nothing.
    pub fn connected(&mut self) {
        if self.state != State::BackedOff {
            self.state = State::InUse;
        }
    }

    /// `endpoint`, the entry in use or being tried, failed on `side` with
    /// `cause`; the endpoint fails as one unit, both sides together. A
    /// failure of the entry in use starts a round at the entry after it,
    /// wrapping once through the list; a round whose every entry failed
    /// ends in [`Next::Backoff`], and a failure while backed off stays
    /// there.
    ///
    /// `endpoint` is the entry the report is about, compared by identity,
    /// so it must come from this cursor's list: a reference from elsewhere
    /// never matches. A report about any entry but the one in use or
    /// being tried answers [`Next::Stay`] and moves nothing; the case it
    /// is for is a late report about an entry the cursor has already left
    /// (an outage drops one side, then the other a moment later).
    /// Identity is the entry, not the connection: a late report about the
    /// entry being retried (a list of one, or a round wrapped back to it)
    /// still counts.
    pub fn failed(
        &mut self,
        endpoint: &RpcEndpoint,
        side: RpcSide,
        cause: FailoverCause,
    ) -> Move<'a> {
        let tried = match self.state {
            State::BackedOff => {
                return Move {
                    next: Next::Backoff,
                    line: None,
                }
            }
            State::Round(tried) => tried,
            State::InUse => 0,
        };
        if !std::ptr::eq(endpoint, &self.endpoints[self.current]) {
            return Move {
                next: Next::Stay,
                line: None,
            };
        }
        let head = format!(
            "dropset-node rpc {}: {side} failed ({cause}) on {}",
            self.chain,
            url(&self.endpoints[self.current], side)
        );
        if tried >= self.endpoints.len() {
            self.state = State::BackedOff;
            return Move {
                next: Next::Backoff,
                line: Some(format!("{head}; every endpoint failed, backing off")),
            };
        }
        self.current = (self.current + 1) % self.endpoints.len();
        self.state = State::Round(tried + 1);
        let next = &self.endpoints[self.current];
        Move {
            next: Next::Try(next),
            line: Some(format!("{head}; trying {}", url(next, side))),
        }
    }
}

/// The endpoint's URL on `side`; it prints as host and port only.
fn url(endpoint: &RpcEndpoint, side: RpcSide) -> &RpcUrl {
    match side {
        RpcSide::Http => &endpoint.http,
        RpcSide::Ws => &endpoint.ws,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    use super::FailoverCause::{Auth, Connect, RateLimit, Server, Timeout};
    use super::RpcSide::{Http, Ws};

    /// A list of `n` entries, entry `i` on host `e<i>.example`.
    fn list(n: usize) -> RpcEndpoints {
        let entries: Vec<String> = (1..=n)
            .map(|i| format!("https://e{i}.example/KEY|wss://e{i}.example/KEY"))
            .collect();
        super::super::parse_rpc("DROPSET_NODE_RPC_BASE", &entries.join(",")).expect("valid")
    }

    #[derive(Clone, Copy)]
    enum Event {
        Start,
        Connected,
        /// A failure of the entry the cursor last handed out.
        Fail(RpcSide, FailoverCause),
        /// A failure of entry `i`, 1-based, whichever the cursor is on.
        FailOn(usize, RpcSide, FailoverCause),
    }
    use Event::{Connected, Fail, FailOn, Start};

    /// Where the cursor sent the caller: an entry, 1-based, the backoff,
    /// or nowhere new.
    #[derive(Debug, PartialEq)]
    enum To {
        Entry(usize),
        Backoff,
        Stay,
    }

    /// Runs `events` over a list of `n`, recording every answer.
    fn run(n: usize, events: &[Event]) -> Vec<To> {
        let endpoints = list(n);
        let mut cursor = Failover::new("base", &endpoints);
        let place = |endpoint: &RpcEndpoint| {
            1 + endpoints
                .iter()
                .position(|e| std::ptr::eq(e, endpoint))
                .expect("from the list")
        };
        let mut at = &endpoints.0[0];
        let mut answers = Vec::new();
        for event in events {
            let (about, side, cause) = match *event {
                Start => {
                    at = cursor.start();
                    answers.push(To::Entry(place(at)));
                    continue;
                }
                Connected => {
                    cursor.connected();
                    continue;
                }
                Fail(side, cause) => (at, side, cause),
                FailOn(i, side, cause) => (&endpoints.0[i - 1], side, cause),
            };
            answers.push(match cursor.failed(about, side, cause).next {
                Next::Try(endpoint) => {
                    at = endpoint;
                    To::Entry(place(endpoint))
                }
                Next::Backoff => To::Backoff,
                Next::Stay => To::Stay,
            });
        }
        answers
    }

    #[test]
    fn the_cursor_follows_each_sequence() {
        use To::{Backoff, Entry, Stay};
        let cases: Vec<(&str, usize, Vec<Event>, Vec<To>)> = vec![
            (
                "a round takes the first that connects",
                3,
                vec![Start, Fail(Http, Connect), Connected],
                vec![Entry(1), Entry(2)],
            ),
            (
                "a failure in use moves to the next, wrapping",
                3,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Fail(Ws, Connect),
                    Connected,
                    Fail(Ws, Timeout),
                ],
                vec![Entry(1), Entry(2), Entry(3), Entry(1)],
            ),
            (
                "a round from a failure wraps once, back to the failed entry",
                3,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Connected,
                    Fail(Http, Server),
                    Fail(Ws, Connect),
                    Fail(Http, Auth),
                    Fail(Http, Connect),
                ],
                vec![Entry(1), Entry(2), Entry(3), Entry(1), Entry(2), Backoff],
            ),
            (
                "every entry failing ends in the backoff, then entry 1",
                3,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Fail(Http, Connect),
                    Fail(Ws, Connect),
                    Start,
                    Connected,
                ],
                vec![Entry(1), Entry(2), Entry(3), Backoff, Entry(1)],
            ),
            (
                "a reconnect for another reason starts at entry 1",
                3,
                vec![Start, Fail(Ws, RateLimit), Connected, Start],
                vec![Entry(1), Entry(2), Entry(1)],
            ),
            (
                "one entry: a failure in use retries it, then backs off",
                1,
                vec![
                    Start,
                    Connected,
                    Fail(Http, Server),
                    Fail(Ws, Connect),
                    Start,
                ],
                vec![Entry(1), Entry(1), Backoff, Entry(1)],
            ),
            (
                "one entry: a failed first connect backs off",
                1,
                vec![Start, Fail(Http, Timeout), Start, Connected],
                vec![Entry(1), Backoff, Entry(1)],
            ),
            (
                "a failure while backed off stays there; the next round is whole",
                3,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Fail(Http, Connect),
                    Fail(Http, Connect),
                    Fail(Ws, Connect),
                    Start,
                    Fail(Http, Timeout),
                    Fail(Http, Timeout),
                    Fail(Http, Timeout),
                ],
                vec![
                    Entry(1),
                    Entry(2),
                    Entry(3),
                    Backoff,
                    Backoff,
                    Entry(1),
                    Entry(2),
                    Entry(3),
                    Backoff,
                ],
            ),
            (
                "a success while backed off changes nothing",
                2,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Fail(Http, Connect),
                    Connected,
                    Fail(Ws, Connect),
                    Start,
                ],
                vec![Entry(1), Entry(2), Backoff, Backoff, Entry(1)],
            ),
            (
                "a failure before the first start backs off",
                2,
                vec![Fail(Ws, Connect), Start],
                vec![Backoff, Entry(1)],
            ),
            (
                "both sides of the entry in use fail: the cursor moves once",
                3,
                vec![
                    Start,
                    Connected,
                    FailOn(1, Http, Connect),
                    FailOn(1, Ws, Connect),
                    Fail(Http, Timeout),
                ],
                vec![Entry(1), Entry(2), Stay, Entry(3)],
            ),
            (
                "a late report in a round leaves it where it stands, its count too",
                3,
                vec![
                    Start,
                    FailOn(1, Http, Connect),
                    FailOn(1, Ws, Connect),
                    Fail(Http, Timeout),
                    Fail(Http, Timeout),
                ],
                vec![Entry(1), Entry(2), Stay, Entry(3), Backoff],
            ),
            (
                "one entry: a late report about the retried entry still counts",
                1,
                vec![
                    Start,
                    Connected,
                    FailOn(1, Http, Connect),
                    FailOn(1, Ws, Connect),
                ],
                vec![Entry(1), Entry(1), Backoff],
            ),
            (
                "a late report while backed off stays backed off",
                2,
                vec![
                    Start,
                    Fail(Http, Connect),
                    Fail(Http, Connect),
                    FailOn(1, Ws, Connect),
                    Start,
                ],
                vec![Entry(1), Entry(2), Backoff, Backoff, Entry(1)],
            ),
        ];
        for (name, n, events, expected) in cases {
            assert_eq!(run(n, &events), expected, "{name}");
        }
    }

    #[test]
    fn each_move_logs_the_chain_hosts_side_and_cause() {
        let endpoints = super::super::parse_rpc(
            "DROPSET_NODE_RPC_BASE",
            "https://one.example/KEY|wss://ws.one.example/KEY,\
             https://two.example:8443/KEY|wss://two.example/KEY",
        )
        .expect("valid");
        let (one, two) = (&endpoints.0[0], &endpoints.0[1]);
        let mut cursor = Failover::new("base", &endpoints);
        let mut line = |at, side, cause| cursor.failed(at, side, cause).line;
        assert_eq!(
            line(one, Http, Connect),
            None,
            "no line before the first start"
        );
        cursor.start();
        cursor.connected();
        let mut line = |at, side, cause| cursor.failed(at, side, cause).line;
        assert_eq!(
            line(one, Ws, Timeout).as_deref(),
            Some(
                "dropset-node rpc base: websocket failed (timeout) on ws.one.example; \
                 trying two.example"
            )
        );
        assert_eq!(line(one, Http, Connect), None, "no line for a late report");
        assert_eq!(
            line(two, Http, RateLimit).as_deref(),
            Some(
                "dropset-node rpc base: HTTP failed (rate limit) on two.example:8443; \
                 trying one.example"
            )
        );
        assert_eq!(
            line(one, Http, Server).as_deref(),
            Some(
                "dropset-node rpc base: HTTP failed (server error) on one.example; \
                 every endpoint failed, backing off"
            )
        );
        assert_eq!(line(one, Ws, Auth), None, "no line while backed off");
        cursor.start();
        let mut line = |at, side, cause| cursor.failed(at, side, cause).line;
        assert_eq!(
            line(one, Http, Connect).as_deref(),
            Some(
                "dropset-node rpc base: HTTP failed (connect) on one.example; \
                 trying two.example:8443"
            )
        );
        assert_eq!(
            line(two, Ws, Auth).as_deref(),
            Some(
                "dropset-node rpc base: websocket failed (auth) on two.example; \
                 every endpoint failed, backing off"
            )
        );
    }

    #[test]
    fn only_the_listed_statuses_carry_a_cause() {
        let cases = [
            (200, None),
            (400, None),
            (401, Some(Auth)),
            (403, Some(Auth)),
            (404, None),
            (429, Some(RateLimit)),
            (499, None),
            (500, Some(Server)),
            (503, Some(Server)),
            (599, Some(Server)),
            (600, None),
        ];
        for (status, cause) in cases {
            assert_eq!(FailoverCause::from_status(status), cause, "{status}");
        }
    }
}
