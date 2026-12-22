//! owner: repeated successful test lists in admitted verification histories;
//! allowed imports: parent label matching, serde_json and std collections;
//! forbidden imports: filesystem, authority checks, execution and writes;
//! callers/tests: VerificationCoverage and ExecutionReceiptTests;
//! verification: shared hit lists, independent scope, ordered failures and reset boundaries.
use super::{strings, successful_labels};
use serde_json::Value;
use std::collections::HashSet;

fn validate_slots(facts: &[Value], size: usize) -> Option<()> {
    for row in facts.iter().filter(|row| !row.is_null()) {
        let slot = row.get("pass_set");
        if row["successful"].as_bool()? {
            if usize::try_from(slot?.as_u64()?).ok()? >= size
                || row.get("passed_ids").is_some()
                || row.get("passed_selectors").is_some()
            {
                return None;
            }
        } else if slot.is_some() {
            return None;
        }
    }
    Some(())
}

// Match each ordered pair of lists once. Requested scope, proof ID and
// invalidation still belong to the individual execution in the parent fold.
pub(super) fn hits<'a>(
    payload: &'a Value,
    wanted: &HashSet<&str>,
) -> Option<Vec<HashSet<&'a str>>> {
    let Some(sets) = payload.get("pass_sets") else {
        return Some(Vec::new());
    };
    let sets = sets.as_array()?;
    validate_slots(payload.get("indexed_facts")?.as_array()?, sets.len())?;
    sets.iter()
        .map(|set| {
            let [ids, labels] = set.as_array()?.as_slice() else {
                return None;
            };
            let ids = strings(ids)?;
            let labels = strings(labels)?;
            if ids.len() > 1024
                || labels.len() > 64
                || ids.iter().any(|s| s.len() > 512)
                || ids.iter().map(|s| s.len()).sum::<usize>() > 65536
            {
                return None;
            }
            Some(successful_labels(wanted, ids.into_iter().chain(labels)))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::super::VerificationCoverage;
    use serde_json::json;

    #[test]
    fn repeated_ids_do_not_share_witnesses_or_selector_scope() {
        let a = json!({"id":"first","pattern":"*","inputs_sha256":"s","test_directory":"tests",
                       "successful":true,"pending":false,"selectors":["a","b"],"pass_set":0});
        let mut b = a.clone();
        b["id"] = json!("last");
        b["selectors"] = json!(["b"]);
        let failure = json!({"id":"fail","pattern":"*","inputs_sha256":"s","test_directory":"tests",
                             "successful":false,"pending":false,"selectors":["a"],
                             "failed_ids":["a.case"],"ids_complete":true});
        let mut payload = json!({"selectors":["b","a"],"test_directory":"tests","include_verdict":true,
            "indexed_facts":[b,failure,a,null,a], "pass_sets":[[["a.case","loader._FailedTest.b"],["b"]]]});
        let expected = json!({"coverage":[["b","last"]],"verdict":{"ok":false,
            "reason":"missing_required_selector","missing_selectors":["a"]}});
        assert_eq!(
            VerificationCoverage::selection(&payload),
            Some(expected.clone())
        );
        payload["indexed_facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::collect(&payload), Some(expected));
        for (key, invalid) in [
            ("pass_set", json!(true)),
            ("pass_set", json!(1)),
            ("passed_ids", json!([])),
            ("passed_selectors", json!(null)),
        ] {
            let mut bad = payload.clone();
            bad["indexed_facts"][0][key] = invalid;
            assert!(VerificationCoverage::collect(&bad).is_none());
        }
        for (key, invalid) in [
            ("facts", json!([])),
            ("pass_sets", json!([[[false], []]])),
            ("pass_sets", json!([[[], null]])),
            ("pass_sets", json!([[["x".repeat(513)], []]])),
        ] {
            let mut bad = payload.clone();
            bad[key] = invalid;
            assert!(VerificationCoverage::collect(&bad).is_none());
        }
    }
}
