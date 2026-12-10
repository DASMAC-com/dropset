// cspell:word ordertype
// cspell:word XBTUSD

//! Site 1 of the two unwrap sites: signing. A credential is unwrapped here
//! to compute a signature or a token, and what leaves is a header value
//! flagged sensitive, which `HeaderValue`'s `Debug` prints as `Sensitive`.
//! Nothing here returns, logs or formats a secret, and no error carries
//! any of the text it was given. See `docs/node.md`, "Signing".

use std::fmt;

use base64::engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD};
use base64::Engine;
use ed25519_dalek::{Signer, SigningKey};
use hmac::{Hmac, Mac};
use http::HeaderValue;
use secrecy::ExposeSecret;
use sha2::{Digest, Sha256, Sha512};

use super::{CoinbaseCredentials, KrakenCredentials};

/// How long a Coinbase token lives, in seconds, as its documentation's
/// samples set it.
pub const COINBASE_TOKEN_SECS: u64 = 120;

/// A time in whole seconds since the Unix epoch.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct UnixSecs(pub u64);

/// The two headers a private Kraken request carries, both sensitive.
#[derive(Debug)]
pub struct KrakenAuth {
    /// `API-Key`: the key id.
    pub api_key: HeaderValue,
    /// `API-Sign`: the request's signature.
    pub api_sign: HeaderValue,
}

/// Why a request could not be signed. No variant carries any text, so an
/// error can be logged as it is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SignError {
    /// A request part cannot be signed: a host or path that is empty or
    /// holds anything but printable, non-space ASCII, a path not starting
    /// with `/`, and for Coinbase a method that is not upper-case letters, a
    /// host holding `/` or a path holding a query string.
    Request,
    /// Kraken's key id is not a valid header value. A parsed key id always
    /// is; this guards a credential built from an id that was never parsed.
    KrakenKeyId,
    /// Coinbase's 64-byte key does not hold the public key of its own
    /// seed, so it was pasted wrong.
    CoinbaseKeyPair,
}

impl fmt::Display for SignError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            SignError::Request => "the request's method, host or path cannot be signed",
            SignError::KrakenKeyId => "DROPSET_NODE_KRAKEN_KEY_ID is not a valid header value",
            SignError::CoinbaseKeyPair => {
                "DROPSET_NODE_COINBASE_SECRET's second half is not its seed's public key"
            }
        })
    }
}

impl std::error::Error for SignError {}

/// A header value flagged sensitive, or `None` if the text is not a valid
/// header value.
fn sensitive(text: &str) -> Option<HeaderValue> {
    let mut value = HeaderValue::from_str(text).ok()?;
    value.set_sensitive(true);
    Some(value)
}

/// One part of a request line: printable ASCII, no spaces.
fn is_part(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(|b| b.is_ascii_graphic())
}

fn is_path(path: &str) -> bool {
    path.starts_with('/') && is_part(path)
}

impl KrakenCredentials {
    /// Signs a private request (Kraken's Spot REST authentication guide):
    /// the HMAC-SHA512, keyed with the decoded secret, of `path` followed by
    /// the SHA-256 of `nonce` in decimal then `body`, base64-encoded. The
    /// `path` is the part from `/0/private`; `body` is the encoded form or
    /// JSON body, which must itself carry the same nonce.
    pub fn sign(&self, path: &str, nonce: u64, body: &str) -> Result<KrakenAuth, SignError> {
        if !is_path(path) {
            return Err(SignError::Request);
        }
        let api_key = sensitive(self.key_id.expose_secret()).ok_or(SignError::KrakenKeyId)?;
        let digest = Sha256::new()
            .chain_update(nonce.to_string())
            .chain_update(body)
            .finalize();
        let mut mac = Hmac::<Sha512>::new_from_slice(self.secret.expose_secret())
            .expect("HMAC takes a key of any length");
        mac.update(path.as_bytes());
        mac.update(&digest);
        let signature = STANDARD.encode(mac.finalize().into_bytes());
        let api_sign = sensitive(&signature).expect("base64 is a valid header value");
        Ok(KrakenAuth { api_key, api_sign })
    }
}

