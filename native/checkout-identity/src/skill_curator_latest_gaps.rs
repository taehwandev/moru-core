//! Owner: skill curator decisions; allowed imports: std.
//! Forbidden imports: file access, subprocesses, transport, and state mutation.
//! Callers/tests: staged projections in agent_skill_curator.py and focused fixtures.
//! Verification: Python projection fixtures and inline Rust fixtures for later dispatch integration.

use std::collections::BTreeSet;

// order, canonical UTC timestamp (or empty), admitted gap slug (or empty)
pub(crate) fn latest_gaps(rows: &[(Option<u64>, String, String)]) -> BTreeSet<&str> {
    let newest_order = rows.iter().filter_map(|row| row.0).max();
    let newest_timestamp = rows.iter().map(|row| row.1.as_str()).max();
    rows.iter()
        .filter(|row| match newest_order {
            Some(order) => row.0 == Some(order),
            None => Some(row.1.as_str()) == newest_timestamp,
        })
        .map(|row| row.2.as_str())
        .filter(|gap| !gap.is_empty())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn latest_order_wins_and_preserves_ties() {
        let rows = [
            (Some(2), "".into(), "zz".into()),
            (None, "2026-12-03T12:21:00+00:00".into(), "old".into()),
            (Some(2), "".into(), "aa".into()),
            (Some(2), "".into(), "zz".into()),
            (Some(2), "".into(), "".into()),
        ];
        assert_eq!(latest_gaps(&rows), BTreeSet::from(["aa", "zz"]));
    }

    #[test]
    fn history_uses_timestamp_and_does_not_skip_an_empty_latest_gap() {
        let rows = [
            (None, "2026-12-03T12:20:00+00:00".into(), "old".into()),
            (None, "2026-12-03T12:21:00+00:00".into(), "".into()),
        ];
        assert!(latest_gaps(&rows).is_empty());
        assert!(latest_gaps(&[]).is_empty());
    }
}
