//! Owner: skill curator decisions; allowed imports: std.
//! Forbidden imports: file access, subprocesses, transport, and state mutation.
//! Callers/tests: staged projections in agent_skill_curator.py and focused fixtures.
//! Verification: Python projection fixtures and inline Rust fixtures for later dispatch integration.

// Records are ordered exactly as in the Python caller, which owns their paths.
pub(crate) fn recurrence(
    completed: &[(String, Vec<String>)],
    gaps: &[String],
) -> Option<&'static str> {
    if completed
        .iter()
        .any(|(status, _)| !matches!(status.as_str(), "applied" | "no_change" | "rejected"))
    {
        return None;
    }
    if completed.iter().any(|(status, covered)| {
        status != "rejected" && gaps.iter().all(|gap| covered.contains(gap))
    }) {
        return Some("closed_review_no_new_gap");
    }
    Some(match completed.len() {
        0 => "no_completed_record",
        1 => "reopen_single",
        _ => "ambiguous_completed_aliases",
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recurrence_keeps_rejection_and_ambiguity_distinct() {
        let gap = String::from("missing_check");
        let gaps = [gap.clone()];
        let mut records = vec![("rejected".into(), vec![gap.clone()])];
        assert_eq!(recurrence(&[], &gaps), Some("no_completed_record"));
        assert_eq!(recurrence(&records, &gaps), Some("reopen_single"));
        records.push(("applied".into(), vec![]));
        assert_eq!(
            recurrence(&records, &gaps),
            Some("ambiguous_completed_aliases")
        );
        assert_eq!(recurrence(&records, &[]), Some("closed_review_no_new_gap"));
        records[1].1.push(gap);
        assert_eq!(
            recurrence(&records, &gaps),
            Some("closed_review_no_new_gap")
        );
        records[0].0 = "invalid".into();
        assert_eq!(recurrence(&records, &gaps), None);
    }
}
