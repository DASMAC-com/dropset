//! A moment, as microseconds since 1970.

use std::time::{SystemTime, UNIX_EPOCH};

/// Microseconds in a second.
const MICROS_PER_SEC: u64 = 1_000_000;

/// Microseconds in a millisecond.
const MICROS_PER_MS: u64 = 1_000;

/// Microseconds since the start of 1970, UTC.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct UnixMicros(pub u64);

impl UnixMicros {
    /// The gap from `earlier` to `self`, zero if `earlier` is the later of
    /// the two, so an age never comes out huge because a clock stepped
    /// back. Ages are computed only this way.
    pub const fn since(self, earlier: UnixMicros) -> u64 {
        self.0.saturating_sub(earlier.0)
    }

    /// A time given in whole seconds, such as a chain's block time; `None`
    /// when it does not fit.
    pub const fn from_secs(secs: u64) -> Option<UnixMicros> {
        match secs.checked_mul(MICROS_PER_SEC) {
            Some(micros) => Some(UnixMicros(micros)),
            None => None,
        }
    }

    /// A time given in milliseconds; `None` when it does not fit.
    pub const fn from_millis(millis: u64) -> Option<UnixMicros> {
        match millis.checked_mul(MICROS_PER_MS) {
            Some(micros) => Some(UnixMicros(micros)),
            None => None,
        }
    }

    /// The wall clock now: the one place the node reads it into this type.
    /// A clock before 1970 reads as zero. A quote never calls this; its
    /// request carries its time.
    pub fn now() -> UnixMicros {
        Self::from_clock(SystemTime::now())
    }

    /// `now` for a given clock reading, split out so a reading before 1970
    /// is testable. A reading past the 64-bit range, half a million years
    /// out, reads as the largest value.
    fn from_clock(reading: SystemTime) -> UnixMicros {
        match reading.duration_since(UNIX_EPOCH) {
            Ok(elapsed) => UnixMicros(u64::try_from(elapsed.as_micros()).unwrap_or(u64::MAX)),
            Err(_) => UnixMicros(0),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn since_is_the_gap_or_zero() {
        assert_eq!(UnixMicros(10).since(UnixMicros(3)), 7);
        assert_eq!(UnixMicros(3).since(UnixMicros(10)), 0);
        assert_eq!(UnixMicros(5).since(UnixMicros(5)), 0);
    }

    #[test]
    fn seconds_and_milliseconds_scale_or_refuse() {
        assert_eq!(UnixMicros::from_secs(2), Some(UnixMicros(2_000_000)));
        assert_eq!(UnixMicros::from_millis(2), Some(UnixMicros(2_000)));
        assert_eq!(UnixMicros::from_secs(u64::MAX / 1_000_000 + 1), None);
        assert_eq!(UnixMicros::from_millis(u64::MAX / 1_000 + 1), None);
        assert!(UnixMicros::from_secs(u64::MAX / 1_000_000).is_some());
    }

    #[test]
    fn a_clock_before_1970_reads_as_zero() {
        let before = UNIX_EPOCH - Duration::from_secs(1);
        assert_eq!(UnixMicros::from_clock(before), UnixMicros(0));
        let after = UNIX_EPOCH + Duration::from_micros(1_500);
        assert_eq!(UnixMicros::from_clock(after), UnixMicros(1_500));
        assert!(UnixMicros::now() > UnixMicros(0));
    }
}
