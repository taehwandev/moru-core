//! owner: NextVerifyAdvicePolicy; allowed imports: serde_json and Rust stdlib;
//! forbidden imports: subprocess execution, lifecycle/ledger writes, network;
//! callers/tests: agent_next_verification, test_agent_next_verification;
//! verification: POSIX shell quoting, 64-selector verify command, active verify advice, and framework marker fallback.

use serde_json::{json, Value};
use std::path::Path;

const RUNNER_SELECTOR_LIMIT: usize = 64;
const FRAMEWORK_MARKERS: &[(&str, &str)] = &[
    ("package.json", "npm test"),
    ("Cargo.toml", "cargo test"),
    ("go.mod", "go test ./..."),
    ("Package.swift", "swift test"),
    ("gradlew", "./gradlew test"),
];
const UNITTEST_PREFIX: &str = "PYTHONPATH=tests:scripts python3 -B -m unittest ";

pub(super) struct NextVerifyAdvicePolicy;

impl NextVerifyAdvicePolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "build_verify_command" => Self::build_command_payload(obj),
            "apply_active_verify_advice" => Self::apply_advice(obj),
            "framework_fallback" => Self::framework_fallback(obj),
            _ => None,
        }
    }

    fn push_quoted(out: &mut String, value: &str) {
        let safe = !value.is_empty()
            && value.bytes().all(|b| {
                b.is_ascii_alphanumeric()
                    || matches!(
                        b,
                        b'_' | b'@' | b'%' | b'+' | b'=' | b':' | b',' | b'.' | b'/' | b'-'
                    )
            });
        if safe {
            out.push_str(value);
            return;
        }
        out.push('\'');
        let mut rest = value;
        while let Some((prefix, suffix)) = rest.split_once('\'') {
            out.push_str(prefix);
            out.push_str("'\"'\"'");
            rest = suffix;
        }
        out.push_str(rest);
        out.push('\'');
    }

    fn build_command(
        launcher: &str,
        project: &str,
        rules: &str,
        evidence_path: &str,
        selectors: &[&str],
        test_directory: Option<&str>,
    ) -> String {
        let mut command = String::new();
        Self::push_quoted(&mut command, launcher);
        for (flag, value) in [
            (" verify --project ", project),
            (" --rules ", rules),
            (" --evidence ", evidence_path),
        ] {
            command.push_str(flag);
            Self::push_quoted(&mut command, value);
        }
        if let Some(dir) = test_directory {
            command.push_str(" --test-directory ");
            Self::push_quoted(&mut command, dir);
        }
        for selector in selectors.iter().take(RUNNER_SELECTOR_LIMIT) {
            command.push_str(" --test-selector ");
            Self::push_quoted(&mut command, selector);
        }
        command
    }

    fn str_list(value: &Value) -> Option<Vec<&str>> {
        value.as_array()?.iter().map(|v| v.as_str()).collect()
    }

    fn build_command_payload(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let launcher = obj.get("launcher")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let rules = obj.get("rules")?.as_str()?;
        let evidence = obj.get("evidence_path")?.as_str()?;
        let selectors = Self::str_list(obj.get("selectors")?)?;
        let test_dir = match obj.get("test_directory") {
            None | Some(Value::Null) => None,
            Some(Value::String(s)) => Some(s.as_str()),
            _ => return None,
        };
        let command = Self::build_command(launcher, project, rules, evidence, &selectors, test_dir);
        let Some(pending) = obj.get("pending") else {
            return Some(json!({"command": command}));
        };
        let count = pending.get("count")?.as_u64()?;
        if count == 0 {
            return None;
        }
        let remaining = match pending.get("remaining")? {
            Value::Null => Value::Null,
            gates => {
                let current = Self::str_list(gates)?;
                let route = Self::str_list(pending.get("route")?)?;
                let mut open: std::collections::HashSet<_> = current.into_iter().collect();
                open.insert("tests");
                json!(route
                    .into_iter()
                    .filter(|gate| open.contains(gate))
                    .collect::<Vec<_>>())
            }
        };
        Some(json!({"command":command,"progress":{
            "remaining_gates":remaining,"ledger_complete":false,"pending_test_targets":count
        }}))
    }

    fn apply_advice(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let next_batch = Self::str_list(obj.get("next_verify_batch")?)?;
        let remaining = Self::str_list(obj.get("remaining_test_selectors")?)?;
        let suggested = Self::str_list(obj.get("suggested_commands")?)?;
        let total = obj.get("test_selectors_count")?.as_u64()? as usize;
        Self::batch_advice(obj, &next_batch, remaining.len(), total, suggested)
    }

    pub(super) fn batch_advice(
        obj: &serde_json::Map<String, Value>,
        next_batch: &[&str],
        remaining: usize,
        total: usize,
        suggested: Vec<&str>,
    ) -> Option<Value> {
        let launcher = obj.get("launcher")?.as_str()?;
        let project = obj.get("project")?.as_str()?;
        let rules = obj.get("rules")?.as_str()?;
        let evidence = obj.get("evidence_path")?.as_str()?;
        if next_batch.is_empty() {
            return Some(
                json!({ "verify_command": null, "suggested_commands": suggested, "batch_status": null }),
            );
        }
        let verify_cmd = Self::build_command(launcher, project, rules, evidence, next_batch, None);
        let mut commands: Vec<&str> = suggested
            .into_iter()
            .filter(|cmd| !cmd.starts_with(UNITTEST_PREFIX))
            .collect();
        commands.push(&verify_cmd);
        let batch_status = if remaining != 0 {
            Some(format!(
                "bounded batch 1 ({} of {total} selectors); {} remaining selectors must also be verified before the tests gate is complete",
                next_batch.len(),
                remaining,
            ))
        } else {
            None
        };
        Some(json!({
            "verify_command": verify_cmd,
            "suggested_commands": commands,
            "batch_status": batch_status,
        }))
    }

    fn framework_fallback(obj: &serde_json::Map<String, Value>) -> Option<Value> {
        let project = Path::new(obj.get("project")?.as_str()?);
        let paths = Self::str_list(obj.get("paths")?)?;
        if !project.is_absolute() || !project.is_dir() || paths.iter().any(|p| p.ends_with(".py")) {
            return None;
        }
        let mut commands = Vec::new();
        for &(marker, cmd) in FRAMEWORK_MARKERS {
            if project.join(marker).is_file() {
                commands.push(cmd);
                break;
            }
        }
        Some(json!({
            "changed_paths": paths,
            "matched_test_modules": [],
            "test_selectors": [],
            "next_verify_batch": [],
            "remaining_test_selectors": [],
            "omissions": [],
            "coverage_note": "",
            "suggested_commands": commands,
        }))
    }
}

