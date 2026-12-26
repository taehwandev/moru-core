//! owner: Pure agent-os-status CLI dispatch planning, long-run roots/table rendering, validation envelope, and adapter contract projection for Unit #8.
//! allowed imports: crate::python_text::PythonText, serde_json.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, locks, and writes.
//! callers/tests: completion_process, agent-os-status, agent_os_api, os_status_cli_policy_tests, and test_agent_os_status_phase2_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const VALID_WORK_TYPES: [&str; 6] = [
    "unknown",
    "fix",
    "feature",
    "refactor",
    "review",
    "validation",
];
const MAX_TABLE_ROWS: usize = 512;
const LONG_RUN_HEADER: &str = "종류\t상태\t실행 / 단계\t시작\t마지막 갱신\t로그";
const LONG_RUN_EMPTY: &str = "기록된 긴 실행이 없습니다.";

pub(super) struct OsStatusCliPolicy;

impl OsStatusCliPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "os-status-cli-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "cli_dispatch_plan" if obj.len() == 8 => Self::cli_dispatch_plan(obj),
            "long_runs_roots_plan" if obj.len() == 5 => Self::long_runs_roots_plan(obj),
            "long_runs_table_render" if obj.len() == 2 => Self::long_runs_table_render(obj),
            "validate_output_envelope" if obj.len() == 3 => Self::validate_output_envelope(obj),
            "build_adapter_contract" if obj.len() == 4 => Self::build_adapter_contract(obj),
            _ => None,
        }
    }

    fn cli_dispatch_plan(obj: &Map<String, Value>) -> Option<Value> {
        let long_runs = obj.get("long_runs")?.as_bool()?;
        let efficiency_trends = obj.get("efficiency_trends")?.as_bool()?;
        let has_goal_usage = obj.get("has_goal_usage")?.as_bool()?;
        let work_type = obj.get("work_type")?.as_str()?;
        let validate = obj.get("validate")?.as_bool()?;
        let all_projects = obj.get("all_projects")?.as_bool()?;
        let month = obj.get("month")?.as_str()?;

        let selected = u8::from(long_runs) + u8::from(efficiency_trends) + u8::from(has_goal_usage);
        if selected > 1 {
            return Some(json!({
                "valid": false,
                "mode": "",
                "allow_native_cli": false,
                "month_trimmed": "",
                "error": "conflicting status report modes",
            }));
        }
        if !VALID_WORK_TYPES.contains(&work_type) {
            return Some(json!({
                "valid": false,
                "mode": "",
                "allow_native_cli": false,
                "month_trimmed": "",
                "error": "invalid work_type",
            }));
        }
        let mode = if long_runs {
            "long_runs"
        } else if has_goal_usage {
            "goal_usage"
        } else if efficiency_trends {
            "efficiency_trends"
        } else if validate {
            "status_validate"
        } else {
            "status"
        };
        let allow_native_cli = matches!(mode, "long_runs" | "status" | "status_validate")
            || (mode == "efficiency_trends" && all_projects);
        let month_trimmed = month.trim_matches(PythonText::whitespace);
        Some(json!({
            "valid": true,
            "mode": mode,
            "allow_native_cli": allow_native_cli,
            "month_trimmed": month_trimmed,
            "error": "",
        }))
    }

    fn long_runs_roots_plan(obj: &Map<String, Value>) -> Option<Value> {
        let project = obj.get("project")?.as_str()?;
        let is_git_file = obj.get("is_git_file")?.as_bool()?;
        let common_dir_name = opt_str(obj.get("common_dir_name")?)?;
        let common_parent = opt_str(obj.get("common_parent")?)?;
        let mut roots = vec![
            json!(["셸", format!("{project}/.moru/shell-runs"), 45]),
            json!(["HQ", format!("{project}/.moru/hq/runs"), 300]),
        ];
        if is_git_file && common_dir_name == Some(".git") {
            if let Some(parent) = common_parent.filter(|p| !p.is_empty() && *p != project) {
                roots.push(json!(["HQ", format!("{parent}/.moru/hq/runs"), 300]));
            }
        }
        Some(json!({"roots": roots}))
    }

    fn long_runs_table_render(obj: &Map<String, Value>) -> Option<Value> {
        let raw_rows = obj.get("rows")?.as_array()?;
        if raw_rows.len() > MAX_TABLE_ROWS {
            return None;
        }
        if raw_rows.is_empty() {
            return Some(json!({"lines": [LONG_RUN_EMPTY]}));
        }
        let mut pairs: Vec<(&str, &str)> = Vec::with_capacity(raw_rows.len());
        for item in raw_rows {
            let arr = item.as_array()?;
            if arr.len() != 2 {
                return None;
            }
            pairs.push((arr[0].as_str()?, arr[1].as_str()?));
        }
        pairs.sort_by(|a, b| b.cmp(a));
        let mut lines = Vec::with_capacity(pairs.len() + 1);
        lines.push(LONG_RUN_HEADER.to_owned());
        for (_, line) in pairs {
            lines.push(line.to_owned());
        }
        Some(json!({"lines": lines}))
    }

    fn validate_output_envelope(obj: &Map<String, Value>) -> Option<Value> {
        let failures = obj.get("failures")?.as_array()?;
        let has_snapshot = obj.get("has_snapshot")?.as_bool()?;
        if !failures.iter().all(Value::is_string) {
            return None;
        }
        let valid = failures.is_empty() && has_snapshot;
        Some(json!({"valid": valid, "exit_code": if valid { 0 } else { 1 }}))
    }

    fn build_adapter_contract(obj: &Map<String, Value>) -> Option<Value> {
        let runtime = obj.get("runtime")?.as_str()?;
        let raw_caps = obj.get("capabilities")?.as_object()?;
        let enforcement = obj.get("enforcement")?.as_str()?;
        let mut caps = Map::with_capacity(raw_caps.len());
        for (k, v) in raw_caps {
            caps.insert(k.clone(), Value::Bool(is_truthy(v)));
        }
        Some(json!({
            "contract": {
                "contract_version": 1,
                "runtime": runtime,
                "capabilities": caps,
                "enforcement": enforcement,
            }
        }))
    }
}

fn opt_str(value: &Value) -> Option<Option<&str>> {
    if value.is_null() {
        Some(None)
    } else {
        Some(Some(value.as_str()?))
    }
}

fn is_truthy(val: &Value) -> bool {
    match val {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

#[cfg(test)]
#[path = "os_status_cli_policy_tests.rs"]
mod tests;
