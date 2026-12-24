//! The canary test: settings built from recognizable fake secrets, driven
//! through every path this module and the settings loader own that logs or
//! returns text. The test fails if any fake secret, or any piece of one
//! longer than eight characters, appears in what they produce. Each task
//! that adds a client constructor adds its error paths here, and the
//! failover cursor's log lines are driven here too.

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::time::UNIX_EPOCH;

use base64::engine::general_purpose::STANDARD;
use base64::Engine;

use super::endpoint::{client_error, redact};
use crate::logger::{render, Line};
use crate::settings::{Settings, SettingsError};

// Random-looking, so no piece of one can match a type or variant name in
// the output by chance.
const RPC_KEY: &str = "cRk7Q2xW9vTzP4";
const GEYSER_KEY: &str = "gTk6Wn2Hs8Qv5Y";
const DB_PASSWORD: &str = "dPw4Zr8LmQx2Vb";
const KRAKEN_KEY_ID: &str = "kId3Vt6PqJ9wXe";
const KRAKEN_SECRET: &[u8] = b"kSc5Hp1Zq9Lw4Nr7";
const COINBASE_KEY_ID: &str = "c4a1a7e2-5b3d-4f6e-8a9b-0c1d2e3f4a5b";
const COINBASE_SECRET: &[u8; 64] =
    b"cSd8Jw3Rt6Yh1Uk4cSd8Jw3Rt6Yh1Uk4cSd8Jw3Rt6Yh1Uk4cSd8Jw3Rt6Yh1Uk4";

/// Every fake secret, as the text an operator would paste.
fn fakes() -> Vec<String> {
    vec![
        RPC_KEY.to_owned(),
        GEYSER_KEY.to_owned(),
        DB_PASSWORD.to_owned(),
        KRAKEN_KEY_ID.to_owned(),
        STANDARD.encode(KRAKEN_SECRET),
        String::from_utf8_lossy(KRAKEN_SECRET).into_owned(),
        COINBASE_KEY_ID.to_owned(),
        STANDARD.encode(COINBASE_SECRET),
        String::from_utf8_lossy(COINBASE_SECRET).into_owned(),
    ]
}

fn url(host: &str) -> String {
    format!("https://{host}/v2/{RPC_KEY}?key={RPC_KEY}")
}

fn ws(host: &str) -> String {
    format!("wss://{host}/v2/{RPC_KEY}")
}

fn snap(pairs: &[(&str, String)]) -> Vec<(OsString, OsString)> {
    pairs
        .iter()
        .map(|(k, v)| (OsString::from(k), OsString::from(v)))
        .collect()
}

/// The populated environment's RPC list: two providers, one with a port.
fn rpc_base() -> String {
    format!(
        "{}|{},{}|{}",
        url("one.example"),
        ws("one.example"),
        url("two.example:8443"),
        ws("two.example")
    )
}

/// A Geyser entry on `host`, its token under `header`.
fn geyser(host: &str, header: &str) -> String {
    format!("https://{host}/?{header}={GEYSER_KEY}")
}

/// The populated environment's Geyser list: both header names, one port.
fn geyser_solana() -> String {
    format!(
        "{},{}",
        geyser("ewr.example", "x-token"),
        geyser("fra.example:2053", "x-api-key")
    )
}

/// A valid environment carrying every secret.
fn populated() -> Vec<(&'static str, String)> {
    vec![
        ("DROPSET_NODE_DB_HOST", "db.internal".to_owned()),
        ("DROPSET_NODE_DB_NAME", "dropset".to_owned()),
        ("DROPSET_NODE_DB_PASSWORD", DB_PASSWORD.to_owned()),
        ("DROPSET_NODE_RPC_BASE", rpc_base()),
        ("DROPSET_NODE_GEYSER_SOLANA", geyser_solana()),
        ("DROPSET_NODE_KRAKEN_KEY_ID", KRAKEN_KEY_ID.to_owned()),
        ("DROPSET_NODE_KRAKEN_SECRET", STANDARD.encode(KRAKEN_SECRET)),
        ("DROPSET_NODE_COINBASE_KEY_ID", COINBASE_KEY_ID.to_owned()),
        (
            "DROPSET_NODE_COINBASE_SECRET",
            STANDARD.encode(COINBASE_SECRET),
        ),
    ]
}

