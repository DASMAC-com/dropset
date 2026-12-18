//! What the retention rules say of raw exchange messages, read from the
//! manifest's rows at each run, and what that makes of each day.
//!
//! The rules that apply to a venue are its own if it has any, else those
//! with no venue, never a mix; so the rules with no venue also govern every
//! venue the manifest does not list. Data of a given age is governed by the
//! rule with the largest `after_days` not above it, age counted in whole UTC
//! days from `received`. Raw goes under `cuts` or `none` and stays under
//! `all`; an age no rule governs stays. A rule set with a row the manifest's
//! checks refuse (a hand edit) deletes nothing.

use std::collections::BTreeMap;

use super::days::Day;
use crate::manifest::{self, ManifestRows};

/// When a set of rules lets raw messages go.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Goes {
    Never,
    /// From this age in days on.
    After(u32),
}

impl Goes {
    /// Whether a day is let go at `today`.
    fn lets_go(self, day: Day, today: Day) -> bool {
        match self {
            Goes::Never => false,
            Goes::After(days) => today.0 - day.0 >= i64::from(days),
        }
    }
}

/// The rules read from one revision's rows.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Schedule {
    /// The exchange venues the manifest lists with rules of their own.
    pub own: BTreeMap<String, Goes>,
    /// Every other venue, under the rules with no venue.
    pub others: Goes,
    /// Each rule set that deletes nothing for a refused row: its venue, or
    /// `*` for the rules with no venue, and the first refusal's text.
    pub refused: Vec<(String, String)>,
}

/// What a run does to one day of the exchange raw table.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Plan {
    Keep,
    /// Every venue has let it go.
    Drop,
    /// Delete these venues' rows; the rest stay.
    Delete(Vec<String>),
    /// Delete every row but these venues'.
    DeleteAllBut(Vec<String>),
}

/// The rules in `rows`, judged by the manifest's first pass over the
/// retention rows.
pub fn schedule(rows: &ManifestRows) -> Schedule {
    let mut refused: BTreeMap<String, String> = BTreeMap::new();
    for violation in manifest::retention_violations(rows) {
        let venue = violation
            .key
            .rsplit_once('/')
            .map_or(violation.key.as_str(), |(venue, _)| venue);
        refused
            .entry(venue.to_owned())
            .or_insert_with(|| violation.to_string());
    }
    let mut sets: BTreeMap<Option<&str>, Vec<(i32, &str)>> = BTreeMap::new();
    for row in &rows.retention {
        sets.entry(row.venue.as_deref())
            .or_default()
            .push((row.after_days, row.keep.as_str()));
    }
    let goes = |venue: Option<&str>| {
        let name = venue.unwrap_or("*");
        if refused.contains_key(name) {
            return Goes::Never;
        }
        let Some(rules) = sets.get(&venue) else {
            return Goes::Never;
        };
        goes_by(rules)
    };
    // Only an exchange venue's raw is in the exchange table, so only its
    // rules can hold a day back. A rule naming a chain venue or no venue at
    // all is refused, and logged, but holds nothing.
    let exchange = |name: &str| {
        rows.venues
            .iter()
            .any(|venue| venue.name == name && venue.chain.is_none())
    };
    let own = sets
        .keys()
        .flatten()
        .filter(|venue| exchange(venue))
        .map(|venue| ((*venue).to_owned(), goes(Some(*venue))))
        .collect();
    let others = goes(None);
    // Only the refusals that hold back a rule set that exists.
    let refused = refused
        .into_iter()
        .filter(|(venue, _)| sets.contains_key(&(venue != "*").then_some(venue.as_str())))
        .collect();
    Schedule {
        own,
        others,
        refused,
    }
}

/// The youngest age from which one venue's checked rules keep less than
/// all. The checks hold that a later rule never keeps more, so every older
/// age lets raw go too.
fn goes_by(rules: &[(i32, &str)]) -> Goes {
    rules
        .iter()
        .filter(|(_, keep)| *keep != "all")
        .filter_map(|(after_days, _)| u32::try_from(*after_days).ok())
        .min()
        .map_or(Goes::Never, Goes::After)
}

