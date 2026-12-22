//! owner: resolve shared failure lists for admitted verification timelines;
//! allowed imports: serde_json and parent string validation;
//! forbidden imports: filesystem, authority checks, execution and writes;
//! callers/tests: VerificationCoverage and ExecutionReceiptTests;
//! verification: original positions, paired starts, directory and invalidation boundaries.
use super::strings;
use serde_json::Value;

type Failure<'a> = (&'a Value, Vec<&'a str>);

pub(super) fn validate<'a>(
    rows: &[Value],
    table: &'a Value,
    coverage: bool,
) -> Option<Vec<Failure<'a>>> {
    let (failures, names) = if let Some(sets) = table.as_array() {
        (sets, None)
    } else {
        let ids = strings(table.get("ids")?)?;
        if table.as_object()?.len() != 2 || ids.iter().any(|id| id.len() > 512) {
            return None;
        }
        (table.get("sets")?.as_array()?, Some(ids))
    };
    let mut decoded = Vec::with_capacity(failures.len());
    let mut remaining = 8 * 1024 * 1024usize; // admitted ledger bytes
    for failure in failures {
        let ids = if let Some(names) = &names {
            let slots = failure.get("failed_slots")?.as_array()?;
            if slots.len() > 1024 {
                return None;
            }
            let mut ids = Vec::with_capacity(slots.len());
            for slot in slots {
                let id = *names.get(usize::try_from(slot.as_u64()?).ok()?)?;
                remaining = remaining.checked_sub(id.len())?;
                ids.push(id);
            }
            ids
        } else {
            strings(failure.get("failed_ids")?)?
        };
        if failure.as_object()?.len() != 3
            || !failure.get("ids_complete")?.is_boolean()
            || ids.len() > 1024
            || ids.iter().any(|id| id.len() > 512)
            || ids.iter().map(|id| id.len()).sum::<usize>() > 65536
        {
            return None;
        }
        strings(failure.get("selectors")?)?;
        decoded.push((failure, ids));
    }
    for row in rows.iter().filter(|row| !row.is_null()) {
        let success = row.get("successful")?.as_bool()?;
        if row.get("failed_slots").is_some()
            || !(success && coverage)
                && ["failed_ids", "ids_complete", "selectors"]
                    .iter()
                    .any(|k| row.get(*k).is_some())
        {
            return None;
        }
        let slot = row.get("failure_set");
        if success {
            if slot.is_some() {
                return None;
            }
        } else if usize::try_from(slot?.as_u64()?).ok()? >= failures.len() {
            return None;
        }
    }
    Some(decoded)
}

#[cfg(test)]
mod tests {
    use super::super::VerificationCoverage;
    use serde_json::{json, Value};

    #[test]
    fn failure_slots_preserve_precision_and_reject_hidden_malformed_sets() {
        let row = json!({"id":"f","inputs_sha256":"s","pattern":"*","pending":false,
                         "test_directory":"tests","successful":false,"failure_set":0});
        let mut input = json!({"timeline":[row],
            "target":{"selectors":["a.Case"],"test_directory":"tests"},
            "failure_sets":{"ids":["unittest.loader._FailedTest.a","other.test"],
                "sets":[{"ids_complete":true,"failed_slots":[1,1],"selectors":["a"]},
                        {"ids_complete":true,"failed_slots":[0,1],"selectors":["b"]}]}});
        let pair = VerificationCoverage::pair_timeline;
        assert_eq!(pair(&input), Some(json!({"positions":[0]})));
        input["timeline"][0]["failure_set"] = json!(1);
        assert_eq!(pair(&input), Some(json!({"invalidated_by":0})));
        input["failure_sets"]["sets"][1]["ids_complete"] = json!(false);
        assert_eq!(pair(&input), Some(json!({"positions":[0]})));
        for bad in [
            json!([2]),
            json!([true]),
            json!([-1]),
            json!(["1"]),
            json!(vec![1; 1025]),
        ] {
            let mut malformed = input.clone();
            malformed["failure_sets"]["sets"][0]["failed_slots"] = bad;
            assert!(pair(&malformed).is_none());
        }
        input["failure_sets"]["ids"][1] = json!("a".repeat(512));
        input["failure_sets"]["sets"][0]["failed_slots"] = json!(vec![1; 129]);
        assert!(pair(&input).is_none());
        input["failure_sets"]["sets"][0]["failed_slots"] = json!(vec![1; 128]);
        assert!(pair(&input).is_some());
        input["failure_sets"]["sets"][0]["failed_ids"] = json!([]);
        assert!(pair(&input).is_none());
    }