/// Environments that each break every secret's rules, every bad value
/// still carrying its fake.
fn broken() -> Vec<Vec<(&'static str, String)>> {
    let valid_entry = format!("{}|{}", url("a.example"), ws("a.example"));
    vec![
        vec![
            ("DROPSET_NODE_DB_HOST", "db".to_owned()),
            ("DROPSET_NODE_DB_NAME", "dropset".to_owned()),
            ("DROPSET_NODE_RPC_A", format!("{valid_entry},")),
            ("DROPSET_NODE_RPC_B", format!("{valid_entry},{valid_entry}")),
            ("DROPSET_NODE_RPC_C", url("a.example")),
            (
                "DROPSET_NODE_RPC_D",
                format!("{}|{}", url("a.example"), url("b.example")),
            ),
            (
                "DROPSET_NODE_RPC_E",
                format!("not a url {RPC_KEY}|{}", ws("a.example")),
            ),
            (
                "DROPSET_NODE_RPC_F",
                format!("{}#{RPC_KEY}|{}", url("a.example"), ws("a.example")),
            ),
            (
                "DROPSET_NODE_RPC_G",
                format!("http://rpc.example/{RPC_KEY}|{}", ws("a.example")),
            ),
            (
                "DROPSET_NODE_RPC_H",
                format!("https://?{RPC_KEY}|{}", ws("a.example")),
            ),
            // Every Geyser fault, each value still carrying its token.
            (
                "DROPSET_NODE_GEYSER_A",
                format!("{},", geyser("g.example", "x-token")),
            ),
            (
                "DROPSET_NODE_GEYSER_B",
                format!("{0},{0}", geyser("g.example", "x-token")),
            ),
            ("DROPSET_NODE_GEYSER_C", format!("not a url {GEYSER_KEY}")),
            (
                "DROPSET_NODE_GEYSER_D",
                format!("http://g.example/?x-token={GEYSER_KEY}"),
            ),
            (
                "DROPSET_NODE_GEYSER_E",
                format!("https:///?x-token={GEYSER_KEY}"),
            ),
            (
                "DROPSET_NODE_GEYSER_F",
                geyser("g.example", "authorization"),
            ),
            (
                "DROPSET_NODE_GEYSER_G",
                format!("{}&x-token={GEYSER_KEY}", geyser("g.example", "x-token")),
            ),
            (
                "DROPSET_NODE_GEYSER_H",
                format!("{}#{GEYSER_KEY}", geyser("g.example", "x-token")),
            ),
            // The token in the user name too, a part no `Display` shows.
            (
                "DROPSET_NODE_GEYSER_I",
                format!("https://u:{GEYSER_KEY}@g.example/?x-token={GEYSER_KEY}"),
            ),
            ("DROPSET_NODE_KRAKEN_KEY_ID", format!("{KRAKEN_KEY_ID} x")),
            (
                "DROPSET_NODE_KRAKEN_SECRET",
                format!("{}!", STANDARD.encode(KRAKEN_SECRET)),
            ),
            (
                "DROPSET_NODE_COINBASE_KEY_ID",
                format!("{COINBASE_KEY_ID}0"),
            ),
            (
                "DROPSET_NODE_COINBASE_SECRET",
                STANDARD.encode(&COINBASE_SECRET[..32]),
            ),
        ],
        // One half of each pair set alone, beside a valid padded password,
        // and a secret under a mistyped name.
        vec![
            ("DROPSET_NODE_DB_HOST", "db".to_owned()),
            ("DROPSET_NODE_DB_NAME", "dropset".to_owned()),
            ("DROPSET_NODE_DB_PASSWORD", format!(" {DB_PASSWORD}\n")),
            ("DROPSET_NODE_KRAKEN_KEY_ID", KRAKEN_KEY_ID.to_owned()),
            (
                "DROPSET_NODE_COINBASE_SECRET",
                STANDARD.encode(COINBASE_SECRET),
            ),
            (
                "DROPSET_NODE_KRAKEN_SECRETS",
                STANDARD.encode(KRAKEN_SECRET),
            ),
        ],
        // A secret set but empty.
        vec![
            ("DROPSET_NODE_DB_HOST", "db".to_owned()),
            ("DROPSET_NODE_DB_NAME", "dropset".to_owned()),
            ("DROPSET_NODE_DB_PASSWORD", " \n".to_owned()),
        ],
    ]
}

/// A secret whose value is not UTF-8, its fake inside the bad bytes.
fn not_utf8() -> Vec<(OsString, OsString)> {
    use std::os::unix::ffi::OsStringExt;
    let mut bytes = DB_PASSWORD.as_bytes().to_vec();
    bytes.push(0xff);
    let mut env = snap(&[
        ("DROPSET_NODE_DB_HOST", "db".to_owned()),
        ("DROPSET_NODE_DB_NAME", "dropset".to_owned()),
    ]);
    env.push((
        OsString::from("DROPSET_NODE_DB_PASSWORD"),
        OsString::from_vec(bytes),
    ));
    env
}

