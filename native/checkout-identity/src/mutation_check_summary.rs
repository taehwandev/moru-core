//! owner: mutation verdict totals and footer; allowed imports: std, serde_json;
//! forbidden imports: filesystem, subprocesses, environment; callers/tests:
//! mutation_check_policy, test_mutation_check_policy_native; verification: rustfmt and summary fixtures.

use serde_json::{json, Value};

pub(super) struct MutationSummary;

impl MutationSummary {
    pub(super) fn footer(
        killed: usize,
        survived: usize,
        unapplied: usize,
    ) -> Option<(u8, Vec<String>)> {
        let total = killed.checked_add(survived)?.checked_add(unapplied)?;
        let mut lines = vec![format!("{killed}/{total} killed")];
        if unapplied > 0 {
            lines.push(format!(
                "{unapplied} mutant(s) never applied: the `old` text was not found exactly once"
            ));
        }
        Some((u8::from(survived > 0 || unapplied > 0), lines))
    }

    pub(super) fn project(payload: &Value) -> Option<Value> {
        let counts = payload.as_object()?;
        if counts.len() != 3 {
            return None;
        }
        let count = |key: &str| usize::try_from(counts.get(key)?.as_u64()?).ok();
        let (exit_code, lines) =
            Self::footer(count("killed")?, count("survived")?, count("unapplied")?)?;
        Some(json!({"exit_code": exit_code, "lines": lines}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_mixed_and_invalid_counts() {
        assert_eq!(
            MutationSummary::footer(0, 0, 0),
            Some((0, vec!["0/0 killed".to_owned()]))
        );
        let (code, lines) = MutationSummary::footer(2, 1, 1).unwrap();
        assert_eq!(code, 1);
        assert_eq!(lines[0], "2/4 killed");
        assert_eq!(lines.len(), 2);
        assert!(MutationSummary::footer(usize::MAX, 1, 0).is_none());
        assert!(
            MutationSummary::project(&json!({"killed": true, "survived": 0, "unapplied": 0}))
                .is_none()
        );
    }
}