    #[test]
    fn partial_failures_consume_only_negative_evidence_in_both_orders() {
        let first = json!({"id":"first","inputs_sha256":"s","pattern":"*","pending":false,
            "test_directory":"tests","successful":true,"selectors":[],
            "passed_ids":["a.Case","b.Case","c.Case"],"passed_selectors":[]});
        let fail = json!({"id":"fail","inputs_sha256":"s","pattern":"*","pending":false,
            "test_directory":"tests","successful":false,"selectors":["a","b"],
            "failed_ids":["a.Case.test_x"],"ids_complete":true});
        let mut start = fail.clone();
        start["pending"] = json!(true);
        start["ids_complete"] = json!(false);
        start["failed_ids"] = json!([]);
        let mut payload = json!({"selectors":["a","b","c"],"test_directory":"tests",
                                 "facts":[first,fail]});
        let expected = json!({"coverage":[["b","first"],["c","first"]]});
        assert_eq!(
            VerificationCoverage::collect(&payload),
            Some(expected.clone())
        );
        payload["facts"] = json!([fail, start, first]);
        assert_eq!(
            VerificationCoverage::selection(&payload),
            Some(expected.clone())
        );
        payload["facts"][0]["passed_ids"] = json!(["b.Case.test_other"]);
        payload["facts"][0]["passed_selectors"] = json!(["b"]);
        assert_eq!(VerificationCoverage::selection(&payload), Some(expected));
        payload["facts"][0]["ids_complete"] = json!(false);
        assert_eq!(
            VerificationCoverage::selection(&payload),
            Some(json!({"coverage":[["c","first"]]}))
        );
        payload["facts"][0]
            .as_object_mut()
            .unwrap()
            .remove("failed_ids");
        assert!(VerificationCoverage::selection(&payload).is_none());
    }

    #[test]
    fn repeated_failure_revokes_a_new_witness_after_each_rerun() {
        let passed = json!({"id":"first","inputs_sha256":"s","pattern":"*","pending":false,
                            "test_directory":"tests","successful":true,"selectors":[],"pass_set":0});
        let failure = json!({"id":"failure","inputs_sha256":"s","pattern":"*","pending":false,
                             "test_directory":"tests","successful":false,"failure_set":0});
        let mut rerun = passed.clone();
        rerun["id"] = json!("second");
        let mut latest = rerun.clone();
        latest["id"] = json!("last");
        latest["selectors"] = json!(["a"]);
        let mut payload = json!({
            "test_directory":"tests","selectors":["a","b"],"pass_sets":[[["a.test","b.test"],[]]],
            "failure_sets":[{"ids_complete":true,"failed_ids":["unittest.loader._FailedTest.a"],"selectors":["b"]}],
            "indexed_facts":[passed,null,passed,failure,rerun,failure,latest]
        });
        let expected = json!({"coverage":[["b","second"],["a","last"]]});
        assert_eq!(
            VerificationCoverage::collect(&payload),
            Some(expected.clone())
        );
        payload["indexed_facts"].as_array_mut().unwrap().reverse();
        assert_eq!(VerificationCoverage::selection(&payload), Some(expected));
        payload["failure_sets"][0]["ids_complete"] = json!(false);
        assert_eq!(
            VerificationCoverage::selection(&payload),
            Some(json!({"coverage":[["a","last"]]}))
        );
        for (i, key, value) in [
            (0, "failure_set", json!(0)),
            (1, "failure_set", json!(1)),
            (1, "failed_ids", json!([])),
            (1, "selectors", json!(["a"])),
        ] {
            let mut bad = payload.clone();
            bad["indexed_facts"][i][key] = value;
            assert!(VerificationCoverage::selection(&bad).is_none());
        }
        payload.as_object_mut().unwrap().remove("failure_sets");
        assert!(VerificationCoverage::selection(&payload).is_none());
    }

    #[test]
    fn pairing_and_directory_filter_precede_shared_overlap() {
        let done = json!({"id":"a","inputs_sha256":"s","pattern":"*","pending":false,
                          "test_directory":"tests","successful":true});
        let mut start = done.clone();
        start["pending"] = json!(true);
        start["successful"] = json!(false);
        start["failure_set"] = json!(0);
        let mut missed = start.clone();
        missed["id"] = json!("b");
        missed["failure_set"] = json!(1);
        let mut failure = missed.clone();
        failure["failure_set"] = json!(0);
        let mut foreign = failure.clone();
        foreign["test_directory"] = json!("elsewhere");
        let mut payload = json!({
            "target":{"selectors":["chosen.Case"],"test_directory":"tests"},
            "timeline":[done,start,failure,missed,missed,foreign],
            "failure_sets":[
                {"ids_complete":false,"selectors":["chosen"],"failed_ids":["other.case"]},
                {"ids_complete":true,"selectors":["chosen"],"failed_ids":["other.case"]}]
        });
        let pair = VerificationCoverage::pair_timeline;
        assert_eq!(pair(&payload), Some(json!({"invalidated_by":2})));
        payload["failure_sets"][0]["ids_complete"] = json!(true);
        assert_eq!(pair(&payload), Some(json!({"positions":[5,4,3,2,0]})));
        payload["timeline"][4] = Value::Null;
        assert_eq!(pair(&payload), Some(json!({"invalidated_by":4})));
        for (key, bad) in [
            ("failure_set", json!(2)),
            ("failure_set", json!(false)),
            ("selectors", json!([])),
        ] {
            let mut invalid = payload.clone();
            invalid["timeline"][2][key] = bad;
            assert!(pair(&invalid).is_none());
        }
        for invalid in [json!(false), json!(["x".repeat(513)]), json!([1])] {
            payload["failure_sets"][0]["failed_ids"] = invalid;
            assert!(pair(&payload).is_none());
        }
        payload["failure_sets"][0]["failed_ids"] = json!([]);
        payload["facts"] = json!([]);
        assert!(pair(&payload).is_none());
    }
}
