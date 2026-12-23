//! The sink that stores records in the node's PostgreSQL database, in the
//! four `record_` tables of migration 2 and the two raw tables of migration
//! 3. See `docs/node/writer.md`, "The sinks".
//!
//! One connection at most, opened inside `write` and kept from one write to
//! the next; a write that does not finish throws it away. Each batch is one
//! transaction with one `INSERT` per kind present, its rows sent as one
//! array per column and every insert ending `ON CONFLICT DO NOTHING`, so a
//! record already stored is success.

#[cfg(test)]
mod tests;

use std::sync::Arc;

use sqlx::{Connection, PgConnection};

use super::{Sink, SinkError};
use crate::db::{self, Opener};
use crate::model::{Mark, Side, StateVersion, Status, UnixMicros};
use crate::records::queue::VenueKind;
use crate::records::{amount_digits, NodeEvent, Record, RecordSender, Stamped};
use crate::retention::days::Day;
use crate::state::Clock;
use crate::writer::run::KindOf;

/// A time sent as whole microseconds, made a `TIMESTAMPTZ` exactly: each
/// product is of an integer below 2^53, so no step rounds.
macro_rules! micros {
    ($column:literal) => {
        concat!(
            "(TIMESTAMPTZ 'epoch' + (",
            $column,
            " / 1000000) * INTERVAL '1 second' + (",
            $column,
            " % 1000000) * INTERVAL '1 microsecond')"
        )
    };
}

const INSERT_NODE: &str = concat!(
    "INSERT INTO record_node (run, seq, event, at, version, build) ",
    "SELECT r.run, r.seq, r.event, ",
    micros!("r.at"),
    ", r.version, r.build ",
    "FROM UNNEST($1::BIGINT[], $2::BIGINT[], $3::TEXT[], $4::BIGINT[], ",
    "$5::TEXT[], $6::TEXT[]) AS r (run, seq, event, at, version, build) ",
    "ON CONFLICT (run, seq) DO NOTHING"
);

const INSERT_GAP: &str = concat!(
    "INSERT INTO record_gap (run, seq, dropped_raw, dropped_kept, ",
    "dropped_bytes, first_seq, last_seq, dropped_from, dropped_to) ",
    "SELECT r.run, r.seq, r.dropped_raw, r.dropped_kept, r.dropped_bytes, ",
    "r.first_seq, r.last_seq, ",
    micros!("r.dropped_from"),
    ", ",
    micros!("r.dropped_to"),
    " FROM UNNEST($1::BIGINT[], $2::BIGINT[], $3::BIGINT[], $4::BIGINT[], ",
    "$5::BIGINT[], $6::BIGINT[], $7::BIGINT[], $8::BIGINT[], $9::BIGINT[]) ",
    "AS r (run, seq, dropped_raw, dropped_kept, dropped_bytes, first_seq, ",
    "last_seq, dropped_from, dropped_to) ",
    "ON CONFLICT (run, seq) DO NOTHING"
);

const INSERT_STATUS: &str = concat!(
    "INSERT INTO record_status (run, seq, market, status, reason, previous, ",
    "previous_reason, at) ",
    "SELECT r.run, r.seq, r.market, r.status, r.reason, r.previous, ",
    "r.previous_reason, ",
    micros!("r.at"),
    " FROM UNNEST($1::BIGINT[], $2::BIGINT[], $3::TEXT[], $4::TEXT[], ",
    "$5::TEXT[], $6::TEXT[], $7::TEXT[], $8::BIGINT[]) ",
    "AS r (run, seq, market, status, reason, previous, previous_reason, at) ",
    "ON CONFLICT (run, seq) DO NOTHING"
);