/// The `Debug` name of an error's variant, the kind the canary must drive.
fn kind(error: &SettingsError) -> String {
    format!("{error:?}")
        .split(|c: char| !c.is_ascii_alphanumeric())
        .next()
        .unwrap_or_default()
        .to_owned()
}

/// Every error kind a secret's value can reach, and `MissingRegion`, which
/// the first broken environment also trips; the canary must drive each.
/// The match has no wildcard arm, so a new kind does not compile until it
/// is sorted here as driven or not; build it in the array below too, and
/// drive it in `broken` when it is driven.
fn settings_kinds() -> BTreeSet<String> {
    use crate::settings::{NameKind, SettingsError as E};
    let driven = |error: &E| match error {
        E::Empty { .. }
        | E::NotUtf8 { .. }
        | E::Unknown { .. }
        | E::MissingRegion
        | E::RpcEmpty { .. }
        | E::RpcNotUrl { .. }
        | E::RpcScheme { .. }
        | E::RpcNoHost { .. }
        | E::RpcRepeats { .. }
        | E::RpcShape { .. }
        | E::RpcMissing { .. }
        | E::GeyserEntry { .. }
        | E::HalfPair { .. }
        | E::KrakenKeyId
        | E::KrakenSecret
        | E::CoinbaseKeyId
        | E::CoinbaseSecret => Some(kind(error)),
        // Kinds only the plain settings reach; no secret's value does.
        E::Required { .. }
        | E::NotWholeNumber { .. }
        | E::OutOfRange { .. }
        | E::UnknownModule { .. }
        | E::RepeatedModule { .. }
        | E::EmptyModuleEntry { .. }
        | E::BadName { .. }
        | E::UnknownDbMode { .. } => None,
        // Reached by any database variable's presence, the password's
        // included, never by a value, and carries the variable's name alone.
        E::NoDatabase { .. } => None,
    };
    let empty = String::new;
    let (entry, of) = (1, 1);
    [
        E::Required { var: "" },
        E::Empty { var: empty() },
        E::NotUtf8 { var: empty() },
        E::Unknown { var: empty() },
        E::NotWholeNumber {
            var: empty(),
            value: empty(),
        },
        E::OutOfRange {
            var: empty(),
            value: empty(),
            min: 0,
            max: 0,
        },
        E::UnknownModule { name: empty() },
        E::RepeatedModule { name: empty() },
        E::EmptyModuleEntry { entry },
        E::BadName {
            var: "",
            kind: NameKind::Host,
            value: empty(),
        },
        E::MissingRegion,
        E::UnknownDbMode { value: empty() },
        E::NoDatabase { var: "" },
        E::RpcEmpty {
            var: empty(),
            entry,
            of,
        },
        E::RpcNotUrl {
            var: empty(),
            entry,
            of,
        },
        E::RpcScheme {
            var: empty(),
            entry,
            of,
        },
        E::RpcNoHost {
            var: empty(),
            entry,
            of,
        },
        E::RpcRepeats {
            var: empty(),
            entry,
            of,
            first: 1,
        },
        E::RpcShape {
            var: empty(),
            entry,
            of,
        },
        E::RpcMissing {
            var: empty(),
            chain: empty(),
        },
        E::GeyserEntry {
            var: empty(),
            entry,
            of,
            fault: crate::settings::GeyserFault::Empty,
        },
        E::HalfPair { var: "", other: "" },
        E::KrakenKeyId,
        E::KrakenSecret,
        E::CoinbaseKeyId,
        E::CoinbaseSecret,
    ]
    .iter()
    .filter_map(driven)
    .collect()
}

/// The fake secrets, or any piece of one longer than eight characters,
/// found in `output`.
fn leaks(output: &str) -> Vec<String> {
    let mut found = Vec::new();
    for fake in fakes() {
        let chars: Vec<char> = fake.chars().collect();
        for piece in chars.windows(9) {
            let piece: String = piece.iter().collect();
            if output.contains(&piece) {
                found.push(piece);
            }
        }
    }
    found
}

