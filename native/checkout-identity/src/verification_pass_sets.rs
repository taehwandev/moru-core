//! owner: repeated successful test lists in admitted verification histories;
//! allowed imports: parent label matching, serde_json and std collections;
//! forbidden imports: filesystem, authority checks, execution and writes;
//! callers/tests: VerificationCoverage and ExecutionReceiptTests;
//! verification: shared hit lists, independent scope, ordered failures and reset boundaries.
use super::{strings, successful_labels, visit_matches};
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
    let facts = payload.get("indexed_facts")?.as_array()?;
    if sets.is_object() {
        return overlapping_hits(sets, facts, wanted);
    }
    let sets = sets.as_array()?;
    validate_slots(facts, sets.len())?;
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

// Include every matching parent and loader suffix. A hit in one set
// cannot short-circuit the scan of another set.
fn hits_by_position<'a>(wanted: &HashSet<&str>, names: &[&'a str]) -> Vec<Vec<&'a str>> {
    let mut hits = vec![Vec::new(); names.len()];
    visit_matches(wanted, names.iter().copied(), |label, index| {
        hits[index].push(label);
        false
    });
    hits
}

fn overlapping_hits<'a>(
    table: &'a Value,
    facts: &[Value],
    wanted: &HashSet<&str>,
) -> Option<Vec<HashSet<&'a str>>> {
    let sets = table.get("sets")?.as_array()?;
    let ids = strings(table.get("ids")?)?;
    if ids.iter().any(|id| id.len() > 512) {
        return None;
    }
    validate_slots(facts, sets.len())?;
    let observed = match (table.as_object()?.len(), table.get("labels")) {
        (2, None) => None,
        (3, Some(names)) => {
            let labels = strings(names)?;
            let hits = hits_by_position(wanted, &labels);
            Some((labels, hits))
        }
        _ => return None,
    };
    let by_id = hits_by_position(wanted, &ids);
    let mut remaining = 8 * 1024 * 1024usize; // enclosing execution ledger limit
    let mut result = Vec::with_capacity(sets.len());
    for set in sets {
        let [slots, labels] = set.as_array()?.as_slice() else {
            return None;
        };
        let slots = slots.as_array()?;
        if slots.len() > 1024 || labels.as_array()?.len() > 64 {
            return None;
        }
        let mut bytes = 65536usize;
        let mut matched = if let Some((names, by_label)) = &observed {
            let mut found = HashSet::new();
            for slot in labels.as_array()? {
                let index = usize::try_from(slot.as_u64()?).ok()?;
                remaining = remaining.checked_sub(names.get(index)?.len())?;
                if found.len() < wanted.len() {
                    found.extend(by_label[index].iter().copied());
                }
            }
            found
        } else {
            successful_labels(wanted, strings(labels)?.into_iter())
        };
        for slot in slots {
            let index = usize::try_from(slot.as_u64()?).ok()?;
            let len = ids.get(index)?.len();
            bytes = bytes.checked_sub(len)?;
            remaining = remaining.checked_sub(len)?;
            if matched.len() < wanted.len() {
                matched.extend(by_id[index].iter().copied());
            }
        }
        result.push(matched);
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::super::VerificationCoverage;
    use serde_json::json;

    #[test]
    fn observed_names_match_only_in_their_own_pass_set() {
        let first = json!({"id":"one","pattern":"p","inputs_sha256":"s","test_directory":"tests",
                           "pending":false,"successful":true,"pass_set":0,"selectors":["a","b","c"]});
        let mut next = first.clone();
        next["id"] = json!("two");
        next["pass_set"] = json!(1);
        let mut payload = json!({"selectors":["a","b","c"],"test_directory":"tests",
            "indexed_facts":[first,next],
            "pass_sets":{"ids":["a.Case.test"],"labels":["b","c"],
                         "sets":[[[0],[1,1]],[[0],[0]]] }});
        let expected = json!({"coverage":[["a","two"],["c","one"],["b","two"]]});
        assert_eq!(
            VerificationCoverage::collect(&payload),
            Some(expected.clone())
        );
        payload["indexed_facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::selection(&payload), Some(expected));
        for bad in [
            json!([0, true]),
            json!([2]),
            json!(["b"]),
            json!(vec![0; 65]),
        ] {
            let mut invalid = payload.clone();
            invalid["pass_sets"]["sets"][1][1] = bad;
            assert!(VerificationCoverage::selection(&invalid).is_none());
        }
        payload["pass_sets"]["labels"][0] = json!("x".repeat(131072));
        payload["pass_sets"]["sets"][1][1] = json!(vec![0; 64]);
        assert!(VerificationCoverage::selection(&payload).is_none());
    }

    #[test]
    fn scope_slots_cannot_broaden_later_proofs_or_restore_failed_labels() {
        let first = json!({"id":"first","pattern":"p","inputs_sha256":"s","test_directory":"tests",
                           "pending":false,"successful":true,"pass_set":0,"selector_set":0});
        let mut second = first.clone();
        second["id"] = json!("next");
        second["selector_set"] = json!(1);
        let fail = json!({"id":"fail","pattern":"p","inputs_sha256":"s","test_directory":"tests",
                            "pending":false,"successful":false,"selectors":["b"],
                            "ids_complete":true,"failed_ids":["b.Case.test"]});
        let mut payload = json!({"selectors":["a","b","a.Case"], "test_directory":"tests",
            "indexed_facts":[first,second,fail], "pass_sets":[[["a.Case.test","b.Case.test"],[]]],
            "selector_sets":[["a","b"],["a.Case","b"]]});
        let expected = json!({"coverage":[["a","first"],["a.Case","next"]]});
        assert_eq!(
            VerificationCoverage::collect(&payload),
            Some(expected.clone())
        );
        payload["indexed_facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::selection(&payload), Some(expected));
        for (i, key, value) in [
            (0, "selector_set", json!(1)),
            (1, "selectors", json!([])),
            (1, "selector_set", json!(true)),
            (1, "selector_set", json!(2)),
            (1, "selector_set", json!(0)),
        ] {
            let mut bad = payload.clone();
            bad["indexed_facts"][i][key] = value;
            assert!(VerificationCoverage::selection(&bad).is_none());
        }
        payload["selector_sets"][0] = json!([false]);
        assert!(VerificationCoverage::selection(&payload).is_none());
    }

    #[test]
    fn overlapping_sets_share_matching_but_not_selected_labels_or_proof_ids() {
        let a = json!({"id":"first","pattern":"*","inputs_sha256":"s","test_directory":"tests",
                       "successful":true,"pending":false,"selectors":[],"pass_set":0});
        let mut b = a.clone();
        b["id"] = json!("next");
        b["pass_set"] = json!(1);
        b["selectors"] = json!(["a.Case", "b", "c"]);
        let mut payload = json!({"selectors":["b","a","a.Case","c","d"],"test_directory":"tests",
            "indexed_facts":[a,b],
            "pass_sets":{"ids":["a.Case.test","loader._FailedTest.b","c.test"],
                         "sets":[[[0,0,1],["d"]],[[0,2],[]]]}});
        let expected = json!({"coverage":[["b","first"],["a","first"],["a.Case","next"],
                                          ["d","first"],["c","next"]]});
        assert_eq!(
            VerificationCoverage::collect(&payload),
            Some(expected.clone())
        );
        payload["indexed_facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::selection(&payload), Some(expected));
        for slots in [
            json!([3]),
            json!([true]),
            json!([-1]),
            json!(["0"]),
            json!(vec![0; 1025]),
        ] {
            let mut invalid = payload.clone();
            invalid["pass_sets"]["sets"][1][0] = slots;
            assert!(VerificationCoverage::selection(&invalid).is_none());
        }
        payload["pass_sets"]["ids"][0] = json!("x".repeat(512));
        payload["pass_sets"]["sets"][0][0] = json!(vec![0; 129]);
        assert!(VerificationCoverage::collect(&payload).is_none());
        payload["pass_sets"]["sets"][0][0] = json!(vec![0; 128]);
        assert!(VerificationCoverage::collect(&payload).is_some());
        payload["pass_sets"]["ids"][0] = json!("x".repeat(513));
        assert!(VerificationCoverage::collect(&payload).is_none());
    }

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
