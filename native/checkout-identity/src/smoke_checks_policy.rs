//! owner: SmokeChecksPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, subprocesses, environment, or clocks;
//! callers/tests: scripts/run_smoke_checks.py, smoke_checks_policy_tests.rs, test_run_smoke_checks_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_run_smoke_checks tests.test_run_smoke_checks_policy_native.

use serde_json::{json, Map, Value};

const USAGE: &str = "usage: moru-hook smoke-checks";
const ALIGNMENT_PREFIX: &str = concat!(
    "- gate evidence ledger update failed: alignment brief evidence must state shared understanding, ",
    "possible differences, ",
);
const ALIGNMENT_SUFFIX: &str = concat!(
    ". Missing: possible differences; unsupported assumptions/unknowns or minimal blocker questions; ",
    "user-visible checkpoint",
);
const ALLOWED_GIT_ENV: &[&str] = &[
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_OPTIONAL_LOCKS",
    "GIT_TERMINAL_PROMPT",
];
const CANONICAL_STEPS: &[&str] = &[
    "start",
    "alignment_rejection",
    "gate_batch",
    "finish",
    "workflow_query",
];
const BANNER_LINE: &str = "==================================================";

pub(super) struct SmokeChecksPolicy;

impl SmokeChecksPolicy {
    pub(super) fn closing_lines(failure: Option<&str>) -> Vec<String> {
        match failure {
            Some(error) => vec![format!("❌ Smoke check failed: {error}")],
            None => vec![
                BANNER_LINE.to_string(),
                "✅ All E2E smoke checks passed successfully!".to_string(),
                BANNER_LINE.to_string(),
            ],
        }
    }

    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "smoke-checks-cli-parse" => parse_cli(payload),
            "smoke-checks-eval-assertion" => eval_assertion(payload),
            "smoke-checks-validate-fixture" => validate_fixture(payload),
            "smoke-checks-project-report" => project_report(payload),
            _ => None,
        }
    }
}

fn pass() -> Option<Value> {
    Some(json!({"passed": true, "error": Value::Null}))
}

fn fail(error: impl Into<String>) -> Option<Value> {
    Some(json!({"passed": false, "error": error.into()}))
}

fn invalid_fixture(error: impl Into<String>) -> Option<Value> {
    Some(json!({"valid": false, "error": error.into(), "gates": []}))
}

fn cli_reply(
    status: &str,
    action: &str,
    exit_code: i64,
    stdout: Option<&str>,
    stderr: Option<&str>,
) -> Option<Value> {
    Some(json!({
        "status": status,
        "action": action,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
    }))
}

fn str_list<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Vec<&'a str>> {
    obj.get(key)?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect()
}

fn nonempty_str<'a>(row: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    row.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_list(payload.as_object()?, "argv")?;
    match argv.as_slice() {
        [] => cli_reply("ok", "run", 0, None, None),
        ["-h"] | ["--help"] => cli_reply("help", "help", 0, Some(USAGE), None),
        _ => cli_reply("error", "usage_error", 2, None, Some(USAGE)),
    }
}

fn is_alignment_rejection(stdout: &str) -> bool {
    let lines: Vec<&str> = stdout.split('\n').collect();
    lines.len() >= 2
        && lines[0] == "FAIL gate"
        && lines[1].starts_with(ALIGNMENT_PREFIX)
        && lines[1].ends_with(ALIGNMENT_SUFFIX)
        && !lines[2..]
            .iter()
            .any(|line| line.starts_with("SUCCESS ") || line.starts_with("FAIL "))
}

fn query_has_triage_hit(stdout: &str) -> bool {
    serde_json::from_str::<Value>(stdout).ok().is_some_and(|v| {
        v.as_object().is_some_and(|map| {
            map.get("query").and_then(Value::as_str) == Some("triage")
                && map
                    .get("results")
                    .and_then(Value::as_array)
                    .is_some_and(|rows| {
                        rows.iter().any(|row| {
                            row.as_object()
                                .and_then(|r| r.get("path"))
                                .and_then(Value::as_str)
                                == Some("triage.md")
                        })
                    })
        })
    })
}

