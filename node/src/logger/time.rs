// cspell:word subsec

//! A line's `ts`: UTC, RFC 3339, exactly six decimal places and a `Z`, so
//! every stamp has the same width and lines sort as text.

use std::time::{SystemTime, UNIX_EPOCH};

/// `at` as `YYYY-MM-DDTHH:MM:SS.ffffffZ`. A time before 1970 (a clock set
/// wrong) is written as the epoch rather than failing the line.
pub fn rfc3339_micros(at: SystemTime) -> String {
    let since = at.duration_since(UNIX_EPOCH).unwrap_or_default();
    let secs = since.as_secs();
    let micros = since.subsec_micros();
    let (year, month, day) = civil_from_days(secs / 86_400);
    let of_day = secs % 86_400;
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{micros:06}Z",
        of_day / 3_600,
        of_day % 3_600 / 60,
        of_day % 60,
    )
}

/// The proleptic Gregorian date `days` after 1970-01-01, by the standard
/// days-to-civil-date algorithm, for days on or after the epoch.
fn civil_from_days(days: u64) -> (u64, u64, u64) {
    // Shift the epoch to 0000-03-01, so a leap day ends its 400-year era.
    let z = days + 719_468;
    let era = z / 146_097;
    let doe = z % 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + u64::from(month <= 2);
    (year, month, day)
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    fn at(secs: u64, micros: u32) -> SystemTime {
        UNIX_EPOCH + Duration::new(secs, micros * 1_000)
    }

    #[test]
    fn the_epoch_and_before_it() {
        assert_eq!(rfc3339_micros(UNIX_EPOCH), "1970-01-01T00:00:00.000000Z");
        let before = UNIX_EPOCH - Duration::from_secs(1);
        assert_eq!(rfc3339_micros(before), "1970-01-01T00:00:00.000000Z");
    }

    #[test]
    fn known_instants() {
        // 2026-11-30T14:03:22.123456Z, the spec's own example.
        assert_eq!(
            rfc3339_micros(at(1_796_047_402, 123_456)),
            "2026-11-30T14:03:22.123456Z"
        );
        // A leap day, and the last microsecond of a year.
        assert_eq!(
            rfc3339_micros(at(951_782_400, 0)),
            "2000-02-29T00:00:00.000000Z"
        );
        assert_eq!(
            rfc3339_micros(at(1_767_225_599, 999_999)),
            "2025-12-31T23:59:59.999999Z"
        );
    }

    #[test]
    fn nanoseconds_are_truncated_not_rounded() {
        let t = UNIX_EPOCH + Duration::new(0, 999_999_999);
        assert_eq!(rfc3339_micros(t), "1970-01-01T00:00:00.999999Z");
    }
}