/// Every `SignError` kind, which `signing` must drive. The match has no
/// wildcard arm, so a new kind does not compile until it is listed here;
/// list it in the array below too, and drive it in `signing`.
fn sign_kinds() -> BTreeSet<String> {
    use super::sign::SignError::{self, CoinbaseKeyPair, KrakenKeyId, Request};
    let listed = |kind: SignError| match kind {
        Request | KrakenKeyId | CoinbaseKeyPair => format!("{kind:?}"),
    };
    [Request, KrakenKeyId, CoinbaseKeyPair]
        .into_iter()
        .map(listed)
        .collect()
}

/// The output of both signing functions on the fake credentials: each
/// success's `Debug`, and each error by `Display` and `Debug`. The fake
/// Coinbase key's halves do not match, so a matched pair is built from its
/// seed for the success.
fn signing(
    kraken: &super::KrakenCredentials,
    coinbase: &super::CoinbaseCredentials,
) -> Vec<String> {
    use secrecy::{SecretBox, SecretString};

    use super::sign::{SignError, UnixSecs};

    let mut output = Vec::new();
    let mut errors: Vec<SignError> = Vec::new();
    let now = UnixSecs(1_765_000_000);

    let auth = kraken.sign("/0/private/Balance", 1, "nonce=1");
    output.push(format!("{:?}", auth.expect("the fake signs")));
    errors.extend(kraken.sign("no slash", 1, "nonce=1").err());
    let bad_id = super::KrakenCredentials::new(
        SecretString::from(format!("{KRAKEN_KEY_ID}\n")),
        super::kraken_secret(&STANDARD.encode(KRAKEN_SECRET)).expect("valid"),
    );
    errors.extend(bad_id.sign("/0/private/Balance", 1, "nonce=1").err());

    errors.extend(coinbase.jwt("GET", "api.coinbase.com", "/x", now).err());
    let seed: [u8; 32] = COINBASE_SECRET[..32].try_into().expect("32 bytes");
    let pair = ed25519_dalek::SigningKey::from_bytes(&seed).to_keypair_bytes();
    let matched = super::CoinbaseCredentials::new(
        super::coinbase_key_id(COINBASE_KEY_ID).expect("valid"),
        SecretBox::new(Box::new(pair)),
    );
    let token = matched.jwt("GET", "api.coinbase.com", "/x", now);
    output.push(format!("{:?}", token.expect("the matched pair signs")));
    errors.extend(matched.jwt("get", "api.coinbase.com", "/x", now).err());

    let driven: BTreeSet<String> = errors.iter().map(|e| format!("{e:?}")).collect();
    assert_eq!(driven, sign_kinds(), "every signing error kind is driven");
    output.extend(errors.iter().map(|e| format!("{e} {e:?}")));
    output
}

/// The failover cursor over the populated two-entry list: every move's log
/// line and `Debug`, through every cause on both sides, a backoff, a
/// failure while backed off, a late report about an entry already left,
/// and a second round from entry 1.
fn failover_lines(list: &super::RpcEndpoints) -> Vec<String> {
    use super::failover::{Failover, FailoverCause, Next};
    use super::RpcSide::{Http, Ws};

    let mut cursor = Failover::new("base", list);
    let mut at = cursor.start();
    let mut output = vec![format!("{at:?}")];
    cursor.connected();
    let late = &list.0[0];
    let first = [
        (Http, FailoverCause::Connect),
        (Ws, FailoverCause::Timeout),
        (Http, FailoverCause::Auth),
        (Ws, FailoverCause::RateLimit),
    ];
    let second = [(Ws, FailoverCause::Server), (Http, FailoverCause::Server)];
    for (round, moves) in [&first[..], &second[..]].into_iter().enumerate() {
        if round > 0 {
            at = cursor.start();
            output.push(format!("{at:?}"));
        }
        for (i, &(side, cause)) in moves.iter().enumerate() {
            let step = cursor.failed(at, side, cause);
            output.push(format!("{} {step:?}", step.line.as_deref().unwrap_or("")));
            if let Next::Try(next) = step.next {
                at = next;
            }
            if round == 0 && i == 0 {
                let stale = cursor.failed(late, Ws, FailoverCause::Connect);
                assert!(matches!(stale.next, Next::Stay), "{stale:?}");
                output.push(format!("{stale:?}"));
            }
        }
    }
    output.push(format!("{cursor:?}"));
    output
}

/// The Geyser list's cursor: a move, a backoff, and its `Debug`.
fn geyser_failover_lines(list: &super::GeyserEndpoints) -> Vec<String> {
    use super::failover::{Failover, FailoverCause, Next, Stream};

    let mut cursor = Failover::new("solana", list);
    let mut at = cursor.start();
    let mut output = vec![format!("{at:?}")];
    for cause in [FailoverCause::Auth, FailoverCause::Timeout] {
        let step = cursor.failed(at, Stream, cause);
        output.push(format!("{} {step:?}", step.line.as_deref().unwrap_or("")));
        if let Next::Try(next) = step.next {
            at = next;
        }
    }
    output.push(format!("{cursor:?}"));
    output
}

