//! UTC days, as the exchange raw table's partitions are cut: a day is a
//! count of whole days since 1970-01-01, its partition is named
//! `record_raw_exchange_YYYYMMDD`, and it holds the rows received from its
//! midnight to the next. The node reads no date library, so the calendar
//! conversion is here, in the proleptic Gregorian calendar.

use crate::model::UnixMicros;

/// The exchange raw table, whose partitions these days name.
pub const EXCHANGE_TABLE: &str = "record_raw_exchange";

/// The sample table, cut by the same days, `record_sample_YYYYMMDD`.
pub const SAMPLE_TABLE: &str = "record_sample";

const MICROS_PER_DAY: i64 = 86_400_000_000;

/// One UTC day, as days since 1970-01-01.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Day(pub i64);

impl Day {
    /// The day a time falls in, from microseconds since the epoch; a time
    /// before the epoch falls in a day below zero.
    pub fn of_micros(micros: i64) -> Day {
        Day(micros.div_euclid(MICROS_PER_DAY))
    }

    pub fn of(time: UnixMicros) -> Day {
        Day::of_micros(i64::try_from(time.0).unwrap_or(i64::MAX))
    }

    /// The day `n` days on.
    pub fn plus(self, n: i64) -> Day {
        Day(self.0 + n)
    }

    /// Year, month (1 to 12) and day of the month (1 to 31).
    pub fn civil(self) -> (i64, u32, u32) {
        // The standard days-to-civil conversion, on eras of 400 years.
        let z = self.0 + 719_468;
        let era = z.div_euclid(146_097);
        let doe = z.rem_euclid(146_097);
        let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let day = doy - (153 * mp + 2) / 5 + 1;
        let month = if mp < 10 { mp + 3 } else { mp - 9 };
        let year = yoe + era * 400 + i64::from(month <= 2);
        // Both are in range by construction: 1 to 12 and 1 to 31.
        (year, day_part(month), day_part(day))
    }

    /// The day of a date, or `None` for a date that does not exist.
    pub fn from_civil(year: i64, month: u32, day: u32) -> Option<Day> {
        if !(1..=12).contains(&month) || day < 1 || day > days_in(year, month) {
            return None;
        }
        let (month, day) = (i64::from(month), i64::from(day));
        let y = if month <= 2 { year - 1 } else { year };
        let era = y.div_euclid(400);
        let yoe = y.rem_euclid(400);
        let mp = if month > 2 { month - 3 } else { month + 9 };
        let doy = (153 * mp + 2) / 5 + day - 1;
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        Some(Day(era * 146_097 + doe - 719_468))
    }

    /// `YYYYMMDD`, the partition name's suffix.
    pub fn compact(self) -> String {
        let (year, month, day) = self.civil();
        format!("{year:04}{month:02}{day:02}")
    }

    /// `YYYY-MM-DD`, as a log line and a partition bound show it.
    pub fn iso(self) -> String {
        let (year, month, day) = self.civil();
        format!("{year:04}-{month:02}-{day:02}")
    }

    /// The day's partition of the exchange raw table.
    pub fn table(self) -> String {
        self.partition_of(EXCHANGE_TABLE)
    }

    /// The day's partition of the sample table.
    pub fn sample_table(self) -> String {
        self.partition_of(SAMPLE_TABLE)
    }

    /// The day's partition of `parent`, either table cut by days.
    pub fn partition_of(self, parent: &str) -> String {
        format!("{parent}_{}", self.compact())
    }

    /// The day a partition's name names, or `None` for any other name.
    pub fn from_table(name: &str) -> Option<Day> {
        let digits = name.strip_prefix(EXCHANGE_TABLE)?.strip_prefix('_')?;
        if digits.len() != 8 || !digits.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let year = digits[..4].parse().ok()?;
        let month = digits[4..6].parse().ok()?;
        let day = digits[6..].parse().ok()?;
        Day::from_civil(year, month, day)
    }
}

fn day_part(n: i64) -> u32 {
    u32::try_from(n).unwrap_or_else(|_| unreachable!("a month or day is 1 to 31"))
}

fn days_in(year: i64, month: u32) -> u32 {
    match month {
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_day_is_named_by_its_utc_date() {
        assert_eq!(Day(0).iso(), "1970-01-01");
        assert_eq!(Day(-1).iso(), "1969-12-31");
        // 2026-12-17, and the leap day of a year divisible by 400.
        assert_eq!(Day(20_804).table(), "record_raw_exchange_20261217");
        assert_eq!(Day::from_civil(2000, 2, 29).unwrap().iso(), "2000-02-29");
    }

    #[test]
    fn civil_and_back_agree_over_four_centuries() {
        for n in -73_000..73_000 {
            let (year, month, day) = Day(n).civil();
            assert_eq!(Day::from_civil(year, month, day), Some(Day(n)), "{n}");
            assert_eq!(Day::from_table(&Day(n).table()), Some(Day(n)), "{n}");
        }
    }

    #[test]
    fn a_time_falls_in_the_day_it_was_received() {
        // 2025-12-06T05:46:40.123456Z, and one microsecond before midnight.
        assert_eq!(
            Day::of(UnixMicros(1_765_000_000_123_456)).iso(),
            "2025-12-06"
        );
        assert_eq!(Day::of_micros(MICROS_PER_DAY - 1), Day(0));
        assert_eq!(Day::of_micros(-1), Day(-1));
    }

    #[test]
    fn only_a_partition_name_of_a_real_date_is_a_day() {
        for name in [
            "record_raw_exchange",
            "record_raw_exchange_2026121",
            "record_raw_exchange_202612170",
            "record_raw_exchange_20260230",
            "record_raw_exchange_2026-1217",
            "record_raw_chain_20261217",
        ] {
            assert_eq!(Day::from_table(name), None, "{name}");
        }
    }
}
