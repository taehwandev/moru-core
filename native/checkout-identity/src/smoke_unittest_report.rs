//! owner: local unittest execution receipt projection.
//! allowed imports: bounded JSON, ordered sets, local source guard and standard IO.
//! forbidden imports: project execution, network clients and workflow authority.
//! callers/tests: agent_unittest_result via SmokeHookSuite, test_run_smoke_checks.
//! verification: receipt verdict, bounded ID evidence and selector attribution.

use crate::pretool_guard::CallbackGuard;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    ffi::OsStr,
    io::{self, Read},
};

pub(super) fn run(launcher: &OsStr) -> i32 {
    if CallbackGuard::root(launcher, "agent_unittest_result.py").is_none() {
        return 125;
    }
    const LIMIT: usize = 256 * 1024;
    let mut input = Vec::new();
    if io::stdin()
        .take((LIMIT + 1) as u64)
        .read_to_end(&mut input)
        .is_err()
        || input.len() > LIMIT
    {
        return 125;
    }
    let Some(report) = report(&input) else {
        return 125;
    };
    i32::from(serde_json::to_writer(io::stdout().lock(), &report).is_err())
}

fn report(input: &[u8]) -> Option<Value> {
    let data: Value = serde_json::from_slice(input).ok()?;
    let tests_run = data["tests_run"].as_u64()?;
    let skipped = data["skipped_methods"].as_u64()?;
    let expected = data["expected_failures"].as_u64()?;
    let successful = data["successful"].as_bool()?
        && tests_run.saturating_sub(skipped).saturating_sub(expected) > 0;
    let events = data["events"].as_array()?;
    let selectors = data["selectors"].as_array()?;
    if events.len() > 4096 || selectors.len() > 64 {
        return None;
    }
    let selectors = selectors
        .iter()
        .map(|value| value.as_str().filter(|name| name.chars().count() <= 240))
        .collect::<Option<BTreeSet<_>>>()?;
    let mut ids = [Vec::new(), Vec::new()];
    let mut observed = [BTreeSet::new(), BTreeSet::new()];
    let mut passed_count = 0usize;
    let mut bytes = 0;
    let mut complete = true;
    for event in events {
        let [passed, id] = event.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::from(!passed.as_bool()?);
        if index == 0 {
            passed_count += 1;
        }
        let id = id.as_str()?;
        if id.len() > 512 && id.chars().count() > 512 {
            return None;
        }
        // Attribute every event before applying the receipt's byte and ID caps.
        if !selectors.is_empty() {
            let prefixes = id.match_indices('.').map(|(end, _)| &id[..end]);
            for name in prefixes.chain(std::iter::once(id)) {
                if selectors.contains(name) {
                    observed[index].insert(name);
                }
            }
        }
        if id.len() > 512 || bytes + id.len() > 65536 || ids[index].len() >= 1024 {
            complete = false;
        } else {
            bytes += id.len();
            ids[index].push(id);
        }
    }
    let mut output = json!({
        "successful": successful,
        "passed_ids": ids[0],
        "failed_ids": ids[1],
        "passed_selectors": observed[0],
        "failed_selectors": observed[1],
        "ids_complete": complete,
    });
    if let Some(skips) = data.get("skip_events") {
        output["passed_count"] = json!(passed_count);
        output["skip_events"] = json!(skips.as_u64()?);
    }
    Some(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wide_receipt_keeps_exact_and_dotted_labels_after_truncation() {
        let mut events = vec![json!([true, "suite.Cases.test"]); 4094];
        events.push(json!([false, "suite.Case.tail"]));
        events.push(json!([true, "끝.사례"]));
        let mut data = json!({"tests_run":4096,"successful":false,"skipped_methods":0,
            "expected_failures":0,"skip_events":0,"events":events,
            "selectors":["suite","suite.Case","suite.Case.tail","끝","끝.사례"]});
        let result = report(&serde_json::to_vec(&data).unwrap()).unwrap();
        assert_eq!(result["passed_count"], 4095);
        assert_eq!(result["ids_complete"], false);
        assert_eq!(result["passed_ids"].as_array().unwrap().len(), 1024);
        assert_eq!(result["failed_ids"], json!(["suite.Case.tail"]));
        assert_eq!(
            result["passed_selectors"],
            json!(["suite", "끝", "끝.사례"])
        );
        assert_eq!(
            result["failed_selectors"],
            json!(["suite", "suite.Case", "suite.Case.tail"])
        );
        data["events"]
            .as_array_mut()
            .unwrap()
            .push(json!([true, "late"]));
        assert!(report(&serde_json::to_vec(&data).unwrap()).is_none());
    }

    #[test]
    fn unsupported_event_shapes_and_oversized_names_defer() {
        let mut data = json!({"tests_run":1,"successful":true,"skipped_methods":0,
            "expected_failures":0,"selectors":[]});
        for event in [
            json!([true, "x".repeat(513)]),
            json!([1, "x"]),
            json!([true, null]),
        ] {
            data["events"] = json!([event]);
            assert!(report(&serde_json::to_vec(&data).unwrap()).is_none());
        }
        data["events"] = json!([[true, "x"]]);
        data["selectors"] = json!(vec!["x"; 65]);
        assert!(report(&serde_json::to_vec(&data).unwrap()).is_none());
    }

    #[test]
    fn counts_precede_id_limits_and_include_subtest_skips() {
        let data = json!({"tests_run":1,"successful":true,"skipped_methods":0,
            "expected_failures":0,"skip_events":3,"selectors":["case"],
            "events":[[true,format!("case.{}", "문".repeat(200))]]});
        let output = report(&serde_json::to_vec(&data).unwrap()).unwrap();
        assert_eq!(output["passed_count"], 1);
        assert_eq!(output["skip_events"], 3);
        assert_eq!(output["passed_ids"], json!([]));
        assert_eq!(output["passed_selectors"], json!(["case"]));
    }
}
