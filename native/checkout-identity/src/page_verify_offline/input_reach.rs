//! owner: input reachability settlement; allowed imports: the shared verdict row;
//! forbidden imports: observation, browser, provider and filesystem access;
//! callers/tests: settle_input_items and the offline page-verifier caller fixtures;
//! verification: blocker priority, missing probes and preserved unrelated rows.

use super::{verdict, Row};

fn blocker_reason(blockers: &[String]) -> String {
    blockers
        .iter()
        .enumerate()
        .flat_map(|(index, line)| {
            let separator = if index == 0 { "" } else { "; " };
            separator.chars().chain(line.chars())
        })
        .take(400)
        .collect()
}

pub(super) fn settle(results: &[Row], blockers: &[String], probed: bool) -> Option<Vec<Row>> {
    let (status, reason) = if !blockers.is_empty() {
        ("fail", blocker_reason(blockers))
    } else if probed {
        (
            "pass",
            "no invisible element sat over the probed controls or scene".to_owned(),
        )
    } else {
        ("unobserved", "input was not probed".to_owned())
    };
    results
        .iter()
        .map(|row| {
            Some(if row.get("id")?.as_str()? == "input-reaches-controls" {
                verdict(row, status, reason.clone())
            } else {
                row.clone()
            })
        })
        .collect()
}

#[test]
fn blocker_limit_counts_separators_and_unicode_characters() {
    for length in [0, 397, 398, 399, 400, 401] {
        let blockers = vec!["界".repeat(length), "🧪".repeat(500), "end".into()];
        assert_eq!(
            blocker_reason(&blockers),
            blockers.join("; ").chars().take(400).collect::<String>()
        );
    }
}
