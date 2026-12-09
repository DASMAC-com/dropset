//! How busy and how late each venue is. The state store will record each
//! venue instance's updates, resyncs and lags here inside `publish`, so no
//! adapter carries telemetry code, and the heartbeat will read them.
//! See `docs/node.md`, "The load counters".

pub mod histogram;
pub mod venue;