const INSERT_PRINT: &str = concat!(
    "INSERT INTO record_print (run, seq, market, version_generation, ",
    "version_count, version_mark, venue_time, received, side, amount_base, ",
    "amount_quote, base_decimals, quote_decimals, trade_id) ",
    "SELECT r.run, r.seq, r.market, r.version_generation, r.version_count, ",
    "r.version_mark, ",
    micros!("r.venue_time"),
    ", ",
    micros!("r.received"),
    ", r.side, r.amount_base, r.amount_quote, r.base_decimals, ",
    "r.quote_decimals, r.trade_id ",
    "FROM UNNEST($1::BIGINT[], $2::BIGINT[], $3::TEXT[], $4::BIGINT[], ",
    "$5::BIGINT[], $6::TEXT[], $7::BIGINT[], $8::BIGINT[], $9::TEXT[], ",
    "$10::TEXT[], $11::TEXT[], $12::SMALLINT[], $13::SMALLINT[], $14::TEXT[]) ",
    "AS r (run, seq, market, version_generation, version_count, version_mark, ",
    "venue_time, received, side, amount_base, amount_quote, base_decimals, ",
    "quote_decimals, trade_id) ",
    "ON CONFLICT (run, seq) DO NOTHING"
);

/// The raw insert, the same for both raw tables but the table's name and
/// its key.
macro_rules! insert_raw {
    ($table:literal, $key:literal) => {
        concat!(
            "INSERT INTO ",
            $table,
            " (run, seq, venue, market, received, bytes) ",
            "SELECT r.run, r.seq, r.venue, r.market, ",
            micros!("r.received"),
            ", r.bytes ",
            "FROM UNNEST($1::BIGINT[], $2::BIGINT[], $3::TEXT[], $4::TEXT[], ",
            "$5::BIGINT[], $6::BYTEA[]) AS r (run, seq, venue, market, received, bytes) ",
            "ON CONFLICT ",
            $key,
            " DO NOTHING"
        )
    };
}

const INSERT_RAW_EXCHANGE: &str = insert_raw!("record_raw_exchange", "(received, run, seq)");
const INSERT_RAW_CHAIN: &str = insert_raw!("record_raw_chain", "(run, seq)");

/// The days' partitions attached to the exchange raw table, by name.
const ATTACHED_DAYS: &str = "\
    SELECT c.relname::text FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid \
    WHERE i.inhparent = 'record_raw_exchange'::regclass AND NOT i.inhdetachpending \
    AND c.relname = ANY($1)";

/// Stores each batch in PostgreSQL. Building it reaches for nothing; the
/// connection is opened at the first `write`.
///
/// A raw message goes to `record_raw_exchange` when the manifest gives its
/// venue as an exchange, and to `record_raw_chain` otherwise: a chain
/// venue's, and one whose venue the manifest does not list, kept for good,
/// as the drop count counts it kept. A `Sample` record has no table yet. It
/// is not stored and does not fail its batch: once the rest of the batch is
/// committed, each one is noted as a drop, so it shows in `records dropped`
/// and in the next gap record. An exchange raw message whose UTC day the
/// retention job has already dropped is noted the same way, a raw drop,
/// and the rest of its batch stored.
pub struct PostgresSink {
    opener: Arc<Opener>,
    kind_of: KindOf,
    records: RecordSender,
    /// Read for today's UTC day when a refusal may be a day not yet made.
    clock: Clock,
    /// The connection kept from the last write that finished.
    conn: Option<PgConnection>,
}

impl PostgresSink {
    /// The sink connecting through `opener`. `kind_of` gives a raw
    /// message's venue kind, and `records` is where a record not stored is
    /// noted as a drop.
    pub fn new(opener: Arc<Opener>, kind_of: KindOf, records: RecordSender) -> Self {
        Self {
            opener,
            kind_of,
            records,
            clock: Arc::new(UnixMicros::now),
            conn: None,
        }
    }

    /// The sink reading `clock` for today.
    #[cfg(test)]
    pub fn with_clock(mut self, clock: Clock) -> Self {
        self.clock = clock;
        self
    }

