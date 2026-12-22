//! owner: resolve shared failure lists for admitted verification timelines;
//! allowed imports: serde_json and parent string validation;
//! forbidden imports: filesystem, authority checks, execution and writes;
//! callers/tests: VerificationCoverage and ExecutionReceiptTests;
//! verification: original positions, paired starts, directory and invalidation boundaries.
use super::strings;
use serde_json::Value;

pub(super) fn rows(payload: &Value) -> Option<(&[Value], Option<&[Value]>)> {
    let (timeline, failures) = match (
        payload.get("facts"),
        payload.get("timeline"),
        payload.get("failure_sets"),
    ) {
        (Some(rows), None, None) => {
            let rows = rows.as_array()?;
            return rows
                .iter()
                .all(|row| row.get("failure_set").is_none())
                .then_some((rows, None));
        }
        (None, Some(rows), Some(sets)) if payload.get("target").is_some() => {
            (rows.as_array()?, sets.as_array()?)
        }
        _ => return None,
    };
    for failure in failures {
        let ids = strings(failure.get("failed_ids")?)?;
        if failure.as_object()?.len() != 3
            || !failure.get("ids_complete")?.is_boolean()
            || ids.len() > 1024
            || ids.iter().any(|id| id.len() > 512)
            || ids.iter().map(|id| id.len()).sum::<usize>() > 65536
        {
            return None;
        }
        strings(failure.get("selectors")?)?;
    }
    for row in timeline.iter().filter(|row| !row.is_null()) {
        if ["failed_ids", "ids_complete", "selectors"]
            .iter()
            .any(|k| row.get(*k).is_some())
        {
            return None;
        }
        let slot = row.get("failure_set");
        if row.get("successful")?.as_bool()? {
            if slot.is_some() {
                return None;
            }
        } else if usize::try_from(slot?.as_u64()?).ok()? >= failures.len() {
            return None;
        }
    }
    Some((timeline, Some(failures)))
}

#[cfg(test)]
mod tests {
    use super::super::VerificationCoverage;
    use serde_json::{json, Value};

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
