//! owner: input reachability settlement; allowed imports: the shared verdict row;
//! forbidden imports: observation, browser, provider and filesystem access;
//! callers/tests: settle_input_items and the offline page-verifier caller fixtures;
//! verification: blocker priority, missing probes and preserved unrelated rows.

use super::{verdict, Row};

pub(super) fn settle(results: &[Row], blockers: &[String], probed: bool) -> Option<Vec<Row>> {
    let (status, reason) = if !blockers.is_empty() {
        ("fail", blockers.join("; ").chars().take(400).collect())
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
