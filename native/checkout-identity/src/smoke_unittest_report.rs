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
    let selectors = data["selectors"]
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    let mut ids = [Vec::new(), Vec::new()];
    let mut observed = [BTreeSet::new(), BTreeSet::new()];
    let mut passed_count = 0usize;
    let mut bytes = 0;
    let mut complete = true;
    for event in data["events"].as_array()? {
        let [passed, id] = event.as_array()?.as_slice() else {
            return None;
        };
        let index = usize::from(!passed.as_bool()?);
        if index == 0 {
            passed_count += 1;
        }
        let id = id.as_str()?;
        for &selector in &selectors {
            if id == selector
                || id
                    .strip_prefix(selector)
                    .is_some_and(|tail| tail.starts_with('.'))
            {
                observed[index].insert(selector);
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