fn eval_assertion(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let rc = obj.get("returncode")?.as_i64()?;
    let stdout = obj.get("stdout")?.as_str()?;
    match obj.get("stage")?.as_str()? {
        "start" => {
            let stderr = obj.get("stderr")?.as_str()?;
            let preflight_exists = obj.get("preflight_exists")?.as_bool()?;
            if rc != 0 {
                fail(format!(
                    "Start hook failed:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
                ))
            } else if !preflight_exists {
                fail("preflight.json was not created!")
            } else {
                pass()
            }
        }
        "alignment_rejection" => {
            if rc == 0 {
                fail("Gate should have failed validation due to missing required phrases!")
            } else if rc != 1 || !is_alignment_rejection(stdout) {
                fail("Expected gate exit 1 and the missing alignment brief fields on stdout.")
            } else {
                pass()
            }
        }
        "gate_batch" => {
            let stderr = obj.get("stderr")?.as_str()?;
            let gates = str_list(obj, "expected_gates")?;
            if rc != 0 {
                return fail(format!(
                    "Failed to record the gate batch:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
                ));
            }
            for gate in gates {
                if !stdout.contains(gate) && !stdout.contains("truncated") {
                    return fail(format!(
                        "Gate {gate} is missing from the batch result:\n{stdout}"
                    ));
                }
            }
            pass()
        }
        "finish" => {
            let stderr = obj.get("stderr")?.as_str()?;
            if rc != 0 {
                fail(format!(
                    "Finish hook failed:\nSTDOUT: {stdout}\nSTDERR: {stderr}"
                ))
            } else {
                pass()
            }
        }
        "workflow_query" => {
            let stderr = obj.get("stderr")?.as_str()?;
            if rc != 0 {
                fail(format!("Workflow query failed: {stderr}"))
            } else if !query_has_triage_hit(stdout) {
                fail("Expected search results not found!")
            } else {
                pass()
            }
        }
        _ => None,
    }
}

fn validate_fixture(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "gate_fixture" => {
            let Some(records) = obj.get("records").and_then(Value::as_array) else {
                return invalid_fixture("gate_fixture_not_a_list");
            };
            if records.is_empty() {
                return invalid_fixture("gate_fixture_empty");
            }
            let mut gates = Vec::with_capacity(records.len());
            for (idx, item) in records.iter().enumerate() {
                let Some(row) = item.as_object() else {
                    return invalid_fixture(format!("record_{idx}_not_an_object"));
                };
                let Some(gate) = nonempty_str(row, "gate") else {
                    return invalid_fixture(format!("record_{idx}_missing_gate"));
                };
                if nonempty_str(row, "status").is_none() {
                    return invalid_fixture(format!("record_{idx}_missing_status"));
                }
                gates.push(gate);
            }
            Some(json!({"valid": true, "error": Value::Null, "gates": gates}))
        }
        "scratch_env" => {
            let mut blocking: Vec<&str> = str_list(obj, "env_keys")?
                .into_iter()
                .filter(|k| k.starts_with("GIT_") && !ALLOWED_GIT_ENV.contains(k))
                .collect();
            blocking.sort_unstable();
            blocking.dedup();
            Some(json!({"eligible": blocking.is_empty(), "blocking_env_keys": blocking}))
        }
        _ => None,
    }
}

fn project_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "plan" => Some(json!({
            "steps": CANONICAL_STEPS,
            "banner": [BANNER_LINE, "Starting E2E Hook Smoke Checks", BANNER_LINE],
        })),
        "verdict" => {
            let steps = obj.get("steps")?.as_array()?;
            let (mut passed, mut failed) = (0usize, 0usize);
            let mut first_failure: Option<&str> = None;
            for item in steps {
                let row = item.as_object()?;
                let ok = row.get("passed")?.as_bool()?;
                let err = match row.get("error") {
                    None | Some(Value::Null) => None,
                    Some(Value::String(s)) => Some(s.as_str()),
                    _ => return None,
                };
                if ok && err.is_some() {
                    return None;
                }
                if ok {
                    passed += 1;
                } else {
                    failed += 1;
                    if first_failure.is_none() {
                        first_failure =
                            Some(err.filter(|s| !s.is_empty()).unwrap_or("unknown failure"));
                    }
                }
            }
            let exit_code = if failed == 0 && !steps.is_empty() {
                0
            } else {
                1
            };
            let closing_lines = SmokeChecksPolicy::closing_lines(
                (exit_code != 0).then(|| first_failure.unwrap_or("no smoke checks executed")),
            );
            Some(json!({
                "total": steps.len(),
                "passed": passed,
                "failed": failed,
                "exit_code": exit_code,
                "first_failure": first_failure,
                "closing_lines": closing_lines,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "smoke_checks_policy_tests.rs"]
mod tests;