#[cfg(test)]
#[test]
fn pending_gates_preserve_route_order_and_unknown_state() {
    let mut payload = json!({"kind":"build_verify_command","launcher":"tool","project":"p","rules":"r",
        "evidence_path":"e","selectors":["a"],"pending":{"count":2,"route":["tests","review","tests"],
        "remaining":["review","unknown"]}});
    let run = |p: &Value| NextVerifyAdvicePolicy::evaluate(p).unwrap()["progress"].clone();
    assert_eq!(
        run(&payload)["remaining_gates"],
        json!(["tests", "review", "tests"])
    );
    payload["pending"]["remaining"] = Value::Null;
    assert_eq!(
        run(&payload),
        json!({"remaining_gates":null,"ledger_complete":false,"pending_test_targets":2})
    );
}

#[test]
fn command_keeps_literal_boundaries_and_drops_only_overflow_selectors() {
    let mut selectors = vec!["a.b"; 64];
    selectors.push("overflow");
    let result = NextVerifyAdvicePolicy::build_command(
        "tool",
        "한 글",
        "",
        "a''b",
        &selectors,
        Some("$(literal)"),
    );
    assert_eq!(result, format!("tool verify --project '한 글' --rules '' --evidence 'a'\"'\"''\"'\"'b' --test-directory '$(literal)'{}", " --test-selector a.b".repeat(64)));
    assert!(!result.contains("overflow"));
}