/// `geyser_connect`'s error on a local entry under each header name, on a
/// port nothing listens on, so the connect is refused at once.
fn geyser_connect_errors() -> Vec<String> {
    let port = std::net::TcpListener::bind("127.0.0.1:0")
        .and_then(|listener| listener.local_addr())
        .expect("a free local port")
        .port();
    let list = super::parse_geyser(
        "DROPSET_NODE_GEYSER_SOLANA",
        &format!(
            "http://127.0.0.1:{port}/?x-token={GEYSER_KEY},\
             http://localhost:{port}/?x-api-key={GEYSER_KEY}"
        ),
    )
    .expect("valid");
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("a runtime");
    list.iter()
        .map(
            |url| match runtime.block_on(super::endpoint::geyser_connect(url)) {
                Ok(_) => panic!("nothing listens on {url}"),
                Err(error) => error,
            },
        )
        .collect()
}

#[test]
fn no_fake_secret_reaches_any_output() {
    let mut output = Vec::new();

    // The start log and the `Debug` of every type, settings first.
    let settings = Settings::from_env(snap(&populated())).expect("the populated env is valid");
    let rendered = |line: &Line| render(line, UNIX_EPOCH);
    output.extend(settings.log_lines().iter().map(rendered));
    output.push(format!("{settings:?}"));
    let list = super::parse_rpc("DROPSET_NODE_RPC_BASE", &rpc_base()).expect("valid");
    output.push(format!("{list:?}"));
    for endpoint in list.iter() {
        output.push(format!("{endpoint:?} {} {}", endpoint.http, endpoint.ws));
    }
    output.extend(failover_lines(&list));
    let geyser =
        super::parse_geyser("DROPSET_NODE_GEYSER_SOLANA", &geyser_solana()).expect("valid");
    output.push(format!("{geyser:?}"));
    output.extend(geyser.iter().map(ToString::to_string));
    output.extend(geyser_failover_lines(&geyser));
    let kraken = super::KrakenCredentials::new(
        super::kraken_key_id(KRAKEN_KEY_ID).expect("valid"),
        super::kraken_secret(&STANDARD.encode(KRAKEN_SECRET)).expect("valid"),
    );
    let coinbase = super::CoinbaseCredentials::new(
        super::coinbase_key_id(COINBASE_KEY_ID).expect("valid"),
        super::coinbase_secret(&STANDARD.encode(COINBASE_SECRET)).expect("valid"),
    );
    output.push(format!("{kraken:?} {coinbase:?}"));

    // The signing functions: what each returns, and every error it can give.
    output.extend(signing(&kraken, &coinbase));

    // Every error a secret's value can reach, by `Display` and `Debug`.
    let mut errors: Vec<SettingsError> = Vec::new();
    let envs = broken()
        .into_iter()
        .map(|env| snap(&env))
        .chain([not_utf8()]);
    for env in envs {
        errors.extend(Settings::from_env(env).expect_err("the env is broken"));
    }
    errors.extend(
        settings
            .check_chains(&["base", "solana"], &["base", "solana"])
            .expect_err("solana has no RPC list, base no Geyser list"),
    );
    output.extend(settings.unmatched_rpc_lines(&[]).iter().map(rendered));
    let driven: BTreeSet<String> = errors.iter().map(kind).collect();
    assert_eq!(driven, settings_kinds(), "every error kind is driven");
    for error in &errors {
        output.push(format!("{error} {error:?}"));
    }

    // `redact` on a real client error, which itself carries the key.
    let error = client_error(&url("rpc.example"));
    assert!(!leaks(&error.to_string()).is_empty(), "the raw error leaks");
    output.push(redact(error));

    // The Geyser constructor's errors, on a refused connect.
    let refused = geyser_connect_errors();
    assert_eq!(refused.len(), 2, "{refused:?}");
    for (line, host) in refused.iter().zip(["127.0.0.1:", "localhost:"]) {
        assert!(
            line.starts_with(&format!("geyser connect to {host}")) && line.contains("failed"),
            "{line}"
        );
    }
    output.extend(refused);

    let output = output.join("\n");
    let found = leaks(&output);
    assert!(found.is_empty(), "fake secrets leaked: {found:?}\n{output}");
}
