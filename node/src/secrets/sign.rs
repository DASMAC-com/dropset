//! Site 1 of the two unwrap sites: signing. A credential is unwrapped here
//! to compute a signature or a token, and what leaves is a header value
//! flagged sensitive. The signing functions, Kraken's and Coinbase's, land
//! with the signing task; until then this file unwraps nothing, and
//! `node/tests/secret_sites.rs` lists it as pending.