    /// Whether the record is an exchange raw message for one of `days`.
    fn falls_in(&self, stamped: &Stamped, days: &[String]) -> bool {
        match &stamped.record {
            Record::Raw {
                venue, received, ..
            } => {
                (self.kind_of)(venue) == Some(VenueKind::Exchange)
                    && days.contains(&Day::of(*received).table())
            }
            _ => false,
        }
    }
}

impl Sink for PostgresSink {
    async fn write(&mut self, batch: &[Stamped]) -> Result<(), SinkError> {
        let rows = Rows::of(batch, &self.kind_of)?;
        let mut late = Vec::new();
        if !rows.is_empty() {
            // Taken out, so a write that does not finish drops it.
            let mut conn = match self.conn.take() {
                Some(conn) => conn,
                None => db::connect(&self.opener)
                    .await
                    .map_err(|error| SinkError::Unavailable(error.to_string()))?,
            };
            let today = Day::of((self.clock)());
            let days = rows.exchange_days();
            if let Err(error) = rows.store(&mut conn).await {
                let gone = answer_raw(&mut conn, error, days, today).await?;
                // Stored again without the raw rows whose day is gone.
                let (lost, kept): (Vec<&Stamped>, Vec<&Stamped>) = batch
                    .iter()
                    .partition(|stamped| self.falls_in(stamped, &gone));
                let rows = Rows::of(kept, &self.kind_of)?;
                if let Err(error) = rows.store(&mut conn).await {
                    return Err(answer(error));
                }
                late = lost;
            }
            self.conn = Some(conn);
        }
        let no_table = batch
            .iter()
            .filter(|stamped| {
                matches!(
                    stamped.record,
                    Record::Sample { .. } | Record::TaskState { .. }
                )
            })
            .chain(late);
        self.records
            .not_stored(no_table, |venue| (self.kind_of)(venue));
        Ok(())
    }
}

/// `Rejected` only when PostgreSQL refused the data itself: SQLSTATE class
/// 22 (a bad value) or 23 (a broken constraint). Everything else, a missing
/// table among it, may pass once the store is put right.
fn answer(error: sqlx::Error) -> SinkError {
    let class = error
        .as_database_error()
        .and_then(|e| e.code())
        .map(|code| code.chars().take(2).collect::<String>());
    match class.as_deref() {
        Some("22" | "23") => SinkError::Rejected(error.to_string()),
        _ => SinkError::Unavailable(error.to_string()),
    }
}

/// The exceptions to `Rejected`: when a batch refused as `Rejected` holds
/// exchange raw messages, the database is asked whether each of their UTC
/// days has a partition, since a row whose day has none is refused the same
/// way. A missing day from `today` on is `Unavailable`, so the writer tries
/// again until the retention job has made it. An earlier missing day is
/// never made again: those days come back `Ok`, for the caller to store the
/// batch without their raw rows and note those as drops, so one late row
/// costs neither the batch's kept records nor a retry for ever. With no
/// day missing, the refusal stays `Rejected`. The connection is asked after
/// the failed transaction's rollback.
async fn answer_raw(
    conn: &mut PgConnection,
    error: sqlx::Error,
    days: Vec<String>,
    today: Day,
) -> Result<Vec<String>, SinkError> {
    let answered = answer(error);
    if days.is_empty() || !matches!(answered, SinkError::Rejected(_)) {
        return Err(answered);
    }
    let attached: Vec<String> = sqlx::query_scalar(ATTACHED_DAYS)
        .bind(&days)
        .fetch_all(&mut *conn)
        .await
        .map_err(|asked| {
            SinkError::Unavailable(format!("{answered}; asking for its days: {asked}"))
        })?;
    let missing: Vec<String> = days
        .into_iter()
        .filter(|day| !attached.contains(day))
        .collect();
    // Table names sort as their days do.
    let today = today.table();
    if let Some(day) = missing.iter().find(|day| **day >= today) {
        return Err(SinkError::Unavailable(format!(
            "{day} is not made yet: {answered}"
        )));
    }
    if missing.is_empty() {
        return Err(answered);
    }
    Ok(missing)
}