/// Sixteen random bytes in hex, the token header's `nonce`.
fn token_nonce() -> String {
    rand::random::<[u8; 16]>()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

impl CoinbaseCredentials {
    /// The `Authorization` header for one request: `Bearer ` and an EdDSA
    /// token living [`COINBASE_TOKEN_SECS`] from `now`. Its header and
    /// claims are those of Coinbase's "JWT Authentication" page: the key id
    /// as `kid` and `sub`, a random `nonce`, `iss` `cdp`, `aud`
    /// `["cdp_service"]`, `nbf` and `exp`, and `uri` the method, a space,
    /// then the host and path (`GET api.coinbase.com/api/v3/...`). The token
    /// is built here from its three base64url segments, with no JWT crate,
    /// so the key never leaves this file.
    ///
    /// `path` carries no query string. The Advanced Trade pages do not say
    /// whether `uri` covers one; Coinbase's Derivatives API page says query
    /// parameters are not signed, so a `?` is refused rather than guessed.
    /// A request with a query signs its bare path and sends the query
    /// alongside; no attended call has yet confirmed Coinbase accepts that.
    pub fn jwt(
        &self,
        method: &str,
        host: &str,
        path: &str,
        now: UnixSecs,
    ) -> Result<HeaderValue, SignError> {
        let method_ok = !method.is_empty() && method.bytes().all(|b| b.is_ascii_uppercase());
        let host_ok = is_part(host) && !host.contains('/');
        if !method_ok || !host_ok || !is_path(path) || path.contains('?') {
            return Err(SignError::Request);
        }
        let key = SigningKey::from_keypair_bytes(self.secret.expose_secret())
            .map_err(|_| SignError::CoinbaseKeyPair)?;
        let key_id = self.key_id.expose_secret();
        let header = serde_json::json!({
            "alg": "EdDSA",
            "kid": key_id,
            "nonce": token_nonce(),
            "typ": "JWT",
        });
        let claims = serde_json::json!({
            "aud": ["cdp_service"],
            "exp": now.0.saturating_add(COINBASE_TOKEN_SECS),
            "iss": "cdp",
            "nbf": now.0,
            "sub": key_id,
            "uri": format!("{method} {host}{path}"),
        });
        let signed = format!(
            "{}.{}",
            URL_SAFE_NO_PAD.encode(header.to_string()),
            URL_SAFE_NO_PAD.encode(claims.to_string())
        );
        let signature = URL_SAFE_NO_PAD.encode(key.sign(signed.as_bytes()).to_bytes());
        Ok(sensitive(&format!("Bearer {signed}.{signature}"))
            .expect("base64url and dots are a valid header value"))
    }
}

#[cfg(test)]
mod tests {
    use ed25519_dalek::{Signature, Verifier};
    use secrecy::{SecretBox, SecretString};
    use serde_json::Value;

    use super::*;

    // Kraken's guide's worked example: a limit order, buy 1.25 XBTUSD.
    const EXAMPLE_SECRET: &str =
        "kQH5HW/8p1uGOVjbgWA7FunAmGO8lsSUXNsu3eow76sz84Q18fWxnyRzBHCd3pd5nE9qa99HAZtuZuj6F1huXg==";
    const EXAMPLE_NONCE: u64 = 1_616_492_376_594;
    const EXAMPLE_BODY: &str =
        "nonce=1616492376594&ordertype=limit&pair=XBTUSD&price=37500&type=buy&volume=1.25";
    const EXAMPLE_PATH: &str = "/0/private/AddOrder";
    const EXAMPLE_SIGN: &str =
        "4/dpxb3iT4tp/ZCVEwSnEsLxx0bqyhLpdfOpc6fn7OR8+UClSV5n9E6aSS8MPtnRfp32bAb0nmbRn6H8ndwLUQ==";

    const KEY_ID: &str = "3f9c2b71-0d4e-4a8b-9c1f-6e2d7a5b8c90";

    fn kraken(key_id: &str) -> KrakenCredentials {
        KrakenCredentials::new(
            SecretString::from(key_id),
            super::super::kraken_secret(EXAMPLE_SECRET).expect("the example secret is valid"),
        )
    }

    fn coinbase(pair: [u8; 64]) -> CoinbaseCredentials {
        CoinbaseCredentials::new(SecretString::from(KEY_ID), SecretBox::new(Box::new(pair)))
    }

    /// A key generated in the test, and its 64-byte form: seed, then public.
    fn test_key() -> (SigningKey, [u8; 64]) {
        let key = SigningKey::from_bytes(&rand::random::<[u8; 32]>());
        let pair = key.to_keypair_bytes();
        (key, pair)
    }

    fn segment(text: &str) -> Value {
        let bytes = URL_SAFE_NO_PAD.decode(text).expect("a base64url segment");
        serde_json::from_slice(&bytes).expect("a JSON segment")
    }

    #[test]
    fn kraken_matches_the_guides_worked_example() {
        let auth = kraken("Abc+/=123")
            .sign(EXAMPLE_PATH, EXAMPLE_NONCE, EXAMPLE_BODY)
            .expect("the example signs");
        assert_eq!(auth.api_sign, EXAMPLE_SIGN);
        assert_eq!(auth.api_key, "Abc+/=123");
        assert!(auth.api_key.is_sensitive() && auth.api_sign.is_sensitive());
        assert_eq!(
            format!("{auth:?}"),
            "KrakenAuth { api_key: Sensitive, api_sign: Sensitive }"
        );
    }

    #[test]
    fn kraken_refuses_a_bad_path_or_key_id() {
        for path in ["", "0/private/AddOrder", "/0/private/Add Order"] {
            assert_eq!(
                kraken("id").sign(path, 1, "nonce=1").unwrap_err(),
                SignError::Request
            );
        }
        assert_eq!(
            kraken("bad\nid")
                .sign(EXAMPLE_PATH, 1, "nonce=1")
                .unwrap_err(),
            SignError::KrakenKeyId
        );
    }

    #[test]
    fn coinbase_token_verifies_and_carries_the_documented_claims() {
        let (key, pair) = test_key();
        let now = UnixSecs(1_765_000_000);
        let value = coinbase(pair)
            .jwt("GET", "api.coinbase.com", "/api/v3/brokerage/accounts", now)
            .expect("the token builds");
        assert!(value.is_sensitive());
        let text = value.to_str().expect("ASCII");
        let token = text.strip_prefix("Bearer ").expect("a bearer value");
        let parts: Vec<&str> = token.split('.').collect();
        let [head, body, signature] = parts[..] else {
            panic!("a token is three segments");
        };

        let signature = URL_SAFE_NO_PAD.decode(signature).expect("base64url");
        let signature = Signature::from_slice(&signature).expect("64 bytes");
        key.verifying_key()
            .verify(format!("{head}.{body}").as_bytes(), &signature)
            .expect("the signature verifies with the public half");

        let head = segment(head);
        assert_eq!(head["alg"], "EdDSA");
        assert_eq!(head["typ"], "JWT");
        assert_eq!(head["kid"], KEY_ID);
        let nonce = head["nonce"].as_str().expect("a nonce");
        assert!(nonce.len() == 32 && nonce.bytes().all(|b| b.is_ascii_hexdigit()));
        assert_eq!(head.as_object().expect("an object").len(), 4);

        let claims = segment(body);
        assert_eq!(claims["sub"], KEY_ID);
        assert_eq!(claims["iss"], "cdp");
        assert_eq!(claims["aud"], serde_json::json!(["cdp_service"]));
        assert_eq!(claims["nbf"], now.0);
        assert_eq!(claims["exp"], now.0 + 120);
        assert_eq!(
            claims["uri"],
            "GET api.coinbase.com/api/v3/brokerage/accounts"
        );
        assert_eq!(claims.as_object().expect("an object").len(), 6);
    }

    #[test]
    fn coinbase_tokens_differ_by_their_nonce() {
        let (_, pair) = test_key();
        let credentials = coinbase(pair);
        let token = || {
            credentials
                .jwt("GET", "api.coinbase.com", "/x", UnixSecs(1))
                .expect("builds")
        };
        assert_ne!(token(), token());
    }

    #[test]
    fn coinbase_refuses_a_bad_request_or_a_mismatched_key() {
        let (_, pair) = test_key();
        for (method, host, path) in [
            ("get", "api.coinbase.com", "/x"),
            ("", "api.coinbase.com", "/x"),
            ("GET", "", "/x"),
            ("GET", "api.coinbase.com/x", "/y"),
            ("GET", "api.coinbase.com", "x"),
            ("GET", "api.coinbase.com", "/a b"),
            ("GET", "api.coinbase.com", "/x?limit=10"),
        ] {
            assert_eq!(
                coinbase(pair)
                    .jwt(method, host, path, UnixSecs(1))
                    .unwrap_err(),
                SignError::Request
            );
        }
        let mut mismatched = pair;
        mismatched[63] ^= 1;
        assert_eq!(
            coinbase(mismatched)
                .jwt("GET", "api.coinbase.com", "/x", UnixSecs(1))
                .unwrap_err(),
            SignError::CoinbaseKeyPair
        );
    }
}
