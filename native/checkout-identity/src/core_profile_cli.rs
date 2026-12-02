//! owner: private JSON stdin->stdout CLI bridge for core profile, guard layers,
//! and observed test-command checks;
//! allowed imports: serde_json, stdlib, workflow_core_profile, pretool_guard_layers,
//! observed_tests;
//! forbidden imports: subprocess execution, network access, or file mutation;
//! callers/tests: launcher_main (--core-profile-probe), unit tests in this module;
//! verification: cargo test core_profile_cli.

use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::path::Path;
use std::process::exit;

use serde_json::{json, Value};

use crate::{
    observed_tests,
    pretool_guard_layers::PretoolGuardLayers,
    workflow_core_profile::WorkflowCoreProfile,
};

pub struct CoreProfileCli;

impl CoreProfileCli {
    pub fn dispatch(args: &[OsString]) {
        if args.first().is_some_and(|arg| arg == "--core-profile-probe") {
            exit(Self::run());
        }
    }

    fn run() -> i32 {
        let mut raw = String::new();
        if io::stdin().read_to_string(&mut raw).is_err() {
            return 2;
        }
        let Ok(req) = serde_json::from_str::<Value>(&raw) else {
            return 2;
        };
        let Some(resp) = handle_request(&req) else {
            return 2;
        };
        if writeln!(io::stdout(), "{resp}").is_err() {
            return 1;
        }
        0
    }
}

fn handle_request(req: &Value) -> Option<Value> {
    let action = req.get("action")?.as_str()?;
    let env_val = req.get("profile_env").and_then(Value::as_str);
    let compact_env = req.get("compact_env").and_then(Value::as_str);
    let project = req.get("project").and_then(Value::as_str).map(Path::new);
    match action {
        "profile" => {
            let profile = WorkflowCoreProfile::active_workflow_profile(env_val, project);
            let compact = WorkflowCoreProfile::is_compact_output(env_val, compact_env, project);
            Some(json!({"profile": profile, "is_core": profile == "core", "is_compact": compact}))
        }
        "gates" => {
            let command = req.get("command")?.as_str()?;
            Some(json!({
                "tier": WorkflowCoreProfile::core_tier_for_command(command),
                "gates": WorkflowCoreProfile::core_automatic_gates(command),
            }))
        }
        "compact_verdict" => {
            let status = req.get("status")?.as_str()?;
            let next = req.get("next")?.as_str()?;
            let detail = req.get("detail").and_then(Value::as_str).unwrap_or("");
            Some(json!({
                "text": WorkflowCoreProfile::format_compact_verdict(status, next, detail)
            }))
        }
        "compact_hook" => {
            let name = req.get("name")?.as_str()?;
            let success = req.get("success")?.as_bool()?;
            let details: Vec<String> = req
                .get("details")?
                .as_array()?
                .iter()
                .filter_map(|v| v.as_str().map(str::to_owned))
                .collect();
            Some(json!({
                "lines": WorkflowCoreProfile::compact_hook_lines(name, success, &details)
            }))
        }
        "compact_pretool" => {
            let decision = req.get("decision")?.as_str()?;
            let reason = req.get("reason")?.as_str()?;
            let code = req.get("code").and_then(Value::as_str).unwrap_or("");
            Some(json!({
                "text": WorkflowCoreProfile::compact_pretool_reason(decision, reason, code)
            }))
        }
        "is_test_command" => {
            let command = req.get("command")?.as_str()?;
            Some(json!({
                "verifiable": observed_tests::is_verifiable_test_command(command)
            }))
        }
        "skip_sprawl" => Some(json!({
            "skip": PretoolGuardLayers::should_skip_optional_sprawl(env_val, project)
        })),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cli_handles_core_profile_and_observed_test_actions() {
        let p = handle_request(&json!({"action": "profile", "profile_env": "core"})).unwrap();
        assert_eq!(p["profile"], "core");
        assert_eq!(p["is_compact"], true);

        let g = handle_request(&json!({"action": "gates", "command": "feature"})).unwrap();
        assert_eq!(g["tier"], "change");
        assert_eq!(g["gates"], json!(["tests"]));

        let ok = handle_request(&json!({"action": "is_test_command", "command": "pytest -v"})).unwrap();
        assert_eq!(ok["verifiable"], true);

        let bad = handle_request(&json!({"action": "is_test_command", "command": "pytest\necho ok"})).unwrap();
        assert_eq!(bad["verifiable"], false);

        let sp = handle_request(&json!({"action": "skip_sprawl", "profile_env": "core"})).unwrap();
        assert_eq!(sp["skip"], true);
    }
}
