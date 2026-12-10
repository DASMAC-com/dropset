//! The height watch: from the chain heights an endpoint reports on a
//! timer, it tells a rising chain from a stalled endpoint, and a stalled
//! endpoint from a chain that has itself stopped.

use super::stream::ChainStatus;
use crate::model::UnixMicros;

/// What one height answer means to the caller.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum HeightVerdict {
    /// Above the highest seen.
    Rising,
    /// Flat, but not yet for `stall_polls` polls in a row.
    Waiting,
    /// Flat for `stall_polls` polls: end the streams, move to the next
    /// endpoint, then call `on_moved`.
    Stalled,
    /// The next endpoint is no higher: the chain itself has stopped.
    Halted,
    /// The first height above the halted one.
    Resumed,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Phase {
    Watching,
    /// Moved off an endpoint that stalled at this height; the first
    /// answer decides.
    Moved {
        stalled: u64,
    },
    Halted {
        since: UnixMicros,
        height: u64,
    },
}

#[derive(Clone, Debug)]
pub struct HeightWatch {
    stall_polls: u32,
    highest: Option<u64>,
    flat: u32,
    phase: Phase,
}

impl HeightWatch {
    /// `stall_polls` is the run of flat polls that marks an endpoint
    /// stalled; 5 in production.
    pub fn new(stall_polls: u32) -> Self {
        HeightWatch {
            stall_polls,
            highest: None,
            flat: 0,
            phase: Phase::Watching,
        }
    }

    pub fn on_height(&mut self, height: u64, now: UnixMicros) -> HeightVerdict {
        let rose = self.highest.is_none_or(|highest| height > highest);
        if rose {
            self.highest = Some(height);
            self.flat = 0;
        }
        match self.phase {
            Phase::Moved { stalled } if height > stalled => {
                self.phase = Phase::Watching;
                HeightVerdict::Rising
            }
            Phase::Moved { .. } => {
                self.phase = Phase::Halted { since: now, height };
                HeightVerdict::Halted
            }
            Phase::Halted { height: halted, .. } if height > halted => {
                self.phase = Phase::Watching;
                HeightVerdict::Resumed
            }
            Phase::Halted { .. } => HeightVerdict::Halted,
            Phase::Watching if rose => HeightVerdict::Rising,
            Phase::Watching => {
                self.flat = self.flat.saturating_add(1);
                if self.flat >= self.stall_polls {
                    HeightVerdict::Stalled
                } else {
                    HeightVerdict::Waiting
                }
            }
        }
    }

    /// The caller has moved to the next endpoint after a stall.
    pub fn on_moved(&mut self) {
        self.flat = 0;
        self.phase = Phase::Moved {
            stalled: self.highest.unwrap_or(0),
        };
    }

    pub fn status(&self) -> ChainStatus {
        match self.phase {
            Phase::Halted { since, height } => ChainStatus::Halted { since, height },
            Phase::Watching | Phase::Moved { .. } => ChainStatus::Live,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stalled_at(height: u64) -> HeightWatch {
        let mut watch = HeightWatch::new(3);
        watch.on_height(height, UnixMicros(0));
        for _ in 0..3 {
            watch.on_height(height, UnixMicros(0));
        }
        watch.on_moved();
        watch
    }

    #[test]
    fn rule_1_a_higher_height_rises_and_a_lower_one_is_flat() {
        let mut watch = HeightWatch::new(3);
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Rising);
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Waiting);
        assert_eq!(watch.on_height(9, UnixMicros(0)), HeightVerdict::Waiting);
        // The rise resets the run of flat polls.
        assert_eq!(watch.on_height(11, UnixMicros(0)), HeightVerdict::Rising);
        assert_eq!(watch.on_height(11, UnixMicros(0)), HeightVerdict::Waiting);
        assert_eq!(watch.on_height(11, UnixMicros(0)), HeightVerdict::Waiting);
        // 9 did not lower the highest seen: 10 is still flat.
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Stalled);
    }

    #[test]
    fn rule_2_the_poll_that_reaches_the_limit_stalls() {
        let mut watch = HeightWatch::new(3);
        watch.on_height(10, UnixMicros(0));
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Waiting);
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Waiting);
        assert_eq!(watch.on_height(10, UnixMicros(0)), HeightVerdict::Stalled);
        assert_eq!(watch.status(), ChainStatus::Live);
    }

    #[test]
    fn rule_3_the_first_height_after_a_move_decides() {
        let mut watch = stalled_at(10);
        assert_eq!(watch.on_height(11, UnixMicros(5)), HeightVerdict::Rising);
        assert_eq!(watch.status(), ChainStatus::Live);
        assert_eq!(watch.on_height(11, UnixMicros(6)), HeightVerdict::Waiting);

        let mut watch = stalled_at(10);
        assert_eq!(watch.on_height(10, UnixMicros(5)), HeightVerdict::Halted);
        assert_eq!(
            watch.status(),
            ChainStatus::Halted {
                since: UnixMicros(5),
                height: 10
            }
        );

        let mut watch = stalled_at(10);
        assert_eq!(watch.on_height(8, UnixMicros(5)), HeightVerdict::Halted);
        assert_eq!(
            watch.status(),
            ChainStatus::Halted {
                since: UnixMicros(5),
                height: 8
            }
        );
    }

    #[test]
    fn rule_4_halted_never_stalls_and_resumes_once() {
        let mut watch = stalled_at(10);
        watch.on_height(10, UnixMicros(5));
        for _ in 0..10 {
            assert_eq!(watch.on_height(10, UnixMicros(9)), HeightVerdict::Halted);
        }
        assert_eq!(
            watch.status(),
            ChainStatus::Halted {
                since: UnixMicros(5),
                height: 10
            }
        );
        assert_eq!(watch.on_height(11, UnixMicros(9)), HeightVerdict::Resumed);
        assert_eq!(watch.status(), ChainStatus::Live);
        assert_eq!(watch.on_height(12, UnixMicros(9)), HeightVerdict::Rising);
        assert_eq!(watch.on_height(12, UnixMicros(9)), HeightVerdict::Waiting);
    }

    #[test]
    fn rule_4_resumes_above_the_halted_height_even_below_the_highest() {
        // Stalled at 10, halted at 8 on the next endpoint: 9 resumes.
        let mut watch = stalled_at(10);
        watch.on_height(8, UnixMicros(5));
        assert_eq!(watch.on_height(9, UnixMicros(6)), HeightVerdict::Resumed);
        assert_eq!(watch.status(), ChainStatus::Live);
        // 10 is no higher than the highest seen, so it is flat.
        assert_eq!(watch.on_height(10, UnixMicros(7)), HeightVerdict::Waiting);
    }
}