/// A whole number as `BIGINT`. One past its range can never be stored, so
/// it is refused here, as PostgreSQL would refuse it: sending it again
/// cannot help.
fn big(value: u64, what: &str) -> Result<i64, SinkError> {
    i64::try_from(value)
        .map_err(|_| SinkError::Rejected(format!("{what} {value} does not fit a BIGINT")))
}

fn time(value: UnixMicros, what: &str) -> Result<i64, SinkError> {
    big(value.0, what)
}

/// Every word the sink stores, one function per type. A renamed variant
/// cannot change a stored word: the words are spelled here, and the tests
/// list each one.
pub mod words {
    use super::*;

    pub fn event(event: NodeEvent) -> &'static str {
        match event {
            NodeEvent::Started => "started",
            NodeEvent::Stopped => "stopped",
        }
    }

    /// The status word, and the reason's spelling exactly when excluded.
    pub fn status(status: Status) -> (&'static str, Option<&'static str>) {
        match status {
            Status::Syncing => ("syncing", None),
            Status::Live => ("live", None),
            Status::Excluded(reason) => ("excluded", Some(reason.as_str())),
        }
    }

    pub fn side(side: Side) -> &'static str {
        match side {
            Side::SellBase => "sell_base",
            Side::BuyBase => "buy_base",
        }
    }

    /// The version label's mark in its one spelling.
    pub fn mark(mark: Mark) -> String {
        match mark {
            Mark::Sequence(n) => format!("sequence:{n}"),
            Mark::Checksum(n) => format!("checksum:{n}"),
            Mark::Slot(n) => format!("slot:{n}"),
            Mark::Block {
                number,
                hash,
                log_index,
            } => {
                let hex: String = hash.iter().map(|byte| format!("{byte:02x}")).collect();
                format!("block:{number}:{hex}:{log_index}")
            }
        }
    }
}

/// One batch as arrays, one per column of each table.
#[derive(Default)]
struct Rows {
    node: NodeRows,
    gap: GapRows,
    status: StatusRows,
    print: PrintRows,
    raw_exchange: RawRows,
    raw_chain: RawRows,
}

#[derive(Default)]
struct RawRows {
    run: Vec<i64>,
    seq: Vec<i64>,
    venue: Vec<String>,
    market: Vec<Option<String>>,
    received: Vec<i64>,
    bytes: Vec<Vec<u8>>,
}

#[derive(Default)]
struct NodeRows {
    run: Vec<i64>,
    seq: Vec<i64>,
    event: Vec<&'static str>,
    at: Vec<i64>,
    version: Vec<String>,
    build: Vec<String>,
}

#[derive(Default)]
struct GapRows {
    run: Vec<i64>,
    seq: Vec<i64>,
    dropped_raw: Vec<i64>,
    dropped_kept: Vec<i64>,
    dropped_bytes: Vec<i64>,
    first_seq: Vec<i64>,
    last_seq: Vec<i64>,
    dropped_from: Vec<i64>,
    dropped_to: Vec<i64>,
}

#[derive(Default)]
struct StatusRows {
    run: Vec<i64>,
    seq: Vec<i64>,
    market: Vec<String>,
    status: Vec<&'static str>,
    reason: Vec<Option<&'static str>>,
    previous: Vec<Option<&'static str>>,
    previous_reason: Vec<Option<&'static str>>,
    at: Vec<i64>,
}

#[derive(Default)]
struct PrintRows {
    run: Vec<i64>,
    seq: Vec<i64>,
    market: Vec<String>,
    version_generation: Vec<Option<i64>>,
    version_count: Vec<Option<i64>>,
    version_mark: Vec<Option<String>>,
    venue_time: Vec<Option<i64>>,
    received: Vec<i64>,
    side: Vec<&'static str>,
    amount_base: Vec<String>,
    amount_quote: Vec<String>,
    base_decimals: Vec<i16>,
    quote_decimals: Vec<i16>,
    trade_id: Vec<Option<String>>,
}