impl Schedule {
    /// What a run on `today` does to `day`.
    pub fn plan(&self, day: Day, today: Day) -> Plan {
        let others = self.others.lets_go(day, today);
        let (gone, kept): (Vec<_>, Vec<_>) = self
            .own
            .iter()
            .partition(|(_, goes)| goes.lets_go(day, today));
        let names = |set: Vec<(&String, &Goes)>| set.into_iter().map(|(v, _)| v.clone()).collect();
        match (others, kept.is_empty(), gone.is_empty()) {
            (true, true, _) => Plan::Drop,
            (true, false, _) => Plan::DeleteAllBut(names(kept)),
            (false, _, false) => Plan::Delete(names(gone)),
            (false, _, true) => Plan::Keep,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::cases;

    /// The valid rows, their retention rules replaced by `rules`.
    fn rows(rules: &[(Option<&str>, i32, &str)]) -> ManifestRows {
        let mut rows = cases::fixture();
        rows.retention = rules
            .iter()
            .map(|(venue, after_days, keep)| cases::rule(*venue, *after_days, keep, None))
            .collect();
        rows
    }

    const TODAY: Day = Day(20_804);

    fn ago(days: i64) -> Day {
        TODAY.plus(-days)
    }

    #[test]
    fn no_rule_lets_nothing_go() {
        let schedule = schedule(&rows(&[]));
        assert_eq!(schedule.others, Goes::Never);
        assert!(schedule.own.is_empty());
        assert_eq!(schedule.plan(ago(10_000), TODAY), Plan::Keep);
    }

    #[test]
    fn a_day_goes_at_the_first_age_that_keeps_less_than_all() {
        let schedule = schedule(&rows(&[
            (None, 0, "all"),
            (None, 7, "cuts"),
            (None, 90, "none"),
        ]));
        assert_eq!(schedule.others, Goes::After(7));
        assert_eq!(schedule.plan(ago(6), TODAY), Plan::Keep);
        assert_eq!(schedule.plan(ago(7), TODAY), Plan::Drop);
        // An age below every rule is governed by none, and stays.
        let late = schedule_of(&[(None, 3, "none")]);
        assert_eq!(late.plan(ago(2), TODAY), Plan::Keep);
        assert_eq!(late.plan(ago(3), TODAY), Plan::Drop);
    }

    fn schedule_of(rules: &[(Option<&str>, i32, &str)]) -> Schedule {
        schedule(&rows(rules))
    }

    #[test]
    fn a_venue_with_rules_of_its_own_takes_none_of_the_others() {
        let schedule = schedule_of(&[(None, 7, "none"), (Some("kraken"), 0, "all")]);
        assert_eq!(schedule.own["kraken"], Goes::Never);
        // Kraken keeps the day, so it is not dropped; everyone else's goes.
        assert_eq!(
            schedule.plan(ago(30), TODAY),
            Plan::DeleteAllBut(vec!["kraken".into()])
        );
        // The other way about: only kraken's goes.
        let schedule = schedule_of(&[(None, 0, "all"), (Some("kraken"), 2, "none")]);
        assert_eq!(schedule.plan(ago(1), TODAY), Plan::Keep);
        assert_eq!(
            schedule.plan(ago(2), TODAY),
            Plan::Delete(vec!["kraken".into()])
        );
        // Once every set lets it go, the day is dropped whole.
        let schedule = schedule_of(&[(None, 7, "none"), (Some("kraken"), 2, "none")]);
        assert_eq!(
            schedule.plan(ago(3), TODAY),
            Plan::Delete(vec!["kraken".into()])
        );
        assert_eq!(schedule.plan(ago(7), TODAY), Plan::Drop);
    }

    #[test]
    fn a_rule_for_a_chain_venue_or_no_venue_holds_no_day_back() {
        // Both are always refused, and neither venue has exchange rows.
        let schedule = schedule_of(&[
            (None, 7, "none"),
            (Some("aerodrome-base"), 0, "all"),
            (Some("nowhere"), 0, "all"),
        ]);
        assert!(schedule.own.is_empty(), "{:?}", schedule.own);
        let refused: Vec<&str> = schedule.refused.iter().map(|(v, _)| v.as_str()).collect();
        assert_eq!(refused, ["aerodrome-base", "nowhere"]);
        assert_eq!(schedule.plan(ago(7), TODAY), Plan::Drop);
    }

    #[test]
    fn a_refused_row_holds_back_only_its_own_rule_set() {
        // A second rule for kraken keeping more than the first breaks V8.
        let schedule = schedule_of(&[
            (None, 7, "none"),
            (Some("kraken"), 1, "none"),
            (Some("kraken"), 5, "all"),
        ]);
        assert_eq!(schedule.own["kraken"], Goes::Never);
        assert_eq!(schedule.others, Goes::After(7));
        assert_eq!(schedule.refused.len(), 1);
        assert_eq!(schedule.refused[0].0, "kraken");
        assert!(
            schedule.refused[0]
                .1
                .starts_with("error: V8: retention kraken/5"),
            "{:?}",
            schedule.refused
        );
        assert_eq!(
            schedule.plan(ago(30), TODAY),
            Plan::DeleteAllBut(vec!["kraken".into()])
        );
        // A refused rule with no venue holds back every venue without its own.
        let schedule = schedule_of(&[(None, 7, "some"), (Some("kraken"), 1, "none")]);
        assert_eq!(schedule.others, Goes::Never);
        assert_eq!(schedule.refused[0].0, "*");
        assert_eq!(
            schedule.plan(ago(30), TODAY),
            Plan::Delete(vec!["kraken".into()])
        );
    }
}