impl Rows {
    fn of<'a>(
        batch: impl IntoIterator<Item = &'a Stamped>,
        kind_of: &KindOf,
    ) -> Result<Rows, SinkError> {
        let mut rows = Rows::default();
        for stamped in batch {
            rows.push(stamped, kind_of)?;
        }
        Ok(rows)
    }

    fn is_empty(&self) -> bool {
        self.node.run.is_empty()
            && self.gap.run.is_empty()
            && self.status.run.is_empty()
            && self.print.run.is_empty()
            && self.raw_exchange.run.is_empty()
            && self.raw_chain.run.is_empty()
    }

    /// The partitions the batch's exchange raw messages fall in, each once.
    fn exchange_days(&self) -> Vec<String> {
        let mut days: Vec<String> = self
            .raw_exchange
            .received
            .iter()
            .map(|micros| Day::of_micros(*micros).table())
            .collect();
        days.sort();
        days.dedup();
        days
    }

    fn push(&mut self, stamped: &Stamped, kind_of: &KindOf) -> Result<(), SinkError> {
        let run = time(stamped.run, "run")?;
        let seq = big(stamped.seq, "seq")?;
        // No wildcard arm: a new kind must not compile without a table.
        match &stamped.record {
            Record::Node {
                event,
                at,
                version,
                build,
            } => {
                let rows = &mut self.node;
                rows.at.push(time(*at, "at")?);
                rows.run.push(run);
                rows.seq.push(seq);
                rows.event.push(words::event(*event));
                rows.version.push(version.clone());
                rows.build.push(build.clone());
            }
            Record::Gap {
                dropped_raw,
                dropped_kept,
                dropped_bytes,
                first_seq,
                last_seq,
                from,
                to,
            } => {
                let rows = &mut self.gap;
                rows.dropped_raw.push(big(*dropped_raw, "dropped_raw")?);
                rows.dropped_kept.push(big(*dropped_kept, "dropped_kept")?);
                rows.dropped_bytes
                    .push(big(*dropped_bytes, "dropped_bytes")?);
                rows.first_seq.push(big(*first_seq, "first_seq")?);
                rows.last_seq.push(big(*last_seq, "last_seq")?);
                rows.dropped_from.push(time(*from, "dropped_from")?);
                rows.dropped_to.push(time(*to, "dropped_to")?);
                rows.run.push(run);
                rows.seq.push(seq);
            }
            Record::Status {
                market,
                status,
                previous,
                at,
            } => {
                let rows = &mut self.status;
                rows.at.push(time(*at, "at")?);
                let (word, reason) = words::status(*status);
                let (previous, previous_reason) = match previous.map(words::status) {
                    Some((word, reason)) => (Some(word), reason),
                    None => (None, None),
                };
                rows.run.push(run);
                rows.seq.push(seq);
                rows.market.push(market.as_str().to_owned());
                rows.status.push(word);
                rows.reason.push(reason);
                rows.previous.push(previous);
                rows.previous_reason.push(previous_reason);
            }
            Record::Print {
                market,
                version,
                venue_time,
                received,
                side,
                amount_base,
                amount_quote,
                base_decimals,
                quote_decimals,
                trade_id,
            } => {
                let rows = &mut self.print;
                let venue_time = venue_time.map(|t| time(t, "venue_time")).transpose()?;
                rows.venue_time.push(venue_time);
                rows.received.push(time(*received, "received")?);
                let (generation, count, mark) = match version {
                    Some(StateVersion {
                        generation,
                        count,
                        mark,
                    }) => (
                        Some(i64::from(*generation)),
                        Some(big(*count, "version_count")?),
                        Some(words::mark(*mark)),
                    ),
                    None => (None, None, None),
                };
                rows.version_generation.push(generation);
                rows.version_count.push(count);
                rows.version_mark.push(mark);
                rows.run.push(run);
                rows.seq.push(seq);
                rows.market.push(market.as_str().to_owned());
                rows.side.push(words::side(*side));
                rows.amount_base.push(amount_digits(*amount_base));
                rows.amount_quote.push(amount_digits(*amount_quote));
                rows.base_decimals.push(i16::from(*base_decimals));
                rows.quote_decimals.push(i16::from(*quote_decimals));
                rows.trade_id.push(trade_id.clone());
            }
            Record::Raw {
                venue,
                market,
                received,
                bytes,
            } => {
                let rows = match kind_of(venue) {
                    Some(VenueKind::Exchange) => &mut self.raw_exchange,
                    Some(VenueKind::Chain) | None => &mut self.raw_chain,
                };
                rows.received.push(time(*received, "received")?);
                rows.run.push(run);
                rows.seq.push(seq);
                rows.venue.push(venue.as_str().to_owned());
                rows.market
                    .push(market.as_ref().map(|m| m.as_str().to_owned()));
                rows.bytes.push(bytes.to_vec());
            }
            // Not stored until its table exists; noted as a drop once the
            // batch is committed.
            Record::Sample { .. } | Record::TaskState { .. } => {}
        }
        Ok(())
    }

    /// One transaction, one insert per kind present, `Ok` only after the
    /// commit. A cancel or an error drops the transaction uncommitted.
    async fn store(self, conn: &mut PgConnection) -> Result<(), sqlx::Error> {
        let mut tx = conn.begin().await?;
        let Rows {
            node,
            gap,
            status,
            print,
            raw_exchange,
            raw_chain,
        } = self;
        for (sql, raw) in [
            (INSERT_RAW_EXCHANGE, raw_exchange),
            (INSERT_RAW_CHAIN, raw_chain),
        ] {
            if !raw.run.is_empty() {
                sqlx::query(sql)
                    .bind(raw.run)
                    .bind(raw.seq)
                    .bind(raw.venue)
                    .bind(raw.market)
                    .bind(raw.received)
                    .bind(raw.bytes)
                    .execute(&mut *tx)
                    .await?;
            }
        }
        if !node.run.is_empty() {
            sqlx::query(INSERT_NODE)
                .bind(node.run)
                .bind(node.seq)
                .bind(node.event)
                .bind(node.at)
                .bind(node.version)
                .bind(node.build)
                .execute(&mut *tx)
                .await?;
        }
        if !gap.run.is_empty() {
            sqlx::query(INSERT_GAP)
                .bind(gap.run)
                .bind(gap.seq)
                .bind(gap.dropped_raw)
                .bind(gap.dropped_kept)
                .bind(gap.dropped_bytes)
                .bind(gap.first_seq)
                .bind(gap.last_seq)
                .bind(gap.dropped_from)
                .bind(gap.dropped_to)
                .execute(&mut *tx)
                .await?;
        }
        if !status.run.is_empty() {
            sqlx::query(INSERT_STATUS)
                .bind(status.run)
                .bind(status.seq)
                .bind(status.market)
                .bind(status.status)
                .bind(status.reason)
                .bind(status.previous)
                .bind(status.previous_reason)
                .bind(status.at)
                .execute(&mut *tx)
                .await?;
        }
        if !print.run.is_empty() {
            sqlx::query(INSERT_PRINT)
                .bind(print.run)
                .bind(print.seq)
                .bind(print.market)
                .bind(print.version_generation)
                .bind(print.version_count)
                .bind(print.version_mark)
                .bind(print.venue_time)
                .bind(print.received)
                .bind(print.side)
                .bind(print.amount_base)
                .bind(print.amount_quote)
                .bind(print.base_decimals)
                .bind(print.quote_decimals)
                .bind(print.trade_id)
                .execute(&mut *tx)
                .await?;
        }
        tx.commit().await
    }
}
